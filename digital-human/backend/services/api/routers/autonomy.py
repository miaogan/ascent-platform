"""自主循环 + 心跳路由（6 端点，从 main.py 拆出）。

- /autonomy/state   内在状态只读视图
- /autonomy/reflect 手动反思（admin）
- /autonomy/tick    手动节拍（admin）
- /autonomy/heartbeat[|/start|/stop]  心跳运行期开关（admin）

之所以只搬路由不搬 helper：心跳 helper（_heartbeat / heartbeat_start_if_enabled /
background_heartbeats_start 等）被 lifespan 与测试直接调用（api_main.xxx），
必须留在 main.py。路由函数体通过 api. 前缀访问它们，保住 monkeypatch。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from services.api import _app_ctx as api

router = APIRouter()


@router.get("/autonomy/state")
def autonomy_state(request: Request, persona_id: str | None = None) -> dict[str, Any]:
    """内在状态（user+）：漂移推进后返回，不落盘（只读视图不记账）。"""
    api._load_state()
    api.require_role(request, api.ROLE_USER)
    from libs import autonomy as _au
    from libs import redline as _rl
    pid = api._autonomy_pid(persona_id)
    now = api._now_ms()
    st = _au.drift(_au.load_state(pid), now)
    trip = _rl.kill_switch().tripped
    ok_speak, why_speak = _au.should_speak(st, now, kill_tripped=trip)
    ok_reflect, why_reflect = _au.should_reflect(st, api._mem(), pid, now=now)
    return {"persona_id": pid, "state": st.to_dict(),
            "can_speak": ok_speak, "speak_reason": why_speak,
            "can_reflect": ok_reflect, "reflect_reason": why_reflect,
            "kill_switch": trip,
            "limits": {"min_interval_s": _au.MIN_INTERVAL_S,
                       "max_per_hour": _au.MAX_PER_HOUR,
                       "speak_threshold": _au.SPEAK_THRESHOLD}}


@router.post("/autonomy/reflect")
def autonomy_reflect(req: api.AutonomyReflectRequest,
                     request: Request) -> dict[str, Any]:
    """手动触发自主反思（admin）：急停中拒绝（423）。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    from libs import autonomy as _au
    pid = api._autonomy_pid(req.persona_id)
    if api._kill_switch_tripped():
        raise HTTPException(status_code=423,
                            detail="急停触发中：自主行动（含反思）已冻结，"
                                   "请先复位 /system/kill-switch")
    try:
        out = _au.run_autonomous_reflect(pid, api._mem(), now=api._now_ms())
    except _au.AutonomyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    api.log.info("自主反思（手动触发）: persona=%s episodes=%s facts=%s",
                 pid, out["episodes"], out["facts_written"])
    return {"ok": True, **out}


@router.post("/autonomy/tick")
def autonomy_tick(req: api.AutonomyTickRequest,
                  request: Request) -> dict[str, Any]:
    """自主节拍（admin）：漂移 → 反思 → 该开口就生成主动消息。急停跳过自主行动。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    pid = api._autonomy_pid(req.persona_id)
    out = api._autonomy_tick_once(pid, speak=req.speak)
    return {"ok": True, "persona_id": pid, "state": out.state,
            "reflected": out.reflected, "reflect_note": out.reflect_note,
            "proactive": out.proactive, "proactive_reason": out.proactive_reason,
            "notes": list(out.notes)}


@router.get("/autonomy/heartbeat")
def autonomy_heartbeat(request: Request) -> dict[str, Any]:
    """心跳状态（admin）：线程存活/拍数/上拍时刻/配置/最近错误/后台心跳群。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    hb = api._heartbeat()
    cfgv = api._heartbeat_cfg()
    return {"ok": True, "enabled": cfgv["enabled"], **hb.snapshot(),
            "speak": cfgv["speak"],
            "background_personas": api._background_pids(),
            "background": api.background_heartbeats_snapshot()}


@router.post("/autonomy/heartbeat/start")
def autonomy_heartbeat_start(request: Request) -> dict[str, Any]:
    """手动启动心跳（admin，运行期切换）。主心跳 + 全部后台心跳一起启。幂等。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    started = api._heartbeat().start()
    bg = api.background_heartbeats_start()
    return {"ok": True, "started": started, **api._heartbeat().snapshot(),
            "background": bg}


@router.post("/autonomy/heartbeat/stop")
def autonomy_heartbeat_stop(request: Request) -> dict[str, Any]:
    """手动停止心跳（admin，运行期切换）。主心跳 + 全部后台心跳一起停。幂等。"""
    api._load_state()
    api.require_role(request, api.ROLE_ADMIN)
    hb = api._heartbeat()
    clean = hb.stop(timeout=5.0)
    bg_stopped = api.background_heartbeats_stop()
    return {"ok": True, "stopped": clean, **hb.snapshot(),
            "background_stopped": bg_stopped}

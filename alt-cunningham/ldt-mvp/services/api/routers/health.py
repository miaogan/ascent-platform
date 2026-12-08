"""健康检查路由（1 端点，从 main.py 拆出）。

聚合 memory / cortex / autonomy 心跳 / tts / drive 各子系统运行态。
公开端点（不鉴权）。所有数据源走 api. 访问 main 的实时状态。
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from services.api import _app_ctx as api

router = APIRouter()


def _asr_summary(cfg) -> dict[str, Any]:
    """ASR 只体检不加载（毫秒级），说清"能不能听懂话、卡在哪"。"""
    d = getattr(cfg, "dialogue", None)
    if d is None:
        return {"ready": False, "why": "配置未加载"}
    try:
        from services.audio.asr import asr_readiness
        # model_root 与 services/dialogue/main.py 保持一致
        ok, why, params = asr_readiness(
            "models/asr", getattr(d, "asr_model", ""),
            getattr(d, "asr_device", "auto"),
            getattr(d, "asr_compute_type", "int8_float16"))
        return {"ready": bool(ok), "why": why,
                "device": str(params.get("device") or ""),
                "model": getattr(d, "asr_model", "")}
    except Exception as e:                            # noqa: BLE001
        return {"ready": False, "why": "ASR 体检异常: %s" % e}


def _summary(
    tts: dict,
    asr: dict,
    backend: str,
    cfg_src: str,
    loaded_at: float,
    nexusflow: dict,
) -> dict:
    """把四个统计桶里淹掉的关键结论提到最前面，给状态页和排障用。"""
    try:
        stale = bool(os.path.getmtime(cfg_src) > loaded_at + 0.5)
    except OSError:
        stale = False                      # 配置被删/不可读时不瞎报"已改待重启"
    degraded: list[str] = []
    if not tts.get("will_speak"):
        degraded.append("TTS 静音")
    elif tts.get("fallback"):
        degraded.append("TTS 已降级（非配置引擎在出声）")
    if api._state.get("reasoner") == "heuristic":
        degraded.append("LLM 回退启发式")
    if not asr.get("ready"):
        degraded.append("ASR 不可用")
    if "PG" not in backend:
        degraded.append("记忆用 SQLite")
    if nexusflow.get("enabled") and not nexusflow.get("ready"):
        degraded.append("NexusFlow 不可用或未完成认证")
    if stale:
        degraded.append("配置已改，需重启")
    return {
        "tts": {"engine": tts.get("engine"), "speaks": bool(tts.get("will_speak")),
                "fallback": bool(tts.get("fallback")), "why": tts.get("reason")},
        "asr": asr,
        "memory": {"backend": backend, "path": api._state.get("memory_path", "")},
        "nexusflow": nexusflow,
        "config": {"source": Path(cfg_src).name, "loaded_at": int(loaded_at),
                   "stale": stale},
        "degraded": degraded,
    }


@router.get("/health")
def health() -> dict[str, Any]:
    """聚合健康视图：版本/uptime/记忆/推理器/心跳/TTS/驱动。公开端点。"""
    api._load_state()
    m = api._mem()
    try:
        mem_stats = m.stats()
    except Exception as e:                    # noqa: BLE001
        mem_stats = {"error": str(e)}
    tts_info = api._tts_health()
    asr_info = _asr_summary(api._state.get("config"))
    nf_client = api._state.get("nexusflow_client")
    nf_info = nf_client.health() if nf_client is not None else {
        "enabled": False,
        "configured": False,
        "reachable": False,
        "authenticated": False,
        "ready": False,
        "last_failure": "",
    }
    backend = type(m).__name__
    cfg_src = str(api._state.get("config_path") or "configs/default.yaml")
    loaded_at = float(api._state.get("config_loaded_at")
                      or api._state.get("startup_ts") or 0)
    return {
        "ok": bool(not nf_info.get("enabled") or nf_info.get("ready")),
        "version": api.app.version,
        "uptime_s": int(time.time()) - api._state["startup_ts"],
        "cortex": True,
        "reasoner": api._state.get("reasoner", "heuristic"),
        "llm_chain": api._state.get("llm_chain", []),
        "nexusflow": nf_info,
        "memory_path": api._state["memory_path"],
        "memory_backend": type(m).__name__,
        "memory": mem_stats,
        # 自主心跳：running=true 表示数字人在自主节拍；background = 多心跳摘要。
        "autonomy": api._heartbeat_cfg() | {
            "running": bool(api._state.get("heartbeat") is not None
                            and api._state["heartbeat"].running),
            "beat_count": int(getattr(api._state.get("heartbeat"), "beat_count", 0)),
            "background_personas": api._background_pids(),
            "background": {pid: {"running": bool(s.get("running")), "beat_count": int(s.get("beat_count", 0))}
                           for pid, s in api.background_heartbeats_snapshot().items()}},
        "tts": tts_info,
        "drive": {
            "rate_hz": api._drive_hub().rate_hz,
            "source": api._drive_hub().last_source,
            "viseme": True,
            "a2d": True,
        },
        # 关键结论提到最前面：上面 memory.by_* 四个统计桶有一千多字节，
        # 状态页想回答"现在到底用的什么引擎、为什么退了 Edge"得翻半天。
        "summary": _summary(
            tts_info, asr_info, backend, cfg_src, loaded_at, nf_info
        ),
    }

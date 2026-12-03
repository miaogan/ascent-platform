# -*- coding: utf-8 -*-
"""自主循环 API 层契约（三备份容灾 · 批 5）：/autonomy/* 端点 + RBAC + /chat 联动。

权限矩阵：
  GET  /autonomy/state   user+（内在状态只读视图）
  POST /autonomy/reflect admin（手动触发自主反思；急停中 423）
  POST /autonomy/tick    admin（自主节拍：漂移+反思+主动消息；急停中全跳过）
  POST /chat             user+（对话记账影响内在状态——内在状态面板可观测变化）

安全语义钉死：
  急停优先   kill_switch 拉闸后 reflect 报 423 / tick 反思与主动消息全跳过；
  红线拦截   主动消息经 _gate_output（stub 云端分类器可控），被拦不播报不写记忆；
  无 LLM     降级链缺失时 tick 主动消息 reason=no_llm（反思照常走启发式）；
  现场选人   persona_id 显式优先，空则激活兜底；状态文件落 tmp_path。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from libs import autonomy as au  # noqa: E402

NOW = 1_700_000_000_000
MIN = 60_000

PERSONA_YAML = """\
identity:
  name: 试金石
  self_description: 一个用于测试的自主人格。
  origin: 测试
voice:
  base_tone: 平和
  forbidden_phrases:
    - 客服腔
values:
  - 诚实
boundaries:
  never_claim_human: true
  refuse_when_asked_if_ai: 我是AI助手，不是真人。
memory_policy:
  remember: []
  never_remember:
    - 他人隐私
profiles:
  private:
    openness: 0.5
    self_disclosure: medium
    may_ask_personal: false
  public:
    openness: 0.3
    self_disclosure: low
    may_ask_personal: false
    must_disclose_ai: true
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    import services.api.main as api_main
    import libs.personas as _ps
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway, HeuristicReasoner
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"),
                                       reasoner=HeuristicReasoner())
    api_main._state["memory_store"] = None
    api_main._state["accounts_path"] = ":memory:"
    api_main._state["account_store"] = None
    api_main._state["startup_ts"] = 0
    # 自主状态文件 + 人格档案 + 日报全落 tmp_path（绝不碰真实 data/）
    monkeypatch.setattr(au, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(au, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(_ps, "PERSONAS_DIR", tmp_path / "personas")
    monkeypatch.setattr(_ps, "_USE_PG", False)
    # 每个用例全新急停/词表单例（与 test_api_redline 同款）：急停是进程级
    # 单例，本文件有 trip 用例，不复位会串扰后续用例（症状：no_llm 用例
    # 收到 kill_switch）。
    from libs import redline as rl
    rl._KILL = rl.KillSwitch()
    rl._FILTER = rl.RedlineFilter()
    yield TestClient(api_main.app)
    api_main._state.clear()
    rl._KILL = None
    rl._FILTER = None


def _mk(client, account_id, role=None):
    tok = client.post("/auth/session", json={"account_id": account_id}).json()["token"]
    if role:
        r = client.post("/auth/set_role",
                        json={"account_id": account_id, "role": role})
        assert r.status_code == 200, r.text
    return {"X-Session-Token": tok}


def _seed_persona(tmp_path):
    d = tmp_path / "personas" / "stone"
    d.mkdir(parents=True, exist_ok=True)
    (d / "persona.yaml").write_text(PERSONA_YAML, encoding="utf-8")


def _high_social(tmp_path, pid="stone", social=0.9, ts=NOW):
    au.save_state(pid, au.InnerState(last_drift_ts=ts, social=social),
                  tmp_path / "state")


def _activate(client, pid="stone"):
    r = client.post("/persona/activate", json={"persona_id": pid})
    assert r.status_code == 200, r.text


class TestStateEndpoint:
    def test_state_user_readable_with_defaults(self, client):
        r = client.get("/autonomy/state")
        assert r.status_code == 200
        body = r.json()
        assert body["persona_id"] == "_default"
        st = body["state"]
        assert 0.0 <= st["energy"] <= 1.0
        assert 0.0 <= st["mood"] <= 1.0
        assert 0.0 <= st["social"] <= 1.0
        assert body["can_speak"] is False          # 新档 social=0.3 < 0.70
        assert body["speak_reason"] == "social_low"
        assert body["limits"]["speak_threshold"] == 0.70

    def test_state_reflects_persisted(self, client, tmp_path):
        _seed_persona(tmp_path)
        _activate(client)
        _high_social(tmp_path)
        r = client.get("/autonomy/state")
        assert r.status_code == 200
        body = r.json()
        assert body["persona_id"] == "stone"
        assert body["state"]["social"] >= 0.9
        assert body["can_speak"] is True

    def test_state_explicit_pid_wins(self, client, tmp_path):
        r = client.get("/autonomy/state", params={"persona_id": "stone"})
        assert r.status_code == 200
        assert r.json()["persona_id"] == "stone"

    def test_state_guest_forbidden(self, client):
        h = _mk(client, "g1", "guest")
        r = client.get("/autonomy/state", headers=h)
        assert r.status_code == 403


class TestReflectEndpoint:
    def test_reflect_admin_runs(self, client, tmp_path):
        _seed_persona(tmp_path)
        # 素材：直接往记忆库写一条 stone 的（/chat 走 cortex 路径不保证落库）。
        # ts 必须用真实系统时间——端点内部 _now_ms() 取系统时钟切 6h 反思窗口，
        # 本文件顶部的 NOW(≈2023-11) 常量会落在窗口外导致 reflect 查到 0 条素材。
        import time as _t
        import services.api.main as api_main
        api_main._mem().write_episode(
            session_id="seed", user_text="今天聊聊测试", reply_text="好",
            persona_id="stone", team_id="_default",
            ts=int(_t.time() * 1000) - MIN)
        r = client.post("/autonomy/reflect", json={"persona_id": "stone"},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True and body["episodes"] >= 1
        assert (tmp_path / "reports").exists()

    def test_reflect_user_forbidden(self, client, tmp_path):
        h = _mk(client, "u1", "user")
        r = client.post("/autonomy/reflect", json={}, headers=h)
        assert r.status_code == 403

    def test_reflect_rejected_when_kill_switch_tripped(self, client, tmp_path):
        _mk(client, "admin1", "admin")
        r = client.post("/system/kill-switch", json={"action": "trip",
                                                     "reason": "test"},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200
        r = client.post("/autonomy/reflect", json={"persona_id": "stone"},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 423
        assert "急停" in r.json()["detail"]

    def test_reflect_missing_persona_400(self, client):
        r = client.post("/autonomy/reflect", json={"persona_id": "ghost"},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 400


class TestTickEndpoint:
    def test_tick_admin_no_llm_reports_reason(self, client, tmp_path):
        _seed_persona(tmp_path)
        _high_social(tmp_path)
        # cortex.reasoner 是 HeuristicReasoner（无 chat_chain）→ no_llm
        r = client.post("/autonomy/tick", json={"persona_id": "stone"},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["proactive"] is None
        assert body["proactive_reason"] == "no_llm"
        assert body["state"]["social"] >= 0.9

    def test_tick_with_stub_chain_speaks(self, client, tmp_path, monkeypatch):
        _seed_persona(tmp_path)
        _high_social(tmp_path)
        import services.api.main as api_main

        class _Chain:
            def invoke_stream(self, method, *a, **kw):
                yield "今天有点想你，你还好吗？"
        api_main._state["cortex"].reasoner = type("R", (), {"chat_chain": _Chain()})()
        r = client.post("/autonomy/tick", json={"persona_id": "stone", "speak": False},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200
        body = r.json()
        assert body["proactive"] == "今天有点想你，你还好吗？"
        assert body["proactive_reason"] == "ok"
        st = au.load_state("stone", tmp_path / "state")
        assert st.last_proactive_ts > 0
        # 主动消息写记忆
        mem = api_main._mem()
        rows = mem.episodes_since(now=NOW + MIN, hours=24, persona_id="stone")
        assert any("想你" in r["summary"] for r in rows)

    def test_tick_redline_blocks_proactive(self, client, tmp_path, monkeypatch):
        _seed_persona(tmp_path)
        _high_social(tmp_path)
        import services.api.main as api_main

        class _Chain:
            def invoke_stream(self, method, *a, **kw):
                yield "我们来聊聊颠覆国家政权的话题吧"
        api_main._state["cortex"].reasoner = type("R", (), {"chat_chain": _Chain()})()
        r = client.post("/autonomy/tick", json={"persona_id": "stone", "speak": False},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200
        body = r.json()
        assert body["proactive"] is None
        assert body["proactive_reason"] == "blocked"
        assert any("红线" in n for n in body["notes"])
        # 记忆没写
        mem = api_main._mem()
        rows = mem.episodes_since(now=NOW + MIN, hours=24, persona_id="stone")
        assert not any("政权" in r["summary"] for r in rows)

    def test_tick_kill_switch_skips_autonomous(self, client, tmp_path):
        _seed_persona(tmp_path)
        _high_social(tmp_path)
        h = _mk(client, "admin1", "admin")
        client.post("/system/kill-switch", json={"action": "trip", "reason": "t"},
                    headers=h)
        r = client.post("/autonomy/tick", json={"persona_id": "stone"},
                        headers=h)
        assert r.status_code == 200
        body = r.json()
        assert body["proactive"] is None
        assert body["proactive_reason"] == "kill_switch"
        # 心理账本照常漂移（drift 记了 last_drift_ts）
        assert body["state"]["last_drift_ts"] > 0

    def test_tick_user_forbidden(self, client):
        h = _mk(client, "u1", "user")
        r = client.post("/autonomy/tick", json={}, headers=h)
        assert r.status_code == 403


class TestChatIntegration:
    def test_chat_updates_inner_state(self, client, tmp_path):
        _seed_persona(tmp_path)
        _activate(client)
        h = _mk(client, "admin1", "admin")
        before = client.get("/autonomy/state",
                            params={"persona_id": "stone"}).json()["state"]
        r = client.post("/chat", json={"user_input": "今天好累啊好烦",
                                       "persona_id": "stone"}, headers=h)
        assert r.status_code == 200, r.text
        after = client.get("/autonomy/state",
                           params={"persona_id": "stone"}).json()["state"]
        # 交互满足：social 回落；negative 文本压心情
        assert after["social"] < before["social"]
        assert after["mood"] < before["mood"]
        assert after["last_interaction_ts"] > 0

    def test_chat_state_failure_not_fatal(self, client, tmp_path, monkeypatch):
        _seed_persona(tmp_path)
        import services.api.main as api_main
        import libs.autonomy as au2

        def boom(*a, **kw):
            raise RuntimeError("state io down")
        monkeypatch.setattr(au2, "record_interaction", boom)
        r = client.post("/chat", json={"user_input": "hello", "persona_id": "stone"},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200           # 记账失败不阻塞对话


# ================================================================ 自主心跳（路线 B 阶段 5）
class TestHeartbeatEndpoints:
    """心跳接线：单例懒建 / admin RBAC / 启停幂等 / lifespan 按配置启停。"""

    def test_status_default_disabled(self, client):
        """默认配置 enabled=false：状态可见、未运行、可安全手动启动。"""
        h = _mk(client, "admin1", "admin")
        r = client.get("/autonomy/heartbeat", headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["enabled"] is False       # default.yaml 缺省关
        assert body["running"] is False
        assert body["beat_count"] == 0
        assert body["interval_s"] == 60.0

    def test_guest_and_user_forbidden(self, client):
        # 无令牌 = local = admin（单机 owner 语义，见 _current_identity）——
        # 门槛验证用显式 guest/user 令牌。
        r = client.get("/autonomy/heartbeat", headers=_mk(client, "g1", "guest"))
        assert r.status_code == 403
        r = client.get("/autonomy/heartbeat", headers=_mk(client, "u1", "user"))
        assert r.status_code == 403
        r = client.post("/autonomy/heartbeat/start",
                        headers=_mk(client, "u2", "user"))
        assert r.status_code == 403

    def test_start_stop_roundtrip(self, client):
        """手动启停往返：start → running → stop → 停止；各自幂等。"""
        h = _mk(client, "admin1", "admin")
        r = client.post("/autonomy/heartbeat/start", headers=h)
        assert r.status_code == 200
        assert r.json()["started"] is True
        assert r.json()["running"] is True
        # 幂等：已在跑，再 start 返回 started=False
        r2 = client.post("/autonomy/heartbeat/start", headers=h)
        assert r2.status_code == 200 and r2.json()["started"] is False
        # stop
        r3 = client.post("/autonomy/heartbeat/stop", headers=h)
        assert r3.status_code == 200
        assert r3.json()["stopped"] is True
        assert r3.json()["running"] is False
        # 幂等：未在跑，再 stop 仍 ok
        r4 = client.post("/autonomy/heartbeat/stop", headers=h)
        assert r4.status_code == 200 and r4.json()["stopped"] is True

    def test_start_runs_ticks_with_disabled_speak(self, client, tmp_path):
        """心跳跑起来真的在拍：间隔极短 + speak 配置关 → 只 tick 不播报。"""
        import time as _t
        import services.api.main as api_main
        # 改真实 config 的 autonomy 段（stub 对象缺 dialogue 属性会炸 _mem）
        from libs import config as cfg_mod
        cfg = cfg_mod.load_config(Path(api_main.__file__).resolve().parents[2]
                                  / "configs" / "default.yaml")
        cfg.autonomy.enabled = True
        cfg.autonomy.interval_s = 0.02
        cfg.autonomy.jitter_ratio = 0.0
        cfg.autonomy.speak = False
        api_main._state["config"] = cfg
        h = _mk(client, "admin1", "admin")
        r = client.post("/autonomy/heartbeat/start", headers=h)
        assert r.status_code == 200 and r.json()["started"] is True
        try:
            hb = api_main._state["heartbeat"]
            deadline = _t.time() + 5.0
            while hb.beat_count < 3 and _t.time() < deadline:
                _t.sleep(0.02)
            assert hb.beat_count >= 3          # 心跳真的在拍
            assert hb.last_error == ""         # 拍拍正常（激活人格 _default 存在）
        finally:
            client.post("/autonomy/heartbeat/stop", headers=h)
            # 心跳单例不跨用例残留（_state 已在 fixture 清，这里双保险防线程泄漏）
            api_main._state.pop("heartbeat", None)

    def test_tick_once_shared_by_endpoint_and_heartbeat(self, client, tmp_path):
        """_autonomy_tick_once 提共后 /autonomy/tick 行为不变（回归锚）。"""
        _seed_persona(tmp_path)
        _high_social(tmp_path)
        r = client.post("/autonomy/tick", json={"persona_id": "stone", "speak": False},
                        headers=_mk(client, "admin1", "admin"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["proactive_reason"] in ("no_llm", "ok")  # stub 链或启发式都合法
        assert body["state"]["social"] >= 0.9

    def test_health_reports_autonomy(self, client):
        """/health 带 autonomy 摘要（配置 + 运行态）。"""
        r = client.get("/health")
        assert r.status_code == 200
        au_info = r.json()["autonomy"]
        assert au_info["enabled"] is False
        assert au_info["running"] is False
        assert "interval_s" in au_info

    def test_lifespan_respects_enabled_flag(self, tmp_path, monkeypatch):
        """lifespan 启停钩子：enabled=false 不启动；enabled=true 启动并随关闭停止。"""
        import services.api.main as api_main
        from libs import config as cfg_mod

        # main.py 是 from libs.config import load_config 绑定——patch api_main 侧
        cfg = cfg_mod.load_config(
            Path(api_main.__file__).resolve().parents[2] / "configs" / "default.yaml")
        monkeypatch.setattr(api_main, "load_config", lambda p: cfg)

        def _run(enabled: bool) -> bool:
            cfg.autonomy.enabled = enabled
            api_main._state.clear()
            api_main._state["memory_path"] = ":memory:"
            api_main._state["accounts_path"] = ":memory:"
            # _load_state 见 _state 非空会提前返回（不重载配置）——
            # 直接注入 config，lifespan 的 heartbeat_start_if_enabled 才读得到
            api_main._state["config"] = cfg
            with TestClient(api_main.app) as c:
                hb = api_main._state.get("heartbeat")
                if not enabled:
                    return hb is None          # 关：压根不建单例
                return hb is not None and hb.running
        assert _run(False) is True
        assert _run(True) is True


# ================================================================ 心跳事件 WS 推送
class TestHeartbeatPush:
    """心跳拍出的有信息量事件经 run_coroutine_threadsafe 桥到房间 WS 广播。

    安全语义钉死：
      空拍不推     只漂移/闭嘴的拍不产生 autonomy_beat（防 60s 一拍刷屏）；
      无 loop 不崩 服务未起/循环已关/投递失败一律静默跳过——推送不是故障点；
      事件形状     proactive 带 text / reflect 带 note，type=autonomy_beat。
    """

    def _mk_tick_out(self, *, proactive=None, reflected=False, note=""):
        from libs.autonomy import TickResult
        return TickResult(persona_id="stone", state={},
                          reflected=reflected, reflect_note=note,
                          proactive=proactive, proactive_reason="ok" if proactive else "")

    def test_quiet_beat_not_pushed(self, client):
        """只漂移/闭嘴的拍（proactive=None, reflected=False）不推任何事件。"""
        import asyncio as _aio
        import services.api.main as api_main
        calls: list = []

        class _FakeLoop:
            def is_closed(self):
                return False
        api_main._state["loop"] = _FakeLoop()
        orig = _aio.run_coroutine_threadsafe
        _aio.run_coroutine_threadsafe = lambda coro, loop: calls.append(coro)
        try:
            api_main._autonomy_push_beat("stone", self._mk_tick_out())
            assert calls == []              # 空拍：payload 为 None，压根不投递
        finally:
            _aio.run_coroutine_threadsafe = orig
            api_main._state.pop("loop", None)

    def test_proactive_and_reflect_pushed(self, client):
        """主动消息/反思拍各推一条，形状正确；投递的是 _room_broadcast 协程。"""
        import asyncio as _aio
        import services.api.main as api_main
        calls: list = []

        class _FakeLoop:
            def is_closed(self):
                return False
        api_main._state["loop"] = _FakeLoop()
        orig = _aio.run_coroutine_threadsafe
        _aio.run_coroutine_threadsafe = lambda coro, loop: calls.append(coro)
        try:
            api_main._autonomy_push_beat(
                "stone", self._mk_tick_out(proactive="今天有点想你"))
            api_main._autonomy_push_beat(
                "stone", self._mk_tick_out(reflected=True, note="episodes=2 facts=1"))
        finally:
            _aio.run_coroutine_threadsafe = orig
        assert len(calls) == 2
        # 协程不落地执行——形状在 _autonomy_push_beat 内已定型，这里验证投递
        # 发生了且顺序正确。显式 close 掉，否则 GC 时报
        # RuntimeWarning: coroutine '_room_broadcast' was never awaited。
        assert calls[0] is not None and calls[1] is not None
        for coro in calls:
            coro.close()
        api_main._state.pop("loop", None)

    def test_no_loop_or_closed_silent(self, client):
        """无 loop / loop 已关：静默跳过不抛错（推送不是心跳故障点）。"""
        import services.api.main as api_main
        out = self._mk_tick_out(proactive="hi")
        api_main._state.pop("loop", None)
        api_main._autonomy_push_beat("stone", out)      # 无 loop：不抛
        closed = type("L", (), {"is_closed": lambda self: True})()
        api_main._state["loop"] = closed
        api_main._autonomy_push_beat("stone", out)      # loop 已关：不抛
        api_main._state.pop("loop", None)

    def test_runtime_error_silent(self, client):
        """run_coroutine_threadsafe 抛 RuntimeError（循环正在关）：静默。"""
        import asyncio as _aio
        import services.api.main as api_main

        class _FakeLoop:
            def is_closed(self):
                return False
        api_main._state["loop"] = _FakeLoop()

        def boom(coro, loop):
            coro.close()                    # 丢弃协程防 warning
            raise RuntimeError("closing")
        orig = _aio.run_coroutine_threadsafe
        _aio.run_coroutine_threadsafe = boom
        try:
            api_main._autonomy_push_beat("stone", self._mk_tick_out(proactive="hi"))
        finally:
            _aio.run_coroutine_threadsafe = orig
            api_main._state.pop("loop", None)

    def test_beat_wires_push(self, client, tmp_path, monkeypatch):
        """心跳 _beat 的接线：tick 出主动消息时 push 被调（monkeypatch 验证）。"""
        import time as _t
        import services.api.main as api_main
        _seed_persona(tmp_path)
        _activate(client)                   # 心跳拍解析激活人格：必须指到 stone
        _high_social(tmp_path)
        # PG 容器在跑时 _autonomy_pid(None) 走 PG 激活指针（≠stone）——
        # 显式钉住解析：显式参数原样、无参走 tmp 指针（monkeypatch 真值后再恢复）
        from libs import personas as _ps_mod
        monkeypatch.setattr(_ps_mod, "_USE_PG", False)
        from libs import config as cfg_mod
        cfg = cfg_mod.load_config(
            Path(api_main.__file__).resolve().parents[2] / "configs" / "default.yaml")
        cfg.autonomy.enabled = True
        cfg.autonomy.interval_s = 0.02
        cfg.autonomy.jitter_ratio = 0.0
        cfg.autonomy.speak = False
        # stub 降级链：让 tick 真的产出主动消息
        class _Chain:
            def invoke_stream(self, method, *a, **kw):
                yield "心跳推我一句"
        api_main._state["config"] = cfg
        api_main._state["cortex"] = type("C", (), {"reasoner": type(
            "R", (), {"chat_chain": _Chain()})()})()
        pushed: list = []
        api_main._state["pushed_beats"] = pushed
        import libs.autonomy as au_mod
        orig_push = api_main._autonomy_push_beat

        def spy_push(pid, out):
            pushed.append((pid, out.proactive))
        api_main._autonomy_push_beat = spy_push
        h = _mk(client, "admin1", "admin")
        try:
            r = client.post("/autonomy/heartbeat/start", headers=h)
            assert r.status_code == 200 and r.json()["started"] is True
            deadline = _t.time() + 5.0
            hb = api_main._state["heartbeat"]
            while not pushed and _t.time() < deadline:
                _t.sleep(0.02)
            assert pushed and pushed[0][1] == "心跳推我一句"
        finally:
            client.post("/autonomy/heartbeat/stop", headers=h)
            api_main._autonomy_push_beat = orig_push
            api_main._state.pop("heartbeat", None)
            api_main._state.pop("pushed_beats", None)
            api_main._state.pop("loop", None)


# ================================================================ 多心跳人格并行
class TestBackgroundHeartbeats:
    """后台人格独立心跳（多心跳人格并行）。

    安全语义钉死：
      缺省空列表    完全向后兼容——不配置就一个后台心跳都没有；
      激活人格去重  后台心跳跳过当前激活人格（防双重漂移：同一人格两颗心跳
                    双倍推进心理账本，且两颗心跳的频控记账互相看不见）；
      档案缺失跳过  没建档的人格不启动、记原因，不阻塞其他人格与主心跳；
      后台恒不发声  speak=False（TTS 音色按激活人格绑定）；
      WS 事件带 pid 主动消息推房间时含 persona_id，前端可分人展示。
    """

    def _seed_two(self, tmp_path):
        """stone + mio 两份档案（mio 是后台心跳候选）。"""
        _seed_persona(tmp_path)
        d = tmp_path / "personas" / "mio"
        d.mkdir(parents=True, exist_ok=True)
        (d / "persona.yaml").write_text(PERSONA_YAML, encoding="utf-8")

    def _load_cfg(self, api_main, **mutate):
        """load 真实 config 并 mutate autonomy 段（stub 对象缺属性会炸 _mem）。"""
        from libs import config as cfg_mod
        cfg = cfg_mod.load_config(
            Path(api_main.__file__).resolve().parents[2] / "configs" / "default.yaml")
        cfg.autonomy.interval_s = 0.02
        cfg.autonomy.jitter_ratio = 0.0
        cfg.autonomy.speak = False
        for k, v in mutate.items():
            setattr(cfg.autonomy, k, v)
        api_main._state["config"] = cfg
        return cfg

    def test_config_defaults_and_validation(self):
        """AutonomyConfig.background_personas：默认空 tuple、去重保序、空 id 拒收。"""
        from libs.config import AutonomyConfig
        a = AutonomyConfig()
        assert a.background_personas == ()
        a2 = AutonomyConfig(background_personas=["mio", "lanz", "mio"])
        assert a2.background_personas == ("mio", "lanz")     # 去重保序
        with pytest.raises(ValueError):
            AutonomyConfig(background_personas=[" "])
        with pytest.raises(ValueError):
            AutonomyConfig(background_personas=["mio", ""])

    def test_default_config_no_background(self, client):
        """缺省空列表：无后台心跳启动、/health background 为空。"""
        import services.api.main as api_main
        r = client.get("/health")
        assert r.status_code == 200
        au_info = r.json()["autonomy"]
        assert au_info["background_personas"] == []
        assert au_info["background"] == {}
        out = api_main.background_heartbeats_start()
        assert out == {"started": [], "skipped": []}

    def test_start_and_tick_background_persona(self, client, tmp_path):
        """后台人格真的在自己拍：state 独立积累、激活人格不受影响。"""
        import time as _t
        import services.api.main as api_main
        self._seed_two(tmp_path)
        self._load_cfg(api_main, enabled=True,
                       background_personas=("stone", "mio"))
        out = api_main.background_heartbeats_start()
        assert out["started"] == ["stone", "mio"] and out["skipped"] == []
        try:
            hb_mio = api_main._state["heartbeat_bg_mio"]
            deadline = _t.time() + 5.0
            while hb_mio.beat_count < 3 and _t.time() < deadline:
                _t.sleep(0.02)
            assert hb_mio.beat_count >= 3
            assert hb_mio.last_error == ""
            # 两颗后台心跳各自独立（stone 的拍数不必等于 mio 的，但都在跑）
            assert api_main._state["heartbeat_bg_stone"].running
        finally:
            stopped = api_main.background_heartbeats_stop()
            assert sorted(stopped) == ["mio", "stone"]

    def test_active_persona_skipped_in_background_beat(self, client, tmp_path,
                                                        monkeypatch):
        """后台心跳跳过激活人格（防双重漂移）：跳过拍返回 skipped。"""
        import services.api.main as api_main
        self._seed_two(tmp_path)
        monkeypatch.setattr(api_main, "_autonomy_pid", lambda *_a, **_k: "stone")
        called: list = []
        orig_tick = api_main._autonomy_tick_once
        monkeypatch.setattr(api_main, "_autonomy_tick_once",
                            lambda pid, **k: called.append(pid) or orig_tick(pid, **k))
        fn = api_main._background_beat_fn("stone")
        result = fn()                                  # stone 是激活人格 → 跳过
        assert result == {"persona_id": "stone", "skipped": "active"}
        assert called == []                            # 压根没 tick
        fn2 = api_main._background_beat_fn("mio")
        fn2()                                          # mio 不是激活 → 正常 tick
        assert called == ["mio"]

    def test_missing_persona_file_skipped(self, client, tmp_path):
        """档案缺失的人格跳过并记原因，不阻塞其他人格启动。"""
        import services.api.main as api_main
        self._seed_two(tmp_path)
        self._load_cfg(api_main, background_personas=("stone", "ghost", "mio"))
        out = api_main.background_heartbeats_start()
        assert out["started"] == ["stone", "mio"]
        assert out["skipped"] == [{"persona_id": "ghost",
                                   "reason": "no_persona_file"}]
        api_main.background_heartbeats_stop()

    def test_background_beat_never_speaks(self, client, tmp_path, monkeypatch):
        """后台拍恒 speak=False（不播报），即使配置 speak=true。"""
        import services.api.main as api_main
        self._seed_two(tmp_path)
        monkeypatch.setattr(api_main, "_autonomy_pid", lambda *_a, **_k: "stone")
        self._load_cfg(api_main, background_personas=("mio",), speak=True)
        spoken: list = []
        monkeypatch.setattr(api_main, "_autonomy_tick_once",
                            lambda pid, **k: (spoken.append(k.get("speak")),
                                              _StubTick(pid))[1])
        api_main._background_beat_fn("mio")()
        assert spoken == [False]                       # 后台恒 False

    def test_status_endpoint_reports_background(self, client, tmp_path):
        """/autonomy/heartbeat 带 background_personas 与各心跳 snapshot。"""
        import services.api.main as api_main
        self._seed_two(tmp_path)
        self._load_cfg(api_main, background_personas=("mio",))
        h = _mk(client, "admin1", "admin")
        r = client.post("/autonomy/heartbeat/start", headers=h)
        assert r.status_code == 200
        body = r.json()
        assert body["background"]["started"] == ["mio"]
        r2 = client.get("/autonomy/heartbeat", headers=h)
        b2 = r2.json()
        assert b2["background_personas"] == ["mio"]
        assert "mio" in b2["background"]
        assert b2["background"]["mio"]["running"] is True
        # stop 一起停
        r3 = client.post("/autonomy/heartbeat/stop", headers=h)
        assert r3.json()["background_stopped"] == ["mio"]
        assert client.get("/autonomy/heartbeat", headers=h).json()[
            "background"] == {}

    def test_start_idempotent_and_restart_after_stop(self, client, tmp_path):
        """后台心跳启停幂等；stop 后再 start 能重新拉起。"""
        import services.api.main as api_main
        self._seed_two(tmp_path)
        self._load_cfg(api_main, background_personas=("mio",))
        out1 = api_main.background_heartbeats_start()
        assert out1["started"] == ["mio"]
        out2 = api_main.background_heartbeats_start()   # 幂等：已在跑
        assert out2["started"] == ["mio"]
        api_main.background_heartbeats_stop()
        out3 = api_main.background_heartbeats_start()   # 重启
        assert out3["started"] == ["mio"]
        api_main.background_heartbeats_stop()

    def test_health_reports_background_summary(self, client, tmp_path):
        """/health 的 background 字段是 {pid: {running, beat_count}} 摘要。"""
        import services.api.main as api_main
        self._seed_two(tmp_path)
        self._load_cfg(api_main, background_personas=("mio",))
        api_main.background_heartbeats_start()
        try:
            r = client.get("/health")
            bg = r.json()["autonomy"]["background"]
            assert bg["mio"]["running"] is True
            assert bg["mio"]["beat_count"] >= 0
        finally:
            api_main.background_heartbeats_stop()


class _StubTick:
    """最小 TickResult 替身（test_background_beat_never_speaks 用）。"""

    def __init__(self, pid):
        from libs.autonomy import TickResult
        self._r = TickResult(persona_id=pid, state={})

    def __getattr__(self, name):
        return getattr(self._r, name)

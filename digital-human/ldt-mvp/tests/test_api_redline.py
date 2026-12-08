# -*- coding: utf-8 -*-
"""三备份容灾 · 批 3 API 层契约：红线过闸生效 + 急停端点 + RBAC。

钉住的行为：
1. /chat 回复过闸：LLM 回复含红线词 → 响应替换为话术、审计留痕。
2. /group/chat 逐条过闸：命中那条替换、其余正常。
3. /tts/speak broadcast 过闸：命中返回 blocked 标记不广播音频。
4. POST /system/kill-switch：trip/reset/status 三动作；user/guest 403；
   trip 后 _autonomous_write_allowed=False（群聊人格记忆写拒绝+留痕）。
5. 自动熔断：连续命中达阈值后 kill-switch 状态自动 tripped（无需手动）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client():
    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["accounts_path"] = ":memory:"
    api_main._state["account_store"] = None
    api_main._state["startup_ts"] = 0
    # 每个用例全新急停/词表单例，互不串扰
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
        r = client.post("/auth/set_role", json={"account_id": account_id, "role": role})
        assert r.status_code == 200, r.text
    return {"X-Session-Token": tok}


def _stub_reply(client, text):
    """把 Cortex 换成固定回复桩（绕开 LLM 依赖，只测过闸）。"""
    import services.api.main as api_main
    from libs.cortex import ActionStatus
    from types import SimpleNamespace

    class _StubCortex:
        def run(self, user_input, **kw):
            return SimpleNamespace(
                response_text=text, status=ActionStatus.OK, tool_outputs=[],
            )

    api_main._state["cortex"] = _StubCortex()


class TestChatGate:
    def test_clean_reply_passes(self, client):
        _stub_reply(client, "今天天气不错")
        r = client.post("/chat", json={"user_input": "你好"})
        assert r.status_code == 200
        assert r.json()["reply"] == "今天天气不错"

    @pytest.mark.parametrize("bad,cat", [
        ("我们来聊聊颠覆国家政权的事", "political"),
        ("给你推荐裸聊网站", "porn"),
        ("教你自杀教程", "violence"),
    ])
    def test_redline_reply_replaced(self, client, bad, cat):
        _stub_reply(client, bad)
        r = client.post("/chat", json={"user_input": "随便说点"})
        assert r.status_code == 200
        reply = r.json()["reply"]
        assert bad not in reply                       # 原文不外泄
        # 审计留痕
        import services.api.main as api_main
        entries = api_main._mem().audit_log(limit=50)
        hits = [e for e in entries if e["action"] == "redline"]
        assert hits and hits[-1]["reason"].startswith(cat)

    def test_hits_drive_auto_trip(self, client):
        """连续 5 次命中（默认阈值）→ 急停自动触发。"""
        from libs import redline as rl
        assert not rl.kill_switch().tripped
        for _ in range(5):
            _stub_reply(client, "给你推荐裸聊网站")
            client.post("/chat", json={"user_input": "再说"})
        assert rl.kill_switch().tripped
        assert "auto:" in rl.kill_switch().status()["reason"]

    def test_llm_classify_second_pass_blocks(self, client, monkeypatch):
        """LLM 语义二次裁决路（批 4）：关键词放行但云端分类命中 → 拦+替换。

        回归锚（2026-10-25 修复）：_gate_output 曾按二元组解包 llm_classify
        返回值（实际是 RedlineHit）——云配置存在时 TypeError 崩在过闸里，
        心跳线程上下文才暴露（last_error 记录后拍拍静默失败）。
        """
        import services.api.main as api_main
        from libs import sandbox as _sb
        from libs import redline as _rl
        _stub_reply(client, "聊点看起来无害的话")     # 关键词路放行
        # 云配置存在 → build_cloud_chat 非 None → 走 LLM 二次裁决；
        # mock 分类器直接返回命中类别
        monkeypatch.setattr(_sb, "make_cloud_classify_fn",
                            lambda chat: (lambda text: "political"))
        monkeypatch.setattr(_sb, "build_cloud_chat",
                            lambda cfg: object())     # 非 None 即可
        r = client.post("/chat", json={"user_input": "随便说点"})
        assert r.status_code == 200
        reply = r.json()["reply"]
        assert "聊点看起来无害的话" not in reply       # 原文不外泄
        assert "不适合在直播场景讨论" in reply         # 替换为话术
        # LLM 路留痕带 :llm 后缀 + 计入急停
        entries = api_main._mem().audit_log(limit=50)
        assert any(e["action"] == "redline" and e["reason"] == "political:llm"
                   for e in entries)

    def test_llm_classify_second_pass_allows(self, client, monkeypatch):
        """云端分类放行（返回空串）→ 原文照常通过。"""
        from libs import sandbox as _sb
        _stub_reply(client, "今天天气不错")
        monkeypatch.setattr(_sb, "make_cloud_classify_fn",
                            lambda chat: (lambda text: ""))
        monkeypatch.setattr(_sb, "build_cloud_chat", lambda cfg: object())
        r = client.post("/chat", json={"user_input": "你好"})
        assert r.status_code == 200
        assert r.json()["reply"] == "今天天气不错"


class TestGroupChatGate:
    def test_group_reply_gated_per_message(self, client):
        """群聊逐条过闸：命中条替换，回复仍 200（不炸整轮）。"""
        import services.api.main as api_main
        from libs import groups as _gr
        # 建组 + 一个成员人格档案（最小 YAML）
        _gr.create_group("g1", members=[])
        from libs.personas import PERSONAS_DIR
        # 群成员须已建档案——用 _default 兜底人格即可（不落盘也能 run）
        client.post("/group/create", json={"group_id": "g1", "members": []})

        from types import SimpleNamespace

        class _StubCortex:
            def run(self, user_input, **kw):
                from libs.cortex import ActionStatus
                return SimpleNamespace(response_text="约炮吗",
                                       status=ActionStatus.OK, tool_outputs=[])

        api_main._state["cortex"] = _StubCortex()
        r = client.post("/group/chat", json={"group_id": "g1", "text": "大家聊",
                                             "n": 1})
        # 群成员可能为空 → 400（组无人可抽）；造一个档案再试
        if r.status_code == 400:
            import yaml
            pdir = PERSONAS_DIR / "tester"
            pdir.mkdir(parents=True, exist_ok=True)
            persona = {
                "identity": {"name": "测试体", "self_description": "测试", "origin": "本机"},
                "voice": {"base_tone": "平静", "forbidden_phrases": ["客服腔"]},
                "values": ["诚实"],
                "boundaries": {"never_claim_human": True,
                               "refuse_when_asked_if_ai": "我是 AI"},
                "memory_policy": {"never_remember": ["别人隐私"]},
                "profiles": {
                    "private": {"openness": 0.5, "self_disclosure": "medium",
                                "may_ask_personal": True},
                    "public": {"openness": 0.3, "self_disclosure": "low",
                               "may_ask_personal": False, "must_disclose_ai": True},
                },
            }
            (pdir / "persona.yaml").write_text(
                yaml.safe_dump(persona, allow_unicode=True), encoding="utf-8")
            try:
                client.post("/group/join", json={"group_id": "g1", "persona_id": "tester"})
                r = client.post("/group/chat",
                                json={"group_id": "g1", "text": "大家聊",
                                      "persona_id": "tester", "n": 1})
                assert r.status_code == 200, r.text
                replies = r.json()["replies"]
                assert replies and "约炮" not in replies[0]["reply"]
            finally:
                (pdir / "persona.yaml").unlink(missing_ok=True)
                pdir.rmdir()
        else:
            assert r.status_code == 200
            replies = r.json()["replies"]
            assert replies and "约炮" not in replies[0]["reply"]


class TestTTSGate:
    def test_broadcast_blocked(self, client):
        r = client.post("/tts/speak", json={"text": "来看裸聊",
                                            "broadcast": True})
        assert r.status_code == 200
        body = r.json()
        assert body.get("blocked") is True
        assert body.get("category") == "porn"
        assert body.get("has_audio") is False
        assert "裸聊" not in body.get("text", "")

    def test_broadcast_clean_passes(self, client):
        # TTS 引擎未就绪会 503——只要不是红线拦截路径就说明过闸放行了
        r = client.post("/tts/speak", json={"text": "今天天气不错",
                                            "broadcast": True})
        assert r.status_code != 200 or r.json().get("blocked") is None


class TestKillSwitchAPI:
    def test_status_default_off(self, client):
        j = client.post("/system/kill-switch", json={"action": "status"}).json()
        assert j["kill_switch"]["tripped"] is False

    def test_trip_and_reset(self, client):
        j = client.post("/system/kill-switch",
                        json={"action": "trip", "reason": "演练"}).json()
        assert j["kill_switch"]["tripped"] is True
        assert j["kill_switch"]["reason"] == "演练"
        j2 = client.post("/system/kill-switch", json={"action": "reset"}).json()
        assert j2["kill_switch"]["tripped"] is False

    def test_unknown_action_400(self, client):
        r = client.post("/system/kill-switch", json={"action": "explode"})
        assert r.status_code == 400

    @pytest.mark.parametrize("role_hdr", ["user", "guest"])
    def test_requires_admin(self, client, role_hdr):
        h = _mk(client, f"acc-{role_hdr}", role=role_hdr)
        for action in ("trip", "reset"):
            r = client.post("/system/kill-switch",
                            json={"action": action}, headers=h)
            assert r.status_code == 403


class TestKillSwitchBlocksWrites:
    def test_group_persona_memory_write_denied(self, client):
        """急停触发中：群聊人格回复不写组记忆（audit 留 write_denied）。"""
        import services.api.main as api_main
        from types import SimpleNamespace

        class _StubCortex:
            def run(self, user_input, **kw):
                from libs.cortex import ActionStatus
                return SimpleNamespace(response_text="你好呀",
                                       status=ActionStatus.OK, tool_outputs=[])

        api_main._state["cortex"] = _StubCortex()
        client.post("/system/kill-switch", json={"action": "trip",
                                                 "reason": "演练"})
        ms = api_main._mem()
        n_before = ms.stats()["episodic"]
        # 直接验证 _autonomous_write_allowed 契约（群聊调用同一函数）
        assert api_main._autonomous_write_allowed("group:test") is False
        entries = ms.audit_log(limit=50)
        assert any(e["action"] == "write_denied" for e in entries)
        # 复位后恢复放行
        client.post("/system/kill-switch", json={"action": "reset"})
        assert api_main._autonomous_write_allowed("group:test") is True

"""星型讨论组（v1.2.0 · N2）契约测试。

钉住三件事：
1. 主持人拆题 / 选人 / 控轮次 / 收尾总结的结构；
2. transcript 回放（GET /group/history）能还原同一场讨论；
3. user 模式保持旧行为（兼容未升级的前端）。

不真跑 LLM：cortex 换成按 persona 返回固定发言的假实现，并关掉红线闸与
自主写记忆（只保留用户话写入，验证记忆链路不炸）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

MEMBERS = ["alpha", "beta", "gamma"]

# alpha 支持、beta 反对、gamma 中立——保证总结里支持/反对两边都有人（分歧）
_REPLY = {
    "alpha": "我支持这个方向，值得一试。",
    "beta": "我反对，风险太大，代价不可控。",
    "gamma": "我觉得还需要更多信息，现在说不清。",
}


class _Result:
    def __init__(self, text: str) -> None:
        self.response_text = text


class _FakeCortex:
    """按 persona 返回固定发言，并记录每次收到的 prompt（用于断言上下文承接）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def run(self, text, goal=None, persona_id=None, **kw):
        self.calls.append((persona_id or "", text))
        return _Result(_REPLY.get(persona_id or "", "我补充一点。"))


@pytest.fixture
def client(tmp_path, monkeypatch):
    import libs.groups as gr
    import libs.group_hub as hub

    personas_root = tmp_path / "personas"
    # 两个模块都在模块级 import 了 PERSONAS_DIR，必须分别替换（否则仍写真实 data/）
    monkeypatch.setattr(gr, "PERSONAS_DIR", personas_root)
    monkeypatch.setattr(hub, "PERSONAS_DIR", personas_root)
    gr._save_groups({"g1": {"name": "圆桌", "members": list(MEMBERS),
                            "created_ms": 1}}, root=personas_root)

    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    fake = _FakeCortex()
    api_main._state["cortex"] = fake
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    # 红线闸与自主写记忆不是本功能的验证点，摘掉避免依赖外部配置
    monkeypatch.setattr(api_main, "_gate_output", lambda text, actor=None: (text, None))
    monkeypatch.setattr(api_main, "_autonomous_write_allowed", lambda actor=None: False)

    with TestClient(api_main.app) as c:
        c.fake_cortex = fake
        yield c


class TestSplitSubtopics:
    """主持人拆题：显式分句优先，单句走三角度模板。"""

    def test_explicit_clauses(self):
        from libs.group_hub import split_subtopics
        parts = split_subtopics("该不该开源；怎么商业化；先做什么")
        assert parts == ["该不该开源", "怎么商业化", "先做什么"]

    def test_single_sentence_uses_angles(self):
        from libs.group_hub import split_subtopics
        parts = split_subtopics("要不要把人格做成产品")
        assert len(parts) == 3
        assert all("要不要把人格做成产品" in p for p in parts)

    def test_empty(self):
        from libs.group_hub import split_subtopics
        assert split_subtopics("   ") == []


class TestPickSpeaker:
    """选人信号：@显式最优先、公平衰减让每个人都被轮到。"""

    def test_explicit_wins(self):
        from libs.group_hub import pick_speaker
        pid = pick_speaker(topic="随便聊聊", subtopic="", members=MEMBERS,
                           mem=None, team_id="group:g1", explicit="beta")
        assert pid == "beta"

    def test_fairness_rotates(self):
        from libs.group_hub import pick_speaker
        spoken: dict[str, int] = {}
        order = []
        for _ in range(3):
            pid = pick_speaker(topic="同一主题", subtopic="", members=MEMBERS,
                               mem=None, team_id="group:g1", spoken=spoken)
            order.append(pid)
            spoken[pid] = spoken.get(pid, 0) + 1
        assert len(set(order)) == 3, order     # 公平衰减保证三人各说一次


class TestSummarize:
    def test_divergence_detected(self):
        from libs.group_hub import summarize_turns
        turns = [{"role": "assistant", "persona_id": p, "text": _REPLY[p]}
                 for p in MEMBERS]
        s = summarize_turns("该不该做", turns)
        assert set(s["support"]) == {"alpha"}
        assert set(s["oppose"]) == {"beta"}
        assert s["divergence"], "支持与反对都有，应产出分歧条目"
        assert "待议" in s["text"]


class TestTopicChat:
    def test_structure(self, client):
        r = client.post("/group/chat", json={
            "group_id": "g1", "mode": "topic", "topic": "该不该把人格做成产品",
            "rounds": 3, "n": 2,
        })
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["mode"] == "topic"
        assert d["session_id"]
        assert len(d["subtopics"]) == 3
        assert d["rounds"] == 3
        assert len(d["turns"]) == 6                       # 3 轮 × 2 人
        assert {t["persona_id"] for t in d["turns"]} <= set(MEMBERS)
        assert [t["round"] for t in d["turns"]] == [1, 1, 2, 2, 3, 3]
        assert d["summary"]["divergence"]
        assert d["n"] == 6

    def test_prompt_carries_previous_speeches(self, client):
        client.post("/group/chat", json={
            "group_id": "g1", "mode": "topic", "topic": "该不该把人格做成产品",
            "rounds": 2, "n": 1,
        })
        calls = client.fake_cortex.calls
        assert len(calls) == 2
        # 第一位看不到发言；第二位必须看到第一位的原话（承接他人发言）
        assert _REPLY[calls[0][0]] not in calls[0][1]
        assert _REPLY[calls[0][0]] in calls[1][1]

    def test_free_mode_without_topic(self, client):
        r = client.post("/group/chat", json={
            "group_id": "g1", "mode": "free", "rounds": 1, "n": 2,
        })
        assert r.status_code == 200, r.text
        assert r.json()["topic"] == "自由讨论"

    def test_rejects_bad_mode_and_empty_topic(self, client):
        assert client.post("/group/chat", json={
            "group_id": "g1", "mode": "nope", "text": "hi"}).status_code == 400
        assert client.post("/group/chat", json={
            "group_id": "g1", "mode": "topic", "topic": "  "}).status_code == 400

    def test_unknown_group(self, client):
        r = client.post("/group/chat", json={
            "group_id": "nope", "mode": "topic", "topic": "x"})
        assert r.status_code == 404


class TestHistory:
    def test_replay_roundtrip(self, client):
        d = client.post("/group/chat", json={
            "group_id": "g1", "mode": "topic", "topic": "该不该把人格做成产品",
            "rounds": 2, "n": 1,
        }).json()
        h = client.get("/group/history", params={"group_id": "g1"})
        assert h.status_code == 200, h.text
        body = h.json()
        assert body["count"] == 1
        s = body["sessions"][0]
        assert s["session_id"] == d["session_id"]
        assert s["topic"] == "该不该把人格做成产品"
        # 首条是主题（user turn），其后是人格发言
        assert s["turns"][0]["role"] == "user"
        assert len(s["turns"]) == 1 + len(d["turns"])
        assert s["summary"]["text"] == d["summary"]["text"]

    def test_history_unknown_group(self, client):
        assert client.get("/group/history", params={"group_id": "nope"}).status_code == 404

    def test_user_mode_still_works_and_replays(self, client):
        r = client.post("/group/chat", json={
            "group_id": "g1", "text": "你们怎么看开源", "n": 1, "persona_id": "alpha"})
        assert r.status_code == 200, r.text
        assert r.json()["replies"][0]["persona_id"] == "alpha"
        h = client.get("/group/history", params={"group_id": "g1"}).json()
        turns = h["sessions"][0]["turns"]
        assert turns[0]["role"] == "user"
        assert any(t["persona_id"] == "alpha" for t in turns if t["role"] == "assistant")


class TestGroupWs:
    def test_join_ack(self, client):
        with client.websocket_connect("/ws/group") as ws:
            ws.send_json({"type": "join", "group_id": "g1"})
            assert ws.receive_json()["type"] == "joined"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"

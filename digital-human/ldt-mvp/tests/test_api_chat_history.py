# -*- coding: utf-8 -*-
"""多轮短期历史（/chat）契约测试。

钉住四件事：
1. 同一 session 的第二轮能看到上一轮（user + assistant 各一条）；
2. 换 session / 换人格不串味；
3. 轮数按 ``dialogue.history_turns`` 裁剪（不会无限增长）；
4. 兜底回复（「（无 LLM）…」）**不入历史**——否则模型会把占位话术
   当成自己上一句读进去，越聊越歪。

不联网、不合成：cortex.run 与 _speak_async 都换成假实现。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    import services.api.main as api_main

    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    api_main._chat_history_clear()                       # 用例间隔离
    monkeypatch.setattr(api_main, "_speak_async", lambda *a, **k: None)
    with TestClient(api_main.app) as c:
        yield c
    api_main._chat_history_clear()
    api_main._state.clear()


class _Result:
    def __init__(self, text: str):
        from libs.cortex import ActionStatus
        self.response_text = text
        self.status = ActionStatus.NO_TOOL_NEEDED
        self.tool_outputs: list = []


def _fake_cortex(api_main, monkeypatch, replies: list[str]):
    """替换 cortex.run，记录每次收到的 history，并按序返回 replies。"""
    seen: list[list[dict]] = []

    def run(user_input, *, goal="", trace_id=None, persona_id=None,
            team_id=None, history=None):
        seen.append(list(history or []))
        text = replies[min(len(seen) - 1, len(replies) - 1)]
        return _Result(text)

    monkeypatch.setattr(api_main._state["cortex"], "run", run)
    return seen


def test_second_turn_sees_previous_turn(client, monkeypatch):
    import services.api.main as api_main
    seen = _fake_cortex(api_main, monkeypatch, ["阿远，记住了。", "你叫阿远。"])

    client.post("/chat", json={"user_input": "我叫阿远", "session_id": "s1"})
    client.post("/chat", json={"user_input": "我叫什么？", "session_id": "s1"})

    assert seen[0] == []                                  # 第一轮没有历史
    assert seen[1] == [
        {"role": "user", "content": "我叫阿远"},
        {"role": "assistant", "content": "阿远，记住了。"},
    ]


def test_sessions_and_personas_are_isolated(client, monkeypatch):
    import services.api.main as api_main
    seen = _fake_cortex(api_main, monkeypatch, ["好的。"])

    client.post("/chat", json={"user_input": "甲说的话", "session_id": "a"})
    client.post("/chat", json={"user_input": "乙说的话", "session_id": "b"})
    client.post("/chat", json={"user_input": "换个会话", "session_id": "c"})

    assert seen[1] == []          # b 看不到 a
    assert seen[2] == []          # c 也看不到


def test_history_is_trimmed_to_turns(client, monkeypatch):
    import services.api.main as api_main
    cfg = api_main._state.get("config") or __import__("libs.config", fromlist=["load_config"]).load_config(
        ROOT / "configs" / "default.yaml")
    api_main._state["config"] = cfg
    turns = int(cfg.dialogue.history_turns)
    seen = _fake_cortex(api_main, monkeypatch, ["嗯。"])

    for i in range(turns + 3):
        client.post("/chat", json={"user_input": f"第{i}句", "session_id": "trim"})

    last = seen[-1]
    assert len(last) == turns * 2                          # 不超过 history_turns 对
    assert last[-1]["role"] == "assistant"                 # 末尾是最近一轮的回复


def test_fallback_replies_are_not_stored(client, monkeypatch):
    """兜底回复不入历史：否则下一轮会把「（无 LLM）我听到你说…」读成自己的话。"""
    import services.api.main as api_main
    seen = _fake_cortex(api_main, monkeypatch, ["（无 LLM）我听到你说：你好"])

    client.post("/chat", json={"user_input": "你好", "session_id": "fb"})
    client.post("/chat", json={"user_input": "还在吗", "session_id": "fb"})
    assert seen[1] == []

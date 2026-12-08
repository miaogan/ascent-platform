"""人格记忆隔离回归测试（修「人格串味」）。

背景：改造前 ToolGateway 的 memory.recall handler 只调 recall(query, top_k)，
不带 persona_id/team_id，等于全库检索。实测症状——激活人格 Alpha 提问，
回答里混进 Judy 的自我叙事和 Noah 的武器事实，口吻直接变成 Judy。

本文件锁三件事：
1. 有上下文时，召回必须按 persona_id/team_id 传来的范围收窄（不透传 = 全库）。
2. 没有上下文时退回旧行为（不带 scope 参数），老调用方无感。
3. 端到端：别的团队的叙事不得出现在 Alpha 的召回结果里。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.cortex import CortexContext, ToolCall, ToolGateway  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402


class _CaptureStore:
    """只记录被传进来的参数，不真检索。"""

    def __init__(self) -> None:
        self.kw: dict = {}

    def recall(self, **kwargs) -> SimpleNamespace:
        self.kw = kwargs
        return SimpleNamespace(text="")


def _ctx(persona_id=None, team_id=None) -> CortexContext:
    return CortexContext(trace_id="t-scope", user_input="生命是什么",
                         persona_id=persona_id, team_id=team_id)


def test_recall_passes_persona_scope():
    """handler 声明 wants_ctx 后，execute 必须把本轮人格范围透传给检索。"""
    store = _CaptureStore()
    gw = ToolGateway(store_getter=lambda: store)
    status, _out, _audit = gw.execute(
        ToolCall("memory.recall", {"query": "生命", "top_k": 3}),
        _ctx(persona_id="alpha", team_id="team_a"))

    assert status.value == "ok"
    assert store.kw.get("persona_id") == "alpha"
    assert store.kw.get("team_id") == "team_a"


def test_recall_without_scope_keeps_old_behavior():
    """没给人格范围时不应凭空塞 scope，否则老调用方会改变召回口径。"""
    store = _CaptureStore()
    gw = ToolGateway(store_getter=lambda: store)
    gw.execute(ToolCall("memory.recall", {"query": "生命"}), _ctx())

    assert "persona_id" not in store.kw
    assert "team_id" not in store.kw
    assert store.kw.get("query") == "生命"


def test_recall_isolates_other_persona_narrative():
    """端到端：Alpha 的召回里不能出现别的人格/团队的叙事。"""
    m = MemoryStore(":memory:")
    m.write_episode(session_id="s-judy", user_text="我是朱迪，超梦技师，莫克斯帮的人",
                    reply_text="记住了", persona_id="judy", team_id="team_b")
    m.write_episode(session_id="s-alpha", user_text="Alpha 喜欢生命与死亡这类大问题",
                    reply_text="记住了", persona_id="alpha", team_id="team_a")
    try:
        gw = ToolGateway(store_getter=lambda: m)
        status, out, _audit = gw.execute(
            ToolCall("memory.recall", {"query": "生命", "top_k": 5}),
            _ctx(persona_id="alpha", team_id="team_a"))

        assert status.value == "ok"
        assert "Alpha" in str(out)
        assert "朱迪" not in str(out)
    finally:
        m.close()


def test_recall_dedupes_repeated_lines():
    """同一句话被重复入库时，召回上下文里只应出现一次。

    实测症状：一句 episode 在上下文里印了 4 遍——向量路取到一条、近期路又取到
    另外几条文本完全相同的行（行 id 不同），拼起来就是复读。
    """
    m = MemoryStore(":memory:")
    for i in range(4):
        m.write_episode(session_id=f"s-dup-{i}",
                        user_text="我是朱迪，超梦技师，莫克斯帮的人",
                        reply_text="记住了", persona_id="alpha")
    try:
        res = m.recall("朱迪 超梦 技师", persona_id="alpha", top_k=10)
        assert sum(1 for e in res.episodes if "朱迪" in e.text) == 1
        assert res.text.count("超梦技师") == 1
    finally:
        m.close()

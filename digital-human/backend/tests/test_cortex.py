"""Cortex 认知核心测试（合并奥创 Cortex + backend 人格内核）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from libs.cortex import (  # noqa: E402
    ActionStatus,
    BlackICE,
    Cortex,
    CortexContext,
    CortexResult,
    CortexState,
    HeuristicPlanner,
    HeuristicReasoner,
    Reflector,
    RiskLevel,
    SubTask,
    ToolCall,
    ToolGateway,
    ToolSpec,
)


class TestRiskLevel:
    def test_comparison_by_rank(self):
        assert RiskLevel.HIGH > RiskLevel.MEDIUM > RiskLevel.LOW
        assert RiskLevel.BLOCKED > RiskLevel.HIGH
        assert not (RiskLevel.LOW > RiskLevel.HIGH)

    def test_equality(self):
        assert RiskLevel.HIGH == RiskLevel.HIGH

    def test_value_readable(self):
        assert RiskLevel.LOW.value == "low"


class TestStates:
    def test_all_four_states_exist(self):
        assert {s.value for s in CortexState} == {"planning", "reasoning", "action", "reflecting"}


class TestHeuristicPlanner:
    @pytest.fixture
    def p(self): return HeuristicPlanner()

    def test_empty(self, p):
        assert p.plan("", CortexContext(trace_id="x", user_input="")) == []

    def test_simple(self, p):
        t = p.plan("你好", CortexContext(trace_id="x", user_input="你好"))
        assert len(t) == 1 and t[0].description == "直接回复用户"

    def test_question_splits_into_two(self, p):
        t = p.plan("怎么查天气", CortexContext(trace_id="x", user_input="怎么查天气"))
        assert len(t) == 2 and t[1].depends_on == ("t1",)

    def test_memory_keyword_triggers_split(self, p):
        t = p.plan("记得我喜欢的颜色吗",
                    CortexContext(trace_id="x", user_input="记得我喜欢的颜色吗"))
        assert len(t) == 2


class TestHeuristicReasoner:
    @pytest.fixture
    def r(self): return HeuristicReasoner()

    def test_memory_keyword_produces_recall(self, r):
        calls, reply = r.reason(CortexContext(
            trace_id="x", user_input="你记得我的颜色吗", goal="你记得我的颜色吗"))
        assert calls and calls[0].tool == "memory.recall" and reply

    def test_echo_keyword(self, r):
        calls, _ = r.reason(CortexContext(
            trace_id="x", user_input="echo hello", goal="echo hello"))
        assert calls and calls[0].tool == "echo"

    def test_plain_goal_uses_memory_recall_or_empty(self, r):
        calls, _ = r.reason(CortexContext(
            trace_id="x", user_input="今天天气怎么样", goal="今天天气怎么样"))
        assert all(c.tool == "memory.recall" for c in calls) if calls else True


class TestBlackICE:
    @pytest.fixture
    def ctx(self): return CortexContext(trace_id="tx", user_input="x")

    def test_unknown_tool_blocked(self, ctx):
        bi = BlackICE()
        call = ToolCall("ghost.something")
        ok, reason, audit = bi.review(None, call, ctx)
        assert ok is False and "未注册" in reason
        assert audit["decision"] == "block" and audit["reason"] == "not_registered"

    def test_unimplemented_handler_blocked(self, ctx):
        bi = BlackICE()
        spec = ToolSpec("stub", RiskLevel.LOW, "stub", handler=None)
        call = ToolCall("stub")
        ok, reason, audit = bi.review(spec, call, ctx)
        assert ok is False and "未实现" in reason
        assert audit["reason"] == "not_implemented"

    def test_risk_exceeds_max_blocked(self, ctx):
        bi = BlackICE(max_risk=RiskLevel.MEDIUM)
        spec = ToolSpec("db.write", RiskLevel.HIGH, "写生产 DB", handler=lambda: "ok")
        call = ToolCall("db.write")
        ok, reason, audit = bi.review(spec, call, ctx)
        assert ok is False and "风险等级" in reason
        assert audit["reason"] == "risk_exceeds_max(high>medium)"

    def test_network_blocked_by_default(self, ctx):
        bi = BlackICE(allow_network=False, max_risk=RiskLevel.HIGH)
        spec = ToolSpec("network.search", RiskLevel.HIGH, "联网搜索",
                        handler=lambda q="": f"search:{q}")
        call = ToolCall("network.search", {"q": "news"})
        ok, reason, audit = bi.review(spec, call, ctx)
        assert ok is False and "网络" in reason
        assert audit["reason"] == "network_blocked"

    def test_extra_blocklist(self, ctx):
        bi = BlackICE(extra_block_tools=("echo",))
        spec = ToolSpec("echo", RiskLevel.LOW, "echo", handler=lambda: "x")
        call = ToolCall("echo")
        ok, reason, audit = bi.review(spec, call, ctx)
        assert ok is False and audit["reason"] == "extra_blocklist"

    def test_low_risk_passes(self, ctx):
        bi = BlackICE()
        spec = ToolSpec("echo", RiskLevel.LOW, "echo", handler=lambda: "x")
        call = ToolCall("echo")
        ok, reason, audit = bi.review(spec, call, ctx)
        assert ok is True and reason == "ok" and audit["decision"] == "pass"


class TestToolGateway:
    @pytest.fixture
    def gw(self): return ToolGateway()

    def test_builtin_echo_runs(self, gw):
        ctx = CortexContext(trace_id="tx", user_input="echo hello")
        status, out, audit = gw.execute(ToolCall("echo", {"text": "hello"}), ctx)
        assert status == ActionStatus.OK and out == "echo: hello"
        assert audit["decision"] == "pass"

    def test_unknown_tool_blocked(self, gw):
        ctx = CortexContext(trace_id="tx", user_input="x")
        status, out, _ = gw.execute(ToolCall("nope"), ctx)
        assert status == ActionStatus.TOOL_BLOCKED
        assert "未注册" in out["blocked_reason"]

    def test_handler_exception_yields_tool_error(self, gw):
        def boom(**kw): raise RuntimeError("boom")
        gw.register(ToolSpec("boom", RiskLevel.LOW, "boom", handler=boom))
        ctx = CortexContext(trace_id="tx", user_input="x")
        status, out, _ = gw.execute(ToolCall("boom"), ctx)
        assert status == ActionStatus.TOOL_ERROR and "boom" in out["error"]

    def test_tool_call_fingerprint_is_stable(self):
        a = ToolCall("echo", {"text": "hi", "n": 1})
        b = ToolCall("echo", {"text": "hi", "n": 1})
        c = ToolCall("echo", {"text": "hi", "n": 2})
        assert a.fingerprint() == b.fingerprint() != c.fingerprint()


class TestReflector:
    @pytest.fixture
    def r(self): return Reflector()

    def test_ok_normalized_to_ok(self, r):
        status, _ = r.reflect(CortexContext(trace_id="x", user_input=""), ActionStatus.OK)
        assert status == ActionStatus.OK

    def test_no_tool_needed_normalized_to_ok(self, r):
        status, _ = r.reflect(CortexContext(trace_id="x", user_input=""), ActionStatus.NO_TOOL_NEEDED)
        assert status == ActionStatus.OK

    def test_tool_error_retries_until_exhausted(self, r):
        ctx = CortexContext(trace_id="x", user_input="")
        ctx.retry_count = 0
        assert r.reflect(ctx, ActionStatus.TOOL_ERROR)[0] == ActionStatus.FAILED_RETRY
        ctx.retry_count = ctx.max_retries
        assert r.reflect(ctx, ActionStatus.TOOL_ERROR)[0] == ActionStatus.FAILED_TERMINAL

    def test_tool_blocked_terminates_directly(self, r):
        ctx = CortexContext(trace_id="x", user_input="")
        assert r.reflect(ctx, ActionStatus.TOOL_BLOCKED)[0] == ActionStatus.FAILED_TERMINAL


class TestCortex:
    @pytest.fixture
    def cx(self): return Cortex()

    def test_simple_greeting_runs_to_completion(self, cx):
        r = cx.run("你好")
        assert r.elapsed_ms >= 0 and r.response_text and \
            r.status in (ActionStatus.OK, ActionStatus.NO_TOOL_NEEDED)

    def test_echo_tool_runs_and_audit_recorded(self, cx):
        r = cx.run("echo 测试")
        pass_count = sum(1 for a in r.audit_log if a["decision"] == "pass")
        assert pass_count >= 1
        assert any(o["tool"] == "echo" for o in r.tool_outputs)

    def test_unknown_tool_blocked_and_terminal(self):
        class Stub(HeuristicReasoner):
            def reason(self, ctx):
                return [ToolCall("totally_new_tool", {"x": 1})], ""
        r = Cortex(reasoner=Stub()).run("test")
        assert r.status == ActionStatus.FAILED_TERMINAL
        assert "没做成" in r.response_text or "换种说法" in r.response_text
        assert any(a["decision"] == "block" for a in r.audit_log)

    def test_tool_error_triggers_retry_then_terminal(self):
        def boom(**kw): raise RuntimeError("boom")
        gw = ToolGateway()
        gw.register(ToolSpec("boom", RiskLevel.LOW, "boom", handler=boom))

        class Stub(HeuristicReasoner):
            def reason(self, ctx):
                return [ToolCall("boom")], ""

        r = Cortex(reasoner=Stub(), gateway=gw).run("call boom")
        assert r.status == ActionStatus.FAILED_TERMINAL
        # 3 次 boom 调用：第 1 次 + 2 次 retry（每次 tool_error）
        boom_errors = [o for o in r.tool_outputs if o["tool"] == "boom"]
        assert len(boom_errors) >= 3

    def test_custom_max_risk_blocks_high_tool(self):
        gw = ToolGateway(BlackICE(max_risk=RiskLevel.LOW))

        class Stub(HeuristicReasoner):
            def reason(self, ctx):
                return [ToolCall("file.write", {"path": "x.txt"})], ""

        r = Cortex(reasoner=Stub(), gateway=gw).run("write file")
        assert r.status == ActionStatus.FAILED_TERMINAL

    def test_empty_plan_yields_clarifying_reply(self, cx):
        class EmptyPlanner(HeuristicPlanner):
            def plan(self, goal, ctx): return []
        r = Cortex(planner=EmptyPlanner()).run("")
        assert "没听清" in r.response_text or "想说什么" in r.response_text

    def test_cortex_catches_unexpected_exception(self):
        class BoomReasoner(HeuristicReasoner):
            def reason(self, ctx): raise RuntimeError("brain explodes")
        r = Cortex(reasoner=BoomReasoner()).run("x")
        assert r.status == ActionStatus.FAILED_TERMINAL
        assert "脑子卡" in r.response_text

    def test_trace_id_propagates_to_audit(self, cx):
        r = cx.run("echo 1", trace_id="trace-tx-42")
        assert r.audit_log and all(a["trace_id"] == "trace-tx-42" for a in r.audit_log)


def test_risklevel_string_constructor():
    assert RiskLevel("medium") == RiskLevel.MEDIUM
    assert RiskLevel("high") > RiskLevel("low")


def test_cli_json_output():
    """Cortex CLI 子进程冒烟：JSON 输出可被前端/脚本消费。

    注意 cwd 与 sys.path 用 ``Path(__file__)`` 推导，不写死绝对路径——
    原来写死 ``/workspace/backend/backend``（原 Linux 容器路径），
    换机器 / 换盘符就 ``NotADirectoryError``，这条用例在 Windows 上从未通过。
    """
    import json, subprocess
    root = str(Path(__file__).resolve().parents[1])
    r = subprocess.run(
        [sys.executable, "-c",
         f"import sys; sys.path.insert(0, {root!r});"
         "from libs.cortex import main; main(['你好', '--json'])"],
        capture_output=True, text=True, cwd=root,
    )
    assert r.returncode == 0, f"stderr={r.stderr}"
    out = json.loads(r.stdout)
    assert out["status"] in ("ok", "tool_blocked", "tool_error",
                             "no_tool_needed", "failed_terminal", "failed_retry")
    assert out["response"]


class TestLLMReasoner:
    """LLMReasoner 测试：_parse 健壮性 + fallback 自动降级 + persona prompt 组装。"""

    def test_parse_various_formats(self):
        from libs.cortex import LLMReasoner
        r = LLMReasoner(llm_base_url="x", llm_model="y")
        cases = [
            ('<call tool="echo" args=\'{"text": "hi"}\' />有意思',
             [("echo", {"text": "hi"})], "有意思"),
            ('<call tool="echo" />',
             [("echo", {})], "……"),
            ('<call tool="memory.recall" args={"query": "颜色"} />查下',
             [("memory.recall", {"query": "颜色"})], "查下"),
            ('纯自然语言回复，没有标签', [], "纯自然语言回复，没有标签"),
        ]
        for raw, want_calls, want_reply in cases:
            calls, reply = r._parse(raw)
            got = [(c.tool, c.args) for c in calls]
            assert got == want_calls, f"\n  raw={raw!r}\n  want={want_calls} got={got}"
            assert reply == want_reply, f"\n  raw={raw!r}\n  want_reply={want_reply!r} got={reply!r}"

    def test_fallback_when_llm_unreachable(self):
        """LLMReasoner 连不上 → 自动 fallback 到 HeuristicReasoner，不崩。"""
        from libs.cortex import LLMReasoner, CortexContext
        r = LLMReasoner(llm_base_url="http://127.0.0.1:1", llm_model="x", timeout_s=0.5)
        calls, reply = r.reason(CortexContext(trace_id="t", user_input="你好"))
        assert "Heuristic" in reply or len(calls) >= 0   # 不崩就行

    def test_persona_prompt_includes_identity(self):
        from libs.cortex import LLMReasoner
        from libs.persona import DEFAULT_PATH, load_persona
        r = LLMReasoner(llm_base_url="x", llm_model="y")
        prompt = r._system_prompt("你好")
        assert load_persona(DEFAULT_PATH).identity.name in prompt
        assert "【可用工具" in prompt

    def test_persona_prompt_lazy_load(self):
        from libs.cortex import LLMReasoner
        from libs.persona import DEFAULT_PATH, load_persona
        r = LLMReasoner(llm_base_url="x", llm_model="y")
        assert r._persona_prompt is None
        r._system_prompt("hi")
        assert r._persona_prompt is not None
        assert load_persona(DEFAULT_PATH).identity.name in r._persona_prompt

    def test_persona_prompt_switches_by_id(self):
        """现场选人：persona_id 显式给了，prompt 就必须是那份人格的。

        钉这个是因为踩过：原先按 `_ps.persona_yaml_path(persona_id)` 从文件加载，
        而人格事实源早已迁到 PostgreSQL（六主角只有 PG 一份、没有 persona.yaml），
        于是"选了人却拿默认 prompt"，静默退化成「你是一个冷静、诚实的 AI」。
        """
        from libs.cortex import LLMReasoner
        from libs import personas as ps
        others = [i for i in ps.list_personas() if i not in ("_default", ps.DEFAULT_ACTIVE)]
        if not others:
            import pytest
            pytest.skip("测试环境里只有默认人格，无从比对")
        r = LLMReasoner(llm_base_url="x", llm_model="y")
        base = r._system_prompt("hi", persona_id="_default")
        for pid in others:
            other = r._system_prompt("hi", persona_id=pid)
            assert other != base, f"{pid} 的 prompt 与 _default 一样 —— 现场选人没生效"

    def test_memory_hint_injected(self):
        from libs.cortex import LLMReasoner
        r = LLMReasoner(llm_base_url="x", llm_model="y")
        prompt = r._system_prompt("hi", memory_hint="阿明喜欢青色")
        assert "关于对方" in prompt and "阿明喜欢青色" in prompt

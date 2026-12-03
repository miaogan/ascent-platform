"""Cortex ↔ Ghost Agent 集成测试：Planner 拆完 → Orchestrator.dispatch → 聚合回 Cortex。

对应 libs/cortex.py 的 planning 段与 _dispatch_agents，以及 libs/ghost_agent.py。
钉住三件事：
  * 声明了 capability 的子任务走 Ghost Agent，未声明的走本地 reason/action；
  * 调度失败/无 agent 时不能让整轮 Cortex 崩掉（退回本地路径）；
  * trace_id 从 Cortex 一路贯通到 agent 事件。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.cortex import ActionStatus, Cortex, HeuristicPlanner, Planner, SubTask  # noqa: E402
from libs.event_bus import EventBus  # noqa: E402
from libs.ghost_agent import AgentRegistry, AgentTask, EchoAgent, Orchestrator  # noqa: E402


class CapPlanner(Planner):
    """按给定能力列表拆出子任务——方便精确控制 capability。"""

    def __init__(self, capabilities: list[str]):
        self._caps = list(capabilities)

    def plan(self, goal, ctx):
        return [
            SubTask(f"t{i}", f"子任务{i}", goal=goal, capability=c)
            for i, c in enumerate(self._caps)
        ]


def make_echo_orchestrator(*, timeout_s=3.0):
    bus = EventBus(max_replay=50)
    reg = AgentRegistry()
    reg.register(EchoAgent("echo-1", bus))
    return bus, Orchestrator(bus, reg, default_timeout_s=timeout_s)


class TestCortexToOrchestrator:
    def test_capable_subtask_dispatched_to_agent(self):
        bus, orch = make_echo_orchestrator()
        cortex = Cortex(planner=CapPlanner(["echo"]), orchestrator=orch)
        result = cortex.run("你好", goal="你好")

        assert result.status is ActionStatus.OK
        agent_outputs = [o for o in result.tool_outputs if o["tool"].startswith("agent:")]
        assert len(agent_outputs) == 1
        assert agent_outputs[0]["tool"] == "agent:echo"
        assert agent_outputs[0]["status"] == "completed"

    def test_trace_id_flows_to_agent_events(self):
        trace = "cortex-trace-42"
        bus, orch = make_echo_orchestrator()
        cortex = Cortex(planner=CapPlanner(["echo"]), orchestrator=orch)
        cortex.run("嗨", goal="嗨", trace_id=trace)

        for e in bus.replay():
            assert e.trace_id == trace, f"{e.topic} 的 trace_id 没贯通"

    def test_uncapable_subtask_uses_local_path(self):
        """没有 capability 的子任务不派给 agent，走本地 reason/action。"""
        bus, orch = make_echo_orchestrator()
        cortex = Cortex(planner=CapPlanner([""]), orchestrator=orch)
        result = cortex.run("你好", goal="你好")
        assert [o for o in result.tool_outputs if o["tool"].startswith("agent:")] == []

    def test_mixed_subtasks(self):
        bus, orch = make_echo_orchestrator()
        cortex = Cortex(planner=CapPlanner(["echo", ""]), orchestrator=orch)
        result = cortex.run("帮我看看", goal="帮我看看")
        agent_outputs = [o for o in result.tool_outputs if o["tool"].startswith("agent:")]
        assert len(agent_outputs) == 1
        # 未声明的那个子任务仍由本地处理（产出非空回复）
        assert result.response_text

    def test_no_agent_degrades_to_local(self):
        """capability 无人认领（no_agent）→ 不进 done，退回本地路径，不崩。"""
        bus, orch = make_echo_orchestrator()
        cortex = Cortex(planner=CapPlanner(["nobody.serves.this"]), orchestrator=orch)
        result = cortex.run("x", goal="x")
        outputs = [o for o in result.tool_outputs if o["tool"].startswith("agent:")]
        assert outputs[0]["status"] == "no_agent"
        assert result.status is not ActionStatus.FAILED_TERMINAL

    def test_orchestrator_error_falls_back(self):
        """dispatch 抛异常时，_dispatch_agents 吞掉并退回本地路径。"""

        class BoomOrch:
            async def dispatch(self, tasks, *, trace_id=""):
                raise RuntimeError("orchestrator down")

        cortex = Cortex(planner=CapPlanner(["echo"]), orchestrator=BoomOrch())
        result = cortex.run("你好", goal="你好")     # 不应抛异常
        assert result.status is not ActionStatus.FAILED_TERMINAL
        assert [o for o in result.tool_outputs if o["tool"].startswith("agent:")] == []

    def test_without_orchestrator_is_unchanged(self):
        """不挂 orchestrator → 行为与原来完全一致（零回归）。"""
        cortex = Cortex(planner=HeuristicPlanner())
        result = cortex.run("你好")
        assert result.status is ActionStatus.NO_TOOL_NEEDED
        assert result.response_text
        assert [o for o in result.tool_outputs if o["tool"].startswith("agent:")] == []
        assert cortex.orchestrator is None


class TestBlockingBridge:
    def test_run_blocking_inside_running_loop(self):
        """已有 running loop 时应另起线程跑，不嵌套 asyncio.run。"""
        import asyncio

        from libs.cortex import _run_blocking

        async def inner():
            return 123

        async def outer():
            # outer 处于 running loop 中，_run_blocking 不能再 asyncio.run
            return _run_blocking(inner())

        assert asyncio.run(outer()) == 123

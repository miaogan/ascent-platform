"""Ghost Agent 层测试（奥创 P7）：事件总线 + 编排器 + agent 工厂。

与项目现有测试风格一致：纯同步函数，asyncio.run() 驱动协程。
"""
from __future__ import annotations

import asyncio
import time
import pytest

from libs.event_bus import Event, EventBus, make_trace_id
from libs.ghost_agent import (
    AgentCapability,
    AgentRegistry,
    AgentTask,
    ASYNC_DELEGATED_SENT,
    BaseAgent,
    EchoAgent,
    MemoryRecallAgent,
    Orchestrator,
)


def _run(coro):
    return asyncio.run(coro)


# ============================================================ EventBus
class TestEventBus:
    def test_publish_subscribe(self):
        async def _t():
            bus = EventBus()
            received = []

            async def handler(ev: Event):
                received.append(ev)
                return "ok"

            bus.subscribe("agent.task.completed", handler, subscriber_id="h1")
            results = await bus.publish(Event("agent.task.completed", "planner", {"x": 1}))
            assert len(received) == 1
            assert received[0].payload == {"x": 1}
            assert results == ["ok"]

        _run(_t())

    def test_publisher_required(self):
        async def _t():
            bus = EventBus()
            with pytest.raises(ValueError):
                await bus.publish(Event("topic", "", {}))

        _run(_t())

    def test_trace_id_auto_fill(self):
        async def _t():
            bus = EventBus()
            captured = []
            bus.subscribe("t", lambda ev: captured.append(ev), subscriber_id="s")
            await bus.publish(Event("t", "pub", {}))
            assert captured[0].trace_id, "trace_id 应自动填充"

        _run(_t())

    def test_wildcard_match(self):
        """fnmatch 通配匹配；priority 高的先跑。"""
        async def _t():
            bus = EventBus()
            matched = []
            # agent.task.* priority=5 → 先跑
            bus.subscribe("agent.task.*", lambda ev: matched.append(ev.topic + "!"),
                           subscriber_id="s", priority=5)
            # agent.* priority=1 → 后跑
            bus.subscribe("agent.*", lambda ev: matched.append(ev.topic),
                           subscriber_id="w", priority=1)

            await bus.publish(Event("agent.task.completed", "planner", {}))
            assert matched == ["agent.task.completed!", "agent.task.completed"]

        _run(_t())

    def test_unsubscribe(self):
        async def _t():
            bus = EventBus()
            n = [0]
            bus.subscribe("t", lambda ev: n.__setitem__(0, n[0] + 1), subscriber_id="s1")
            bus.subscribe("t", lambda ev: n.__setitem__(0, n[0] + 2), subscriber_id="s2")
            assert bus.subscription_count() == 2
            removed = bus.unsubscribe(subscriber_id="s1")
            assert removed == 1
            assert bus.subscription_count() == 1
            await bus.publish(Event("t", "pub", {}))
            assert n[0] == 2

        _run(_t())

    def test_filter_fn(self):
        async def _t():
            bus = EventBus()
            kept = []
            bus.subscribe("t", lambda ev: kept.append(ev), subscriber_id="f",
                          filter_fn=lambda ev: ev.payload.get("keep"))
            await bus.publish(Event("t", "p", {"keep": False}))
            await bus.publish(Event("t", "p", {"keep": True}))
            assert len(kept) == 1

        _run(_t())

    def test_replay_buffer(self):
        async def _t():
            bus = EventBus(max_replay=3)
            await bus.publish(Event("a", "p", {}))
            await bus.publish(Event("b", "p", {}))
            await bus.publish(Event("c", "p", {}))
            await bus.publish(Event("d", "p", {}))   # 挤掉 a
            assert bus.replay_count() == 3
            topics = [e.topic for e in bus.replay()]
            assert topics == ["b", "c", "d"]

        _run(_t())

    def test_handler_exception_captured(self):
        async def _t():
            bus = EventBus()
            bad = [0]

            async def boom(_):
                bad[0] += 1
                raise RuntimeError("boom")

            bus.subscribe("t", boom, subscriber_id="bad")
            bus.subscribe("t", lambda ev: None, subscriber_id="ok")
            results = await bus.publish(Event("t", "p", {}))
            assert bad[0] == 1
            assert results == [None, None]

        _run(_t())

    def test_priority_order(self):
        async def _t():
            bus = EventBus()
            bus.subscribe("t", lambda ev: None, subscriber_id="low", priority=1)
            bus.subscribe("t", lambda ev: None, subscriber_id="high", priority=10)
            bus.subscribe("t", lambda ev: None, subscriber_id="mid", priority=5)
            subs = bus.matching_subscribers("t")
            assert [s.priority for s in subs] == [10, 5, 1]

        _run(_t())

    def test_replay_last(self):
        async def _t():
            bus = EventBus(max_replay=5)
            for i in range(5):
                await bus.publish(Event(f"topic-{i}", "p", {"i": i}))
            last2 = bus.replay_last(2)
            assert [e.topic for e in last2] == ["topic-3", "topic-4"]

        _run(_t())

    def test_sync_publish(self):
        """publish_sync 在没有 running loop 时临时起 loop。"""
        bus = EventBus()
        received = []
        bus.subscribe("t", lambda ev: received.append(ev.topic), subscriber_id="s")
        bus.publish_sync(Event("t", "p", {}))
        assert received == ["t"]


# ============================================================ Registry
class TestRegistry:
    def test_register_find(self):
        bus = EventBus()
        reg = AgentRegistry()
        reg.register(EchoAgent("echo-1", bus))
        reg.register(MemoryRecallAgent("mem-1", bus))

        assert reg.find("echo") == ["echo-1"]
        assert reg.find("memory.recall") == ["mem-1"]
        assert reg.find("nothing") == []
        assert reg.agent_count() == 2
        assert reg.capability_count() == 2

    def test_unregister(self):
        bus = EventBus()
        reg = AgentRegistry()
        reg.register(EchoAgent("e1", bus))
        assert reg.find("echo") == ["e1"]
        reg.unregister("e1")
        assert reg.find("echo") == []
        assert reg.agent_count() == 0

    def test_spec_of(self):
        bus = EventBus()
        reg = AgentRegistry()
        reg.register(EchoAgent("e1", bus))
        spec = reg.spec_of("e1")
        assert spec["agent_id"] == "e1"
        assert any(c["name"] == "echo" for c in spec["capabilities"])
        assert reg.spec_of("nope") == {}


# ============================================================ Orchestrator
class TestOrchestrator:
    def test_dispatch_single(self):
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            reg.register(EchoAgent("e1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=3.0)

            results = await orch.dispatch([AgentTask(capability="echo", args={"x": 42})])
            assert len(results) == 1
            r = results[0]
            assert r["status"] == "completed"
            assert r["agent"] == "e1"
            assert r["result"] == {"echo": {"x": 42}}

        _run(_t())

    def test_dispatch_parallel(self):
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            reg.register(EchoAgent("e1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=3.0)

            tasks = [AgentTask(capability="echo", args={"i": i}) for i in range(3)]
            results = await orch.dispatch(tasks)
            assert len(results) == 3
            for i, r in enumerate(results):
                assert r["status"] == "completed"
                assert r["result"] == {"echo": {"i": i}}

        _run(_t())

    def test_dispatch_no_agent(self):
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            orch = Orchestrator(bus, reg, default_timeout_s=1.0)
            results = await orch.dispatch([AgentTask(capability="nothing.here", args={})])
            assert results[0]["status"] == "no_agent"

        _run(_t())

    def test_dispatch_trace_id_preserved(self):
        async def _t():
            bus = EventBus(max_replay=20)
            reg = AgentRegistry()
            reg.register(EchoAgent("e1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=3.0)

            trace = "cortex-trace-abc123"
            await orch.dispatch([AgentTask(capability="echo", args={})], trace_id=trace)

            for e in bus.replay():
                if e.publisher in ("orchestrator", "e1"):
                    assert e.trace_id == trace, f"{e.topic} trace mismatch"

        _run(_t())


# ============================================================ 集成
class AsyncSlowAgent(BaseAgent):
    """异步慢 agent：用 call_later 异步发 completed，不阻塞基类的同步 publish。

    返回 ASYNC_DELEGATED_SENT 哨兵告诉基类"我自己处理，别自动发"。
    """
    def capabilities(self):
        return [AgentCapability("async.slow", "异步慢任务")]

    async def on_task(self, task: AgentTask):
        loop = asyncio.get_running_loop()
        bus = self.bus
        agent_id = self.agent_id
        # call_later 排队：基类 publish(delegated) 立刻返回，Orchestrator while 等期间触发
        loop.call_later(0.05, lambda: asyncio.ensure_future(
            bus.publish(Event("agent.task.completed", agent_id, {
                "task_id": task.task_id, "capability": "async.slow",
                "result": {"slow": True, "args": task.args},
            }, trace_id=task.trace_id))
        ))
        return ASYNC_DELEGATED_SENT


class FailingAgent(BaseAgent):
    """测试 agent 崩了怎么传播。"""
    def capabilities(self):
        return [AgentCapability("boom.go", "崩溃测试")]

    async def on_task(self, task: AgentTask):
        raise RuntimeError("I am boom")


class CapabilityFilterAgent(BaseAgent):
    """只接特定 capability 的 agent。"""
    def capabilities(self):
        return [AgentCapability("only.me", "只能我来")]

    async def on_task(self, task: AgentTask):
        return {"got": task.args}


class TestOrchestratorEdgeCases:
    def test_timeout(self):
        """AsyncSlowAgent 异步完成（0.05s 后发），Orchestrator 只给 0.02s → timeout。"""
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            reg.register(AsyncSlowAgent("aslow-1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=0.02)
            results = await orch.dispatch(
                [AgentTask(capability="async.slow", args={})],
            )
            assert results[0]["status"] == "timeout"

        _run(_t())

    def test_timeout_ok(self):
        """AsyncSlowAgent 异步完成，Orchestrator 给 0.2s → completed。"""
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            reg.register(AsyncSlowAgent("aslow-1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=0.2)
            results = await orch.dispatch(
                [AgentTask(capability="async.slow", args={"q": "hi"})],
            )
            assert results[0]["status"] == "completed"
            assert results[0]["result"] == {"slow": True, "args": {"q": "hi"}}

        _run(_t())

    def test_agent_failed(self):
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            reg.register(FailingAgent("boom-1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=3.0)
            results = await orch.dispatch([AgentTask(capability="boom.go", args={})])
            assert results[0]["status"] == "failed"
            assert "boom" in results[0].get("error", "").lower()

        _run(_t())

    def test_cortex_to_orchestrator_trace(self):
        async def _t():
            bus = EventBus(max_replay=50)
            reg = AgentRegistry()
            reg.register(EchoAgent("echo-1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=5.0)

            trace = "CORTEX-TRACE-xyz"
            await orch.dispatch(
                [AgentTask(capability="echo", args={"q": "hi"})],
                trace_id=trace,
            )

            replay = bus.replay()
            delegated = [e for e in replay if e.topic == "agent.task.delegated"]
            completed = [e for e in replay if e.topic == "agent.task.completed"]
            assert len(delegated) == 1
            assert len(completed) == 1
            assert delegated[0].trace_id == trace
            assert completed[0].trace_id == trace

        _run(_t())

    def test_agent_ignores_other_capability(self):
        async def _t():
            bus = EventBus()
            reg = AgentRegistry()
            reg.register(CapabilityFilterAgent("cfa-1", bus))
            orch = Orchestrator(bus, reg, default_timeout_s=2.0)

            results = await orch.dispatch(
                [AgentTask(capability="something.else", args={})],
                trace_id="t1",
            )
            assert results[0]["status"] == "no_agent"

        _run(_t())


def test_make_trace_id_length():
    t = make_trace_id()
    assert len(t) == 16
    assert t == t.lower()


def test_async_delegated_sent_repr():
    from libs.ghost_agent import ASYNC_DELEGATED_SENT
    assert repr(ASYNC_DELEGATED_SENT) == "ASYNC_DELEGATED_SENT"

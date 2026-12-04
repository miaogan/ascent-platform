from __future__ import annotations

import time

from nexusflow_agents.core.agent_store import InMemoryAgentStore
from nexusflow_agents.core.hub import Hub
from nexusflow_agents.core.lifecycle import AgentLifecycle
from nexusflow_agents.core.reconcile import AgentReconciler
from nexusflow_agents.core.registry import AgentRegistry, AgentSpec
from nexusflow_agents.core.tooling import ToolRegistry, ToolService


def _spec(name: str) -> AgentSpec:
    return AgentSpec(
        name=name,
        capabilities=frozenset({"agent.call"}),
        kind="http",
        endpoint="http://127.0.0.1:9100",
        tenant_id="t1",
    )


def test_replicas_converge_create_update_delete() -> None:
    store = InMemoryAgentStore()
    first_registry = AgentRegistry()
    second_registry = AgentRegistry()
    first_tools = ToolService(ToolRegistry())
    second_tools = ToolService(ToolRegistry())
    first = AgentReconciler(
        store,
        first_registry,
        first_tools,
        Hub(first_registry, {}),
        bridge_tools=True,
    )
    second = AgentReconciler(
        store,
        second_registry,
        second_tools,
        Hub(second_registry, {}),
        bridge_tools=True,
    )

    store.upsert(_spec("expense.review"))
    first.sync_once()
    second.sync_once()
    assert first_registry.get("expense.review", "t1").endpoint.endswith(":9100")
    assert second_registry.get("expense.review", "t1") is not None
    assert "subagent.expense.review" in {
        item["name"] for item in second_tools.specs("t1")
    }

    updated = AgentSpec(
        name="expense.review",
        capabilities=frozenset({"agent.call"}),
        kind="http",
        endpoint="http://127.0.0.1:9200",
        tenant_id="t1",
    )
    store.upsert(updated)
    first.sync_once()
    assert first_registry.get("expense.review", "t1").endpoint.endswith(":9200")
    second.sync_once()
    assert second_registry.get("expense.review", "t1").endpoint.endswith(":9200")

    store.delete("expense.review", "t1")
    first.sync_once()
    second.sync_once()
    assert first_registry.get("expense.review", "t1") is None
    assert second_registry.get("expense.review", "t1") is None
    assert second_tools.specs("t1") == []


def test_failed_reconcile_keeps_last_known_good_state() -> None:
    class FailingStore(InMemoryAgentStore):
        fail = False

        def list(self, tenant_id: str | None = None) -> list[AgentSpec]:
            if self.fail:
                raise RuntimeError("database secret should not leak")
            return super().list(tenant_id)

    store = FailingStore()
    store.upsert(_spec("stable.agent"))
    registry = AgentRegistry()
    reconciler = AgentReconciler(
        store,
        registry,
        ToolService(ToolRegistry()),
        Hub(registry, {}),
        bridge_tools=False,
    )
    assert reconciler.sync_once(raise_on_error=True) == 1

    store.fail = True
    assert reconciler.sync_once() == 0
    assert registry.get("stable.agent", "t1") is not None


def test_reconcile_preserves_health_failures_until_threshold() -> None:
    class FailingProbe:
        def probe(self, _: AgentSpec) -> bool:
            return False

    store = InMemoryAgentStore()
    store.upsert(_spec("unhealthy.agent"))
    registry = AgentRegistry()
    reconciler = AgentReconciler(
        store,
        registry,
        ToolService(ToolRegistry()),
        Hub(registry, {}),
        bridge_tools=False,
    )
    lifecycle = AgentLifecycle(
        registry,  # type: ignore[arg-type]
        FailingProbe(),  # type: ignore[arg-type]
        fail_threshold=3,
    )

    reconciler.sync_once()
    lifecycle.tick()
    reconciler.sync_once()
    lifecycle.tick()
    reconciler.sync_once()
    assert [spec.name for spec in registry.resolve("agent.call", "t1")] == [
        "unhealthy.agent"
    ]

    lifecycle.tick()
    reconciler.sync_once()
    assert registry.resolve("agent.call", "t1") == []
    snapshot = registry.snapshot("t1")[0]
    assert snapshot["healthy"] is False
    assert snapshot["failures"] == 3


def test_background_reconcile_converges_within_interval() -> None:
    store = InMemoryAgentStore()
    registry = AgentRegistry()
    reconciler = AgentReconciler(
        store,
        registry,
        ToolService(ToolRegistry()),
        Hub(registry, {}),
        interval_seconds=0.1,
        bridge_tools=False,
    )
    reconciler.start()
    try:
        store.upsert(_spec("scheduled.agent"))
        deadline = time.monotonic() + 1.5
        while registry.get("scheduled.agent", "t1") is None:
            assert time.monotonic() < deadline, "replica did not converge in bound"
            time.sleep(0.02)

        store.delete("scheduled.agent", "t1")
        deadline = time.monotonic() + 1.5
        while registry.get("scheduled.agent", "t1") is not None:
            assert time.monotonic() < deadline, "deleted agent remained registered"
            time.sleep(0.02)
    finally:
        reconciler.stop()

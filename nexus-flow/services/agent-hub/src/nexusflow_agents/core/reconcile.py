from __future__ import annotations

import logging
import threading

from nexusflow_agents.core.agent_store import AgentStore
from nexusflow_agents.core.database import safe_error_code
from nexusflow_agents.core.hub import Hub
from nexusflow_agents.core.metrics import (
    REGISTRY_CUSTOM_AGENTS,
    REGISTRY_RECONCILE_TOTAL,
)
from nexusflow_agents.core.registry import AgentRegistry, AgentSpec
from nexusflow_agents.core.subagent_tools import (
    register_subagent_tool,
    unregister_subagent_tool,
)
from nexusflow_agents.core.tooling import ToolService

logger = logging.getLogger(__name__)


class AgentReconciler:
    """Converges all replicas from the durable custom-agent source of truth.

    The interval is intentionally short and independent from process startup.
    A failed poll keeps the last known good set in memory while readiness turns
    red through the database check, avoiding ghost removal during a transient
    connection outage.
    """

    def __init__(
        self,
        store: AgentStore,
        registry: AgentRegistry,
        tools: ToolService,
        hub: Hub,
        *,
        interval_seconds: float = 2.0,
        bridge_tools: bool = True,
    ) -> None:
        self._store = store
        self._registry = registry
        self._tools = tools
        self._hub = hub
        self._interval = max(0.1, interval_seconds)
        self._bridge_tools = bridge_tools
        self._known: set[tuple[str, str]] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._healthy: bool | None = None

    @property
    def healthy(self) -> bool:
        return self._healthy is not False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="agent-hub-registry-reconcile", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def sync_once(self, *, raise_on_error: bool = False) -> int:
        try:
            specs = self._store.list()
        except Exception as exc:
            REGISTRY_RECONCILE_TOTAL.labels(status="error").inc()
            code = safe_error_code(exc, "registry_reconcile_error")
            if self._healthy is not False:
                logger.warning("custom agent reconcile failed code=%s", code)
                self._healthy = False
            if raise_on_error:
                raise
            return 0

        self._apply(specs)
        REGISTRY_RECONCILE_TOTAL.labels(status="ok").inc()
        REGISTRY_CUSTOM_AGENTS.set(len(specs))
        if self._healthy is False:
            logger.info("custom agent reconcile recovered")
        self._healthy = True
        return len(specs)

    def _apply(self, specs: list[AgentSpec]) -> None:
        desired = {(spec.tenant_id, spec.name): spec for spec in specs}
        removed = self._known - set(desired)
        for tenant_id, name in removed:
            self._registry.deregister(name, tenant_id)
            if self._bridge_tools:
                unregister_subagent_tool(self._tools, name, tenant_id)
        for spec in desired.values():
            self._registry.register(spec)
            if self._bridge_tools:
                register_subagent_tool(self._tools, self._hub, spec)
        self._known = set(desired)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.sync_once()

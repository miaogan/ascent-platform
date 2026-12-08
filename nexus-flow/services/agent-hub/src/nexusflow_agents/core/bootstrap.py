from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from nexusflow_agents.agents.rag.core.config import settings as rag_settings
from nexusflow_agents.agents.rag.services.approvals import get_approvals
from nexusflow_agents.core.agent_store import AgentStore, build_agent_store
from nexusflow_agents.core.audit import get_audit
from nexusflow_agents.core.config import HubSettings, get_hub_settings
from nexusflow_agents.core.database import Database
from nexusflow_agents.core.executor import (
    HttpExecutor,
    LLMAgentExecutor,
    LocalExecutor,
    SandboxAgentExecutor,
)
from nexusflow_agents.core.hub import Hub
from nexusflow_agents.core.lifecycle import AgentLifecycle, BackgroundPool
from nexusflow_agents.core.local_agents import LOCAL_HANDLERS
from nexusflow_agents.core.reconcile import AgentReconciler
from nexusflow_agents.core.registry import (
    CAPABILITY_INTENT,
    CAPABILITY_MEMORY_EXTRACT,
    CAPABILITY_MEMORY_RECALL,
    CAPABILITY_SUMMARY,
    AgentRegistry,
    AgentSpec,
)
from nexusflow_agents.core.tooling import ToolRegistry, ToolService

logger = logging.getLogger(__name__)

INTENT_CAPABILITIES = frozenset({CAPABILITY_INTENT})
SUMMARY_CAPABILITIES = frozenset({CAPABILITY_SUMMARY})
MEMORY_CAPABILITIES = frozenset({CAPABILITY_MEMORY_RECALL, CAPABILITY_MEMORY_EXTRACT})


def _local_spec(name: str, capabilities: frozenset[str], priority: int) -> AgentSpec:
    return AgentSpec(
        name=f"local.{name}",
        capabilities=capabilities,
        kind="local",
        priority=priority,
    )


def _http_spec(
    name: str,
    capabilities: frozenset[str],
    endpoint: str,
    timeout_seconds: float,
    priority: int,
) -> AgentSpec:
    return AgentSpec(
        name=f"remote.{name}",
        capabilities=capabilities,
        kind="http",
        endpoint=endpoint,
        timeout_ms=max(100, int(timeout_seconds * 1000)),
        priority=priority,
    )


def build_registry(settings: HubSettings | None = None) -> AgentRegistry:
    settings = settings or get_hub_settings()
    registry = AgentRegistry()
    role = settings.role
    mode = settings.mode
    prefer_local = settings.prefer == "local"
    local_priority, remote_priority = (10, 20) if prefer_local else (20, 10)

    if role in {"intent", "summary", "memory"}:
        # Split worker: only its own capability is hosted locally.
        if role == "intent":
            registry.register(_local_spec("intent", INTENT_CAPABILITIES, 10))
        elif role == "summary":
            registry.register(_local_spec("summary", SUMMARY_CAPABILITIES, 10))
        else:
            registry.register(_local_spec("memory", MEMORY_CAPABILITIES, 10))
        return registry

    if mode in {"local", "hybrid"}:
        registry.register(_local_spec("intent", INTENT_CAPABILITIES, local_priority))
        registry.register(_local_spec("summary", SUMMARY_CAPABILITIES, local_priority))
        registry.register(_local_spec("memory", MEMORY_CAPABILITIES, local_priority))

    if mode in {"remote", "hybrid"}:
        if rag_settings.intent_url:
            registry.register(
                _http_spec(
                    "intent",
                    INTENT_CAPABILITIES,
                    rag_settings.intent_url,
                    rag_settings.intent_timeout_seconds,
                    remote_priority,
                )
            )
        if rag_settings.summary_url:
            registry.register(
                _http_spec(
                    "summary",
                    SUMMARY_CAPABILITIES,
                    rag_settings.summary_url,
                    rag_settings.summary_timeout_seconds,
                    remote_priority,
                )
            )
        if rag_settings.memory_url:
            registry.register(
                _http_spec(
                    "memory",
                    MEMORY_CAPABILITIES,
                    rag_settings.memory_url,
                    rag_settings.memory_timeout_seconds,
                    remote_priority,
                )
            )
    return registry


def build_tool_service(settings: HubSettings | None = None) -> ToolService:
    """Registers tools according to the capability switches.

    Tools are only imported when a switch is on so a default deployment has no
    extra HTTP client or workflow dependency at startup.
    """
    settings = settings or get_hub_settings()
    service = ToolService(ToolRegistry())
    if settings.tools_enabled or settings.reasoning_enabled or settings.mcp_enabled:
        from nexusflow_agents.agents.rag.tools.gateway import register_gateway_tools

        register_gateway_tools(service)
    if settings.workflow_enabled:
        from nexusflow_agents.agents.rag.tools.workflow import register_workflow_tools

        register_workflow_tools(service)
    if settings.mcp_enabled and settings.mcp_servers:
        from nexusflow_agents.mcp.client import register_mcp_tools

        register_mcp_tools(service, settings)
    return service


@dataclass
class Runtime:
    role: str
    mode: str
    registry: AgentRegistry
    hub: Hub
    lifecycle: AgentLifecycle
    http_executor: HttpExecutor
    tools: ToolService
    agent_store: AgentStore
    reconciler: AgentReconciler
    persistence: dict[str, tuple[str, Database | None, bool]]

    def readiness(self) -> dict[str, Any]:
        statuses: dict[int, dict[str, Any]] = {}
        backends: dict[str, dict[str, Any]] = {}
        for name, (driver, database, enabled) in self.persistence.items():
            if not enabled:
                continue
            if driver == "memory":
                backends[name] = {
                    "driver": "memory",
                    "enabled": True,
                    "ready": True,
                    "development_only": True,
                }
                continue
            if database is None:
                backends[name] = {
                    "driver": "postgres",
                    "enabled": True,
                    "ready": False,
                    "error_code": "missing_database",
                }
                continue
            key = id(database)
            if key not in statuses:
                statuses[key] = database.status(backend="shared").snapshot()
            backends[name] = {
                "driver": "postgres",
                "enabled": True,
                **statuses[key],
            }
        if "registry" in backends and not self.reconciler.healthy:
            backends["registry"].update(
                {
                    "ready": False,
                    "error_code": "registry_reconcile_failed",
                }
            )
        ready = all(bool(item["ready"]) for item in backends.values())
        return {
            "status": "ok" if ready else "not_ready",
            "service": "agent-hub",
            "role": self.role,
            "mode": self.mode,
            "backends": backends,
        }


def _load_custom_agents(
    registry: AgentRegistry, store: AgentStore
) -> list[AgentSpec]:
    specs = store.list()
    for spec in specs:
        registry.register(spec)
    if specs:
        logger.info("loaded %d custom agents from registry", len(specs))
    return specs


def build_runtime(settings: HubSettings | None = None) -> Runtime:
    settings = settings or get_hub_settings()
    registry = build_registry(settings)
    agent_store = build_agent_store(
        settings.registry_driver,
        settings.registry_database_url,
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
        connect_timeout_seconds=settings.database_connect_timeout_seconds,
    )
    local_executor = LocalExecutor(LOCAL_HANDLERS)
    http_executor = HttpExecutor(settings.health_timeout_seconds)
    sandbox_executor = SandboxAgentExecutor(rag_settings.gateway_url)
    # ToolService is built before the hub so LLM SubAgents can honour their
    # tool whitelist against the same registry the reasoning loop uses.
    tools = build_tool_service(settings)
    llm_executor = LLMAgentExecutor(
        base_url=rag_settings.llm_base_url,
        api_key=rag_settings.llm_api_key,
        model_name=rag_settings.llm_model,
        timeout_seconds=rag_settings.llm_timeout_seconds,
        gateway_url=rag_settings.gateway_url,
        tools=tools,
        retrieve_timeout_seconds=rag_settings.search_timeout_seconds,
    )
    background = BackgroundPool(
        settings.background_workers,
        max_pending=max(16, settings.background_workers * 8),
    )
    hub = Hub(
        registry,
        {
            "local": local_executor,
            "http": http_executor,
            "sandbox": sandbox_executor,
            "llm": llm_executor,
        },
        max_attempts=settings.max_attempts,
        fail_threshold=settings.fail_threshold,
        background=background,
    )
    bridge_tools = bool(
        settings.tools_enabled or settings.reasoning_enabled or settings.mcp_enabled
    )
    reconciler = AgentReconciler(
        agent_store,
        registry,
        tools,
        hub,
        interval_seconds=settings.registry_reconcile_seconds,
        bridge_tools=bridge_tools,
    )
    # Startup is part of the fail-closed contract: an inaccessible migration or
    # registry makes the process fail before the ASGI server accepts traffic.
    reconciler.sync_once(raise_on_error=True)
    lifecycle = AgentLifecycle(
        registry,
        http_executor,
        interval_seconds=settings.health_interval_seconds,
        fail_threshold=settings.fail_threshold,
    )
    persistence: dict[str, tuple[str, Database | None, bool]] = {
        "registry": (
            settings.registry_driver,
            getattr(agent_store, "database", None),
            True,
        )
    }
    if settings.approval_driver == "postgres":
        approvals = get_approvals()
        persistence["approval"] = (
            "postgres",
            getattr(approvals, "database", None),
            settings.hitl_enabled or settings.tools_enabled or settings.workflow_enabled,
        )
    elif settings.hitl_enabled or settings.tools_enabled or settings.workflow_enabled:
        persistence["approval"] = ("memory", None, True)

    if settings.audit_driver == "postgres":
        audit = get_audit()
        persistence["audit"] = (
            "postgres",
            getattr(audit, "database", None),
            settings.tools_enabled or settings.hitl_enabled or settings.workflow_enabled,
        )
    elif settings.tools_enabled or settings.hitl_enabled or settings.workflow_enabled:
        persistence["audit"] = ("memory", None, True)

    if settings.mcp_session_driver == "postgres":
        from nexusflow_agents.mcp.sessions import get_session_store

        sessions = get_session_store()
        persistence["mcp_sessions"] = (
            "postgres",
            getattr(sessions, "database", None),
            settings.mcp_enabled,
        )
    elif settings.mcp_enabled:
        persistence["mcp_sessions"] = ("memory", None, True)

    return Runtime(
        role=settings.role,
        mode=settings.mode,
        registry=registry,
        hub=hub,
        lifecycle=lifecycle,
        http_executor=http_executor,
        tools=tools,
        agent_store=agent_store,
        reconciler=reconciler,
        persistence=persistence,
    )

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

HUB_CALLS = Counter(
    "agent_hub_calls_total",
    "Agent hub calls by capability, agent and status",
    ["capability", "agent", "status"],
)
HUB_LATENCY = Histogram(
    "agent_hub_call_seconds",
    "Agent hub call latency by capability and agent",
    ["capability", "agent"],
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
HUB_DEGRADED = Counter(
    "agent_hub_degraded_total",
    "Calls that exhausted all local/remote agents",
    ["capability"],
)
HUB_BACKGROUND_DROPPED = Counter(
    "agent_hub_background_dropped_total",
    "Background tasks dropped because the pool was full",
    ["capability"],
)
DB_READY = Gauge(
    "agent_hub_database_ready",
    "Whether an enabled Agent Hub PostgreSQL backend passed readiness",
    ["backend"],
)
DB_ERRORS = Counter(
    "agent_hub_database_errors_total",
    "Database failures classified without connection details",
    ["backend", "operation", "code"],
)
DB_RECONNECTS = Counter(
    "agent_hub_database_reconnects_total",
    "Readiness transitions from unavailable back to available",
    ["backend"],
)
REGISTRY_RECONCILE_TOTAL = Counter(
    "agent_hub_registry_reconcile_total",
    "Periodic custom SubAgent reconciliation attempts",
    ["status"],
)
REGISTRY_CUSTOM_AGENTS = Gauge(
    "agent_hub_custom_agents",
    "Custom SubAgents currently loaded from the configured store",
)

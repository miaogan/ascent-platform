from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from typing import Any, Protocol

from nexusflow_agents.core.database import Database, get_database, safe_error_code
from nexusflow_agents.core.registry import AgentSpec

logger = logging.getLogger(__name__)


class AgentStore(Protocol):
    """Persistence for tenant-scoped custom SubAgents."""

    def list(self, tenant_id: str | None = None) -> list[AgentSpec]: ...

    def get(self, name: str, tenant_id: str) -> AgentSpec | None: ...

    def upsert(self, spec: AgentSpec, created_by: str = "") -> None: ...

    def delete(self, name: str, tenant_id: str) -> bool: ...

    def touch(self, name: str, tenant_id: str, ttl_seconds: int) -> bool: ...


class InMemoryAgentStore:
    """Explicit development-only store with the same tenant/TTL semantics."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._agents: dict[tuple[str, str], AgentSpec] = {}
        self._expires_at: dict[tuple[str, str], float] = {}

    def list(self, tenant_id: str | None = None) -> list[AgentSpec]:
        with self._lock:
            self._prune_locked()
            specs = [
                spec
                for (owner, _), spec in self._agents.items()
                if tenant_id is None or owner == tenant_id
            ]
        specs.sort(key=lambda spec: (spec.tenant_id, spec.name))
        return specs

    def get(self, name: str, tenant_id: str) -> AgentSpec | None:
        with self._lock:
            self._prune_locked()
            return self._agents.get((tenant_id, name))

    def upsert(self, spec: AgentSpec, created_by: str = "") -> None:
        with self._lock:
            key = (spec.tenant_id, spec.name)
            self._agents[key] = replace(spec, created_by=created_by or spec.created_by)
            self._expires_at[key] = (
                time.monotonic() + spec.ttl_seconds if spec.ttl_seconds > 0 else 0.0
            )

    def delete(self, name: str, tenant_id: str) -> bool:
        with self._lock:
            key = (tenant_id, name)
            self._expires_at.pop(key, None)
            return self._agents.pop(key, None) is not None

    def touch(self, name: str, tenant_id: str, ttl_seconds: int) -> bool:
        with self._lock:
            self._prune_locked()
            key = (tenant_id, name)
            if key not in self._agents:
                return False
            self._expires_at[key] = (
                time.monotonic() + ttl_seconds if ttl_seconds > 0 else 0.0
            )
            return True

    def clear(self) -> None:
        with self._lock:
            self._agents.clear()
            self._expires_at.clear()

    def _prune_locked(self) -> None:
        now = time.monotonic()
        expired = [
            key
            for key, expires_at in self._expires_at.items()
            if expires_at > 0 and expires_at <= now
        ]
        for key in expired:
            self._agents.pop(key, None)
            self._expires_at.pop(key, None)


class PostgresAgentStore:
    """Postgres-backed custom SubAgent registry with pooled shared migrations."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        connect_timeout_seconds: float = 5.0,
        database: Database | None = None,
    ) -> None:
        self.database = database or get_database(
            dsn,
            min_size=min_size,
            max_size=max_size,
            connect_timeout_seconds=connect_timeout_seconds,
        )

    def _connect(self):
        return self.database.connection()

    def list(self, tenant_id: str | None = None) -> list[AgentSpec]:
        with self.database.connection() as conn:
            self._delete_expired(conn)
            if tenant_id is None:
                rows = conn.execute(
                    """
                    SELECT * FROM custom_agents
                    WHERE ttl_seconds = 0
                       OR updated_at + make_interval(secs => ttl_seconds) > NOW()
                    ORDER BY tenant_id, name
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM custom_agents
                    WHERE tenant_id = %s
                      AND (
                        ttl_seconds = 0
                        OR updated_at + make_interval(secs => ttl_seconds) > NOW()
                      )
                    ORDER BY name
                    """,
                    (tenant_id,),
                ).fetchall()
        return [spec_from_row(row) for row in rows]

    def get(self, name: str, tenant_id: str) -> AgentSpec | None:
        with self.database.connection() as conn:
            self._delete_expired(conn)
            row = conn.execute(
                """
                SELECT * FROM custom_agents
                WHERE tenant_id = %s AND name = %s
                  AND (
                    ttl_seconds = 0
                    OR updated_at + make_interval(secs => ttl_seconds) > NOW()
                  )
                """,
                (tenant_id, name),
            ).fetchone()
        return spec_from_row(row) if row else None

    def upsert(self, spec: AgentSpec, created_by: str = "") -> None:
        from psycopg.types.json import Jsonb

        with self.database.connection() as conn:
            conn.execute(
                """
                INSERT INTO custom_agents (
                    tenant_id, name, capabilities, kind, endpoint, timeout_ms,
                    priority, ttl_seconds, version, input_schema, output_schema,
                    permissions, tenant_scope, tools, skills, sandbox, prompt,
                    kb_ids, model, max_turns, token_budget, risk, created_by
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s
                )
                ON CONFLICT (tenant_id, name) DO UPDATE SET
                    capabilities = EXCLUDED.capabilities,
                    kind = EXCLUDED.kind,
                    endpoint = EXCLUDED.endpoint,
                    timeout_ms = EXCLUDED.timeout_ms,
                    priority = EXCLUDED.priority,
                    ttl_seconds = EXCLUDED.ttl_seconds,
                    version = EXCLUDED.version,
                    input_schema = EXCLUDED.input_schema,
                    output_schema = EXCLUDED.output_schema,
                    permissions = EXCLUDED.permissions,
                    tenant_scope = EXCLUDED.tenant_scope,
                    tools = EXCLUDED.tools,
                    skills = EXCLUDED.skills,
                    sandbox = EXCLUDED.sandbox,
                    prompt = EXCLUDED.prompt,
                    kb_ids = EXCLUDED.kb_ids,
                    model = EXCLUDED.model,
                    max_turns = EXCLUDED.max_turns,
                    token_budget = EXCLUDED.token_budget,
                    risk = EXCLUDED.risk,
                    updated_at = NOW()
                """,
                (
                    spec.tenant_id,
                    spec.name,
                    Jsonb(sorted(spec.capabilities)),
                    spec.kind,
                    spec.endpoint,
                    spec.timeout_ms,
                    spec.priority,
                    spec.ttl_seconds,
                    spec.version,
                    Jsonb(spec.input_schema),
                    Jsonb(spec.output_schema),
                    Jsonb(sorted(spec.permissions)),
                    spec.tenant_scope,
                    Jsonb(sorted(spec.tools)),
                    Jsonb(sorted(spec.skills)),
                    Jsonb(spec.sandbox),
                    spec.prompt,
                    Jsonb(sorted(spec.kb_ids)),
                    spec.model,
                    spec.max_turns,
                    spec.token_budget,
                    spec.risk,
                    created_by,
                ),
            )

    def delete(self, name: str, tenant_id: str) -> bool:
        with self.database.connection() as conn:
            result = conn.execute(
                "DELETE FROM custom_agents WHERE tenant_id = %s AND name = %s",
                (tenant_id, name),
            )
        return bool(result.rowcount)

    def touch(self, name: str, tenant_id: str, ttl_seconds: int) -> bool:
        with self.database.connection() as conn:
            self._delete_expired(conn)
            result = conn.execute(
                """
                UPDATE custom_agents
                SET ttl_seconds = %s, updated_at = NOW()
                WHERE tenant_id = %s AND name = %s
                """,
                (max(0, ttl_seconds), tenant_id, name),
            )
        return bool(result.rowcount)

    def clear(self) -> None:
        with self.database.connection() as conn:
            conn.execute("DELETE FROM custom_agents")

    @staticmethod
    def _delete_expired(conn) -> None:
        conn.execute(
            """
            DELETE FROM custom_agents
            WHERE ttl_seconds > 0
              AND updated_at + make_interval(secs => ttl_seconds) <= NOW()
            """
        )


def spec_from_row(row: dict[str, Any]) -> AgentSpec:
    capabilities = row.get("capabilities") or []
    permissions = row.get("permissions") or []
    tools = row.get("tools") or []
    skills = row.get("skills") or []
    kb_ids = row.get("kb_ids") or []
    return AgentSpec(
        name=str(row["name"]),
        capabilities=frozenset(str(item) for item in capabilities),
        kind=str(row.get("kind") or "http"),  # type: ignore[arg-type]
        endpoint=str(row.get("endpoint") or ""),
        timeout_ms=int(row.get("timeout_ms") or 5000),
        priority=int(row.get("priority") or 100),
        ttl_seconds=int(row.get("ttl_seconds") or 0),
        version=str(row.get("version") or "1.0"),
        input_schema=dict(row.get("input_schema") or {}),
        output_schema=dict(row.get("output_schema") or {}),
        permissions=frozenset(str(item) for item in permissions),
        tenant_scope=str(row.get("tenant_scope") or ""),
        tools=frozenset(str(item) for item in tools),
        skills=frozenset(str(item) for item in skills),
        sandbox=dict(row.get("sandbox") or {}),
        prompt=str(row.get("prompt") or ""),
        kb_ids=frozenset(str(item) for item in kb_ids),
        model=str(row.get("model") or ""),
        max_turns=int(row.get("max_turns") or 0),
        token_budget=int(row.get("token_budget") or 0),
        risk=str(row.get("risk") or "read"),  # type: ignore[arg-type]
        tenant_id=str(row["tenant_id"]),
        created_by=str(row.get("created_by") or ""),
    )


def build_agent_store(
    driver: str,
    dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
    connect_timeout_seconds: float = 5.0,
) -> AgentStore:
    """Build the explicitly selected store; PostgreSQL failures are fatal."""
    if driver == "memory":
        return InMemoryAgentStore()
    if driver != "postgres":
        raise ValueError(f"unsupported agent registry driver: {driver}")
    if not dsn:
        raise ValueError(
            "AGENT_HUB_REGISTRY_DRIVER=postgres requires "
            "AGENT_HUB_REGISTRY_DATABASE_URL"
        )
    try:
        return PostgresAgentStore(
            dsn,
            min_size=min_size,
            max_size=max_size,
            connect_timeout_seconds=connect_timeout_seconds,
        )
    except Exception as exc:
        logger.error(
            "agent registry database unavailable code=%s",
            safe_error_code(exc, "registry_init_error"),
        )
        raise

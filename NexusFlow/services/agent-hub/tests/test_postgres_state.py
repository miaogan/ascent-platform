from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from nexusflow_agents.agents.rag.services.approvals import (
    ApprovalConflict,
    PostgresApprovalService,
)
from nexusflow_agents.api import admin as admin_api
from nexusflow_agents.api import call as call_api
from nexusflow_agents.core.agent_store import PostgresAgentStore
from nexusflow_agents.core.audit import (
    PostgresAuditLog,
    _month_start,
    _next_month,
    _partition_names,
)
from nexusflow_agents.core.bootstrap import build_runtime
from nexusflow_agents.core.config import HubSettings
from nexusflow_agents.core.database import (
    Database,
    DatabaseUnavailable,
    get_database,
)
from nexusflow_agents.core.executor import HttpExecutor
from nexusflow_agents.core.hub import Hub
from nexusflow_agents.core.reconcile import AgentReconciler
from nexusflow_agents.core.registry import AgentRegistry, AgentSpec
from nexusflow_agents.core.tooling import ToolRegistry, ToolService
from nexusflow_agents.mcp.sessions import PostgresSessionStore, SessionStoreUnavailable

DSN = os.environ.get("AGENT_HUB_TEST_DATABASE_URL", "")

if os.environ.get("REQUIRE_AGENT_HUB_POSTGRES_TESTS") == "1" and not DSN:
    raise RuntimeError(
        "PostgreSQL integration tests are required, but "
        "AGENT_HUB_TEST_DATABASE_URL is not configured"
    )

pytestmark = pytest.mark.skipif(
    not DSN,
    reason="set AGENT_HUB_TEST_DATABASE_URL to run Postgres state integration tests",
)


def _agent_spec(
    name: str = "durable.agent", tenant_id: str = "t-durable"
) -> AgentSpec:
    return AgentSpec(
        name=name,
        capabilities=frozenset({"agent.call"}),
        kind="http",
        endpoint="http://127.0.0.1:9100",
        timeout_ms=7000,
        priority=9,
        ttl_seconds=0,
        version="2.3",
        input_schema={"type": "object", "required": ["message"]},
        output_schema={"type": "object"},
        permissions=frozenset({"search:use"}),
        tenant_scope=tenant_id,
        tools=frozenset({"search.query"}),
        skills=frozenset({"finance.review"}),
        model="deepseek-chat",
        max_turns=4,
        token_budget=5000,
        risk="read",
        tenant_id=tenant_id,
    )


def _database() -> Database:
    return Database(DSN, min_size=1, max_size=4, connect_timeout_seconds=5)


def _wait_for(predicate: Any, timeout: float = 2.5) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "replica did not converge in bound"
        time.sleep(0.05)


def test_postgres_schema_initializes_concurrently_and_repeatedly() -> None:
    def open_database(_: int) -> tuple[bool, tuple[str, ...]]:
        database = _database()
        try:
            status = database.status(backend="test")
            return status.ready, status.migrations
        finally:
            database.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(open_database, range(4)))

    assert all(ready for ready, _ in results)
    assert all("001_agent_hub_state.sql" in migrations for _, migrations in results)

    get_database.cache_clear()
    database = _database()
    try:
        assert database.status(backend="test").ready is True
    finally:
        database.close()
        get_database.cache_clear()


def test_postgres_agent_store_round_trips_all_fields_and_restarts() -> None:
    first_database = _database()
    second_database = _database()
    first = PostgresAgentStore(DSN, database=first_database)
    second = PostgresAgentStore(DSN, database=second_database)
    tenant = "t-crud-" + uuid.uuid4().hex[:8]
    other = "t-other-" + uuid.uuid4().hex[:8]
    spec = _agent_spec("full.agent", tenant)
    other_spec = _agent_spec("full.agent", other)
    try:
        first.upsert(spec, created_by="creator")
        first.upsert(other_spec, created_by="other-creator")
        restored = second.get("full.agent", tenant)

        assert restored is not None
        assert restored.created_by == "creator"
        assert restored.capabilities == spec.capabilities
        assert restored.kind == spec.kind
        assert restored.endpoint == spec.endpoint
        assert restored.timeout_ms == spec.timeout_ms
        assert restored.priority == spec.priority
        assert restored.version == spec.version
        assert restored.input_schema == spec.input_schema
        assert restored.output_schema == spec.output_schema
        assert restored.permissions == spec.permissions
        assert restored.tenant_scope == spec.tenant_scope
        assert restored.tools == spec.tools
        assert restored.skills == spec.skills
        assert restored.model == spec.model
        assert restored.max_turns == spec.max_turns
        assert restored.token_budget == spec.token_budget
        assert restored.risk == spec.risk
        assert [item.tenant_id for item in second.list(tenant)] == [tenant]
        assert [item.tenant_id for item in second.list(other)] == [other]

        assert second.delete("full.agent", tenant) is True
        assert first.get("full.agent", tenant) is None
        assert first.get("full.agent", other) is not None
    finally:
        first.clear()
        first_database.close()
        second_database.close()
        get_database.cache_clear()


def test_postgres_ttl_and_concurrent_upsert_delete_stay_consistent() -> None:
    database = _database()
    store = PostgresAgentStore(DSN, database=database)
    tenant = "t-concurrent-" + uuid.uuid4().hex[:8]
    spec = _agent_spec("race.agent", tenant)
    ttl_spec = AgentSpec(
        name="ttl.agent",
        capabilities=frozenset({"agent.call"}),
        kind="http",
        endpoint="http://127.0.0.1:9100",
        ttl_seconds=1,
        tenant_id=tenant,
    )
    try:
        store.upsert(ttl_spec)
        assert store.get("ttl.agent", tenant) is not None
        time.sleep(2.1)
        assert store.get("ttl.agent", tenant) is None

        for _ in range(10):
            with ThreadPoolExecutor(max_workers=2) as pool:
                upsert = pool.submit(store.upsert, spec)
                delete = pool.submit(store.delete, spec.name, tenant)
                upsert.result()
                delete.result()
            listed = store.list(tenant)
            fetched = store.get(spec.name, tenant)
            assert (fetched is not None) is any(item.name == spec.name for item in listed)
            assert len([item for item in listed if item.name == spec.name]) <= 1
    finally:
        store.clear()
        database.close()
        get_database.cache_clear()


def test_postgres_registry_reconciles_sql_and_api_writes_across_replicas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API create/delete on A and SQL write both converge on B."""

    class AgentHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers.get("content-length", "0"))
            payload = json.loads(self.rfile.read(size) or b"{}")
            body = json.dumps({"echo": payload, "handled": True}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/call"

    database_a = _database()
    database_b = _database()
    store_a = PostgresAgentStore(DSN, database=database_a)
    store_b = PostgresAgentStore(DSN, database=database_b)
    registry_a = AgentRegistry()
    registry_b = AgentRegistry()
    hub_a = Hub(registry_a, {"http": HttpExecutor(2)})
    hub_b = Hub(registry_b, {"http": HttpExecutor(2)})
    tools_a = ToolService(ToolRegistry())
    tools_b = ToolService(ToolRegistry())
    reconciler_b = AgentReconciler(
        store_b,
        registry_b,
        tools_b,
        hub_b,
        interval_seconds=0.2,
        bridge_tools=True,
    )
    tenant = "t-replica-" + uuid.uuid4().hex[:8]
    name = "dynamic.agent"

    app = FastAPI()
    app.include_router(admin_api.router)
    monkeypatch.setattr(
        admin_api,
        "get_hub_settings",
        lambda: HubSettings(_env_file=None, dynamic_registration=True),
    )
    monkeypatch.setattr(admin_api, "get_registry", lambda: registry_a)
    monkeypatch.setattr(admin_api, "get_agent_store", lambda: store_a)
    monkeypatch.setattr(admin_api, "get_tools", lambda: tools_a)
    monkeypatch.setattr(admin_api, "get_hub", lambda: hub_a)
    client = TestClient(app)
    reconciler_b.start()

    try:
        response = client.post(
            "/v1/agents",
            json={
                "name": name,
                "capabilities": ["agent.call"],
                "endpoint": endpoint,
                "skills": ["durable.review"],
            },
            headers={"x-tenant-id": tenant, "x-user-id": "creator"},
        )
        assert response.status_code == 201
        _wait_for(lambda: registry_b.get(name, tenant) is not None)
        assert registry_b.get(name, tenant) is not None
        tool_name = f"subagent.{name}"
        assert tool_name in {item["name"] for item in tools_b.specs(tenant)}

        # A fresh process/runtime over replica B must expose the API-created
        # agent through the public call endpoint without contacting replica A.
        call_app = FastAPI()
        call_app.include_router(call_api.router)
        monkeypatch.setattr(call_api, "get_hub", lambda: hub_b)
        monkeypatch.setattr(call_api, "get_tools", lambda: tools_b)
        call_client = TestClient(call_app)
        restarted = call_client.post(
            "/v1/call",
            json={
                "agent": {
                    "name": name,
                    "capability": "agent.call",
                    "input": {"message": "after restart"},
                }
            },
            headers={"x-tenant-id": tenant},
        )
        assert restarted.status_code == 200
        assert restarted.json()["data"]["handled"] is True

        tool_result = tools_b.call(
            tool_name, {"message": "persist me"}, {"tenant_id": tenant}
        )
        assert tool_result["handled"] is True
        assert tool_result["echo"] == {"message": "persist me"}

        updated = client.post(
            "/v1/agents",
            json={
                "name": name,
                "capabilities": ["agent.call"],
                "endpoint": endpoint,
                "priority": 3,
            },
            headers={"x-tenant-id": tenant, "x-user-id": "updater"},
        )
        assert updated.status_code == 201
        persisted = store_b.get(name, tenant)
        assert persisted is not None and persisted.created_by == "creator"
        _wait_for(
            lambda: registry_b.get(name, tenant) is not None
            and registry_b.get(name, tenant).priority == 3
        )

        direct_name = "sql.direct"
        with database_b.connection() as conn:
            conn.execute(
                """
                INSERT INTO custom_agents (
                    tenant_id, name, capabilities, kind, endpoint, risk
                ) VALUES (
                    %s, %s, '["agent.call"]'::jsonb, 'http', %s, 'read'
                )
                """,
                (tenant, direct_name, endpoint),
            )
        _wait_for(lambda: registry_b.get(direct_name, tenant) is not None)
        assert registry_b.get(direct_name, tenant) is not None

        deleted = client.delete(
            f"/v1/agents/{name}", headers={"x-tenant-id": tenant}
        )
        assert deleted.status_code == 200
        _wait_for(lambda: registry_b.get(name, tenant) is None)
        assert registry_b.get(name, tenant) is None
        assert tool_name not in {item["name"] for item in tools_b.specs(tenant)}
    finally:
        reconciler_b.stop()
        server.shutdown()
        server.server_close()
        store_a.clear()
        database_a.close()
        database_b.close()
        get_database.cache_clear()


def test_unreachable_postgres_fails_without_exposing_dsn() -> None:
    dsn = "postgresql://user:very-secret@127.0.0.1:1/missing?connect_timeout=1"
    with pytest.raises(DatabaseUnavailable) as raised:
        Database(dsn, connect_timeout_seconds=0.2)

    assert "very-secret" not in str(raised.value)
    assert "127.0.0.1" not in str(raised.value)


def test_runtime_readiness_uses_real_postgres() -> None:
    settings = HubSettings(
        _env_file=None,
        registry_driver="postgres",
        registry_database_url=DSN,
        database_pool_min_size=1,
        database_pool_max_size=2,
    )
    runtime = build_runtime(settings)
    try:
        readiness = runtime.readiness()
        assert readiness["status"] == "ok"
        assert readiness["backends"]["registry"]["driver"] == "postgres"
        assert readiness["backends"]["registry"]["ready"] is True
        assert "postgresql://" not in json.dumps(readiness)
    finally:
        runtime.reconciler.stop()
        runtime.hub.shutdown()
        assert isinstance(runtime.agent_store, PostgresAgentStore)
        runtime.agent_store.database.close()
        get_database.cache_clear()


def test_postgres_approvals_are_shared_between_replicas() -> None:
    first = PostgresApprovalService(DSN)
    second = PostgresApprovalService(DSN)  # simulates another pod
    tenant = "t-test-" + uuid.uuid4().hex[:8]
    record = first.create(
        "sandbox.execute",
        {"code": "print(1)"},
        "execute",
        {"tenant_id": tenant, "user_id": "u1"},
        ttl_seconds=60,
    )
    try:
        assert second.get(record.id) is not None
        assert [item["id"] for item in second.list(status="pending", tenant_id=tenant)] == [record.id]

        decided = second.decide(record.id, "approve", decided_by="reviewer", tenant_id=tenant)
        assert decided.status == "approved"
        assert first.is_approved(record.id, "sandbox.execute") is True

        with pytest.raises(ApprovalConflict):
            first.decide(record.id, "reject", decided_by="reviewer", tenant_id=tenant)
    finally:
        with first._connect() as conn:
            conn.execute("DELETE FROM agent_approvals WHERE id = %s", (record.id,))


def test_postgres_audit_trail_is_queryable() -> None:
    audit = PostgresAuditLog(DSN)
    tenant = "t-audit-" + uuid.uuid4().hex[:8]
    event = audit.record(
        "tool.call",
        tenant_id=tenant,
        user_id="u1",
        trace_id="tr-1",
        resource="demo.echo",
        risk="write",
        decision="allowed",
        detail={"ok": True},
    )
    try:
        events = audit.list(tenant_id=tenant, action="tool.call")
        assert events and events[0]["id"] == event.id
        assert events[0]["resource"] == "demo.echo"
        assert events[0]["decision"] == "allowed"
        assert events[0]["detail"] == {"ok": True}
    finally:
        with audit._connect() as conn:
            conn.execute("DELETE FROM audit_logs WHERE id = %s", (event.id,))


def test_postgres_audit_partitions_create_concurrently_per_schema() -> None:
    schema = "audit_race_" + uuid.uuid4().hex[:10]
    setup_database = _database()
    instances: list[PostgresAuditLog] = []
    instances_lock = threading.Lock()
    try:
        with setup_database.connection() as conn:
            conn.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
            )
        setup_database.close()

        race_dsn = make_conninfo(DSN, options=f"-csearch_path={schema}")
        migrated = Database(race_dsn, min_size=1, max_size=2)
        migrated.close()

        barrier = threading.Barrier(4)

        def initialize_audit(_: int) -> set[str]:
            barrier.wait(timeout=5)
            audit = PostgresAuditLog(race_dsn)
            with instances_lock:
                instances.append(audit)
            with audit._connect() as conn:
                return set(_partition_names(conn))

        with ThreadPoolExecutor(max_workers=4) as pool:
            partition_sets = list(pool.map(initialize_audit, range(4)))

        month = _month_start(datetime.now(UTC))
        expected = {
            f"audit_logs_p{month.year:04d}{month.month:02d}",
            f"audit_logs_p{_next_month(month).year:04d}{_next_month(month).month:02d}",
        }
        assert all(expected <= partitions for partitions in partition_sets)
    finally:
        setup_database.close()
        for audit in instances:
            audit.database.close()
        cleanup_database = _database()
        try:
            with cleanup_database.connection() as conn:
                conn.execute(
                    sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                        sql.Identifier(schema)
                    )
                )
        finally:
            cleanup_database.close()


def test_postgres_mcp_sessions_are_shared_between_replicas() -> None:
    first = PostgresSessionStore(DSN)
    second = PostgresSessionStore(DSN)  # simulates another pod
    session_id = "mcp-" + uuid.uuid4().hex[:8]
    first.create(session_id, "t-mcp", "fp-0")
    try:
        assert second.exists(session_id) is True
        assert second.tenant(session_id) == "t-mcp"
        assert second.list_fingerprint(session_id) == "fp-0"

        second.subscribe(session_id, "nexusflow://agents", "hash-1")
        assert first.subscriptions(session_id) == {"nexusflow://agents": "hash-1"}

        second.set_fingerprint(session_id, "nexusflow://agents", "hash-2")
        assert first.subscriptions(session_id) == {"nexusflow://agents": "hash-2"}

        second.set_list_fingerprint(session_id, "fp-1")
        assert first.list_fingerprint(session_id) == "fp-1"

        second.unsubscribe(session_id, "nexusflow://agents")
        assert first.subscriptions(session_id) == {}
    finally:
        first.delete(session_id)
    assert second.exists(session_id) is False


def test_postgres_mcp_database_failure_is_distinct_and_readiness_red() -> None:
    database = _database()
    store = PostgresSessionStore(DSN, database=database)
    database.close()

    status = database.status(backend="mcp_sessions")
    assert status.ready is False
    assert status.code

    with pytest.raises(SessionStoreUnavailable) as lookup:
        store.exists("missing")
    assert lookup.value.operation == "exists"
    assert "postgresql://" not in str(lookup.value)

    with pytest.raises(SessionStoreUnavailable) as tenant:
        store.tenant("missing")
    assert tenant.value.operation == "tenant"
    assert tenant.value.code

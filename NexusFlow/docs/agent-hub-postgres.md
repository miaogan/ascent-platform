# Agent Hub PostgreSQL persistence

Agent Hub treats PostgreSQL as its durable source of truth when a backend is
configured with `driver=postgres`. It does not fall back to process memory when
the DSN is missing, the pool cannot connect, or a migration fails. An explicit
`driver=memory` remains available for local development and tests only.

## Backends and configuration

The existing environment variables are the complete public contract:

| Backend | Driver variable | DSN variable | Tables |
| --- | --- | --- | --- |
| Custom SubAgents | `AGENT_HUB_REGISTRY_DRIVER` | `AGENT_HUB_REGISTRY_DATABASE_URL` | `custom_agents` |
| HITL approvals | `AGENT_HUB_APPROVAL_DRIVER` | `AGENT_HUB_STATE_DATABASE_URL` | `agent_approvals` |
| Audit trail | `AGENT_HUB_AUDIT_DRIVER` | `AGENT_HUB_STATE_DATABASE_URL` | `audit_logs` |
| MCP sessions | `AGENT_HUB_MCP_SESSION_DRIVER` | `AGENT_HUB_STATE_DATABASE_URL` | `mcp_sessions` |

Registry and state data can share one PostgreSQL instance/database or use
separate DSNs. Enabled backends that share a DSN also share one bounded pool per
process. DSNs must come from environment variables or a deployment Secret; do
not place credentials in Compose, ConfigMaps, source, logs, health responses, or
issue comments.

`APP_ENV=prod` requires PostgreSQL for all four drivers. Startup fails if any
driver remains `memory`. In development, setting `APP_ENV=dev` and selecting
`memory` explicitly is supported.

Additional tuning:

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGENT_HUB_DATABASE_POOL_MIN_SIZE` | `1` | Warm connections per DSN |
| `AGENT_HUB_DATABASE_POOL_MAX_SIZE` | `10` | Maximum connections per DSN per process |
| `AGENT_HUB_DATABASE_CONNECT_TIMEOUT_SECONDS` | `5` | Connection/acquire timeout |
| `AGENT_HUB_REGISTRY_RECONCILE_SECONDS` | `2` | Cross-replica custom SubAgent convergence interval |

Size pools against PostgreSQL's connection limit. With one DSN, every Agent Hub
replica uses at most `AGENT_HUB_DATABASE_POOL_MAX_SIZE` connections because the
registry, approval, audit, and session stores share the same pool. Separate DSNs
create separate pools. Keep headroom for migrations, administration, and other
services; do not simply multiply the maximum by replicas and consume the server
limit.

## Startup, migrations, and readiness

Migrations are versioned SQL files under
`services/agent-hub/src/nexusflow_agents/migrations/`. On startup, a process:

1. Opens and warms the pooled connection set.
2. Takes a PostgreSQL advisory transaction lock.
3. Creates or verifies `agent_hub_schema_migrations`.
4. Applies unapplied migrations and verifies checksums of applied files.
5. Releases the lock.
6. Loads custom SubAgents before serving traffic.

Concurrent replicas therefore serialize migration execution without racing on
DDL. Re-running the same image is idempotent. Editing an already-applied
migration fails startup; add a new migration instead.

Audit month partitions use a separate per-schema PostgreSQL advisory
transaction lock. Replicas starting together, or crossing a month boundary at
the same time, serialize the current and next partition creation instead of
racing on `CREATE TABLE IF NOT EXISTS ... PARTITION OF`.

`/healthz` is process liveness only and stays `200` while the process can serve
HTTP. `/readyz` checks every enabled backend, PostgreSQL connectivity, and the
required migration versions. It returns `503` with per-backend driver/readiness
fields and bounded error codes when a dependency is unavailable. It never
returns a DSN or credential.

MCP session database failures are also explicit: they return HTTP `503` with
`code=mcp_session_unavailable`, the failed operation and a bounded driver error
code. They are never converted to a missing session (`404`) or an empty tenant.
Once the shared database check fails, `/readyz` returns `503` for the enabled
MCP session backend until connectivity recovers.

Approval and audit writes retain bounded operational error handling so a
database outage does not turn an already-authorized request into an unexplained
exception. `/readyz` still reports the backend unavailable, allowing the load
balancer to remove the replica. Approval decisions themselves use database-side
status predicates so only the first decision wins.

## Custom SubAgent consistency

PostgreSQL is authoritative for the registry. Every replica reconciles the full
custom-agent set on `AGENT_HUB_REGISTRY_RECONCILE_SECONDS`, removing deleted
agents and refreshing changed definitions in its local scheduler and
`subagent.<name>` tool bridge. A failed poll keeps the last known good local set
but readiness fails through the database check. A successful restart loads the
database contents before accepting traffic.

TTL values are stored with the row. Expired rows are pruned during registry
reconciliation and never reloaded. Keys are `(tenant_id, name)`, so identical
agent names in different tenants cannot overwrite each other. Concurrent
upserts and deletes settle on the final database state; the next reconciliation
removes local ghosts.

Periodic reconciliation updates the registered definition without resetting
the runtime health streak. Health probe failures therefore continue to
accumulate across reconciliation ticks and an unhealthy remote SubAgent is
removed from routing at the configured threshold.

The implementation intentionally uses periodic reconciliation rather than
`LISTEN/NOTIFY`. It is simpler to operate through poolers and has a hard,
measurable convergence bound. Lower `AGENT_HUB_REGISTRY_RECONCILE_SECONDS` when
a shorter bound is required and account for the added query load.

## Database initialization and permissions

For a dedicated database, create an application role and database outside the
application, then grant only what the service needs:

```sql
CREATE ROLE agent_hub LOGIN PASSWORD :'agent_hub_password';
CREATE DATABASE agent_hub OWNER agent_hub;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE agent_hub TO agent_hub;
GRANT USAGE, CREATE ON SCHEMA public TO agent_hub;
```

The first deploy needs `CREATE` on the target schema to create migration tables,
application tables, indexes, and audit partitions. A hardened split-role setup
can run migrations with a migration role and run the service with a runtime role
holding `SELECT`, `INSERT`, `UPDATE`, and `DELETE` on the four Agent Hub tables.
If the runtime role lacks future DDL rights, apply new migrations as a separate
pre-deploy migration job before rolling out the new image.

`audit_logs` is range-partitioned by month. The process pre-creates the current
and next month and performs hourly retention maintenance. The migration role
needs ownership or equivalent rights over partition children if retention uses
`DROP TABLE`. Existing non-partitioned `audit_logs` tables continue to operate
with row deletes and require a planned table migration to gain partition
retention.

## Backup and restore

Take a consistent logical backup with `pg_dump` using a credential supplied by
the environment or `.pgpass`, not by embedding a password in a committed command:

```bash
pg_dump --format=custom --no-owner --file=agent-hub.dump "$AGENT_HUB_BACKUP_DSN"
pg_restore --clean --if-exists --no-owner --dbname="$AGENT_HUB_RESTORE_DSN" agent-hub.dump
```

Back up all four tables plus `agent_hub_schema_migrations`; restoring only
`custom_agents` loses approvals, audit history, and MCP session metadata. For
point-in-time recovery, use the PostgreSQL cluster's WAL archive and restore the
database to a new instance first, then validate `/readyz` and agent read/write
paths before switching traffic. Test restore into an isolated database at least
before each release that changes migrations.

## Upgrade and rollback

1. Run a backup and confirm restore access.
2. Start one new replica or a pre-deploy migration job against a staging copy.
3. Confirm `/readyz` reports all enabled backends and all migration versions.
4. Roll out the new image. Existing replicas keep serving until readiness on the
   new replicas passes.
5. Exercise create/update/list/delete and approval/session reads on two replicas.

The client checksum must match the image in each replica. Application rollback is
safe while the older image understands the current schema. Migrations are
forward-only by default; do not delete rows from
`agent_hub_schema_migrations`. If a release is incompatible with the previous
image, roll back the database from the pre-upgrade backup or restore snapshot
before restoring the old image.

## Local reproduction

Run an isolated temporary PostgreSQL instance:

```bash
docker run --rm -d --name agent-hub-pg \
  -e POSTGRES_USER=nexusflow \
  -e POSTGRES_PASSWORD=agent-hub-test-only \
  -e POSTGRES_DB=agent_hub_test \
  -p 127.0.0.1:55432:5432 postgres:16-alpine

cd NexusFlow/services/agent-hub
AGENT_HUB_TEST_DATABASE_URL='postgresql://nexusflow:agent-hub-test-only@127.0.0.1:55432/agent_hub_test' \
REQUIRE_AGENT_HUB_POSTGRES_TESTS=1 \
  python -m pytest tests/test_postgres_state.py -q -rs

docker rm -f agent-hub-pg
```

The integration file is skipped when `AGENT_HUB_TEST_DATABASE_URL` is absent.
That skip is not a passing PostgreSQL result. It covers concurrent/repeated
startup, full-field CRUD and tenant isolation, restart persistence, API and SQL
changes converging on another replica, `/v1/call`, TTL cleanup, concurrent
upsert/delete, concurrent audit partition creation, approval/audit/session
cross-replica visibility, and unreachable database behavior.

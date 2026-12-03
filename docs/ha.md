# Local multi-replica HA verification

The local HA profile validates application correctness under multiple replicas. It is
not a production cluster and does not prove middleware high availability.

## Topology

Two Compose projects are used:

- `epic-blend-ha`: NexusFlow services and shared middleware on network
  `epic-blend-ha`.
- `epic-blend-ha-apps`: learner backend/frontend plus the Nginx edge.

The single-node stack at port `8080` remains independent. HA uses port `18080` and a
separate PostgreSQL volume/database for learner data.

Required application replicas:

- gateway
- auth service
- user service
- query service
- processing worker
- learner backend
- learner frontend

PostgreSQL, Redis, RabbitMQ, Qdrant, and object storage are shared. No session,
revocation, rate-limit, idempotency, or task-claim state may depend on a request
remaining on one replica.

## Start and stop

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action up -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action status -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action verify -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action down
```

`down` preserves named volumes. Use the scripts' explicit clean/remove operations
only when local data loss is intended.

## What was verified

The 2026-12-03 local run started 24 containers and confirmed two healthy replicas for
every required application service.

| Area | Evidence |
| --- | --- |
| Identity | Login, `/v1/me`, `/api/me`, refresh, logout, password change, and disabled tokens worked across replicas. |
| Token invalidation | Old access and refresh tokens returned `401` after logout/password change. |
| Shared rate limits | A 6 RPM key produced one success and seven `429`s across two gateways; a tenant burst was split across both gateways without doubling the quota. |
| Redis outage | Both gateway and learner backend returned `503`; traffic recovered after Redis resumed. |
| Rolling replacement | Twelve target replicas were terminated one at a time; replacements became healthy and continuous probes saw no unhandled 5xx. |
| Database initialization | Two empty learner backends started concurrently; PostgreSQL advisory locking produced one schema/seed initialization. |
| Upload and webhook | A file uploaded through one backend was readable through another; duplicate `task.completed` delivery produced one persisted event. |
| Product E2E | RAG, sandbox, no-op workflow, upload/parse, frontend, and `/admin/engine/` worked through the single edge. |

## Fault commands

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action rolling -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action redis-fault -Replicas 2
```

The rolling drill kills exact local container names and lets the harness recreate the
expected task. Compose does not provide Kubernetes controller semantics; this
compensation must not be described as a production rollout.

The Redis drill pauses shared Redis, verifies fail-closed responses, resumes Redis,
and checks that protected traffic returns to `200`.

## Capacity rerun

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action capacity
```

The harness runs the same four-concurrency paths at one and two replicas. Interpret
successful requests, `429` count, latency, CPU/RSS, PostgreSQL connections, and Redis
clients together. A higher request rate dominated by `429` is not additional capacity.

Current results are in [Capacity](capacity.md).

## Known limitations

- Middleware is single-instance and is not failed over.
- Docker Desktop scale-out is not a substitute for Kubernetes readiness, PDB, anti-
  affinity, or rolling-update behavior.
- The capacity workload uses local/no external-model inference and cannot predict
  hosted model latency or quota.
- Long-running SSE and workflow behavior under real model latency still needs a
  dedicated production-like test.
- Delegated service-token calls still need end-user audit attribution.

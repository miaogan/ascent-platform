# Deployment

This repository supports one architecture with two local topologies:

1. **Single-node local**: one application instance per service, designed for
   development and acceptance on `http://127.0.0.1:8080`.
2. **Local multi-replica HA harness**: two replicas for selected application services,
   one edge, and the same shared data stores on `http://127.0.0.1:18080`.

Neither mode is a production deployment recipe. Production must add TLS, domain and
CORS policy, secret management, managed data services, resource limits, backup and
restore drills, and a capacity test using the intended model stack.

Both topologies are fused: NexusFlow owns identity, retrieval, embeddings, models,
workflows, sandbox execution, and long-term memory. A learner-only Compose stack is
not a supported operating mode. See [Capability boundary](capability-boundary.md).

## Prerequisites

- Docker Desktop with Linux containers.
- Windows PowerShell 5.1 or PowerShell 7.
- Python 3 for local key generation and verification helpers.
- At least 6 GiB free memory for the combined stack; more for local embedding,
  reranking, or observability.
- Ports `8080` and, for HA, `18080` available on loopback.

## First local start

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

The setup script creates ignored, machine-local configuration:

| File | Purpose |
| --- | --- |
| `NexusFlow/deploy/.env` | Compose interpolation and initial local credentials |
| `NexusFlow/deploy/secrets/jwt_signing_key.pem` | Auth Service private key |
| `NexusFlow/deploy/secrets/jwt_public_keys.json` | Public verification keys |
| `code_learning/backend/.env` | Webhook secret shared with the local harness |
| `code_learning/backend/.env.fusion` | Shared PostgreSQL/Redis and fusion switches |

The setup command is idempotent and does not overwrite existing values. If a
configuration needs to be regenerated, move the local file aside deliberately before
rerunning it.

Open `NexusFlow/deploy/.env` to retrieve the generated initial administrator password.
The username is `admin`. Change the password after first login.

## Health and acceptance

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
Invoke-WebRequest http://127.0.0.1:8080/health
```

Minimum checks:

1. `/health` returns HTTP `200`.
2. Login succeeds at the web entry point.
3. `/api/me` and `/v1/me` return the same identity.
4. A small text or Markdown document upload reaches `COMPLETED`.
5. RAG search and chat return a grounded result.
6. Sandbox Python evaluates a trivial expression.
7. A built-in no-op workflow completes.
8. `/admin/engine/` is reachable for an administrator.

## Stop, clean, and inspect logs

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action down
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config
```

`down` preserves named volumes. To remove local volumes and data:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action clean
```

Use Docker Compose logs for the affected service:

```powershell
docker compose -f NexusFlow/deploy/docker-compose.yml --env-file NexusFlow/deploy/.env logs -f gateway
docker compose -f code_learning/docker-compose.yml -f code_learning/docker-compose.fusion.yml -f deploy/compose.local.yml --env-file NexusFlow/deploy/.env --project-name ascent-single logs -f backend
```

## Configuration ownership

### NexusFlow

- `JWT_ACTIVE_KID`
- `JWT_PUBLIC_KEYS_HOST_FILE`
- `JWT_SIGNING_KEY_HOST_FILE`
- `POSTGRES_PASSWORD`
- `SEED_ADMIN_PASSWORD`
- `AGENT_HUB_ADMIN_TOKEN`
- `WEBHOOK_EVENTS_TOKEN`
- `WEBHOOK_ENCRYPTION_KEY`
- Optional model, embedding, rerank, object-store, and observability credentials

The private key is mounted only into `auth-service`. Gateways and business services
receive the public-key JSON only.

### code_learning

- `DATABASE_URL`
- `REDIS_URL`
- `NEXUSFLOW_BASE_URL`
- `NEXUSFLOW_SERVICE_TOKEN`
- `NEXUSFLOW_WEBHOOK_SECRET`
- `JWT_PUBLIC_KEYS_FILE`
- `CORS_ORIGINS`
- `COOKIE_SECURE`
- `SECRET_KEY` for non-JWT local state
- `NEXUSFLOW_AI_MODEL` and the public-only JWKS mount

The fusion overlay forces JWT mode, sets `DB_MODE=postgres`, disables SQLite fallback,
disables duplicate local index seeding, sets `VECTOR_MODE=nexusflow`, and points the
backend at the shared NexusFlow network. NexusFlow runs the memory agent with
`MEMORY_STRICT=true`, so long-term memory uses its configured LLM, embedding endpoint,
PostgreSQL, and Qdrant without lexical or pgvector fallback.

### alt-cunningham

- `NEXUSFLOW_JWT` or `NEXUSFLOW_API_KEY`
- `NEXUSFLOW_TENANT_ID`
- `NEXUSFLOW_ACCOUNT_ID`
- `nexusflow.base_url` or `nexusflow.container_base_url`
- `nexusflow.chat_model`, `nexusflow.embedding_model`,
  `nexusflow.knowledge_base_id`

The ignored `alt-cunningham/ldt-mvp/configs/default.yaml` enables fused mode with
`nexusflow.enabled: true`. Run `python scripts/check_nexusflow.py --config
configs/default.yaml` from `alt-cunningham/ldt-mvp` before starting the API. In
this mode the application health endpoint reports configured, reachable,
authenticated and ready as separate states. A platform outage returns HTTP `503`
with `CAPABILITY_UNAVAILABLE`; ASR/TTS/avatar/singing remain local and independent.

LlamaIndex enforces strict retrieval as a code-level invariant. There is no runtime
environment flag that can restore application-side BM25, co-occurrence graph, or
RRF-only behavior. A missing sparse companion, failed embedding/rerank call, or failed
graph model returns `503`. The optional graph route stays unregistered unless
`QUERY_GRAPH_ROUTE_ENABLED=true` and a working LightRAG/LLM backend are configured
together.

## Single-node versus multi-replica

| Property | Single-node local | Local HA harness |
| --- | --- | --- |
| Entry point | `127.0.0.1:8080` | `127.0.0.1:18080` |
| Gateway / auth / user / query | 1 each | 2 each |
| learner backend/frontend | 1 each | 2 each |
| processing worker | 1 | 2 |
| routing | normal Compose service names | Nginx edge plus DNS round-robin |
| session affinity | not required | none |
| shared rate limiting | Redis | Redis atomic bucket |
| Redis outage | fail closed where auth facts are required | explicitly drilled: fail closed |
| intended use | development and functional acceptance | local correctness/fault regression |

## Upgrade and rollback

1. Record both component commits and image digests.
2. Back up PostgreSQL and verify the restore procedure.
3. Render both Compose topologies with `config --quiet`.
4. Start data services and wait for health.
5. Apply idempotent schema migrations; never delete identity, audit, or task tables
   during an application rollback.
6. Deploy the platform before the learner backend when the API contract changes.
7. Run login, `/api/me`, upload, webhook, retrieval, chat, sandbox, workflow, and
   console smoke checks.
8. If rollback is required, switch application images first, preserve the current
   database, and keep RS256/public-key verification enabled. Do not return to a shared
   HS256 secret.

See [Release](release.md) for the paired checklist and [HA verification](ha.md) for
fault-specific acceptance.

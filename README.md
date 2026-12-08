# Ascent

**Ascent** is an AI-assisted career growth platform for software engineers. It turns a
résumé, a target job description, interview practice, and a learning plan into one
traceable workflow, backed by a multi-tenant AI platform for retrieval, agents,
workflows, and isolated code execution.

This repository root is the single development, release, and deployment source for
Ascent. It combines the two long-running product projects and the newly imported
digital-human application:

- `code_learning/` is the learner-facing application. It owns résumé parsing,
  capability evidence, interview and assessment flows, reports, exercises, and the
  administrator-facing product experience.
- `NexusFlow/` is the AI platform. It owns unified identity, the gateway, knowledge
  bases, document processing, retrieval and reranking, agents, workflows, sandbox
  execution, offline speech capabilities, metering, and observability.
- `alt-cunningham/` is the digital-human application. It owns realtime avatar,
  capture, local media transport, lip-sync, singing, persona-domain state, and
  local voice workflows.
  Its text generation, embeddings, knowledge retrieval and long-term memory use
  NexusFlow in fused mode through the
  [integration contract](docs/alt-cunningham-nexusflow-integration.md).

The internal directory names are intentionally unchanged so existing build paths,
Compose files, tests, and project documentation remain valid.

Ascent supports only the fused runtime. The learner application does not start or
fall back to a standalone `code_learning` stack, local pgvector/FAISS/Milvus index,
local model, or local long-term-memory store. See
[Capability boundary](docs/capability-boundary.md) for the complete failure contract.

The imported `alt-cunningham/` snapshot includes the fused NexusFlow adapter.
Legacy local adapters remain only for explicit development mode; they never
supply a fallback for a failed NexusFlow capability when fusion is enabled.

There is no nested `ascent-platform` checkout. Run the documented commands from this
repository root; the separately maintained `code_learning` and `NexusFlow` GitHub
repositories remain the archival sources for their original branches.

## Current maturity

This is a locally verified public preview, not a claim of production-scale readiness.

The following loop was exercised end to end against the combined stack:

1. Sign in through NexusFlow's RS256/JWKS identity service.
2. Upload and parse a résumé.
3. Receive a `task.completed` webhook and persist its status idempotently.
4. Retrieve grounded evidence and use RAG chat.
5. Run a sandboxed code action and a Leap workflow.
6. Open both the learner console and the embedded administration console.
7. Verify missing NexusFlow/Qdrant/model dependencies return
   `CAPABILITY_UNAVAILABLE` without entering a local fallback.

The local multi-replica harness also verified login and token invalidation across
replicas, Redis fail-closed behavior, shared tenant/API-key rate limits, concurrent
schema initialization, duplicate task delivery, rolling replacement, and the same
business E2E paths through one edge.

### Verified locally

- RS256 access/refresh tokens, public-only verification keys, key IDs, and rotation.
- Immediate invalidation after logout, password change, administrator reset, or
  account disable.
- PostgreSQL as the authoritative store; SQLite fallback disabled in fusion/HA mode.
- Redis-backed revocation and rate limiting; protected requests return `503` rather
  than bypassing verification when Redis is unavailable.
- Idempotent document processing, broker retries, dead-letter handling, and monotonic
  task status.
- Two replicas each of the gateway, learner backend/frontend, auth, user, query, and
  processing worker in the local HA overlay.
- Offline ASR/TTS asset flow, strict unavailable errors, native workflow nodes, and
  capability-level billing/audit records. ERIS-18 additionally verified a local
  Kokoro WAV through the native `tts -> asr` workflow into faster-whisper
  `large-v3-turbo` on CUDA; setup and limits are in
  [Local speech](NexusFlow/docs/local-faster-whisper-asr.md).
- Shared voice profiles, consent and product grants, versioned model artifacts,
  training jobs, cross-product inference and audit via
  [Shared voice foundation](NexusFlow/docs/shared-voice-foundation.md).
- The current test evidence is summarized in [Testing](docs/testing.md).

### Not yet production-validated

- High-concurrency, multi-tenant capacity or linear horizontal scaling.
- Real external-model throughput, cost, latency, and quota behavior.
- PostgreSQL, Redis, RabbitMQ, Qdrant, or object-storage high availability.
- Public DNS, TLS termination, production `CORS_ORIGINS`, WAF, and secret-manager
  integration.
- Delegated-user attribution when a service token performs sandbox or workflow calls
  on a learner's behalf.

The capacity numbers in [Capacity](docs/capacity.md) come from a local Docker Desktop
machine. Fake/local models and synthetic evaluation data are not production capacity
commitments.

## Architecture

```mermaid
flowchart LR
  User[Learner / administrator] --> Web[code_learning web]
  Web --> Backend[code_learning backend]
  Web --> Gateway[NexusFlow Gateway]
  Backend --> Gateway
  Gateway --> Auth[Auth Service]
  Gateway --> UserSvc[User Service]
  Gateway --> Query[Query Service]
  Gateway --> Workflow[Workflow Engine]
  Gateway --> Sandbox[Sandbox Execution]
  Gateway --> Speech[Speech Service]
  Gateway --> Ingest[Ingestion Service]
  Ingest --> MQ[(RabbitMQ)]
  MQ --> Worker[Processing Worker]
  Worker --> Llama[LlamaIndex Service]
  Query --> Llama
  Query --> Qdrant[(Qdrant)]
  Gateway --> AgentHub[Agent Hub]
  Backend --> PG[(Shared PostgreSQL)]
  Auth --> PG
  Gateway --> Redis[(Redis)]
  Worker --> Object[(Object storage)]
  Speech --> Object
  Speech --> Model[ASR / TTS provider]
  Human[alt-cunningham desktop] --> HumanAPI[Local digital-human API]
  HumanAPI --> Gateway
  HumanAPI --> Media[Local ASR / TTS / avatar / singing]
```

Read [Architecture](docs/architecture.md) for component boundaries, trust boundaries,
and the intended deployment shape.

## Repository layout

```text
.
├── code_learning/          learner product, API, web UI, tests, Compose overlays
├── NexusFlow/              AI platform, Go services, Python AI services, web console
├── alt-cunningham/         digital-human backend, desktop client, media services
├── deploy/                 Ascent-level local Compose overlay and release assets
├── docs/                   canonical public architecture, deployment, HA, and evidence
└── scripts/                setup, lifecycle, documentation, and public-tree checks
```

Useful entry points:

- `code_learning/backend/` — FastAPI learner backend
- `code_learning/frontend/` — React learner UI
- `NexusFlow/backend/` — Go gateway and platform services
- `NexusFlow/services/` — LlamaIndex and Agent Hub services
- `NexusFlow/web/` — React platform console
- `alt-cunningham/ldt-mvp/` — Python dialogue, avatar, media, and API services
- `alt-cunningham/ldt-mvp-desktop/` — React and Electron digital-human client

## Quick start: local single-node stack

Prerequisites: Docker Desktop with the Linux container engine, Windows PowerShell 5.1
or PowerShell 7, Python 3
with the NexusFlow dependencies used by `generate_jwt_keys.py`, and at least 6 GiB of
free memory. The combined stack can use more memory when local embedding/reranking or
the full observability profile is enabled.

From the repository root:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

The setup command creates ignored local files only:

- `NexusFlow/deploy/.env`
- `NexusFlow/deploy/secrets/jwt_public_keys.json`
- `NexusFlow/deploy/secrets/jwt_signing_key.pem`
- `code_learning/backend/.env.fusion`

It generates strong local passwords and keys, does not overwrite an existing local
configuration, and never prints secret values. Open `NexusFlow/deploy/.env` to read the
generated initial administrator password.

Open <http://127.0.0.1:8080>. The default seeded username is `admin`; change the
generated password after the first login. The learner API is available behind
`/api`, and the platform API is available behind `/v1`.

Check the stack:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action status
Invoke-WebRequest http://127.0.0.1:8080/health
```

Stop while preserving data:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action down
```

Remove the local stack and its named volumes:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action clean
```

`clean` is destructive for local data. It does not touch an existing HA project.

## Multi-replica HA verification

The checked-in HA harness starts a separate project and leaves the single-node stack
untouched:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action up -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action verify -Replicas 2
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action down
```

The HA entry point is <http://127.0.0.1:18080>. See [Deployment](docs/deployment.md)
and [HA verification](docs/ha.md) for the topology, fault drills, capacity reruns,
known limits, and cleanup behavior.

## Configuration

The important configuration groups are:

- Identity: `JWT_ACTIVE_KID`, public-key and signing-key paths, `SEED_ADMIN_PASSWORD`.
- Data: `POSTGRES_PASSWORD`, `DATABASE_URL`, `REDIS_URL`,
  `TOKEN_BLACKLIST_DRIVER=redis`.
- Messaging: `QUEUE_DRIVER=rabbitmq`, RabbitMQ connection settings, retry and DLQ
  policy.
- Webhooks: `WEBHOOK_EVENTS_TOKEN`, `WEBHOOK_ENCRYPTION_KEY`, and the matching
  `NEXUSFLOW_WEBHOOK_SECRET` in the learner backend.
- Retrieval: Qdrant, embedding, rerank, and optional model-provider credentials.
- Public deployment: `CORS_ORIGINS`, `COOKIE_SECURE=true`, TLS, and a non-default
  administrator password.

Configuration templates are:

- `NexusFlow/.env.example`
- `NexusFlow/.env.production.example`
- `code_learning/backend/.env.example`
- `code_learning/backend/.env.production.example`
- `code_learning/docker.env.example`

Real secrets, generated keys, local databases, uploaded documents, logs, and build
outputs are ignored. See [Security](docs/security.md) before publishing or deploying.

## Tests and static checks

Public-tree and root-document checks:

```powershell
python ./scripts/check-public.py
python ./scripts/check-docs.py
python ./scripts/check-naming.py
```

Compose render checks:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config
```

Subproject test entry points:

```powershell
cd code_learning/backend
python -m pytest -q
python -m ruff check app tests

cd ../../NexusFlow/backend
go test ./...
go vet ./...

cd ../web
npm ci
npm test
npm run build
```

The local evidence attached to this release is not a substitute for rerunning the
full matrix on a release candidate. See [Testing](docs/testing.md).

## Troubleshooting

- **Missing required Compose variable**: run `scripts/setup-local.ps1`, or inspect the
  generated `NexusFlow/deploy/.env` without printing its secret values.
- **`401` after login**: verify the public-key file and active key ID match; never
  reintroduce a shared HS256 secret in production.
- **Protected requests return `503`**: Redis is unavailable or unhealthy. This is the
  intended fail-closed behavior; restore Redis and retry.
- **Login appears to succeed but the browser loses the session**: production mode
  requires HTTPS and `COOKIE_SECURE=true`; local HTTP mode uses the local overlay and
  `COOKIE_SECURE=false`.
- **Port already in use**: stop the conflicting local stack or pass a documented
  alternate port through the relevant Compose environment.
- **Upload succeeds but no webhook status arrives**: check the webhook event token,
  encryption key, subscription secret, and `task.completed` dead letters.

## Release lineage

The merged tree is based on:

- `code_learning` branch `epic/blend` at `2f0db9e`
- `NexusFlow` branch `epic/blend` at `a568f36`
- local `alt_cunningham` branch `master` at `39f1a41`

The single root repository contains the path-scoped history of both projects. The
public history excludes internal task folders, agent instructions, local paths, and
an internal-only source document across all commits. See
[Release](docs/release.md) for the lineage checks, paired manifest, and rollback
contract.

The `alt-cunningham/` snapshot was imported without its original Git history because
that local history can contain restricted media. Its filtered source baseline,
exclusions, and naming changes are recorded in
[Import provenance](alt-cunningham/docs/import-provenance.md).

## License and security

First-party code is available under the MIT License. Third-party components retain
their own licenses; see [NOTICE](NOTICE) and [Licensing](docs/licensing.md).

Please report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
Contribution rules are in [CONTRIBUTING.md](CONTRIBUTING.md), including the
[naming conventions](docs/naming.md) for new files and safe path migrations.

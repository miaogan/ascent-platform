# Architecture

Ascent separates the learner product from reusable platform capabilities. Both are
deployed together, but the dependency direction is intentional: the learner product
calls platform APIs; platform services do not import learner application code.

## Responsibilities

### code_learning

- Learner console and administrator-facing product shell.
- Résumé upload, parsing status, evidence-backed capability profile, JD comparison,
  interview/assessment flows, reports, learning plans, and Leap archive.
- Server-side calls to NexusFlow for retrieval, RAG chat, sandbox, workflows, task
  events, and unified identity validation.
- PostgreSQL schema for learner product data in the shared authoritative database.

### NexusFlow

- API gateway, RS256 auth service, user/RBAC service, tenant metering, and API keys.
- Knowledge-base management, ingestion, document parsing, processing workers, and
  webhook dispatch.
- Qdrant retrieval, sparse/BM25 fusion, reranking, parent context expansion, and RAG.
- Agent Hub, workflow engine, local/remote sandbox adapters, and the management
  console.
- Shared voice foundation: tenant-scoped reference assets, voice profiles and
  consent, product grants, model versions, training jobs, offline inference, quota
  and append-only audit. See
  [Shared voice foundation](../NexusFlow/docs/shared-voice-foundation.md).

### alt-cunningham

- Digital-human backend, desktop client, realtime avatar drive, capture, and media
  synchronization.
- Local lip-sync, avatar drive, singing and realtime interaction pipelines. Voice
  cloning and TTS authorization/inference call the NexusFlow shared voice boundary;
  legacy local TTS engines remain only as a time-bounded compatibility path.
- With `dialogue.voice_ref_backend: nexusflow`, persona references and voice-model
  operations use stable shared IDs; only the stable-ID/transcript mapping remains
  product-local.
- Persona-domain data, relationship state, authorization records, and AIGC labels.
- The imported baseline still contains pre-integration model and memory adapters;
  ERIS-8 replaces portable AI and memory through NexusFlow while retaining the media
  and domain layer locally.

## Runtime topology

```mermaid
flowchart TB
  Browser[Browser] --> Front[code_learning frontend]
  Front --> Backend[code_learning backend]
  Front --> Admin[NexusFlow management console]
  Backend --> Gateway[NexusFlow Gateway]
  Gateway --> Auth[Auth Service]
  Gateway --> User[User Service]
  Gateway --> Query[Query Service]
  Gateway --> Workflow[Workflow Engine]
  Gateway --> Sandbox[Sandbox Execution]
  Gateway --> Ingest[Ingestion Service]
  Gateway --> Hub[Agent Hub]
  Gateway --> Speech[Speech Service]
  Speech --> VoiceDB[(Voice / Asset Metadata)]
  Speech --> Objects[(Objects / S3 / MinIO)]
  Speech --> VoiceWorkers[VoxCPM2 / CosyVoice / RVC workers]
  VoiceWorkers --> GPU[(GPU model runtime)]
  Ingest --> Rabbit[(RabbitMQ)]
  Rabbit --> Worker[Processing Worker]
  Worker --> Llama[LlamaIndex]
  Query --> Llama
  Llama --> Qdrant[(Qdrant)]
  Backend --> PG[(PostgreSQL)]
  Auth --> PG
  Gateway --> Redis[(Redis)]
  Worker --> Objects
  Human[Digital-human client] --> HumanAPI[alt-cunningham API]
  HumanAPI --> Gateway
  HumanAPI --> Media[Local media pipeline]
  LearnerTTS[code_learning TTS batch] --> Gateway
```

The single-node profile uses one instance of each application service. The local HA
profile adds an Nginx edge and runs the gateway, learner backend/frontend, auth, user,
query, and processing worker at two replicas. Shared PostgreSQL, Redis, RabbitMQ,
Qdrant, and object storage remain single-instance in that local harness.

## Identity trust boundary

1. Auth Service owns the RSA signing key.
2. Every verifier receives only `jwt_public_keys.json`.
3. Tokens carry `kid`; rotation can publish a new public key before changing the
   active signing key.
4. Logout, password change, reset, disable, and refresh-token replay are checked
   against shared revocation state.
5. If revocation or required auth facts cannot be read, protected requests return
   `503`.

Production configuration rejects the shared-secret HS256 mode. The RSA private key
must never be mounted into gateway, learner backend, or other non-auth services.

## Data boundary

Fusion and HA modes use PostgreSQL as the sole authoritative application store.
code_learning's SQLite fallback is disabled because a second mutable copy can diverge
from the platform database. Qdrant stores retrieval vectors, while PostgreSQL stores
identity, learner data, workflow facts, task state, and audit metadata.

Uploaded documents and parsed artifacts are data-plane objects; they are not source
artifacts and must never be committed. The public repository contains only synthetic
sample data and self-authored/attributed question-bank data.

## Failure semantics

| Dependency failure | Expected behavior |
| --- | --- |
| Redis unavailable | Protected auth, revocation, and shared-rate-limit requests fail closed with `503`; recovery restores traffic without accepting unverifiable state. |
| PostgreSQL unavailable | Requests that need durable facts fail; the fusion path does not silently switch to SQLite. |
| RabbitMQ delayed/unavailable | Producer behavior is bounded; failed work retries to a limit and enters a DLQ. |
| Duplicate task event | Shared idempotency keys and monotonic terminal states prevent duplicate indexes and status regression. |
| Application replica termination | The edge retries another healthy replica; readiness removes a terminating replica from new traffic where the runtime supports it. |
| NexusFlow, LlamaIndex, Qdrant, or model service unavailable | The affected learner capability returns `503 CAPABILITY_UNAVAILABLE`; no local vector store, local model, or empty-result fallback is used. |
| Long-term memory service unavailable | Memory read/write/delete fails explicitly; learner memory is never silently copied to a local store. |

Where these behaviors were tested is recorded in [Testing](testing.md) and
[HA verification](ha.md).

The digital-human application does not create a second AI topology. In fused mode
its text, embedding, retrieval and long-term-memory calls cross the same NexusFlow
gateway; only realtime media remains local. The API mapping, isolation rules,
failure contract and rollout boundary are specified in
[Alt Cunningham and NexusFlow integration](alt-cunningham-nexusflow-integration.md).

## Detailed component references

- Learner architecture and endpoint contracts:
  `code_learning/docs/teamflow/architecture/ARCHITECTURE.md` is intentionally not
  published because it contains internal operational history. Use the backend and
  frontend source plus this document for the public contract.
- Platform design: [NexusFlow architecture](../NexusFlow/docs/architecture.md).
- Platform deployment details: [NexusFlow deployment](../NexusFlow/docs/deployment.md).
- Agent execution protocol: `NexusFlow/services/agent-hub/` and
  `NexusFlow/proto/vectorization/v1/`.

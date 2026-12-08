# Alt Cunningham and NexusFlow integration

This document is the implementation contract and operating guide for ERIS-8. It
describes the original calling surface, the target ownership boundary, the
NexusFlow API mapping, and the migration gates. ERIS-9 imported the source and
ERIS-8 now implements the fused runtime described below.

## Implementation status

| Gate | Status | Implementation |
| --- | --- | --- |
| Central client | Implemented | `ldt-mvp/libs/nexusflow.py` owns base URL selection, auth, tenant/delegated-user headers, trace IDs, retries, SSE parsing, structured errors and health probes. |
| Chat / SSE | Implemented | Dialogue, Cortex, reflection, proactive generation and classification use the NexusFlow chat adapter when `nexusflow.enabled: true`. |
| Embeddings | Implemented | Authenticated `POST /v1/embeddings` is exposed by the metered NexusFlow gateway. |
| RAG / knowledge | Implemented | `knowledge.search` calls authenticated `POST /v1/search`; no-match remains a successful empty result. |
| Long-term memory | Implemented | `ldt-mvp/libs/nexusflow_memory.py` uses `/v1/memories/search|extract|list/delete`; relationship values and audit remain local. |
| Scope enforcement | Implemented | Requests carry `account_id`, `persona_id`, `team_id`, `profile` and `shareable`; NexusFlow filters before ranking and binds the account to the effective principal. |
| Fail closed | Implemented | Platform failures map to structured 401/403/429/503 errors. Fused paths do not call local LLM, vector, heuristic or silent-media fallbacks. |
| Local media | Preserved | ASR, TTS, lip-sync, Live2D/VRM rendering and singing conversion remain local. |

## Current capability inventory

### LLM calls

| Capability | Current implementation | Current behavior |
| --- | --- | --- |
| Main text chat | `alt-cunningham/ldt-mvp/services/dialogue/main.py` (`_llm_stream`, `_run_turn`) | Direct OpenAI-compatible call, then `BackendChain` |
| Agent/reasoning chat | `alt-cunningham/ldt-mvp/libs/cortex.py` (`LLMReasoner`) | Direct OpenAI-compatible `/chat/completions`, then heuristic reasoner |
| Persona wizard draft | `alt-cunningham/ldt-mvp/services/api/routers/wizard.py` (`persona_wizard_draft`) through `Cortex.run` | Model draft, then template fallback |
| Reflection | `alt-cunningham/ldt-mvp/libs/reflect.py` (`LLMReasoner`, `reflect_once`) | Model review, then heuristic reflection |
| Proactive message | `alt-cunningham/ldt-mvp/libs/autonomy.py` (`make_proactive_message`) | Injected completion function backed by the chat fallback chain |
| Compliance classification | `alt-cunningham/ldt-mvp/services/api/main.py` (`_gate_output`) and `libs/redline.py` (`llm_classify`) | Keyword gate, then optional model classification; model failure is currently fail-open |
| Code-proposal review | `alt-cunningham/ldt-mvp/libs/intent_review.py` | Optional LLM review; unavailable model hands the proposal to human review |
| Sandbox/local development chat | `alt-cunningham/ldt-mvp/libs/sandbox.py` and `/sandbox/chat` routes | Builds OpenAI-compatible clients from sandbox configuration |

The shared development client is
`alt-cunningham/ldt-mvp/libs/backends.py::OpenAICompatChat`. Its
`BackendChain` can currently walk through remote models and then
`HeuristicChat`.

### Embedding, RAG, and memory

| Capability | Current implementation | Current behavior |
| --- | --- | --- |
| Embedding | `alt-cunningham/ldt-mvp/libs/memory.py` (`Crc32Embedder`, `SentenceEmbedder`) and `memory_pg.py` | Default crc32 hash vector; optional local BGE-small-zh |
| Retrieval | `MemoryStore.recall`, `MemoryStorePG.recall`, `libs/profile.py` | In-process cosine scan over memory rows with profile/persona/team filtering |
| Memory write | `services/dialogue/main.py::_queue_episode`, `MemoryStore.write_episode`, `add_fact` | Local sensitive filter, local summary, SQLite/PostgreSQL persistence |
| Reflection write-back | `libs/reflect.py::reflect_once` | Extracts facts, changes self-narrative, clamps intimacy, writes local memory |
| Autonomous memory | `libs/autonomy.py::tick` and `run_autonomous_reflect` | Reads local memory, generates proactive text, writes local events |
| Ascension memory | `services/api/routers/ascend.py` | Writes a milestone fact and event to local memory |
| Group/team recall | `libs/groups.py`, `libs/group_hub.py` | Scores candidates through local memory recall |

There is no dedicated NexusFlow knowledge-base call in this project yet. The
existing retrieval surface is primarily long-term memory and local embeddings.

### Persona, autonomy, and safety

| Capability | Current implementation | Current behavior |
| --- | --- | --- |
| Persona generation | Wizard plus `libs/persona_compiler.py` | LLM draft, templates, validation, local persistence |
| Persona ascension | `services/api/routers/ascend.py` and `_analyze_answers` | Questionnaire merge, persona update, memory milestone |
| Reflection | `libs/reflect.py`, `services/reflect/main.py` | Periodic or manual review of local episodes |
| Proactive message | `libs/autonomy.py`, heartbeat functions in `services/api/main.py` | Local schedules, quotas, redline gate, local LLM completion |
| Sensitive-memory filtering | `libs/memory.py::SensitiveFilter` | Hard reject and soft retention rules before persistence |
| Profile isolation | `libs/profile.py::ProfileGuard` and memory `recall(profile=...)` | Public profile reads only `shareable` records |
| Content gate | `libs/redline.py` and `_gate_output` | Keyword fail-closed plus optional semantic classifier |
| AI-content label | `libs/compliance.py`, `/compliance/*`, `components/AiLabel.tsx` | Explicit visual/audio notice and implicit file metadata |

### Realtime media

| Capability | Current implementation | Target owner |
| --- | --- | --- |
| ASR | `services/audio/asr.py`, faster-whisper, dialogue service chain | Local |
| TTS | `services/audio/tts.py`; CosyVoice, Kokoro, Edge, GPT-SoVITS adapters | Local |
| Lip-sync | `services/avatar/wav2lip.py`, `services/avatar/musetalk.py`, `libs/viseme.py` | Local |
| Live2D/VRM drive | `ldt-mvp-desktop/src`, WebSocket drive frames | Local |
| Singing conversion | `services/singing/`, SoulX-Singer and RVC adapters | Local |
| AI-content stamping | `libs/compliance.py` | Local, because it operates on generated media |

## Target ownership

### Move to NexusFlow

- Every text-generation call used for chat, persona drafting, reflection,
  proactive messages, compliance classification, and proposal review.
- Every embedding and semantic-retrieval operation used for knowledge or memory.
- Knowledge-base document ingestion, retrieval, reranking, citation, and usage
  accounting.
- Long-term-memory extraction, recall, list, and delete operations.
- Durable agent/workflow execution for persona creation, reflection, and other
  multi-step jobs where the execution must survive a process restart.
- Trace, tenant attribution, token/usage accounting, and audit records.

### Stay local

- Microphone capture, VAD, realtime pacing, WebSocket frame generation, avatar
  rendering, and AEC/media synchronization.
- ASR, TTS, lip-sync, face rendering, singing conversion, and media export.
- Persona domain rules, relationship values, authorization records, UI state, and
  product-specific validation.
- Local media-label stamping and user-visible AI disclosures.

### New NexusFlow interfaces or backward-compatible extensions required

1. A gateway-exposed embedding endpoint that accepts JWT or API-key identity.
2. Memory request/response metadata for `account_id`, `persona_id`, `team_id`,
   `profile`, and `shareable`, enforced by the server.
3. A scoped deletion/update contract for isolated memory records; the current
   public surface is strongest on search, extract, list, and delete.
4. A documented chat contract for service-token calls that preserves a delegated
   end-user identity for trace and usage attribution.
5. Optional platform media interfaces only after ASR/TTS/lip-sync GPU, streaming,
   and latency SLOs are designed separately. ERIS-8 must not wait for them.

## NexusFlow endpoint mapping

| Alt Cunningham need | NexusFlow interface | Contract notes |
| --- | --- | --- |
| Text chat and SSE | `POST /v1/openai/chat/completions` | OpenAI-compatible; set `stream=true`; pass `kb_id` when grounded retrieval is required |
| Agent/RAG chat | `POST /v1/chat` and `POST /v1/chat/stream` | Use when tools, citations, agent intents, or workflow context are needed |
| Embeddings | `POST /v1/embeddings` | Authenticated gateway route backed by the metered LLM gateway |
| Knowledge retrieval | `POST /v1/search` | Requires tenant/KB scope; returns fused candidates and citations; no local vector fallback |
| Memory recall | `POST /v1/memories/search` | Send query, top-k, and the isolation scope extension; filter on the server |
| Memory extraction | `POST /v1/memories/extract` | Send messages plus extraction policy and isolation metadata |
| Memory list/delete | `GET /v1/memories`, `DELETE /v1/memories/{id}` | Scope by authenticated identity and preserve local audit attribution |
| Agent invocation | `POST /v1/agents/{name}/call` | Requires `search:use`; sandbox agents additionally need `sandbox:execute` |
| Workflow execution | `POST /v1/workflows/run`; definitions and runs under `/v1/workflows/*` | Use for persona ascension/reflection orchestration when durable execution is required |
| Trace and audit | `GET /v1/capability-calls`, `GET /v1/capability-calls/me`, `GET /v1/audit` | Admin trace requires `trace:read`; owner-scoped usage requires `usage:read` |
| Quota and usage | `GET /v1/usage` | Requires `usage:read`; surface quota errors without disguising them as empty results |

## Identity and isolation

### Authentication

- Prefer NexusFlow JWT for interactive users.
- Use a NexusFlow API key only for a dedicated tenant integration that cannot carry
  a user JWT.
- Store secrets only in environment variables or the deployment secret store.
- Validate key revocation at the platform boundary.
- Never persist an API key in `default.yaml`, tests, logs, browser storage, or this
  repository.

### Scope mapping

| Local field | Required NexusFlow enforcement |
| --- | --- |
| JWT principal | Authoritative `tenant_id` and `user_id`; never trust client-supplied overrides |
| `account_id` | Must equal the authenticated principal or an explicitly authorized delegated principal |
| `persona_id` | Must belong to the tenant/account and be validated before read or write |
| `team_id` | Must belong to the tenant and grant only the team-shared scope |
| `profile` | `private` or `public`; unknown values are rejected |
| `shareable` | Server-enforced; public retrieval never returns false |

The current NexusFlow memory gateway injects `tenant_id` and `user_id` from the
token. ERIS-8 must extend the memory agent with the remaining scope fields instead
of placing them in an unvalidated free-form prompt.

Suggested request extension:

```json
{
  "query": "最近聊过什么",
  "top_k": 5,
  "scope": {
    "account_id": "acct-123",
    "persona_id": "persona-123",
    "team_id": "team-123",
    "profile": "private",
    "shareable": false
  }
}
```

The platform derives `tenant_id` and `user_id` from credentials, validates all
scope references, and applies the filter before ranking. Client-side filtering
after a broad recall is not acceptable.

## Failure contract

The fused runtime must expose a stable error envelope:

```json
{
  "error": {
    "code": "CAPABILITY_UNAVAILABLE",
    "message": "该能力当前不可用，请稍后重试",
    "retryable": true
  }
}
```

Return HTTP `503` when NexusFlow, LlamaIndex, Qdrant, the embedding service, the
configured model, or required credentials are unavailable. The frontend must show
a Chinese unavailability state with a retry action.

Other statuses remain distinct:

- `401 AUTH_REQUIRED` for a missing, expired, or revoked identity.
- `403 CAPABILITY_FORBIDDEN` for a valid identity without permission.
- `429 CAPABILITY_THROTTLED` for quota or rate limiting, including retry guidance.
- A successful retrieval with no matches is a normal empty result, not an
  unavailable service.

The following substitutions are forbidden in fused mode:

- `HeuristicChat` or any rule-generated reply;
- direct local model or secondary cloud-model fallback;
- crc32/BGE local embeddings as the primary retrieval path;
- SQLite/PostgreSQL brute-force vector recall;
- FAISS, Milvus, pgvector, or another application-local vector index;
- `StubASR` success that silently returns an empty transcript;
- `SilentTTS` or `PassthroughTTS` that silently pretends speech succeeded;
- empty arrays, stale cache, or default text presented as a successful generation;
- suppressing a NexusFlow error and continuing with a lower-quality answer.

Health must distinguish configured, reachable, authenticated, and capability-ready
states. A configured URL is not enough to report healthy.

## Phased migration

### Phase 0: configuration and client

Modules:

- new centralized NexusFlow client under `ldt-mvp`;
- `libs/config.py`;
- `configs/default.example.yaml`;
- health and diagnostics.

Compatibility:

- default base URL supports `http://127.0.0.1:18080` and container
  `http://edge:8080`;
- JWT and API-key modes use separate configuration;
- existing domain objects and API routes remain stable.

Acceptance:

- one client owns base URL, auth, tenant, timeout, `trace_id`, retry classification,
  SSE parsing, and structured errors;
- no secret is written to the repository;
- connectivity and authentication are visible in health;
- machine-readable tests cover 200, 401, 403, 429, 5xx, timeout, broken SSE, and
  malformed JSON.

Rollback:

- keep the client behind a deployment feature flag, but never enable a local AI
  fallback while fused mode is active.

### Phase 1: chat and streaming

Modules:

- `services/dialogue/main.py`;
- `libs/cortex.py`;
- `libs/backends.py`;
- frontend chat and error components.

Compatibility:

- preserve local request/response schema and persona prompt assembly;
- preserve cancelled/partial-response semantics;
- preserve close, disconnect, and timeout behavior.

Acceptance:

- chat and incremental streaming originate from NexusFlow;
- trace/usage records identify the end user;
- NexusFlow timeout, 5xx, and broken SSE return `CAPABILITY_UNAVAILABLE`;
- fake HTTP tests prove `HeuristicChat` is never called in fused mode;
- persona/private/public prompt validation remains unchanged.

Rollback:

- revert the chat client wiring and deployment flag; do not roll back to heuristic
  chat in production.

### Phase 2: RAG, embedding, and memory

Modules:

- `libs/memory.py`, `libs/memory_pg.py`, `libs/profile.py`;
- `services/dialogue/main.py`;
- `libs/cortex.py`, `libs/groups.py`, `libs/group_hub.py`;
- memory routes and frontend memory views.

Compatibility:

- retain local relational values, persona configuration, and authorization data;
- preserve `account_id`, `persona_id`, `team_id`, `profile`, and `shareable`;
- preserve delete/forget semantics and audit attribution.

Acceptance:

- embeddings and memory search/extract use NexusFlow;
- public-profile queries cannot retrieve non-shareable memory;
- another account, persona, or team cannot be selected by request tampering;
- no-match and service-unavailable states differ in API and UI tests;
- deleted memory disappears from future recall;
- local vector stores are not reached after a NexusFlow failure.

Rollback:

- restore the previous read adapter only for non-production local development.
  Production rollback is to the previous verified release, not to local fallback.

### Phase 3: persona ascension and workflows

Modules:

- `services/api/routers/wizard.py`;
- `services/api/routers/ascend.py`;
- `libs/persona_compiler.py`;
- `libs/reflect.py`, `libs/autonomy.py`;
- NexusFlow workflow definitions.

Compatibility:

- persona schema and safety validation remain local;
- relationship/intimacy state remains local;
- workflow input/output adapts to existing local API contracts.

Acceptance:

- persona drafting, reflection, and proactive generation call NexusFlow;
- durable steps use workflow/trace IDs and can be inspected;
- an unavailable platform reports failure and preserves prior persona state;
- workflow restart and duplicate delivery do not duplicate facts or milestones;
- public/private disclosure and redline checks remain mandatory.

Rollback:

- retain the previous persona snapshot and local relationship state;
- cancel or abandon the platform run;
- restore only domain state, not a local LLM fallback.

### Phase 4: compliance, tests, and gray release

Modules:

- `libs/redline.py`, `libs/compliance.py`;
- backend tests, frontend tests, health checks, Compose and operator docs.

Compatibility:

- retain the explicit AI label and local media stamping;
- classify content through NexusFlow while failing closed if the required
  classifier is unavailable;
- keep ASR/TTS/lip-sync independent from NexusFlow availability.

Acceptance:

- normal chat, streaming, memory write/recall, knowledge retrieval, persona draft,
  reflection, and proactive generation are verified through the configured
  NexusFlow entry point;
- platform outages produce 503 and user-visible Chinese messages;
- no local model, vector store, ASR stub, or silent TTS is called in failure-path
  tests;
- trace and usage cover successful and failed calls;
- a canary tenant can be rolled back to the previous release without changing
  media assets or persona data.

Rollback:

- route the canary back to the previous Ascent release;
- preserve traces, persona snapshots, and non-media business data;
- never enable local AI fallback as an incident workaround.

## Digital-human asset and authorization boundary

Third-party character models, portraits, voice samples, persona records, recorded
video, screenshots, and generated media are local-only. They are not public,
deliverable, or commercial material. The public repository contains only source,
schemas, configuration templates, and minimal synthetic fixtures.

ERIS-8 must:

- keep restricted materials in ignored local directories;
- record authorization scope, expiry, and revocation for local persona/media assets;
- avoid placing real local paths or personal data in logs and issue attachments;
- test missing-asset behavior without publishing the assets;
- keep AI-generated-content labels when local media is used.

## Configuration and preflight

Copy `alt-cunningham/ldt-mvp/configs/default.example.yaml` to the ignored
`configs/default.yaml`, then set the `nexusflow` block. In fused mode:

- `enabled: true` is required;
- `NEXUSFLOW_JWT` or `NEXUSFLOW_API_KEY` supplies the bearer secret;
- `NEXUSFLOW_TENANT_ID` and `NEXUSFLOW_ACCOUNT_ID` identify the tenant and the
  delegated end-user;
- use `base_url: http://127.0.0.1:18080` on the host or
  `use_container_url: true` for `http://edge:8080`;
- `chat_model`, `embedding_model` and `knowledge_base_id` must name resources
  enabled for that tenant.

Run the fail-fast preflight before starting the digital-human services:

```powershell
cd alt-cunningham/ldt-mvp
python scripts/check_nexusflow.py --config configs/default.yaml
```

The command exits non-zero unless NexusFlow is configured, reachable and
authenticated. `/health` exposes the same configured/reachable/authenticated/ready
states and the most recent failure message without echoing credentials.

API-key rotation: create a replacement key in NexusFlow, update
`NEXUSFLOW_API_KEY` in the local secret environment, restart the integration,
verify preflight, then revoke the old key. JWT rotation follows the Auth Service
key set and the configured token environment; never place either credential in
YAML or Git.

## Resolved decisions

1. Production supports NexusFlow JWTs for interactive users and tenant API keys
   for the dedicated `alt-cunningham` integration. Secrets come only from
   `NEXUSFLOW_JWT` or `NEXUSFLOW_API_KEY`; rotate by replacing the environment
   secret and restarting the integration.
2. The memory scope extension is approved. The account is bound to the
   authenticated or delegated principal, unknown profiles are rejected, and all
   scope filters run before ranking.
3. Memory text and vectors live in NexusFlow. Local PostgreSQL/SQLite retains
   relationship values, persona configuration, authorization and audit records.
4. Personality and relationship domain state remain local; text retrieval and
   vector recall move to NexusFlow.
5. Persona ascension remains ERIS-10. Reflection and proactive generation use
   direct NexusFlow chat in this phase; durable workflow migration is deferred.
6. Digital-human knowledge uses the configured tenant knowledge base
   (`nexusflow.knowledge_base_id`).
7. API-key calls may carry a bounded delegated end-user ID. JWT calls cannot
   switch identity, and trace/usage/capability records use the effective user.
8. The semantic classifier is mandatory in fused mode. Timeout, malformed output
   or service failure raises `CAPABILITY_UNAVAILABLE` instead of allowing.
9. NexusFlow owns retention for remote memory, traces and uploaded documents.
   Local relationship/audit records follow the existing digital-human policy.
10. Public source contains only synthetic/minimal fixtures. Restricted media and
    persona data remain local.

## ERIS-8 completion evidence

ERIS-8 is complete only when it reports:

- the centralized client and all migrated call sites;
- the exact NexusFlow endpoints and scope fields used;
- successful authentication, chat/SSE, memory, retrieval, trace, and usage
  evidence;
- failure-path proof for timeout, connection error, 401, 403, 429, 5xx, broken SSE,
  and malformed payloads;
- proof that no forbidden fallback is reached;
- targeted backend, frontend, build, and configuration checks;
- tenant/persona/team/public-memory isolation tests;
- a tested rollback point and any unresolved platform gaps.

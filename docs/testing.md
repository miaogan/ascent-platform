# Testing and evidence

The public preview is backed by component tests and a combined local E2E run. This
page records the evidence boundary; it does not promise that every test is fast,
hermetic, or independent of a local model/cache.

## Component results

On the release snapshot:

- Learner backend: 1,473 Python tests collected, one conditional skip; non-engineering
  tests passed in isolated database shards and 42 engineering/static gates passed on
  the host. Ruff passed.
- NexusFlow backend: `go test ./...`, `go vet ./...`, and `go build ./...` passed.
- Learner web: typecheck, lint, build, and 58 test files / 734 tests passed with a
  15-second timeout.
- Compose: both the single-node fusion and local HA configurations rendered
  successfully.

### ERIS-18 local speech closure

The ERIS-18 branch adds a separate faster-whisper model service and independently
routable ASR/TTS endpoints. On the recorded Windows/RTX 4070 Laptop local run:

- Python ASR service protocol/negative-path tests: 14 passed; Ruff passed.
- Affected NexusFlow Go packages passed, including independent provider routing,
  one-capability-unavailable behavior, and the native `tts -> asr` DAG test.
- The direct HTTP test synthesized a non-silent 5.0-second Chinese WAV with Kokoro
  and transcribed it back with faster-whisper `large-v3-turbo`.
- The real NexusFlow DAG test passed through `TTSNode -> speech-service -> Kokoro`,
  returned a new `asset_id`, then passed that ID through
  `ASRNode -> speech-service -> faster-whisper`. The workflow exchanged no base64
  audio. GPU device, model digest, WAV hash, and timings are recorded on ERIS-18.
- The base and local-speech Compose overlay both passed
  `docker compose config --quiet`.

CI runs the protocol and Go routing tests without model weights. Real inference is
an explicit `SPEECH_REAL_E2E=1` run, not a hidden CI skip. See
[Local faster-whisper ASR](../NexusFlow/docs/local-faster-whisper-asr.md).

## Security and reliability scenarios

- RS256 signing and verification, unknown `kid`, key rotation, public-only JWKS, and
  rejection of production HMAC mode.
- Access and refresh invalidation after logout, password change, administrator reset,
  and account disable.
- Redis outage on both gateway and learner backend: protected requests fail closed
  and recover after Redis resumes.
- Duplicate completed task delivery does not republish or regress state.
- Delayed failure cannot overwrite a successful terminal state.
- Retry exhaustion enters the dead-letter path; workflows cover cancellation and
  retry.
- Concurrent learner-backend startup uses a PostgreSQL advisory lock for schema/seed
  initialization.
- Fused learner AI, RAG, embedding, and long-term-memory paths fail closed with
  `CAPABILITY_UNAVAILABLE`; tests assert that local vector/model/memory fallbacks are
  not invoked.
- Alt Cunningham's central NexusFlow client covers successful chat/SSE, 401, 403,
  429, 5xx, connection failure, invalid JSON, broken streams, scope propagation,
  health, and no-local-memory-fallback behavior.
- NexusFlow memory scope tests isolate persona and team reads before ranking and
  reject JWT account switching while allowing bounded API-key delegation.
- Offline speech tests cover tenant-scoped `asset_id` storage, audio header validation,
  OpenAI-compatible ASR/TTS adapters, priority admission bounds, capability billing
  records, native DAG nodes, and a full ASR-to-TTS asset round trip. Model responses
  are faked; real provider latency and capacity still require target-environment tests.
- LlamaIndex strict retrieval tests cover a missing sparse companion, failed sparse
  lookup, failed graph extraction, failed rerank, and Qdrant readiness; none may
  return co-occurrence, scroll-BM25, or RRF-only success.
- The historical standalone `code_learning` Compose project is absent while its
  preserved named volumes remain available for recovery.

## Fused boundary regression

The closing verification run included:

- `go test ./...` and `go vet ./...` for NexusFlow.
- 261 Agent Hub tests passed with 3 documented skips, including strict memory
  fail-closed tests for missing Qdrant, embedding, and extraction LLM.
- Focused learner backend tests for fused RAG, NexusFlow configuration/client,
  production startup guards, memory forwarding, resume polling failure semantics,
  and engineering gates.
- 58 learner web test files / 734 tests, plus typecheck, lint, and production build.
- Single-node, HA, and production-overlay `docker compose config --quiet`.
- Public-tree, documentation-link, naming, and `git diff --check` gates.

## Combined E2E

The release-candidate per-scenario record, screenshots, pass/fail/blocked
summary, and rerun commands are indexed in
[ERIS-21 full-stack evidence](e2e-scenarios/README.md). That suite starts from
the unified product entry, captures browser and API evidence, and includes the
single-node, local HA, real local speech, and digital-human public-case paths.

The final local stack verified:

1. Administrator login with RS256 and `kid=jwt-2026-12`.
2. Gateway `/v1/me` and learner `/api/me`.
3. Markdown upload, parsing, 25 indexed chunks, and a `COMPLETED` task.
4. A real `task.completed` delivery persisted as `succeeded`.
5. RAG retrieval and chat.
6. Sandbox code execution.
7. Leap/no-op workflow execution.
8. Learner frontend and `/admin/engine/` management entry.
9. Local RAG index mutation rejected with `CAPABILITY_UNAVAILABLE`.
10. Long-term memory extracted, listed, and deleted through NexusFlow only.
11. Alt Cunningham chat, SSE, embedding/knowledge retrieval and memory calls use the
    same authenticated NexusFlow gateway; platform outages return `503` and never
    invoke the local heuristic/model/vector stores.

The temporary knowledge base and uploaded test file were removed after verification.

### ERIS-8 Alt Cunningham acceptance

The local HA stack was rebuilt for the final gateway and memory-agent code and
verified with a real administrator JWT:

- `/health` and authenticated `/v1/models` probe both passed.
- Embeddings returned 1,024-dimensional vectors through `POST /v1/embeddings`.
- OpenAI-compatible chat and SSE both returned content through the NexusFlow
  gateway.
- Scoped memory extraction, list, semantic recall and deletion succeeded; the
  synthetic marker was removed after the check.
- Knowledge search returned a successful result.
- `/v1/capability-calls/me` returned the expected chat, LLM and search records.

Public-snapshot note: a bare `alt-cunningham/ldt-mvp` full test run in this clone
reports `1744 passed, 29 skipped, 32 failed, 8 errors`. The failures/errors are
asset-dependent tests that expect ignored local `configs/default.yaml` and
persona/media fixtures omitted from the public tree. The focused ERIS-8 suite,
the local-media suite, NexusFlow Go tests, Agent Hub tests and frontend build do
not depend on those private fixtures and pass.

## HA evidence

The HA harness reports:

- 24 containers, including two healthy replicas for each required application service.
- Cross-replica login, logout, password change, refresh, and invalidation.
- Shared rate limits that are not multiplied by replica count.
- Redis fail-closed and recovery.
- Rolling replacement of twelve application targets with no unhandled 5xx.
- Cross-backend upload/read and idempotent duplicate webhook delivery.

See [HA verification](ha.md) for commands and topology.

## Reproducing

```powershell
python ./scripts/check-public.py
python ./scripts/check-docs.py
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config

cd code_learning/backend
python -m pytest -q
python -m ruff check app tests

cd ../../NexusFlow/backend
go test ./...
go vet ./...
go test ./internal/asset ./internal/speech ./internal/workflow ./internal/gateway ./internal/capability

cd ../web
npm ci
npm test
npm run build

cd ../../alt-cunningham/ldt-mvp
python -m pytest tests/test_nexusflow.py -q
python -m pytest tests -q

cd ../ldt-mvp-desktop
npm ci
npm run build
```

Tests that require PostgreSQL, Redis, RabbitMQ, Qdrant, a model endpoint, Docker, or
Git access are environment-sensitive. Record skips and the environment instead of
reporting a blanket green result.

## Limits

- Local benchmark results use a single machine and local/no external model calls.
- The HA harness does not test middleware failover or multi-zone networking.
- Local FakeAI and synthetic evidence do not establish production model behavior.
- The full test matrix must be rerun for every release candidate.

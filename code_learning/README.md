# code_learning

`code_learning` is the learner-facing application inside **Ascent**. The directory
name is retained for build paths and Git history; the product is Ascent.

Use the root [README](../README.md) and
[deployment guide](../docs/deployment.md) for supported commands. This component
does not have an independent runtime.

## Responsibility

- Resume upload, evidence-backed profile, job matching, interview and assessment
  flows, reports, learning plans, exercises, and administrator experience.
- Learner PostgreSQL tables and product-owned assessment/conversation records.
- Calls to NexusFlow for identity, retrieval, RAG answers, embeddings, document
  indexing, long-term memory, sandbox execution, and workflows.

## Runtime contract

- The only supported entry points are the fused single-node and fused HA stacks.
- NexusFlow identity is mandatory; there is no local login or dual-auth deployment.
- PostgreSQL is authoritative and SQLite replica/standalone mode is disabled.
- RAG, embeddings, and long-term memory are provided by NexusFlow.
- If NexusFlow, LlamaIndex, Qdrant, or a model service is unavailable, affected APIs
  return `503 CAPABILITY_UNAVAILABLE`; the web UI displays the Chinese availability
  message and a retry hint.
- Other capabilities are also fail-closed when unavailable. They do not return empty
  success, stale cached results, or local rule-based substitutes.

See [Capability boundary](../docs/capability-boundary.md).

## Development

Run from the repository root:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
```

The learner app is served through `http://127.0.0.1:8080`; the HA harness uses
`http://127.0.0.1:18080`.

Backend:

```powershell
cd code_learning/backend
python -m pytest -q
python -m ruff check app tests
```

Frontend:

```powershell
cd code_learning/frontend
npm test
npm run typecheck
npm run lint
npm run build
```

The test environment may use isolated legacy fixtures for historical algorithms.
Those fixtures cannot start a deployment because fused startup validation rejects
local auth, SQLite replicas, local RAG seeding, and legacy vector modes.

## Historical material

Files under `legacy/` preserve old Compose overlays and documentation for recovery
and migration review. They are not supported entry points and must not be used to
start a second application stack.

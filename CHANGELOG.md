# Changelog

All notable public changes are recorded here. Component snapshots are listed in the
paired release manifest under `docs/release.md`.

## [Unreleased]

### Changed

- Established the Ascent repository root as the sole development checkout and removed
  the duplicate nested `ascent-platform` working copy.
- Preserved both path-scoped project histories and documented their verification under
  the combined repository release model, with archival tags for fresh-clone checks.
- Kept agent instructions, runtime state, local configuration, caches, and Git mirror
  backups outside the public tree.
- Added enforced repository naming rules and renamed safe documentation, evidence,
  license, and offline-fixture paths while preserving runtime contracts.
- Removed the standalone learner runtime and second local pgvector stack from the
  supported deployment; historical Compose files are isolated under
  `code_learning/legacy/`.
- Unified learner RAG, embedding, AI, and long-term-memory failures under
  `CAPABILITY_UNAVAILABLE` with no local vector, model, lexical, cache, or rule-based
  fallback.
- Made LlamaIndex retrieval strict: missing sparse indexes, graph/model failures,
  rerank failures, and parent-context failures now return `503` instead of local BM25,
  co-occurrence, or RRF-only results. The optional graph route requires explicit
  LightRAG configuration.
- Added authenticated NexusFlow memory proxy routes and strict memory-agent behavior
  requiring the configured LLM, embedding endpoint, PostgreSQL, and Qdrant.
- Added machine-readable asset passports, local-only inventory, license allowlisting,
  evidence and hash checks, generated attribution, and CI enforcement.
- Replaced the public `/demo` entrypoint with an original procedural digital-human
  quick case and kept the old live demonstration behind the explicit local profile.

## [0.1.0] - 2026-12-03

### Added

- Public Ascent repository combining the `code_learning/` and `NexusFlow/` workspaces.
- Unified RS256 identity boundary with public-key verification and key rotation.
- End-to-end learner loop covering résumé upload, parsing, task webhook, retrieval,
  RAG chat, sandbox execution, Leap workflow, and the embedded management console.
- Local multi-replica harness for gateway, learner backend/frontend, auth, user,
  query, and processing-worker replicas.
- Redis-atomic tenant and API-key rate limiting with fail-closed authentication
  behavior.
- Public architecture, deployment, HA, capacity, security, testing, licensing, and
  rollback documentation.

### Changed

- Public history excludes agent instructions, internal task folders containing local
  paths, operational host details, and an internal-only architecture document.
- Root branding is Ascent; internal project directories retain their original names
  to preserve build compatibility.
- Local startup separates HTTP development settings from the production security
  profile.

### Known limitations

- No production capacity, middleware HA, public TLS, or real-model scale commitment.
- Service-token delegated calls do not yet preserve the invoking learner in every
  sandbox/workflow audit record.

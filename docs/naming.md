# Naming conventions

Ascent contains a Go service platform, two Python services, two TypeScript web
applications, deployment assets, generated protocol code, and a large amount of
learning content. The rules below standardize paths without forcing source files to
abandon the conventions of their language or framework.

## Normative rules

| Area | Convention | Examples |
| --- | --- | --- |
| Directories | Lowercase `kebab-case`; no spaces or non-ASCII path segments | `processing-worker`, `question-bank-staging` |
| Markdown and docs | Lowercase `kebab-case.md`; root governance files use their ecosystem names | `retrieval-report.md`, `README.md`, `CONTRIBUTING.md` |
| Static resources | Lowercase `kebab-case`; no semantically empty names such as `new`, `final`, or `copy` | `poster.png`, `platform-health.json` |
| Go packages | Lowercase, short package names; filenames use `snake_case` | `internal/llmgateway`, `knowledge_base_test.go` |
| Python packages | Lowercase `snake_case`; test files use the framework's `test_*.py` convention | `question_merge.py`, `test_r12_question_merge.py` |
| TypeScript/React components | `PascalCase.tsx` for component modules | `AdminConsolePage.tsx`, `ConfirmModal.tsx` |
| Other TypeScript modules | `camelCase.ts`; hooks start with `use` | `activityEvents.ts`, `useModalFocus.ts` |
| Frontend tests | Mirror the module name and use `.test.ts` or `.test.tsx` | `activityEvents.test.ts`, `Guardrail.test.tsx` |
| Tool/configuration files | Follow the owning tool exactly | `Dockerfile`, `Makefile`, `go.mod`, `pyproject.toml`, `vite.config.ts` |
| Environment variables | `UPPER_SNAKE_CASE` | `DATABASE_URL`, `SEED_ADMIN_PASSWORD` |
| Generated files | Keep generator output names; never hand-rename them | `*.pb.go`, `*_grpc.pb.go`, lock files |
| Scripts | Python and shell modules follow their language file style; cross-language command entry points should use lowercase descriptive names | `check-docs.py`, `seed_demo_data.py` |

Use singular names for a single concept and plural names only for collections or
HTTP router groups that expose a collection. Prefer complete domain words over
private abbreviations. Numeric prefixes are appropriate only when order is part of
the contract, as in migration or staged-input sequences.

## Compatibility boundaries

These are interface contracts, not style violations:

- `code_learning/`, `NexusFlow/`, `alt-cunningham/`, and the latter's internal
  `ldt-mvp/` and `ldt-mvp-desktop/` module names, because imports, desktop packaging,
  Compose files, build contexts, and preserved Git history reference them.
- API routes, JSON keys, database schemas, published environment variables, Compose
  service names, container names, ports, volume names, and external URLs.
- Framework-mandated names and generated filenames.
- Existing script commands already published in component documentation. Moving
  them requires a compatibility shim and a separate reviewable batch.
- Historical test identifiers such as `test_r12_*`. They are stable regression
  anchors; new tests should describe observable behavior instead of adding release
  numbers.

Content inside a file may remain in Chinese or another supported language. This
policy governs path names, not prose, user data, or translated product labels.

## Safe migration protocol

1. Classify the target as content, source, generated output, or compatibility
   contract.
2. Use `git mv` so history follows the path. A case-only rename may need an
   intermediate name on case-insensitive filesystems.
3. Update imports, route/build references, scripts, tests, documentation, and
   generated-output paths in the same commit.
4. Search the repository for the old path and run the relevant build/test checks.
5. Run `python scripts/check-naming.py` and `python scripts/check-docs.py`.
6. Never rewrite Git history merely to normalize a path.

## Current audit and safe cleanup

The 2026-12-03 audit covered all tracked directories, source and test files,
configuration, deployment resources, documentation, static assets, and offline
fixtures. Language-native `snake_case` and `PascalCase` names were retained where
the ecosystem requires them. Product roots and runtime contracts were excluded from
renames.

The first safe batch renamed 24 files and one directory:

| Before | After |
| --- | --- |
| `code_learning/docs/AI工程面试题集.md` | `ai-engineering-interview-questions.md` |
| `code_learning/docs/AI 工程面试题集.md` | `ai-engineering-interview-questions-extended.md` |
| Five other Chinese-named Markdown study documents | Descriptive lowercase `kebab-case.md` names |
| `code_learning/docs/ARCHITECTURE_INTEGRATION.md` | `architecture-integration.md` |
| Nine uppercase evaluation reports such as `RAG-JUDGE-REPORT.md` | Descriptive lowercase `kebab-case.md` names |
| `code_learning/docs/question-bank-staging/NOTICE-fe-interview.md` | `notice-fe-interview.md` |
| `code_learning/docs/question-bank-staging/PROVENANCE.md` | `provenance.md` |
| Three Chinese-named `01-` to `03-` offline staging inputs | Ordered, descriptive `kebab-case.json` names |
| `NexusFlow/docs/rag_enhancement_plan.md` | `rag-enhancement-plan.md` |
| `NexusFlow/docs/schema_enterprise_v1_1_to_1_5.sql` | `schema-enterprise-v1-1-to-1-5.sql` |
| `THIRD_PARTY_LICENSES/` | `third-party-licenses/` |

All code and documentation references to those paths were updated. Question IDs,
question contents, generated report data, routes, service names, environment
variables, and container resources were unchanged.

The `alt-cunningham` import added a second safe batch. Four documentation and
fixture paths were moved with `git mv`: `SCRIPTS.md`, `USER-GUIDE.md`,
`RVC_PIPELINE.md`, and `lipsync_check.csv`. Internal product and module roots,
Python packages and tests, React component names, TypeScript module names,
lockfiles, database identifiers, environment variables, and external contracts
retain their ecosystem names.

Deferred risks are intentionally not hidden: source modules, product roots, Compose
resources, environment variables, and public scripts remain at their established
paths. A future source-module rename needs import-cycle analysis, image rebuilds,
and a compatibility migration rather than a repository-wide search-and-replace.

## Enforcement

Run:

```powershell
python ./scripts/check-naming.py
```

The check rejects non-ASCII or whitespace in tracked paths, unsafe path characters,
case-insensitive path collisions, uppercase directory segments outside the documented
product roots, and nonconforming resource filenames under documentation, asset, and
audio trees. Language-native source extensions are evaluated by their own ecosystem
rules instead of the resource filename pattern. The root repository CI runs the same
check.

## Unsupported runtime names

The following names describe removed operating modes and must not be reused for a
supported entry point:

- `docker-compose.standalone.unsupported.yml`
- `docker-compose.dev.unsupported.yml`
- `docker-compose.prod.unsupported.yml`
- `rag_legacy_unsupported.py`
- `rag_api_unsupported.py`

They live under `code_learning/legacy/` or `code_learning/backend/tests/legacy/` as
historical references only. `code_learning/docker-compose.yml`,
`docker-compose.fusion.yml`, and `docker-compose.ha.yml` are the supported deployment
entry points. `VECTOR_MODE=nexusflow` is a compatibility marker, not a selector;
production startup rejects pgvector, SQLite, FAISS, and Milvus values.

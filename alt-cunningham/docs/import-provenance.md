# Import provenance

This directory is a filtered snapshot of the local-only `alt_cunningham`
repository. The workstation absolute path is intentionally omitted from the public
tree; the task record retains the exact source location for reviewers.

## Baseline

| Item | Value |
| --- | --- |
| Source repository | Local Git repository named `alt_cunningham` |
| Source branch | `master` |
| Source HEAD | `39f1a41ee76b4df98c0de3aeb02537440779b5c9` |
| Tracked files at source HEAD | 506 |
| Total tracked bytes at source HEAD | 24,595,529 |
| Imported paths after filtering | 392 |
| Imported bytes after filtering | 8,262,601 |
| Import date | 2026-12-03 |
| Destination root | `alt-cunningham/` |

The source worktree was clean before and after the import. The source repository
has no remote and was not modified.

## Import method

The import uses a current-file snapshot rather than publishing the source history:

1. Enumerate the tracked source files and capture the HEAD and byte count.
2. Export the tracked tree with `git archive`.
3. Extract it under the new product root `alt-cunningham/`.
4. Remove unlicensed or private content and machine-specific historical material.
5. Normalize safe documentation and fixture paths with `git mv`.
6. Stage the filtered snapshot in an independent Ascent task branch.

No source `.git` directory, commit history, reflog, stash, remote credential, or
working-tree cache enters the public repository.

## Exclusions

The source tree and the listed material types were audited before selection. The
following are intentionally absent:

- third-party Live2D character models, textures, motions, and notices;
- the VRM constraint sample model;
- person or synthetic portrait image files and mouth-region caches;
- the checked-in persona record;
- lip-sync test video and generated visual evidence;
- source, sample, output, recording, screenshot, and model-weight directories;
- real environment files, keys, databases, caches, virtual environments, logs,
  build products, and archives;
- person/voice authorization evidence and voice-reference material;
- historical agent handoff notes and machine-specific development reports;
- scripts dedicated to extracting or retrieving third-party character voices;
- feature-specific UI probes that require an excluded third-party character model.
- a legacy persona-demo script containing an embedded model API key.

The source repository keeps these files at their original locations. Public
development must place authorized replacements in ignored local paths; see the
project [README](../README.md).

## Naming changes

The imported paths follow the root [naming policy](../../docs/naming.md). The safe
snapshot batch uses `git mv` and updates references for:

- `docs/SCRIPTS.md` to `docs/scripts.md`;
- `docs/USER-GUIDE.md` to `docs/user-guide.md`;
- `ldt-mvp/docs/evidence/lipsync_check.csv` to
  `ldt-mvp/docs/evidence/lipsync-check.csv`;
- `ldt-mvp/services/singing/RVC_PIPELINE.md` to
  `ldt-mvp/services/singing/rvc-pipeline.md`.

The `alt-cunningham`, `ldt-mvp`, and `ldt-mvp-desktop` names are compatibility
contracts. Python packages, React component filenames, TypeScript modules, lock
files, generated files, environment variables, API routes, database identifiers,
and external service names retain their language or runtime conventions.

## Public-tree rule

Only source, configuration examples, public documentation, schemas, and minimal
synthetic test fixtures belong in this directory. Files needed for a local
demonstration must remain ignored and must not be attached to issues, published as
demo assets, or delivered as commercial material without explicit authorization.

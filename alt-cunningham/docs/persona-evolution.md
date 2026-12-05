# Versioned persona evolution

ERIS-10 replaces the one-shot "ascension" write with a reviewable state machine:

```text
material upload -> classified RAG evidence -> persona draft diff
-> human approval -> immutable version -> conversation
-> cited reflection proposal -> explicit rollback
```

NexusFlow owns document ingestion, retrieval, generation and long-term memory.
The digital-human backend owns the approval gate, persona validation, version
ledger and local activation step.

## API flow

All evolution routes require an admin session and the same loopback control-plane
security as the rest of `ldt-mvp`. In fused mode, a missing NexusFlow client or an
upstream failure returns the existing structured
`CAPABILITY_UNAVAILABLE` / HTTP 503 response.

| Step | Endpoint | Result |
| --- | --- | --- |
| Ingest | `POST /ascend/evolution/materials` | Uploads a Markdown source to NexusFlow, classifies it into one or more of `identity_fact`, `values`, `experience`, `relationship`, `style`, `knowledge`, and records the task ID. |
| Extract | `POST /ascend/evolution/materials/{id}/extract` | Searches only that material's chunks by `task_id`, asks NexusFlow for strict JSON evidence, verifies each quote against the retrieved chunk, and attaches source, score and confidence. |
| Draft | `POST /ascend/evolution/drafts` | Generates a diff without changing the active persona. Evidence may propose identity, voice, values and narrative; the server always restores the current boundaries, memory policy, profiles and appearance. |
| Publish | `POST /ascend/evolution/drafts/{id}/publish` | Requires explicit approval, rejects a stale base checksum, snapshots the active state, writes approved memories/narrative, and appends an immutable version. |
| Reflect | `POST /ascend/evolution/reflections` | Retrieves cited post-conversation memory/knowledge and stores a difference proposal. It never changes the active persona. |
| Review reflection | `POST /ascend/evolution/reflections/{id}/draft` | Converts a reflection into another reviewable draft. Publishing still requires the separate approval call. |
| Roll back | `POST /ascend/evolution/versions/{id}/rollback` | Restores an earlier version, snapshots the pre-rollback state, and appends a rollback version. History is never rewritten. |

Reads are available under `/ascend/evolution/materials`, `/evidence`, `/drafts`,
`/versions` and `/reflections`.

## Version package

Every published package contains:

- the six persona sections: `identity`, `voice`, `values`, `boundaries`,
  `memory_policy`, and `profiles` (plus `appearance` when configured);
- cited source evidence with material, task, chunk, retrieval score and
  confidence;
- proposed core memories and self-narrative;
- retrieval priority and immutable-section policy;
- private/public disclosure boundaries;
- tenant/account/persona/team/profile/shareable scope;
- monotonically increasing version number, base version, snapshot rollback point,
  diff and SHA-256 integrity digest.

The first publish records the pre-change persona as a `baseline` version. A
rollback to that baseline is therefore meaningful even for the first evolution
cycle.

## Isolation

Runtime records are stored below `ldt-mvp/data/backups/evolution/`, which is
already ignored because it contains persona and conversation-derived data. Paths
hash the tenant and account and include the validated persona ID. Every read
compares tenant, account, persona, team, profile and shareable scope; a mismatch
is returned as not found.

Material retrieval is restricted to the uploaded task's `task_id`. A public
profile only permits shareable material, and retrieval content is explicitly
subordinate to the persona's values, boundaries and disclosure rules in the
system prompt.

## Demo

With `ldt-mvp` running in fused mode:

```powershell
cd alt-cunningham/ldt-mvp
python scripts/e2e_persona_evolution.py `
  --persona-id alt `
  --material-file .\persona-notes.md `
  --title "Persona interview" `
  --approve `
  --reflection "The latest conversation rewarded explicit uncertainty." `
  --reflection-instruction "Describe the resulting change without weakening safety boundaries." `
  --rollback
```

Use only material that the persona owner is authorized to ingest. The script
prints each API result, publishes only when `--approve` is present, and rolls back
to the automatic baseline when `--rollback` is present.

## Current boundaries

- Persona activation is still global to the local `ldt-mvp` installation, matching
  the existing persona model. Evolution records are account-scoped, and admin
  authorization remains mandatory.
- NexusFlow owns remote memory retention and restore. Rollback restores the
  active persona and self-narrative; evidence and memory history remain
  append-only rather than being destructively deleted.
- The workflow is available through the API and the demo script. A dedicated
  management-console screen is a separate UI task.

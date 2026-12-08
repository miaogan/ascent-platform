# Shared Voice Workbench

NexusFlow's management console exposes the shared voice lifecycle at
`/voice-workbench`. Management requires `voice:manage`; product callers continue
to use `speech:use` with stable Profile, model-version, artifact and grant IDs.
Users with only `speech:use` receive a sanitized authorized-preview surface with
no reference hashes, consent metadata, artifact catalog or management actions.

## Workflow

1. Upload an authorized WAV, MP3, M4A, OGG, FLAC or WebM reference. The gateway
   stores a tenant-owned `asset_id`, SHA-256, content type and size. The browser
   validates format, 50 MiB limit and 0.5–30 second duration before upload.
2. Create a Voice Profile with source, transcript, language, account/persona/
   project scope and authorization declaration.
3. Choose either zero-shot cloning or training. The server's
   `/v1/voices/capabilities` response controls visible frameworks, availability,
   reasons and parameter schemas. VoxCPM2 is the primary framework; CosyVoice2
   and RVC are explicit advanced/compatibility choices.
4. Zero-shot creates a ready model version. Training creates a separate task.
   Training success exposes the resulting stable artifact, which can be turned
   into a ready version only when `VOICE_TRAINING_EXECUTOR_UNAVAILABLE` and other
   blockers are absent.
5. Publishing is a separate manual confirmation. Rollback appends and publishes
   a new version based on the selected historical version; old versions and
   outputs remain immutable.
6. Product grants control `preview`, `inference` and `train`. Preview uses the
   same stable voice contract and never falls back to a default voice.
7. Archive writes an allowlisted audit record containing the Profile, reference,
   authorization, artifact IDs, model-version IDs, grant IDs and training-job
   IDs. Restore only changes the Profile state; inference still rechecks
   authorization, scope, publication and grant.

## Management API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/voices/capabilities` | Framework availability and parameter JSON schemas |
| `GET` | `/v1/voices/available` | Sanitized published voices authorized for one product and scope (`speech:use`) |
| `GET` | `/v1/voices/artifacts` | Version/training artifact catalog with SHA-256 and completeness |
| `GET` | `/v1/voices/training-jobs` | Recoverable task center; optional `profile_id` |
| `GET` | `/v1/voices/training-jobs/:id/log` | Persisted status timeline and error summary |
| `POST` | `/v1/voices/training-jobs/:id/cancel` | Request cancellation from the configured executor |
| `POST` | `/v1/voices/profiles/:id/versions/:versionId/rollback` | Append a rollback version and publish it |
| `POST` | `/v1/voices/profiles/:id/archive` | Write archive record and stop new inference |
| `POST` | `/v1/voices/profiles/:id/restore` | Restore an archived Profile for revalidation |

All paths return the existing `VOICE_*` error envelope. Management is denied
without `voice:manage`; API keys cannot call these endpoints.

## Migration

The digital-human `ldt-mvp-desktop` voice-model view remains an explicit
compatibility entry for existing local state and rollback. Its owner is the
Voice platform team, and its removal deadline is Ascent 1.0 / 2027-01-31 after
stable Profile/grant/artifact reconciliation and shared preview/inference cover
the existing UI. It must not create new server-side local paths.

## Verification

- Go tests cover archive/restore, append-only rollback, task listing/logs,
  artifact provenance and capability schemas.
- React tests cover permission gating, dynamic parameter confirmation, real
  task error visibility and artifact provenance without host paths.
- Real VoxCPM2/PostgreSQL/browser evidence is recorded on the delivering issue;
  unit tests are not model-quality evidence.

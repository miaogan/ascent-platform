# Shared Voice Runtime and Migration

This document is the operational companion to
[shared-voice-foundation.md](./shared-voice-foundation.md). It records the real
runtime boundary added after the initial control-plane delivery.

## Ownership

| Responsibility | Owner |
| --- | --- |
| Voice Profile, consent, grants, versions, quota and audit | NexusFlow `speech-service` |
| Model execution for VoxCPM2, CosyVoice and RVC | NexusFlow `services/voice-worker` |
| Speaker scripts, pauses, timelines and offline manifests | `code_learning` |
| Persona binding, dialogue, lipsync and media orchestration | Digital human / `alt-cunningham` |

The dispatcher resolves the engine from the published `VoiceModelVersion`.
`speech-service` opens the tenant-owned reference and artifact assets and streams
their bytes to that engine worker. The worker never selects a model by UUID and
never receives a product-local filesystem path.

## Runtime flow

1. The product sends `voice_profile_id`, `voice_model_version_id` and
   `product_id`, plus its account/persona/project scope.
2. `speech-service` checks the profile state, exact profile scope, consent,
   published version and product grant.
3. It resolves the version engine and sends a multipart request to the isolated
   worker with the stable IDs, reference asset bytes and optional artifact bytes.
4. The worker returns WAV. `speech-service` stores it as a new tenant-scoped
   output asset and appends audit facts for the profile, model version,
   reference asset, artifact, training job, product and scope.
5. The product downloads the stable output asset ID.

The legacy OpenAI-compatible TTS endpoint remains available only when no stable
voice IDs are supplied. A stable voice request never falls through to that
provider.

## Engine environments

VoxCPM2 and CosyVoice have incompatible Python/torch environments, so they run
as separate workers. RVC is a conversion stage over CosyVoice base speech and
requires both its runtime root and the tenant's checkpoint/index artifact.

- VoxCPM2 accepts a base model or a LoRA ZIP containing `lora_config.json`.
- CosyVoice uses the reference asset and optional transcript for zero-shot
  synthesis.
- RVC accepts a ZIP containing the `.pth` checkpoint and optional `.index`.
- Missing model files, runtime dependencies or endpoints fail with
  `VOICE_ENGINE_UNAVAILABLE`; malformed worker output fails with
  `VOICE_ENGINE_REJECTED`. Neither is converted into a default voice.

`VOICE_TRUST_LOCAL_MODEL_PICKLES=1` is a narrow opt-in for legacy operator-owned
CosyVoice checkpoints that contain a pickled `spk2info.pt`. It must not be used
for uploaded or otherwise untrusted artifacts.

## Training dispatch

`SPEECH_VOICE_TRAINING_URL` points at a worker's `/v1/training-jobs` API.
`speech-service` submits the stable job ID and config, polls worker state, stores
terminal state, downloads the resulting model ZIP and records the new artifact
asset ID in job metrics. A missing worker or command is persisted as a failed
job with an explicit error code. Once a trainer is configured, callers may not
patch job state manually.

Deployment uses
[`deploy/docker-compose.voice-engines.yml`](../deploy/docker-compose.voice-engines.yml)
as an overlay. Each engine image must provide its own model dependencies; model
and third-party repository directories are mounted read-only.

## Product migration

Both product TTS entries now use the shared contract:

- `code_learning/scripts/tts/synthesize.py --backend nexusflow`.
- Digital human `dialogue.tts_engine: nexusflow`.
- Digital human `dialogue.voice_ref_backend: nexusflow` uploads persona
  references directly to stable assets and exposes the created Profile/version
  through the existing voice-model UI. The transcript and stable-ID mapping are
  the only local compatibility metadata.
- Digital human `POST /avatar/media` composes shared VoxCPM2 output with
  DriveHub durability, request-scoped `/ws/drive` frames and a playable media
  preview. See
  [avatar-media-output.md](../../alt-cunningham/ldt-mvp/docs/avatar-media-output.md).

The defaults are part of the cutover: code-learning's CLI defaults to
`nexusflow`, and the digital human defaults to `nexusflow` for both
`tts_engine` and `voice_ref_backend`. New digital-human references default to
`tts_nexusflow_engine: voxcpm2`. Local rollback is explicit: set the digital
human to `tts_engine: cosyvoice` and `voice_ref_backend: local`, or pass
`--backend voxcpm` to code-learning. `--backend mock` is test-only and is never
accepted as model evidence.

The products retain their own orchestration. The compatibility paths below are
not allowed to remain as a second long-term control plane. ERIS-26 tracks the
cleanup work and acceptance criteria.

| Compatibility path | Owner | Removal condition | Deadline |
| --- | --- | --- | --- |
| `code_learning` local VoxCPM2 backend | Voice platform | Shared VoxCPM2 entry passes one release cycle of offline script regression | Ascent 1.0 / 2027-01-31 |
| Digital-human local reference files and `voice_model.py` / `voice_model_pg.py` state | Voice platform | Existing profiles/grants/artifacts are reconciled to stable shared IDs and shared preview/inference covers the UI | Ascent 1.0 / 2027-01-31 |
| Digital-human `voice_train_runner.py` process orchestration | Voice platform | Shared training dispatcher produces the same checkpoint/index bundle and status history | Ascent 1.0 / 2027-01-31 |
| Legacy `voice`-only TTS requests | NexusFlow API owner | All known product calls send stable profile/version/product IDs | Ascent 1.1 / 2027-03-31 |

Rollback disables the product's `nexusflow` switch and restores the previous
product release. It does not delete shared Profiles, versions, grants, audit
events or output assets. Re-enabling uses the same stable IDs.

## Management workbench

The NexusFlow management console exposes the shared lifecycle at
`/voice-workbench` with `voice:manage`. It uploads stable reference assets,
renders framework/parameter forms from the server capability schema, recovers
training jobs from the task center, lists artifacts by stable ID, publishes
versions with confirmation, appends rollback versions, manages product grants
and writes archive/restore audit records. See
[voice-workbench.md](./voice-workbench.md) for the API and acceptance boundary.

## Verification

The repository-level real E2E command is:

```bash
python NexusFlow/scripts/shared_voice_e2e.py \
  --gateway http://127.0.0.1:18080 \
  --reference /path/to/consented-reference.wav \
  --output-dir /tmp/ascent-voice-e2e
```

It uploads the reference, creates one Profile and two product grants, publishes
one version, runs the `code_learning` oral-plan batch entry and the digital-human
TTS adapter against that same version, then checks for two allowed inference
audit events.

The current local run used VoxCPM2 on CUDA with real weights and produced two
non-silent WAV outputs. PostgreSQL integration tests run against PostgreSQL 16;
fake-provider tests remain separate and are not counted as real model evidence.

Local evidence from the final run:

- Voice Profile: `b0444170-b5e8-4449-a36a-6c9f096d23d6`
- Model version: `cda67aee-cda8-4ed6-904d-845e125513f9`
- Reference asset: `f193c616-5cd7-45ba-987d-b0c3b9843259`
- Training dispatch job: `be9d4a4d-019d-4c8e-a621-d5d1caa3f314`, persisted as
  `failed` with `VOICE_TRAINING_EXECUTOR_UNAVAILABLE`
- `code_learning` output: 24 kHz, 4.16 seconds, non-silent
- Digital-human output: 48 kHz, 4.16 seconds, non-silent
- Audit: two `voice.tts.inference` allow events for the two product IDs

CosyVoice and RVC remain environment-gated. The worker code and health/failure
paths are present, but the current local CosyVoice2 checkpoint failed during
weight loading and no RVC checkpoint artifact was available. Those paths must
not be reported as real-model verified until their worker smoke tests pass.

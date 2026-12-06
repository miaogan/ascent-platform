## ERIS-29 real training evidence

This evidence was collected on 2026-12-06 from the ERIS-25 baseline
`33e0430e8b5b6054d1fc5e6168123b122248655e`.

### ERIS-30 correction

The first ERIS-29 artifact is historical evidence of process execution, not
evidence of a trained LoRA adapter. It must not be used as the final successful
training artifact:

- Rejected training job: `cf5987d4-87b4-48a2-b867-56ff5c74db6e`
- Rejected artifact asset: `3f75092b-9427-4828-87e6-5f861e6f88d7`
- Rejected artifact SHA-256:
  `652d6ba1ef1b758abb11757ee59c1c4209a4ae6afd5a0c7a419181159b2f1cd9`
- Rejected model version: `67a93d6b-1b68-4798-82e6-49732945248e`

Although that run logged a real forward pass, backward pass, gradient norm, and
zero exit code, all 192 `lora_B` tensors remained exactly zero. VoxCPM2 computes
`base + scale * B(A(x))`, so the adapter was functionally identical to its
initialization and the base model.

### Root cause

The generated one-step configuration used `warmup_steps: 5`. The official
trainer's `LambdaLR` initializes the learning rate to zero at step zero, then
advances the scheduler after the optimizer step. With only one requested update,
the first and only `AdamW.step()` therefore ran at `lr=0.0`.

The optimizer state was still created and advanced to step 1, and gradients were
non-zero (`grad_norm=0.099874`), but no parameter value changed. This explains
why existence, size, loadability, and even optimizer logs all looked successful
while the saved adapter stayed at initialization.

ERIS-30 applies three fixes:

- Warmup is capped at `steps - 1`, so a one-step smoke uses zero warmup and every
  requested short run performs at least one non-zero learning-rate update.
- The shared worker validates the safetensors structure and requires non-finite
  checks plus a non-zero `lora_B` norm before inference or artifact collection.
  A zero-B checkpoint returns `VOICE_TRAINING_LORA_NOT_UPDATED`.
- The worker fingerprints immutable base-model files in a background prewarm so
  large base files do not make status polling unavailable during final archival.

### Environment

- GPU: NVIDIA GeForce RTX 4070 Laptop GPU, 8 GiB
- Python: 3.10.22
- PyTorch: 2.5.1+cu121, CUDA 12.1 available
- Base model: local VoxCPM2 `model.safetensors` and `audiovae.pth`
- Database: PostgreSQL 16 in a disposable local container
- Training data: eight deterministic synthetic harmonic/formant clips generated
  by `NexusFlow/scripts/generate_voxcpm_training_smoke.py`
- Training data provenance: `contains_human_voice=false`; no real person's
  recording or cloned voice was used

The existing local `gdg` recordings had no consent evidence in the repository,
so they were deliberately not used.

### Corrected real training and product chain

The opt-in integration test ran training through the Go speech service, a real
PostgreSQL 16 store, the shared voice worker, checkpoint validity gating,
artifact validation, model-version publication, and product TTS inference:

```bash
VOICE_REAL_TRAINING_TEST=1 \
VOICE_TEST_DATABASE_URL=postgres://... \
VOICE_TEST_WORKER_URL=http://127.0.0.1:19910 \
VOICE_TEST_WORKER_TOKEN=... \
VOICE_TEST_TRAINING_CORPUS=D:/work_space/_tmp_eris30_runtime/corpus \
VOICE_TEST_OBJECT_STORE=D:/work_space/_tmp_eris30_runtime/objects \
go test ./internal/speech -run '^TestRealVoxCPMTrainingProductChain$' -v
```

Result:

- Dataset: 8/8 kept, 0.6 minutes, 16 kHz, no validation split at one step
- Requested real update steps: 1
- Train loss: `loss/diff=0.328685`, `loss/stop=0.130228`
- Gradient norm: `0.099874`
- Training time: 52.72 seconds
- Checkpoint inference time: 29.25 seconds
- LoRA tensors: 384 total; 192 `lora_A`, 192 `lora_B`
- Non-zero `lora_B` elements: 417,678
- `lora_B` absolute maximum: `0.00009999985923059285`
- `lora_B` L2 norm: `0.06436661066360656`
- Initial `lora_B` absolute maximum: `0.0`
- `changed_from_initialization`: `true`
- `lora_B` fingerprint SHA-256:
  `6d600a734d3454d09265f3024eb92f05b570a38c3dd18234c8388e1e9483fefb`
- Checkpoint demo: 48 kHz, 2.56 seconds, peak `0.399078`,
  RMS `0.052036`, non-silent
- Training job: `b440cbc9-b127-4051-91ed-1430cd706d44`, status `succeeded`,
  100% with no error code
- Artifact asset: `a01fbd19-58db-4cb4-a724-c4f4fd2e2abd`
- Artifact size: `4057127` bytes
- Artifact SHA-256:
  `c58672a0c5fcd271ea19cc43934f0eedf28176969b3aa5ac10e92d8ef3d99a9b`
- LoRA weights SHA-256:
  `9699e8c51568e26caa491e5c7851fb097377930b0eebab2dec01f4c9d1e7a97b`
- Base model config SHA-256:
  `405f0dcd92f7feba6011ed4eac5c8d4f74cba9712f07fd5cfa3063bbdd95402c`
- Base weights SHA-256: `model.safetensors`
  `f7f964cfa9da23653baec6e6f7750719977ad944ed9f95fe52fe3a620506891d`,
  `audiovae.pth`
  `94b5d51e107e0507d4acc976cfdadb64edd6fd06d1f751dadbf2fd1594274bf1`
- Model version: `d7b8ca9c-0be9-4632-8013-1014789e58b0`, version 1,
  `published`, bound to the corrected artifact
- Product inference asset: `d8eba184-8b2a-4d14-910f-74b75db5c034`
- Product inference WAV: 48 kHz, 6.4 seconds, peak `0.729401`,
  RMS `0.151485`, non-silent
- Product inference WAV SHA-256:
  `df73622dc84eb5ebbad13c19f1865cf00f4758933449addc3efbcbaac9115efa`

The checkpoint inference log reports `Loaded 384 LoRA parameters, skipped 0`.
The worker-side gate rejected the old zero-B checkpoint with
`VOICE_TRAINING_LORA_NOT_UPDATED`; the counterexample test also verifies that a
valid safetensors structure with all-zero `lora_B` never reaches inference,
archival, or a succeeded state.

### Verification

- Real GPU + PostgreSQL 16 + Go speech service + shared worker +
  artifact/version + product TTS:
  `TestRealVoxCPMTrainingProductChain` PASS
- Voice worker protocol and training gate tests: 14 PASS
- `ruff check NexusFlow/services/voice-worker`: PASS
- `go test ./...` in `NexusFlow/backend`: PASS

### Cancellation

A separate 100-step real job was cancelled during VoxCPM2 model startup:

- Training job: `4396d2e7-72ed-40cf-bffa-56c6d83766b3`
- Terminal state: `cancelled` at 15%
- Process tree was terminated and temporary inputs were removed
- Artifact endpoint returned HTTP 404 for the cancelled job

### Interpretation and limits

The corrected run proves that the shared VoxCPM2 pathway performs a real
non-zero LoRA update, saves and reloads changed weights, archives the required
evidence, persists an immutable PostgreSQL version, and serves inference from
the published artifact.

It is not a voice-quality result. One update step over six seconds of synthetic
tones is sufficient for closure testing but cannot establish speaker similarity
or prosody. Production-quality training still requires a consented corpus and a
normal training budget.

# Public digital-human quick case

The public `/demo` route is a small end-to-end case that uses only green assets and
a self-hosted Kokoro voice:

`start -> original avatar -> original persona -> text reply -> self-hosted Kokoro
TTS -> audio-amplitude mouth/expression drive -> rendered page`

It is intentionally independent of the imported Live2D character, person
portraits, voice references, Wav2Lip weights/examples, and the legacy demo backend.

Browser speech synthesis is not a fallback. If the self-hosted service, model,
voice, device probe, or request timeout fails, `/demo` reports
`CAPABILITY_UNAVAILABLE` and keeps only the text/avatar path.

## Voice choice

- Model: `hexgrad/Kokoro-82M-v1.1-zh`, release `v1.1-zh`
- Model and voice license: Apache-2.0
- Voice: `zf_001`
- Runtime: `kokoro==0.9.4` plus `misaki[zh]==0.9.4`
- Model SHA-256:
  `b1d8410fa44dfb5c15471fd6c4225ea6b4e9ac7fa03c98e8bea47a9928476e2b`
- Voice package SHA-256:
  `9bdc9a87e13e9bb1ea3e7803259c2ecbfebaeeb2ff80b5d0c76df1a464c1c962`

The model card states that the Chinese training data was permissively granted by
LongMaoData and that the released model is Apache-2.0. Code, checkpoint, and voice
package are recorded separately in `assets/kokoro-model-lock.json`,
`assets/kokoro-voice-zf-001.json`, and
`assets/evidence/kokoro-model-provenance.md`. This is an engineering provenance
check, not legal advice or a guarantee that no third party will assert a claim.

## Run from a fresh checkout

Prerequisites: Python 3.11 for the TTS environment, Node.js 18 or newer, and a
browser with Web Audio support.

CPU-only TTS setup from `alt-cunningham/ldt-mvp`:

```powershell
scripts\setup_tts_cpu.bat
scripts\serve_kokoro.bat --device cpu --warm
```

If a CUDA runtime is already available, install the matching PyTorch CUDA wheel
before the remaining packages, then run `scripts\serve_kokoro.bat --device cuda`.
The first start downloads about 350 MB of model and voice data. After that,
`--offline --check-only` verifies that the pinned checkpoint is present and has
the expected SHA-256.

In another terminal:

```powershell
cd alt-cunningham/ldt-mvp-desktop
npm ci
npm test
npm run dev
```

Open the URL printed by Vite and navigate to `/demo`. Select a suggested prompt or
enter original text. The page shows the resulting text, requests WAV audio from
the self-hosted Kokoro service, and drives mouth and expression state from the
actual audio amplitude.

For a production-style static check:

```powershell
npm run build
npm run preview
```

Vite and preview both proxy `/tts` to `http://127.0.0.1:9881`. Override the target
with `LDT_TTS_TARGET`. A separately hosted static build must keep the TTS service
on the same origin, or set `VITE_TTS_BASE_URL` and explicitly allow that browser
origin on the service.

The service exposes `GET /capabilities`, `GET /health`, `GET /voices`, and an
OpenAI-compatible `POST /audio/speech`. It verifies the checkpoint SHA-256,
reports CPU/CUDA capability, rejects unknown voices, caps input at 500 characters,
and enforces a synthesis timeout.

## Explicit local comparison

No public build may load excluded character or media files. A local operator may
build with `VITE_LDT_PROFILE=local` only after:

1. confirming rights for the local files;
2. placing them in ignored local paths;
3. accepting that the build, screenshots, recordings, and outputs are local-only;
4. verifying the UI and logs identify the material as “仅本地验证”.

The old backend-dependent demonstration route is available at `/demo/live` only
under that explicit local profile. The public build displays a refusal page there.

## Voice boundary

The public case requires the self-hosted Kokoro service and uses the model-provided
`zf_001` voice. It makes no real-person identity or voice-cloning claim. The model
and voice binaries are operator-downloaded and excluded from the repository; only
their source, release, license, SHA-256, and runtime lock are public.

| Condition | Result |
| --- | --- |
| TTS service unreachable | `CAPABILITY_UNAVAILABLE`; no browser voice fallback |
| Model not downloaded in `--offline` mode | `MODEL_NOT_INSTALLED` |
| Checkpoint or `zf_001` voice hash differs | `MODEL_MISMATCH` / `VOICE_MISMATCH`; service refuses to start |
| Requested CUDA unavailable | `CAPABILITY_UNAVAILABLE` with a CPU/GPU diagnostic |
| Unknown voice | `UNKNOWN_VOICE`; no silent substitution |
| Empty, overlong, or invalid input | `INVALID_INPUT` |
| Synthesis exceeds timeout | `TTS_TIMEOUT`; no success or fallback state |
| Non-audio success body | `SYNTHESIS_FAILED` |

## Verification

```powershell
python scripts/check-assets.py
python -m pytest tests/test_asset_gate.py -q
python -m pytest alt-cunningham/ldt-mvp/tests/test_tts_kokoro.py -q
cd alt-cunningham/ldt-mvp-desktop
npm test
npm run build
```

The asset gate rejects:

- red/yellow assets in the tracked public tree;
- missing passport fields or evidence;
- asset and evidence hash mismatches;
- unknown licenses without a valid exception;
- restricted local paths or exact local-only file hashes;
- restricted tokens referenced by the public quick case;
- missing or stale attribution.

This is an engineering control. It is not legal advice and does not guarantee that
no third party will assert a claim.

The full HA, NexusFlow speech-asset, persona-evolution, and headless-browser
regression path is documented in
[Digital-human integration regression](integration-regression.md).

## Local verification evidence

Verified on the development machine on 2026-12-04:

- Offline capability check: CPU, PyTorch `2.15.0+cpu`, 75 voices; model and
  `zf_001` voice SHA-256 values matched the lock.
- Direct HTTP Chinese synthesis: 24 kHz mono WAV, 2.625 seconds, 126,044 bytes,
  non-silent (`rms=0.0472`, `peak=8063`).
- Vite preview `/demo`: HTTP 200.
- Vite `/tts/capabilities` proxy: healthy, `zf_001`, CPU, offline.
- Vite `/tts/audio/speech` proxy: HTTP 200, `audio/wav`, valid `RIFF` response.
- TTS environment self-check with `--synth`: Chinese and mixed Chinese/English
  probes both passed after installing `en_core_web_sm`.

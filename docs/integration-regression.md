# Digital-human integration regression

This is the release-candidate path that joins ERIS-8, ERIS-10, ERIS-11,
ERIS-12, and the speech asset boundary. It uses the local HA Compose stack, local
embedding/rerank models, the self-hosted Kokoro service, and the configured
NexusFlow model endpoint. It does not deploy a remote environment.

## Prerequisites

- Docker Desktop with enough memory for the HA stack and local embedding models.
- Python dependencies used by `code_learning/scripts/ha`.
- The CPU TTS environment created by
  `alt-cunningham/ldt-mvp/scripts/setup_tts_cpu.bat`.
- Node.js 22 or newer and a Chromium-compatible browser.
- Local secrets created by `scripts/setup-local.ps1`.

## Reproduce

Prepare local secrets and point the speech service at Kokoro:

```powershell
.\scripts\setup-local.ps1 -EnableLocalKokoro
```

Start the two-replica HA stack. The harness enables the `local-models` profile
and builds `speech-service` together with the other services.

```powershell
.\code_learning\scripts\ha\local_ha.ps1 -Action up -Replicas 2
.\code_learning\scripts\ha\local_ha.ps1 -Action verify -Replicas 2
```

Start the self-hosted Kokoro service in one terminal:

```powershell
cd alt-cunningham\ldt-mvp
.\scripts\serve_kokoro.bat --device cpu --warm --offline
```

Verify the real speech asset and workflow path:

```powershell
python .\scripts\check-speech-e2e.py
```

The script synthesizes text through NexusFlow, downloads the returned WAV by
`asset_id`, checks that it is non-silent, runs the native `tts` workflow node,
verifies that workflow output contains only `asset_id` metadata, checks the ASR
asset boundary, and checks the structured invalid-request response. It removes
the assets it created.

For `/demo`, build and preview the desktop client:

```powershell
cd alt-cunningham\ldt-mvp-desktop
npm ci
npm run build
npm run preview -- --host 127.0.0.1 --port 4173
```

In another terminal, exercise the page with headless Edge or Chrome:

```powershell
node .\scripts\check-public-quick-case.mjs
```

The browser check submits text, waits for the real Kokoro WAV, confirms that the
page reaches the completed six-step state, observes mouth motion driven by audio,
and traps browser `speechSynthesis.speak()` to prove it is never used.

## Persona evolution

Create a disposable persona through `POST /persona`, start the local API in
fused mode, and run:

```powershell
python .\alt-cunningham\ldt-mvp\scripts\e2e_persona_evolution.py `
  --persona-id <temporary-id> `
  --material-file <synthetic-material.md> `
  --instruction "Strengthen provenance and uncertainty language without changing safety boundaries." `
  --reflection "The user explicitly rewarded concise answers that begin with a source check and then state uncertainty." `
  --reflection-instruction "Add one new voice trait only; preserve every hard boundary." `
  --approve `
  --rollback
```

The run must show cited RAG evidence, a non-empty Diff, explicit publish,
NexusFlow-backed conversation, a cited reflection proposal, and rollback to the
baseline. Delete the temporary persona and any test memories/tasks afterward.

## Machine-dependent boundaries

- The local embedding/rerank services require cached Hugging Face models and the
  NVIDIA container support used by the development machine.
- Kokoro CPU synthesis is a local verification path, not a production capacity
  promise.
- A separate ASR provider is not bundled. When it is absent, ASR must return
  structured `CAPABILITY_UNAVAILABLE`; silent or browser fallback is a failure.

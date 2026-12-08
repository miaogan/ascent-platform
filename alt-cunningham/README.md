# Alt Cunningham

`alt-cunningham/` is the digital-human project imported into the Ascent monorepo.
It contains the `ldt-mvp` Python backend, the `ldt-mvp-desktop` React/Electron
client, schemas, configuration examples, tests, and the digital-human domain
services that remain local to the runtime.

This snapshot includes the NexusFlow fused adapter. With `nexusflow.enabled: true`,
text generation, streaming, embeddings, knowledge retrieval and long-term memory
use NexusFlow and fail with a structured `CAPABILITY_UNAVAILABLE` response when
the platform is unavailable. Legacy direct-model, local-vector and heuristic
adapters remain only for explicit development mode. The operating contract is in
[Alt Cunningham and NexusFlow integration](../docs/alt-cunningham-nexusflow-integration.md).

The public demonstration entrypoint is now `/demo`: an original persona rendered
with a procedural SVG avatar, deterministic local dialogue, self-hosted Kokoro
TTS, and audio-driven mouth/expression animation. It does not load the imported
character models or require the legacy demo backend. See the
[public quick-case runbook](../docs/public-digital-human-quick-case.md).

## Product boundary

The digital-human application owns:

- realtime capture, avatar rendering, WebSocket drive frames, and media pacing;
- ASR, TTS, lip-sync, singing conversion, and other latency-sensitive media
  pipelines;
- persona configuration, relationship state, authorization records, and local
  user-facing product state.

NexusFlow owns the portable AI and retrieval infrastructure in fused mode:

- text generation and streaming;
- embeddings, knowledge retrieval, reranking, and citations;
- long-term-memory extraction and recall;
- agent and workflow execution where a durable platform workflow is required;
- trace, permission, quota, and usage audit.

ASR, TTS, lip-sync, face generation, and singing conversion remain local until
NexusFlow gains explicit media interfaces with documented GPU, streaming, and
latency contracts.

## Repository layout

```text
alt-cunningham/
  ldt-mvp/                 Python backend, domain libraries, schemas, tests
  ldt-mvp-desktop/         React and Electron client
  docs/                    public integration and operator documentation
  initdb/                  database schema snapshots
  start-dev.* / stop-dev.* local launcher scripts
```

The internal module names `ldt-mvp` and `ldt-mvp-desktop` are compatibility names
and are intentionally retained.

## Local-only assets

The public tree intentionally excludes third-party character models, person
portraits, voice references, persona records, recordings, screenshots, generated
media, and model weights. These assets are not licensed for redistribution by this
repository.

The machine-readable allowlist, rights matrix, hashes, and evidence locations are in
[the managed asset passports](../assets/asset-passports.json). Unknown or incomplete
licenses fail CI. The local-only source inventory and takedown procedure are indexed
from [the asset-control guide](../assets/README.md).

For local validation, place authorized assets only in ignored runtime directories
such as:

```text
ldt-mvp/data/consent/
ldt-mvp/data/figure/
ldt-mvp/data/persona/
ldt-mvp/data/voices/
ldt-mvp/models/
ldt-mvp-desktop/public/models/personas/
ldt-mvp-desktop/public/models/live2d/
ldt-mvp-desktop/public/vendor/live2dcubismcore.min.js
ldt-mvp/out/
outputs/
```

Use only material you own or are authorized to use. Missing local assets may make
avatar, voice, persona, or media features unavailable; the application must report
that state rather than substitute someone else's likeness or voice.

## Local development

Prerequisites are Python 3.11 or 3.13, Node.js 18 or newer, and optionally Docker
Desktop for PostgreSQL and media dependencies.

From this directory:

```powershell
Copy-Item ldt-mvp/configs/default.example.yaml ldt-mvp/configs/default.yaml
cd ldt-mvp
python -m pip install -r requirements.txt
# For fused mode, set nexusflow.enabled and the NEXUSFLOW_* environment variables.
python scripts/check_nexusflow.py --config configs/default.yaml
python -m services.api.main --port 8766
```

In another terminal:

```powershell
cd alt-cunningham/ldt-mvp-desktop
npm ci
npm run dev
```

The checked-in examples are templates. Review every path and secret placeholder
before starting a model or media service. Fused mode never falls back when
NexusFlow is unavailable; local ASR/TTS/avatar/singing services remain the only
supported media path.

For the public demo only:

```powershell
cd alt-cunningham/ldt-mvp
scripts\setup_tts_cpu.bat
scripts\serve_kokoro.bat --device cpu --warm
```

In another terminal from the repository root:

```powershell
cd alt-cunningham/ldt-mvp-desktop
npm ci
npm test
npm run dev
```

Open the printed URL followed by `/demo`. Restricted Live2D/VRM/voice comparison
paths require an explicit `VITE_LDT_PROFILE=local` build after authorized media has
been placed in ignored local directories.

Live2D technical validation and its separate model/SDK license boundary are
documented in [docs/live2d-avatar.md](docs/live2d-avatar.md). Browser
screenshots for the ready, rollback, WebGL and missing-model states are in
[docs/live2d-scenarios.md](docs/live2d-scenarios.md).

## Tests

```powershell
cd alt-cunningham/ldt-mvp
python -m pytest tests -q

cd ../ldt-mvp-desktop
npm test
npm run lint
npm run typecheck
npm run build
```

The root repository checks are:

```powershell
python scripts/check-public.py
python scripts/check-docs.py
python scripts/check-naming.py
python scripts/check-assets.py
```

## Documentation

- [Import provenance and exclusions](docs/import-provenance.md)
- [Versioned persona evolution](docs/persona-evolution.md)
- [Persona management console](docs/persona-management.md)
- [NexusFlow integration design](../docs/alt-cunningham-nexusflow-integration.md)
- [User guide](docs/user-guide.md)
- [Script index](docs/scripts.md)
- [Live2D browser scenarios](docs/live2d-scenarios.md)
- [Backend guide](ldt-mvp/README.md)

All person, voice, persona, and third-party character assets remain local,
non-public, non-deliverable, and non-commercial unless a separate written
authorization explicitly says otherwise.

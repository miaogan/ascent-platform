# LDT MVP backend

`ldt-mvp` is the digital-human backend imported into `alt-cunningham/`. It owns
realtime capture, dialogue orchestration, ASR, TTS, avatar/lip-sync, singing,
persona-domain state, memory-facing product behavior, and the local API used by
`ldt-mvp-desktop`.

This backend includes the ERIS-8 fused NexusFlow adapter. The legacy model and
memory adapters remain for explicit development mode and are never fused-runtime
fallbacks. `libs/nexusflow.py` owns authentication, trace, retry, SSE,
Embedding, knowledge retrieval and long-term-memory calls. The operating contract
is defined in
[Alt Cunningham and NexusFlow integration](../../docs/alt-cunningham-nexusflow-integration.md).
The evidence-backed, human-approved evolution workflow is documented in
[Versioned persona evolution](../docs/persona-evolution.md).

## Start

Create an ignored local configuration from the public template:

```powershell
Copy-Item configs/default.example.yaml configs/default.yaml
python -m pip install -r requirements.txt
python -m services.supervisor --config configs/default.yaml --dry-run
# If nexusflow.enabled is true, verify reachability + authentication first:
python scripts/check_nexusflow.py --config configs/default.yaml
python -m services.api.main --config configs/default.yaml --port 8766
```

The API binds to loopback by default. Do not expose the local control plane directly
to a network.

## Tests

```powershell
python -m pytest tests -q
```

Focused checks are preferable while changing a single subsystem:

```powershell
python -m pytest tests/test_backends.py tests/test_memory.py tests/test_persona.py -q
python -m pytest tests/test_persona_evolution.py tests/test_nexusflow.py -q
python -m pytest tests/test_lipsync.py tests/test_api_drive.py -q
```

## Layout

```text
configs/             configuration examples; real local config is ignored
contracts/           cross-language service and message contracts
libs/                dialogue, memory, persona, autonomy, safety, and media helpers
services/api/        local FastAPI application and domain routers
services/audio/      ASR and TTS adapters
services/avatar/     local lip-sync and avatar engines
services/singing/    local singing conversion adapters
services/dialogue/   realtime ASR -> model -> TTS worker
tests/               backend and contract tests
```

## Local-only model and media data

Model weights, person portraits, voice references, persona records, generated
audio/video, databases, and caches are ignored and must not be committed. Keep only
authorized material in local runtime directories. Missing assets should produce a
visible unavailable state, not a substitute identity or silently degraded success.

See the parent [README](../README.md) for the full local-media boundary and
[user guide](../docs/user-guide.md) for operator-facing setup and troubleshooting.

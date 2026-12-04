# Local faster-whisper ASR

The service loads one CTranslate2 model at startup and exposes an
OpenAI-compatible `POST /v1/audio/transcriptions` endpoint. It does not contain
model weights. Mount the local model directory read-only.

## Model contract

- Source repository: `deepdml/faster-whisper-large-v3-turbo-ct2`
- Local model name: `large-v3-turbo`
- Required files: `config.json`, `model.bin`, `tokenizer.json`, `vocabulary.json`
- `model.bin` size used for the ERIS-18 verification: `1617884929` bytes
- `model.bin` SHA-256 used for the ERIS-18 verification:
  `e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da`
- The tracked [`MODEL-MANIFEST.sha256`](MODEL-MANIFEST.sha256) records the exact
  metadata/tokenizer files without publishing the weights.
- The service verifies the digest before loading and refuses to start on mismatch.

The model is approximately 1.55 GiB and is intentionally excluded from Git and
from the Docker build context.

## API

`POST /v1/audio/transcriptions` accepts multipart fields:

- `file` (required)
- `model` (optional; defaults to the mounted model)
- `language` (optional, for example `zh`)
- `prompt` (optional initial prompt)
- `response_format`: `json`, `verbose_json`, or `text`

The JSON response includes `text`, `language`, `duration`, `model`, `device`,
`compute_type`, `processing_ms`, `queue_ms`, and the verified model digest.
Empty, short, corrupt, and speechless audio fail explicitly; they never return a
fake empty success.

`GET /healthz` and `GET /readyz` report the loaded model, resolved device,
compute type, queue capacity, active requests, and pending requests.

## Local run

From the repository root:

```powershell
$service = "NexusFlow/services/faster-whisper"
uv venv --python 3.11 "$service/.venv"
uv pip install --python "$service/.venv/Scripts/python.exe" -r "$service/requirements.txt"
$env:WHISPER_MODEL_DIR = (Resolve-Path "alt-cunningham/ldt-mvp/models/asr/large-v3-turbo")
$env:WHISPER_DEVICE = "auto"
$env:WHISPER_COMPUTE_TYPE = "auto"
& "$service/.venv/Scripts/python.exe" -m app.preflight --model-dir $env:WHISPER_MODEL_DIR --load
Push-Location $service
& ".venv/Scripts/python.exe" -m app.server
Pop-Location
```

`WHISPER_DEVICE=auto` uses CUDA when CTranslate2 sees a device and otherwise
uses CPU. An explicit `WHISPER_DEVICE=cuda` fails preflight when CUDA is absent;
it does not report a CPU run as GPU. CPU inference is supported but is expected
to be materially slower for `large-v3-turbo`.

## Limits and errors

- `WHISPER_MAX_CONCURRENCY` defaults to `1`.
- `WHISPER_MAX_PENDING` defaults to `4`; a full queue returns
  `SPEECH_CAPACITY_EXCEEDED`.
- `WHISPER_QUEUE_TIMEOUT_SECONDS` defaults to `10`.
- `WHISPER_REQUEST_TIMEOUT_SECONDS` defaults to `120`.
- `WHISPER_MAX_UPLOAD_BYTES` defaults to 50 MiB.
- `WHISPER_MIN_AUDIO_SECONDS` defaults to `0.10`.
- VAD and no-speech filtering default on.

Model/configuration failures return `CAPABILITY_UNAVAILABLE`. Bad audio returns
`INVALID_SPEECH_REQUEST`. The queue and upload bounds, plus the single mounted
model, keep request-related memory bounded.

The inference library cannot forcibly cancel a CTranslate2 call already in
flight. A timed-out request is reported as `CAPABILITY_UNAVAILABLE` and the slot
remains occupied until the model call returns; this prevents an unobserved
timed-out request from exceeding the configured concurrency. Use a separate
worker process with a supervisor for hard cancellation.

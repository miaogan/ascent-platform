# Digital-human media output chain

The digital human now exposes a strict media entry that connects the shared
VoxCPM2 voice service to its existing DriveHub and WebSocket renderer:

```text
published Profile/version/reference + product grant
  -> POST /avatar/media
  -> NexusFlow /v1/audio/speech (VoxCPM2)
  -> non-silent WAV + stable NexusFlow output asset ID
  -> DriveHub durable media record
  -> /ws/drive drive frames with the same request ID
  -> /avatar/media/{id}/preview playback
```

This path is a product-level orchestration. It does not bypass identity,
tenant scope, product grants, published-version checks or audit. It also does
not fall back to synthetic lip motion or silent placeholder audio: missing
stable IDs, missing output assets, invalid WAV, silent model output, store
failure and frame failure all return an explicit error.

## API

| Route | Purpose |
| --- | --- |
| `POST /avatar/media` | Synthesize, persist and broadcast one media request |
| `GET /avatar/media` | List the current local account's recent media |
| `GET /avatar/media/{id}` | Read the stable record and summary |
| `GET /avatar/media/{id}/audio` | Download the persisted PCM16 WAV |
| `GET /avatar/media/{id}/frames` | Read the persisted 50 Hz drive frames |
| `GET /avatar/media/{id}/preview` | Play the real audio against the persisted 2D avatar frames |

`POST /avatar/media` requires `voice_profile_id`, `voice_model_version_id` and
`reference_asset_id`, plus the NexusFlow account/persona/project scope. The URL
and credential references remain in the backend configuration and never enter
the media record or public response.

The record keeps the NexusFlow output `asset_id`, audio SHA-256, 48 kHz sample
rate, duration, peak/RMS, frame count/rate, non-zero frame count, expression and
request ID. Audio and frame files are stored under the product-owned media
root; the API exposes stable routes rather than local paths.

## DriveHub and WebSocket

The live `/ws/drive` frames use the same `media_id` as the persisted record.
Clients can discard frames from an older request by comparing `request_id`.
The frame window is derived from the real VoxCPM2 WAV duration and its persisted
track starts at 0 ms and ends inside that duration. The current output has 50 Hz
frames (20 ms target), with normal scheduler jitter.

## Configuration and verification

The backend owns a NexusFlow token provider. It accepts either a scoped API key
or service-account credentials, resolves the configured Secret Store
reference, performs login/refresh when needed, and keeps access and refresh
tokens in process memory only. Supported references are:

```text
env:NAME
file:/path/to/secret
dotenv:/path/to/file.env#NAME
```

Set `tts_nexusflow_auth_mode` to `auto`, `api_key` or `service_account`.
`auto` prefers a resolvable API key, then resolvable service-account credentials,
then the explicit ignored local-development secret file. The local fallback
defaults to `configs/secrets/nexusflow.local.env`, which is Git-ignored. Do not
put an access token in YAML, browser storage, command-line arguments or logs.

`configs/avatar-media.e2e.example.yaml` documents the reference-backed runtime
configuration. Run the real proof with:

```powershell
python scripts/avatar_media_e2e.py `
  --gateway http://127.0.0.1:18080 `
  --digital-human http://127.0.0.1:8766 `
  --output-dir <evidence-dir> `
  --auth-mode service_account `
  --username-ref "dotenv:../../NexusFlow/deploy/.env#SEED_ADMIN_USERNAME" `
  --password-ref "dotenv:../../NexusFlow/deploy/.env#SEED_ADMIN_PASSWORD" `
  --profile <profile-id> `
  --model-version <version-id> `
  --reference <reference-asset-id>
```

Alternatively pass `--auth-mode api_key --api-key-ref env:NAME`. The script never
accepts a bearer token or password as a command-line value. It connects the
actual WebSocket first, calls the digital-human API,
downloads the persisted WAV/frames, captures the live drive frames, checks the
NexusFlow audit delta and renders a parseable preview screenshot. A nonzero exit
means at least one end-to-end check failed.

Contract tests use fake TTS and temporary stores to cover request isolation,
empty/silent audio, missing output assets, storage failure and API error
propagation. They are not real-model evidence.

## Boundary

The preview is a 2D canvas driven by persisted DriveHub frames and real audio.
It is not a Wav2Lip or MuseTalk video render. VoxCPM2 inference remains local
GPU-backed/self-hosted and still depends on the shared speech service and voice
worker being available.

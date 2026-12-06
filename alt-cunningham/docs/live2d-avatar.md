# Live2D digital-human technical validation

The 2D digital-human page now has a Live2D renderer behind an explicit feature
flag. The existing Canvas face remains available as a visible rollback and
diagnostic mode. A missing SDK, WebGL failure, model failure or unsupported
parameter never produces an unexplained blank stage.

## Local assets and licensing

The repository does not commit the Live2D model or Cubism Core binary:

- Model: Live2D Hiyori Momose, from the official Cubism Web Samples repository.
  It is governed by the Live2D Free Material License and Sample Data Terms.
  Hiyori's design must not be changed. Attribution is shown in the renderer
  failure/loading state and must also accompany distributed media.
- Runtime: `live2dcubismcore.min.js` is Live2D proprietary software and is not
  covered by this repository's MIT license. Obtain it under Live2D's terms and
  provide it at deployment time.
- `pixi-live2d-display` is MIT licensed. Its Cubism 4 bundle and PixiJS runtime
  are already vendored by this project.

Business users must check the Cubism SDK Release License threshold. This
technical validation does not grant commercial rights to the model, SDK,
character design, voice reference or generated likeness.
The digital-human product is also an "Expandable Application" under Live2D's
Proprietary Software License Agreement, so public distribution requires the
separate prior application/approval described by Live2D. This branch is for
technical validation and does not make that product launch or license decision.

From `alt-cunningham/ldt-mvp-desktop`, after reviewing the two license links,
download the ignored local assets:

```powershell
powershell -ExecutionPolicy Bypass -File assets/fetch-live2d-assets.ps1 -AcceptLicense
```

The script writes only to ignored paths:

```text
public/models/live2d/hiyori/
public/vendor/live2dcubismcore.min.js
```

Deployments must provide those files through an authorized asset bundle or CDN.
They are not deliverables from the public repository.

## Enable and verify

Live2D defaults off until a real browser and real VoxCPM2 run have been
accepted. Enable it with `VITE_LIVE2D_AVATAR=true`, with `?avatar=live2d` on the
2D page, or with the in-page "Live2D technical validation" checkbox. Use
`?avatar=placeholder` or turn the checkbox off to test the explicit rollback.

The renderer reports:

- WebGL unavailable;
- Cubism SDK unavailable;
- model resource missing;
- model parse/load failure;
- normal loaded state and compatible-parameter count.

The 2D page resolves the selected persona's ready/published voice model and
posts to `POST /avatar/media` with the stable Profile ID, model version ID and
reference asset ID. The existing DriveHub then emits request-scoped audio and
50 Hz frames carrying the same `media_id`. Stale, duplicate and out-of-order
frames are discarded before they can change the current model.

## Stable animation contract

Transport frames are converted by `src/avatar/live2d/parameterMapper.ts` into a
renderer-neutral target. It maps:

| Product target | Cubism parameter |
| --- | --- |
| mouth opening | `ParamMouthOpenY` |
| mouth expression / viseme shape | `ParamMouthForm` |
| eye openness | `ParamEyeLOpen`, `ParamEyeROpen` |
| gaze | `ParamEyeBallX`, `ParamEyeBallY` |
| head motion | `ParamAngleX`, `ParamAngleY`, `ParamAngleZ` |
| eyebrows | `ParamBrowLY`, `ParamBrowRY` when present |
| cheek | `ParamCheek` when present |
| body / breathing | `ParamBodyAngleX/Y/Z`, `ParamBreath` when present |

Missing model parameters are ignored. Mouth and eye values have explicit
limits, one-pole smoothing and per-second delta bounds. Audio energy contributes
to mouth amplitude. Blink, breathing, gaze and low-amplitude head motion run as
idle layers; only mouth motion owns the mouth channel, so idle actions do not
overwrite speech.

Current limitations:

- Mouth timing is driven by the established text viseme timeline plus real
  audio energy; no phoneme forced aligner is installed, so this is not acoustic
  forced alignment.
- Hiyori is a technical-validation sample rather than final commercial art.
- WebGL is required. Headless screenshots must not use Chromium's
  `--disable-gpu` flag if they are intended to prove Live2D rendering.

## Verification levels

The captured ready, explicit rollback, WebGL failure and model-missing
scenarios are documented with screenshots in
[`live2d-scenarios.md`](live2d-scenarios.md).

Run focused frontend checks without claiming real-model success:

```powershell
npm test -- --run src/avatar/live2d
npm run typecheck
npm run build
```

The optional browser evidence runner uses Python Playwright with the installed
Microsoft Edge:

```powershell
python -m pip install -r requirements-browser-e2e.txt
python scripts/live2d_browser_e2e.py --url http://127.0.0.1:4173 `
  --scenario ready --output-dir ../outputs/live2d-ready
```

The script also supports `webgl-unavailable`, `model-missing` and `placeholder`
scenarios.

The real acceptance proof additionally requires:

1. a running NexusFlow VoxCPM2 profile, published model version and authorized
   reference audio;
2. the digital-human API with the ignored Live2D assets available and a
   resolvable NexusFlow API-key or service-account secret reference;
3. a browser with WebGL;
4. an actual `POST /avatar/media`, `/ws/drive` capture and screenshot/video
   showing this request's audio and frames.

With those dependencies running, the product-level browser check is:

```powershell
python scripts/live2d_voxcpm2_e2e.py `
  --frontend http://127.0.0.1:4173 `
  --digital-human http://127.0.0.1:8766 `
  --persona <persona-with-published-voice> `
  --output-dir ../outputs/live2d-voxcpm2
```

It submits through the visible 2D-page media form, waits for the request-scoped
frames, downloads the persisted WAV/frames, and saves three timed browser
screenshots plus a machine-readable result. It exits nonzero unless all checks
pass. The backend mints and refreshes NexusFlow tokens in memory; no bearer
token or password belongs in the browser, YAML, command-line arguments or logs.

Unit and contract tests do not substitute for that GPU/model/browser E2E.

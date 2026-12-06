# Live2D avatar browser scenarios

This page records the browser-level validation states for ERIS-28. The images
below prove that the Live2D renderer and its explicit fallback paths are
visible and diagnosable; they do **not** represent the final real VoxCPM2
audio-to-Live2D acceptance run.

- Evidence date: 2026-12-06
- Base commit: `08798c01f80380ee8cae5f624051b6b249fb0115`
- Browser: Microsoft Edge driven by Playwright
- Viewport: `1440x960`
- Model in the ready scenario: local Live2D Hiyori Momose sample asset
- Machine-readable results: [ready](evidence/live2d-avatar/result.json),
  [WebGL unavailable](evidence/live2d-avatar/webgl-unavailable.result.json),
  [model missing](evidence/live2d-avatar/model-missing.result.json), and
  [placeholder](evidence/live2d-avatar/placeholder.result.json)

## Scenario matrix

| Scenario | Entry | Expected browser state | Observed |
| --- | --- | --- | --- |
| Live2D ready | `?avatar=live2d` or the in-page validation checkbox | The Hiyori model is visible, the Canvas fallback is hidden, the render tick advances, and idle animation changes the stage | `ready`, 41 rendered frames, positive render tick, 57,643 changed pixels between timed captures |
| Explicit placeholder | `?avatar=placeholder` | Live2D remains off and the existing Canvas face is shown as a deliberate diagnostic rollback | `not-rendered`, visible Canvas face, visible rollback label |
| WebGL unavailable | Browser launched without WebGL, then `?avatar=live2d` | No blank stage; `WEBGL_UNAVAILABLE` and the Canvas fallback are visible | `fallback / WEBGL_UNAVAILABLE`, non-blank fallback |
| Model resource missing | Intercept the Live2D manifest request with a 404, then `?avatar=live2d` | No blank stage; `MODEL_MISSING`, the asset-fetch command, and the Canvas fallback are visible | `fallback / MODEL_MISSING`, non-blank fallback |

The ready result reports 240 fps in headless Edge. This confirms that the
renderer was advancing during the capture; it is not a product performance
figure.

## Reproduce

From `alt-cunningham/ldt-mvp-desktop`, provide the ignored local model and
Cubism Core runtime, enable the feature, and start the frontend:

```powershell
powershell -ExecutionPolicy Bypass -File assets/fetch-live2d-assets.ps1 -AcceptLicense
$env:VITE_LIVE2D_AVATAR = "true"
npm run dev -- --host 127.0.0.1 --port 4173
```

In another terminal, from `alt-cunningham/ldt-mvp`:

```powershell
python -m pip install -r requirements-browser-e2e.txt

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario ready `
  --output-dir ../outputs/live2d-ready

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario webgl-unavailable `
  --output-dir ../outputs/live2d-webgl

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario model-missing `
  --output-dir ../outputs/live2d-model-missing

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario placeholder `
  --output-dir ../outputs/live2d-placeholder
```

Each command exits nonzero unless its scenario assertion and non-blank
screenshot check pass.

## Ready

The Live2D model is visible with the status `Live2D 已就绪`. The Canvas
placeholder is hidden and the Hiyori sample is rendered inside the product
page.

![Live2D ready, first timed capture](evidence/live2d-avatar/live2d-ready-a.png)

![Live2D ready, second timed capture](evidence/live2d-avatar/live2d-ready-b.png)

The two captures differ even without a media request, which verifies that the
idle animation layer is running.

## Explicit placeholder rollback

`?avatar=placeholder` forces the diagnostic path. The page shows the Canvas
face and the visible `回滚：占位诊断` label.

![Explicit Canvas placeholder rollback](evidence/live2d-avatar/live2d-placeholder-a.png)

## WebGL unavailable

The browser is started without WebGL. The Live2D stage must not remain blank;
the page reports `WEBGL_UNAVAILABLE`, explains the fallback, and keeps the
Canvas renderer visible.

![WebGL unavailable fallback](evidence/live2d-avatar/live2d-webgl-unavailable-a.png)

## Model resource missing

The Live2D manifest request is intentionally failed. The page reports
`MODEL_MISSING`, displays the local asset-fetch command, and keeps the Canvas
fallback visible.

![Live2D model missing fallback](evidence/live2d-avatar/live2d-model-missing-a.png)

## Evidence integrity

The checked-in capture hashes match the scenario result files:

```text
0388d8db0beb27bf27f315b93e602ce26859400b5f69d09779401e442cff6f18  live2d-ready-a.png
e6a9c12339fd82e1fc9dedd7ab871b29871a7537a126118a9f4949048f22673c  live2d-ready-b.png
49bf965c8e851696d3cc32d02f24211e75e6d49119cc67f776912f8638520678  live2d-webgl-unavailable-a.png
fdb90ef0c7b8c144715f9a0a387b6c996d3bccf73d7313eba7d5dea5813c3db3  live2d-model-missing-a.png
607dcd44208bc712d62c65f4fbdb9d665f7bb94ba35621bee40fb4ab2ccc036f  live2d-placeholder-a.png
```

## Remaining acceptance boundary

These captures validate the model renderer, its ready state, idle motion, and
the required failure/rollback states without issuing a VoxCPM2 request. The
final acceptance evidence still requires an authorized NexusFlow Profile,
published model version and reference asset so that a real WAV, DriveHub
`media_id`, `/ws/drive` frames and the Live2D browser output can be captured
for the same request.

Until that protected configuration is available, Live2D remains behind the
feature flag and is not the production default.

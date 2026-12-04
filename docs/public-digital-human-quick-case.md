# Public digital-human quick case

The public `/demo` route is a small end-to-end case that uses only green assets:

`start -> original avatar -> original persona -> text reply -> browser speech ->
mouth/expression animation -> rendered page`

It is intentionally independent of the imported Live2D character, person
portraits, voice references, Wav2Lip weights/examples, and the Python backend.

## Run from a fresh checkout

Prerequisites: Node.js 18 or newer and a browser with SpeechSynthesis support.

```powershell
cd alt-cunningham/ldt-mvp-desktop
npm ci
npm run dev
```

Open the URL printed by Vite and navigate to `/demo`. Select a suggested prompt or
enter original text. The page shows the resulting text, requests a browser voice,
and animates mouth and expression state while that voice is active.

For a production-style static check:

```powershell
npm run build
npm run preview
```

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

The public case uses the browser SpeechSynthesis runtime against original text.
No generated audio or voice model is committed. Available voices vary by browser
and operating system, and no identity matching, clone, or commercial voice license
is claimed. If synthesis fails, the page exposes the failure and retains the text
and procedural expression path.

For a production deployment that requires a stable self-hosted voice, supply an
approved open-source TTS model or a written licensed voice authorization, add its
passport and evidence hashes, and document the install/capacity prerequisites.

## Verification

```powershell
python scripts/check-assets.py
python -m pytest tests/test_asset_gate.py -q
cd alt-cunningham/ldt-mvp-desktop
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

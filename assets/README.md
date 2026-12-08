# Managed asset passports

`alt-cunningham/` contains both software and media-shaped resources. A file being
tracked does not establish that its commercial, redistribution, modification, or
AI-synthesis rights are acceptable. Every managed asset therefore has a passport
in [asset-passports.json](asset-passports.json), validated by
`python scripts/check-assets.py`.

## Tiers

| Tier | Meaning | Allowed locations |
| --- | --- | --- |
| green | The recorded terms permit public redistribution and the intended use. | Public source, public builds, screenshots, recordings, and demos. |
| yellow | Use is limited to an internal demonstration or a specifically recorded scope. | Ignored local paths only. Never a public build or artifact. |
| red | Rights are absent, unclear, non-commercial, identity-bound, or otherwise insufficient. | Explicit local comparison profile only. Never committed or published. |

Unknown licenses fail closed. The accepted public license set is in
[license-whitelist.json](license-whitelist.json). A non-whitelisted license can
only be represented by a time-bounded, evidence-backed entry in
[exceptions.json](exceptions.json); absent such an entry it is rejected.

## Required fields

Each managed asset records:

- stable ID and repository path;
- tier, type, and descriptive title;
- source type, source URL where available, and an immutable version/hash anchor;
- creator and license;
- commercial, public-redistribution, modification, and AI-synthesis permissions;
- territory and term;
- portrait and voice consent status;
- attribution requirement and exact attribution text;
- the asset SHA-256;
- one or more authorization-evidence paths with their SHA-256 values.

The schema is [asset-passport.schema.json](schema/asset-passport.schema.json). The
checker intentionally implements the subset needed by CI without downloading a
schema package, so it remains runnable in a fresh checkout.

## Evidence and attribution

Public license texts live under `third-party-licenses/`. Private contracts,
identity releases, receipts, and correspondence never belong in the public repo.
Record their private storage location and hash in the passport instead.

Run:

```powershell
python scripts/check-assets.py --write-attribution
python scripts/check-assets.py
```

The first command regenerates [attribution.md](attribution.md) and the human-readable
[asset register](asset-register.md) from the passports. CI rejects stale generated
files.

## Local-only inventory

[local-only-inventory.json](local-only-inventory.json) records the excluded source
snapshot from `alt_cunningham` at commit
`39f1a41ee76b4df98c0de3aeb02537440779b5c9`. CI rejects any tracked file that
matches one of those SHA-256 values or enters a forbidden local-media path.

The original local tree remains the effect reference only. Replacing a red asset
requires a new green passport entry, its provenance evidence and hash, and an
updated public entrypoint; deleting the file alone does not relabel its license.

## Public quick case

The public entrypoint is `/demo` in `alt-cunningham/ldt-mvp-desktop/`. It loads
[the original persona](../alt-cunningham/ldt-mvp-desktop/src/quick-case/persona.json),
[procedural avatar](../alt-cunningham/ldt-mvp-desktop/src/quick-case/avatar.json),
[scene](../alt-cunningham/ldt-mvp-desktop/src/quick-case/scene.json), and
[soundscape](../alt-cunningham/ldt-mvp-desktop/src/quick-case/soundscape.json)
only.

The public voice is the Apache-2.0 `zf_001` package from
`hexgrad/Kokoro-82M-v1.1-zh`, served by the self-hosted Kokoro API. Code, model
checkpoint, and voice package are recorded separately in
[`kokoro-model-lock.json`](kokoro-model-lock.json),
[`kokoro-voice-zf-001.json`](kokoro-voice-zf-001.json), and
[the provenance evidence](evidence/kokoro-model-provenance.md). Model and voice
binaries are operator-downloaded and excluded from the public tree.

The page starts in an explicit `CAPABILITY_UNAVAILABLE` state when the service or
model is missing. It never silently substitutes browser speech synthesis. The
service verifies the model SHA-256 and reports CPU/CUDA capabilities before use.

## Revocation or infringement response

See [takedown-and-replacement.md](takedown-and-replacement.md). The process is
designed to make affected public surfaces fail closed before a replacement is
approved.

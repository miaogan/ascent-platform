# Licensing and content provenance

## First-party code

The root [LICENSE](../LICENSE) applies MIT terms to first-party Ascent code. The
original learner application also retains its MIT license at
`code_learning/LICENSE`.

## Bundled third-party learning material

### fe-interview

- Source: <https://github.com/haizlin/fe-interview>
- License: MIT
- Copyright: 2019 haizhilin
- Use: 20 AI-rewritten objective questions based on upstream HTML/CSS/JavaScript
  topics.
- Full upstream license and adaptation statement:
  `code_learning/docs/question-bank-staging/notice-fe-interview.md`.

### Alibaba Cloud ACP learning quizzes

- Source: <https://atomgit.com/alibabaclouddocs/aliyun_acp_learning>
- License: Apache License 2.0
- Use: 32 transcribed objective questions from the official open tutorial after
  removing presentation markup.
- Provenance: `code_learning/docs/question-bank-staging/provenance.md`.
- License text: [Apache-2.0](../third-party-licenses/Apache-2.0.txt).

Other question-bank entries are recorded as self-authored/AI-generated and manually
reviewed in the provenance file. The Markdown and JSON files remain the source of
record for counts and transformations.

## Runtime dependencies and models

Go modules, Python packages, npm packages, container images, fonts, and model weights
are not relicensed by this repository. Their pinned versions and upstream licenses
continue to apply.

This source repository does not vendor those dependencies. Before distributing binary
images or a hosted service, generate an SBOM and a transitive third-party notice set
from the exact image contents. Verify model and dataset licenses separately from the
software license.

### Kokoro quick-case TTS

The public digital-human quick case uses `hexgrad/Kokoro-82M-v1.1-zh` and the
`zf_001` voice under Apache-2.0, through the `kokoro==0.9.4` inference package.
The Chinese G2P dependency is `misaki==0.9.4`, also Apache-2.0. Code, model
checkpoint, and voice package are recorded separately in
[`kokoro-model-lock.json`](../assets/kokoro-model-lock.json) and
[`kokoro-voice-zf-001.json`](../assets/kokoro-voice-zf-001.json). The source lock
is public; model and voice binaries are downloaded by the operator and excluded
from this repository. The model and `zf_001` package SHA-256 values are verified
by the service before use.

The public case does not make a real-person identity or voice-cloning claim. Its
record is engineering provenance, not a legal opinion or a guarantee against
third-party claims.

## Managed creative and media assets

Tracked creative/media files and bundled browser runtimes are enumerated in
[asset-passports.json](../assets/asset-passports.json). The automated gate checks
source, license, permission matrix, consent, attribution, evidence hashes, and the
asset's own SHA-256. Only green assets may be tracked in the public tree; unknown or
incomplete terms fail closed.

See [the asset-control guide](../assets/README.md), the
[public quick case](public-digital-human-quick-case.md), the generated
[asset register](../assets/asset-register.md), generated
[attribution list](../assets/attribution.md), and the
[takedown/replacement procedure](../assets/takedown-and-replacement.md).

## Excluded private material

The public snapshot does not include user résumés, uploaded customer documents,
internal prompts, internal task records, production deployment keys, or private
architecture material.

The `alt-cunningham/` import excludes third-party character models and textures,
VRM samples, person portraits, voice references, persona records, recordings,
screenshots, generated media, and model weights. Source-code references or sample
configuration names do not grant rights to those assets. See
[Import provenance](../alt-cunningham/docs/import-provenance.md) and the project
[README](../alt-cunningham/README.md) for the local-only boundary.

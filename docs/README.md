# Documentation

Start with the root [README](../README.md). The public documentation is organized
around the questions needed to run, review, and release Ascent:

| Topic | Document |
| --- | --- |
| Product and system boundaries | [Architecture](architecture.md) |
| Runtime and failure boundary | [Capability boundary](capability-boundary.md) |
| Digital-human NexusFlow integration | [Alt Cunningham integration](alt-cunningham-nexusflow-integration.md) |
| Offline ASR/TTS capability and failure contract | [Speech capabilities](../NexusFlow/docs/speech-capabilities.md) |
| Shared voice profiles, consent, versions and migration | [Shared voice foundation](../NexusFlow/docs/shared-voice-foundation.md) |
| Shared voice engine dispatch and real runtime evidence | [Shared voice runtime](../NexusFlow/docs/shared-voice-runtime.md) |
| Digital-human import and exclusions | [Import provenance](../alt-cunningham/docs/import-provenance.md) |
| Public digital-human quick case | [Green-asset demo](public-digital-human-quick-case.md) |
| Digital-human integration regression | [Integration regression](integration-regression.md) |
| Managed asset passports | [Asset control](../assets/README.md) |
| Single-node and HA operation | [Deployment](deployment.md) |
| Multi-replica verification | [HA verification](ha.md) |
| Local performance evidence | [Capacity](capacity.md) |
| Test matrix and evidence | [Testing](testing.md) |
| Per-scenario full-stack evidence | [ERIS-21 E2E scenarios](e2e-scenarios/README.md) |
| Public-tree audit and security posture | [Security audit](security.md) |
| Paired release manifest and rollback | [Release](release.md) |
| Third-party and content licensing | [Licensing](licensing.md) |
| Repository path and file naming | [Naming conventions](naming.md) |

Historical internal task folders are not part of the public repository. The
canonical architecture, evidence, release boundary, and rollback rules are maintained
in this directory to avoid two drifting copies.

The root repository is the only development and release checkout. Its merged history
contains path-scoped imports from the original `code_learning` and `NexusFlow`
branches; [Release](release.md) records the branch tips and verification commands.

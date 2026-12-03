# Paired release manifest and rollback

## Combined repository model

`ascent-platform` is the single Ascent development, release, and deployment
repository. The two component directories are ordinary trees in this repository, not
submodules or nested repositories.

The combined history preserves both source histories beneath their directory prefixes:

- `code_learning/`: 287 path-scoped commits ending at `f7692da`
- `NexusFlow/`: 121 path-scoped commits ending at `61f489a`
- Merge commit `3a66f2b` has those two imported tips as its parents.

The original branch commits `2f0db9e` and `a568f36` identify the content used for the
public snapshot. Their source repositories are archived separately and are not
rewritten or updated by Ascent releases.

Verify the combined lineage from a fresh clone:

```powershell
git rev-list --parents -n 1 3a66f2b
git merge-base --is-ancestor source/code-learning-epic-blend main
git merge-base --is-ancestor source/nexusflow-epic-blend main
git log --oneline -- source/code-learning-epic-blend
git log --oneline -- source/nexusflow-epic-blend
git ls-tree -r --name-only source/code-learning-epic-blend | Select-String '^code_learning/'
git ls-tree -r --name-only source/nexusflow-epic-blend | Select-String '^NexusFlow/'
```

The `source/...` refs are annotated archival tags in the public repository. They make
the path-scoped import auditable from a fresh clone without recreating the two inner
Git repositories.

## Ascent 0.1.0 source snapshot

| Component | Source branch | Source commit |
| --- | --- | --- |
| `code_learning` | `epic/blend` | `2f0db9e` |
| `NexusFlow` | `epic/blend` | `a568f36` |

The public commit hashes differ because sensitive paths were removed from both source
histories before publication. The source commit identifiers above identify the exact
content supplied for this release.

## Required release fields

Every production candidate must record:

- Ascent public commit and tag;
- both component source commits;
- image tags and immutable digests for every application image;
- schema/migration version and the order migrations were applied;
- Compose files, profiles, overlay order, and rendered non-secret configuration;
- active JWT key ID and the location of public keys;
- external services and model/embedding/rerank versions;
- checksum or digest of each migration, configuration, and deployment artifact;
- test and capacity evidence paths;
- rollback owner and restore point.

Never use floating `latest` as the only release identity.

## Compose composition

Single local:

1. NexusFlow: `NexusFlow/deploy/docker-compose.yml`
2. Learner: `code_learning/docker-compose.yml`
3. Fusion overlay: `code_learning/docker-compose.fusion.yml`
4. Local HTTP overlay: `deploy/compose.local.yml`

Local HA:

1. NexusFlow: `NexusFlow/deploy/docker-compose.yml`
2. NexusFlow HA overlay: `NexusFlow/deploy/docker-compose.ha.yml`
3. Learner: `code_learning/docker-compose.yml`
4. Fusion overlay: `code_learning/docker-compose.fusion.yml`
5. Learner HA overlay: `code_learning/docker-compose.ha.yml`

The HA overlays are alternative deployment profiles, not production high-availability
certification.

## Database migration order

1. Take a PostgreSQL backup and verify that a restore can be listed/read.
2. Start PostgreSQL and wait for readiness.
3. Start NexusFlow identity/schema owners; confirm idempotent schema creation.
4. Start the learner backend; confirm advisory-lock-protected schema/seed completion.
5. Run knowledge-base and webhook subscription reconciliation.
6. Run the minimal E2E before admitting general traffic.

Destructive DDL, full index rebuilds, key deletion, and queue purges require a
separate maintenance decision and a recorded restore point.

## Required secrets

- PostgreSQL password
- Seed administrator password
- Agent Hub administrator token
- Webhook events token
- Webhook encryption key
- RS256 active key ID, public-key file, and auth-only signing key
- Learner backend webhook secret, service token if enabled, and app secret
- Model, embedding, rerank, object-store, and observability credentials as applicable

Secrets belong in a secret manager or ignored local files, never in Git, images,
Issue comments, or logs.

## Rollout

1. Render and diff Compose configuration.
2. Publish a new verification-key set before signing with it.
3. Deploy compatible platform services.
4. Deploy the learner backend and frontend.
5. Run health, login, token invalidation, upload, webhook, retrieval, sandbox, workflow,
   and admin-console checks.
6. Observe error rate, authentication `503`s, queue depth, DLQ, database connections,
   Redis clients, and p95/p99 latency.

## Rollback

1. Switch application images to the previous known-good pair.
2. Preserve the current database and durable queues; do not delete audit or identity
   tables.
3. Keep RS256 and fail-closed revocation enabled. If an old image cannot verify the
   current algorithm, treat that as a maintenance-window decision rather than
   disabling verification.
4. Retain the old public key until all tokens signed with it expire.
5. Re-run login, `/api/me`, upload, webhook, retrieval, sandbox, workflow, and Redis
   failure checks.

## Current release limitations

- No production capacity claim.
- No middleware HA in the local harness.
- No production TLS/domain/CORS proof.
- Service-token delegated-user audit attribution remains open.
- Real-model cost and latency were not measured for this release.

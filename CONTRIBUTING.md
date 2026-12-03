# Contributing to Ascent

## Before you start

- Use an issue or proposal to describe behavior changes and deployment-affecting
  changes before implementation.
- Never commit secrets, real résumés, customer documents, database dumps, model
  credentials, private keys, or machine-specific paths.
- Keep `code_learning/` and `NexusFlow/` as the only top-level project directories.
  Existing build, Compose, and test paths depend on those names.
- Preserve the security model: the auth service alone signs JWTs; verifiers receive
  public keys only; Redis-backed revocation failures remain fail-closed.

## Development

Create a focused branch and keep unrelated worktree changes out of the commit.

Typical checks:

```powershell
python ./scripts/check-public.py
python ./scripts/check-docs.py
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action config

cd code_learning/backend
python -m pytest -q
python -m ruff check app tests

cd ../../NexusFlow/backend
go test ./...
go vet ./...

cd ../web
npm ci
npm test
npm run build
```

Run the narrower suite that matches a change when a full matrix is not practical, and
state exactly what was not run. Deployment, identity, persistence, queue, and
multi-replica changes require the relevant fault and integration checks.

## Pull requests

A pull request should include:

- the user-visible behavior and affected boundaries;
- migration or compatibility notes;
- commands and results for the checks actually run;
- screenshot or API evidence for UI/API changes where useful;
- license/provenance updates for any new data, model, image, or vendored dependency.

Do not put credentials or personal data in issues, pull requests, logs, screenshots,
or test fixtures. Use synthetic, clearly marked examples.

## Commits

Use logical commits. Keep documentation, security, data, and runtime behavior changes
together when they describe the same operational unit. Do not mix unrelated cleanup
into a release candidate.

## Public-release checklist

Before publishing a release:

1. Run `scripts/check-public.py`.
2. Run `scripts/check-docs.py`.
3. Render every documented Compose command.
4. Verify a fresh checkout can follow the README.
5. Record component commits and image digests.
6. Verify the third-party notices and data provenance.
7. Confirm the release statement does not turn local benchmarks into production
   guarantees.

# Security Policy

## Reporting a vulnerability

Do not open a public issue for a vulnerability. Contact the maintainer listed on the
GitHub repository profile and include:

- affected component and version/commit;
- reproduction steps;
- security impact and required preconditions;
- any suggested mitigation.

Please allow time for triage and a coordinated fix before disclosure.

## Supported versions

Security fixes target the latest commit on `main`. Older component snapshots are
provided for history only and are not maintained releases.

## Security model

- Production identity uses RS256. Only the auth service receives the signing private
  key; gateway, user, query, learner backend, and other verifiers receive public keys.
- Production rejects shared HS256 secrets and unverified fallback paths.
- Redis-backed token revocation and shared rate limits fail closed. A request that
  cannot prove it is authorized must not be allowed through.
- Uploaded files, parsed documents, résumés, chat data, and secrets must not be
  committed. Use synthetic fixtures.
- The local sandbox backend is a development aid, not a production isolation
  boundary. Production must use a remote sandbox with explicit resource limits.
- The local HA harness does not prove middleware high availability or public
  multi-tenant capacity.

## Secrets

Never commit:

- `.env` files with real values;
- JWKS private keys or PEM private keys;
- database, Redis, RabbitMQ, MinIO, model-provider, or webhook credentials;
- session dumps, database files, logs, screenshots containing personal or customer
  data;
- production hostnames, deployment keys, or account credentials.

Run `python scripts/check-public.py` before any public push. It is a guardrail, not a
replacement for reviewing the diff and rotating anything that may have leaked.

## Deployment responsibilities

Operators must provide TLS, a production `CORS_ORIGINS` allowlist, secure cookies,
non-default administrator and middleware credentials, a secret manager, backups,
network isolation, and tested rollback. Complete production readiness still requires
resource sizing and capacity validation for the real model and middleware topology.

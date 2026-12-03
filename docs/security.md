# Security audit

This document records the public-release audit of the merged source tree.

## Excluded from public history

The following were present in the source repositories or their history and were
filtered from the public commit graph:

- agent instruction and internal run logs;
- internal task folders containing workstation paths and operational host details;
- an internal-only architecture document marked confidential;
- a user-uploaded Word document used as a planning input;
- personal avatar artwork;
- deployment scripts containing a specific public host;
- internal change-plan documents whose state no longer matched the implementation.

Current HEAD and history were checked, not only the working tree.

## Secret and artifact policy

The root [`.gitignore`](../.gitignore) excludes:

- real `.env` files, generated key material, certificates, and deploy credentials;
- databases, SQLite sidecars, backups, logs, runtime object data, uploads, and browser
  caches;
- Python/Node/Go dependency directories and build output;
- test/report caches, temporary output, model training artifacts, and local IDE files.

Examples and Compose templates keep secrets empty or as unmistakable placeholders.
Production startup rejects weak administrator values and shared HS256 secrets.

## Data review

- No real résumé or customer document is included. The demonstration résumé is
  synthetic and uses masked contact data.
- Test contact details use reserved examples such as `example.com` or documented
  synthetic phone numbers.
- Question-bank inputs are self-authored or explicitly attributed. Known third-party
  sources are the MIT `haizlin/fe-interview` material and Apache-2.0 Alibaba Cloud ACP
  tutorial quizzes.
- No model weights, private prompts, internal task logs, or production database dumps
  are included.

## Identity and service checks

- Only Auth Service receives `JWT_SIGNING_KEY_HOST_FILE`.
- Gateway and business verifiers receive the public-key JSON.
- JWKS contains no private RSA parameters.
- Redis-backed revocation and rate-limit failures do not fall back to unverified
  memory state in the fused topology.
- Readiness and health endpoints report dependency state without exposing secrets.

## Automated checks

Run:

```powershell
python ./scripts/check-public.py
```

The checker enumerates tracked files, rejects known sensitive names/extensions,
flags large files, scans text for private key markers, common token formats,
host-specific paths, and non-example credentials, and reports the maximum tracked file
size.

This is defense in depth, not proof that every possible secret can be detected. Any
credential that may have entered a public branch must be rotated even if later
removed.

## Remaining production risks

- Real production TLS/domain/CORS configuration is not exercised.
- Service-token calls lack end-user audit attribution.
- Local middleware has no HA or multi-zone failure domain.
- Local sandbox mode is not a production isolation boundary.
- Compiled images and hosted models need a release-time transitive license and SBOM
  process.

Report vulnerabilities according to [SECURITY.md](../SECURITY.md).

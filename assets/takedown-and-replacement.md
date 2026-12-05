# Asset takedown and replacement

This runbook applies when an asset license is revoked, an infringement claim is
received, provenance is found to be incomplete, or a restricted file is detected
in a public surface.

1. **Freeze publication.** Stop new public demos and artifact publication. Do not
   argue the claim in the repository or publish the claimant's private evidence.
2. **Locate exposure.** Search `asset-passports.json` by asset ID and SHA-256, then
   search tracked files, builds, screenshots, recordings, release attachments, and
   deployment manifests for the asset path and hash.
3. **Invalidate the passport.** Change the asset tier to `red`, set the relevant
   permission to `not_allowed`, or remove the public entrypoint. CI must fail at
   this point rather than continue serving the asset.
4. **Remove public material.** Delete the asset from tracked source and public
   build inputs. If history contains a secret or private identity record, follow
   the security incident process in addition to this runbook.
5. **Replace only with green evidence.** Add the replacement's source, license,
   rights matrix, consent status, evidence hashes, and file hash. A technical
   placeholder is not a replacement.
6. **Regenerate and verify.** Run `python scripts/check-assets.py
   --write-attribution`, then `python scripts/check-assets.py`,
   `python scripts/check-docs.py`, and `python scripts/check-public.py`. Rebuild the
   public demo from a fresh checkout before restoring publication.
7. **Record the outcome.** Preserve the incident date, affected asset IDs,
   replacement IDs, commit SHAs, public surfaces rebuilt, and remaining review
   items in the owning issue. This is an engineering record, not a legal opinion.

If the replacement requires purchase, a new contract, voice/portrait consent, or a
legal interpretation, stop and record it as a decision item. Do not accept terms or
spend funds on the requester's behalf.

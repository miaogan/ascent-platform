# Persona management console

`/persona-management` is the administrator-only release console for the
digital-human API. It is intentionally a version-management surface, not a
persona text editor.

## Scope and deep links

The URL is the source of truth for the active scope and selection:

```text
/persona-management?persona=<id>&team=<id>&profile=private|public&shareable=true|false&version=<id>
```

Use `draft=<id>` instead of `version=<id>` while reviewing a proposal. The page
uses `replace` when the scope or selection changes, so back-button history is
not polluted by every timeline click.

Changing the persona, team, profile, or shareability cancels in-flight requests,
clears old business data immediately, and removes version/draft parameters that
belong to the previous scope.

## Decision semantics

- A draft stays read-only until an administrator enters a note and confirms
  publication.
- Publication is never optimistic. The page re-reads versions and drafts, checks
  `status=published` and `published_version_id`, then selects the appended
  version.
- Rollback checks the ledger again before sending the request. If the ledger
  changed, the request is not sent and the note remains available for a new
  confirmation.
- Rollback must append a `rollback` version whose `restored_version_id` matches
  the selected target. Existing history is never rewritten.
- Ambiguous writes (timeout, broken connection, or 5xx) enter `unknown`. They
  never auto-retry and expose only explicit reconciliation and leaving the page.
- Every evolution read has a 10-second client deadline. A deadline aborts the
  transport and is retried once, just like a network error or `502/503/504`.
  `403`, `404`, `422`, and ordinary cancellation are never retried.

The API has no independent active-version pointer in this release. The UI
therefore labels the newest ledger record as “台账最新版本” rather than claiming
it proves the current active persona.

## Failure behavior

- A missing or unauthorized administrator session shows a full-page 403 before
  any evolution endpoint is called.
- A later 403 clears all loaded version, draft, and evidence data.
- A 401 stores the unsubmitted note and current URL for the next login.
- A deep-link 404 removes only that invalid parameter; the rest of the ledger
  remains usable.
- Module refresh failures preserve the last successful data, mark it `stale`,
  and disable publish and rollback.
- Initial read timeouts leave the affected module in a persistent error state
  with an explicit re-read action. A later scope switch still discards the old
  deadline or its late failure.
- A stale draft base conflict preserves the Diff and note, marks the draft
  `stale`, and never offers a “publish anyway” action.

## Verification

```powershell
cd alt-cunningham/ldt-mvp-desktop
npm test
npm run lint
npm run typecheck
npm run build
```

The component suite includes controlled-delay and error responses for loading,
hung reads, retry recovery, retry exhaustion, cancellation, empty data, 403,
404, stale refresh, late old-scope failures, stale-base conflict, duplicate
submission, ledger changes, and ambiguous publish/rollback reconciliation.

---
id: ct-i7av
status: closed
deps: []
links: [ct-k93r]
created: 2026-12-04T18:35:03Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Decide whether directory cards should link directly to member statements

Banking cards can link to a named senator’s statement rather than an ordinary witness appearance. The original card, statement source and hearing URL survive, but the witness-only link does not express the member’s role.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/prior/original-hearing-roles.json.gz.

Deferred from this candidate. The witness reference retains its existing meaning. Exposing a typed statement reference needs a separate schema and consumer decision.

## Acceptance Criteria

If a separate link is approved, preserve the target statement, role and source URL and keep both appearance counts and witness-only links accurate.

## Notes

**2026-12-05T04:50:29Z**

The local archive adds a directory hearing reference's statement_witness_key beside its roster-only witness_key. A statement link requires the same verified person on the exact committee hearing page and a unique canonical member statement. The frozen comparison verified 436 typed references, every prior roster link, and unchanged appearance and hearing counts. Chromium followed a directory card to Mike Crapo's member statement and opened the committee-published source link. Evidence in the main checkout is .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-diagnostic-comparison.json and .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-diagnostic-browser.json. Acceptance covers the local candidate.

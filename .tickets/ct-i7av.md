---
id: ct-i7av
status: open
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

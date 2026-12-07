---
id: ct-anxu
status: closed
deps: []
links: []
created: 2026-12-04T18:34:47Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Retain established organization types when only the displayed spelling changes

State Street and other organizations lost their prior type when a selected display spelling dropped a suffix or used a different apostrophe.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/affiliations/dispositions.json.

Candidate fix in local commit 03b6c5a8. Publication is held for owner approval.

## Acceptance Criteria

Preserve the prior classification only when the public ID and anchor are stable and a current source spelling still supports that category. Test a case without supporting evidence.


## Notes

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/affiliations/dispositions.json. Production publication awaits owner approval.

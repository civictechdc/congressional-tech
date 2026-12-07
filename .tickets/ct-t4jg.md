---
id: ct-t4jg
status: closed
deps: []
links: [ct-solx]
created: 2026-12-04T18:34:46Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Read Senate Banking directory cards from their labeled person fields

The directory parser turned nested hearing titles into witnesses and folded jobs and employers into names. This also created false public people.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/../../witness-crosswalk.json.gz.

Candidate fix in local commit 359eda19 and 8b733c6b. Publication is held for owner approval.

## Acceptance Criteria

Account separately for the 204 hearing titles, 192 linked people and 326 unmatched directory rows. Preserve valid surname-first names and existing public identities.


## Notes

**2026-12-04T19:02:04Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/witness-crosswalk.json.gz, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/rebuilt-banking-cohorts.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/continuity.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/reader-probe.json. Production publication awaits owner approval.

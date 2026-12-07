---
id: ct-solx
status: closed
deps: []
links: [ct-t4jg]
created: 2026-12-04T18:34:46Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Exclude Banking directory listings from hearing appearance counts

Lindsay Gorman had three counted appearances although both directory cards cite the same real Banking hearing. Some cards have no eligible hearing match.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/../verification.json.

Candidate fix in local commit 8538b9e3. Publication is held for owner approval.

## Acceptance Criteria

Her profile counts one appearance at event 335328. Keep all unmatched cards with their original links and source locators.


## Notes

**2026-12-04T19:02:04Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/verification.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/continuity.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/reader-probe.json. Production publication awaits owner approval.

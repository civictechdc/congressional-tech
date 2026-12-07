---
id: ct-66eo
status: closed
deps: []
links: [ct-swm8]
created: 2026-12-04T18:34:46Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Preserve distinct hearings on otherwise identical Banking directory cards

Douglas Holtz-Eakin’s coronavirus and housing-finance hearing referrals were collapsed because the same name and employer appear on both cards.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/all-directory-supersessions.json.

Candidate fix in local commit 03b6c5a8. Publication is held for owner approval.

## Acceptance Criteria

Different hearing URL sets retain distinct cards. Identical copies remain eligible for deduplication. Test a same-person, different-hearing negative control.


## Notes

**2026-12-04T19:02:04Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/all-directory-supersessions.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/continuity.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/dispositions.json. Production publication awaits owner approval.

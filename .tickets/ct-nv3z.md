---
id: ct-nv3z
status: closed
deps: []
links: [ct-c2ur, ct-z69j]
created: 2026-12-04T18:34:47Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Recognize House markup codes when associating committee video with events

The matcher expected the word markup where the House record supplies HMKP. The committee agenda and votes also establish the exceptional HMTG event 103339.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/markup-evidence.json.

Candidate fix in local commit 03b6c5a8. Publication is held for owner approval.

## Acceptance Criteria

Connect only corroborated events and players. Test an unrelated hearing and a wrong player on the same committee page. Account for eventless players individually.


## Notes

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/markup-evidence.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/dispositions.json. Production publication awaits owner approval.

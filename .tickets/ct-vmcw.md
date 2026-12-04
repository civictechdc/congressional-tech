---
id: ct-vmcw
status: closed
deps: []
links: [ct-c2ur]
created: 2026-12-04T18:42:00Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Keep same-day markup video from contradicting a different hearing print

The Coast Guard print CHRG-114hhrg94182 identifies hearing 103270. The recording on markup 103339 caused the candidate to flag its no-video determination as conflicting through a weaker jacket association.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/markup-evidence.json.

Reproduced on local commit 03b6c5a8 and repaired in c345f319. Publication awaits owner approval.

## Acceptance Criteria

Prefer the source-supported print event and verify CHRG-114hhrg94182 remains consistent with event 103270 while the actual markup still links to 103339. Compare all changed recording statuses.


## Notes

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/markup-evidence.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/package-status.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/dispositions.json. Production publication awaits owner approval.

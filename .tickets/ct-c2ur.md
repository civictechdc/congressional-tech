---
id: ct-c2ur
status: closed
deps: []
links: [ct-nv3z, ct-3ohh, ct-vmcw]
created: 2026-12-04T18:40:44Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Restrict newly inferred House markup video matches to source-confirmed proceedings

Replaying House markup event codes across the full calendar created 683 additional committee-page matches over the preceding candidate. The wider source check could not support all of them.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/recording-review/final-matches.json.

Reproduced on local commit 03b6c5a8 and repaired in c345f319. Publication awaits owner approval.

## Acceptance Criteria

Check the full added, removed and changed match population, including event 102813 and every affected live recording. Preserve independently confirmed links and distinguish unrelated or unresolved broadcasts.


## Notes

**2026-12-04T18:41:04Z**

The release check reproduced this issue. Original failing evidence is preserved under /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/recording-review/final-matches.json. Repair and verification are in progress.

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/recording-review/final-matches.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/freeze-ready.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/dispositions.json. Production publication awaits owner approval.

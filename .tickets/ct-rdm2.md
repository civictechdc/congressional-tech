---
id: ct-rdm2
status: closed
deps: []
links: []
created: 2026-12-04T18:34:46Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Correct House document titles when committee labels misidentify the saved file

The committee labels for House reports 114-527 Part 1 and 114-548 give other report numbers. A markup memo is labeled a hearing. Generic link text also conceals identifiable statements.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/independent/review.md.

Candidate fix in local commit 03b6c5a8. Publication is held for owner approval.

## Acceptance Criteria

Match all 194 new titles to retained anchors and originals. Check list, detail and public-reader titles, including all 46 Members’ Day statements.


## Notes

**2026-12-04T19:02:04Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/independent/review.md, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/rebuilt-titles.json.gz, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/reader-probe.json. Production publication awaits owner approval.

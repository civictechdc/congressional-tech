---
id: ct-iz0r
status: closed
deps: []
links: []
created: 2026-12-04T18:34:47Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Exclude Congress.gov event landing pages from recording counts

Event 338917 advertised two players alongside the Congress.gov event page and received a recording count of three.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/coverage-impact.json.

Candidate fix in local commit 03b6c5a8. Publication is held for owner approval.

## Acceptance Criteria

Keep the raw event-page observation. Count the two advertised players, retain genuine unkeyed playback URLs, and verify coverage changes across the archive.


## Notes

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/coverage-impact.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/reader-probe.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/dispositions.json. Production publication awaits owner approval.

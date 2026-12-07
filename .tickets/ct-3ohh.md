---
id: ct-3ohh
status: closed
deps: []
links: [ct-c2ur]
created: 2026-12-04T18:42:00Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Keep the Financial Services organizational meeting excerpt attached to event 102813

The frozen committee page embeds Maxine Waters’ opening statement for the January 13 organizational meeting. Candidate 1a9dabe88e0d dropped this previously valid excerpt from event 102813.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/recording-review/removed-matches.json.

Reproduced on local commit 03b6c5a8 and repaired in c345f319. Publication awaits owner approval.

## Acceptance Criteria

Preserve its event and player identity and its excerpt scope. Check the same original URL and the complete population of removed live match IDs.


## Notes

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/recording-review/removed-matches.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/removed-original.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/dispositions.json. Production publication awaits owner approval.

---
id: ct-k93r
status: closed
deps: []
links: [ct-utku, ct-i7av, ct-3qyj]
created: 2026-12-04T18:34:47Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Classify Banking majority and minority statements as member statements

The original nominations page lists Tim Johnson under Majority Statements. The archive treated him as an ordinary witness alongside the nominees.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/statement-replay/raw-check.json.

Candidate fix in local commit 03b6c5a8. Publication is held for owner approval.

## Acceptance Criteria

Preserve statement document links, source locators and existing member URLs. A statement-only profile counts zero appearances and hearings. The actual witnesses on the same page remain witnesses.


## Notes

**2026-12-04T19:02:04Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/statement-replay/raw-check.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/final/reader.json. Production publication awaits owner approval.

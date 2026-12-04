---
id: ct-utku
status: closed
deps: []
links: [ct-k93r, ct-f0m8]
created: 2026-12-04T18:40:44Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Preserve the public person links for the Banking statements by Akaka and DeMint

Five Daniel K. Akaka statement rows and one Jim DeMint row lost their person link in candidate 1a9dabe88e0d after statement-role correction.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/identity-review/final/statement-profile-migrations.json.

Reproduced on local commit 03b6c5a8 and repaired in a030ca5e. Publication awaits owner approval.

## Acceptance Criteria

Trace each named statement and dated term, preserve the old public lookup and verify zero ordinary appearances are counted for a statement.


## Notes

**2026-12-04T18:41:03Z**

The release check reproduced this issue. Original failing evidence is preserved under /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/identity-review/final/statement-profile-migrations.json. Repair and verification are in progress.

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/identity-review/final/statement-profile-migrations.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/final/statement-profile-migrations.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/final/reader.json. Production publication awaits owner approval.

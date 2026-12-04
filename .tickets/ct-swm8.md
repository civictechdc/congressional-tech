---
id: ct-swm8
status: closed
deps: []
links: [ct-66eo, ct-lgnj]
created: 2026-12-04T18:40:44Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Keep existing Banking person links attached to the same corrected directory card

Candidate 1a9dabe88e0d retained all 506 public witness links, but 191 old public person links resolved to a different profile than the one on their original card after formerly collapsed hearings became separately addressable.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/identity-review/final/live-link-summary.json.

Reproduced on local commit 03b6c5a8 and repaired in a030ca5e. Publication awaits owner approval.

## Acceptance Criteria

Check all 506 old person URLs against their original source-located card. Preserve separately displayed hearings, and require positive evidence for grouping identities.


## Notes

**2026-12-04T18:41:02Z**

The release check reproduced this issue. Original failing evidence is preserved under /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/identity-review/final/live-link-summary.json. Repair and verification are in progress.

**2026-12-04T19:02:05Z**

Verified in local candidate 5ec68ee6a57d116ee1ee1e493d52cbef42478b2763e7e4d4544d0ef363b3a372 from code c345f3199e23712d1b610c4fad055b32217b4f25 against live release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. Candidate verification: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/attempt-1a9dabe88e0d/identity-review/final/live-link-summary.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/continuity-decisions-proof.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/final/live-link-summary.json. Production publication awaits owner approval.

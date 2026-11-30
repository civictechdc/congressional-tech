---
id: ct-5obc
status: closed
deps: []
links: []
created: 2026-11-30T17:39:21Z
type: bug
priority: 1
assignee: mikewolfd
tags: [archive, meeting-release]
---
# Repair House filename matching for witness documents

Changes to person-name handling removed 498 previously unique filename matches. Keep publisher filename conventions separate from person identity rules.

Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-275-integration-review-20261130/current-main.leaJvtAA/production/final/publication-46466407647/rca/ROOT-CAUSE.md

## Acceptance Criteria

Account for all 498 prior links by document key. Verify the Høeg biography title and saved PDF hash. Exercise accents, leading initials, collisions and stronger direct evidence. Compare the 43 first-time links, 271 changed nonempty witness lists and previously unchanged documents. Document every unexpected change.


## Notes

**2026-11-30T17:55:26Z**

Ranked filename fallback restored all 501 previous witness lists in the bounded native replay. All 43 first-time links and 271 nonempty changes are retained. 138 focused tests passed. The approved-snapshot full release comparison is running.

**2026-11-30T18:34:36Z**

Release 84032d7c rebuilt successfully from the 42,295-row snapshot and private hash-verified inputs. All 322 counters passed. Independent document and print readbacks verified the expected source rows and saved bytes on the exact release.

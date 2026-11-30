---
id: ct-5obc
status: in_progress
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


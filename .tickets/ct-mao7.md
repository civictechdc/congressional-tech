---
id: ct-mao7
status: in_progress
deps: [ct-5obc, ct-6l9j, ct-jk3h, ct-ywzw]
links: []
created: 2026-11-30T17:39:21Z
type: task
priority: 1
assignee: mikewolfd
tags: [archive, meeting-release]
---
# Qualify the rebuilt meeting archive and review release differences

Rebuild from the validated repair revision and approved 42,295-row snapshot. Use the stopped candidate as comparison evidence.

Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-275-integration-review-20261130/current-main.leaJvtAA/production/final/publication-46466407647/evidence/congressional-tech/congressional-tech/output/archive-publish/candidate-9e401fdcb0ef4fbf9c49937928f7bb53/release-gate-summary.md

## Acceptance Criteria

Record the exact revision and public and rebuilt release hashes. Run the six model suites and release gate. Reconcile the original 78 change groups across 17 files with the new comparison, review every remaining or new group, and verify document downloads. Obtain review of the cause record for the exact release pair.


## Notes

**2026-11-30T17:47:04Z**

The local gate reproduced all 78 groups, their counts and the exact hosted link verdict on the stopped release pair. Read-only production checks found the archive, body text, search and hosted MCP serving efd7973e200f. Thirteen removed print associations are under source review in ct-ywzw.

**2026-11-30T18:34:36Z**

Release 84032d7c passed custody, all six suites and all 322 counters. Comparison reconciled 78 prior groups to 76, with no broken or demoted live download links. Source review covers all 173 retired person URLs, the 13 print-pair decisions, 34 restored duplicate appearances and all 320,935 document keys. Bounded-window full-output parity and branch validation remain in progress.

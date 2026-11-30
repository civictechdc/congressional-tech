---
id: ct-mao7
status: closed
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

**2026-11-30T19:05:39Z**

All six PR regression partitions passed on 37563519. Main advanced through #279 to 9234342596dd3c4988819e30f7800629cdc76a64. Local 5044483af2a23caf4bca8d45dfa7160e2ae52060 combines both changes. Qualify that model with the current provenance inventory, the predecessor ledger and the reviewed 42,295 meeting rows. The retained 84032d7c proof applies to the prior tree. The historical hearing publisher is preparing a separate archive against the same staged controls.

**2026-11-30T19:48:47Z**

Qualified release 60e9781ee0b7b2df09a269e55311e2657696f82f129c57dd8d5edfa9e91aced7 against public efd7973e200f05a15c5f9d732d343a3b2bab1ac88915d15b7053cba096d8943c. Source 6466ec6646b9ab273c8101bf85d70e668e2fae3a, tree fee3b1c33cfa23be26cbafbf0c6f1b4818c889ad. All 322 counters and 38 artifact hashes passed. Two reviewers verified 80 exact cause groups with zero broken, changed or demoted links. All eight recovery folds preserve old addresses and the saved bytes. The 501 witness lists, three coauthors and all 154,841 previous affiliation rows are preserved. Candidate hearing 118995 lists 20 references; the bill PDF downloaded and matched all 82,726 bytes. Evidence commit 57a7ac4c9098fc5976fad75d274d144ee537681c. Release still depends on integrated main and hosted/public verification.

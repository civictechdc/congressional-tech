---
id: ct-ve53
status: in_progress
deps: [ct-mao7]
links: []
created: 2026-11-30T17:39:21Z
type: task
priority: 1
assignee: mikewolfd
tags: [archive, meeting-release]
---
# Publish the qualified meeting archive and verify the public hearing

Run the standard publisher after qualification and main validation. Verify the public result for a reader at House hearing 118995.

Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-275-integration-review-20261130/current-main.leaJvtAA/production/final/publication-46466407647/evidence/congressional-tech/congressional-tech/output/archive-publish/candidate-9e401fdcb0ef4fbf9c49937928f7bb53/release-gate-summary.md

## Acceptance Criteria

Record the publisher run and read back the public manifest hash. Verify body-text and search publication, then open hearing 118995, confirm the unlinked amendment appears and open the linked bill text. Record public URLs and results.


## Notes

**2026-11-30T19:05:39Z**

The historical hearing publisher and hosted meeting publisher share the archive, body-text and search controls. Order these releases, verify the actual predecessor and both staged controls before dispatch, then check all four public consumers and exercise the hearing 118995 browser test.

**2026-11-30T19:24:08Z**

Mike and the SpicyEngine owner agreed to one combined release. The hearing-only stage stopped before writing either shared control. Congressional Tech owns archive and body text. SpicyEngine owns the matching generation, passages, original search and nine historical citations. Both archive and body text still selected efd7973e at 19:22 UTC with the stage keys absent. Final acceptance includes the hosted MCP and the hearing 118995 bill click.

**2026-11-30T19:48:48Z**

Exact qualified candidate is 60e9781ee0b7b2df09a269e55311e2657696f82f129c57dd8d5edfa9e91aced7. The search owner received the verified preparation pin and prepared 320,663 records. Current public archive is still efd7973e. Wait for PR #280 and the exact cause-only record to land, verify selected main, coordinate the hosted archive/body-text stage with the search owner, and complete live readbacks.

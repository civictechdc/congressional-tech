---
id: ct-qvie
status: open
deps: []
links: []
created: 2026-11-30T18:09:25Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive, model]
---
# Require print agreement for inferred transcript links

The pinned native engine at 71897403 admits inferred transcript proposals when the outer join finds no print agreement. The same fixture supplies wrong-date, wrong-title and wrong-roster proposals. The agreement step refuses them, while the transcript step admits them. Downstream print selection still vets packages with GovInfo metadata. A separate local repair replaces the join-key presence predicate with the non-key basis field. Evidence and exact commit: .cache/archive-release/ct-275-integration-review-20261130/current-main.leaJvtAA/production/final/repair-qualification/PRINT-PREDICATE-FOLLOWUP.md.

## Acceptance Criteria

Compare both predicate variants on the same pinned inputs. Account for changed internal proposals and exported meeting, document and witness relationships. Confirm changed public associations against their sources. Preserve independently supported jacket links, duplicate handling, joint-hearing controls and multi-date print limits. Review and qualify the separate predicate change before release.


## Notes

**2026-11-30T18:16:40Z**

Pinned native fixtures prove the pre-existing predicate fault at 71897403. Repaired roster plus restored 105539 produced exactly 11 reviewed new print pairs and zero removed pairs against the held candidate, with zero out-of-scope GovInfo witness event changes. The separate full-predicate comparison stopped before results. Its input-custody helper hard-linked the same local inodes as the concurrent release job and changed their custody timestamps. Repeat from independent byte copies of all pinned inputs. The watchdog confirmed the diagnostic process group is empty. The inactive diagnostic staging hard links were left untouched while the release team copies its pins. See PRINT-PREDICATE-FOLLOWUP.md and print-fixture-control.json under repair-qualification.

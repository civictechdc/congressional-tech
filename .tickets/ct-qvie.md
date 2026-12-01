---
id: ct-qvie
status: closed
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

**2026-12-01T02:56:04Z**

Qualified and merged in #283 at b6e9103b267ba626665de1d182211bba0f09e4e3. The old-engine full archive eliminated 11 inferred proposals without print agreement (16,966 to 16,955); all 10,064 vetted package links survived. Three exact GovInfo proceedings preserve witness evidence on events 100045, 100053 and 100054. Only the coverage row for Members’ Day 114497 changes against the published 60e9781e archive. Every other public row matches. All 174 focused native tests and main validation passed. Source pages and exact case review: https://github.com/civictechdc/congressional-tech/pull/283 . Full qualification at .cache/archive-release/ct-qvie-transcript-proof-20261130/QUALIFICATION.md. Main checks: https://github.com/civictechdc/congressional-tech/actions/runs/46559925784 The release gate accepted all 27 comparison groups for the frozen public-to-candidate pair 60e9781e to a9dac55f, without a link waiver. Source evidence is retained in model/jobs/release-causes/evidence.

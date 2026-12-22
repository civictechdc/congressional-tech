---
id: hpc-rc2x
status: open
deps: []
links: []
created: 2026-12-22T04:46:53Z
type: task
priority: 2
assignee: mikewolfd
tags: [gpo-mods, document-metadata]
---
# Extract congCommittee authorityId in gpo_mods for CRPT committee_keys

Restores committee_keys on 281 GovInfo committee reports (CRPT-*) so users can filter reports by committee in Congress Explorer. PR #381 restricted package_mods_facts to CHRG- packages (because CRPT- MODS XML uses <congCommittee authorityId> rather than <mods:extension> hearing committee tags), and the post-cutover hardening PR restored CRPT- chambers via package_id regex.

## Acceptance Criteria

Extract <congCommittee authorityId> into gpo_mods readings (or a scoped CRPT projection) with semantic version bump/backfill, populate committee_keys on CRPT- documents without re-introducing non-CHRG title/date regressions, and verify via unit tests and Gate-1 review.


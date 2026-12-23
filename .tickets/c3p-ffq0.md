---
id: c3p-ffq0
status: closed
deps: []
links: []
created: 2026-12-05T12:55:54Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, ci]
---
# Restore scheduled archive publication after the person and witness key checks refused the nightly run

The December 5 scheduled archive workflow stopped at relationship_invariants.lost_person_keys and relationship_invariants.lost_witness_keys while building from validated main f623d36a. The live predecessor was 158b06ef941b. The separately reviewed 30c1526a9692 build preserved existing person and witness keys. Determine which inputs and producer code the scheduled run selected before changing the publisher. Evidence: https://github.com/civictechdc/congressional-tech/actions/runs/47475827604.

## Acceptance Criteria

Identify the missing keys and why the scheduled inputs or model lose them. Verify the repaired scheduled path against the then-live release, preserve stable keys and links, and record a normal passing workflow or its specific remaining refusal.

## Notes

**2026-12-21T14:28:26Z**

Probe verification on unmerged branch ct-lean/integrated-architecture (code HEAD 70cf8dae): root cause of the Dec 19-21 76,175 silent witness-key drop was _record_producer.py _routed() excluding retained-file House XML and ZIP-member MODS bodies (complete IS NOT TRUE) while both candidate and expected queries shared _routed(), masking the loss. Fixed via unified container qualification (ee95d2fd, 32367603), independent prior_source_coverage.py preflight over selected_appearance_records_raw (640427f6), and explicit semantic SOURCE_PARSER_VERSIONS (mods:v5, a681f570). Verified offline (6 shards, 15,626 passed at 37dc7b68 + targeted 14 GiB reruns green: 610 passed at cb97f24a, 363 passed at 7232984a, 19 passed at 70cf8dae), storage-loopback (45 passed), Explorer site tests (288 passed), and Neon APPROVE (70cf8dae). Keep open until Wave 3 live cutover and a passing scheduled workflow run confirm live witness and person keys are preserved.

**2026-12-22T00:56:38Z**

PRs #379–#381 reached main at ce5238d7. The first post-backfill run stopped on two witnesses from CHRG-119hhrg64533. The retained XML and its separate GovInfo receipt shared the same digest. The next run (50864256593) refused lost keys and a reviewed-source conflict. Replaying its inputs found 16 missing witness keys, 33 earlier redirects and 11 missing person keys. Identical ordered rosters on five refreshed sources now carry only unique locators. The model also preserves the reviewed Kevin Fay identity and withholds changed assignments on held profiles.

The reviewed release c190b3e667fd preserves all prior witness and person keys including redirects. The production comparison from 50926907145 and the replay match on all 38 file hashes. No existing download changed its destination. See model/jobs/release-causes/evidence/8170b55d4716-c190b3e667fd.json at 94a3bd5c. The scheduled workflow still needs to pass unattended. Inspect with `gh run list -R civictechdc/congressional-tech -w archive-jobs.yml --event workflow_run -L 3` and verify the selected release, identity checks and links before closing.

Non-blocking follow-up for wi-bymr. In model/sql/witness-people.sql, superseded_inherited copies assignments before the held profile filter. Apply the hold to the canonical assignment before inheritance and keep the secondary check. Add a regression in test_person_identity.py where that person is still valid on another witness. No row among 185,518 staged witnesses pointed to any of the eight held witnesses as its successor. All eight holds remain in effect.

**2026-12-22T03:34:11Z**

The production publish passed in 50934211745 attempt 2. The approved comparison and all 38 published file digests match the release with zero lost witness or person keys. Confirmed the live archive, Explorer and hosted MCP on c190b3e667fd before and after reactivating nightlies. Scheduled capture 50963455554 started. Confirm its unattended publication before closing. Inspect with `gh run list -R civictechdc/congressional-tech -w archive-jobs.yml --event workflow_run -L 3`. See wi-aihl for the prepared Explorer build and promotion.

**2026-12-22T04:46:33Z**

Landed the witness-people.sql pre-inheritance hold guard (held_profiles applied to canonical_kept before superseded_inherited) plus regression test in test_person_identity.py. Also diagnosed unattended scheduled publish 50967039646 (0 lost witness/person keys, 9.62 GiB peak RSS; refused at Gate 1 due to batched-receipt record counting in data_only_night.py — fixed here — and 1 removed committee_page recording match on event 338900 from a duplicate Senate Banking WordPress alias URL). Keep open until an unattended scheduled workflow clears green.

**2026-12-22T18:00:00Z**

Promoted post-hardening baseline 008428d4271f live in run 51112537873 (PR #384 + PR #386 + cause-record PR #387) with 0 lost witness, person, or organization keys, link_rule.ok=true, and event 338900 cleanly preserved. Hosted MCP /ready and live manifest.json both serve 008428d4271f. Keeping open only to verify tonight's 2026-12-23 03:23 UTC unattended scheduled capture-archive.yml -> archive-jobs.yml (workflow_run) clears Gate 1 automatically via data_only_night.py before closing.

**2026-12-23T06:25:00Z**

Unattended scheduled publish 51241405747 (workflow_run on 356b57ca) cleared Gate 1 automatically via data_only_night.py (58 groups, 2,068 new receipt records, reasons=[], link_rule.ok=true, 0 lost witness/person/org keys) and promoted 830eb51d5abc0aea61a0aa0b5726e245c28d653abc5336765b1d2468a8a2543d live. Verified live manifest.json, derived/body_text/current.json, and hosted MCP /ready all serve 830eb51d5abc. Closing c3p-ffq0.

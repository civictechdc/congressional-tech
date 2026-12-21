---
id: c3p-ffq0
status: open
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

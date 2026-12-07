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

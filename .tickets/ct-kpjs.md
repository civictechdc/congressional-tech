---
id: ct-kpjs
status: closed
deps: []
links: [ct-901n]
created: 2026-11-30T11:09:03Z
type: chore
priority: 2
assignee: mikewolfd
---
# Qualify CT tests for the DataFusion 56 engine

docspec-rs PR Formspec-Labs/docspec-rs#2 moves the engine to DataFusion 56. Its CT qualification failed 6 tests: a fixture that wrote duplicate Parquet columns (56 refuses them), plan-shape scores that changed under 56's optimizer, and the 8192-row comparison memory bound.

## Acceptance Criteria

The three test files pass on both the pinned DataFusion 55 engine and the DataFusion 56 build; the memory bound rises only with recorded before/after measurements.


## Notes

**2026-11-30T15:32:59Z**

Merged as bffb3904 (#276, squash) on 2026-11-30. CI on #276: all 12 checks pass. docspec-rs qualification against this branch, then against CT main after merge: all 6 production-offline shards pass (docspec-rs runs 46410893081, 46350628581 re-run). Engine merged as docspec-rs 2ea8f2de; moving CT's pin is a separate ticket.

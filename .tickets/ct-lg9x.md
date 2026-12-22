---
id: ct-lg9x
status: closed
deps: []
links: [ct-ms40]
created: 2026-12-22T22:35:00Z
type: task
priority: 3
assignee: mikewolfd
tags: [archive-model, release-gate, profile, etl]
---
# Decouple model ledger_inputs from release_gate.py so gate policy edits do not invalidate profile.file_hashes

`ImportClosure.reachable()` (`packages/congress_api/src/congress_api/lake/versions.py`) records stopped files in `seen` before halting transitive traversal. Because `archive_model.py` imported `ledger_inputs` directly from `release_gate.py`, listing `release_gate.py` in `archive_model_profile._MODEL_NON_MODEL_PY` stopped transitive imports but still hashed `release_gate.py` into `profile.file_hashes`. As a result, every Gate 1/2 policy edit (such as widening `TICKET` in `ct-ms40`) mutated `profile_sha256` and halted unattended `data_only_night.py` runs until a manual reconciliation publish.

## Target Seams
- `packages/viewer_publication/src/viewer_publication/archive_ledger_inputs.py`
- `packages/viewer_publication/src/viewer_publication/release_gate.py`
- `packages/viewer_publication/src/viewer_publication/archive_model.py`
- `packages/viewer_publication/tests/test_phase1_model_profile.py`

## Resolution
- 2026-12-22: Extracted `ledger_inputs()` and its 7 PyArrow schemas (`PRIOR_LINKS`, `PRIOR_SOURCES`, `RETIRED`, `PRIOR_WITNESSES`, `BASE_WITNESS_KEY_MAP`, `PRIOR_PEOPLE`, `BASE_PERSON_ALIASES`) into `packages/viewer_publication/src/viewer_publication/archive_ledger_inputs.py`, re-exported all 8 symbols from `release_gate.py` for full backward compatibility, and pointed `archive_model.py` at `viewer_publication.archive_ledger_inputs`.
- Updated `test_phase1_model_profile.py` to assert `archive_ledger_inputs.py` is hashed while `release_gate.py` is absent from `_definition_hashes`, and added a regression test confirming edits to `release_gate.py` leave `profile_sha256` unchanged while edits to `archive_ledger_inputs.py` move it.
- Bundled with `ct-ms40` (PR #392) so `profile.file_hashes` moves once cleanly before an immediate publish reconciliation stamps the updated profile onto the live release.

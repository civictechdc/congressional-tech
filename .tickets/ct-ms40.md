---
id: ct-ms40
status: open
deps: []
links: []
created: 2026-12-22T18:25:00Z
type: bug
priority: 3
assignee: mikewolfd
tags: [release-gate, cause-record, hygiene]
---
# Allow all valid .tickets/<id>.md prefixes in release_gate.py TICKET validation

`packages/viewer_publication/src/viewer_publication/release_gate.py:38` restricts `TICKET` to `re.compile('(ct|cef|ss)-[a-z0-9]{4}')`, rejecting 89 of 809 real `.tickets/` files (including open worktree-prefixed tickets such as `wi-aihl`, `c3p-ffq0`, `c3p-df62`, `hpc-rc2x`, and `wi-bymr`) before checking tracked file existence. This forces `cause_record draft` to omit ticket references on explained groups and hard-blocks `--correction` flows when the owning ticket uses a non-`ct|cef|ss` prefix.

## Target Seams
- `packages/viewer_publication/src/viewer_publication/release_gate.py` (`TICKET` regex and `_tickets()`)
- `packages/viewer_publication/tests/test_release_gate.py` and `packages/viewer_publication/tests/test_cause_record.py`
- `model/jobs/declared-changes.json` (opportunistically prune expired `wi-aihl-mods-v5-cutover` entry back to `{"version": 1, "changes": []}`)

## Acceptance Criteria
- Widen `TICKET` to `re.compile('[a-z][a-z0-9]{1,11}-[a-z0-9]{4}')` while keeping the strict tracked `.tickets/{t}.md` existence check unchanged.
- Add regression tests verifying valid non-`ct|cef|ss` tracked tickets (e.g., `wi-aihl`, `hpc-q8aj`) pass while missing/malformed ticket IDs still fail closed.
- Reset expired `model/jobs/declared-changes.json` cleanly and verify `cause-record-changes.py --verify` and `test_release_gate.py` pass.

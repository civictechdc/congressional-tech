---
id: ct-w0v2
status: in_progress
deps: []
links: [ct-l8qt]
created: 2026-11-30T17:19:14Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive, recovery]
---
# Group explicitly accepted recovery aliases during archive publication

Carry accepted alias evidence into document grouping when the selected recovered URL, byte count and digest agree and identify one unambiguous document. Preserve exact original URL keys and source receipts.

Evidence: /Users/mikewolfd/Work/spicy-stack/output/spicyengine-hearing-duplicates-20261130/RCA.md

## Acceptance Criteria

Exercise the grouping rule without a manual duplicate review in the fixture. The Veterans Affairs HL/hl pair yields one document reachable from both keys. The krish.pdf case variants with different body hashes remain separate. Ambiguous matches stay separate, and a rerun preserves keys and membership.


## Notes

**2026-11-30T17:29:23Z**

Implemented an archive model rule for active, explicitly accepted URL variants. It groups recovery-only records through one evidenced matching recovery URL, byte count, and SHA-256. The bounded native build without a manual duplicate review retained all nine link keys, both Veterans Affairs recoveries and their receipt locations, and separate rows for the GovInfo PDF and the two different-body Krish variants. Both scoped reruns produced identical Parquet digests. Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-l8qt-20261130/ct-w0v2-evidence.json. Integration and publication approval remain pending.

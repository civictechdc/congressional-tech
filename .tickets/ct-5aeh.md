---
id: ct-5aeh
status: closed
deps: []
links: []
created: 2026-12-04T21:12:21Z
type: task
priority: 2
assignee: mikewolfd
tags: [civic-evidence, source-followup]
---
# Route historical and partitioned nomination questions to the published owner

Congressional Tech currently exposes 1,365 referenced PNs from Congresses 118 and 119. SpicyGov exposes 27,714 distinct IDs from Congresses 108–119. Both are named nominations in DDK. Users can mistake an absent local record for a missing nomination. Existing ct-j49p and cat2-pkk1 preserved committee activity and part IDs.

Publisher sources: https://github.com/LibraryOfCongress/api.congress.gov/blob/main/Documentation/NominationEndpoint.md

Audit: /Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/evidence/congress-followup-sources.md

## Acceptance Criteria

Start without a PN key from one local nomination and a nonlocal historical name. Return the owning published search/lookup route, disclose the period and inclusion rule, and reopen the nomination or both relevant parts. Use 119-PN1011, 114-PN230-1 and -2, and an unresolved name. Keep successive source revisions and different PN parts distinguishable. The DDK owner can reuse the coverage guidance.

Check both ordinary-name and partitioned-PN lookups. Resolve a historical name through the existing SpicyGov series when the local referenced subset lacks the nomination, and return an owner-specific citation. [Audit evidence](/Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/evidence/congress-ticket-reconciliation.md)

## Notes

**2026-12-07T04:40:00Z**

Shipped scope disclosure, compact PN normalization (`119-PN1011` -> `119-pn-1011`, `114-PN230-1` -> `114-pn-230-1`), and cross-catalog SpicyGov routing across Congress Explorer MCP (`models.py`, `reader.py`, `prompt_contract.py`, `skills/explore-congress/SKILL.md`) and DDK sidecar (`archive_ddk_sidecar.py`):
- `get_dataset_info(table='nominations')`, `search_entities(table='nominations')`, and absent `get_entity(table='nominations')` responses explicitly disclose Congressional Tech's referenced-only inclusion rule (observed Congresses 118–119) and route historical/unreferenced/partitioned PN queries to SpicyGov `nominations` (`catalog='spicygov'`, `dataset='nominations'`, Congresses 108–119, keyed by `(congress, citation, update_date, source_revision_sha256)`).
- Sidecar `nominations` ODCS contract carries the same scope & SpicyGov routing guidance for DDK catalog browsing.


---
id: ct-5kse
status: open
deps: []
links: []
created: 2026-12-05T05:05:53Z
type: bug
priority: 3
assignee: mikewolfd
tags: [explorer-mcp, performance]
---
# Return documents for a person within the Congress Explorer query deadline

Congress Explorer person lookup for Christopher Dodd (D000388) returns the person record, but get_entity with table=people and section=documents times out even at limit=1. This reproduced through the normal local stdio MCP entry on the prior published release 158b06ef and candidate 90c0105a. The metadata-only control returned in under 0.3 s while the documents route reached the existing 10-second deadline. Discovery and attribution were checked separately under ct-reul.

## Acceptance Criteria

Reproduce D000388 through the CLI on a pinned real release and measure the underlying person-document lookup. Return a first page within the existing query deadline, preserve the complete published association set and cursor paging, and verify a person with zero document relationships.


## Notes

**2026-12-05T05:06:08Z**

Bounded December 5 local reproduction used a fresh normal stdio MCP session for each limit. On published release 158b06ef, direct person-field reads took 0.251–0.262 seconds and documents at limits 1 and 100 both reached the configured 10-second deadline. On candidate 90c0105a, the same control took 0.271–0.280 seconds, and both document requests reached the same 10-second deadline. The candidate attribution check independently verified the person relationship using point reads of the actual document, witness and person identifiers. Existing ct-5nc4 concerns cold startup on other routes. This reproduction follows a successful ordinary person record read and holds at limit 1. Measure the reverse query stages before changing the implementation.

[Published-release measurements](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/ct-reul-person-route-prior-release.jsonl) · [Candidate measurements](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/ct-reul-person-route-probe.jsonl)

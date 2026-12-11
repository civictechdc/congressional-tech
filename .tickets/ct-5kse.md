---
id: ct-5kse
status: closed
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

**2026-12-11T21:43:45Z**

Resolved witness keys once per person lookup and verified the hosted path on archive `878968e32f5cbfe60876143f5b6327a597f52d043ba7f68b44097a80d47fb466`. Christopher Dodd returned 48 documents across five pages in 1.552–1.940 seconds per warm page, William Browder returned five across two in 0.703 and 0.773 seconds, and Mario Vargas returned zero in 0.482 seconds. The cold Dodd request returned the expected first page and cursor in 38.499 seconds including container startup. Every result matched the independently read archive, and document references reopened. The release has no associations that depend exclusively on reverse lookup, so the regression fixture separately confirms reverse-only paging, superseded witnesses, and cursor validation when both key sources are empty.

Cloudflare deployed Worker version `d961b19c-ad18-4e5b-8c81-47b03198fee2` with reader image `sha256:5e0291086de47d1e2e044d05a8944ada4337562bbed76e52d5ae980ed26c35d4`. The image applies the fix to the verified deployed application inputs and the 20 tool definitions match the previous deployment.

[Reader fix](https://github.com/civictechdc/congressional-tech/pull/342) · [Edge-case regression](https://github.com/civictechdc/congressional-tech/pull/344) · [Hosted source](https://github.com/civictechdc/congressional-tech/commit/a13a37b913f709cdc984a3e1423efc289a138116) · [Local verification receipts](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/person-doc-lookup-20261211/REPORT.md)

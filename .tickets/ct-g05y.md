---
id: ct-g05y
status: open
deps: []
links: []
created: 2026-12-04T19:31:46Z
type: bug
priority: 3
assignee: mikewolfd
---
# Investigate intermittent unavailable response from hosted archive search

On December 4, 2026, Congress Explorer 0.6.7 served release 679a31123e4d. The published search_docs call for Pallone "12 months" "continuous eligibility" children, limit 8, returned “Archive search is unavailable. Retry shortly.” Concurrent searches succeeded and an identical retry succeeded. docs_health reported a ready index. See whether the transient failure came from the gateway, search upstream, or request concurrency before making a change. Deferred because the public research route recovered. Verify repeated calls and inspect the underlying error if reproduced.


## Acceptance Criteria

Replay the unchanged Cape Cod and postal search controls against a named release, recording failures and successful retries separately. Route a repeatable document-open failure to ct-s9jm. [Audit evidence](/Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/evidence/rail-and-bridge.md)

## Notes

**2026-12-04T20:21:08Z**

December 4 bidirectional audit: a Cape Cod search_docs request again returned Archive search is unavailable; its identical retry succeeded. A separate postal query also recovered on retry. Treat separately from the reproducible get_document read errors tracked under ct-s9jm.

**2026-12-05T04:29:20Z**

December 4 evening replay (December 5 UTC). Hosted Congress Explorer 0.6.7 and SpicyEngine both served release `158b06ef941b705e75fe97444e51ac0c3ec763f9b92589c5e73f64c6a4263f85`. The earlier audit used `679a31123e4d`. All 24 first attempts passed in six alternating serial and four-request-concurrent rounds of the original Cape Cod grant-amount and postal subject refinements, the natural Cape Cod question, and the Pallone query. No identical retry was needed. Health reported ready before and after. The same strings can hit warm search caches, so this replay establishes current behavior under the sampled requests.

The historical Cape Cod and postal refinement failures are separately retained from their successful retries. The generic tool response originates from the Explorer container's SpicyEngine HTTP client, which groups upstream HTTP errors, timeouts, and invalid response bodies. The Worker gateway uses a different HTTP 503 response. The December 4 historical Workers Observability API requests for the two narrow windows returned HTTP 403 with the available account access. The audit stored response bodies without the request headers needed to correlate those attempts. Cause remains unresolved. At the next occurrence, keep the failing response, UTC time, HTTP status, Cloudflare Ray ID, release and configuration version, then compare an unchanged retry and the direct SpicyEngine request. Correlate the original time with Explorer container logs and the SpicyEngine service journal to distinguish an upstream status, transport failure, or timeout. The repeatable Georgia document-open failure stays under ct-s9jm.

[Raw replay receipts](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/live-raw.jsonl) · [Historical audit](/Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/evidence/rail-and-bridge.md)

---
id: ct-g05y
status: closed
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

**2026-12-05T04:33:48Z**

Production host evidence supersedes the initial unresolved diagnosis. The SpicyEngine journal logs HTTP 503 for POST /v1/search at 20:16:13.558456 and 20:17:50.486645 UTC on December 4, matching the Cape Cod and postal audit response timestamps. Both stack traces terminate at deployed hybrid.py:158, the encoder HTTP client branch for disconnect, bad status line, connection reset, or broken pipe. The query encoder journal has no entries during the two failure windows and records task processing during their successful retry windows. The SpicyEngine search journal records HTTP 200 during both retry windows. The Service and Caddy journals had no corresponding database or reverse-proxy events. The Pallone-window journal contains the same failure path at 19:30:20.438282 UTC, with weaker request identity because the audit did not preserve a matching timestamp for that call.

The HTTP client previously retried by taking another idle socket from the same pool. Two silently closed keep-alive connections reproduced the production error branch locally while a fresh connection could serve the request. SpicyEngine commit `ace52a1948756802b77e6c536f7a8cd612ca77f6` changes that one retry to use a fresh socket with the remaining encoder timeout. An unavailable fresh connection still returns the existing error. Both regression cases failed on the original code and passed with the repair, and the focused hybrid and HTTP suites passed. The historical trace suppresses the specific transport exception, so it establishes the failing client branch while the two-stale-socket mechanism is a locally reproduced cause within that branch.

Hosted acceptance remains pending a SpicyEngine rollout. After rollout, run the same exact Cape Cod and postal searches and an uncached hybrid query. Use the local stale-socket regression for deterministic failure-path verification. If the public failure recurs, correlate the UTC time and Cloudflare Ray ID with the SpicyEngine search journal and encoder request log.

[Search journal](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/spicyengine-journal-summary.jsonl) · [Trace frames](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/spicyengine-journal-frames.jsonl) · [Encoder journal](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/query-encoder-journal-summary.jsonl) · [Failing regression](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/encoder-before.log) · [Passing checks](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/encoder-after.log)

**2026-12-07T03:53:00Z**

Closed after merging `codex/ct-g05y-encoder-reconnect` (`ace52a1` -> merge `95770f4` -> release `ca741a1`) and rolling out to `hotgap-engine` (`/opt/spicyengine/releases/da0c7b5faa22a19c0a11474a3bffbfd97e3a27d8d9d216a42e2e94407f1fa444`). Live post-rollout replay of Cape Cod Sagamore Bridge, Georgia postal letters, Alan Shaw East Palestine, and a fresh uncached 2026 hybrid query all returned HTTP 200 on first attempt.

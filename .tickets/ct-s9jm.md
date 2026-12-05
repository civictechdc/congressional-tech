---
id: ct-s9jm
status: in_progress
deps: []
links: [ct-zksg]
created: 2026-12-04T20:20:30Z
type: bug
priority: 2
assignee: mikewolfd
---
# Return readable text for Georgia USPS letters already available through archive search

The published House hearing on December 10, 2024 lists the Aug 13 Georgia delegation request and Aug 22 USPS reply. search_docs for '"GA Delegation" USPS' returns both and read_section returns first-page text. On the same release, get_document(section='text',page=1,max_chars=2000) repeatedly reported extraction failure or read timeout. Published holdings include both originals. https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=117758 .

## Acceptance Criteria

Reopen both letters from their release-bound keys on the hosted MCP. Return the prepared first page or an actionable, working link to the corresponding passage. Confirm the request and response are distinct. Diagnose the failing read path before considering OCR or reacquisition.

Use the two already retained Georgia originals. Check the first readable page against each distinct archive search result on the same release. Limit the repair to the route that fails. [Audit evidence](/Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/evidence/postal.md)

## Notes

**2026-12-04T20:22:35Z**

December 4 audit: /Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/AUDIT.md. Reproduction and source comparisons in evidence/postal.md.

**2026-12-05T04:29:21Z**

December 4 evening replay (December 5 UTC). On hosted release `158b06ef941b705e75fe97444e51ac0c3ec763f9b92589c5e73f64c6a4263f85`, search and read_section opened both Georgia letters. The same release-bound get_document page request returned “Unable to extract text from PDF body” twice per letter. Neither selected release manifest (`679a3112` or `158b06ef`) has a local SQLite text index. The two retained publisher PDFs match the body's archive SHA-256 and have image-only first pages. Visual review of those pages confirms the August 13 request urges an advisory opinion and the August 22 response announces a pre-filing conference. SpicyEngine already stores distinct readable copies of both pages.

The local get_document and get_documents repair preserves the body-read error and supplies a prepared page link for an eligible PDF read only when SpicyEngine confirms the exact record, page, archive release, and search revision. A local MCP HTTP consumer used the SHA-verified published archive assets and retained original bytes, opened both returned links through read_section and HTTP, compared each with its distinct archive search result, and verified batch equality. The focused MCP body-reader and HTTP checks passed. Hosted acceptance stays pending until the code is deployed. After that, repeat get_document(section='text',page=1,max_chars=2000) for both keys on one named hosted release, open each returned prepared_page_url and compare it with the corresponding hosted archive search result.

[Hosted baseline](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/live-raw.jsonl) · [Local MCP replay](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/local-consumer.jsonl) · [Batch response](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/local-batch.json) · [Request page](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/SD003-page-1.png) · [Reply page](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reader-ticket-followups-20261204/SD004-page-1.png)

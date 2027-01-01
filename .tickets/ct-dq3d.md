---
id: ct-dq3d
status: open
deps: []
links: []
created: 2027-01-01T10:40:29Z
type: bug
priority: 1
assignee: mikewolfd
tags: [site, explorer, search, passages, bug, dc-council]
---
# Fix contiguous-substring cliff in Archive metadata search and decouple/fallback passage search timeouts

User Value: Turns 0/30 multi-word metadata searches in Congress Explorer into fast, accurate matches (supporting word-order independence, quoted phrases, embedded bill numbers, and partial-match fallback) and eliminates 12-25s hangs and false error flashes in full-text passage search.

Where:
- apps/site/src/components/explorer/reader/archive.ts:192-227 (parseSearchText anchors billMatch/codeSearch to ^...$; matches() at L207 uses literal contiguous .includes(parsed.text) over the entire query string!)
- apps/site/src/components/explorer/archive/ArchiveExplorer.tsx:242-248 (blocks searchSpicyPassages on !isReady waiting for list.parquet + committees.parquet load), L575-583 (flashes missingResults error when passageRows value is null before isReady), L591-596 (0-hit metadata UI lacks CTA to mode=passages)
- apps/site/src/components/explorer/archive/spicy-search.ts:116, 131-155 (hardcodes mode='hybrid' with no timeout and no fallback to mode='fulltext')

Why:
1. Metadata mode (0/30 in DC Council eval): archive.ts:207 checks full-query verbatim substring .includes(parsed.text) — even "Medicaid eligibility" misses "Hearing on Eligibility for Medicaid", and embedded bill IDs like "H.R. 2670 defense" miss the ^...$ bill matcher.
2. Passage mode (2/30, >12s stalls): ArchiveExplorer.tsx:245 waits for full Parquet worker boot before firing searchSpicyPassages (flashing a false error at L582 while waiting), and spicy-search.ts hardcodes mode='hybrid' with no deadline — hitting live SpicyEngine's 19.9s SereneDB hybrid stall instead of falling back to mode='fulltext' (1.5-2.2s).

## Design

Recommended Fix (Option A):
1. Metadata search (archive.ts): parse quoted phrases, extract embedded bill/measure IDs anywhere in query, drop stop words, and match tokens once against the already-packed filename/title column dictionaries (archive.ts:44-59) in O(dict_size) instead of allocating 320k concatenated strings per search! Pass 1: all phrases + content tokens (or embedded bill key); Pass 2 (when Pass 1 < 10 hits & >=2 content tokens): IDF-weighted partial-match fallback labeled transparently.
2. Zero-hit CTA (ArchiveExplorer.tsx:591): offer a one-click "Search inside full document text" button switching to mode='passages'.
3. Passage lifecycle (ArchiveExplorer.tsx:244-248, 582): launch searchSpicyPassages immediately without blocking on isReady (evaluate releaseMismatch reactively once info resolves) and render loading state rather than missingResults while pending.
4. Passage resilience (spicy-search.ts:116-155): bound mode='hybrid' with an explicit deadline (e.g. 4,000ms) and automatically fall back to mode='fulltext' on timeout/503, surfacing actual mode in PassageResults.

Options & Pros/Cons:
- Option A (Recommended — Dictionary-accelerated tokenized AND + IDF fallback + 4s hybrid->fulltext fallback): Zero server/Parquet rebuild, faster than current string-concat scan, immediately removes >12s hangs even before live ss-lmdk VM cutover while automatically preserving fast hybrid once vpack-server lands. Con: During SereneDB tenure, 4s timeout + 2s fulltext fallback takes ~6s unless fulltext is default/hedged.
- Option B (Simple .every() tokenization only + default mode='fulltext'): Smaller diff and instant ~1.5-2.2s passages today. Con: .every() still fails 0/30 on 6-12 word queries against short filenames/titles, and default fulltext drops semantic recall post-vpack cutover.
- Option C (Auto-redirect metadata queries >=4 words to SpicyEngine): Searches body text automatically. Con: Breaks offline/static-only guarantee, drops metadata facets, and couples metadata UX to remote VM uptime.

## Acceptance Criteria

1. archive-unit.test.ts verifies quoted phrases, out-of-order multi-word queries, embedded bill numbers ("H.R. 2670 defense"), and IDF partial fallback with zero Parquet schema changes.
2. ArchiveExplorer renders a one-click passage-search CTA on 0-hit metadata searches, launches searchSpicyPassages without waiting for isReady, and never flashes missingResults while loading.
3. spicy-search tests verify 4,000ms hybrid timeout triggers automatic mode='fulltext' fallback and surfaces fallback status cleanly.
4. npm run test:explorer passes 100%.


## Notes

**2027-01-01T15:56:33Z**

Implemented token and quoted-phrase matching over the packed title and filename dictionaries. Embedded measures match archive keys. With fewer than 10 full matches and at least two distinct content words, the reader ranks partial matches by inverse document frequency and labels them separately. The zero-result action carries the query into passage search. Passage requests start before archive metadata arrives, compare releases when both are available, and retry once in full-text mode after a 4,000 ms hybrid deadline or HTTP 503.

All 45 focused checks, the TypeScript check and the 31-page site build passed. Local Chromium checks at 1440×900 and 390×844 used the archive fixture and simulated passage responses to verify the fallback, delayed release warning, partial matches and zero-result action. No production service or data changed.

The full explorer suite passed 313 of 314 checks. The outstanding assertion in apps/site/scripts/archive-presentation.test.mjs:1222 requires zero requests while metadata loads. The new behavior sends one request and does not repeat it after metadata loads. That test is outside this change's authorized files. Keep this ticket open until the expectation is updated and the full suite passes.

**2027-01-01T16:35:00Z**

Updated the superseded Wave 2 presentation assertion in apps/site/scripts/archive-presentation.test.mjs:1222 to verify that deep-linked passage search starts immediately (one POST /v1/search while archive info is pending and zero repeats after info resolves). Addressed the three Round 2 review minor notes: equal-IDF partial matches in apps/site/src/components/explorer/reader/archive.ts now honor active query.sort (document_date, first_captured, filename); the passage mode/fallback status banner moved into apps/site/src/components/explorer/archive/PassageSearchResults.tsx (surfacing fallback mode on /archive/search/ as well and omitting the keyword banner on cited_reference queries); and the partial-match notice in ArchiveExplorer.tsx renders only when partial rows appear on the current page (documents.rows.length > exactOnPage).

Verification on feat/cs-w1-ct-dq3d:
- npm run test:explorer: 334/334 passing (0 fail, 0 skipped)
- npx astro check: 0 errors, 0 warnings
- npm run build: 31 pages built cleanly
- Home-path leak check: 0 matches

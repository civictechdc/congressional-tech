# Congressional Tech Word archive review, December 5, 2026

The wider text candidate covers the 507 genuine Word originals selected as document downloads in release `30c1526a9692`. The normal producer recovered searchable body text for 488 additional originals. The Banking release covers the first 19. The broader publication requires separate approval. [Qualified selection and row checksums](../../model/jobs/inputs/body-text-selection-v16/qualification.md)

## What the originals establish

The inventory scanned the frozen archive detail table, including hidden rows. Every matching row had a saved body. The review verified the original bytes against their saved SHA-256, reusing 27 local originals and obtaining 509 from the retained archive. One genuine Word original appears under two archive document links.

| Actual content | Distinct originals | Disposition |
| --- | ---: | --- |
| Word Open XML (.docx) | 407 | All produced body text, including 19 previously qualified Banking statements |
| Binary Word (.doc) | 98 | All produced body text from the root Word document |
| Rich Text Format (.rtf) | 2 | Both produced body text with their referenced notes |
| Presentations or spreadsheets | 25 | 16 presentations and 9 spreadsheets had Office-container labels consistent with the earlier broad format codes. The Word read recorded a stable refusal. |
| PDF or HTML | 4 | Three PDFs and one HTML document already had searchable text through the matching readers |

The old format codes grouped Office files by container. A filename, media type, or Office signature can nominate a file for review. The shared reader verifies the document part or root stream before accepting text. The downloadable original retains the capture metadata. Presentation and spreadsheet reading have separate acceptance criteria. [Per-original results](../../model/jobs/inputs/body-text-selection-v16/scope-outcomes.json.gz) · [Office format follow-up](../../.tickets/ct-ml6w.md)

## Originals outside the selected downloads

Seven additional Word originals appeared as alternate formats. A search of the frozen capture ledger found one more. These eight bring the inventory to 515 distinct Word originals. Each has a private, independently addressable reading. All eight passed a real phrase lookup, a passage citation and a checksum comparison against the downloaded original. One statement has equivalent Word and PDF copies, six were incorrectly paired with another hearing, and one is available only through its retained capture. [Original-by-original evidence](../../model/jobs/inputs/alternate-word-originals-30c1526a9692/REVIEW.md)

The container check verified the original bytes of all 259 remaining archive ZIPs and inspected their members. They held PDF, XML and HTML files. Signature checks on 128 other retained files also found no further Word originals. The recovery URL whose filename named a Lewellyn DOCX returned an archived 404 HTML response. The evidence inventory preserves that response.

## Text fidelity

The review compared extraction against an independent macOS conversion for 505 of the 507 Word originals. LibreOffice rendered the remaining two binary files. A word-for-word comparison applies to all 19 Banking statements. For the wider corpus, readers handle field codes, repeated headers and alternate text boxes differently. The checks compared the source structure and rendered pages to resolve those differences.

- All 466 nontrivial literal paragraphs checked across 437 referenced DOCX notes were present in search text. In the retained RTF statements the reader preserves note text that the default converter skipped.
- In binary Word, the root document defines which text belongs to the hearing. The Human Rights Council decision on China contains an embedded object. Reading the root restored the decision itself. Displayed hyperlink text survives without indexing hidden field instructions.
- An Open XML statement evaluating incremental software delivery stored its calculation in OfficeMath. The reader retained the equation's numerator, denominator and result. An alternate representation of a text box is read once.
- The body representation has no physical page coordinates. The full source remains available for running headers, footers, page layout and drawings. A Coast Guard response stores question attribution in section headers. Its first page identifies Charles E. Grassley and the topic. The question and answer are searchable in the body. The header metadata deserves a section-aware reading of its own. [Attribution follow-up](../../.tickets/ct-e40v.md)

### Original-source spot checks

Originals are addressed by their full digest under `inputs/originals/` in the retained review directory. Sample images sit under `independent/render/pdf/<sha256>.png` unless indicated. Each entry below covers the stated page.

| Original SHA-256 prefix | Rendered source and locator | Observation |
| --- | --- | --- |
| `037c3aa1f767` | G. William Rice statement, page 1 | The source puts notes at the bottom of the page. Search includes their text. |
| `03aca1aa2179` | National Center for American Indian Enterprise Development testimony, page 1 | The board of directors and testimony appear on one page. Search retains the board text once. |
| `096e1b2ef716` | Frank Ettawageshik, June 9, 2011, page 1 | The linked address appears once in the displayed statement. |
| `176e80203c46` | Jonathan Brooks, May 14, 2014, page 1 | The witness and the oversight hearing title appear in the recovered text. |
| `f2a7436af3` | Human Rights Council decision 11/110, page 1, `independent/empty-doc-review/page-1.png` | The displayed document is the Council decision on China. |
| `d6dedc0f85d8` | Senate Caucus on International Narcotics Control, page 1 | The question number, topic, hearing, primary member and committee appear in a header table above the question and response. |

The main checkout retains the original receipts, per-body text hashes, source renderings, reader comparisons, and native export and search results under `.cache/archive-release/reviews/cbwt-816w/`. The source and consumer use the same versioned reader. [SpicyDocs implementation](https://github.com/mikewolfd/spicy-docs/pull/104)

## Native export and search checks

The wider export is `dd00df50c7f7a23775f80368993d955775abf09da8614b18baddbbc70032f9cb`. It has 320,527 rows. The native comparison verified all four columns of every one of the 320,039 Banking-release rows and exactly 488 added rows. The archive gate found matching digests across all 38 release files. The text gate verified the full export and footer hashes and rejected substitutions for both an original and the archive detail file. Evidence is in `gate/text-verification.json` and `gate/release-gate.json`.

A private SpicyEngine index included all 508 document links for the 507 Word originals and additional comparison records. We opened every Word link before and after the upgrade using both the preceding private search configuration and the exact predecessor production configuration. After the upgrade each link returned the expected title, source identity, byte digest and independently verified text digest. Each record had an empty physical-page map.

The browser found “private practice of law representing Indian tribes” in William Rice's RTF statement, “mandate entrusted to it by the General Assembly” in the binary Word decision on China, and “100 incremental projects” in the Open XML equation. Opening each result displayed the correct original link. Two historical configurations still resolved the same PDF page citation and exact highlighted passage for Executive Order 13747. Altering the saved byte offset returned HTTP 409. See `search/v15-word-bookmarks.json`, `search/candidate-http.json` and `search/browser.json`. These private checks exercised full-text search.

The same shared reader is pinned in the SpicyRegs document and comment attachment paths. Two retained binary Word originals matched their independently verified text digests through that consumer, with no assigned physical page count. [SpicyRegs changes](https://github.com/mikewolfd/spicy-regs/pull/442)

### Hybrid search

The earlier production passage index held one title-only entry for each of the 19 Banking statements. Reusing it after body extraction would leave their testimony out of passage ranking. The production preparation replaced those 19 entries with 38 body passages. The wider preparation produced 3,399 further body passages from 489 document links. One of those links shares an original with another. Both runs used the existing 512-dimensional EmbeddingGemma 2 encoder, the pinned weights and tokenizer, and the maintained incremental passage producer.

A private Word-only index attached and audited all 3,437 body passages across 508 document links. Their source spans cover every non-whitespace character in all 507 texts. All three browser phrases also found the correct originals through the native hybrid API with the same model for query vectors. Quoted queries placed each original first. Unquoted queries placed each original first or second. Page coordinates stayed empty. See `search/passage-work/private-hybrid-http.json` and the two encoding receipts under `search/passage-work/`.

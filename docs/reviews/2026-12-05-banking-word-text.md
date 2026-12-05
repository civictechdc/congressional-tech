# Senate Banking Word search review

This review records the candidate before promotion. The 19 statements went live on December 5. The [publication record](../releases/2026-12-05-30c1526a9692-word-text-v15.md) gives the production revisions, verification results, and recovery instructions.

This private candidate adds the body text of the 19 Senate Banking statements retained in archive release `30c1526a9692`. The archive's public document IDs, downloadable originals, and hearing relationships stay the same. The text export and search configuration identify the change.

## Source and extraction

The archive had correctly identified the 19 saved files as Word documents. The text producer had readers for PDF, HTML, and XML and no reader for DOCX. Search indexed each statement by title. Before the repair, searching for “confused notions of Russian power and pride” found a related hearing PDF and missed Chairman Crapo’s Word statement.

The producer now reads the main document part identified by the Word package and extracts paragraphs in reading order. It preserves the full download for readers who need headers, footers, or the printed layout. It emits no physical page offsets for Word. Package, size, and parsing failures produce explicit reading outcomes.

All 19 originals matched their archived SHA-256, capture receipt, and source URL. The normal producer completed all 19. The words and their order in each extracted statement matched an independent macOS Word conversion when split on whitespace. The search review also visually checked excerpts against rendered originals. The frozen v15 selection pins each original, parser version, and resulting text digest. [Selection](../../model/jobs/inputs/body-text-selection-v15/qualification.md)

The archive lists 387 additional files with the DOCX media type whose saved bodies were absent from the live text export. Their contents require separate qualification. [Follow-up ticket](../../.tickets/cbwt-816w.md)

## Search and existing citations

| Search phrase from the original | Word record |
|---|---|
| confused notions of Russian power and pride | `07c83577a073bd17`, Chairman Crapo’s April 27, 2017 Russia sanctions remarks |
| better withstand strenuous conditions | `703c85bd8508f67a`, Chairman Crapo’s March 14, 2017 flood insurance remarks |

An old Word search bookmark identifies the document and its issuing search configuration. Adding a body changed the search configuration and caused the previous citation builder to drop the verified link. The repair carries that link forward when the same archive member, source URL, edition, original-file digest, and aliases acquire verified, unpaginated Word text. Page and passage links still require their original coordinates and text identity.

A private SpicyEngine index contained all 19 repaired Word records, three PDF controls with body text, and three unchanged title-only records. Search preparation used the full candidate export and the frozen archive. The API and browser returned both Word statements with body excerpts and the original Senate download links. All 19 previously issued Word record URLs opened the same documents. Both related hearing PDFs still opened at the matching physical pages. An existing “Executive Order 13747” citation from two historical search configurations still opened page 2 at byte 679 and the exact passage at characters 1602–1623. Moving the byte offset by one correctly returned HTTP 409. A request for page 1 of a Word result returned HTTP 404.

The search check also exposed a broken link for unchanged title-only documents. The final index opened the original versioned URLs for two retained Word documents outside the cohort and a third record with neither a saved file nor a source URL. For that third case, compatibility required the same canonical archive member and title. All three stayed title-only and refused page and passage requests.

## Candidate and promotion

| Item | SHA-256 |
|---|---|
| Live and candidate archive | `30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c` |
| Live text export used for comparison | `2b91193da3ffec85abc3f4ca73263e6ccca35eec5af3dd73ab9bdf254830e00f` |
| Private candidate text export | `b4191ff50f9a901bceee5656e10abe311ce24983ef62a7f89486127b37fa3b3d` |
| Candidate text selection v15 | `c9688b30a7ec8a189f0a9ed10307c4e337808729addc49b51b21f8c25b050c51` |

The archive gate compared all 38 files to the frozen live release and passed with zero differences. The export uses the native ranged Parquet writer. Its inputs were the complete verified live text export and the 19 rows qualified from the originals. All four exported columns matched for each of the 320,020 existing rows. The 19 new rows account for the full increase to 320,039. The gate independently checked the full file and footer hashes, accepted the archive detail pin, and refused a deliberately incorrect one. The local publisher test also installed the checked-in rows in both catalog tables, recovered from a write interrupted between tables, and refused an altered text.

The final public readback confirmed the same archive and text pointer contents and ETags. The live engine remained ready on configuration `230f6b8c2c6b58589908e261529bcd20c4282402bd6b58105d67a1a8eb49a551`. Production continues to select v14. After approval, use the reviewed v15 selection with the normal publisher, verify its production table snapshots and exported contents against this candidate, and pass the current serving manifest to the search builder to carry existing citations forward. Recheck the live archive, text, and search configuration before switching. The full production search index and its cutover remain pending approval.

Evidence lives in the main checkout under `.cache/archive-release/reviews/c3p-19ma/`. The original receipts are in `build/inputs/custody.json`, the independent text comparison in `baseline/independent-word-comparison.json`, the export in `build/candidate/`, the gate reports in `gate/`, and the final HTTP and browser results in `search/qualifying-title-complete/`. [Ticket](../../.tickets/c3p-19ma.md)

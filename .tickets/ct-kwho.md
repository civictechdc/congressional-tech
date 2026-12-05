---
id: ct-kwho
status: open
deps: []
links: []
created: 2026-12-05T18:46:11Z
type: task
priority: 2
assignee: mikewolfd
parent: cbwt-816w
tags: [archive-release, source-recovery, body-text]
---
# Admit the verified Mark Begich Word original through archive recovery

The archive's frozen capture ledger retains a verified Mark Begich statement for the November 10, 2011 hearing on S. 1192, but its candidate-only retained import lacks an accepted source mapping. The independently read Word original is already privately qualified under ct-wxn9.

## Design

Use one reviewed recovered_document decision bound to the exact original URL and SHA-256, supported by a live Senate publisher response and official hearing record. Reuse the existing recovery publisher and retained body. Keep the testing host out of recapture and leave the general capture scope intact.

## Acceptance Criteria

Replay the frozen capture with the one reviewed decision through the ordinary archive and search gates. Verify the exact Word body and its hearing, date, and contributor, along with distinct routes for existing documents and citations. Publish only after release approval.


## Notes

**2026-12-05T18:46:32Z**

Archive `30c1526a9692` held the 20,168-byte DOCX `9f1eab80ce81e50453e10c3f9ecd26e01cd2906d4390f8f571cd21c023d36ede` in capture snapshot `1272506179038806442`. The exact capture is receipt `receipts/documents/2026-09-29/assemble-20260930.jsonl.gz`, line 121945, capture index 0. It reports HTTP 200, complete, stored, and `retained_import` with no archive member. Its recovery category is empty and `candidate_public_committee_host_same_path` describes a possible address match. The recovery registry has no rule admitting that match basis. The frozen job selected 46 recovery decision journals and three archive review journals, and none named the exact body or original URL.

The normal filename and source inputs in `model/sql/filename-inputs.sql` and `model/sql/capture-source-names.sql` accept ordinary fetches and retained archive members. A retained import of a standalone file requires an admitted recovery row. The capture from the test host was a failed HTTP 454 with an empty body. The Nov. 8 owner ledger in ct-gi01 records its exact material UUID `e8e533f1-4093-48a4-998e-f4e43fefbb65` as `H_capture_failed`, and the owner excluded the staging host from subsequent recapture. That entry belongs to the failed-address cohort, separately from the owner's raw-only retained-file cohort. Read the exact row in the main checkout's `.cache/archive-release/implementation/post-release-ticket-finish-20261107/owners/ct-gi01/20261108-claude/gi01-material-dispositions.csv`, line 8790.

The public Senate upload returned a complete DOCX that matches the retained size and SHA-256. Its older public address redirected to the identical upload. The frozen capture scope excludes both public path shapes. The Word title page names Senator Mark Begich, S. 1192, and November 10, 2011. The hearing record independently confirms the committee, date and measure. [Senate original](https://www.indian.senate.gov/wp-content/uploads/BEGICH%20stmt.docx) [Official hearing](https://www.govinfo.gov/app/details/CHRG-112shrg74885)

A private replay ran the existing recovery SQL on the precise retained import. It returned zero candidates for the frozen state and for a proposed decision with either the wrong URL or digest. Only the exact proposed `recovered_document` decision with `verified_archive_capture` returned a recovery row and zero fatal errors. The replay created no catalog or public writes. The ticket covers the one reviewed archival amendment and end-to-end release proof. Review cache: `.cache/archive-release/reviews/begich-word-recovery/`, including `publisher-read.json`, `frozen-provenance.json`, and `native-recovery-probe/proof.json`. The visual first-page check is `.cache/archive-release/reviews/cbwt-816w/alternates/visual/9f1eab80ce81-word-cover.png`. The separate private Word corpus already supports the exact original and text citation under ct-wxn9.

**2026-12-05T18:53:37Z**

The private paired native archive replay used all 35 frozen rows relevant to this Word source and the associated hearing. Two exact additional body sightings were a retained descriptor and a validation reference. Neither has a final URL or fetch HTTP status. Without the reviewed decision, the normal model yields just the two existing hearing PDFs. With the one recovery decision, it adds a DOCX at link key `9e1729535945f812`; both PDF identities still point to the same retained bytes.

The reviewed decision, byte/receipt/hearing evidence, and precise import and release steps are in [the private Begich recovery input](../model/jobs/inputs/begich-word-recovery-30c1526a9692/README.md). The ordinary body text producer and export gave it the exact qualified text SHA-256. The dedicated private search service returned the pinned quote, downloaded the expected original SHA-256, refused forged locators and a fabricated page, and retained both PDF record identities. The current publisher address is carried as recovery metadata. The standard address lookup serves the legacy testing address without a separate alias for the current publisher URL. The exact review and API evidence are in the main checkout’s `.cache/archive-release/reviews/begich-word-recovery/http-proof.json`. The ordinary provenance CLI staged and inspected a single exact private record with `apply=false`.

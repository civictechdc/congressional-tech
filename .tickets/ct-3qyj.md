---
id: ct-3qyj
status: closed
deps: []
links: [ct-k93r, ct-5h04]
created: 2026-12-04T18:46:07Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Expose source-linked Banking member statements as public documents where supported

Retained Senate Banking cards contain direct document links that users cannot currently follow through the public document-to-witness relationship. The frozen review identified 217 distinct publisher URLs on the named statement cards.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/final/statement-document-coverage.json.

Deferred from this candidate. The current review preserves the original links and checks for lost public associations. Acquiring or promoting the unrepresented documents is separate coverage work.

## Acceptance Criteria

Account for each retained statement URL against the selected source catalog and archive. Reuse existing source bytes, record unavailable documents explicitly, and expose verified links under their actual statement role. Keep testimony counts accurate.


## Notes

**2026-12-04T19:02:20Z**

Final coverage confirms 218 named member rows, 217 distinct raw statement URLs, zero exact matches in the public document source table and zero lost prior document associations. Evidence base in the main checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review.

**2026-12-04T19:18:16Z**

The December 4 identity review verified that Senate /download/ wrappers can redirect to canonical /imo/media/doc/ PDFs. The earlier 217-URL result measured exact addresses and does not establish how many underlying document bodies are missing. Reconcile original wrapper URL, redirect destination and body digest before proposing any acquisition. Elizabeth Gardner’s signed testimony is a recovered example. Evidence: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/resolution/document-redirects.json.

**2026-12-05T04:56:24Z**

The review accounted for all 217 named-statement wrappers and 19 additional Chairman Crapo wrappers. Each wrapper was retained in the frozen input. No canonical file matched the selected archive by URL or SHA-256. The 236 publisher files now have local custody, a writer receipt, and staged captures and filename selectors. The independent review corroborated 228 statements, identified six wrong-hearing files and one related executive-session file, and left the authorship of one file unresolved. The archive requires the reviewed hearing bytes, card, author label, wrapper bytes, and canonical file bytes before attaching a statement. Publisher-listed links and review details preserve the eight cases for ct-reul. Evidence in the main checkout is .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/independent-attribution-coverage.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/visual-source-review/sample.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/statement-capture-stage/staged-selectors.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-review-card-scope.json and .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-card-scope-negative-control.json. Production handoff requires registered custody and producer evidence, publication approval, and a live reader check.

**2026-12-05T05:17:14Z**

Local implementation and reader QA passed on release 30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c. The release contains all 236 exact canonical files and 228 verified member-statement associations. The eight held files retain their publisher link and review status, with zero incorrect witness or hearing associations. The comparison preserved all prior witness rows, roster links, person appearance and hearing counts, and prepared-testimony counts. Chromium navigated from a directory card to the statement, opened Crapo's archived document detail and verified its saved-body link, and displayed the Dodd hearing discrepancy without an archived member-statement link. MCP confirmed the separate scheduling advisory correction in ct-5h04. Evidence is .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-frozen-comparison.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-browser-results.json and .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/advisory-form-review/public-verification.json. Production remains in progress. Register the local raw bodies and receipt, produce registered captures and filename evidence with the verified pins, register the ct-5h04 review object, obtain publication approval, and verify the live browser and MCP reader.

**2026-12-05T12:45:47Z**

Production staging and release readiness verified. Production holds 236 originals, their receipt and the advisory correction. All 238 objects passed a full readback. Captures snapshot 1272506179038806442 and filename_readings snapshot 616387108223762938 each added 236 distinct keys. The production rebuild reproduced all 38 reviewed files for 30c1526a9692. The gate accepted all 39 change groups with zero refusals or waivers. At 12:45:15 UTC both origin and public manifest still served 158b06ef941b. Publication awaits owner approval. The release record tracks conditional publication and hosted reader and integration checks after approval. See docs/reviews/2026-12-04-archive-ticket-followups.md and model/jobs/release-causes/evidence/158b06ef941b-30c1526a9692/production-staging-verification.json.

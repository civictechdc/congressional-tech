---
id: ct-wxn9
status: open
deps: []
links: [ct-ml6w, ct-vckc]
created: 2026-12-05T18:34:31Z
type: task
priority: 2
assignee: mikewolfd
parent: cbwt-816w
tags: [archive-release, body-text, search]
---
# Serve independently reviewed Word originals outside the selected archive records

The frozen archive places seven genuine Word originals under other records. Six cover different hearing dates or subjects. One is the same statement as its PDF, and the frozen capture ledger also retains a Begich statement that has no archive record. Search needs independently addressable Word originals with exact saved bytes and separate citations.

## Design

Use the pinned SpicyDocs reader and the native body text and readings stages. Bind each reading to a reviewed source, event, capture receipt and unique SHA-256. Build a private immutable corpus with Word citations that resolve to each actual retained body.

## Acceptance Criteria

Preserve existing archive IDs, PDF citations, and v15/v16 outputs. Demonstrate phrase, record and byte-span citation retrieval for each independently identified original. Retain historical associations as evidence and require confirmed content before making an equivalent relationship. Hold any public activation for separate approval.


## Notes

**2026-12-05T18:37:07Z**

Private qualification completed for eight exact Word originals. Reviewed source URLs, events, receipt locators and SHA-256 values are in model/jobs/inputs/alternate-word-originals-30c1526a9692/review.json. All eight Word originals were exercised through the native reader and a private SpicyEngine retrieval index. Verified eight phrase matches, full source reads, pinned quote citations and original downloads. Forged offsets, text hashes and editions were refused. Only Pallone's matching Word/PDF pair carries an equivalent archive key. Visual cover review and complete source evidence are linked in the neighboring REVIEW.md. Public activation remains open.

**2026-12-21T14:28:26Z**

Note from unmerged branch ct-lean/integrated-architecture (4b0ac841): standalone viewer_publication.alternate_word_export cited in model/jobs/inputs/alternate-word-originals-30c1526a9692/REVIEW.md:31 has been retired as dead code, superseded by the ordinary archive text export replay documented in REVIEW.md:45-51.

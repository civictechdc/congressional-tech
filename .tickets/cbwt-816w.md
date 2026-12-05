---
id: cbwt-816w
status: closed
deps: []
links: [c3p-19ma, ct-81sr]
created: 2026-12-05T17:16:14Z
type: task
priority: 3
assignee: mikewolfd
tags: [archive-release, body-text]
---
# Qualify body-text search for the remaining Word-labeled archive documents

The live archive 30c1526a9692 names 387 distinct saved documents with the DOCX media type outside the 19 Banking statements covered by c3p-19ma. None of their saved-body hashes appear in the live text export 2b91193da3ff. The reviewed file list is in .cache/archive-release/reviews/c3p-19ma/baseline/other-word-coverage.json in the main checkout. A media type alone does not establish that the package contains readable document text.

## Acceptance Criteria

Inspect retained originals and custody evidence, record any unsupported or unreadable outcomes, and qualify supported body text with record and citation checks before proposing an expanded search selection.

## Notes

**2026-12-05T18:00:25Z**

Qualified the private v16 Word selection for archive 30c1526a9692. All 536 scoped originals verified by SHA-256. The normal producer completed 488 additional Word originals and retained the 19 earlier Banking selections by their exact text keys. The final non-Word probe recorded 25 explicit refusals and zero repeat work items. Four other bodies already have PDF or HTML text. Per-body decisions and qualified row files are in model/jobs/inputs/body-text-selection-v16. Tracked remaining presentation and spreadsheet work in ct-ml6w.

**2026-12-05T21:15:42Z**

Completed qualification for all 515 genuine Word originals in the frozen inventory. The full candidate has archive 1ee680f5159d and text aeec041a1a8f. The archive gate passed, all seven new quoted phrases ranked first in full-text and hybrid search, and the source checks covered all 515 primary document keys plus the equivalent alternate. Evidence is in model/jobs/inputs/alternate-word-originals-30c1526a9692/REVIEW.md. Publication requires separate approval. Header attribution and hearing metadata remain tracked in ct-e40v and ct-7yls.

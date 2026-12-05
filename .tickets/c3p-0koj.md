---
id: c3p-0koj
status: open
deps: []
links: []
created: 2026-12-05T15:06:47Z
type: bug
priority: 2
assignee: mikewolfd
parent: ct-3qyj
tags: [archive-release, site]
---
# Show reviewed Banking statement links and hearing discrepancies in public Pages

The current GitHub Pages deployment (1b41f138, ArchiveExplorer.BJKerhHJ.js) opens all three saved Dodd PDFs from staged release 30c1526a9692. Its witness cards omit the publisher links and hearing discrepancies for the Madoff attachment and February 5 planning advisory. The verified February 4 attachment appears under Submitted Documents. The advisory direct document is correctly identified as Meeting Notice. Playwright intercepted only the pointer GET to select immutable staged public data. Evidence is in approved-publication/reader/staged-browser-results.json under the archive review.

## Acceptance Criteria

Deploy the reviewed site presentation from the publication branch through the normal Pages workflow. On the live archive, the February 4 Dodd card shows a Publisher statement link and an Archived member statements entry that opens the saved PDF. The February 5 and Madoff cards show Publisher-listed file and Hearing discrepancy, with no archived statement or witness attribution for those attachments. The direct advisory page still shows Meeting Notice. Browser output must identify the active public release and deployed asset.

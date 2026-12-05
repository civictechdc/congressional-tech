---
id: c3p-0koj
status: closed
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

## Notes

**2026-12-05T16:15:47Z**

The site-only change merged as 95f585d418532e008065c05aaf2930652a854b6d after all required checks. GitHub Pages deployed successfully in run 47540362733. A normal public browser session opened the February 4 Dodd witness card on predecessor 158b06ef941b and verified the deployed ArchiveExplorer.CqWX2bx6.js asset, SHA-256 1c37998f5a32097539ff76bc24c12f415dab466d78d0a092a1b556d187554c8c. The same deployed site passed all six controls against the immutable staged 30c1526a9692 data with a browser-local pointer override. Public-pointer acceptance remains pending. Evidence is in approved-publication/reader/deployed-pages-158b06ef941b-smoke.json and deployed-staged-browser-results.json under the archive review. [PR](https://github.com/civictechdc/congressional-tech/pull/309) · [Deployment](https://github.com/civictechdc/congressional-tech/actions/runs/47540362733)

**2026-12-05T16:25:12Z**

Production acceptance passed on the public pointer for release 30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c with deployed ArchiveExplorer.CqWX2bx6.js. Chromium opened the February 4 publisher statement and its archived copy. The January 27 Madoff and February 5 planning-advisory cards displayed their original publisher links and hearing discrepancies without an archived statement on those cards. All three direct records opened their saved copies, and only the verified statement carried witness attribution. The advisory direct page showed Meeting Notice. The initial Madoff page was still loading at the 8.5-second sampling cutoff. A fresh full browser run passed, with the three cards loading in 6.1 to 6.7 seconds. Evidence is in approved-publication/reader/published-browser-results.json and published-browser-first-read.json under the archive review.

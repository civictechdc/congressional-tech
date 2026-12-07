---
id: c3p-df62
status: open
deps: []
links: []
created: 2026-12-05T15:09:18Z
type: bug
priority: 2
assignee: mikewolfd
parent: ct-kwz6
tags: [archive-release, site]
---
# Show postponed Banking roster entries as source evidence in Congress Explorer

On public release 158b06ef941b, the Senate Banking witness card for Jay Lerner (bc59382112d9f3fe) shows Congressional Witness and Hearing Appearances (1). This roster came from the verified postponed April 7, 2016 list. The published archive classifies the retained row as postponed_listing and excludes it from attendance and hearing counts. The site record-entry labels omit that classification. Browser evidence is approved-publication/reader/predecessor-hearings-browser.json; published row evidence is counts/connected-review/postponed-release-check.json.

## Acceptance Criteria

Keep the stable roster link and original hearing-page evidence visible. Label the row as a postponed listing and exclude it from actual appearance totals in the displayed UI. Check Jay Lerner and the other verified postponed notice, plus a held or ordinary roster control.

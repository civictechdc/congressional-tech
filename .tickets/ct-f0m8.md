---
id: ct-f0m8
status: closed
deps: []
links: [ct-utku]
created: 2026-12-04T18:41:52Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Decide how Banking witness names should display a standalone retirement label

The retained directory has 28 raw card occurrences across four labels that put Retired between surname and given names. The corrected display orders the personal name correctly but still includes the publisher retirement label as a suffix. The Akaka and DeMint identity repairs are tracked in ct-utku.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/retired-card-labels.json.

Deferred from this candidate. Retirement is neither a personal suffix nor necessarily a military rank; a cross-source display decision remains. The release can independently require correct source attribution and public links.

## Acceptance Criteria

Decide how the schema should expose retirement status for elected officials and military officers, retain the original label and verify stable person and witness links. Include Akaka, DeMint, Bergner and Abbot.

## Notes

**2026-12-05T04:50:30Z**

The local archive carries a retirement_status and a clean display name when the Banking directory explicitly adds standalone Retired to a name. This describes the publisher's card and keeps the retained source label, person key, witness key, and separately stated military rank. The 28 raw occurrences normalize to 17 selected directory card occurrences across Daniel K. Akaka, Jim DeMint, Kevin Bergner, and Charles S. Abbot. Chromium opened all four cards and followed each unchanged person link. Evidence in the main checkout is .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-diagnostic-comparison.json and .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/banking-diagnostic-browser.json. Acceptance covers the local candidate.

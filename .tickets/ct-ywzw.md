---
id: ct-ywzw
status: closed
deps: []
links: []
created: 2026-11-30T17:43:02Z
type: bug
priority: 1
assignee: mikewolfd
tags: [archive, meeting-release]
---
# Preserve source-supported hearing prints during the meeting release

The stopped candidate removes thirteen prior event-to-print links and changes eleven outcomes from held to unknown. GovInfo records confirm matching dates and titles for the nine prints no longer attached to any hearing. Compare the two duplicate events and two other lost links against their source records. Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-275-integration-review-20261130/current-main.leaJvtAA/production/final/repair-qualification/print-review.json

## Acceptance Criteria

Account for each of the thirteen pairs against committee or GovInfo sources. Restore supported links, preserve intentional refusals and duplicate handling, and verify the outcomes and affected witness associations in the rebuilt candidate.


## Notes

**2026-11-30T17:55:26Z**

Focused native replay of 283 same-day hearing rows and 835 witnesses supports restoring eleven of thirteen old print links. The two remaining prints are present on the same sitting’s counterpart. The complete House and GovInfo transcript texts support 105539. Combined release readback pending.

**2026-11-30T18:34:36Z**

Release 84032d7c rebuilt successfully from the 42,295-row snapshot and private hash-verified inputs. All 322 counters passed. Independent document and print readbacks verified the expected source rows and saved bytes on the exact release.

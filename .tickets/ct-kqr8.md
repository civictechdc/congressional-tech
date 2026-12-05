---
id: ct-kqr8
status: open
deps: []
links: []
created: 2026-12-05T21:52:58Z
type: bug
priority: 2
assignee: mikewolfd
tags: [ci, archive, reader]
---
# Diagnose intermittent archive result-list timeout after browser Back

The retained publication journey timed out after clicking the first archive row and immediately navigating Back. At apps/site/scripts/contract-archive.mjs:202 the list count never became visible within 60 seconds. All six offline shards passed. The same browser check passed on main cb652a3b. The failure log does not identify whether the click created a history entry before Back, what URL the browser reached, or what view it rendered. First failing run https://github.com/civictechdc/congressional-tech/actions/runs/47569690201/attempts/1 at 1c772bb1.

## Acceptance Criteria

Capture the history entry, current URL, rendered archive state and browser errors across the click and Back action on the retained fixture. Distinguish a user-visible navigation failure from a test timing issue, fix the established cause, and verify Back cancels the delayed detail read on desktop and phone.


## Notes

**2026-12-05T21:56:24Z**

The failed hosted job passed on attempt 2 at the same commit with the same timeout and checks. No product change was needed to integrate the Word release. The underlying navigation timing remains open. https://github.com/civictechdc/congressional-tech/actions/runs/47569690201/attempts/2

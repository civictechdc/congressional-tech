---
id: ct-oc24
status: open
deps: []
links: []
created: 2026-12-24T17:01:00Z
type: task
priority: 1
assignee: mikewolfd
---
# Sign off the 2026-12-24 update with two model fixes

The nightly of 2026-12-24 (run 51506158274, issue 405) stopped on one false recording, `senate:g000386`, a senator's member ID read as a stream name. PR #406 fixes the pattern. PR #402 leaves replaced witness records out of `organizations.appearance_count`. Both change the model definition, so the next update stops for a cause record. Run 51619423657 is that update.

The maintainer approved publishing its differences on 2026-12-24, on the condition that no sampled organization count goes up.

## Acceptance Criteria

The cause record for run 51619423657 is merged, the update is published, and the site shows the new organization counts.

---
id: ct-hwvu
status: open
deps: []
links: []
created: 2026-12-25T07:06:00Z
type: task
priority: 1
assignee: mikewolfd
---
# Sign off the count that includes every organization named at an appearance

PR #409 counts each witness appearance once for every organization that any of its records names. It changes the model definition, so the next update stops for a cause record. Run 51737093606 is that update. It read no new receipt, and it differs from the live release in 7,962 organization counts and in the column's description in `schema.json`.

The same rules, run over the public files of release 860001a94d5b before the merge, changed 7,962 counts, and none went down. The maintainer approved publishing on 2026-12-25 after seeing those figures, on the condition that the update shows no other change.

## Acceptance Criteria

The cause record for run 51737093606 is merged, the update is published, and the site shows about 4 organizations with no appearance.

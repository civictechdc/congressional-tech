---
id: ct-c4pd
status: open
deps: []
links: [ct-t7lx]
created: 2026-12-28T13:40:00Z
type: bug
priority: 1
assignee: mikewolfd
---
# Cut-off PDF downloads stall the text step and the nightly runs out of time

Publish run 52273379154 (2026-12-28) passed every release gate, then spent 10:41 to 13:12 UTC in "Stage incremental body_text export before pointer flip" and was cancelled at the job's 180-minute limit. It wrote nothing to `body_text`, so a re-run starts the same reading again. The two publishes before it took 41 and 25 minutes for the whole step.

The captures of December 27 and 28 each hold 223 PDFs whose download stopped early (`outcome` `size_limit`, `complete` false): printed hearings from govinfo.gov, some over 500 MB, of which the nightly keeps at most the first 16 MiB. They are 2.9 GB a night. Their format reads as `pdf`, so the body-text plan listed them, although each is only part of a document. The run logs nothing per document, so it is not proven that these files used the time, but the only other new PDFs are 38 complete ones, 206 MB together.

The plan now leaves out a body when every capture of it is incomplete. The same bytes captured whole, or by a capture that does not say, are still read.

Not changed here: the capture queue tries `size_limit` addresses first (priority 1 in `capture_scheduler.py`), so the same 223 files are downloaded again every night, and use most of the 4 GiB budget. Both nights stopped at that budget with other pages still due.

## Acceptance Criteria

1. `test_a_download_that_stopped_early_is_not_read` passes.
2. A publish on main finishes the text step inside the job's limit.

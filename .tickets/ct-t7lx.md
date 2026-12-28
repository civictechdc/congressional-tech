---
id: ct-t7lx
status: open
deps: []
links: []
created: 2026-12-28T08:30:00Z
type: bug
priority: 1
assignee: mikewolfd
---
# Speech text published as a hearing's title stops the nightly

The updates of 2026-12-27 (run 52062697913) and 2026-12-28 (run 52230289287) stopped with `detail.parquet row group 5 lacks a column index for title`.

The live release ee2bd468a339 has one title over 4,096 bytes: 20,110 bytes of speech text on `CHRG-118shrg59701.pdf` (S. Hrg. 118-597), `title_source` `other_format_page_title`, row group 5, page 3. No other title is longer than 3,338 bytes. PyArrow writes no column index for a chunk when the smallest or largest value of one of its pages is over 4,096 bytes. In the live release 46 titles in that page sort after the speech text, so the index exists. The page contents moved with the new captures, and the likely reason for the stop is that the speech text now sorts last in its page.

The titles read on those two nights are at most 1,203 bytes, so no new capture brought a long title.

`titles.sql` now skips any candidate over 4,096 bytes and tries the next one. For this print the next known source is its GPO title, "NOMINATION TO THE NATIONAL TRANSPORTATION SAFETY BOARD AND THE AMTRAK BOARD OF DIRECTORS".

## Acceptance Criteria

The print shows its GPO title, no published title is over 4,096 bytes, and the update publishes under a signed cause record.

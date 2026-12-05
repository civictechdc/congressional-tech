---
id: ct-81sr
status: in_progress
deps: []
links: [cbwt-816w]
created: 2026-12-05T18:15:50Z
type: bug
priority: 2
assignee: mikewolfd
tags: [body-text, passages]
---
# Refuse stale title passages when a document gains selected body text

The passage assembler accepted an earlier title-only vector when the same record acquired selected body text. Key coverage stayed complete even though the selected source changed. In the Banking production candidate for archive `30c1526a9692`, the repaired overlay removes 19 title fallbacks and adds 38 body passages. The private v16 delta generated 3,399 body passages from the 488 newly qualified Word originals.

To reproduce, prepare one record with a title and no body, then retain a serving row with `source_field="title"`. Prepare the same key again with a newly selected body. Assemble using the old serving shard, no delta, and empty obsolete and reanchor maps. Before the guard, the assembler hard-linked the shard and reported one covered document. The targeted regression uses the same key in both generations.

The deployed unified passage schema carries source field and literal passage text with character offsets. Raw serving shards also carry the selected body digest. A source-field change must invalidate old vectors even when there is no digest column.

## Acceptance Criteria

- Refuse an old title passage when the prepared record selects body text.
- Refuse a different selected body digest, or a different retained span when verifying unified passages without digests.
- Record exactly which members were checked. Preserve narrow source-field and hash checks on unchanged shards and count legacy bodies carried without reopening their text.
- Keep the approved Banking publication and the held v16 release review separately traceable.


## Notes

**2026-12-05T18:15:51Z**

Banking publication context is ticket c3p-19ma and [release PR #310](https://github.com/civictechdc/congressional-tech/pull/310). Wider Word work is [draft PR #311](https://github.com/civictechdc/congressional-tech/pull/311). The before-fix reproducer and focused checks are retained under .cache/archive-release/reviews/cbwt-816w/passage-source-guard in the main checkout.

**2026-12-05T18:18:27Z**

A real private unified Parquet check read 3,437 passage spans across 508 member records for 507 distinct reviewed Word originals. The deployed Parquet shape has no text_sha256 column. The assembler now verifies selected fields and body digests where available. Its receipt separately reports carried legacy literal text. The documented verify-serving command can check exact spans for named members before a text-only switch.

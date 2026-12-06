---
id: ct-wh7w
status: closed
deps: []
links: []
created: 2026-12-04T19:23:51Z
type: bug
priority: 2
assignee: mikewolfd
---
# Bound release Parquet row groups and write page indexes across all 35 tables

Live audit found offset indexes on only 5/35 release tables (detail, links, recoveries, sources, urls), versus 35/35 needed. Only two have partial column indexes. Meetings exports one indexless 18,778-row group, expanding to 25.1 MiB and 984 MiB of hyparquet JS heap. Trace both writer paths, bound group/page sizes and statistics, and verify real nested output before review.


## Notes

**2026-12-04T19:31:13Z**

The audit covers release 679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf. archive_format._core and _execute send all public tables to DocSpec job export. At pinned revision 2ea8f2de, src/job/export.rs selects chunk statistics by default, disables offsets for Whole (list plus 29 auxiliaries), enables offsets for Ranged (detail, sources, recoveries), and forces a single group with page statistics only on the key for Lookup (links, urls). The audit includes empty url_variants, which has no chunks. archive_odcs and the DDK sidecar describe existing bytes. The native SQL job settings reject unknown writer options. A local final encoding preserves the ordered rows and binds the encoded bytes to their native input digest. The released arro3-io wheel omitted 133 column indexes in a 35-table replay due to counting repeated null levels as rows. The reviewed source pin carries the parquet-rs correction.

**2026-12-04T19:35:45Z**

All 35 audited input files matched their release SHA-256. The local final writer preserved each schema, row order and all logical values. All 11,665 column chunks in 34 populated tables had both index offsets. The empty url_variants preserved its schema and zero rows. Hyparquet independently read 251,880 indexed pages. The largest uncompressed data page was 483,769 bytes and the longest encoded page statistic was 64 bytes. The largest footer was 335272 bytes. The published release was read only.

| Priority 1 table | Old largest group (MiB) | New largest group (MiB) | New max rows/group |
|---|---:|---:|---:|
| detail | 53.53 | 15.10 | 8,192 |
| bills | 28.00 | 2.53 | 4,096 |
| meetings | 26.41 | 2.63 | 1,024 |
| videos | 26.30 | 1.70 | 4,096 |
| people | 11.76 | 3.00 | 16,384 |
| witnesses | 11.32 | 2.99 | 16,384 |
| recording-matches | 8.51 | 3.26 | 16,384 |
| url-state | 8.18 | 5.01 | 16,384 |
| list | 6.29 | 2.50 | 16,384 |
| organizations | 5.97 | 1.97 | 16,384 |
| roll-call-votes | 5.50 | 2.92 | 16,384 |

Meeting 114332 (row 9,300) returned the same full-row digest with hyparquet 1.34.1. That single-row probe requested 9,249,577 bytes before and 853,689 bytes after. Maximum process RSS was 453,424 KiB before and 115,408 KiB after. These measurements cover one range read.

The local evidence is under .cache/archive-release/ct-wh7w/ (final.log, page-audit.json, meeting-before.json, meeting-after.json, tests.log).

The focused production-offline run passed 90 tests across six files (partial lane, exit 0). It covered the export, nested-null and oversize regressions, publisher custody checks, shipped site reader, schema, required flags and model profile. Ready for Claude CLI Opus (high) review before any commit or push.

**2026-12-04T19:42:44Z**

### PyArrow replay for Opus sign-off

This replay supersedes the arro3 measurements above. The two package manifests and uv.lock match HEAD. Frozen sync removed arro3-io and arro3-core and completed without compiling Rust. PyArrow 25.0.1 writes Zstd-compressed v1 data pages with plain and dictionary encodings, page indexes, a 256 KiB page target and a 10 MiB uncompressed Arrow buffer target. Per-table row limits also apply. Dictionary buffers keep the 10.6 million ballot rows within the footer budget. Every output identifies its writer as `parquet-cpp-arrow version 25.0.1`.

All 35 cached Parquet inputs matched the published SHA-256 in release `679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf`. The comparison checked exact Arrow schemas including field and schema metadata, then compared every column value in row order across 16,675,428 rows. All files passed the production footer, row count, key type, row-group byte and repeated-leaf checks.

| Measurement | Result |
|---|---:|
| Offset indexes across 34 populated tables | 8,785 / 8,785 chunks |
| Column indexes across 34 populated tables | 8,774 / 8,785 chunks |
| Largest uncompressed meetings group | 9,479,425 bytes (9.04 MiB of 16 MiB) |
| Largest uncompressed detail group | 8,566,719 bytes (8.17 MiB of 16 MiB) |
| Largest footer, detail | 244,330 bytes (238.6 KiB of 512 KiB) |
| 35 Parquet files, published → replay | 193,547,503 → 197,399,788 bytes |
| Total with the three JSON sidecars at published size and the locally regenerated manifest | 194,666,384 → 198,518,669 bytes (+1.98%) |

PyArrow emitted column indexes on all 1,084 all-null chunks and 7,690 of the 7,701 chunks with values. The 11 omissions all belonged to `detail.selected_text`, whose large text bounds exceeded the writer's statistics limit. Every key, date and other leaf had both indexes. Empty `url_variants` preserved its schema and had zero chunks. The validator requires every offset index and permits a missing column index only for this named text leaf.

Hyparquet decoded 21,595 indexed page locations. The largest page was 2,091,307 uncompressed bytes. The page size setting is a target. The full-row digest for meeting 114332 matched the published release and the single-row range read requested 1,243,779 bytes versus 9,249,577 before.

Evidence is under `.cache/archive-release/ct-wh7w/` in `pyarrow-signoff.log` (per-table measurements), `pyarrow-summary.log`, `pyarrow-pages.json`, `pyarrow-meeting.json` and `pyarrow-signoff-tests.log`.

The focused production-offline run passed all 135 tests in the six complete files (partial lane, exit 0), including the shipped JavaScript reader on fixture release bytes. The writer uses v1 pages and plain or dictionary encoding because the reader failed probes with v1 delta encoding and PyArrow v2 nested null pages.

**2026-12-04T19:48:44Z**

The release build verifies the native input digest and row count before re-encoding, records the released digest through its own writer, and checks exact output row counts and published schema key types, with the replay confirming exact schema and value parity across all 16,675,428 rows.

**2026-12-04T20:04:58Z**

Claude CLI Opus (high), round 3, returned VERDICT: APPROVE. The code lands on origin/main with this commit. The ticket stays in progress until the next archive release publishes the indexed Parquet files to R2.

### Resolution

- The PyArrow 25.0.1 release encoder with page indexes landed on `main` in `f623d36a`. `validate-explorer` run `47414969336` passed.
- `commit-staged` run `47541516742` promoted R2 release `30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c`. The live audit verified 35/35 indexed tables, 8,923/8,923 offset indexes (100%), and 8,912/8,923 column indexes. Only 11 `detail.selected_text` chunks lacked column indexes. The largest footer was 238.5 KiB.
- Commit `aa9bed29` synced ODCS/DDK sidecar schema parity. `validate-explorer` run `47594903745` passed, and `archive-jobs.yml` run `47598514633` published the sidecar with `operation=ddk-sidecar`.
- Live checks at <https://ddk.spicygov.ai> found all 35/35 representations pointing to `30c1526a9692`, with 0 on `679a3112`. Unprojected `POST /api/read` returned HTTP 200 for `meetings` in 2.67s, `detail` in 3.48s, and `witnesses` (including the new columns) in 0.97s.

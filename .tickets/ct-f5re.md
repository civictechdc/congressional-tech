---
id: ct-f5re
status: open
deps: []
links: []
created: 2026-12-22T18:25:00Z
type: task
priority: 2
assignee: mikewolfd
tags: [body-text, performance, archive-release, etl]
---
# Cut nightly body_text_publish runtime from 48-55 min by removing duplicate partition scans and redundant full-corpus work

Nightly incremental `body_text` export takes 48-55 minutes (68% of total publish wall time: 54m44s in run `50934211745` and 48m12s in run `51112537873` for only +277 new documents), delaying newly captured hearings and testimony from becoming searchable and driving ~24 GiB local disk spill plus a full 6.33 GB R2 re-upload every night.

## Measured Phase Breakdown (Run 51112537873, body-text-watchdog.timeline.jsonl)
1. **0-26m44s (55.5%):** `model/jobs/inputs/body-text-selection-v15/selection.json.gz` holds 22,937 overrides across 269 Iceberg partitions (~261 single-row partitions). `body_text_selection.validation_queries(..., text_table='body_text')` hashes full `text` over R2 twice in one run (`body_text.py:396` and `body_text_export.py:243-248`), alongside 276-partition `choose-job` scans and `apply_reviewed_rows` re-reads (`reviewed_body_text.py:55-62,152-160`).
2. **26m44s-38m08s (23.6%, -5.7 GiB disk):** `_export_is_current()` misses on any +1 row change and `read_steps()` scans all 320,524 bodies from R2, running 3 full-text `regexp_replace` passes (`json_bytes_sql`) per row even when `octet_length(text)*6 + 2 <= max_text_json_bytes` (<2.62 MB, >99% of corpus; max observed is 8.20 MB, 0 truncated).
3. **38m08s-42m42s (9.5%, -18.8 GiB spill):** Full external sort of 320,524 rows and monolithic Parquet rewrite.
4. **42m42s-48m11s (11.4%):** Full 6.33 GB multipart upload and retirement of the prior monolithic `export.parquet`.

## Target Seams
- `packages/viewer_publication/src/viewer_publication/body_text_publish.py`
- `packages/viewer_publication/src/viewer_publication/body_text_export.py`
- `packages/viewer_publication/src/viewer_publication/reviewed_body_text.py`
- `packages/congress_api/src/congress_api/lake/body_text.py`
- `packages/congress_api/src/congress_api/lake/body_text_selection.py`

## Acceptance Criteria
- **Part A (Wire-format-preserving drop-in wins):**
  1. Emit per-stage wall-clock timings in `body_text_publish.py` summary JSON.
  2. Eliminate the duplicate 269-partition `invalid_selected_text` full-text R2 hash scan between `body_text.plan()` and `body_text_export.export()`, and skip re-hashing unchanged immutable override partitions when `selection.sha256` and partition snapshots match the live pointer.
  3. Short-circuit `json_bytes_sql` 3x `regexp_replace` passes whenever `octet_length(text)*6 + 2 <= max_text_json_bytes` (preserving exact `max_json_bytes` via cheap upper-bound + top-K exact check).
  4. Skip full-text `apply_reviewed_rows` reads when reviewed versions already exist in narrow `readings` / live pointer.
  - *Gate:* Byte-identical `export.parquet` SHA-256 on an unchanged snapshot and >=40% wall-time reduction on live CI Step 15.
- **Part B (Optional architectural follow-up):** Evaluate delta-merge against prior sorted `export.parquet` or hash-sharded `body_text` export only after verifying full parity across `BodyTextSSOT`, `spicyengine_release.py`, and `publish-ddk-sidecar.py`.

## Part A Progress (2026-12-22, branch `perf/ct-f5re-body-text-publish`)
Implemented wire-format-preserving Part A wins (status stays `open` until live CI Step 15 confirms >=40% wall-time reduction):
1. Added additive `durations_seconds` (`apply_reviewed`, `plan`, `produce`, `export`, `upload`, `total`) and `validation` summary fields in `body_text_publish.sync_and_publish()` (and `timings` in `body_text.run()`).
2. Added fail-closed, partition-scoped Iceberg manifest-delta verification (`body_text_selection.unchanged_partitions_since`, `validation_evidence` recording exact `validated_partitions`, `uncovered_partitions`, and `can_skip_text_validation`), eliminating duplicate in-run `invalid_selected_text` scans between `body_text.plan()` (non-`warc` partitions) and `body_text_export.export()` (all partitions including `warc`, validating only uncovered residual partitions such as `warc` on cold start), and skipping unchanged immutable override partitions when `selection.sha256`, `version == 1`, `parser_versions`, `schema_id`/schema equality, and live-pointer Iceberg manifests match (0 overlap between `selection-v15` overrides and `portable_versions()`). Rejects carried-forward delete manifests, duplicate manifest keys, unknown entry statuses, non-identity specs, local URI escapes under `expected_bucket`, and any corrupt Avro/JSON metadata (failing closed to SQL validation).
3. Short-circuited `json_bytes_sql` 3x `regexp_replace` passes in `body_text_export.read_steps()` whenever `cast(octet_length(text) AS BIGINT) * 6 + 2 <= max_text_json_bytes`, keeping `export.parquet` byte-identical and preserving exact global `max_json_bytes` via `json_bytes_lb`/`json_bytes_ub` candidate filtering over materialized `exported`. Dropped unused `max_computed_json_bytes` from `rows` query. Local DataFusion 56 benchmark (5,000 rows, ~224 MB mixed corpus): `0.713s -> 0.095s` (7.5x faster).
4. Updated `reviewed_body_text.apply_reviewed_rows()` to share initial `resolve_tables` pins and return structured status while retaining direct `body_text` verification (~1-3 MB across 3 tiny partitions): `current.json` only pins `selection.sha256` (not `reviewed-rows.json`, `prior_text_sha256`, `page_offsets`, or `ocr_pages`), so skipping `body_text` there would weaken custody.
5. None of the 5 modified source modules appear in `archive_model_profile._definition_hashes`.
6. Verification: 204 passed across `packages/viewer_publication/tests/test_body_text*.py`, `packages/congress_api/tests/test_body_text*.py`, and `.github/tests/test_archive_workflows.py` (203 passed in full run + 24/24 in `test_body_text_selection.py` after fixing deterministic snapshot-ID lookup in the test), plus `run-archive-job.py publish --check-binding` and zero-leak diff check.
7. Follow-up hardening (bundled in PR #392): distinguished empty vs. malformed `text_partitions` in `body_text_selection.validation_queries()` (raising `ValueError` on malformed inputs instead of skipping `invalid_selected_text`) and tightened JSON integer checks in `body_text_selection.py` (`_schema_by_id`, `_identity_parser_spec_positions`, `_snapshot_manifest_list_uri`) and `body_text_publish.py` (`_live_text_proof`) with `type(v) is int` to reject boolean-as-int spoofing.
8. Live CI measurement (`51241405747`, 2026-12-23, `356b57ca`, 2,070 new `work_items`):
   - `durations_seconds`: `apply_reviewed=14.5s`, `plan=285.1s` (`plan_skipped_text_scan=true`), `produce=1500.4s` (1,919 `html_text`, 58 `pdf_text`, 93 `xml_text`), `export=2781.9s` (`export_skipped_text_scan=false`), `upload=46.1s`, `total=4637.9s`.
   - Root cause of `export_skipped_text_scan=false` (~6.7m extra scan): R2 Data Catalog stores Iceberg metadata gzipped (`*.gz.metadata.json`), so `unchanged_partitions_since()` threw `UnicodeDecodeError` in `json.loads()` after `produce` wrote a new snapshot (`00064-...gz.metadata.json`) and failed closed. Fixed in PR #392 via bounded gzip-aware `_read_iceberg_json()` (64 MiB cap) + fail-closed diagnostic reasons in `validation.export_text_scan_reasons`.
   - Part B observation from `body-text-watchdog.timeline.jsonl`: `export`'s `choose-job` (~16m) and `job` (`read_steps`, ~17.7m) each scan `body_text` over R2 separately; `read_steps` joins `chosen` without a partition `WHERE` filter on `body_text`. Keep open until the next live CI snapshot-append run confirms `export_skipped_text_scan=true` and Part B targets the remaining `choose-job`/`read_steps` R2 scan cost.

---
id: ct-s1iv
status: closed
deps: []
links: [ct-9bze]
created: 2026-12-01T20:16:01Z
type: task
priority: 1
assignee: mikewolfd
tags: [performance, publication, ci, ddk, spicycongress]
---
# Eliminate redundant R2 uploads/readbacks, 8-pass embeddings, EXCEPT ALL scans, and nightly publish bloat (Wave 3: CT, ddk, spicycongress)

CT nightly publishes (~23 min CI, 10.36 GiB RSS), 4-6 GiB body_text exports, 5-20 GiB passage embedding builds, and DDK/spicycongress releases suffer from blind pre-HEAD serial 8 MiB uploads, 2x full-release HTTPS sidecar readbacks, 8-pass vector builds, post-append full-table remote EXCEPT ALL scans (even for 1-row recoveries), and duplicate CI/pipeline rebuilds.

## Acceptance Criteria

- Multipart R2 uploads (body_text_export.py, archive_multipart.py, archive_publish.py): HEAD content-addressed keys first, drop plan_file() pre-pass, stream single-pass 32-64 MiB concurrent uploads (4-8 workers) with per-part ContentMD5 + final ETag verification.
- Passage embeddings (passage_keywords.py): merge 3 serving scans into 1, accumulate row/vector fingerprints in-flight in _UnifiedWriter.flush(), and replace _verify_unified() double readbacks with footer + fingerprint checks.
- Iceberg verification (archive_import_job.py, lake/maintenance.py, lake/daily.py): replace 3-6x remote EXCEPT ALL scans with snapshot lineage + added-records + schema + single-pass COUNT/BIT_XOR/SUM row-hash aggregate (and 1-PK point lookup for 1-row scoped_recovery).
- Nightly publish & gates (archive-jobs.yml, release_gate.py, release_comparison.py, data_only_night.py, producer_proof.py): download only changed Parquets (skip search_index.sqlite & identical SHAs), drop account() re-hash & duplicate compare(), load list/detail once in recaptured_pages, batch receipt GETs, merge 9 producer_proof scans into 1, add filter=blob:none, skip Tesseract/Playwright/Gate 3 on already-validated SHAs, cache candidates only on failure.
- ddk & spicycongress: default verify_member_bytes=False in ddk.publication/archive_ddk_sidecar/spicycongress (verify metadata + HEAD once post-commit); pass job_inputs from spicycongress.pipeline.build() to publish_release() to stop 2x full builds; stream file_digest().
- Ingestion/prep/custody micro-loops: single-pass gzip+hash in lake/readings.py, 1 sequential scan of sorted body_text.parquet in spicyengine_release.py, persistent worker pool in explorer_mcp/index_builder.py, honor expected_md5 + HEAD before PDF upload/reconcile in BodyStore/R2Store/inventory, trust (dev,ino,size,mtime,ctime) in VerifiedFile.require(), and hardlink retain_gate_files.
- Zero-retransfer invariant: every upload/reconcile/Iceberg change keeps existing valid R2 & Iceberg files in-place via HEAD-first dedup and backward-compatible reads — never triggering bulk re-downloads or re-uploads of valid live objects.


## Resolution
Closed 2026-12-02 via:
- `mikewolfd/data-design-kit#2` (`1d077c9`): default `verify_member_bytes=False` with single post-commit `HEAD` + strict `Content-Length`/strong `ETag` + streaming local digests.
- `civictechdc/congressional-tech#297` (`144d197c`): `HEAD`-first parallel 32 MiB multipart R2 uploads, 1-pass passage embeddings, DataFusion single-pass row-hash Iceberg verify + 1-PK recovery, DDK sidecar fast default.
- `civictechdc/congressional-tech#298` (`8b9a91ac`): nightly gate caching & `skip_unchanged` support, single-pass ingestion hashing + `lstat`/atomic `identity.json`, persistent non-blocking `_ExtractionWorker` in `apps/explorer_mcp`.
- Local `spicycongress` (`refactor/standards-cutover`, `2fd21ea`): single-pass build->publish reuse, `verify_member_bytes=False` default, streaming SHA-256, strict run-receipt/contract/SQL validation.

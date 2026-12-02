---
id: ct-9bze
status: closed
deps: []
links: [ct-s1iv]
created: 2026-12-01T20:58:58Z
type: task
priority: 1
assignee: mikewolfd
tags: [performance, ci, storage, receipts, ddk, spicycongress]
---
# Layer-2 CT / DDK / spicycongress slimming: unbreak R2 pruning, kill 1.4 GiB throwaway evidence & 20K forks, cut CI bloat, batch receipts, prune dead packages & wheels

Companion to ct-s1iv (Wave 3 I/O): fix CT nightly/CI/storage structural bloat: (1) Immediate quick wins: delete 7 orphaned vendor/spicy_docs-*.whl (25 MiB), @functools.cache qualification._identity() (kills 20K pdfinfo/pdftoppm forks/run), gate 19 unused output/archive-model/evidence/ Parquets behind --emit-debug-evidence (kills 1.4 GiB/night build + rm -rf), decouple R2 release pruning from raw_verification so weekly pruning actually runs. (2) CI cuts: apt poppler-utils with explicit parser semver, drop docs/** & Tesseract from 5/6 validate-explorer shards, replace merge-gate.py polling VM with paths-filter, strip Python/Poppler/Playwright from deploy-pages.yml, add Cargo cache. (3) Structural cleanup: batch capture receipts per run (100x-1000x fewer R2 objects) + drop ephemeral fsync storms, collapse Gate 1 (6,058L) -> ~250L DuckDB diff gate, replace producer_records/Gate 5 git-archive with Iceberg snapshot properties, archive dead news_lake/congress_docmeta/archive_ddk_sidecar/archive_odcs/search_index.sqlite/scripts/measure/, drop .gz+.pdf double storage, and decide spicycongress thin-consumer vs archive.

## Acceptance Criteria

- Orphaned wheels deleted, qualification._identity() cached, throwaway 1.4 GiB evidence gated, and standalone metadata-only R2 release pruning re-enabled.
- CT PR CI drops dramatically (no polling merge-gate VM, no Poppler/Playwright in deploy-pages.yml, apt poppler-utils, Cargo cache, docs/** excluded).
- Capture receipts batched per run with no ephemeral CI fsync storms; Gate 1 & Gate 5 simplified; dead packages/wheels archived out of default workspace & CI.
- Zero-retransfer invariant: batched receipts, Iceberg snapshot properties, and stopping `.gz`+`.pdf` double writes apply prospectively while keeping all existing valid R2 & Iceberg objects readable in-place; R2 release pruning deletes only expired unpinned old releases without touching live data.


## Resolution
Closed 2026-12-02 via:
- `civictechdc/congressional-tech#296` (`cb851e02`): deleted 7 orphaned `vendor/spicy_docs-*.whl` (-24 MiB), bounded LRU cache on `qualification._identity()`, gated 18 unused `evidence/` Parquets (-1.4 GiB/night), standalone metadata-only weekly R2 pruning (`--prune-only`), and CI Poppler/docs/Tesseract/Cargo cuts.
- `civictechdc/congressional-tech#299` (`61f6eb57`): wired additive zero-copy DDK + Iceberg v2 sidecar into nightly `publish` and `workflow_dispatch` (`operation=ddk-sidecar`), connected `candidate_dir` base-Parquet reuse, Gate 1 single-`Diff` reuse, 5.2x smaller Gate 5 `git archive` + clean-HEAD fast path, batched capture receipts (500/object) with crash-safe deferred `committed.json`/`journal.cleanup` + partial-flush recovery, ephemeral CI `fsync` guard, and prospective incompressible-binary gzip skip.
- Live zero-copy CT DDK sidecar published and verified HTTP 200 at `https://congressional-data.spicygov.ai/ddk-catalogs/congressional-tech/current.json` (`release_id: 05f5a113078ed424...`, 35 Iceberg v2 tables, 0 Parquet PUTs).
- Per owner decision A3, `packages/news_lake`, `packages/congress_docmeta`, and `scripts/measure/` were kept untouched as-is; `search_index.sqlite` was verified live for `apps/explorer_mcp` and kept intact.

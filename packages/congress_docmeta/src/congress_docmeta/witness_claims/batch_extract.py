"""Prepass-aware, resumable batch extraction, verification, attachment, and public ODCS export CLI.

    .venv/bin/python -m congress_docmeta.witness_claims.batch_extract \
        --prepass-dir /path/to/prepass \
        --out /path/to/batch-out \
        --cohort substantive-acroform \
        --workers 6

Pipeline stages (all fail-closed, deterministic, and resumable):
1. **Cohort Selection (`select_cohort`):**
   - Reads either `acroform_prepass_c118_plus.parquet` or `acroform_prepass.parquet`, joins live CT
     archive release metadata via `inputs.POPULATION_SQL` + pinned `body_text` metadata scan, and
     filters strictly to eligible non-Member witness documents matching `--cohort`
     (`substantive-acroform`, `substantive-all`, `non-na`, `all-eligible`), `--congress-min`,
     `--congress-max`, deterministic ordering (`body_sha` or `--seed`), and optional `--limit`.
2. **Prepared Un-Prescrubbed Document Assembly (`load_prepared_documents`):**
   - Streams raw witness texts at pinned `PDF_TEXT_VERSION` via DuckDB (verifying `text_sha256`),
     applies `packet.slice_packet()` on `>=10pp` packets, and appends pre-rendered
     `[ACROFORM FIELDS]` blocks from `acroform_rendered_blocks_internal.parquet` on a synthetic
     non-OCR page via `acroform.augment_text_with_acroform()` (preserving Stream 1A's invariant!).
   - Input text is NEVER pre-scrubbed before extraction/verification so internal dedupe signals
     and exact UTF-8 byte grounding stay 100% faithful.
3. **Resumable Cached LLM Extraction (`extract_cohort`):**
   - Strictly validates model policy via `run.validate_model_policy` (`gemini-4-neon-high` via
     `agy_cli`, NEVER Claude / Opus).
   - Executes behind `SixTupleCache` (`internal/cache.sqlite`, `0o600` inside `0o700` `internal/`),
     skipping already-cached `body_sha`s with `0` LLM calls on rerun, with bounded concurrency
     (`--workers`), a single automatic retry on transient CLI timeout/empty errors (never retrying
     quota/auth failures), and fail-fast `--stop-after-failures` / `--stop-after-quota-errors`.
4. **Verification, Appearance Attachment & Fail-Closed Public ODCS Export:**
   - Runs `verify.verify_payload()` + Layer 3 0% PII gate (`pii.audit_emitted_records`), writes
     `internal/{claims,subjects,dispositions}.parquet` (`audience="internal_evidence_only"`, `0o600`),
     attaches claims to appearances via pinned `attach.sql` (`witness_key`, NEVER `person_key`),
     and exports strictly scrubbed public ODCS v3.2.0 tables (`witness_career_claims.parquet`,
     `witness_grant_disclosures.parquet`, `export_receipt.json`) under `public/`.
   - Optionally audits read-only `witness_key` -> `ct_witness_appearance` join coverage against a
     `spicyentities-cat` directory and writes a zero-PII summary receipt (`batch_extract_receipt.json`).
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import stat
import statistics
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from congress_docmeta.v7.factory.cache import SixTupleCache, discover_main_checkout_root
from congress_docmeta.v7.factory.runners import (
    RunnerConfig,
    extract_json_payload,
    run_family_with_cache,
)

from . import PDF_TEXT_VERSION, RELEASE_ID, attach, claims as claims_mod, export_odcs, inputs, pii, prepass, run, verify
from .schema import DEFAULT_PROMPT, OUTPUT_SCHEMA, PROMPTS, SCHEMA_VERSION

COHORT_CHOICES: tuple[str, ...] = (
    "substantive-acroform",
    "substantive-all",
    "non-na",
    "all-eligible",
)
DEFAULT_COHORT = "substantive-acroform"
DEFAULT_CONGRESS_MIN = 118
DEFAULT_WORKERS = 6
DEFAULT_TIMEOUT_S = 300.0
DEFAULT_STOP_AFTER_FAILURES = 25
DEFAULT_STOP_AFTER_QUOTA_ERRORS = 3
DEFAULT_TRANSIENT_RETRIES = 1
DEFAULT_RETRY_BACKOFF_S = 2.0

INTERNAL_DIRNAME = "internal"
PUBLIC_DIRNAME = "public"
BATCH_RECEIPT_FILENAME = "batch_extract_receipt.json"
EXPORT_RECEIPT_FILENAME = "export_receipt.json"

_VALID_DOC_TYPES = frozenset({"biography", "disclosure_form", "other"})
_ISO_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_QUOTA_OR_AUTH_ERR_RE = re.compile(
    r"(RESOURCE_EXHAUSTED|quota|429|rate[\s_-]?limit|exhausted|capacity|too many requests|"
    r"unauthorized|unauthenticated|401\b|403\b|not[\s_-]?authenticated|login[\s_-]?required|"
    r"auth[\s_-]?(?:error|failed|expired)|invalid[\s_-]?(?:api[\s_-]?key|token|credentials))",
    re.IGNORECASE,
)

# Explicit pinned Arrow schemas for internal verified tables (zero list<null>, even on 0 rows).
INTERNAL_CLAIMS_SCHEMA: pa.Schema = pa.schema(
    [
        ("audience", pa.string()),
        ("body_sha", pa.string()),
        ("link_key", pa.string()),
        ("kind", pa.string()),
        ("split", pa.string()),
        ("family", pa.string()),
        ("extractor", pa.string()),
        ("verifier", pa.string()),
        ("parser", pa.string()),
        ("parser_version", pa.string()),
        ("text_sha256", pa.string()),
        ("claim_index", pa.int64()),
        ("type", pa.string()),
        ("subject_index", pa.int64()),
        ("organization", pa.string()),
        ("parent_body", pa.string()),
        ("title", pa.string()),
        ("field", pa.string()),
        ("start_year", pa.string()),
        ("end_year", pa.string()),
        ("year", pa.string()),
        ("date_scope", pa.string()),
        ("current", pa.bool_()),
        ("value", pa.string()),
        ("normalized_value", pa.string()),
        ("normalized_organization", pa.string()),
        ("normalized_parent_body", pa.string()),
        ("normalized_title", pa.string()),
        ("normalized_field", pa.string()),
        ("recipient_entity", pa.string()),
        ("foreign_entity", pa.string()),
        ("amount_raw", pa.string()),
        ("amount_usd", pa.float64()),
        ("fiscal_years", pa.string()),
        ("grant_or_contract_type", pa.string()),
        ("signature_date", pa.string()),
        ("signature_date_iso", pa.string()),
        ("degree_level", pa.string()),
        ("evidence_quote", pa.string()),
        ("start_byte", pa.int64()),
        ("end_byte", pa.int64()),
        ("verbatim", pa.string()),
        ("on_ocr_page", pa.bool_()),
        ("ocr_repaired", pa.bool_()),
        ("verified", pa.bool_()),
        ("reasons", pa.list_(pa.string())),
    ]
)

INTERNAL_SUBJECTS_SCHEMA: pa.Schema = pa.schema(
    [
        ("audience", pa.string()),
        ("body_sha", pa.string()),
        ("link_key", pa.string()),
        ("kind", pa.string()),
        ("split", pa.string()),
        ("family", pa.string()),
        ("extractor", pa.string()),
        ("verifier", pa.string()),
        ("parser", pa.string()),
        ("parser_version", pa.string()),
        ("text_sha256", pa.string()),
        ("subject_index", pa.int64()),
        ("quote", pa.string()),
        ("start_byte", pa.int64()),
        ("end_byte", pa.int64()),
        ("verbatim", pa.string()),
        ("grounded", pa.bool_()),
        ("error", pa.string()),
        ("document_type", pa.string()),
        ("signature_date", pa.string()),
        ("signature_date_iso", pa.string()),
        ("signature_date_grounded", pa.bool_()),
        ("n_subjects", pa.int64()),
    ]
)

INTERNAL_DISPOSITIONS_SCHEMA: pa.Schema = pa.schema(
    [
        ("audience", pa.string()),
        ("link_id", pa.string()),
        ("control_id", pa.string()),
        ("body_sha", pa.string()),
        ("link_key", pa.string()),
        ("linked_key", pa.string()),
        ("witness_key", pa.string()),
        ("as_of", pa.string()),
        ("document_date", pa.string()),
        ("subject_index", pa.int64()),
        ("agreeing_claims", pa.list_(pa.int64())),
        ("org_ok_by_claim", pa.bool_()),
        ("org_ok_by_text", pa.bool_()),
        ("disposition", pa.string()),
        ("reason", pa.string()),
    ]
)


@dataclass(frozen=True)
class CohortDocument:
    """One selected witness document in a prepass-filtered extraction cohort."""

    body_sha: str
    kind: str  # "ttf" | "bio"
    congress: int
    primary_link_key: str
    document_date: str | None
    witness_keys: tuple[str, ...]
    links: tuple[dict[str, Any], ...]  # [{"link_key", "witness_key", "document_date"}, ...]
    has_acroform: bool
    is_explicit_na: bool
    na_reason: str | None
    has_substantive_grant: bool
    has_substantive_foreign: bool
    has_substantive_fiduciary: bool
    text_bytes: int
    pages: int
    ocr_pages_count: int


# --- Default Path Discovery & Permission Helpers ---


def default_release_dir() -> Path:
    return discover_main_checkout_root() / ".cache" / "archive-release" / "published-releases" / RELEASE_ID


def default_body_text_glob() -> Path:
    return (
        discover_main_checkout_root()
        / ".cache"
        / "archive-release"
        / "body-text-slice-20261109"
        / "tables"
        / "body_text"
        / "data"
    )


def default_runtime_config() -> Path:
    return discover_main_checkout_root() / ".cache" / "local-runtime" / "runtime.json"


def resolve_prepass_paths(
    *,
    prepass_dir: Path | None = None,
    prepass_parquet: Path | None = None,
    acroform_blocks_parquet: Path | None = None,
    internal_dedupe: Path | None = None,
) -> tuple[Path, Path | None, Path | None]:
    """Resolve prepass Parquet, rendered AcroForm blocks Parquet, and optional internal_dedupe path."""
    resolved_prepass = prepass_parquet
    if resolved_prepass is None:
        if prepass_dir is None:
            raise ValueError("Provide either --prepass-dir or --prepass-parquet")
        pdir = Path(prepass_dir)
        for cand_name in ("acroform_prepass_c118_plus.parquet", prepass.ACROFORM_PREPASS_FILENAME):
            cand = pdir / cand_name
            if cand.is_file():
                resolved_prepass = cand
                break
        if resolved_prepass is None:
            raise FileNotFoundError(
                f"No prepass Parquet found in {pdir} "
                f"(expected acroform_prepass_c118_plus.parquet or {prepass.ACROFORM_PREPASS_FILENAME})"
            )
    else:
        resolved_prepass = Path(resolved_prepass)
        if not resolved_prepass.is_file():
            raise FileNotFoundError(f"Prepass Parquet not found: {resolved_prepass}")

    resolved_blocks = acroform_blocks_parquet
    if resolved_blocks is None and prepass_dir is not None:
        cand = Path(prepass_dir) / prepass.ACROFORM_RENDERED_BLOCKS_FILENAME
        if cand.is_file():
            resolved_blocks = cand
    elif resolved_blocks is not None:
        resolved_blocks = Path(resolved_blocks)
        if not resolved_blocks.is_file():
            raise FileNotFoundError(f"AcroForm rendered blocks Parquet not found: {resolved_blocks}")

    resolved_dedupe = internal_dedupe
    if resolved_dedupe is None and prepass_dir is not None:
        cand = Path(prepass_dir) / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME
        if cand.is_file():
            resolved_dedupe = cand
    elif resolved_dedupe is not None:
        resolved_dedupe = Path(resolved_dedupe)
        if not resolved_dedupe.is_file():
            raise FileNotFoundError(f"Internal dedupe Parquet not found: {resolved_dedupe}")

    return resolved_prepass, resolved_blocks, resolved_dedupe


def _normalize_iso_date(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    s = str(val).strip()
    if not s:
        return None
    m = _ISO_DATE_PREFIX_RE.match(s)
    if not m:
        return None
    iso = m.group(1)
    try:
        date.fromisoformat(iso)
    except ValueError:
        return None
    return iso


def _ensure_file_mode_0600(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink inside internal enclave: {path}")
    if path.exists():
        os.chmod(path, 0o600)


def _create_empty_0600_file_if_missing(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink inside internal enclave: {path}")
    if not path.exists():
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    else:
        os.chmod(path, 0o600)


def enforce_internal_permissions(internal_dir: Path) -> dict[str, Any]:
    """Enforce `0o700` on `internal_dir` and `0o600` on every regular file inside it."""
    if internal_dir.is_symlink() or not internal_dir.is_dir():
        raise ValueError(f"Invalid internal enclave directory: {internal_dir}")
    os.chmod(internal_dir, 0o700)
    file_modes: dict[str, str] = {}
    for entry in sorted(internal_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink():
            raise ValueError(f"Refusing symlink inside internal enclave: {entry}")
        if entry.is_dir():
            os.chmod(entry, 0o700)
            file_modes[entry.name] = oct(stat.S_IMODE(entry.stat().st_mode))
        elif entry.is_file():
            os.chmod(entry, 0o600)
            mode = stat.S_IMODE(entry.stat().st_mode)
            if mode != 0o600:
                raise PermissionError(f"Expected 0o600 on {entry}, got {oct(mode)}")
            file_modes[entry.name] = oct(mode)
    dir_mode = stat.S_IMODE(internal_dir.stat().st_mode)
    if dir_mode != 0o700:
        raise PermissionError(f"Expected 0o700 on {internal_dir}, got {oct(dir_mode)}")
    return {"internal_dir_mode": oct(dir_mode), "files": file_modes}


def _open_enclave_directories(out_dir: Path) -> tuple[Path, Path, Path]:
    """Validate out_dir is safely outside any git repo, create `internal/` (0o700) and `public/`."""
    # Ensure out_dir itself is outside git and non-symlink, without forcing 0o700 on the parent of public/
    raw_out = prepass.ensure_safe_enclave_dir(out_dir, label="batch output root")
    # Public artifacts live under <out>/public while <out>/internal is strictly 0o700.
    os.chmod(raw_out, 0o755)
    internal_dir = prepass.ensure_safe_enclave_dir(raw_out / INTERNAL_DIRNAME, label="internal enclave directory")
    public_dir = raw_out / PUBLIC_DIRNAME
    if public_dir.is_symlink():
        raise ValueError(f"Refusing symlinked public directory: {public_dir}")
    public_dir.mkdir(parents=True, exist_ok=True)
    return raw_out, internal_dir, public_dir


# --- Step 1: Prepass-Aware Cohort Selection ---


def _cohort_order_key(body_sha: str, seed: str | None) -> tuple[str, str]:
    if seed is None:
        return (body_sha, body_sha)
    digest = hashlib.sha256(f"{seed}|{body_sha}".encode("utf-8")).hexdigest()
    return (digest, body_sha)


def _extract_prepass_substantive_flags(row: Mapping[str, Any]) -> tuple[bool, bool, bool, bool]:
    has_grant = bool(row.get("has_substantive_grant") or row.get("has_substantive_grants"))
    has_foreign = bool(row.get("has_substantive_foreign"))
    has_fiduciary = bool(row.get("has_substantive_fiduciary"))
    has_any = bool(row.get("has_substantive_any")) or has_grant or has_foreign or has_fiduciary
    return has_grant, has_foreign, has_fiduciary, has_any


def select_cohort(
    *,
    prepass_parquet: Path,
    release_dir: Path,
    body_text_glob: str | Path | Sequence[Path],
    cohort: str = DEFAULT_COHORT,
    congress_min: int | None = DEFAULT_CONGRESS_MIN,
    congress_max: int | None = None,
    limit: int | None = None,
    seed: str | None = None,
    pdf_text_version: str = PDF_TEXT_VERSION,
    require_manifest: bool = False,
) -> tuple[list[CohortDocument], dict[str, Any]]:
    """Select an eligible, deterministic cohort from a prepass Parquet + CT archive release."""
    if cohort not in COHORT_CHOICES:
        raise ValueError(f"Unsupported cohort {cohort!r}; expected one of {COHORT_CHOICES}")
    if limit is not None and limit < 0:
        raise ValueError(f"--limit must be >= 0, got {limit}")

    release_id, release_tables = prepass.inspect_and_verify_release(
        release_dir, require_manifest=require_manifest
    )

    prepass_rows = pq.read_table(prepass_parquet).to_pylist()
    prepass_by_sha: dict[str, dict[str, Any]] = {}
    for r in prepass_rows:
        sha = str(r["body_sha"]).lower().strip()
        prepass_by_sha[sha] = r

    # Query release population to obtain authoritative link_keys, witness_keys, person_keys, member flags, document_dates.
    db = duckdb.connect()
    try:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='2GB'")
        params = {t: str(release_dir / f"{t}.parquet") for t in ("detail", "witnesses", "people")}
        pop_rows = db.execute(inputs.POPULATION_SQL, params).to_arrow_table().to_pylist()
    finally:
        db.close()

    pop_rows_by_sha: dict[str, list[dict[str, Any]]] = {}
    for r in sorted(pop_rows, key=lambda x: (str(x["body_sha"]), str(x["link_key"]))):
        sha = str(r["body_sha"]).lower().strip()
        if sha in prepass_by_sha:
            pop_rows_by_sha.setdefault(sha, []).append(r)

    body_files = prepass.resolve_body_text_files(body_text_glob)
    bt_meta = prepass._scan_body_text_metadata(
        body_files, set(pop_rows_by_sha.keys()), pdf_text_version=pdf_text_version
    )

    eligible_total = 0
    matched_before_limit: list[CohortDocument] = []
    skipped_reasons: Counter[str] = Counter()

    for sha, prow in sorted(prepass_by_sha.items()):
        rel_rows = pop_rows_by_sha.get(sha)
        if not rel_rows:
            skipped_reasons["not_in_release_population"] += 1
            continue

        st = bt_meta.get(sha)
        if not st or st["text_bytes"] <= 0:
            skipped_reasons["no_body_text"] += 1
            continue

        # Enforce prepass eligible column if present AND live CT release non-member/person_keys eligibility.
        if "eligible" in prow and prow["eligible"] is False:
            skipped_reasons["prepass_ineligible"] += 1
            continue
        is_member = any(bool(x.get("member")) for x in rel_rows)
        all_pks = sorted({pk for x in rel_rows for pk in (x.get("person_keys") or []) if pk})
        if is_member or not all_pks:
            skipped_reasons["member_or_no_person_key"] += 1
            continue

        congress = int(rel_rows[0].get("congress") or prow.get("congress") or 0)
        if congress_min is not None and congress < congress_min:
            skipped_reasons["below_congress_min"] += 1
            continue
        if congress_max is not None and congress > congress_max:
            skipped_reasons["above_congress_max"] += 1
            continue

        eligible_total += 1

        fetch_status = str(prow.get("fetch_status") or "")
        has_acroform = bool(prow.get("has_acroform"))
        is_explicit_na = bool(prow.get("is_explicit_na"))
        has_grant, has_foreign, has_fid, has_sub_any = _extract_prepass_substantive_flags(prow)

        if cohort == "substantive-acroform":
            keep = fetch_status == "ok" and has_acroform and has_sub_any
        elif cohort == "substantive-all":
            keep = fetch_status == "ok" and has_sub_any
        elif cohort == "non-na":
            keep = not is_explicit_na
        elif cohort == "all-eligible":
            keep = True
        else:
            keep = False

        if not keep:
            skipped_reasons[f"filtered_by_cohort:{cohort}"] += 1
            continue

        # Collect every (link_key, witness_key, document_date) pair deterministically (REF-085: witness_key only!).
        link_entries: list[dict[str, Any]] = []
        seen_link_pairs: set[tuple[str, str]] = set()
        for rr in sorted(rel_rows, key=lambda x: str(x["link_key"])):
            lk = str(rr["link_key"])
            ddate = _normalize_iso_date(rr.get("document_date"))
            for wk in sorted(set(rr.get("witness_keys") or [])):
                wk_s = str(wk).strip()
                if not wk_s or (lk, wk_s) in seen_link_pairs:
                    continue
                seen_link_pairs.add((lk, wk_s))
                link_entries.append(
                    {
                        "link_key": lk,
                        "witness_key": wk_s,
                        "document_date": ddate,
                    }
                )
        if not link_entries:
            skipped_reasons["no_witness_keys"] += 1
            continue

        wks = tuple(sorted({e["witness_key"] for e in link_entries}))
        primary_link = link_entries[0]["link_key"]
        primary_date = next((e["document_date"] for e in link_entries if e["document_date"]), None)
        kind = "ttf" if any(rr.get("kind") == "ttf" for rr in rel_rows) else str(rel_rows[0].get("kind") or "ttf")

        matched_before_limit.append(
            CohortDocument(
                body_sha=sha,
                kind=kind,
                congress=congress,
                primary_link_key=primary_link,
                document_date=primary_date,
                witness_keys=wks,
                links=tuple(link_entries),
                has_acroform=has_acroform,
                is_explicit_na=is_explicit_na,
                na_reason=str(prow.get("na_reason")) if prow.get("na_reason") is not None else None,
                has_substantive_grant=has_grant,
                has_substantive_foreign=has_foreign,
                has_substantive_fiduciary=has_fid,
                text_bytes=int(st["text_bytes"]),
                pages=int(st["pages"]),
                ocr_pages_count=int(st["ocr_pages"]),
            )
        )

    matched_before_limit.sort(key=lambda d: _cohort_order_key(d.body_sha, seed))
    selected = matched_before_limit[:limit] if limit is not None else matched_before_limit

    meta = {
        "release_id": release_id,
        "release_tables": release_tables,
        "prepass_parquet": str(prepass_parquet),
        "prepass_rows_total": len(prepass_by_sha),
        "eligible_in_congress_window": eligible_total,
        "cohort_matched_before_limit": len(matched_before_limit),
        "cohort_selected": len(selected),
        "skipped_reasons": dict(sorted(skipped_reasons.items())),
    }
    return selected, meta


# --- Step 2: Load Raw Texts & Join Pre-Rendered AcroForm Blocks ---


def load_acroform_blocks(
    blocks_parquet: Path | None,
    wanted_shas: set[str],
) -> dict[str, str]:
    """Load pre-rendered `[ACROFORM FIELDS]` blocks for `wanted_shas` (strictly internal_evidence_only)."""
    if blocks_parquet is None or not wanted_shas:
        return {}
    tbl = pq.read_table(blocks_parquet)
    if "audience" in tbl.column_names and tbl.num_rows > 0:
        audiences = set(tbl.column("audience").to_pylist())
        if audiences != {pii.CACHE_AUDIENCE}:
            raise ValueError(
                f"Expected audience={pii.CACHE_AUDIENCE!r} in {blocks_parquet}, got {sorted(audiences, key=str)!r}"
            )
    blocks: dict[str, str] = {}
    for r in tbl.to_pylist():
        sha = str(r["body_sha"]).lower().strip()
        if sha not in wanted_shas:
            continue
        blk = r.get("rendered_acroform_block")
        if isinstance(blk, str) and blk.strip():
            blocks[sha] = blk
    return blocks


def load_prepared_documents(
    cohort_docs: Sequence[CohortDocument],
    *,
    body_text_glob: str | Path | Sequence[Path],
    acroform_blocks_parquet: Path | None = None,
    pdf_text_version: str = PDF_TEXT_VERSION,
) -> dict[str, run.PreparedDocument]:
    """Stream raw texts and apply bounded packet slicing + AcroForm augmentation WITHOUT pre-scrubbing."""
    if not cohort_docs:
        return {}
    by_sha = {d.body_sha: d for d in cohort_docs}
    wanted_shas = set(by_sha.keys())
    blocks = load_acroform_blocks(acroform_blocks_parquet, wanted_shas)
    body_files = prepass.resolve_body_text_files(body_text_glob)

    prepared: dict[str, run.PreparedDocument] = {}
    for batch in prepass._iter_body_texts_batched(
        body_files, wanted_shas, pdf_text_version=pdf_text_version
    ):
        for sha, raw_text, page_offsets, ocr_pages in batch:
            doc = by_sha[sha]
            block = blocks.get(sha)
            prepared[sha] = run.prepare_document(
                raw_text,
                page_offsets,
                ocr_pages,
                kind=doc.kind,
                rendered_acroform_block=block,
            )

    missing = sorted(wanted_shas - set(prepared.keys()))
    if missing:
        raise ValueError(
            f"Missing {len(missing)} body_text rows at parser_version={pdf_text_version}: {missing[:5]}"
        )
    return prepared


# --- Step 3: Resumable Concurrent LLM Extraction ---


def parse_witness_payload(raw_text: str, *, provider: str | None = None) -> dict[str, Any]:
    """Strict structural JSON parser executed after `SixTupleCache` lookup (triggers rollout retry if malformed)."""
    _, payload = extract_json_payload(raw_text, provider=provider)
    if not isinstance(payload, dict):
        raise ValueError("Could not extract valid JSON object from raw model output")
    doc_type = payload.get("document_type")
    if doc_type not in _VALID_DOC_TYPES:
        raise ValueError(f"Invalid or missing document_type: {doc_type!r}")
    subjects = payload.get("subjects")
    if not isinstance(subjects, list):
        raise ValueError(f"Invalid or missing subjects list: {type(subjects).__name__}")
    for i, s in enumerate(subjects):
        if not isinstance(s, dict) or not isinstance(s.get("name_quote"), str):
            raise ValueError(f"Invalid subject[{i}] entry: expected object with string name_quote")
    claims = payload.get("claims")
    if not isinstance(claims, list):
        raise ValueError(f"Invalid or missing claims list: {type(claims).__name__}")
    for j, c in enumerate(claims):
        if not isinstance(c, dict):
            raise ValueError(f"Invalid claim[{j}] entry: expected object")
        if not isinstance(c.get("type"), str) or not isinstance(c.get("evidence_quote"), str):
            raise ValueError(f"Invalid claim[{j}]: expected string type and evidence_quote")
    return payload


def is_quota_or_auth_error(error: str | None) -> bool:
    if not error:
        return False
    return bool(_QUOTA_OR_AUTH_ERR_RE.search(error))


def _percentile(sorted_vals: Sequence[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(float(sorted_vals[0]), 2)
    idx = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(float(sorted_vals[lo]), 2)
    frac = idx - lo
    return round(float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac), 2)


def extract_cohort(
    cohort_docs: Sequence[CohortDocument],
    prepared_by_sha: Mapping[str, run.PreparedDocument],
    *,
    internal_dir: Path,
    prompt: str = DEFAULT_PROMPT,
    family: str = "gemini",
    gemini_model: str = run.DEFAULT_GEMINI_MODEL,
    workers: int = DEFAULT_WORKERS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    stop_after_failures: int = DEFAULT_STOP_AFTER_FAILURES,
    stop_after_quota_errors: int = DEFAULT_STOP_AFTER_QUOTA_ERRORS,
    transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    adapters: Mapping[str, Callable[..., Any]] | None = None,
    runner_config: RunnerConfig | None = None,
    skip_llm: bool = False,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Run resumable cached extraction into `internal/` (`0o700`/`0o600`), skipping cached docs with 0 LLM calls."""
    run.validate_model_policy([family], gemini_model=gemini_model)
    if prompt not in PROMPTS:
        raise ValueError(f"Unsupported prompt {prompt!r}; expected one of {sorted(PROMPTS)}")
    if workers < 1:
        raise ValueError(f"--workers must be >= 1, got {workers}")

    cfg = runner_config or run.config(gemini_model=gemini_model, timeout_s=timeout_s)
    prompt_head = PROMPTS[prompt]
    slice_spec = f"witness-claims-{prompt}"

    cache_path = internal_dir / "cache.sqlite"
    _create_empty_0600_file_if_missing(cache_path)
    completions_path = internal_dir / f"completions-{prompt}.jsonl"
    _create_empty_0600_file_if_missing(completions_path)

    # Load existing completions JSONL if `--skip-llm` is requested (or for audit fallback).
    expected_model_id = cfg.gemini_model if family == "gemini" else cfg.codex_model
    prior_completions: dict[str, dict[str, Any]] = {}
    if completions_path.is_file() and completions_path.stat().st_size > 0:
        for line in completions_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("family") == family and row.get("model_id") == expected_model_id:
                sha_k = str(row["body_sha"])
                existing = prior_completions.get(sha_k)
                if existing is None or row.get("ok") or not existing.get("ok"):
                    prior_completions[sha_k] = row

    t0 = time.time()
    results_by_sha: dict[str, dict[str, Any]] = {}
    stats_lock = threading.Lock()
    write_lock = threading.Lock()
    stop_event = threading.Event()
    failures = 0
    quota_failures = 0
    retries_attempted = 0
    retries_recovered = 0
    aborted_early = False

    if skip_llm:
        for doc in cohort_docs:
            prev = prior_completions.get(doc.body_sha)
            if prev is not None:
                results_by_sha[doc.body_sha] = prev
            else:
                results_by_sha[doc.body_sha] = {
                    "audience": pii.CACHE_AUDIENCE,
                    "input_prescrubbed": False,
                    "body_sha": doc.body_sha,
                    "link_key": doc.primary_link_key,
                    "family": family,
                    "model_id": cfg.model_id_for(family),
                    "prompt": prompt,
                    "cache_hit": False,
                    "ok": False,
                    "error": "missing_cached_completion",
                    "latency_ms": 0.0,
                    "parsed": None,
                }
        summary = _summarize_extraction(
            cohort_docs,
            results_by_sha,
            wall_s=time.time() - t0,
            retries_attempted=0,
            retries_recovered=0,
            quota_failures=0,
            aborted_early=False,
        )
        return results_by_sha, summary

    provider_hint = "custom" if (adapters and family in adapters) else cfg.provider_for(family)
    parse_fn = lambda raw: parse_witness_payload(raw, provider=provider_hint)

    with SixTupleCache(cache_path) as cache:
        _ensure_file_mode_0600(cache_path)

        def run_one(doc: CohortDocument) -> dict[str, Any]:
            nonlocal retries_attempted, retries_recovered
            if stop_event.is_set():
                return {
                    "audience": pii.CACHE_AUDIENCE,
                    "input_prescrubbed": False,
                    "body_sha": doc.body_sha,
                    "link_key": doc.primary_link_key,
                    "family": family,
                    "model_id": cfg.model_id_for(family),
                    "prompt": prompt,
                    "cache_hit": False,
                    "ok": False,
                    "error": "aborted_early",
                    "latency_ms": 0.0,
                    "parsed": None,
                }

            prep = prepared_by_sha[doc.body_sha]
            prompt_text = prompt_head + prep.text

            res = run_family_with_cache(
                family=family,
                input_text=prep.text,
                prompt_text=prompt_text,
                schema=OUTPUT_SCHEMA,
                codebook_version=SCHEMA_VERSION,
                cache=cache,
                config=cfg,
                slice_spec=slice_spec,
                stage="witness_claims",
                parse_fn=parse_fn,
                adapters=adapters,
            )

            retried = False
            if (
                not res.ok
                and not res.cache_hit
                and transient_retries > 0
                and not is_quota_or_auth_error(res.error)
                and not stop_event.is_set()
            ):
                for attempt in range(transient_retries):
                    retried = True
                    with stats_lock:
                        retries_attempted += 1
                    if retry_backoff_s > 0:
                        delay = retry_backoff_s * (attempt + 1) + random.uniform(0.0, 1.0)
                        time.sleep(delay)
                    if stop_event.is_set():
                        break
                    res = run_family_with_cache(
                        family=family,
                        input_text=prep.text,
                        prompt_text=prompt_text,
                        schema=OUTPUT_SCHEMA,
                        codebook_version=SCHEMA_VERSION,
                        cache=cache,
                        config=cfg,
                        slice_spec=slice_spec,
                        stage="witness_claims",
                        parse_fn=parse_fn,
                        adapters=adapters,
                    )
                    if res.ok:
                        with stats_lock:
                            retries_recovered += 1
                        break
                    if is_quota_or_auth_error(res.error):
                        break

            usage_meta = run.extract_usage_metrics(res.raw_text)
            is_quota_err = is_quota_or_auth_error(res.error) if not res.ok else False
            if not res.ok:
                with stats_lock:
                    nonlocal failures, quota_failures, aborted_early
                    failures += 1
                    if is_quota_err:
                        quota_failures += 1
                    if quota_failures >= stop_after_quota_errors or failures >= stop_after_failures:
                        aborted_early = True
                        stop_event.set()
            return {
                "audience": pii.CACHE_AUDIENCE,
                "input_prescrubbed": False,
                "acroform_augmented": prep.acroform_augmented,
                "windowed": prep.packet.windowed,
                "selected_original_pages": prep.packet.selected_original_pages,
                "prepared_text_sha256": prep.text_sha256,
                "raw_text_sha256": prep.raw_text_sha256,
                "body_sha": doc.body_sha,
                "link_key": doc.primary_link_key,
                "kind": doc.kind,
                "congress": doc.congress,
                "family": family,
                "model_id": res.model_id,
                "prompt": prompt,
                "cache_hit": res.cache_hit,
                "retried": retried,
                "ok": res.ok,
                "error": prepass._sanitize_error_message(res.error) if res.error else None,
                "quota_or_auth_error": is_quota_err,
                "latency_ms": float(res.latency_ms),
                "parsed": res.parsed,
                "cache_key": res.cache_key.digest(),
                **usage_meta,
            }

        total_n = len(cohort_docs)
        progress_every = 1 if total_n <= 20 else 10
        done = 0

        with completions_path.open("a", encoding="utf-8") as out_fh:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                fut_to_doc = {pool.submit(run_one, d): d for d in cohort_docs}
                for fut in as_completed(fut_to_doc):
                    row = fut.result()
                    sha = row["body_sha"]
                    if row.get("error") == "aborted_early":
                        results_by_sha[sha] = row
                        continue

                    results_by_sha[sha] = row
                    with write_lock:
                        out_fh.write(json.dumps(row, sort_keys=True) + "\n")
                        out_fh.flush()

                    done += 1
                    if not row["ok"]:
                        print(
                            f"FAIL [{done}/{total_n}] {sha[:12]} "
                            f"(quota_or_auth={row.get('quota_or_auth_error')}): {row.get('error')}",
                            flush=True,
                        )
                        if stop_event.is_set():
                            for pending in fut_to_doc:
                                pending.cancel()
                            print(
                                f"ABORTING EARLY: failures={failures} (limit={stop_after_failures}), "
                                f"quota_or_auth={quota_failures} (limit={stop_after_quota_errors})",
                                flush=True,
                            )
                            break

                    if done % progress_every == 0 or done == total_n:
                        elapsed = time.time() - t0
                        hits = sum(1 for r in results_by_sha.values() if r.get("cache_hit"))
                        oks = sum(1 for r in results_by_sha.values() if r.get("ok"))
                        rate = done / max(0.01, elapsed)
                        print(
                            f"Progress: {done}/{total_n} ok={oks} fail={failures} cache_hits={hits} "
                            f"({rate:.2f} docs/s, {elapsed:.1f}s)",
                            flush=True,
                        )

        # Checkpoint WAL cleanly before closing so cache.sqlite is self-contained & strictly 0o600.
        try:
            cache._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception:
            pass

    for suffix in ("", "-wal", "-shm"):
        p = internal_dir / f"cache.sqlite{suffix}"
        if p.exists() or p.is_symlink():
            _ensure_file_mode_0600(p)
    _ensure_file_mode_0600(completions_path)

    summary = _summarize_extraction(
        cohort_docs,
        results_by_sha,
        wall_s=time.time() - t0,
        retries_attempted=retries_attempted,
        retries_recovered=retries_recovered,
        quota_failures=quota_failures,
        aborted_early=aborted_early,
    )
    return results_by_sha, summary


def _summarize_extraction(
    cohort_docs: Sequence[CohortDocument],
    results_by_sha: Mapping[str, Mapping[str, Any]],
    *,
    wall_s: float,
    retries_attempted: int,
    retries_recovered: int,
    quota_failures: int,
    aborted_early: bool,
) -> dict[str, Any]:
    rows = [results_by_sha[d.body_sha] for d in cohort_docs if d.body_sha in results_by_sha]
    total = len(cohort_docs)
    ok_rows = [r for r in rows if r.get("ok")]
    fail_rows = [r for r in rows if not r.get("ok")]
    cache_hits = sum(1 for r in rows if r.get("cache_hit"))
    cache_misses = sum(1 for r in rows if not r.get("cache_hit") and r.get("error") != "aborted_early")

    latencies_ms = sorted(float(r["latency_ms"]) for r in ok_rows if isinstance(r.get("latency_ms"), (int, float)))
    live_latencies_ms = sorted(
        float(r["latency_ms"])
        for r in ok_rows
        if not r.get("cache_hit") and isinstance(r.get("latency_ms"), (int, float))
    )
    in_toks = [
        int(r["usage"]["input_tokens"])
        for r in ok_rows
        if isinstance(r.get("usage"), dict) and isinstance(r["usage"].get("input_tokens"), (int, float))
    ]
    out_toks = [
        int(r["usage"]["output_tokens"])
        for r in ok_rows
        if isinstance(r.get("usage"), dict) and isinstance(r["usage"].get("output_tokens"), (int, float))
    ]

    err_counts = Counter(str(r.get("error") or "unknown_error")[:80] for r in fail_rows)

    return {
        "extraction_stats": {
            "total_docs": total,
            "completed_ok": len(ok_rows),
            "failed": len(fail_rows),
            "parse_success_rate_pct": round(100.0 * len(ok_rows) / max(1, total), 2),
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            "transient_retries_attempted": retries_attempted,
            "transient_retries_recovered": retries_recovered,
            "quota_or_auth_failures": quota_failures,
            "aborted_early": aborted_early,
            "failure_breakdown": dict(sorted(err_counts.items())),
        },
        "latency_and_tokens": {
            "wall_seconds": round(wall_s, 2),
            "effective_wall_s_per_doc": round(wall_s / max(1, total), 2),
            "latency_ms_p50": _percentile(latencies_ms, 50),
            "latency_ms_p95": _percentile(latencies_ms, 95),
            "latency_ms_mean": round(statistics.mean(latencies_ms), 2) if latencies_ms else None,
            "live_miss_latency_ms_p50": _percentile(live_latencies_ms, 50),
            "live_miss_latency_ms_p95": _percentile(live_latencies_ms, 95),
            "mean_input_tokens": round(statistics.mean(in_toks), 1) if in_toks else None,
            "mean_output_tokens": round(statistics.mean(out_toks), 1) if out_toks else None,
            "total_input_tokens": sum(in_toks),
            "total_output_tokens": sum(out_toks),
        },
    }


# --- Step 4: Deterministic Verification (`verify.py` + `claims.py` schema + Layer 3 0% PII Gate) ---


def verify_cohort(
    cohort_docs: Sequence[CohortDocument],
    prepared_by_sha: Mapping[str, run.PreparedDocument],
    completions_by_sha: Mapping[str, Mapping[str, Any]],
    *,
    prompt: str = DEFAULT_PROMPT,
    family: str = "gemini",
    cohort_label: str = DEFAULT_COHORT,
    enforce_zero_pii_leak: bool = True,
) -> tuple[pa.Table, pa.Table, dict[str, Any]]:
    """Deterministically verify every extracted completion against exact UTF-8 prepared text."""
    claims_rows: list[dict[str, Any]] = []
    subjects_rows: list[dict[str, Any]] = []
    pii_leaks_rejected = 0

    for doc in sorted(cohort_docs, key=lambda d: d.body_sha):
        sha = doc.body_sha
        prep = prepared_by_sha[sha]
        row = completions_by_sha.get(sha)

        model_id = row.get("model_id") if row else None
        common = {
            "audience": pii.CACHE_AUDIENCE,
            "body_sha": sha,
            "link_key": doc.primary_link_key,
            "kind": doc.kind,
            "split": cohort_label,
            "family": family,
            "extractor": claims_mod.extractor_id(prompt, family, model_id),
            "verifier": verify.VERIFIER_VERSION,
            "parser": "pdf_text",
            "parser_version": PDF_TEXT_VERSION,
            "text_sha256": prep.text_sha256,
        }

        if row is None or not row.get("ok") or not isinstance(row.get("parsed"), dict):
            err_msg = row.get("error") if row else "missing_completion"
            subjects_rows.append(
                common
                | {
                    "subject_index": -1,
                    "quote": None,
                    "start_byte": None,
                    "end_byte": None,
                    "verbatim": None,
                    "grounded": False,
                    "error": f"completion_failed: {err_msg}",
                    "document_type": None,
                    "signature_date": None,
                    "signature_date_iso": None,
                    "signature_date_grounded": False,
                    "n_subjects": 0,
                }
            )
            continue

        expected_sha = row.get("prepared_text_sha256")
        if expected_sha and expected_sha != prep.text_sha256:
            raise ValueError(
                f"Prepared text SHA mismatch for {sha[:12]}: "
                f"completion expected {expected_sha[:12]}, current prepared is {prep.text_sha256[:12]}"
            )

        vdoc = verify.Doc(prep.text, prep.page_offsets, prep.ocr_pages)
        v = verify.verify_payload(row["parsed"], vdoc, kind=doc.kind)
        pii_leaks_rejected += int(v.get("pii_leaks_detected") or 0)
        sig = v["signature_date"]

        for s in v["subjects"] or [None]:
            loc = s and s["loc"]
            subjects_rows.append(
                common
                | {
                    "subject_index": int(s["index"]) if s else -1,
                    "quote": s and s["quote"],
                    "start_byte": int(loc.start) if loc else None,
                    "end_byte": int(loc.end) if loc else None,
                    "verbatim": prep.text[loc.char_start : loc.char_end] if loc else None,
                    "grounded": bool(loc),
                    "error": s["error"] if s else "no_subject",
                    "document_type": v["document_type"],
                    "signature_date": sig["quote"] if sig["grounded"] else None,
                    "signature_date_iso": sig["iso"] if sig["grounded"] else None,
                    "signature_date_grounded": bool(sig["grounded"]),
                    "n_subjects": len(v["subjects"]),
                }
            )

        for c in v["claims"]:
            loc, raw = c["loc"], c["claim"]
            claims_rows.append(
                common
                | {
                    "claim_index": int(c["index"]),
                    "type": raw.get("type"),
                    "subject_index": int(raw["subject_index"]) if isinstance(raw.get("subject_index"), int) else None,
                    "organization": raw.get("organization"),
                    "parent_body": raw.get("parent_body"),
                    "title": raw.get("title"),
                    "field": raw.get("field"),
                    "start_year": str(raw["start_year"]) if raw.get("start_year") is not None else None,
                    "end_year": str(raw["end_year"]) if raw.get("end_year") is not None else None,
                    "year": str(raw["year"]) if raw.get("year") is not None else None,
                    "date_scope": c["date_scope"],
                    "current": raw.get("current") if isinstance(raw.get("current"), bool) else None,
                    "value": raw.get("value"),
                    "normalized_value": c["normalized_value"],
                    "normalized_organization": c["normalized_organization"],
                    "normalized_parent_body": c["normalized_parent_body"],
                    "normalized_title": c["normalized_title"],
                    "normalized_field": c["normalized_field"],
                    "recipient_entity": raw.get("recipient_entity"),
                    "foreign_entity": raw.get("foreign_entity"),
                    "amount_raw": raw.get("amount_raw"),
                    "amount_usd": float(c["amount_usd"]) if c.get("amount_usd") is not None else None,
                    "fiscal_years": raw.get("fiscal_years"),
                    "grant_or_contract_type": raw.get("grant_or_contract_type"),
                    "signature_date": sig["quote"] if sig["grounded"] else None,
                    "signature_date_iso": sig["iso"] if sig["grounded"] else None,
                    "degree_level": c["degree_level"],
                    "evidence_quote": raw.get("evidence_quote"),
                    "start_byte": int(loc.start) if loc else None,
                    "end_byte": int(loc.end) if loc else None,
                    "verbatim": prep.text[loc.char_start : loc.char_end] if loc else None,
                    "on_ocr_page": bool(loc and loc.on_ocr_page),
                    "ocr_repaired": bool(loc and loc.ocr_repaired),
                    "verified": bool(c["verified"]),
                    "reasons": list(c["reasons"]),
                }
            )

    verified_claims = [c for c in claims_rows if c["verified"]]
    grounded_subjects = [s for s in subjects_rows if s["grounded"]]

    c_audit = pii.audit_emitted_records(verified_claims)
    s_audit = pii.audit_emitted_records(grounded_subjects)
    gate_passed = bool(c_audit["passed"] and s_audit["passed"])
    if enforce_zero_pii_leak and not gate_passed:
        raise ValueError(
            f"Document-level 0% PII leak gate FAILED after verification: "
            f"claims={c_audit['leaks_by_kind']}, subjects={s_audit['leaks_by_kind']}"
        )

    claims_tbl = pa.Table.from_pylist(claims_rows, schema=INTERNAL_CLAIMS_SCHEMA)
    subjects_tbl = pa.Table.from_pylist(subjects_rows, schema=INTERNAL_SUBJECTS_SCHEMA)

    rejected_claims = [c for c in claims_rows if not c["verified"]]
    doc_type_by_body = {s["body_sha"]: s["document_type"] for s in subjects_rows}

    verify_stats = {
        "claims_proposed": len(claims_rows),
        "claims_verified": len(verified_claims),
        "claims_rejected": len(rejected_claims),
        "verification_rate_pct": round(100.0 * len(verified_claims) / max(1, len(claims_rows)), 2),
        "verified_by_type": dict(sorted(Counter(c["type"] for c in verified_claims).items())),
        "rejection_reasons": dict(sorted(Counter(r for c in rejected_claims for r in c["reasons"]).items())),
        "verified_on_ocr_page": sum(1 for c in verified_claims if c["on_ocr_page"]),
        "verified_on_non_ocr_page": sum(1 for c in verified_claims if not c["on_ocr_page"]),
        "grounded_subject_docs": len({s["body_sha"] for s in grounded_subjects}),
        "signature_date_grounded_docs": len({s["body_sha"] for s in subjects_rows if s.get("signature_date_grounded")}),
        "document_type_counts": dict(sorted(Counter(str(v) for v in doc_type_by_body.values()).items())),
        "pii_leaks_rejected_at_verify": pii_leaks_rejected,
        "verify_zero_pii_gate_passed": gate_passed,
    }
    return claims_tbl, subjects_tbl, verify_stats


# --- Step 5: Appearance Attachment via Pinned `attach.sql` ---


def build_natural_links(cohort_docs: Sequence[CohortDocument]) -> list[dict[str, Any]]:
    """Build deterministic `attach.sql` input links strictly keyed on `witness_key` (REF-085)."""
    links: list[dict[str, Any]] = []
    for doc in sorted(cohort_docs, key=lambda d: d.body_sha):
        for entry in doc.links:
            lk = str(entry["link_key"])
            wk = str(entry["witness_key"])
            links.append(
                {
                    "link_id": f"{lk}:{wk}",
                    "control_id": None,
                    "body_sha": doc.body_sha,
                    "link_key": lk,
                    "witness_key": wk,
                    "document_date": _normalize_iso_date(entry.get("document_date")),
                    "control_reason": None,
                    "control_expect": None,
                }
            )
    return links


def attach_claims_to_appearances(
    cohort_docs: Sequence[CohortDocument],
    prepared_by_sha: Mapping[str, run.PreparedDocument],
    claims_rows: Sequence[Mapping[str, Any]],
    subjects_rows: Sequence[Mapping[str, Any]],
    *,
    release_dir: Path,
    runtime_config: Path,
    family: str = "gemini",
) -> list[dict[str, Any]]:
    """Run CT's pinned `attach.sql` against cohort claims/subjects using an isolated temp workspace.

    Passes prepared (AcroForm-augmented) text into `texts` so recovered `[ACROFORM FIELDS]` widget
    organizations participate in `org_ok_by_text`. Never mutates `release_dir` or `runtime_config`.
    """
    links = build_natural_links(cohort_docs)
    if not links:
        return []

    from docspec_client.client import NativeDatasets

    bodies = sorted({d.body_sha for d in cohort_docs})
    claims_in = [
        {
            "body_sha": c["body_sha"],
            "claim_index": int(c["claim_index"]),
            "type": c["type"],
            "organization": c["organization"],
            "normalized_organization": c.get("normalized_organization") or c["organization"],
            "normalized_parent_body": c.get("normalized_parent_body") or c.get("parent_body"),
            "verified": bool(c["verified"]),
            "reasons": list(c.get("reasons") or []),
        }
        for c in claims_rows
        if c.get("family") == family and c.get("body_sha") in prepared_by_sha
    ]
    subjects_in = [
        {
            "body_sha": s["body_sha"],
            "subject_index": int(s["subject_index"]),
            "verbatim": s.get("verbatim"),
            "grounded": bool(s["grounded"]),
            "document_type": s.get("document_type"),
        }
        for s in subjects_rows
        if s.get("family") == family and s.get("body_sha") in prepared_by_sha
    ]

    orig_rt = json.loads(Path(runtime_config).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="ct-witness-batch-attach-") as td:
        work = Path(td)
        isolated_rt = dict(orig_rt, workspace=str(work / "workspace"))
        isolated_rt_path = work / "runtime.json"
        isolated_rt_path.write_text(json.dumps(isolated_rt, indent=1) + "\n", encoding="utf-8")

        tables = {
            "links": pa.Table.from_pylist(
                links,
                schema=pa.schema(
                    [
                        ("link_id", pa.string()),
                        ("control_id", pa.string()),
                        ("body_sha", pa.string()),
                        ("link_key", pa.string()),
                        ("witness_key", pa.string()),
                        ("document_date", pa.string()),
                        ("control_reason", pa.string()),
                        ("control_expect", pa.string()),
                    ]
                ),
            ),
            "subjects": pa.Table.from_pylist(
                subjects_in,
                schema=pa.schema(
                    [
                        ("body_sha", pa.string()),
                        ("subject_index", pa.int64()),
                        ("verbatim", pa.string()),
                        ("grounded", pa.bool_()),
                        ("document_type", pa.string()),
                    ]
                ),
            ),
            "claims": pa.Table.from_pylist(
                claims_in,
                schema=pa.schema(
                    [
                        ("body_sha", pa.string()),
                        ("claim_index", pa.int64()),
                        ("type", pa.string()),
                        ("organization", pa.string()),
                        ("normalized_organization", pa.string()),
                        ("normalized_parent_body", pa.string()),
                        ("verified", pa.bool_()),
                        ("reasons", pa.list_(pa.string())),
                    ]
                ),
            ),
            "texts": pa.table(
                {
                    "body_sha": bodies,
                    "text": [prepared_by_sha[b].text for b in bodies],
                },
                schema=pa.schema([("body_sha", pa.string()), ("text", pa.string())]),
            ),
        }
        job_inputs: list[dict[str, Any]] = []
        for name, tbl in tables.items():
            pq_path = work / f"{name}.parquet"
            pq.write_table(tbl, pq_path)
            job_inputs.append({"name": name, "kind": "parquet", "path": str(pq_path)})
        for t in ("witnesses", "meetings", "detail"):
            job_inputs.append(
                {"name": f"release_{t}", "kind": "parquet", "path": str(Path(release_dir) / f"{t}.parquet")}
            )

        job = {
            "scratch": str(work / "scratch"),
            "inputs": job_inputs,
            "steps": attach.ordered_steps(),
            "outputs": [],
            "queries": [
                {"name": "dispositions", "sql": "SELECT * FROM dispositions ORDER BY link_id"},
            ],
        }
        job_path = work / "job.json"
        job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")

        with NativeDatasets.from_config(isolated_rt_path) as engine:
            result = engine.run_job(job_path, log=work / "engine.log")
        raw_disps = list(result["queries"][0]["data"])

    # Normalize ISO dates and strip person_key proactively so internal dispositions stay REF-085 clean.
    cleaned: list[dict[str, Any]] = []
    for d in raw_disps:
        agreeing = d.get("agreeing_claims")
        cleaned.append(
            {
                "audience": pii.CACHE_AUDIENCE,
                "link_id": str(d["link_id"]),
                "control_id": str(d["control_id"]) if d.get("control_id") is not None else None,
                "body_sha": str(d["body_sha"]),
                "link_key": str(d["link_key"]) if d.get("link_key") is not None else None,
                "linked_key": str(d["linked_key"]) if d.get("linked_key") is not None else None,
                "witness_key": str(d["witness_key"]) if d.get("witness_key") is not None else None,
                "as_of": _normalize_iso_date(d.get("as_of")),
                "document_date": _normalize_iso_date(d.get("document_date")),
                "subject_index": int(d["subject_index"]) if d.get("subject_index") is not None else None,
                "agreeing_claims": [int(x) for x in agreeing] if isinstance(agreeing, list) else None,
                "org_ok_by_claim": bool(d["org_ok_by_claim"]) if d.get("org_ok_by_claim") is not None else None,
                "org_ok_by_text": bool(d["org_ok_by_text"]) if d.get("org_ok_by_text") is not None else None,
                "disposition": str(d["disposition"]) if d.get("disposition") is not None else None,
                "reason": str(d["reason"]) if d.get("reason") is not None else None,
            }
        )
    return cleaned


# --- Step 6: Optional Read-Only SpicyEntities (`ct_witness_appearance`) Join Audit ---


def resolve_spicyentities_tables(spicyentities_cat: Path) -> tuple[Path, Path | None]:
    """Resolve `entity-identifiers.parquet` (and optional `person-crosswalk.parquet`) read-only."""
    p = Path(spicyentities_cat).expanduser()
    if p.is_file() and p.suffix == ".parquet":
        return p, None

    candidates = [
        p / "tables" / "linked" / "entity-identifiers.parquet",
        p / "spicyentities-cat-data" / "tables" / "linked" / "entity-identifiers.parquet",
        p.resolve().parent / "data" / "tables" / "linked" / "entity-identifiers.parquet",
        p.resolve() / "tables" / "linked" / "entity-identifiers.parquet",
    ]
    ei_path: Path | None = None
    for cand in candidates:
        if cand.is_file():
            ei_path = cand
            break
    if ei_path is None:
        raise FileNotFoundError(
            f"Could not resolve SpicyEntities entity-identifiers.parquet from {spicyentities_cat}"
        )
    pc_cand = ei_path.parents[1] / "answers" / "person-crosswalk.parquet"
    return ei_path, (pc_cand if pc_cand.is_file() else None)


def audit_spicyentities_join_coverage(
    spicyentities_cat: Path,
    *,
    cohort_witness_keys: set[str],
    accepted_witness_keys: set[str],
    career_witness_keys: set[str],
    grant_witness_keys: set[str],
) -> dict[str, Any]:
    """Read-only REF-085 `witness_key` -> `ct_witness_appearance` join coverage audit."""
    ei_path, pc_path = resolve_spicyentities_tables(spicyentities_cat)
    all_wks = sorted(cohort_witness_keys | accepted_witness_keys | career_witness_keys | grant_witness_keys)
    if not all_wks:
        return {
            "spicyentities_cat": str(spicyentities_cat),
            "entity_identifiers_parquet": str(ei_path),
            "join_key": export_odcs.REFSPEC_JOIN_KEY,
            "buckets": {},
        }

    db = duckdb.connect()
    try:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='1GB'")
        db.register("query_wks", pa.table({"witness_key": all_wks}, schema=pa.schema([("witness_key", pa.string())])))
        if pc_path is not None:
            rows = db.execute(
                """
                SELECT ei.source_identifier AS witness_key, ei.person_id, pc.audience
                FROM read_parquet($ei) ei
                INNER JOIN query_wks q ON ei.source_identifier = q.witness_key
                LEFT JOIN read_parquet($pc) pc ON pc.person_id = ei.person_id
                WHERE ei.source_system = 'ct_witness_appearance'
                """,
                {"ei": str(ei_path), "pc": str(pc_path)},
            ).fetchall()
        else:
            rows = db.execute(
                """
                SELECT ei.source_identifier AS witness_key, ei.person_id, NULL AS audience
                FROM read_parquet($ei) ei
                INNER JOIN query_wks q ON ei.source_identifier = q.witness_key
                WHERE ei.source_system = 'ct_witness_appearance'
                """,
                {"ei": str(ei_path)},
            ).fetchall()
    finally:
        db.close()

    wk_to_person: dict[str, tuple[str | None, str | None]] = {}
    for wk, pid, aud in rows:
        wk_to_person[str(wk)] = (str(pid) if pid is not None else None, str(aud) if aud is not None else None)

    def summarize_bucket(wks: set[str]) -> dict[str, Any]:
        matched = [w for w in wks if w in wk_to_person]
        persons = {wk_to_person[w][0] for w in matched if wk_to_person[w][0]}
        pub_wks = [w for w in matched if wk_to_person[w][1] == "publishable"]
        pub_persons = {wk_to_person[w][0] for w in pub_wks if wk_to_person[w][0]}
        return {
            "witness_keys_total": len(wks),
            "matched_ct_witness_appearance": len(matched),
            "join_rate_pct": round(100.0 * len(matched) / max(1, len(wks)), 2),
            "distinct_spicyentities_person_ids": len(persons),
            "publishable_witness_keys": len(pub_wks),
            "publishable_person_ids": len(pub_persons),
        }

    public_union = career_witness_keys | grant_witness_keys
    return {
        "spicyentities_cat": str(spicyentities_cat),
        "entity_identifiers_parquet": str(ei_path),
        "join_key": export_odcs.REFSPEC_JOIN_KEY,
        "forbids_person_key_join": True,
        "buckets": {
            "cohort_all": summarize_bucket(cohort_witness_keys),
            "accepted_at_appearance": summarize_bucket(accepted_witness_keys),
            "public_career_claims": summarize_bucket(career_witness_keys),
            "public_grant_disclosures": summarize_bucket(grant_witness_keys),
            "public_exported_combined": summarize_bucket(public_union),
        },
    }


# --- Full End-to-End Orchestrator ---


def run_batch_extract(
    *,
    out_dir: Path,
    prepass_dir: Path | None = None,
    prepass_parquet: Path | None = None,
    acroform_blocks_parquet: Path | None = None,
    internal_dedupe: Path | None = None,
    release_dir: Path | None = None,
    body_text_glob: str | Path | Sequence[Path] | None = None,
    runtime_config: Path | None = None,
    spicyentities_cat: Path | None = None,
    cohort: str = DEFAULT_COHORT,
    congress_min: int | None = DEFAULT_CONGRESS_MIN,
    congress_max: int | None = None,
    limit: int | None = None,
    seed: str | None = None,
    prompt: str = DEFAULT_PROMPT,
    family: str = "gemini",
    gemini_model: str = run.DEFAULT_GEMINI_MODEL,
    workers: int = DEFAULT_WORKERS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    stop_after_failures: int = DEFAULT_STOP_AFTER_FAILURES,
    stop_after_quota_errors: int = DEFAULT_STOP_AFTER_QUOTA_ERRORS,
    transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    skip_llm: bool = False,
    pdf_text_version: str = PDF_TEXT_VERSION,
    require_manifest: bool = False,
    adapters: Mapping[str, Callable[..., Any]] | None = None,
    runner_config: RunnerConfig | None = None,
    attach_fn: Callable[..., list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run the full prepass-aware batch extraction, verification, attachment, and public ODCS export."""
    t_total0 = time.time()

    # Hard model policy check before touching any paths or launching work.
    run.validate_model_policy([family], gemini_model=gemini_model)

    raw_out, internal_dir, public_dir = _open_enclave_directories(out_dir)
    resolved_prepass, resolved_blocks, resolved_dedupe = resolve_prepass_paths(
        prepass_dir=prepass_dir,
        prepass_parquet=prepass_parquet,
        acroform_blocks_parquet=acroform_blocks_parquet,
        internal_dedupe=internal_dedupe,
    )
    eff_release_dir = Path(release_dir) if release_dir is not None else default_release_dir()
    eff_body_glob = body_text_glob if body_text_glob is not None else default_body_text_glob()
    eff_runtime_cfg = Path(runtime_config) if runtime_config is not None else default_runtime_config()

    # 1. Select cohort
    t_sel0 = time.time()
    cohort_docs, cohort_meta = select_cohort(
        prepass_parquet=resolved_prepass,
        release_dir=eff_release_dir,
        body_text_glob=eff_body_glob,
        cohort=cohort,
        congress_min=congress_min,
        congress_max=congress_max,
        limit=limit,
        seed=seed,
        pdf_text_version=pdf_text_version,
        require_manifest=require_manifest,
    )
    t_sel_s = round(time.time() - t_sel0, 2)

    # Persist internal cohort manifest (zero PII, 0o600).
    cohort_manifest_rows = [
        {
            "body_sha": d.body_sha,
            "kind": d.kind,
            "congress": d.congress,
            "primary_link_key": d.primary_link_key,
            "document_date": d.document_date,
            "witness_keys": list(d.witness_keys),
            "has_acroform": d.has_acroform,
            "is_explicit_na": d.is_explicit_na,
            "na_reason": d.na_reason,
            "has_substantive_grant": d.has_substantive_grant,
            "has_substantive_foreign": d.has_substantive_foreign,
            "has_substantive_fiduciary": d.has_substantive_fiduciary,
            "pages": d.pages,
            "ocr_pages_count": d.ocr_pages_count,
        }
        for d in cohort_docs
    ]
    prepass._write_json_atomic(
        {
            "audience": pii.CACHE_AUDIENCE,
            "cohort": cohort,
            "congress_min": congress_min,
            "congress_max": congress_max,
            "seed": seed,
            "limit": limit,
            "count": len(cohort_manifest_rows),
            "docs": cohort_manifest_rows,
        },
        internal_dir / "cohort.json",
        mode=0o600,
    )

    # 2. Load raw texts + join pre-rendered AcroForm blocks (un-prescrubbed!)
    t_prep0 = time.time()
    prepared_by_sha = load_prepared_documents(
        cohort_docs,
        body_text_glob=eff_body_glob,
        acroform_blocks_parquet=resolved_blocks,
        pdf_text_version=pdf_text_version,
    )
    t_prep_s = round(time.time() - t_prep0, 2)

    acroform_aug_count = sum(1 for p in prepared_by_sha.values() if p.acroform_augmented)
    windowed_count = sum(1 for p in prepared_by_sha.values() if p.packet.windowed)
    cohort_wks = {wk for d in cohort_docs for wk in d.witness_keys}
    total_links = sum(len(d.links) for d in cohort_docs)

    print(
        f"Cohort '{cohort}' selected: {len(cohort_docs)} docs "
        f"(acroform_augmented={acroform_aug_count}, windowed_ge10pp={windowed_count}, "
        f"distinct_witness_keys={len(cohort_wks)}, links={total_links}; "
        f"select={t_sel_s}s, prepare={t_prep_s}s)",
        flush=True,
    )

    # 3. Resumable concurrent LLM extraction
    completions_by_sha, extract_summary = extract_cohort(
        cohort_docs,
        prepared_by_sha,
        internal_dir=internal_dir,
        prompt=prompt,
        family=family,
        gemini_model=gemini_model,
        workers=workers,
        timeout_s=timeout_s,
        stop_after_failures=stop_after_failures,
        stop_after_quota_errors=stop_after_quota_errors,
        transient_retries=transient_retries,
        retry_backoff_s=retry_backoff_s,
        adapters=adapters,
        runner_config=runner_config,
        skip_llm=skip_llm,
    )

    # 4. Deterministic verification + Layer 3 0% PII leak gate
    t_ver0 = time.time()
    claims_tbl, subjects_tbl, verify_stats = verify_cohort(
        cohort_docs,
        prepared_by_sha,
        completions_by_sha,
        prompt=prompt,
        family=family,
        cohort_label=cohort,
        enforce_zero_pii_leak=True,
    )
    prepass._write_parquet_atomic(claims_tbl, internal_dir / "claims.parquet", mode=0o600)
    prepass._write_parquet_atomic(subjects_tbl, internal_dir / "subjects.parquet", mode=0o600)
    t_ver_s = round(time.time() - t_ver0, 2)

    claims_rows = claims_tbl.to_pylist()
    subjects_rows = subjects_tbl.to_pylist()

    # 5. Appearance attachment via pinned attach.sql (keyed on witness_key, NEVER person_key)
    t_att0 = time.time()
    if attach_fn is not None:
        dispositions_rows = attach_fn(
            cohort_docs,
            prepared_by_sha,
            claims_rows,
            subjects_rows,
            release_dir=eff_release_dir,
            runtime_config=eff_runtime_cfg,
            family=family,
        )
    else:
        dispositions_rows = attach_claims_to_appearances(
            cohort_docs,
            prepared_by_sha,
            claims_rows,
            subjects_rows,
            release_dir=eff_release_dir,
            runtime_config=eff_runtime_cfg,
            family=family,
        )
    dispositions_tbl = pa.Table.from_pylist(
        [
            {
                "audience": pii.CACHE_AUDIENCE,
                "link_id": str(d.get("link_id") or ""),
                "control_id": str(d["control_id"]) if d.get("control_id") is not None else None,
                "body_sha": str(d.get("body_sha") or ""),
                "link_key": str(d["link_key"]) if d.get("link_key") is not None else None,
                "linked_key": str(d["linked_key"]) if d.get("linked_key") is not None else None,
                "witness_key": str(d["witness_key"]) if d.get("witness_key") is not None else None,
                "as_of": _normalize_iso_date(d.get("as_of") or d.get("as_of_date")),
                "document_date": _normalize_iso_date(d.get("document_date")),
                "subject_index": int(d["subject_index"]) if d.get("subject_index") is not None else None,
                "agreeing_claims": (
                    [int(x) for x in d["agreeing_claims"]]
                    if isinstance(d.get("agreeing_claims"), list)
                    else None
                ),
                "org_ok_by_claim": (
                    bool(d["org_ok_by_claim"]) if d.get("org_ok_by_claim") is not None else None
                ),
                "org_ok_by_text": (
                    bool(d["org_ok_by_text"]) if d.get("org_ok_by_text") is not None else None
                ),
                "disposition": str(d["disposition"]) if d.get("disposition") is not None else None,
                "reason": str(d["reason"]) if d.get("reason") is not None else None,
            }
            for d in dispositions_rows
        ],
        schema=INTERNAL_DISPOSITIONS_SCHEMA,
    )
    prepass._write_parquet_atomic(dispositions_tbl, internal_dir / "dispositions.parquet", mode=0o600)
    t_att_s = round(time.time() - t_att0, 2)

    # 6. Join + fail-closed public ODCS export into public/
    t_exp0 = time.time()
    attached_rows, join_stats = export_odcs.join_and_filter_attached_claims(
        claims_rows, subjects_rows, dispositions_rows, family=family
    )
    export_receipt = export_odcs.export_public_witness_profiles(
        attached_rows,
        public_dir,
        auto_scrub_pii=False,
        internal_dedupe_path=resolved_dedupe,
        spicyentities_cat=spicyentities_cat,
        require_spicyentities_organizations=False,
    )
    export_receipt["join_stats"] = join_stats
    prepass._write_json_atomic(export_receipt, public_dir / EXPORT_RECEIPT_FILENAME, mode=0o644)
    t_exp_s = round(time.time() - t_exp0, 2)

    # Re-read exported public Parquets to compute distinct witness counts & USD totals for receipt.
    pub_career_rows = pq.read_table(public_dir / f"{export_odcs.WITNESS_CAREER_CLAIMS_TABLE}.parquet").to_pylist()
    pub_grant_rows = pq.read_table(public_dir / f"{export_odcs.WITNESS_GRANT_DISCLOSURES_TABLE}.parquet").to_pylist()

    career_wks = {str(r["witness_key"]) for r in pub_career_rows}
    grant_wks = {str(r["witness_key"]) for r in pub_grant_rows}
    public_wks = career_wks | grant_wks
    accepted_wks = {
        str(d["witness_key"])
        for d in dispositions_rows
        if d.get("disposition") == export_odcs.ACCEPTED_ATTACHMENT_STATUS and d.get("witness_key")
    }

    federal_grant_usd = round(
        sum(
            float(r["amount_usd"])
            for r in pub_grant_rows
            if r["disclosure_type"] == "federal_grant_contract" and r.get("amount_usd") is not None
        ),
        2,
    )
    foreign_payment_usd = round(
        sum(
            float(r["amount_usd"])
            for r in pub_grant_rows
            if r["disclosure_type"] == "foreign_gov_payment" and r.get("amount_usd") is not None
        ),
        2,
    )
    grants_with_amount_usd = sum(1 for r in pub_grant_rows if r.get("amount_usd") is not None)

    disp_breakdown = Counter(
        f"{d.get('disposition')}:{d.get('reason')}" if d.get("reason") else str(d.get("disposition"))
        for d in dispositions_rows
    )

    # 7. Enforce & audit internal enclave permissions (0o700 dir, 0o600 files).
    perm_audit = enforce_internal_permissions(internal_dir)

    # 8. Optional read-only SpicyEntities ct_witness_appearance join coverage audit.
    se_join: dict[str, Any] | None = None
    if spicyentities_cat is not None:
        se_join = audit_spicyentities_join_coverage(
            spicyentities_cat,
            cohort_witness_keys=cohort_wks,
            accepted_witness_keys=accepted_wks,
            career_witness_keys=career_wks,
            grant_witness_keys=grant_wks,
        )

    receipt: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ct_git_commit": prepass._detect_git_commit(),
        "release_id": cohort_meta["release_id"],
        "pdf_text_version": pdf_text_version,
        "cohort": cohort,
        "congress_min": congress_min,
        "congress_max": congress_max,
        "seed": seed,
        "limit": limit,
        "prompt": prompt,
        "schema_version": SCHEMA_VERSION,
        "family": family,
        "model_id": (runner_config or run.config(gemini_model=gemini_model)).model_id_for(family),
        "workers": workers,
        "skip_llm": skip_llm,
        "input_prescrubbed": False,
        "cohort_stats": {
            "prepass_rows_total": cohort_meta["prepass_rows_total"],
            "eligible_in_congress_window": cohort_meta["eligible_in_congress_window"],
            "cohort_matched_before_limit": cohort_meta["cohort_matched_before_limit"],
            "selected_docs": len(cohort_docs),
            "acroform_augmented_docs": acroform_aug_count,
            "packet_windowed_docs": windowed_count,
            "ocr_docs": sum(1 for d in cohort_docs if d.ocr_pages_count > 0),
            "distinct_witness_keys": len(cohort_wks),
            "total_links": total_links,
            "congress_breakdown": dict(sorted(Counter(str(d.congress) for d in cohort_docs).items())),
            "skipped_reasons": cohort_meta["skipped_reasons"],
        },
        **extract_summary,
        "verification_stats": verify_stats,
        "attachment_stats": {
            "dispositions_total": len(dispositions_rows),
            "accepted_at_appearance_links": sum(
                1 for d in dispositions_rows if d.get("disposition") == export_odcs.ACCEPTED_ATTACHMENT_STATUS
            ),
            "accepted_bodies": join_stats["accepted_bodies"],
            "accepted_distinct_witness_keys": len(accepted_wks),
            "attached_verified_claims": join_stats["attached_verified_claims"],
            "disposition_breakdown": dict(sorted(disp_breakdown.items())),
            "excluded_claims": join_stats["excluded_claims"],
        },
        "public_export": {
            "public_dir": str(public_dir),
            "export_receipt_path": str(public_dir / EXPORT_RECEIPT_FILENAME),
            "career_claims_rows": export_receipt["career_claims_rows"],
            "grant_disclosures_rows": export_receipt["grant_disclosures_rows"],
            "career_claims_by_type": export_receipt["career_claims_by_type"],
            "grant_disclosures_by_type": export_receipt["grant_disclosures_by_type"],
            "distinct_witnesses_career_claims": len(career_wks),
            "distinct_witnesses_grant_disclosures": len(grant_wks),
            "distinct_witnesses_public_combined": len(public_wks),
            "grant_disclosures_with_amount_usd": grants_with_amount_usd,
            "federal_grant_contract_total_usd": federal_grant_usd,
            "foreign_gov_payment_total_usd": foreign_payment_usd,
            "pii_leaks_total": (
                export_receipt["pii_audit"]["career_claims"]["total_leaks"]
                + export_receipt["pii_audit"]["grant_disclosures"]["total_leaks"]
            ),
            "pii_gate_passed": export_receipt["pii_audit"]["passed"],
            "spicyentities_org_links": export_receipt["spicyentities_org_links"],
            "internal_dedupe_separation": export_receipt["internal_dedupe_separation"],
            "files": export_receipt["files"],
        },
        "enclave_permissions": perm_audit,
        "runtimes_seconds": {
            "total_wall_s": round(time.time() - t_total0, 2),
            "select_cohort_s": t_sel_s,
            "prepare_docs_s": t_prep_s,
            "extract_llm_s": extract_summary["latency_and_tokens"]["wall_seconds"],
            "verify_s": t_ver_s,
            "attach_s": t_att_s,
            "export_odcs_s": t_exp_s,
        },
    }
    if se_join is not None:
        receipt["spicyentities_join_coverage"] = se_join

    prepass._write_json_atomic(receipt, raw_out / BATCH_RECEIPT_FILENAME, mode=0o644)
    return receipt


# --- CLI ---


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=(
            "Resumable prepass-aware batch witness extraction, verification, appearance attachment, "
            "and fail-closed public ODCS Parquet export."
        )
    )
    ap.add_argument("--prepass-dir", type=Path, default=None, help="Prepass enclave dir containing Parquet outputs.")
    ap.add_argument("--prepass-parquet", type=Path, default=None, help="Explicit path to acroform_prepass*.parquet.")
    ap.add_argument(
        "--acroform-blocks-parquet",
        type=Path,
        default=None,
        help="Explicit path to acroform_rendered_blocks_internal.parquet.",
    )
    ap.add_argument(
        "--internal-dedupe",
        type=Path,
        default=None,
        help="Optional path to internal_dedupe_signals.parquet to audit public separation.",
    )
    ap.add_argument("--release-dir", type=Path, default=None, help="Pinned CT archive release dir.")
    ap.add_argument("--body-text-glob", type=str, default=None, help="body_text Parquet dir or glob.")
    ap.add_argument("--runtime-config", type=Path, default=None, help="DocSpec local runtime.json path for attach.sql.")
    ap.add_argument(
        "--spicyentities-cat",
        type=Path,
        default=None,
        help=(
            "Optional read-only spicyentities-cat dir for deterministic spicyentities_org_id "
            "cross-linking and ct_witness_appearance join coverage audit."
        ),
    )
    ap.add_argument("--out", type=Path, required=True, help="Output root outside git (creates internal/ & public/).")
    ap.add_argument("--cohort", default=DEFAULT_COHORT, choices=COHORT_CHOICES)
    ap.add_argument("--congress-min", type=int, default=DEFAULT_CONGRESS_MIN)
    ap.add_argument("--congress-max", type=int, default=None)
    ap.add_argument("--limit", type=int, default=None, help="Cap cohort size after deterministic ordering.")
    ap.add_argument("--seed", type=str, default=None, help="Optional deterministic hash seed (default: sort by body_sha).")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT, choices=sorted(PROMPTS))
    ap.add_argument("--family", default="gemini", help="Model family (default: gemini; Claude/Opus forbidden).")
    ap.add_argument(
        "--gemini-model",
        default=run.DEFAULT_GEMINI_MODEL,
        help=f"Gemini model via agy_cli (allowed: {run.ALLOWED_GEMINI_MODELS}).",
    )
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--timeout-s", type=float, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--stop-after-failures", type=int, default=DEFAULT_STOP_AFTER_FAILURES)
    ap.add_argument("--stop-after-quota-errors", type=int, default=DEFAULT_STOP_AFTER_QUOTA_ERRORS)
    ap.add_argument("--transient-retries", type=int, default=DEFAULT_TRANSIENT_RETRIES)
    ap.add_argument("--retry-backoff-s", type=float, default=DEFAULT_RETRY_BACKOFF_S)
    ap.add_argument(
        "--skip-llm",
        action="store_true",
        help="Replay verification, attachment, and export from existing internal completions without LLM calls.",
    )
    ap.add_argument("--require-manifest", action="store_true", help="Fail closed if release manifest.json is missing.")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = build_arg_parser()
    args = ap.parse_args(argv)
    receipt = run_batch_extract(
        out_dir=args.out,
        prepass_dir=args.prepass_dir,
        prepass_parquet=args.prepass_parquet,
        acroform_blocks_parquet=args.acroform_blocks_parquet,
        internal_dedupe=args.internal_dedupe,
        release_dir=args.release_dir,
        body_text_glob=args.body_text_glob,
        runtime_config=args.runtime_config,
        spicyentities_cat=args.spicyentities_cat,
        cohort=args.cohort,
        congress_min=args.congress_min,
        congress_max=args.congress_max,
        limit=args.limit,
        seed=args.seed,
        prompt=args.prompt,
        family=args.family,
        gemini_model=args.gemini_model,
        workers=args.workers,
        timeout_s=args.timeout_s,
        stop_after_failures=args.stop_after_failures,
        stop_after_quota_errors=args.stop_after_quota_errors,
        transient_retries=args.transient_retries,
        retry_backoff_s=args.retry_backoff_s,
        skip_llm=args.skip_llm,
        require_manifest=args.require_manifest,
    )
    print(json.dumps(receipt, indent=2, sort_keys=True), flush=True)
    if receipt["extraction_stats"]["aborted_early"]:
        return 2
    if not receipt["public_export"]["pii_gate_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

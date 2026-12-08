"""Reusable incremental zero-LLM corpus pre-pass for congressional witness documents.

    python -m congress_docmeta.witness_claims.prepass all \
        --release-dir /path/to/release \
        --body-text-glob '/path/to/body_text/data/*.parquet' \
        --out /path/to/enclave-out \
        --pdf-cache /path/to/pdf-cache

Packages the proven Stream 3B-0 deterministic pre-pass into a reusable, fail-closed,
incremental CLI and Python module:

1. **Fail-closed enclave guard:** Refuses `--out`, `--pdf-cache`, or `--hmac-key-dir`
   inside any git repository or via symlinks; enforces `0o700` directory modes,
   atomic `tmp -> os.replace` writes born `0o600`, and persistent `0o600`
   `.internal_hmac_key` via `pii.load_or_create_internal_hmac_key()`.
2. **Step 1 — Incremental AcroForm Pre-Pass (`run_acroform_prepass`):**
   - Queries `inputs.POPULATION_SQL` over `--release-dir` and scans pinned `body_text`
     Parquets for target Congresses (`--min-congress 118` default).
   - Carries forward verified rows whose `(body_sha, parser_version)` already have
     `fetch_status == "ok"` (and unchanged `pdf_text_version` / `has_body_text` /
     rendered block hash) without re-fetching or re-parsing.
   - Concurrently downloads missing `.pdf.gz` bodies (`--http-workers 20`, explicit
     `User-Agent`, retry/backoff on transient 5xx/429/network errors, SHA-256 verification,
     single-doc failure isolation, optional read-only `--extra-pdf-cache`), extracts
     AcroForm widgets/tables/checkboxes via multiprocess BSD-3-Clause `pypdf`
     (`--parse-workers`), and runs `acroform.is_explicit_na_disclosure()` +
     `acroform.render_acroform_block()`.
   - Emits deterministic sorted `acroform_prepass.parquet` (`ACROFORM_PREPASS_SCHEMA`,
     ZSTD, `0o600`) and `acroform_rendered_blocks_internal.parquet`
     (`ACROFORM_RENDERED_BLOCKS_SCHEMA`, `audience="internal_evidence_only"`, ZSTD, `0o600`).
3. **Step 2 — Incremental Internal Dedupe Signals (`run_internal_dedupe_prepass`):**
   - Streams eligible non-MoC bio + TTF docs via DuckDB in bounded batches, applies
     `packet.slice_packet` on `>=10pp` packets, joins rendered AcroForm blocks cleanly,
     and runs `pii.extract_internal_dedupe_signals()`.
   - Reuses unchanged `(body_sha, witness_key)` rows ONLY when the prior Parquet carries
     the exact same non-reversible HMAC key fingerprint, `pdf_text_version`,
     `dedupe_parser_version`, and unchanged AcroForm rendered block — forcing clean full
     recomputation if `.internal_hmac_key` rotates (never mixing two HMAC keys).
   - Emits deterministic sorted `internal_dedupe_signals.parquet`
     (`pii.INTERNAL_DEDUPE_SIGNALS_SCHEMA`, `audience="internal_evidence_only"`, ZSTD, `0o600`).
4. **Receipt (`prepass_receipt.json`):** Zero-PII JSON summary recording SHA-256 digests,
   corpus counts, incremental reused vs newly computed counts, explicit N/A vs substantive
   counts, and wall-clock runtimes (`llm_calls=0`, `llm_spend_usd=0.0`).
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import glob
import gzip
import hashlib
import hmac
import http.client
import json
import logging
import multiprocessing
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Mapping, Sequence
import urllib.error
import urllib.request
import zlib

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from pypdf import PdfReader

from . import PDF_TEXT_VERSION, acroform, inputs, packet, pii

ACROFORM_PARSER_VERSION = "pypdf-acroform-prepass@1"
DEDUPE_PARSER_VERSION = "internal-dedupe-prepass@1"

ACROFORM_PREPASS_FILENAME = "acroform_prepass.parquet"
ACROFORM_RENDERED_BLOCKS_FILENAME = "acroform_rendered_blocks_internal.parquet"
INTERNAL_DEDUPE_SIGNALS_FILENAME = "internal_dedupe_signals.parquet"
PREPASS_RECEIPT_FILENAME = "prepass_receipt.json"

DEFAULT_MIN_CONGRESS = 118
DEFAULT_DEDUPE_MIN_CONGRESS = 113
DEFAULT_HTTP_WORKERS = 20
DEFAULT_PARSE_WORKERS = min(8, os.cpu_count() or 1)
DEFAULT_BATCH_SIZE = 512
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_S = 0.5

_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)([^/@\s]+)@")

# Metadata keys persisted in Arrow schema metadata of internal_dedupe_signals.parquet.
_META_AUDIENCE = b"ct_audience"
_META_HMAC_KEY_FP = b"ct_hmac_key_fingerprint"
_META_PDF_TEXT_VERSION = b"ct_pdf_text_version"
_META_DEDUPE_PARSER_VERSION = b"ct_dedupe_parser_version"
_META_ACROFORM_BLOCKS_SHA = b"ct_acroform_blocks_file_sha256"

# Pinned Arrow schema for acroform_prepass.parquet (zero list<null>, zero raw widget PII).
ACROFORM_PREPASS_SCHEMA: pa.Schema = pa.schema(
    [
        ("body_sha", pa.string()),
        ("parser_version", pa.string()),
        ("pdf_text_version", pa.string()),
        ("congress", pa.int32()),
        ("eligible", pa.bool_()),
        ("has_body_text", pa.bool_()),
        ("filename", pa.string()),
        ("document_date", pa.string()),
        ("body_text_pages", pa.int32()),
        ("ocr_pages_count", pa.int32()),
        ("fetch_status", pa.string()),
        ("fetch_error", pa.string()),
        ("pdf_bytes", pa.int64()),
        ("parse_error", pa.string()),
        ("has_acroform", pa.bool_()),
        ("pdf_page_count", pa.int32()),
        ("non_signature_fields_total", pa.int32()),
        ("filled_text_fields", pa.int32()),
        ("checked_buttons", pa.int32()),
        ("unchecked_buttons", pa.int32()),
        ("recovered_non_empty_fields", pa.int32()),
        ("gt_non_empty_fields", pa.int32()),
        ("checkbox_states_recovered_count", pa.int32()),
        ("checkbox_states_recovered", pa.list_(pa.string())),
        ("missing_from_body_text_count", pa.int32()),
        ("has_signature_date", pa.bool_()),
        ("entity_type", pa.string()),
        ("representation", pa.string()),
        ("grant_table_rows", pa.int32()),
        ("foreign_table_rows", pa.int32()),
        ("fiduciary_table_rows", pa.int32()),
        ("other_disclosure_table_rows", pa.int32()),
        ("has_rendered_acroform_block", pa.bool_()),
        ("rendered_acroform_chars", pa.int32()),
        ("rendered_acroform_sha256", pa.string()),
        ("is_explicit_na", pa.bool_()),
        ("na_reason", pa.string()),
        ("acroform_checked", pa.bool_()),
        ("has_substantive_grant", pa.bool_()),
        ("has_substantive_foreign", pa.bool_()),
        ("has_substantive_fiduciary", pa.bool_()),
        ("has_substantive_any", pa.bool_()),
        ("has_substantive_or_other", pa.bool_()),
    ]
)

# Pinned Arrow schema for acroform_rendered_blocks_internal.parquet (strictly internal_evidence_only).
ACROFORM_RENDERED_BLOCKS_SCHEMA: pa.Schema = pa.schema(
    [
        ("audience", pa.string()),
        ("body_sha", pa.string()),
        ("parser_version", pa.string()),
        ("rendered_acroform_block", pa.string()),
        ("rendered_acroform_chars", pa.int32()),
        ("rendered_acroform_sha256", pa.string()),
    ]
)

# Re-export pinned dedupe schema from pii.py for single-source parity.
INTERNAL_DEDUPE_SIGNALS_SCHEMA: pa.Schema = pii.INTERNAL_DEDUPE_SIGNALS_SCHEMA


# --- Security, Enclave Boundary, Permissions & Atomic I/O ---


def hmac_key_fingerprint(hmac_key: bytes) -> str:
    """Compute a non-reversible domain-separated SHA-256 fingerprint of an internal HMAC key."""
    if len(hmac_key) < 16:
        raise ValueError("Internal HMAC key must be at least 16 bytes")
    return hmac.new(hmac_key, b"ct:witness_claims:hmac_key_fingerprint:v1", hashlib.sha256).hexdigest()


def ensure_safe_enclave_dir(path: Path, *, label: str = "output directory") -> Path:
    """Fail-closed enclave directory guard: outside git repos, non-symlink, `0o700` mode.

    Checks both the resolved path (via `acroform._ensure_outside_git_repo`) AND the
    lexical/unresolved ancestors so neither a direct git path nor a symlink into or out
    of a git repository can bypass the boundary.
    """
    raw_in = Path(path)
    if ".." in raw_in.parts:
        raise ValueError(f"Refusing parent-traversal '..' in {label}: {path}")
    raw = raw_in.expanduser()
    if ".." in raw.parts:
        raise ValueError(f"Refusing parent-traversal '..' in {label}: {path}")
    if raw.is_symlink():
        raise ValueError(f"Refusing symlinked {label}: {raw}")

    # Check lexical ancestors as well as resolved ancestors for `.git`.
    lexical_abs = raw.absolute()
    for parent in (lexical_abs, *lexical_abs.parents):
        if (parent / ".git").exists():
            raise ValueError(
                f"Refusing {label} inside a git repository: {raw} (git root: {parent})"
            )

    # Delegate resolved-path check to acroform._ensure_outside_git_repo (catches symlinks into git).
    acroform._ensure_outside_git_repo(raw)

    # Check intermediate path components beneath existing ancestors for symlinks that point into git
    # (already caught above by resolve()) or non-directory targets at the leaf.
    if raw.exists() and not raw.is_dir():
        raise ValueError(f"Refusing non-directory {label}: {raw}")

    raw.mkdir(parents=True, exist_ok=True, mode=0o700)
    if raw.is_symlink():
        raise ValueError(f"Refusing symlinked {label} after creation: {raw}")
    os.chmod(raw, 0o700)
    return raw


def _refuse_symlink_target(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked file: {path}")


def _make_temp_path(target: Path) -> Path:
    return target.with_name(
        f".{target.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
    )


def _write_bytes_atomic(data: bytes, path: Path, *, mode: int = 0o600) -> dict[str, Any]:
    """Atomically write raw bytes to `path` with `0o600` perms (`O_NOFOLLOW`) and `.tmp` cleanup."""
    _refuse_symlink_target(path)
    tmp_path = _make_temp_path(path)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, mode)
        fd_owned = False
        try:
            os.fchmod(fd, mode)
            fh = os.fdopen(fd, "wb")
            fd_owned = True
            with fh:
                fh.write(data)
                fh.flush()
        finally:
            if not fd_owned:
                os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    digest = hashlib.sha256(data).hexdigest()
    actual_mode = oct(stat.S_IMODE(path.stat().st_mode))
    return {
        "path": str(path),
        "bytes": len(data),
        "sha256": digest,
        "mode": actual_mode,
    }


def _write_parquet_atomic(table: pa.Table, path: Path, *, mode: int = 0o600) -> dict[str, Any]:
    """Atomically write a deterministic ZSTD Parquet file born `0o600` (`tmp -> os.replace`)."""
    _refuse_symlink_target(path)
    tmp_path = _make_temp_path(path)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(tmp_path), os.O_RDWR | os.O_CREAT | os.O_EXCL | nofollow, mode)
        fd_owned = False
        try:
            os.fchmod(fd, mode)
            fh = os.fdopen(fd, "wb")
            fd_owned = True
            with fh:
                pq.write_table(
                    table,
                    fh,
                    compression="zstd",
                    compression_level=3,
                    use_dictionary=True,
                    write_statistics=True,
                    write_page_index=True,
                    store_schema=True,
                )
                fh.flush()
        finally:
            if not fd_owned:
                os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    st = path.stat()
    actual_mode = oct(stat.S_IMODE(st.st_mode))
    return {
        "path": str(path),
        "bytes": st.st_size,
        "sha256": _file_sha256(path),
        "mode": actual_mode,
        "rows": table.num_rows,
    }


def _write_json_atomic(payload: Mapping[str, Any], path: Path, *, mode: int = 0o600) -> dict[str, Any]:
    """Atomically write deterministic sorted JSON born `0o600`."""
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return _write_bytes_atomic(encoded, path, mode=mode)


def _file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _detect_git_commit() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        sha = proc.stdout.strip()
        return sha if sha else None
    except Exception:
        return None


# --- Release Verification, Population & Body-Text Streaming Helpers ---


def inspect_and_verify_release(
    release_dir: Path,
    *,
    require_manifest: bool = False,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Verify release Parquet tables against `manifest.json` when present (fail closed on mismatch)."""
    release_dir = Path(release_dir)
    manifest_path = release_dir / "manifest.json"
    required_tables = ("detail", "witnesses", "people")
    optional_tables = ("meetings",)

    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        release_id = manifest.get("release_id")
        files = {f["name"]: f for f in manifest.get("files", [])}
        verified: list[dict[str, Any]] = []
        for t in (*required_tables, *optional_tables):
            fname = f"{t}.parquet"
            path = release_dir / fname
            if t in optional_tables and not path.is_file() and fname not in files:
                continue
            if fname not in files:
                raise ValueError(f"Release manifest missing entry for {fname}: {manifest_path}")
            if not path.is_file():
                raise FileNotFoundError(f"Release table missing: {path}")
            spec = files[fname]
            digest = _file_sha256(path)
            size = path.stat().st_size
            if digest != spec["sha256"] or size != spec["size"]:
                raise ValueError(
                    f"Release table digest/size mismatch for {fname}: "
                    f"expected sha256={spec['sha256']} size={spec['size']}, got sha256={digest} size={size}"
                )
            verified.append(
                {
                    "name": fname,
                    "sha256": digest,
                    "size": size,
                    "rows": int(spec.get("rows", pq.ParquetFile(path).metadata.num_rows)),
                }
            )
        return str(release_id) if release_id is not None else None, verified

    if require_manifest:
        raise FileNotFoundError(f"Required release manifest.json not found: {manifest_path}")

    table_info: list[dict[str, Any]] = []
    for t in (*required_tables, *optional_tables):
        fname = f"{t}.parquet"
        path = release_dir / fname
        if not path.is_file():
            if t in required_tables:
                raise FileNotFoundError(f"Required release table missing: {path}")
            continue
        table_info.append(
            {
                "name": fname,
                "sha256": _file_sha256(path),
                "size": path.stat().st_size,
                "rows": int(pq.ParquetFile(path).metadata.num_rows),
            }
        )
    return None, table_info


def resolve_body_text_files(body_text_glob: str | Path | Sequence[Path]) -> list[Path]:
    """Resolve a Parquet file, directory, glob string, or sequence of Paths to sorted `.parquet` files."""
    if isinstance(body_text_glob, (list, tuple)):
        files = sorted(Path(p) for p in body_text_glob)
    else:
        raw_str = str(body_text_glob)
        candidate = Path(raw_str).expanduser()
        if candidate.is_dir():
            files = sorted(candidate.glob("*.parquet"))
        elif candidate.is_file():
            files = [candidate]
        else:
            files = sorted(Path(p) for p in glob.glob(os.path.expanduser(raw_str), recursive=True))
    files = [p for p in files if p.is_file()]
    if not files:
        raise FileNotFoundError(f"No body_text Parquet files matched: {body_text_glob!r}")
    return files


def _body_sha_sql_expr(schema: pa.Schema, col: str = "body_sha", *, alias: str = "b") -> str:
    field = schema.field(col)
    qualified = f"{alias}.{col}" if alias else col
    if (
        pa.types.is_binary(field.type)
        or pa.types.is_large_binary(field.type)
        or pa.types.is_fixed_size_binary(field.type)
    ):
        return f"lower(hex({qualified}))"
    return f"lower({qualified})"


def _scan_body_text_metadata(
    body_files: Sequence[Path],
    wanted_shas: set[str],
    *,
    pdf_text_version: str,
) -> dict[str, dict[str, int]]:
    """Fast DuckDB metadata scan returning `{body_sha: {text_bytes, pages, ocr_pages}}` without loading texts."""
    if not wanted_shas:
        return {}
    first_schema = pq.ParquetFile(body_files[0]).schema_arrow
    sha_expr = _body_sha_sql_expr(first_schema, "body_sha", alias="b")

    db = duckdb.connect()
    try:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='2GB'")
        wanted_tbl = pa.table({"wanted_sha": sorted(wanted_shas)}, schema=pa.schema([("wanted_sha", pa.string())]))
        db.register("wanted_shas", wanted_tbl)
        file_list = [str(p) for p in body_files]
        sql = f"""
            SELECT
                {sha_expr} AS body_sha_hex,
                strlen(b.text) AS text_bytes,
                len(b.page_offsets) AS pages,
                len(b.ocr_pages) AS ocr_pages
            FROM read_parquet($files) AS b
            INNER JOIN wanted_shas AS w ON {sha_expr} = w.wanted_sha
            WHERE b.parser = 'pdf_text' AND b.parser_version = $ptv
        """
        cur = db.execute(sql, {"files": file_list, "ptv": pdf_text_version})
        found: dict[str, dict[str, int]] = {}
        while True:
            batch = cur.fetchmany(2048)
            if not batch:
                break
            for sha_hex, text_bytes, pages, ocr_pages in batch:
                if sha_hex in found:
                    raise ValueError(f"Duplicate body_text row for body_sha={sha_hex} (version={pdf_text_version})")
                found[sha_hex] = {
                    "text_bytes": int(text_bytes or 0),
                    "pages": int(pages or 0),
                    "ocr_pages": int(ocr_pages or 0),
                }
        return found
    finally:
        db.close()


def _iter_body_texts_batched(
    body_files: Sequence[Path],
    wanted_shas: set[str],
    *,
    pdf_text_version: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
):
    """Stream verified `(body_sha, text, page_offsets, ocr_pages)` rows via DuckDB in bounded batches."""
    if not wanted_shas:
        return
    first_schema = pq.ParquetFile(body_files[0]).schema_arrow
    sha_expr = _body_sha_sql_expr(first_schema, "body_sha", alias="b")
    has_text_sha = "text_sha256" in first_schema.names
    text_sha_expr = _body_sha_sql_expr(first_schema, "text_sha256", alias="b") if has_text_sha else "NULL"

    db = duckdb.connect()
    try:
        db.execute("SET threads=2")
        db.execute("SET memory_limit='2GB'")
        wanted_tbl = pa.table({"wanted_sha": sorted(wanted_shas)}, schema=pa.schema([("wanted_sha", pa.string())]))
        db.register("wanted_shas", wanted_tbl)
        file_list = [str(p) for p in body_files]
        sql = f"""
            SELECT
                {sha_expr} AS body_sha_hex,
                b.text,
                b.page_offsets,
                b.ocr_pages,
                {text_sha_expr} AS text_sha256_hex
            FROM read_parquet($files) AS b
            INNER JOIN wanted_shas AS w ON {sha_expr} = w.wanted_sha
            WHERE b.parser = 'pdf_text' AND b.parser_version = $ptv
        """
        cur = db.execute(sql, {"files": file_list, "ptv": pdf_text_version})
        seen: set[str] = set()
        while True:
            rows = cur.fetchmany(max(1, batch_size))
            if not rows:
                break
            verified_batch: list[tuple[str, str, list[int], list[int]]] = []
            for sha_hex, text, page_offsets, ocr_pages, expected_text_sha in rows:
                if sha_hex in seen:
                    raise ValueError(f"Duplicate body_text row for body_sha={sha_hex} (version={pdf_text_version})")
                seen.add(sha_hex)
                txt = text or ""
                if expected_text_sha is not None:
                    actual_sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
                    if actual_sha != str(expected_text_sha).lower():
                        raise ValueError(
                            f"body_text SHA-256 mismatch for {sha_hex}: "
                            f"expected {expected_text_sha}, got {actual_sha}"
                        )
                offs = [int(x) for x in (page_offsets or ())]
                ocrs = [int(x) for x in (ocr_pages or ())]
                verified_batch.append((sha_hex, txt, offs, ocrs))
            yield verified_batch
    finally:
        db.close()


# --- Step 1: PDF Fetching, Ground-Truth Counting & Multiprocess AcroForm Extraction ---


def _sanitize_error_message(exc: BaseException | str) -> str:
    """Short, PII-free error summary suitable for Parquet/receipt telemetry."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTPError:{exc.code}"
    if isinstance(exc, BaseException):
        name = type(exc).__name__
        raw_msg = str(exc)
    else:
        name = ""
        raw_msg = str(exc)
    msg = re.sub(r"\s+", " ", raw_msg).strip()
    # Scrub URL user:pass@ credentials and any accidental emails/phones/addresses BEFORE truncation.
    msg = _URL_CREDENTIALS_RE.sub(r"\1[REDACTED_CREDENTIALS]@", msg)
    msg = pii.scrub_text(msg).scrubbed_text
    if len(msg) > 160:
        msg = msg[:157] + "..."
    if name:
        return f"{name}: {msg}" if msg else name
    return msg or "Error"


def _check_verified_cached_pdf(path: Path, expected_sha: str, *, allow_unlink_corrupt: bool) -> int | None:
    """Return byte size if `path` is a non-symlink regular file matching `expected_sha`, else None."""
    if path.is_symlink() or not path.is_file():
        return None
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() == expected_sha:
        return len(raw)
    if allow_unlink_corrupt:
        path.unlink(missing_ok=True)
    return None


def fetch_or_reuse_pdf(
    body_sha: str,
    *,
    pdf_cache_dir: Path,
    extra_pdf_cache_dirs: Sequence[Path] = (),
    url_template: str = acroform.DEFAULT_BODY_URL_TEMPLATE,
    user_agent: str = acroform.DEFAULT_USER_AGENT,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
) -> tuple[Path | None, str, int | None, str | None]:
    """Resolve one verified PDF from local cache, read-only extra caches, or `.pdf.gz` HTTP download.

    Returns `(pdf_path, source, pdf_bytes, error_msg)` where `source` is one of:
    `"pdf_cache" | "extra_cache" | "downloaded" | "error"`.
    Never raises on single-document HTTP/network/corrupt-payload errors (isolated per doc).
    """
    sha = body_sha.lower().strip()
    if not _HEX64_RE.fullmatch(sha):
        return None, "error", None, f"ValueError: invalid sha256 {body_sha!r}"

    # 1. Primary writable PDF cache.
    primary_target = pdf_cache_dir / f"{sha}.pdf"
    primary_size = _check_verified_cached_pdf(primary_target, sha, allow_unlink_corrupt=True)
    if primary_size is not None:
        return primary_target, "pdf_cache", primary_size, None

    # 2. Optional read-only extra PDF caches (e.g., canary cache). Never mutated!
    for extra_dir in extra_pdf_cache_dirs:
        candidate = Path(extra_dir) / f"{sha}.pdf"
        extra_size = _check_verified_cached_pdf(candidate, sha, allow_unlink_corrupt=False)
        if extra_size is not None:
            return candidate, "extra_cache", extra_size, None

    # 3. Download gzipped raw PDF with bounded retries on transient 5xx/429/network errors.
    url = url_template.format(prefix=sha[:2], sha=sha)
    attempts = max(1, int(max_retries) + 1)
    last_error: str | None = None
    gz_bytes: bytes | None = None

    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": user_agent})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                gz_bytes = resp.read()
            break
        except urllib.error.HTTPError as exc:
            last_error = _sanitize_error_message(exc)
            if exc.code not in _RETRYABLE_HTTP_CODES or attempt + 1 >= attempts:
                return None, "error", None, last_error
        except (http.client.IncompleteRead, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = _sanitize_error_message(exc)
            if attempt + 1 >= attempts:
                return None, "error", None, last_error
        except Exception as exc:
            return None, "error", None, _sanitize_error_message(exc)

        if retry_backoff_s > 0:
            time.sleep(retry_backoff_s * (2**attempt))

    if gz_bytes is None:
        return None, "error", None, last_error or "UnknownFetchError"

    # Gunzip, verify SHA-256, and persist atomically OUTSIDE the network retry loop.
    try:
        raw = gzip.decompress(gz_bytes)
    except (gzip.BadGzipFile, zlib.error, EOFError, OSError, ValueError) as exc:
        return None, "error", None, _sanitize_error_message(exc)

    actual = hashlib.sha256(raw).hexdigest()
    if actual != sha:
        return None, "error", None, f"SHA256Mismatch: expected {sha[:12]}, got {actual[:12]}"

    try:
        _write_bytes_atomic(raw, primary_target, mode=0o600)
    except Exception as exc:
        return None, "error", None, _sanitize_error_message(exc)
    return primary_target, "downloaded", len(raw), None


def _count_gt_non_empty_fields(pdf_path: Path) -> int:
    """Count non-signature populated AcroForm fields from `pypdf.PdfReader.get_fields()`."""
    try:
        reader = PdfReader(str(pdf_path), strict=False)
        doc_fields = reader.get_fields() or {}
    except Exception:
        return 0
    count = 0
    for fname, fdict in doc_fields.items():
        if not isinstance(fdict, dict):
            continue
        ft_raw = acroform._clean_pdf_obj(fdict.get("/FT"))
        ftype = acroform._field_type_label(ft_raw)
        v_obj = fdict.get("/V")
        if isinstance(v_obj, dict) and str(v_obj.get("/Type") or "") == "/Sig":
            continue
        if ftype == "signature":
            continue
        low_name = str(fname or "").lower()
        if "envelopeid" in low_name or ("signature" in low_name and "date" not in low_name):
            continue
        raw_val = acroform._clean_pdf_obj(v_obj)
        if ftype == "button":
            if acroform._is_checked_state(raw_val):
                count += 1
        elif acroform._norm_ws(raw_val):
            count += 1
    return count


def _parse_error_result(body_sha: str, exc: BaseException | str) -> dict[str, Any]:
    return {
        "body_sha": body_sha,
        "parse_error": _sanitize_error_message(exc),
        "has_acroform": False,
        "pdf_page_count": 0,
        "non_signature_fields_total": 0,
        "filled_text_fields": 0,
        "checked_buttons": 0,
        "unchecked_buttons": 0,
        "recovered_non_empty_fields": 0,
        "gt_non_empty_fields": 0,
        "checkbox_states_recovered_count": 0,
        "checkbox_states_recovered": [],
        "missing_from_body_text_count": 0,
        "has_signature_date": False,
        "entity_type": None,
        "representation": None,
        "grant_table_rows": 0,
        "foreign_table_rows": 0,
        "fiduciary_table_rows": 0,
        "other_disclosure_table_rows": 0,
        "has_rendered_acroform_block": False,
        "rendered_acroform_chars": 0,
        "rendered_acroform_sha256": None,
        "rendered_acroform_block": "",
        "is_explicit_na": False,
        "na_reason": "acroform_parse_error",
        "acroform_checked": False,
        "has_substantive_grant": False,
        "has_substantive_foreign": False,
        "has_substantive_fiduciary": False,
        "has_substantive_any": False,
        "has_substantive_or_other": False,
    }


def _parse_one_pdf_worker(
    task: tuple[str, str, str | None, int | None],
) -> dict[str, Any]:
    """Top-level picklable worker for multiprocess `pypdf` AcroForm extraction."""
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    body_sha, pdf_path_str, body_text, body_text_pages = task
    pdf_path = Path(pdf_path_str)
    try:
        report = acroform.extract_acroform(pdf_path, body_text=body_text)
        if report.parse_error is not None:
            return _parse_error_result(body_sha, report.parse_error)
        eff_pages = body_text_pages if body_text_pages is not None and body_text_pages > 0 else report.page_count
        na_dec = acroform.is_explicit_na_disclosure(body_text or "", report, page_count=eff_pages)
        rendered_block = acroform.render_acroform_block(report) if report.has_acroform else ""
        rendered_sha = hashlib.sha256(rendered_block.encode("utf-8")).hexdigest() if rendered_block else None
        gt_non_empty = _count_gt_non_empty_fields(pdf_path) if report.has_acroform else 0

        grant_rows = sum(1 for r in report.table_rows if r.get("section") == "federal_grants")
        foreign_rows = sum(1 for r in report.table_rows if r.get("section") == "foreign_payments")
        fiduciary_rows = sum(1 for r in report.table_rows if r.get("section") == "fiduciary")
        other_rows = sum(
            1
            for r in report.table_rows
            if r.get("section") not in {"federal_grants", "foreign_payments", "fiduciary"}
        )

        recovered_non_empty = int(report.filled_text_fields + report.checked_buttons)
        has_sub_any = bool(
            na_dec.has_substantive_grant or na_dec.has_substantive_foreign or na_dec.has_substantive_fiduciary
        )
        has_sub_or_other = bool(has_sub_any or na_dec.reason == "acroform_has_substantive_disclosure")

        return {
            "body_sha": body_sha,
            "parse_error": report.parse_error,
            "has_acroform": bool(report.has_acroform),
            "pdf_page_count": int(report.page_count),
            "non_signature_fields_total": int(report.non_signature_fields_total),
            "filled_text_fields": int(report.filled_text_fields),
            "checked_buttons": int(report.checked_buttons),
            "unchecked_buttons": int(report.unchecked_buttons),
            "recovered_non_empty_fields": recovered_non_empty,
            "gt_non_empty_fields": int(gt_non_empty),
            "checkbox_states_recovered_count": len(report.checkbox_states_recovered),
            "checkbox_states_recovered": sorted(set(report.checkbox_states_recovered)),
            "missing_from_body_text_count": len(report.missing_from_body_text),
            "has_signature_date": bool(report.semantic_values.get("signature_date")),
            "entity_type": report.semantic_values.get("entity_type"),
            "representation": report.semantic_values.get("representation"),
            "grant_table_rows": int(grant_rows),
            "foreign_table_rows": int(foreign_rows),
            "fiduciary_table_rows": int(fiduciary_rows),
            "other_disclosure_table_rows": int(other_rows),
            "has_rendered_acroform_block": bool(rendered_block),
            "rendered_acroform_chars": len(rendered_block),
            "rendered_acroform_sha256": rendered_sha,
            "rendered_acroform_block": rendered_block,
            "is_explicit_na": bool(na_dec.is_explicit_na),
            "na_reason": str(na_dec.reason),
            "acroform_checked": bool(na_dec.acroform_checked),
            "has_substantive_grant": bool(na_dec.has_substantive_grant),
            "has_substantive_foreign": bool(na_dec.has_substantive_foreign),
            "has_substantive_fiduciary": bool(na_dec.has_substantive_fiduciary),
            "has_substantive_any": has_sub_any,
            "has_substantive_or_other": has_sub_or_other,
        }
    except Exception as exc:
        return _parse_error_result(body_sha, exc)


def _load_prior_acroform_state(
    prior_dir: Path | None,
    *,
    parser_version: str,
    pdf_text_version: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, str], set[str]]:
    """Load reusable verified rows, version-matched blocks, all prior block hashes, and prior error SHAs."""
    if prior_dir is None:
        return {}, {}, {}, set()
    prepass_path = prior_dir / ACROFORM_PREPASS_FILENAME
    blocks_path = prior_dir / ACROFORM_RENDERED_BLOCKS_FILENAME

    # Load all prior block SHAs regardless of parser_version so diffing catches removals & version bumps.
    prior_blocks_all_shas: dict[str, str] = {}
    prior_blocks_matching: dict[str, dict[str, Any]] = {}
    if blocks_path.is_symlink():
        raise ValueError(f"Refusing symlinked acroform rendered blocks file: {blocks_path}")
    if blocks_path.is_file():
        blk_tbl = pq.read_table(blocks_path)
        for row in blk_tbl.to_pylist():
            if row.get("audience") != pii.CACHE_AUDIENCE:
                continue
            sha = row.get("body_sha")
            blk = row.get("rendered_acroform_block")
            if isinstance(sha, str) and isinstance(blk, str) and blk:
                actual_sha = hashlib.sha256(blk.encode("utf-8")).hexdigest()
                prior_blocks_all_shas[sha] = actual_sha
                if row.get("parser_version") == parser_version and actual_sha == row.get("rendered_acroform_sha256"):
                    prior_blocks_matching[sha] = row

    if not prepass_path.is_file() or prepass_path.is_symlink():
        return {}, prior_blocks_matching, prior_blocks_all_shas, set()

    reusable_rows: dict[str, dict[str, Any]] = {}
    prior_error_shas: set[str] = set()
    tbl = pq.read_table(prepass_path)
    if tbl.schema.remove_metadata() != ACROFORM_PREPASS_SCHEMA:
        return {}, prior_blocks_matching, prior_blocks_all_shas, set()
    for row in tbl.to_pylist():
        sha = row.get("body_sha")
        if not isinstance(sha, str):
            continue
        if row.get("fetch_status") != "ok" or row.get("parse_error") is not None:
            prior_error_shas.add(sha)
            continue
        if row.get("parser_version") != parser_version:
            continue
        if row.get("pdf_text_version") != pdf_text_version:
            continue
        # Fail closed if row claims a rendered block that is missing or corrupted in prior blocks table.
        if row.get("has_rendered_acroform_block"):
            blk_row = prior_blocks_matching.get(sha)
            if blk_row is None or blk_row.get("rendered_acroform_sha256") != row.get("rendered_acroform_sha256"):
                continue
        reusable_rows[sha] = row
    return reusable_rows, prior_blocks_matching, prior_blocks_all_shas, prior_error_shas


def _summarize_acroform_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute exact Stream 3B-0 summary metrics over a list of `acroform_prepass` rows."""
    n = len(rows)
    congress_counts = Counter(str(r["congress"]) for r in rows if r.get("congress") is not None)
    na_reasons = Counter(str(r["na_reason"]) for r in rows if r.get("na_reason"))

    with_acroform = sum(1 for r in rows if r["has_acroform"])
    explicit_na = sum(1 for r in rows if r["is_explicit_na"])
    fetched_ok = sum(1 for r in rows if r["fetch_status"] == "ok")
    fetch_errors = sum(1 for r in rows if r["fetch_status"] != "ok")
    parse_errors = sum(1 for r in rows if r.get("parse_error") is not None)
    ok_no_errors = sum(1 for r in rows if r["fetch_status"] == "ok" and r.get("parse_error") is None)

    false_na_violations = sum(
        1
        for r in rows
        if r["is_explicit_na"]
        and (r["has_substantive_grant"] or r["has_substantive_foreign"] or r["has_substantive_fiduciary"])
    )

    gt_non_empty = sum(int(r["gt_non_empty_fields"]) for r in rows)
    recovered_total = sum(int(r["recovered_non_empty_fields"]) for r in rows)
    recovered_capped = sum(
        min(int(r["recovered_non_empty_fields"]), int(r["gt_non_empty_fields"])) for r in rows
    )
    docs_100pct = sum(
        1
        for r in rows
        if r["has_acroform"] and int(r["recovered_non_empty_fields"]) >= int(r["gt_non_empty_fields"])
    )

    sub_grants = sum(1 for r in rows if r["has_substantive_grant"])
    sub_foreign = sum(1 for r in rows if r["has_substantive_foreign"])
    sub_fiduciary = sum(1 for r in rows if r["has_substantive_fiduciary"])
    sub_any = sum(1 for r in rows if r["has_substantive_any"])
    sub_any_or_other = sum(1 for r in rows if r["has_substantive_or_other"])
    sub_acroform = sum(1 for r in rows if r["has_acroform"] and r["has_substantive_or_other"])
    sub_flat_ocr = sum(1 for r in rows if (not r["has_acroform"]) and r["has_substantive_any"])

    return {
        "congress_breakdown": dict(sorted(congress_counts.items())),
        "docs_100pct_field_recovery": docs_100pct,
        "docs_with_checkbox_states_recovered": sum(
            1 for r in rows if int(r["checkbox_states_recovered_count"]) > 0
        ),
        "docs_with_fiduciary_table_rows": sum(1 for r in rows if int(r["fiduciary_table_rows"]) > 0),
        "docs_with_foreign_table_rows": sum(1 for r in rows if int(r["foreign_table_rows"]) > 0),
        "docs_with_grant_table_rows": sum(1 for r in rows if int(r["grant_table_rows"]) > 0),
        "docs_with_rendered_acroform_block": sum(1 for r in rows if r["has_rendered_acroform_block"]),
        "docs_with_signature_date": sum(1 for r in rows if r["has_signature_date"]),
        "docs_with_values_missing_from_body_text": sum(
            1 for r in rows if int(r["missing_from_body_text_count"]) > 0
        ),
        "explicit_na_count": explicit_na,
        "explicit_na_pct": round(100.0 * explicit_na / n, 2) if n else 0.0,
        "false_na_violations": false_na_violations,
        "fetch_errors": fetch_errors,
        "fetched_and_verified_ok": fetched_ok,
        "field_recovery_rate_pct": round(100.0 * recovered_capped / gt_non_empty, 2) if gt_non_empty else 0.0,
        "gt_non_empty_fields": gt_non_empty,
        "na_reason_breakdown": dict(sorted(na_reasons.items())),
        "non_na_remaining_for_llm": n - explicit_na,
        "ok_no_errors": ok_no_errors,
        "parse_errors": parse_errors,
        "recovered_non_empty_fields_vs_gt_capped": recovered_capped,
        "substantive_acroform_docs": sub_acroform,
        "substantive_any_grant_foreign_fiduciary": sub_any,
        "substantive_any_or_acroform_other": sub_any_or_other,
        "substantive_any_pct": round(100.0 * sub_any / n, 2) if n else 0.0,
        "substantive_fiduciary_docs": sub_fiduciary,
        "substantive_flattened_or_ocr_docs": sub_flat_ocr,
        "substantive_foreign_docs": sub_foreign,
        "substantive_grants_docs": sub_grants,
        "total_checked_buttons": sum(int(r["checked_buttons"]) for r in rows),
        "total_distinct_body_sha": n,
        "total_fiduciary_table_rows": sum(int(r["fiduciary_table_rows"]) for r in rows),
        "total_filled_text_fields": sum(int(r["filled_text_fields"]) for r in rows),
        "total_foreign_table_rows": sum(int(r["foreign_table_rows"]) for r in rows),
        "total_grant_table_rows": sum(int(r["grant_table_rows"]) for r in rows),
        "total_non_sig_fields": sum(int(r["non_signature_fields_total"]) for r in rows),
        "total_other_disclosure_table_rows": sum(int(r["other_disclosure_table_rows"]) for r in rows),
        "total_recovered_non_empty_fields": recovered_total,
        "total_rendered_acroform_chars": sum(int(r["rendered_acroform_chars"]) for r in rows),
        "total_widget_values_missing_from_body_text": sum(
            int(r["missing_from_body_text_count"]) for r in rows
        ),
        "with_acroform": with_acroform,
        "with_acroform_pct": round(100.0 * with_acroform / n, 2) if n else 0.0,
    }


def _aggregate_ttf_targets(
    pop_rows: Sequence[Mapping[str, Any]],
    body_meta: Mapping[str, Mapping[str, int]],
    *,
    min_congress: int,
    max_congress: int | None,
) -> dict[str, dict[str, Any]]:
    """Aggregate population rows into one deterministic target record per distinct TTF `body_sha`."""
    targets: dict[str, dict[str, Any]] = {}
    for r in pop_rows:
        if r.get("kind") != "ttf":
            continue
        raw_sha = r.get("body_sha")
        if not isinstance(raw_sha, str) or not _HEX64_RE.fullmatch(raw_sha.lower()):
            continue
        cong = r.get("congress")
        if cong is None or int(cong) < min_congress:
            continue
        if max_congress is not None and int(cong) > max_congress:
            continue
        sha = raw_sha.lower()
        bm = body_meta.get(sha)
        has_bt = bool(bm and bm["text_bytes"] > 0)
        is_elig = bool(has_bt and not r.get("member") and r.get("person_keys"))
        fname = str(r["filename"]) if r.get("filename") is not None else None
        doc_date = str(r["document_date"]) if r.get("document_date") is not None else None

        existing = targets.get(sha)
        if existing is None:
            targets[sha] = {
                "body_sha": sha,
                "congress": int(cong),
                "eligible": is_elig,
                "has_body_text": has_bt,
                "filename": fname,
                "document_date": doc_date,
                "body_text_pages": int(bm["pages"]) if bm is not None else None,
                "ocr_pages_count": int(bm["ocr_pages"]) if bm is not None else None,
            }
        else:
            existing["congress"] = max(existing["congress"], int(cong))
            existing["eligible"] = existing["eligible"] or is_elig
            if fname is not None and (existing["filename"] is None or fname < existing["filename"]):
                existing["filename"] = fname
            if doc_date is not None and (existing["document_date"] is None or doc_date < existing["document_date"]):
                existing["document_date"] = doc_date
    return targets


def run_acroform_prepass(
    *,
    release_dir: Path,
    body_text_glob: str | Path | Sequence[Path],
    out_dir: Path,
    pdf_cache_dir: Path | None = None,
    extra_pdf_cache_dirs: Sequence[Path] = (),
    prior_dir: Path | None = None,
    min_congress: int = DEFAULT_MIN_CONGRESS,
    max_congress: int | None = None,
    pdf_text_version: str = PDF_TEXT_VERSION,
    parser_version: str = ACROFORM_PARSER_VERSION,
    http_workers: int = DEFAULT_HTTP_WORKERS,
    parse_workers: int = DEFAULT_PARSE_WORKERS,
    url_template: str = acroform.DEFAULT_BODY_URL_TEMPLATE,
    user_agent: str = acroform.DEFAULT_USER_AGENT,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    population_rows: Sequence[Mapping[str, Any]] | None = None,
    body_meta: Mapping[str, Mapping[str, int]] | None = None,
) -> dict[str, Any]:
    """Run Step 1: incremental AcroForm widget/checkbox pre-pass over target-Congress TTF PDFs."""
    t_start = time.monotonic()
    out_dir = ensure_safe_enclave_dir(Path(out_dir), label="--out directory")
    resolved_pdf_cache = pdf_cache_dir if pdf_cache_dir is not None else acroform.default_pdf_cache_dir()
    resolved_pdf_cache = ensure_safe_enclave_dir(Path(resolved_pdf_cache), label="--pdf-cache directory")

    body_files = resolve_body_text_files(body_text_glob)
    pop = list(population_rows) if population_rows is not None else inputs.population(Path(release_dir)).to_pylist()

    if body_meta is None:
        ttf_shas = {
            r["body_sha"].lower()
            for r in pop
            if r.get("kind") == "ttf"
            and isinstance(r.get("body_sha"), str)
            and _HEX64_RE.fullmatch(r["body_sha"].lower())
            and r.get("congress") is not None
            and int(r["congress"]) >= min_congress
            and (max_congress is None or int(r["congress"]) <= max_congress)
        }
        body_meta = _scan_body_text_metadata(body_files, ttf_shas, pdf_text_version=pdf_text_version)

    targets = _aggregate_ttf_targets(pop, body_meta, min_congress=min_congress, max_congress=max_congress)
    effective_prior_dir = Path(prior_dir).expanduser() if prior_dir is not None else out_dir
    prior_rows, prior_blocks, prior_blocks_all_shas, prior_error_shas = _load_prior_acroform_state(
        effective_prior_dir,
        parser_version=parser_version,
        pdf_text_version=pdf_text_version,
    )

    reused_rows: dict[str, dict[str, Any]] = {}
    reused_blocks: dict[str, dict[str, Any]] = {}
    to_compute_shas: list[str] = []

    for sha in sorted(targets):
        meta = targets[sha]
        prior = prior_rows.get(sha)
        if (
            prior is not None
            and bool(prior.get("has_body_text")) == bool(meta["has_body_text"])
            and prior.get("body_text_pages") == meta["body_text_pages"]
        ):
            carried = dict(prior)
            # Refresh current release metadata columns cleanly without re-fetching PDFs.
            carried["congress"] = meta["congress"]
            carried["eligible"] = meta["eligible"]
            carried["has_body_text"] = meta["has_body_text"]
            carried["filename"] = meta["filename"]
            carried["document_date"] = meta["document_date"]
            carried["body_text_pages"] = meta["body_text_pages"]
            carried["ocr_pages_count"] = meta["ocr_pages_count"]
            carried["parser_version"] = parser_version
            carried["pdf_text_version"] = pdf_text_version
            reused_rows[sha] = carried
            if carried["has_rendered_acroform_block"] and sha in prior_blocks:
                reused_blocks[sha] = dict(prior_blocks[sha])
        else:
            to_compute_shas.append(sha)

    # Fetch missing PDFs concurrently with bounded workers and single-doc failure isolation.
    t_fetch0 = time.monotonic()
    fetched_paths: dict[str, Path] = {}
    fetched_sizes: dict[str, int] = {}
    fetch_errors: dict[str, str] = {}
    source_counts: Counter[str] = Counter()
    error_breakdown: Counter[str] = Counter()

    if to_compute_shas:
        workers = max(1, min(int(http_workers), len(to_compute_shas)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fut_to_sha = {
                pool.submit(
                    fetch_or_reuse_pdf,
                    sha,
                    pdf_cache_dir=resolved_pdf_cache,
                    extra_pdf_cache_dirs=extra_pdf_cache_dirs,
                    url_template=url_template,
                    user_agent=user_agent,
                    timeout_s=timeout_s,
                    max_retries=max_retries,
                    retry_backoff_s=retry_backoff_s,
                ): sha
                for sha in to_compute_shas
            }
            for fut in as_completed(fut_to_sha):
                sha = fut_to_sha[fut]
                pdf_path, source, pdf_bytes, err = fut.result()
                source_counts[source] += 1
                if pdf_path is not None and err is None:
                    fetched_paths[sha] = pdf_path
                    fetched_sizes[sha] = int(pdf_bytes or 0)
                else:
                    msg = err or "UnknownFetchError"
                    fetch_errors[sha] = msg
                    error_breakdown[msg.split(":", 1)[0]] += 1
    fetch_elapsed = time.monotonic() - t_fetch0

    # Stream body_text ONLY for newly fetched bodies that have pinned body_text.
    t_parse0 = time.monotonic()
    fresh_texts: dict[str, str] = {}
    text_shas_needed = {sha for sha in fetched_paths if targets[sha]["has_body_text"]}
    if text_shas_needed:
        for batch in _iter_body_texts_batched(
            body_files, text_shas_needed, pdf_text_version=pdf_text_version
        ):
            for sha_hex, txt, _, _ in batch:
                fresh_texts[sha_hex] = txt

    parse_tasks: list[tuple[str, str, str | None, int | None]] = [
        (
            sha,
            str(fetched_paths[sha]),
            fresh_texts.get(sha) if targets[sha]["has_body_text"] else None,
            targets[sha]["body_text_pages"],
        )
        for sha in sorted(fetched_paths)
    ]

    parsed_by_sha: dict[str, dict[str, Any]] = {}
    if parse_tasks:
        eff_parse_workers = max(1, min(int(parse_workers), len(parse_tasks)))
        if eff_parse_workers == 1 or len(parse_tasks) <= 2:
            for task in parse_tasks:
                res = _parse_one_pdf_worker(task)
                parsed_by_sha[res["body_sha"]] = res
        else:
            mp_ctx = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(max_workers=eff_parse_workers, mp_context=mp_ctx) as pool:
                fut_map = {pool.submit(_parse_one_pdf_worker, task): task[0] for task in parse_tasks}
                for fut in as_completed(fut_map):
                    sha = fut_map[fut]
                    try:
                        res = fut.result()
                    except Exception as exc:
                        res = _parse_error_result(sha, exc)
                    parsed_by_sha[sha] = res
    parse_elapsed = time.monotonic() - t_parse0

    # Assemble deterministic sorted output tables.
    final_rows: list[dict[str, Any]] = []
    final_blocks: list[dict[str, Any]] = []

    for sha in sorted(targets):
        if sha in reused_rows:
            final_rows.append(reused_rows[sha])
            if sha in reused_blocks:
                final_blocks.append(reused_blocks[sha])
            continue

        meta = targets[sha]
        if sha in fetch_errors:
            final_rows.append(
                {
                    "body_sha": sha,
                    "parser_version": parser_version,
                    "pdf_text_version": pdf_text_version,
                    "congress": meta["congress"],
                    "eligible": meta["eligible"],
                    "has_body_text": meta["has_body_text"],
                    "filename": meta["filename"],
                    "document_date": meta["document_date"],
                    "body_text_pages": meta["body_text_pages"],
                    "ocr_pages_count": meta["ocr_pages_count"],
                    "fetch_status": "fetch_error",
                    "fetch_error": fetch_errors[sha],
                    "pdf_bytes": None,
                    "parse_error": None,
                    "has_acroform": False,
                    "pdf_page_count": 0,
                    "non_signature_fields_total": 0,
                    "filled_text_fields": 0,
                    "checked_buttons": 0,
                    "unchecked_buttons": 0,
                    "recovered_non_empty_fields": 0,
                    "gt_non_empty_fields": 0,
                    "checkbox_states_recovered_count": 0,
                    "checkbox_states_recovered": [],
                    "missing_from_body_text_count": 0,
                    "has_signature_date": False,
                    "entity_type": None,
                    "representation": None,
                    "grant_table_rows": 0,
                    "foreign_table_rows": 0,
                    "fiduciary_table_rows": 0,
                    "other_disclosure_table_rows": 0,
                    "has_rendered_acroform_block": False,
                    "rendered_acroform_chars": 0,
                    "rendered_acroform_sha256": None,
                    "is_explicit_na": False,
                    "na_reason": "acroform_not_inspected",
                    "acroform_checked": False,
                    "has_substantive_grant": False,
                    "has_substantive_foreign": False,
                    "has_substantive_fiduciary": False,
                    "has_substantive_any": False,
                    "has_substantive_or_other": False,
                }
            )
            continue

        parsed = parsed_by_sha[sha]
        rendered_block = parsed["rendered_acroform_block"]

        row_dict = {
            "body_sha": sha,
            "parser_version": parser_version,
            "pdf_text_version": pdf_text_version,
            "congress": meta["congress"],
            "eligible": meta["eligible"],
            "has_body_text": meta["has_body_text"],
            "filename": meta["filename"],
            "document_date": meta["document_date"],
            "body_text_pages": meta["body_text_pages"],
            "ocr_pages_count": meta["ocr_pages_count"],
            "fetch_status": "ok",
            "fetch_error": None,
            "pdf_bytes": fetched_sizes[sha],
            "parse_error": parsed["parse_error"],
            "has_acroform": parsed["has_acroform"],
            "pdf_page_count": parsed["pdf_page_count"],
            "non_signature_fields_total": parsed["non_signature_fields_total"],
            "filled_text_fields": parsed["filled_text_fields"],
            "checked_buttons": parsed["checked_buttons"],
            "unchecked_buttons": parsed["unchecked_buttons"],
            "recovered_non_empty_fields": parsed["recovered_non_empty_fields"],
            "gt_non_empty_fields": parsed["gt_non_empty_fields"],
            "checkbox_states_recovered_count": parsed["checkbox_states_recovered_count"],
            "checkbox_states_recovered": parsed["checkbox_states_recovered"],
            "missing_from_body_text_count": parsed["missing_from_body_text_count"],
            "has_signature_date": parsed["has_signature_date"],
            "entity_type": parsed["entity_type"],
            "representation": parsed["representation"],
            "grant_table_rows": parsed["grant_table_rows"],
            "foreign_table_rows": parsed["foreign_table_rows"],
            "fiduciary_table_rows": parsed["fiduciary_table_rows"],
            "other_disclosure_table_rows": parsed["other_disclosure_table_rows"],
            "has_rendered_acroform_block": parsed["has_rendered_acroform_block"],
            "rendered_acroform_chars": parsed["rendered_acroform_chars"],
            "rendered_acroform_sha256": parsed["rendered_acroform_sha256"],
            "is_explicit_na": parsed["is_explicit_na"],
            "na_reason": parsed["na_reason"],
            "acroform_checked": parsed["acroform_checked"],
            "has_substantive_grant": parsed["has_substantive_grant"],
            "has_substantive_foreign": parsed["has_substantive_foreign"],
            "has_substantive_fiduciary": parsed["has_substantive_fiduciary"],
            "has_substantive_any": parsed["has_substantive_any"],
            "has_substantive_or_other": parsed["has_substantive_or_other"],
        }
        final_rows.append(row_dict)
        if rendered_block:
            final_blocks.append(
                {
                    "audience": pii.CACHE_AUDIENCE,
                    "body_sha": sha,
                    "parser_version": parser_version,
                    "rendered_acroform_block": rendered_block,
                    "rendered_acroform_chars": len(rendered_block),
                    "rendered_acroform_sha256": parsed["rendered_acroform_sha256"],
                }
            )

    final_blocks_shas = {row["body_sha"]: row["rendered_acroform_sha256"] for row in final_blocks}
    changed_acroform_body_shas = {
        sha
        for sha in set(prior_blocks_all_shas) | set(final_blocks_shas)
        if prior_blocks_all_shas.get(sha) != final_blocks_shas.get(sha)
    }

    prepass_table = pa.Table.from_pylist(final_rows, schema=ACROFORM_PREPASS_SCHEMA)
    blocks_table = pa.Table.from_pylist(final_blocks, schema=ACROFORM_RENDERED_BLOCKS_SCHEMA)

    prepass_path = out_dir / ACROFORM_PREPASS_FILENAME
    blocks_path = out_dir / ACROFORM_RENDERED_BLOCKS_FILENAME
    prepass_file_info = _write_parquet_atomic(prepass_table, prepass_path, mode=0o600)
    blocks_file_info = _write_parquet_atomic(blocks_table, blocks_path, mode=0o600)

    total_pdf_bytes = sum(int(r["pdf_bytes"]) for r in final_rows if r.get("pdf_bytes") is not None)
    all_summary = _summarize_acroform_rows(final_rows)
    eligible_summary = _summarize_acroform_rows([r for r in final_rows if r["eligible"]])

    retried_prior_errors = sum(1 for sha in to_compute_shas if sha in prior_error_shas)
    incremental_stats = {
        "reused_from_prior": len(reused_rows),
        "newly_computed": len(to_compute_shas),
        "retried_prior_errors": retried_prior_errors,
    }
    all_summary["incremental"] = dict(incremental_stats)

    total_elapsed = time.monotonic() - t_start
    return {
        "acroform_prepass_all": all_summary,
        "acroform_prepass_eligible": eligible_summary,
        "incremental": incremental_stats,
        "changed_acroform_body_shas": sorted(changed_acroform_body_shas),
        "pdf_fetch_cache_stats": {
            "fetch_error_breakdown": dict(sorted(error_breakdown.items())),
            "fetch_errors_count": len(fetch_errors),
            "freshly_downloaded_and_verified": int(source_counts.get("downloaded", 0)),
            "reused_from_extra_cache": int(source_counts.get("extra_cache", 0)),
            "reused_from_pdf_cache": int(source_counts.get("pdf_cache", 0)),
            "reused_from_prior_rows": len(reused_rows),
            "total_verified_pdf_bytes": total_pdf_bytes,
            "total_verified_pdf_mb": round(total_pdf_bytes / (1024.0 * 1024.0), 2),
        },
        "outputs": {
            "acroform_prepass_parquet": prepass_file_info,
            "acroform_rendered_blocks_internal_parquet": blocks_file_info,
        },
        "enclave_permissions": {
            "out_dir_mode": oct(stat.S_IMODE(out_dir.stat().st_mode)),
            "pdf_cache_mode": oct(stat.S_IMODE(resolved_pdf_cache.stat().st_mode)),
        },
        "runtimes_seconds": {
            "step1_pdf_fetch_s": round(fetch_elapsed, 3),
            "step1_pypdf_parse_s": round(parse_elapsed, 3),
            "step1_acroform_total_s": round(total_elapsed, 3),
        },
    }


# --- Step 2: Incremental Internal Dedupe Signals ---


def _collect_eligible_dedupe_targets(
    pop_rows: Sequence[Mapping[str, Any]],
    body_meta: Mapping[str, Mapping[str, int]],
    *,
    min_congress: int,
    max_congress: int | None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Return `(kind_by_body_sha, sorted_witness_keys_by_body_sha)` for eligible non-MoC docs."""
    kind_by_body: dict[str, str] = {}
    wks_by_body: dict[str, set[str]] = {}

    for r in pop_rows:
        raw_sha = r.get("body_sha")
        if not isinstance(raw_sha, str) or not _HEX64_RE.fullmatch(raw_sha.lower()):
            continue
        cong = r.get("congress")
        if cong is None or int(cong) < min_congress:
            continue
        if max_congress is not None and int(cong) > max_congress:
            continue
        if r.get("member") or not r.get("person_keys"):
            continue
        sha = raw_sha.lower()
        bm = body_meta.get(sha)
        if not bm or bm["text_bytes"] <= 0:
            continue
        kind = str(r["kind"])
        if sha not in kind_by_body or kind == "bio":
            kind_by_body[sha] = kind
        bucket = wks_by_body.setdefault(sha, set())
        for wk in r.get("witness_keys") or ():
            if wk is not None and str(wk).strip():
                bucket.add(str(wk))

    sorted_wks = {sha: sorted(wks) for sha, wks in wks_by_body.items() if wks}
    kind_by_body = {sha: kind_by_body[sha] for sha in sorted_wks}
    return kind_by_body, sorted_wks


def _load_acroform_blocks(path: Path | None) -> tuple[dict[str, tuple[str, str]], str | None]:
    """Load `{body_sha: (rendered_block, rendered_sha256)}` and file SHA-256 from rendered blocks Parquet.

    Fails closed (`ValueError`) if `path` is a symlink.
    """
    if path is None:
        return {}, None
    if path.is_symlink():
        raise ValueError(f"Refusing symlinked acroform rendered blocks file: {path}")
    if not path.is_file():
        return {}, None
    file_sha = _file_sha256(path)
    tbl = pq.read_table(path)
    blocks: dict[str, tuple[str, str]] = {}
    for row in tbl.to_pylist():
        aud = row.get("audience")
        if aud != pii.CACHE_AUDIENCE:
            raise ValueError(
                f"Expected audience={pii.CACHE_AUDIENCE!r} in {path}, got {aud!r}"
            )
        sha = row.get("body_sha")
        blk = row.get("rendered_acroform_block")
        if isinstance(sha, str) and isinstance(blk, str) and blk:
            actual_blk_sha = hashlib.sha256(blk.encode("utf-8")).hexdigest()
            blocks[sha] = (blk, actual_blk_sha)
    return blocks, file_sha


def _verify_internal_dedupe_privacy_invariants(table: pa.Table) -> None:
    """Fail-closed privacy & schema verification on `internal_dedupe_signals` before writing."""
    if table.schema.remove_metadata() != INTERNAL_DEDUPE_SIGNALS_SCHEMA:
        raise ValueError(
            "internal_dedupe_signals schema drift detected against pii.INTERNAL_DEDUPE_SIGNALS_SCHEMA"
        )
    for field in table.schema:
        if pa.types.is_null(field.type) or (
            pa.types.is_list(field.type) and pa.types.is_null(field.type.value_type)
        ):
            raise ValueError(f"Forbidden null/list<null> type in internal_dedupe_signals column {field.name!r}")

    for row in table.to_pylist():
        if row["audience"] != pii.CACHE_AUDIENCE:
            raise ValueError(f"Invalid audience in internal_dedupe_signals: {row['audience']!r}")
        for dom in row["work_email_domains"]:
            if "@" in dom or dom.lower() in pii.CONSUMER_EMAIL_DOMAINS:
                raise ValueError(f"Privacy invariant violation in work_email_domains: {dom!r}")
        for col in ("email_hmacs", "phone_hmacs", "address_hmacs"):
            for h in row[col]:
                if not _HEX64_RE.fullmatch(h):
                    raise ValueError(f"Privacy invariant violation: non-HMAC value in {col}")


def _summarize_dedupe_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    acroform_blocks_joined_docs: int,
    acroform_lift_docs: Mapping[str, int],
    packet_windowed_docs: int,
    reused_rows_count: int,
    newly_computed_rows_count: int,
    reuse_reason: str,
    key_fingerprint: str,
) -> dict[str, Any]:
    """Compute Stream 3B-0 summary statistics for `internal_dedupe_signals.parquet` (zero PII)."""
    unique_bodies: dict[str, Mapping[str, Any]] = {}
    wk_flags: dict[str, set[str]] = {}
    distinct_emails: set[str] = set()
    distinct_phones: set[str] = set()
    distinct_addrs: set[str] = set()
    distinct_domains: set[str] = set()
    distinct_cities: set[str] = set()
    distinct_orcids: set[str] = set()
    distinct_bars: set[str] = set()

    for r in rows:
        sha = r["body_sha"]
        if sha not in unique_bodies:
            unique_bodies[sha] = r
        wk = r["witness_key"]
        flags = wk_flags.setdefault(wk, set())
        if r["email_hmacs"]:
            flags.add("email_hmac")
            distinct_emails.update(r["email_hmacs"])
        if r["phone_hmacs"]:
            flags.add("phone_hmac")
            distinct_phones.update(r["phone_hmacs"])
        if r["address_hmacs"]:
            flags.add("address_hmac")
            distinct_addrs.update(r["address_hmacs"])
        if r["work_email_domains"]:
            flags.add("work_email_domain")
            distinct_domains.update(r["work_email_domains"])
        if r["work_city_states"]:
            flags.add("work_city_state")
            distinct_cities.update(r["work_city_states"])
        if r["orcids"]:
            flags.add("orcid")
            distinct_orcids.update(r["orcids"])
        if r["bar_admissions"]:
            flags.add("bar_admission")
            distinct_bars.update(r["bar_admissions"])
        if r["career_years"]:
            flags.add("career_years")
        if r["has_consumer_email"]:
            flags.add("consumer_email")

    bodies = list(unique_bodies.values())
    by_kind = Counter(str(r["kind"]) for r in bodies if r.get("kind"))

    return {
        "acroform_blocks_joined_docs": acroform_blocks_joined_docs,
        "acroform_incremental_signal_lift_docs": {
            "address_hmac": int(acroform_lift_docs.get("address_hmac", 0)),
            "any_contact_or_city": int(acroform_lift_docs.get("any_contact_or_city", 0)),
            "email_hmac": int(acroform_lift_docs.get("email_hmac", 0)),
            "phone_hmac": int(acroform_lift_docs.get("phone_hmac", 0)),
            "work_city_state": int(acroform_lift_docs.get("work_city_state", 0)),
        },
        "audience": pii.CACHE_AUDIENCE,
        "distinct_address_hmacs": len(distinct_addrs),
        "distinct_bar_admissions": len(distinct_bars),
        "distinct_email_hmacs": len(distinct_emails),
        "distinct_orcids": len(distinct_orcids),
        "distinct_phone_hmacs": len(distinct_phones),
        "distinct_witness_keys": len(wk_flags),
        "distinct_work_city_states": len(distinct_cities),
        "distinct_work_email_domains": len(distinct_domains),
        "docs_with_address_hmac": sum(1 for r in bodies if r["address_hmacs"]),
        "docs_with_bar_admission": sum(1 for r in bodies if r["bar_admissions"]),
        "docs_with_career_years": sum(1 for r in bodies if r["career_years"]),
        "docs_with_consumer_email": sum(1 for r in bodies if r["has_consumer_email"]),
        "docs_with_dob_flag": sum(1 for r in bodies if r["has_dob"]),
        "docs_with_email_hmac": sum(1 for r in bodies if r["email_hmacs"]),
        "docs_with_orcid": sum(1 for r in bodies if r["orcids"]),
        "docs_with_phone_hmac": sum(1 for r in bodies if r["phone_hmacs"]),
        "docs_with_ssn_flag": sum(1 for r in bodies if r["has_ssn"]),
        "docs_with_work_city_state": sum(1 for r in bodies if r["work_city_states"]),
        "docs_with_work_email_domain": sum(1 for r in bodies if r["work_email_domains"]),
        "hmac_key_fingerprint": key_fingerprint,
        "incremental": {
            "hmac_key_fingerprint": key_fingerprint,
            "newly_computed_rows": newly_computed_rows_count,
            "reuse_reason": reuse_reason,
            "reused_from_prior_rows": reused_rows_count,
        },
        "packet_windowed_ge10pp_docs": packet_windowed_docs,
        "privacy_invariants_passed": True,
        "rows_body_witness_pairs": len(rows),
        "unique_bodies": len(bodies),
        "unique_bodies_by_kind": dict(sorted(by_kind.items())),
        "witness_keys_with_address_hmac": sum(1 for f in wk_flags.values() if "address_hmac" in f),
        "witness_keys_with_bar_admission": sum(1 for f in wk_flags.values() if "bar_admission" in f),
        "witness_keys_with_career_years": sum(1 for f in wk_flags.values() if "career_years" in f),
        "witness_keys_with_consumer_email": sum(1 for f in wk_flags.values() if "consumer_email" in f),
        "witness_keys_with_email_hmac": sum(1 for f in wk_flags.values() if "email_hmac" in f),
        "witness_keys_with_orcid": sum(1 for f in wk_flags.values() if "orcid" in f),
        "witness_keys_with_phone_hmac": sum(1 for f in wk_flags.values() if "phone_hmac" in f),
        "witness_keys_with_work_city_state": sum(1 for f in wk_flags.values() if "work_city_state" in f),
        "witness_keys_with_work_email_domain": sum(1 for f in wk_flags.values() if "work_email_domain" in f),
    }


def run_internal_dedupe_prepass(
    *,
    release_dir: Path,
    body_text_glob: str | Path | Sequence[Path],
    out_dir: Path,
    acroform_blocks_path: Path | None = None,
    prior_dir: Path | None = None,
    hmac_key_dir: Path | None = None,
    min_congress: int = DEFAULT_DEDUPE_MIN_CONGRESS,
    max_congress: int | None = None,
    pdf_text_version: str = PDF_TEXT_VERSION,
    dedupe_parser_version: str = DEDUPE_PARSER_VERSION,
    batch_size: int = DEFAULT_BATCH_SIZE,
    invalidate_body_shas: set[str] | None = None,
    prior_acroform_blocks_snapshot: tuple[Mapping[str, tuple[str, str]], str] | None = None,
    population_rows: Sequence[Mapping[str, Any]] | None = None,
    body_meta: Mapping[str, Mapping[str, int]] | None = None,
) -> dict[str, Any]:
    """Run Step 2: incremental internal-only dedupe signal extraction with HMAC key-fingerprint safety."""
    t_start = time.monotonic()
    out_dir = ensure_safe_enclave_dir(Path(out_dir), label="--out directory")
    resolved_key_dir = (
        ensure_safe_enclave_dir(Path(hmac_key_dir), label="--hmac-key-dir directory")
        if hmac_key_dir is not None
        else out_dir
    )
    hmac_key = pii.load_or_create_internal_hmac_key(resolved_key_dir)
    key_path = resolved_key_dir / ".internal_hmac_key"
    key_mode = oct(stat.S_IMODE(key_path.stat().st_mode))
    current_key_fp = hmac_key_fingerprint(hmac_key)

    body_files = resolve_body_text_files(body_text_glob)
    pop = list(population_rows) if population_rows is not None else inputs.population(Path(release_dir)).to_pylist()

    if body_meta is None:
        all_shas = {
            r["body_sha"].lower()
            for r in pop
            if isinstance(r.get("body_sha"), str)
            and _HEX64_RE.fullmatch(r["body_sha"].lower())
            and r.get("congress") is not None
            and int(r["congress"]) >= min_congress
            and (max_congress is None or int(r["congress"]) <= max_congress)
            and not r.get("member")
            and r.get("person_keys")
        }
        body_meta = _scan_body_text_metadata(body_files, all_shas, pdf_text_version=pdf_text_version)

    kind_by_body, wks_by_body = _collect_eligible_dedupe_targets(
        pop, body_meta, min_congress=min_congress, max_congress=max_congress
    )
    target_pairs: set[tuple[str, str]] = {
        (sha, wk) for sha, wks in wks_by_body.items() for wk in wks
    }

    resolved_blocks_path = (
        Path(acroform_blocks_path).expanduser()
        if acroform_blocks_path is not None
        else (out_dir / ACROFORM_RENDERED_BLOCKS_FILENAME)
    )
    if resolved_blocks_path.is_symlink():
        raise ValueError(f"Refusing symlinked acroform rendered blocks file: {resolved_blocks_path}")
    acroform_blocks, blocks_file_sha = _load_acroform_blocks(
        resolved_blocks_path if resolved_blocks_path.is_file() else None
    )

    # Incremental reuse with strict fail-closed HMAC key fingerprint & AcroForm blocks verification.
    effective_prior_dir = Path(prior_dir).expanduser() if prior_dir is not None else out_dir
    prior_dedupe_path = effective_prior_dir / INTERNAL_DEDUPE_SIGNALS_FILENAME
    reused_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    reuse_reason = "no_prior"

    if prior_dedupe_path.is_file() and not prior_dedupe_path.is_symlink():
        pf = pq.ParquetFile(prior_dedupe_path)
        meta = pf.schema_arrow.metadata or {}
        prior_fp_bytes = meta.get(_META_HMAC_KEY_FP)
        prior_ptv_bytes = meta.get(_META_PDF_TEXT_VERSION)
        prior_dpv_bytes = meta.get(_META_DEDUPE_PARSER_VERSION)
        prior_blocks_sha_bytes = meta.get(_META_ACROFORM_BLOCKS_SHA)

        current_fp_bytes = current_key_fp.encode("ascii")
        current_ptv_bytes = pdf_text_version.encode("ascii")
        current_dpv_bytes = dedupe_parser_version.encode("ascii")
        current_blocks_sha_bytes = (blocks_file_sha or "").encode("ascii")

        # Cross-check receipt if present next to prior Parquet (fail closed on conflict, symlink, or corrupt JSON).
        receipt_fp_conflict = False
        prior_receipt_path = effective_prior_dir / PREPASS_RECEIPT_FILENAME
        if prior_receipt_path.is_symlink():
            receipt_fp_conflict = True
        elif prior_receipt_path.is_file():
            try:
                rc = json.loads(prior_receipt_path.read_text(encoding="utf-8"))
                if not isinstance(rc, dict):
                    receipt_fp_conflict = True
                else:
                    rc_fp = (rc.get("internal_dedupe_signals") or {}).get("hmac_key_fingerprint")
                    if rc_fp is not None and (
                        not isinstance(rc_fp, str)
                        or not hmac.compare_digest(rc_fp.encode("utf-8"), current_fp_bytes)
                    ):
                        receipt_fp_conflict = True
            except Exception:
                receipt_fp_conflict = True

        if not prior_fp_bytes:
            reuse_reason = "prior_missing_hmac_fingerprint_recompute"
        elif not hmac.compare_digest(prior_fp_bytes, current_fp_bytes) or receipt_fp_conflict:
            reuse_reason = "hmac_key_rotated_recompute"
        elif prior_ptv_bytes != current_ptv_bytes:
            reuse_reason = "pdf_text_version_changed_recompute"
        elif prior_dpv_bytes != current_dpv_bytes:
            reuse_reason = "dedupe_parser_version_changed_recompute"
        elif prior_blocks_sha_bytes is None:
            reuse_reason = "acroform_blocks_changed_recompute"
        else:
            invalid_shas: set[str] = set(invalidate_body_shas or ())
            can_reuse_prior = True

            if prior_blocks_sha_bytes != current_blocks_sha_bytes:
                # Selective per-doc invalidation is permitted ONLY when we hold the exact prior
                # rendered-blocks map whose file SHA matches `prior_blocks_sha_bytes`.
                verified_prior_blocks_map: Mapping[str, tuple[str, str]] | None = None
                if prior_acroform_blocks_snapshot is not None:
                    snap_map, snap_sha = prior_acroform_blocks_snapshot
                    if hmac.compare_digest(snap_sha.encode("ascii"), prior_blocks_sha_bytes):
                        verified_prior_blocks_map = snap_map
                if verified_prior_blocks_map is None and effective_prior_dir.resolve() != out_dir.resolve():
                    prior_blk_path = effective_prior_dir / ACROFORM_RENDERED_BLOCKS_FILENAME
                    prior_blk_map, prior_blk_sha = _load_acroform_blocks(
                        prior_blk_path if (prior_blk_path.is_file() or prior_blk_path.is_symlink()) else None
                    )
                    if hmac.compare_digest((prior_blk_sha or "").encode("ascii"), prior_blocks_sha_bytes):
                        verified_prior_blocks_map = prior_blk_map

                if verified_prior_blocks_map is None:
                    # Fail closed: prior blocks snapshot does not match prior dedupe provenance -> recompute all!
                    reuse_reason = "acroform_blocks_changed_recompute"
                    can_reuse_prior = False
                else:
                    for sha in set(acroform_blocks) | set(verified_prior_blocks_map):
                        cur_h = acroform_blocks[sha][1] if sha in acroform_blocks else None
                        old_h = verified_prior_blocks_map[sha][1] if sha in verified_prior_blocks_map else None
                        if cur_h != old_h:
                            invalid_shas.add(sha)

            if can_reuse_prior:
                reuse_reason = "reused_matching_hmac_key"
                prior_tbl = pf.read()
                if prior_tbl.schema.remove_metadata() == INTERNAL_DEDUPE_SIGNALS_SCHEMA:
                    for row in prior_tbl.to_pylist():
                        pair = (row["body_sha"], row["witness_key"])
                        if pair not in target_pairs:
                            continue
                        if row["body_sha"] in invalid_shas:
                            continue
                        if row.get("audience") != pii.CACHE_AUDIENCE:
                            continue
                        if row.get("kind") != kind_by_body.get(row["body_sha"]):
                            continue
                        reused_by_pair[pair] = row

    bodies_to_compute = {sha for (sha, wk) in target_pairs if (sha, wk) not in reused_by_pair}

    computed_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    packet_windowed_docs = sum(
        1
        for sha in kind_by_body
        if sha not in bodies_to_compute
        and body_meta[sha]["pages"] >= packet.DEFAULT_PACKET_PAGE_THRESHOLD
    )
    acroform_lift: Counter[str] = Counter()

    if bodies_to_compute:
        for batch in _iter_body_texts_batched(
            body_files,
            bodies_to_compute,
            pdf_text_version=pdf_text_version,
            batch_size=batch_size,
        ):
            for sha, raw_text, page_offsets, ocr_pages in batch:
                kind = kind_by_body[sha]
                pkt = packet.slice_packet(raw_text, page_offsets, ocr_pages, kind=kind)
                if pkt.windowed:
                    packet_windowed_docs += 1
                base_text = pkt.text

                blk_entry = acroform_blocks.get(sha)
                if blk_entry is not None:
                    blk_text = blk_entry[0]
                    sig_base = pii.extract_internal_dedupe_signals(
                        base_text,
                        body_sha=sha,
                        hmac_key=hmac_key,
                        witness_key=None,
                        kind=kind,
                    )
                    sig_final = pii.extract_internal_dedupe_signals(
                        base_text + "\n\n" + blk_text,
                        body_sha=sha,
                        hmac_key=hmac_key,
                        witness_key=None,
                        kind=kind,
                    )
                    lifted = False
                    if set(sig_final["email_hmacs"]) - set(sig_base["email_hmacs"]):
                        acroform_lift["email_hmac"] += 1
                        lifted = True
                    if set(sig_final["phone_hmacs"]) - set(sig_base["phone_hmacs"]):
                        acroform_lift["phone_hmac"] += 1
                        lifted = True
                    if set(sig_final["address_hmacs"]) - set(sig_base["address_hmacs"]):
                        acroform_lift["address_hmac"] += 1
                        lifted = True
                    if set(sig_final["work_city_states"]) - set(sig_base["work_city_states"]):
                        acroform_lift["work_city_state"] += 1
                        lifted = True
                    if lifted:
                        acroform_lift["any_contact_or_city"] += 1
                else:
                    sig_final = pii.extract_internal_dedupe_signals(
                        base_text,
                        body_sha=sha,
                        hmac_key=hmac_key,
                        witness_key=None,
                        kind=kind,
                    )

                for wk in wks_by_body[sha]:
                    pair = (sha, wk)
                    if pair not in reused_by_pair:
                        row = dict(sig_final)
                        row["witness_key"] = wk
                        computed_by_pair[pair] = row

    # Deterministic merge sorted by (body_sha, witness_key).
    final_rows: list[dict[str, Any]] = []
    for pair in sorted(target_pairs):
        if pair in reused_by_pair:
            final_rows.append(reused_by_pair[pair])
        elif pair in computed_by_pair:
            final_rows.append(computed_by_pair[pair])
        else:
            raise RuntimeError(f"Eligible body_text vanished during streaming for body_sha={pair[0]}")

    table = pii.internal_dedupe_signals_table(final_rows)
    _verify_internal_dedupe_privacy_invariants(table)

    # Attach deterministic schema-level provenance metadata (preserves exact column schema).
    table = table.replace_schema_metadata(
        {
            _META_AUDIENCE: pii.CACHE_AUDIENCE.encode("ascii"),
            _META_HMAC_KEY_FP: current_key_fp.encode("ascii"),
            _META_PDF_TEXT_VERSION: pdf_text_version.encode("ascii"),
            _META_DEDUPE_PARSER_VERSION: dedupe_parser_version.encode("ascii"),
            _META_ACROFORM_BLOCKS_SHA: (blocks_file_sha or "").encode("ascii"),
        }
    )

    out_path = out_dir / INTERNAL_DEDUPE_SIGNALS_FILENAME
    file_info = _write_parquet_atomic(table, out_path, mode=0o600)

    joined_docs = sum(1 for sha in kind_by_body if sha in acroform_blocks)
    summary = _summarize_dedupe_rows(
        final_rows,
        acroform_blocks_joined_docs=joined_docs,
        acroform_lift_docs=acroform_lift,
        packet_windowed_docs=packet_windowed_docs,
        reused_rows_count=len(reused_by_pair),
        newly_computed_rows_count=len(computed_by_pair),
        reuse_reason=reuse_reason,
        key_fingerprint=current_key_fp,
    )

    elapsed = time.monotonic() - t_start
    return {
        "internal_dedupe_signals": summary,
        "outputs": {
            "internal_dedupe_signals_parquet": file_info,
        },
        "enclave_permissions": {
            "out_dir_mode": oct(stat.S_IMODE(out_dir.stat().st_mode)),
            "hmac_key_mode": key_mode,
            "hmac_key_fingerprint": current_key_fp,
        },
        "runtimes_seconds": {
            "step2_dedupe_signals_s": round(elapsed, 3),
        },
    }


# --- Combined End-to-End Pre-Pass & Receipt Generation ---


def run_prepass(
    *,
    release_dir: Path,
    body_text_glob: str | Path | Sequence[Path],
    out_dir: Path,
    pdf_cache_dir: Path | None = None,
    extra_pdf_cache_dirs: Sequence[Path] = (),
    prior_dir: Path | None = None,
    hmac_key_dir: Path | None = None,
    min_congress: int = DEFAULT_MIN_CONGRESS,
    max_congress: int | None = None,
    dedupe_min_congress: int = DEFAULT_DEDUPE_MIN_CONGRESS,
    dedupe_max_congress: int | None = None,
    pdf_text_version: str = PDF_TEXT_VERSION,
    parser_version: str = ACROFORM_PARSER_VERSION,
    dedupe_parser_version: str = DEDUPE_PARSER_VERSION,
    http_workers: int = DEFAULT_HTTP_WORKERS,
    parse_workers: int = DEFAULT_PARSE_WORKERS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    url_template: str = acroform.DEFAULT_BODY_URL_TEMPLATE,
    user_agent: str = acroform.DEFAULT_USER_AGENT,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    require_manifest: bool = False,
) -> dict[str, Any]:
    """Run full zero-LLM corpus pre-pass (Step 1 AcroForm + Step 2 Internal Dedupe + Receipt)."""
    t_wall0 = time.monotonic()
    out_dir = ensure_safe_enclave_dir(Path(out_dir), label="--out directory")
    resolved_pdf_cache = pdf_cache_dir if pdf_cache_dir is not None else acroform.default_pdf_cache_dir()
    resolved_pdf_cache = ensure_safe_enclave_dir(Path(resolved_pdf_cache), label="--pdf-cache directory")

    release_id, release_tables = inspect_and_verify_release(
        Path(release_dir), require_manifest=require_manifest
    )

    t_meta0 = time.monotonic()
    body_files = resolve_body_text_files(body_text_glob)
    pop_rows = inputs.population(Path(release_dir)).to_pylist()
    all_pop_shas = {
        r["body_sha"].lower()
        for r in pop_rows
        if isinstance(r.get("body_sha"), str) and _HEX64_RE.fullmatch(r["body_sha"].lower())
    }
    body_meta = _scan_body_text_metadata(body_files, all_pop_shas, pdf_text_version=pdf_text_version)
    meta_elapsed = time.monotonic() - t_meta0

    # Capture exact pre-Step-1 rendered blocks snapshot BEFORE Step 1 overwrites `out_dir` in-place.
    effective_prior_dir = Path(prior_dir).expanduser() if prior_dir is not None else out_dir
    prior_blocks_snapshot_path = effective_prior_dir / ACROFORM_RENDERED_BLOCKS_FILENAME
    prior_blocks_map, prior_blocks_snapshot_sha = _load_acroform_blocks(
        prior_blocks_snapshot_path
        if (prior_blocks_snapshot_path.is_file() or prior_blocks_snapshot_path.is_symlink())
        else None
    )

    step1 = run_acroform_prepass(
        release_dir=Path(release_dir),
        body_text_glob=body_files,
        out_dir=out_dir,
        pdf_cache_dir=resolved_pdf_cache,
        extra_pdf_cache_dirs=extra_pdf_cache_dirs,
        prior_dir=prior_dir,
        min_congress=min_congress,
        max_congress=max_congress,
        pdf_text_version=pdf_text_version,
        parser_version=parser_version,
        http_workers=http_workers,
        parse_workers=parse_workers,
        url_template=url_template,
        user_agent=user_agent,
        timeout_s=timeout_s,
        max_retries=max_retries,
        retry_backoff_s=retry_backoff_s,
        population_rows=pop_rows,
        body_meta=body_meta,
    )

    step2 = run_internal_dedupe_prepass(
        release_dir=Path(release_dir),
        body_text_glob=body_files,
        out_dir=out_dir,
        acroform_blocks_path=out_dir / ACROFORM_RENDERED_BLOCKS_FILENAME,
        prior_dir=prior_dir,
        hmac_key_dir=hmac_key_dir,
        min_congress=dedupe_min_congress,
        max_congress=dedupe_max_congress,
        pdf_text_version=pdf_text_version,
        dedupe_parser_version=dedupe_parser_version,
        batch_size=batch_size,
        prior_acroform_blocks_snapshot=(prior_blocks_map, prior_blocks_snapshot_sha or ""),
        population_rows=pop_rows,
        body_meta=body_meta,
    )

    # Corpus breakdown counts mirroring prepass_receipt.json.
    eligible_dedupe_kinds, _ = _collect_eligible_dedupe_targets(
        pop_rows, body_meta, min_congress=dedupe_min_congress, max_congress=dedupe_max_congress
    )
    target_ttf_shas = {
        r["body_sha"].lower()
        for r in pop_rows
        if r.get("kind") == "ttf"
        and isinstance(r.get("body_sha"), str)
        and _HEX64_RE.fullmatch(r["body_sha"].lower())
        and r.get("congress") is not None
        and int(r["congress"]) >= min_congress
        and (max_congress is None or int(r["congress"]) <= max_congress)
    }
    eligible_target_bio_shas = {
        r["body_sha"].lower()
        for r in pop_rows
        if r.get("kind") == "bio"
        and isinstance(r.get("body_sha"), str)
        and _HEX64_RE.fullmatch(r["body_sha"].lower())
        and r.get("congress") is not None
        and int(r["congress"]) >= min_congress
        and (max_congress is None or int(r["congress"]) <= max_congress)
        and not r.get("member")
        and r.get("person_keys")
        and (body_meta.get(r["body_sha"].lower(), {}).get("text_bytes", 0) > 0)
    }
    eligible_target_ttf_shas = {
        r["body_sha"].lower()
        for r in pop_rows
        if r.get("kind") == "ttf"
        and isinstance(r.get("body_sha"), str)
        and _HEX64_RE.fullmatch(r["body_sha"].lower())
        and r.get("congress") is not None
        and int(r["congress"]) >= min_congress
        and (max_congress is None or int(r["congress"]) <= max_congress)
        and not r.get("member")
        and r.get("person_keys")
        and (body_meta.get(r["body_sha"].lower(), {}).get("text_bytes", 0) > 0)
    }

    total_wall = time.monotonic() - t_wall0
    receipt: dict[str, Any] = {
        "audience": pii.CACHE_AUDIENCE,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ct_git_commit": _detect_git_commit(),
        "llm_calls": 0,
        "llm_spend_usd": 0.0,
        "release_id": release_id,
        "release_tables": release_tables,
        "pdf_text_version": pdf_text_version,
        "acroform_parser_version": parser_version,
        "dedupe_parser_version": dedupe_parser_version,
        "min_congress": min_congress,
        "max_congress": max_congress,
        "dedupe_min_congress": dedupe_min_congress,
        "dedupe_max_congress": dedupe_max_congress,
        "enclave_permissions": {
            "out_dir_mode": step1["enclave_permissions"]["out_dir_mode"],
            "pdf_cache_mode": step1["enclave_permissions"]["pdf_cache_mode"],
            "hmac_key_mode": step2["enclave_permissions"]["hmac_key_mode"],
            "hmac_key_fingerprint": step2["enclave_permissions"]["hmac_key_fingerprint"],
        },
        "corpus_counts": {
            "population_doc_rows": len(pop_rows),
            "population_distinct_body_sha": len(all_pop_shas),
            "eligible_non_moc_docs": len(eligible_dedupe_kinds),
            "eligible_bio_docs": sum(1 for k in eligible_dedupe_kinds.values() if k == "bio"),
            "eligible_ttf_docs": sum(1 for k in eligible_dedupe_kinds.values() if k == "ttf"),
            "target_ttf_distinct_body_sha": len(target_ttf_shas),
            "target_ttf_with_body_text": sum(
                1 for sha in target_ttf_shas if body_meta.get(sha, {}).get("text_bytes", 0) > 0
            ),
            "eligible_target_bio_docs": len(eligible_target_bio_shas),
            "eligible_target_ttf_docs": len(eligible_target_ttf_shas),
        },
        "acroform_prepass_all": step1["acroform_prepass_all"],
        "acroform_prepass_eligible": step1["acroform_prepass_eligible"],
        "pdf_fetch_cache_stats": step1["pdf_fetch_cache_stats"],
        "internal_dedupe_signals": step2["internal_dedupe_signals"],
        "outputs": {
            **step1["outputs"],
            **step2["outputs"],
        },
        "runtimes_seconds": {
            "body_text_meta_scan_s": round(meta_elapsed, 3),
            **step1["runtimes_seconds"],
            **step2["runtimes_seconds"],
            "total_wall_s": round(total_wall, 3),
        },
    }

    _write_json_atomic(receipt, out_dir / PREPASS_RECEIPT_FILENAME, mode=0o600)
    return receipt


# --- CLI Entrypoint ---


def _add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--release-dir",
        type=Path,
        required=True,
        help="Archive release directory containing detail/witnesses/people Parquets.",
    )
    p.add_argument(
        "--body-text-glob",
        required=True,
        help="body_text Parquet file, directory, or glob pattern.",
    )
    p.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Enclave output directory (strictly outside any git repo; created 0o700).",
    )
    p.add_argument(
        "--prior-dir",
        type=Path,
        default=None,
        help="Optional prior pre-pass output directory for incremental reuse (default: --out).",
    )
    p.add_argument(
        "--pdf-text-version",
        default=PDF_TEXT_VERSION,
        help=f"Pinned body_text parser_version (default: {PDF_TEXT_VERSION}).",
    )
    p.add_argument(
        "--require-manifest",
        action="store_true",
        help="Fail if release_dir/manifest.json is absent.",
    )


def _add_acroform_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--pdf-cache",
        type=Path,
        default=None,
        help="Writable raw PDF cache directory outside git (default: CT_WITNESS_PDF_CACHE_DIR or user cache).",
    )
    p.add_argument(
        "--extra-pdf-cache",
        type=Path,
        action="append",
        default=[],
        help="Optional read-only extra PDF cache directory checked before HTTP download (repeatable).",
    )
    p.add_argument(
        "--min-congress",
        type=int,
        default=DEFAULT_MIN_CONGRESS,
        help=f"Minimum Congress for Rule XI AcroForm pre-pass (default: {DEFAULT_MIN_CONGRESS}).",
    )
    p.add_argument(
        "--max-congress",
        type=int,
        default=None,
        help="Optional maximum Congress for Rule XI AcroForm pre-pass.",
    )
    p.add_argument(
        "--http-workers",
        type=int,
        default=DEFAULT_HTTP_WORKERS,
        help=f"Concurrent HTTP download workers for .pdf.gz bodies (default: {DEFAULT_HTTP_WORKERS}).",
    )
    p.add_argument(
        "--parse-workers",
        type=int,
        default=DEFAULT_PARSE_WORKERS,
        help=f"Multiprocess pypdf AcroForm extraction workers (default: {DEFAULT_PARSE_WORKERS}).",
    )
    p.add_argument(
        "--body-url-template",
        default=acroform.DEFAULT_BODY_URL_TEMPLATE,
        help="URL template with {prefix} and {sha} placeholders for gzipped raw PDFs.",
    )
    p.add_argument(
        "--user-agent",
        default=acroform.DEFAULT_USER_AGENT,
        help="Explicit HTTP User-Agent header for raw PDF downloads.",
    )
    p.add_argument(
        "--timeout-s",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help=f"Per-request HTTP timeout in seconds (default: {DEFAULT_TIMEOUT_S}).",
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=DEFAULT_MAX_RETRIES,
        help=f"Retries on transient 5xx/429/network errors (default: {DEFAULT_MAX_RETRIES}).",
    )
    p.add_argument(
        "--retry-backoff-s",
        type=float,
        default=DEFAULT_RETRY_BACKOFF_S,
        help=f"Base exponential retry backoff in seconds (default: {DEFAULT_RETRY_BACKOFF_S}).",
    )


def _add_dedupe_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--dedupe-min-congress",
        type=int,
        default=DEFAULT_DEDUPE_MIN_CONGRESS,
        help=f"Minimum Congress for eligible bio+TTF internal dedupe signals (default: {DEFAULT_DEDUPE_MIN_CONGRESS}).",
    )
    p.add_argument(
        "--dedupe-max-congress",
        type=int,
        default=None,
        help="Optional maximum Congress for internal dedupe signals.",
    )
    p.add_argument(
        "--hmac-key-dir",
        type=Path,
        default=None,
        help="Enclave directory storing 0o600 .internal_hmac_key (default: --out).",
    )
    p.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"DuckDB streaming batch size for Step 2 (default: {DEFAULT_BATCH_SIZE}).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m congress_docmeta.witness_claims.prepass",
        description="Incremental zero-LLM corpus pre-pass (AcroForm widget recovery + internal dedupe signals).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    all_p = sub.add_parser("all", help="Run Step 1 (AcroForm pre-pass) + Step 2 (internal dedupe signals) + receipt.")
    _add_common_args(all_p)
    _add_acroform_args(all_p)
    _add_dedupe_args(all_p)

    acro_p = sub.add_parser("acroform", help="Run Step 1 only (incremental AcroForm pre-pass).")
    _add_common_args(acro_p)
    _add_acroform_args(acro_p)

    dedupe_p = sub.add_parser("dedupe", help="Run Step 2 only (incremental internal dedupe signals).")
    _add_common_args(dedupe_p)
    _add_dedupe_args(dedupe_p)
    dedupe_p.add_argument(
        "--acroform-blocks",
        type=Path,
        default=None,
        help="Optional path to acroform_rendered_blocks_internal.parquet (default: --out/acroform_rendered_blocks_internal.parquet).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Allow invoking flags directly without typing the `all` subcommand explicitly.
    if raw_argv and raw_argv[0].startswith("-") and raw_argv[0] not in {"-h", "--help"}:
        raw_argv = ["all", *raw_argv]

    parser = build_parser()
    args = parser.parse_args(raw_argv)

    if args.command == "all":
        receipt = run_prepass(
            release_dir=args.release_dir,
            body_text_glob=args.body_text_glob,
            out_dir=args.out,
            pdf_cache_dir=args.pdf_cache,
            extra_pdf_cache_dirs=args.extra_pdf_cache,
            prior_dir=args.prior_dir,
            hmac_key_dir=args.hmac_key_dir,
            min_congress=args.min_congress,
            max_congress=args.max_congress,
            dedupe_min_congress=args.dedupe_min_congress,
            dedupe_max_congress=args.dedupe_max_congress,
            pdf_text_version=args.pdf_text_version,
            http_workers=args.http_workers,
            parse_workers=args.parse_workers,
            batch_size=args.batch_size,
            url_template=args.body_url_template,
            user_agent=args.user_agent,
            timeout_s=args.timeout_s,
            max_retries=args.max_retries,
            retry_backoff_s=args.retry_backoff_s,
            require_manifest=args.require_manifest,
        )
    elif args.command == "acroform":
        out_dir = ensure_safe_enclave_dir(args.out, label="--out directory")
        release_id, release_tables = inspect_and_verify_release(
            args.release_dir, require_manifest=args.require_manifest
        )
        res = run_acroform_prepass(
            release_dir=args.release_dir,
            body_text_glob=args.body_text_glob,
            out_dir=out_dir,
            pdf_cache_dir=args.pdf_cache,
            extra_pdf_cache_dirs=args.extra_pdf_cache,
            prior_dir=args.prior_dir,
            min_congress=args.min_congress,
            max_congress=args.max_congress,
            pdf_text_version=args.pdf_text_version,
            http_workers=args.http_workers,
            parse_workers=args.parse_workers,
            url_template=args.body_url_template,
            user_agent=args.user_agent,
            timeout_s=args.timeout_s,
            max_retries=args.max_retries,
            retry_backoff_s=args.retry_backoff_s,
        )
        receipt = {
            "audience": pii.CACHE_AUDIENCE,
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "llm_calls": 0,
            "llm_spend_usd": 0.0,
            "release_id": release_id,
            "release_tables": release_tables,
            "pdf_text_version": args.pdf_text_version,
            "acroform_parser_version": ACROFORM_PARSER_VERSION,
            "min_congress": args.min_congress,
            "max_congress": args.max_congress,
            **{k: v for k, v in res.items() if k != "changed_acroform_body_shas"},
        }
        _write_json_atomic(receipt, out_dir / PREPASS_RECEIPT_FILENAME, mode=0o600)
    else:
        out_dir = ensure_safe_enclave_dir(args.out, label="--out directory")
        release_id, release_tables = inspect_and_verify_release(
            args.release_dir, require_manifest=args.require_manifest
        )
        res = run_internal_dedupe_prepass(
            release_dir=args.release_dir,
            body_text_glob=args.body_text_glob,
            out_dir=out_dir,
            acroform_blocks_path=args.acroform_blocks,
            prior_dir=args.prior_dir,
            hmac_key_dir=args.hmac_key_dir,
            min_congress=args.dedupe_min_congress,
            max_congress=args.dedupe_max_congress,
            pdf_text_version=args.pdf_text_version,
            batch_size=args.batch_size,
        )
        receipt = {
            "audience": pii.CACHE_AUDIENCE,
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "llm_calls": 0,
            "llm_spend_usd": 0.0,
            "release_id": release_id,
            "release_tables": release_tables,
            "pdf_text_version": args.pdf_text_version,
            "dedupe_parser_version": DEDUPE_PARSER_VERSION,
            "dedupe_min_congress": args.dedupe_min_congress,
            "dedupe_max_congress": args.dedupe_max_congress,
            **res,
        }
        _write_json_atomic(receipt, out_dir / PREPASS_RECEIPT_FILENAME, mode=0o600)

    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

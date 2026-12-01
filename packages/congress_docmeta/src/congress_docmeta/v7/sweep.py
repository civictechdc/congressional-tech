"""CPU-only resumable V7.3b archive sweep runner, sidecar assembler, and Croissant/DCAT-3 emitter (`ct-hbj1`).

Streams canonical 9,000-char windows via `BodyTextSSOT.iter_docmeta_windows`, joins
onto authoritative internal `details` `(link_key, doc_key, saved_body, ...)`, formats
sanitized Two-Channel inputs via `release_contract.format_two_channel_input`,
deduplicates inference by `(effective_body_sha_hex, text_window_sha256, context_sha256)`
across bounded macro-batches and flush-safe append-only JSONL checkpoints, and atomically
emits validated `docmeta_v7.parquet`, `docmeta_v7.croissant.json`, and `docmeta_v7.dcat3.json`.

Runtime MLX/student modules (`student_train`, `student_data`) are imported lazily
inside the `--lora-adapter` adapter only so CPU tests and module imports remain
100% independent of Apple Silicon GPU libraries.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from viewer_publication.body_text_slices import strip_invisible_format_chars
from viewer_publication.body_text_ssot import BodyTextSSOT

from .codebook import codebook_version
from .crosswalk import (
    map_genre_to_congress_gov,
    map_genre_to_docs_house_gov,
    map_genre_to_document_kind,
    map_genre_to_lcgft,
)
from .models import (
    CoreEnvelopeExtraction,
    DocStatus,
    SPECIALIST_MODELS,
    strict_json_schema,
    verify_grounded_extraction,
)
from .preextract import detect_non_usable_status
from .release_contract import (
    DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
    DOCUMENT_CONTEXT_ALLOWED_FIELDS,
    DOCUMENT_CONTEXT_FORBIDDEN_FIELDS,
    SUPPORTED_TEXT_WINDOW_SPECS,
    _GENERIC_LINK_TEXTS,
    format_two_channel_input,
    release_sidecar_arrow_schema,
    validate_release_sidecar_table,
)
from .release_metadata import (
    build_croissant_manifest,
    build_dcat3_catalog,
    validate_croissant_manifest,
    validate_dcat3_catalog,
)

DEFAULT_BASE_URL = "https://congressional.tech/releases/docmeta-v7"
DEFAULT_DATASET_VERSION = "7.3.0"
DEFAULT_MAX_TOKENS = 768
DEFAULT_MACRO_BATCH_SIZE = 4096
SIDECAR_FILENAME = "docmeta_v7.parquet"
CROISSANT_FILENAME = "docmeta_v7.croissant.json"
DCAT3_FILENAME = "docmeta_v7.dcat3.json"
CHECKPOINTS_DIRNAME = "checkpoints"
RAW_STREAM_CHECKPOINT_FILENAME = "raw_qwen3_stream.jsonl"
ROWS_MANIFEST_FILENAME = "rows_manifest.jsonl"
OMISSIONS_FILENAME = "omissions.jsonl"
DECODE_FAILURES_FILENAME = "decode_failures.jsonl"
SWEEP_META_FILENAME = "sweep_meta.json"
RUN_SUMMARY_FILENAME = "run_summary.json"
ASSEMBLE_SUMMARY_FILENAME = "assemble_summary.json"

_ZERO_SAVED_BODY = b"\x00" * 32
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_LINK_HEX_RE = re.compile(r"^[0-9a-f]{16}$")
_MAX_RECORDS_PER_SHARD = 5000

SIDECAR_CROISSANT_FIELDS_SPEC: tuple[tuple[str, str, str, bool], ...] = (
    ("link_key", "sc:Text", "Stable 8-byte release link_key (FixedSizeBinary(8)).", False),
    ("doc_key", "sc:Text", "Authoritative logical document identifier from archive details.", False),
    ("saved_body", "sc:Text", "SHA-256 32-byte digest of captured primary body bytes.", False),
    ("effective_body_sha", "sc:Text", "Optional SHA-256 32-byte digest of normalized effective body bytes.", False),
    ("package_id", "sc:Text", "GovInfo package identifier when available.", False),
    (
        "docmeta_source",
        "sc:Text",
        "Extraction provenance tag (e.g. student_v7_3b:<run_name> or deterministic_v7:<reason>).",
        False,
    ),
    ("codebook_version", "sc:Text", "Canonical SHA-256 hex digest of codebook_v7_0.yaml.", False),
    ("text_window_spec", "sc:Text", "Canonical bounded text-window specification.", False),
    ("text_window_sha256", "sc:Text", "Lowercase SHA-256 hex digest of the Channel-1 cleaned text window.", False),
    ("status", "sc:Text", "Orthogonal V7 DocStatus triage label (usable vs wrapper/error/blank).", False),
    ("media_format", "sc:Text", "Orthogonal medium layout (prose, slides, web_page, table_or_form).", False),
    ("is_packet", "sc:Boolean", "Whether the captured file bundles multiple distinct substantive documents.", False),
    ("contains_genres", "sc:Text", "Ordered list of component PrimaryGenre values when is_packet is true.", True),
    ("primary_genre", "sc:Text", "One of 14 orthogonal V7 PrimaryGenre values when status='usable'.", False),
    (
        "archive_document_kind",
        "sc:Text",
        "Canonical house_naming archive document_kind mapped from primary_genre/subkind.",
        False,
    ),
    ("specialist_family", "sc:Text", "Assigned Stage-2 specialist extractor family.", False),
    ("subkind", "sc:Text", "Optional fine-grained document subtype.", False),
    ("verbatim_title", "sc:Text", "Verbatim heading anchored in document text.", False),
    ("doc_date", "sc:Text", "Document's stated ISO date (YYYY, YYYY-MM, or YYYY-MM-DD).", False),
    ("chamber", "sc:Text", "Institutional chamber stated in document text.", False),
    ("congress", "sc:Integer", "Congress number (1..130) explicitly stated in document text.", False),
    ("committees", "sc:Text", "Authoring or jurisdictional congressional committees.", True),
    ("gist", "sc:Text", "Concise factual summary (<= 220 chars).", False),
    ("topics", "sc:Text", "Normalized policy subject tags.", True),
    ("specialist_payload_json", "sc:Text", "JSON serialization of the Stage-2 specialist extraction model.", False),
    ("strict_v7_valid", "sc:Boolean", "Whether the row passed strict Pydantic V7 schema and sidecar contract validation.", False),
    ("crosswalk_congress_gov_types", "sc:Text", "Mapped Congress.gov v3 committee-meeting documentType values.", True),
    ("crosswalk_docs_house_codes", "sc:Text", "Mapped docs.house.gov XML document codes.", True),
    ("crosswalk_lcgft_uris", "sc:Text", "Mapped Library of Congress LCGFT genre/form URIs.", True),
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(4 << 20):
            h.update(block)
    return h.hexdigest()


def _fsync_dir(path: Path) -> None:
    try:
        dir_fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _write_atomic_json(path: Path, obj: Any) -> bytes:
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_atomic_bytes(path, payload)
    return payload


def _append_jsonl_atomic(path: Path, records: Sequence[Mapping[str, Any]]) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(dict(r), ensure_ascii=False, separators=(",", ":")) + "\n" for r in records)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())


def _parse_fixed_bytes(value: Any, expected_len: int, field_name: str, *, reject_zero: bool = False) -> bytes:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
    else:
        raise ValueError(f"{field_name} must be {expected_len} raw bytes; got {type(value).__name__}.")
    if len(raw) != expected_len:
        raise ValueError(f"{field_name} must be {expected_len} raw bytes; got {len(raw)} bytes.")
    if reject_zero and raw == (b"\x00" * expected_len):
        raise ValueError(f"{field_name} cannot be zeroed {expected_len}-byte digest.")
    return raw


def _parse_optional_sha32(value: Any, field_name: str = "effective_body_sha") -> bytes | None:
    if value is None:
        return None
    if isinstance(value, str):
        norm = value.strip().lower()
        if not norm:
            return None
        if not _SHA256_HEX_RE.fullmatch(norm):
            raise ValueError(f"{field_name} hex string must be 64 lowercase hex chars; got {value!r}.")
        raw = bytes.fromhex(norm)
        if raw == _ZERO_SAVED_BODY:
            raise ValueError(f"{field_name} cannot be zeroed 32-byte digest.")
        return raw
    return _parse_fixed_bytes(value, 32, field_name, reject_zero=True)


def _validate_identity_fields(
    *,
    link_key: Any,
    doc_key: Any,
    saved_body: Any,
    effective_body_sha: Any = None,
    row_label: str = "",
    allow_null_saved_body: bool = False,
) -> tuple[bytes, str, bytes | None, bytes | None]:
    prefix = f"{row_label}: " if row_label else ""
    try:
        lk = _parse_fixed_bytes(link_key, 8, "link_key", reject_zero=False)
        if not isinstance(doc_key, str) or not doc_key.strip():
            raise ValueError(f"doc_key must be a non-empty string; got {doc_key!r}.")
        dk = doc_key
        if dk.startswith("doc:") or dk.strip().startswith("doc:"):
            raise ValueError(f"fabricated 'doc:' doc_key is forbidden ({dk!r}).")
        if saved_body is None and allow_null_saved_body:
            sb: bytes | None = None
        else:
            sb = _parse_fixed_bytes(saved_body, 32, "saved_body", reject_zero=True)
        eff = _parse_optional_sha32(effective_body_sha, "effective_body_sha")
    except ValueError as exc:
        raise ValueError(f"{prefix}{exc}") from exc
    return lk, dk, sb, eff


def _extract_doc_text_from_prompt(user_prompt: str) -> str:
    start_marker = "<<<DOC_TEXT>>>\n"
    end_marker = "\n<<<END_DOC_TEXT>>>"
    s = user_prompt.find(start_marker)
    if s < 0:
        return user_prompt
    s += len(start_marker)
    e = user_prompt.rfind(end_marker)
    return user_prompt[s:e] if e >= s else user_prompt[s:]


def _is_informative_link_text(raw_text: Any, filename_cf: str = "") -> str | None:
    if not isinstance(raw_text, str):
        return None
    norm = " ".join(strip_invisible_format_chars(raw_text).split())
    if not norm:
        return None
    low = norm.casefold()
    if len(norm) < 15 or low in _GENERIC_LINK_TEXTS or (filename_cf and low == filename_cf):
        return None
    return norm


def sanitize_channel2_context(raw_context: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize Channel-2 context against `DOCUMENT_CONTEXT_ALLOWED_FIELDS` fail-closed."""
    if raw_context is None:
        return {}
    if not isinstance(raw_context, Mapping):
        raise ValueError(f"Channel-2 context must be a mapping; got {type(raw_context).__name__}.")

    allowed = frozenset(DOCUMENT_CONTEXT_ALLOWED_FIELDS)
    forbidden = frozenset(DOCUMENT_CONTEXT_FORBIDDEN_FIELDS)
    cleaned: dict[str, Any] = {}
    for key, val in raw_context.items():
        if key in forbidden:
            raise ValueError(
                f"Forbidden context key {key!r}: raw filename slugs and Congress.gov roles cannot be passed."
            )
        if key not in allowed:
            raise ValueError(f"Unknown context key {key!r}: allowed keys are {DOCUMENT_CONTEXT_ALLOWED_FIELDS}.")
        if val is None:
            continue
        if isinstance(val, bool):
            raise ValueError(f"Context field {key!r} must not be boolean.")
        if key in ("page_count", "saved_bytes"):
            int_val = int(val)
            if int_val <= 0:
                continue
            cleaned[key] = int_val
        elif isinstance(val, str):
            norm = " ".join(strip_invisible_format_chars(val).split())
            if norm:
                cleaned[key] = norm
        else:
            norm = " ".join(strip_invisible_format_chars(str(val)).split())
            if norm:
                cleaned[key] = norm
    return cleaned


def build_two_channel_prompt_and_hashes(
    doc_text: str | None,
    *,
    context: Mapping[str, Any] | None = None,
    filename_for_filter: str | None = None,
) -> tuple[str, str, str, str]:
    """Return `(cleaned_doc_text, user_prompt, text_window_sha256, context_sha256)` via `format_two_channel_input`."""
    sanitized_ctx = sanitize_channel2_context(context)
    cleaned_doc = strip_invisible_format_chars(doc_text or "")
    text_window_sha256 = _sha256_bytes(cleaned_doc.encode("utf-8"))
    user_prompt = format_two_channel_input(
        cleaned_doc,
        context=sanitized_ctx or None,
        filename_for_filter=filename_for_filter,
    )
    doc_marker = "\n\n<<<DOC_TEXT>>>"
    if user_prompt.startswith("<<<DOCUMENT_CONTEXT>>>") and doc_marker in user_prompt:
        ctx_section = user_prompt.split(doc_marker, 1)[0]
    else:
        ctx_section = ""
    context_sha256 = _sha256_bytes(ctx_section.encode("utf-8"))
    return cleaned_doc, user_prompt, text_window_sha256, context_sha256


def compute_dedup_key(
    effective_body_sha_hex: str,
    text_window_sha256: str,
    context_sha256: str,
) -> str:
    """Compute canonical SHA-256 key for `(effective_body_sha_hex, text_window_sha256, context_sha256)`."""
    for label, val in (
        ("effective_body_sha_hex", effective_body_sha_hex),
        ("text_window_sha256", text_window_sha256),
        ("context_sha256", context_sha256),
    ):
        if not isinstance(val, str) or not _SHA256_HEX_RE.fullmatch(val):
            raise ValueError(f"{label} must be 64 lowercase hex chars; got {val!r}.")
    return _sha256_bytes(f"{effective_body_sha_hex}|{text_window_sha256}|{context_sha256}".encode("utf-8"))


def _load_details_with_omissions(
    details_parquet: str | Path,
    *,
    detail_parquet: str | Path | None = None,
    omit_null_saved_body: bool = False,
) -> tuple[dict[bytes, dict[str, Any]], dict[bytes, dict[str, str]], list[dict[str, str]]]:
    """Load and validate authoritative `details` indexed by `link_key`, tracking withheld NULL `saved_body` rows."""
    details_path = Path(details_parquet).resolve()
    if not details_path.is_file():
        raise FileNotFoundError(f"Missing details parquet: {details_path}")

    schema_names = set(pq.read_schema(details_path).names)
    if "link_key" not in schema_names:
        raise ValueError(f"Details parquet {details_path} missing required 'link_key' column.")
    if "saved_body" not in schema_names:
        raise ValueError(f"Details parquet {details_path} missing required 'saved_body' column.")

    if "doc_key" in schema_names:
        doc_key_col = "doc_key"
    elif "document_id" in schema_names:
        doc_key_col = "document_id"
    else:
        raise ValueError(f"Details parquet {details_path} missing required 'doc_key' column.")

    wanted_cols = ["link_key", doc_key_col, "saved_body"]
    optional_cols = (
        "effective_body_sha",
        "effective_body_sha_hex",
        "package_id",
        "saved_bytes",
        "page_count",
        "list_row",
        "congress_gov_doc_title",
        "source_link_text",
    )
    for col in optional_cols:
        if col in schema_names and col not in wanted_cols:
            wanted_cols.append(col)

    pf = pq.ParquetFile(details_path)
    by_link_key: dict[bytes, dict[str, Any]] = {}
    omitted_by_lk: dict[bytes, dict[str, str]] = {}
    omissions: list[dict[str, str]] = []
    seen_links: set[bytes] = set()
    seen_doc_keys: set[str] = set()
    seen_pairs: set[tuple[bytes, str]] = set()

    row_idx = 0
    for batch in pf.iter_batches(batch_size=8192, columns=wanted_cols):
        for raw in batch.to_pylist():
            eff_raw = raw.get("effective_body_sha")
            if eff_raw is None and "effective_body_sha_hex" in raw:
                eff_raw = raw.get("effective_body_sha_hex")
            lk, dk, sb, eff_sb = _validate_identity_fields(
                link_key=raw.get("link_key"),
                doc_key=raw.get(doc_key_col),
                saved_body=raw.get("saved_body"),
                effective_body_sha=eff_raw,
                row_label=f"details[{row_idx}]",
                allow_null_saved_body=omit_null_saved_body,
            )
            pair = (lk, dk)
            if pair in seen_pairs:
                raise ValueError(f"Duplicate (link_key, doc_key) identity pair in details: ({lk.hex()}, {dk!r}).")
            if lk in seen_links:
                raise ValueError(f"Duplicate link_key in details: {lk.hex()}.")
            if dk in seen_doc_keys:
                raise ValueError(f"Duplicate doc_key in details: {dk!r}.")
            seen_links.add(lk)
            seen_pairs.add(pair)
            seen_doc_keys.add(dk)

            if sb is None:
                entry = {
                    "link_key_hex": lk.hex(),
                    "doc_key": dk,
                    "reason": "null_saved_body_withheld",
                }
                omitted_by_lk[lk] = entry
                omissions.append(entry)
                row_idx += 1
                continue

            pkg_raw = raw.get("package_id")
            saved_bytes_raw = raw.get("saved_bytes")
            page_count_raw = raw.get("page_count")
            list_row_raw = raw.get("list_row")
            by_link_key[lk] = {
                "link_key": lk,
                "link_key_hex": lk.hex(),
                "doc_key": dk,
                "saved_body": sb,
                "saved_body_hex": sb.hex(),
                "effective_body_sha": eff_sb,
                "effective_body_sha_hex": (eff_sb or sb).hex(),
                "package_id": str(pkg_raw) if isinstance(pkg_raw, str) and pkg_raw.strip() else None,
                "saved_bytes": int(saved_bytes_raw) if saved_bytes_raw is not None else None,
                "page_count": int(page_count_raw) if page_count_raw is not None else None,
                "list_row": int(list_row_raw) if list_row_raw is not None else row_idx,
                "congress_gov_doc_title": raw.get("congress_gov_doc_title"),
                "source_link_text": raw.get("source_link_text"),
            }
            row_idx += 1

    if detail_parquet is not None:
        detail_path = Path(detail_parquet).resolve()
        if detail_path != details_path and detail_path.is_file():
            det_cols = set(pq.read_schema(detail_path).names)
            enrich_cols = ["link_key"]
            for col in ("saved_body", "package_id", "saved_bytes", "page_count"):
                if col in det_cols:
                    enrich_cols.append(col)
            if len(enrich_cols) > 1:
                dpf = pq.ParquetFile(detail_path)
                for batch in dpf.iter_batches(batch_size=8192, columns=enrich_cols):
                    for drow in batch.to_pylist():
                        raw_lk = drow.get("link_key")
                        if not isinstance(raw_lk, (bytes, bytearray, memoryview)) or len(raw_lk) != 8:
                            continue
                        lk_b = bytes(raw_lk)
                        if lk_b in omitted_by_lk:
                            if drow.get("saved_body") is not None:
                                raise ValueError(
                                    f"saved_body mismatch: details withheld link_key={lk_b.hex()} "
                                    "but detail.parquet has non-null saved_body."
                                )
                            continue
                        rec = by_link_key.get(lk_b)
                        if rec is None:
                            continue
                        det_sb = drow.get("saved_body")
                        if det_sb is not None:
                            det_sb_bytes = _parse_fixed_bytes(det_sb, 32, "detail.saved_body", reject_zero=True)
                            if det_sb_bytes != rec["saved_body"]:
                                raise ValueError(
                                    f"saved_body mismatch between details and detail.parquet for link_key={rec['link_key_hex']}"
                                )
                        if rec["package_id"] is None and isinstance(drow.get("package_id"), str) and drow["package_id"].strip():
                            rec["package_id"] = str(drow["package_id"])
                        if rec["saved_bytes"] is None and drow.get("saved_bytes") is not None:
                            rec["saved_bytes"] = int(drow["saved_bytes"])
                        if rec["page_count"] is None and drow.get("page_count") is not None:
                            rec["page_count"] = int(drow["page_count"])

    return by_link_key, omitted_by_lk, omissions


def load_details_index(
    details_parquet: str | Path,
    *,
    detail_parquet: str | Path | None = None,
    omit_null_saved_body: bool = False,
) -> dict[bytes, dict[str, Any]]:
    """Load and fail-closed validate authoritative internal `details` indexed by 8-byte `link_key`."""
    by_lk, _, _ = _load_details_with_omissions(
        details_parquet,
        detail_parquet=detail_parquet,
        omit_null_saved_body=omit_null_saved_body,
    )
    return by_lk


def _load_ocr_rescue_page_counts(ocr_rescue_parquet: str | Path | None) -> dict[str, int]:
    if ocr_rescue_parquet is None:
        return {}
    path = Path(ocr_rescue_parquet).resolve()
    if not path.is_file():
        return {}
    cols = set(pq.read_schema(path).names)
    if "n_pages_total" not in cols:
        return {}
    key_col = "saved_body" if "saved_body" in cols else ("saved_body_hex" if "saved_body_hex" in cols else None)
    if key_col is None:
        return {}
    sel = [key_col, "n_pages_total"]
    if "rescued_status" in cols:
        sel.append("rescued_status")
    tbl = pq.read_table(path, columns=sel)
    out: dict[str, int] = {}
    for row in tbl.to_pylist():
        if "rescued_status" in row and row.get("rescued_status") != "ok":
            continue
        n_pages = row.get("n_pages_total")
        if n_pages is None or int(n_pages) <= 0:
            continue
        raw_key = row.get(key_col)
        if isinstance(raw_key, (bytes, bytearray)) and len(raw_key) == 32:
            out[bytes(raw_key).hex()] = int(n_pages)
        elif isinstance(raw_key, str) and _SHA256_HEX_RE.fullmatch(raw_key.strip().lower()):
            out[raw_key.strip().lower()] = int(n_pages)
    return out


def _sql_quote(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def load_release_context_maps(
    *,
    detail_parquet: str | Path | None = None,
    list_parquet: str | Path | None = None,
    links_parquet: str | Path | None = None,
    sources_parquet: str | Path | None = None,
    meetings_parquet: str | Path | None = None,
    auto_discover_siblings: bool = True,
) -> dict[str, dict[str, Any]]:
    """Load sanitized Channel-2 context (`congress_gov_doc_title`, `source_link_text`, etc.) keyed by `link_key_hex`.

    Strictly extracts ONLY `DOCUMENT_CONTEXT_ALLOWED_FIELDS` keys (`page_count`, `saved_bytes`,
    `congress_gov_doc_title`, `source_link_text`), always prefers `detail.link_key` as the
    primary key per `list_row` (immune to 1:N `links.parquet` multiplicity), and NEVER exposes
    `filename` or `congress_gov_role`.
    """
    det_p = Path(detail_parquet).resolve() if detail_parquet is not None else None
    sib_dir = det_p.parent if det_p is not None else None

    def _resolve_aux(explicit: str | Path | None, filename: str) -> Path | None:
        if explicit is not None:
            p = Path(explicit).resolve()
            if not p.is_file():
                raise FileNotFoundError(f"Missing auxiliary Parquet: {p}")
            return p
        if auto_discover_siblings and sib_dir is not None:
            cand = sib_dir / filename
            if cand.is_file():
                return cand
        return None

    list_p = _resolve_aux(list_parquet, "list.parquet")
    links_p = _resolve_aux(links_parquet, "links.parquet")
    sources_p = _resolve_aux(sources_parquet, "sources.parquet")
    meetings_p = _resolve_aux(meetings_parquet, "meetings.parquet")

    if not any(p is not None for p in (list_p, sources_p, meetings_p)):
        return {}

    ctx_by_lk: dict[str, dict[str, Any]] = {}
    con = duckdb.connect(config={"memory_limit": "2GB", "threads": 1})
    try:
        primary_lk_by_lr: dict[int, str] = {}
        lks_by_lr: dict[int, list[str]] = {}
        fn_cf_by_lr: dict[int, str] = {}
        lk_to_meeting_keys: dict[str, set[int]] = {}

        if det_p is not None and det_p.is_file():
            d_cols = set(pq.read_schema(det_p).names)
            if "link_key" in d_cols:
                det_q = _sql_quote(det_p)
                fn_sql = "filename" if "filename" in d_cols else "CAST(NULL AS VARCHAR) AS filename"
                if "list_row" in d_cols:
                    det_sql = f"SELECT lower(hex(link_key)), list_row AS lr, {fn_sql} FROM read_parquet('{det_q}')"
                else:
                    det_sql = (
                        f"SELECT lower(hex(link_key)), file_row_number AS lr, {fn_sql} "
                        f"FROM read_parquet('{det_q}', file_row_number=true)"
                    )
                for lk_hex, lr, fn_raw in con.execute(det_sql).fetchall():
                    if lk_hex is not None and lr is not None:
                        lr_i = int(lr)
                        lk_s = str(lk_hex)
                        primary_lk_by_lr[lr_i] = lk_s
                        lks_by_lr[lr_i] = [lk_s]
                        if isinstance(fn_raw, str) and fn_raw.strip():
                            fn_cf_by_lr[lr_i] = strip_invisible_format_chars(fn_raw).strip().casefold()

        detail_primary_lks = set(primary_lk_by_lr.values())
        if links_p is not None:
            l_cols = set(pq.read_schema(links_p).names)
            if {"link_key", "list_row"} <= l_cols:
                for lk_hex, lr in con.execute(
                    f"SELECT lower(hex(link_key)), list_row FROM read_parquet('{_sql_quote(links_p)}')"
                ).fetchall():
                    if lk_hex is None or lr is None:
                        continue
                    lr_i = int(lr)
                    lk_s = str(lk_hex)
                    # NEVER overwrite or pollute an existing primary detail.link_key; only fill
                    # rows missing from detail.parquet or fan out to non-primary secondary keys.
                    if lr_i not in primary_lk_by_lr:
                        primary_lk_by_lr[lr_i] = lk_s
                        lks_by_lr[lr_i] = [lk_s]
                    elif lk_s not in detail_primary_lks:
                        targets = lks_by_lr[lr_i]
                        if lk_s not in targets:
                            targets.append(lk_s)

        if list_p is not None:
            list_cols = set(pq.read_schema(list_p).names)
            list_q = _sql_quote(list_p)
            has_lr = "list_row" in list_cols
            lr_expr = "list_row" if has_lr else "file_row_number"
            from_sql = f"read_parquet('{list_q}')" if (has_lr or "link_key" in list_cols) else f"read_parquet('{list_q}', file_row_number=true)"
            lk_select = "lower(hex(link_key)) AS lk_hex" if "link_key" in list_cols else f"{lr_expr} AS lr"
            allowed_in_list = [c for c in DOCUMENT_CONTEXT_ALLOWED_FIELDS if c in list_cols]
            extra_cols = ["meeting_keys"] if "meeting_keys" in list_cols else []
            sel_exprs = [lk_select, *allowed_in_list, *extra_cols]
            rows = con.execute(f"SELECT {', '.join(sel_exprs)} FROM {from_sql}").fetchall()
            col_names = ["lk_or_lr", *allowed_in_list, *extra_cols]
            for row_vals in rows:
                rmap = dict(zip(col_names, row_vals))
                if "link_key" in list_cols:
                    lk_val = str(rmap["lk_or_lr"] or "").strip().lower()
                    target_lks = [lk_val] if lk_val else []
                else:
                    target_lks = lks_by_lr.get(int(rmap["lk_or_lr"]), [])
                if not target_lks:
                    continue
                mset: set[int] = set()
                if "meeting_keys" in rmap and rmap["meeting_keys"]:
                    for mk in rmap["meeting_keys"]:
                        try:
                            mset.add(int(mk))
                        except (TypeError, ValueError):
                            pass
                for lk_hex in target_lks:
                    slot = ctx_by_lk.setdefault(lk_hex, {})
                    for col in allowed_in_list:
                        if rmap.get(col) is not None and col not in slot:
                            slot[col] = rmap[col]
                    if mset:
                        lk_to_meeting_keys[lk_hex] = mset

        url_to_lks: dict[str, list[str]] = {}
        if sources_p is not None and lks_by_lr:
            src_cols = set(pq.read_schema(sources_p).names)
            if {"list_row", "url"} <= src_cols:
                order_parts = []
                if "is_saved" in src_cols:
                    order_parts.append("is_saved DESC NULLS LAST")
                if "ordinal" in src_cols:
                    order_parts.append("ordinal ASC NULLS LAST")
                order_sql = f"ORDER BY list_row, {', '.join(order_parts)}" if order_parts else "ORDER BY list_row"
                lt_sql = "link_text" if "link_text" in src_cols else "CAST(NULL AS VARCHAR) AS link_text"
                for lr, url, link_text in con.execute(
                    f"SELECT list_row, url, {lt_sql} FROM read_parquet('{_sql_quote(sources_p)}') {order_sql}"
                ).fetchall():
                    if lr is None:
                        continue
                    lr_i = int(lr)
                    target_lks = lks_by_lr.get(lr_i)
                    if not target_lks:
                        continue
                    clean_lt = _is_informative_link_text(link_text, fn_cf_by_lr.get(lr_i, ""))
                    u_s = url.strip() if isinstance(url, str) and url.strip() else None
                    for lk_hex in target_lks:
                        slot = ctx_by_lk.setdefault(lk_hex, {})
                        if clean_lt is not None and "source_link_text" not in slot:
                            slot["source_link_text"] = clean_lt
                        if u_s is not None:
                            url_to_lks.setdefault(u_s, []).append(lk_hex)

        if meetings_p is not None and url_to_lks:
            mtg_cols = set(pq.read_schema(meetings_p).names)
            if "document_references" in mtg_cols:
                eid_sql = "event_id" if "event_id" in mtg_cols else "CAST(NULL AS BIGINT) AS event_id"
                ref_rows = con.execute(
                    f"""
                    SELECT t.eid, r.url, r.name
                    FROM (
                        SELECT {eid_sql} AS eid, unnest(document_references) AS r
                        FROM read_parquet('{_sql_quote(meetings_p)}')
                    ) t
                    WHERE r.url IS NOT NULL AND r.name IS NOT NULL
                    """
                ).fetchall()
                fallback_titles: dict[str, str] = {}
                for eid, url, ref_name in ref_rows:
                    u_s = str(url).strip()
                    n_s = str(ref_name).strip()
                    if not u_s or not n_s:
                        continue
                    fallback_titles.setdefault(u_s, n_s)
                    for lk_hex in url_to_lks.get(u_s, ()):
                        slot = ctx_by_lk.get(lk_hex)
                        if slot is None or "congress_gov_doc_title" in slot:
                            continue
                        allowed_eids = lk_to_meeting_keys.get(lk_hex)
                        if allowed_eids and eid is not None and int(eid) not in allowed_eids:
                            continue
                        slot["congress_gov_doc_title"] = n_s
                for u_s, n_s in fallback_titles.items():
                    for lk_hex in url_to_lks.get(u_s, ()):
                        slot = ctx_by_lk.get(lk_hex)
                        if slot is not None and "congress_gov_doc_title" not in slot:
                            slot["congress_gov_doc_title"] = n_s
    finally:
        con.close()

    sanitized: dict[str, dict[str, Any]] = {}
    for lk_hex, ctx in ctx_by_lk.items():
        clean = sanitize_channel2_context(ctx)
        if clean:
            sanitized[lk_hex] = clean
    return sanitized


def _deterministic_disposition(
    win: Mapping[str, Any],
    *,
    preextract_non_usable: bool = False,
) -> tuple[bool, DocStatus | None, str | None]:
    text_status = str(win.get("text_status") or "")
    p12_text = win.get("p12_text")
    fmt = str(win.get("format") or "").strip().lower()

    if text_status in {"held", "refused", "excluded"}:
        return True, DocStatus.error_or_block, text_status
    if p12_text is None:
        if text_status in {"valid_empty", "unassessed_empty"}:
            return True, DocStatus.stub_or_blank, text_status
        status = DocStatus.ocr_unreadable if fmt == "pdf" else DocStatus.stub_or_blank
        return True, status, text_status or "missing"
    if not str(p12_text).strip() or text_status in {"valid_empty", "unassessed_empty"}:
        return True, DocStatus.stub_or_blank, text_status or "empty"
    if preextract_non_usable:
        det_status, det_reason = detect_non_usable_status(str(p12_text), effective_format=fmt or None)
        if det_status is not None:
            return True, det_status, det_reason or det_status.value
    return False, None, None


def _build_deterministic_core(status: DocStatus, *, reason: str, text_status: str) -> dict[str, Any]:
    return CoreEnvelopeExtraction(
        rationale=f"Deterministic non-usable disposition ({reason}; text_status={text_status})."[:480],
        status=status,
    ).model_dump(mode="json")


def _validate_and_normalize_prediction(
    *,
    core_raw: Mapping[str, Any] | None,
    specialist_raw: Mapping[str, Any] | None = None,
    cleaned_doc_text: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    if not isinstance(core_raw, Mapping):
        raise ValueError("Prediction core payload must be a JSON object mapping.")
    core_model = CoreEnvelopeExtraction.model_validate(dict(core_raw))
    if core_model.status != DocStatus.usable and core_model.media_format is not None:
        raise ValueError(
            f"Non-usable prediction (status={core_model.status.value!r}) must have media_format=None."
        )
    if core_model.status == DocStatus.usable and core_model.doc_date is not None and not core_model.date_spans:
        raise ValueError("CoreEnvelopeExtraction.date_spans must be non-empty when doc_date is set on usable docs.")

    spec_model = None
    if specialist_raw is not None:
        if core_model.status != DocStatus.usable or core_model.specialist_family is None:
            raise ValueError(
                f"Non-usable prediction (status={core_model.status.value!r}) cannot include a specialist payload."
            )
        spec_cls = SPECIALIST_MODELS[core_model.specialist_family]
        spec_model = spec_cls.model_validate(dict(specialist_raw))

    if cleaned_doc_text is not None:
        errs = verify_grounded_extraction(core_model, spec_model, cleaned_doc_text, normalize_ws=True)
        if errs:
            raise ValueError(f"Grounding validation failed: {errs}")

    return (
        core_model.model_dump(mode="json"),
        spec_model.model_dump(mode="json") if spec_model is not None else None,
    )


def _iter_streamed_sweep_rows(
    *,
    body_text_root: str | Path,
    detail_parquet: str | Path,
    details_parquet: str | Path | None = None,
    ocr_rescue_parquet: str | Path | None = None,
    handoff: str | Path | None = None,
    list_parquet: str | Path | None = None,
    links_parquet: str | Path | None = None,
    sources_parquet: str | Path | None = None,
    meetings_parquet: str | Path | None = None,
    context_overrides_by_doc_key: Mapping[str, Mapping[str, Any]] | None = None,
    limit: int | None = None,
    ssot_batch_size: int = 512,
    require_pointer: bool = True,
    verify_file_sha256: bool = False,
    verify_row_hashes: bool = True,
    preextract_non_usable: bool = False,
    use_release_context: bool = True,
    omit_null_saved_body: bool = False,
    omissions_collector: list[dict[str, str]] | None = None,
) -> Iterator[dict[str, Any]]:
    if limit is not None and limit < 0:
        raise ValueError(f"limit must be non-negative; got {limit}")

    det_p = Path(detail_parquet).resolve()
    if not det_p.is_file():
        raise FileNotFoundError(f"Missing detail.parquet: {det_p}")
    authoritative_details_p = Path(details_parquet).resolve() if details_parquet is not None else det_p

    details_by_lk, omitted_by_lk, omissions = _load_details_with_omissions(
        authoritative_details_p,
        detail_parquet=det_p,
        omit_null_saved_body=omit_null_saved_body,
    )
    if omissions_collector is not None and omissions:
        omissions_collector.extend(omissions)

    rescue_pages = _load_ocr_rescue_page_counts(ocr_rescue_parquet)
    release_ctx_by_lk = (
        load_release_context_maps(
            detail_parquet=det_p,
            list_parquet=list_parquet,
            links_parquet=links_parquet,
            sources_parquet=sources_parquet,
            meetings_parquet=meetings_parquet,
            auto_discover_siblings=True,
        )
        if use_release_context
        else {}
    )

    ssot = BodyTextSSOT(
        body_text_root,
        require_pointer=require_pointer,
        verify_file_sha256=verify_file_sha256,
    )

    seen_streamed_pairs: set[tuple[bytes, str]] = set()
    try:
        for win in ssot.iter_docmeta_windows(
            det_p,
            verify_row_hashes=verify_row_hashes,
            batch_size=ssot_batch_size,
            limit=limit,
            handoff=handoff,
            ocr_rescue_parquet=ocr_rescue_parquet,
        ):
            lk_hex = str(win.get("link_key_hex") or "").strip().lower()
            if not _LINK_HEX_RE.fullmatch(lk_hex):
                raise ValueError(f"Streamed window has invalid link_key_hex={lk_hex!r} (must be 8-byte hex).")
            lk_bytes = bytes.fromhex(lk_hex)

            win_sb_hex = win.get("saved_body_hex")
            if lk_bytes in omitted_by_lk:
                if win_sb_hex is not None:
                    raise ValueError(
                        f"saved_body mismatch for omitted withheld link_key={lk_hex}: "
                        f"window has {win_sb_hex!r} while details has NULL."
                    )
                continue

            detail_rec = details_by_lk.get(lk_bytes)
            if detail_rec is None:
                raise ValueError(f"Streamed link_key={lk_hex} missing from authoritative details table.")

            dk = str(detail_rec["doc_key"])
            pair = (lk_bytes, dk)
            if pair in seen_streamed_pairs:
                raise ValueError(f"Duplicate streamed (link_key, doc_key) pair: ({lk_hex}, {dk!r}).")
            seen_streamed_pairs.add(pair)

            if win_sb_hex is not None and str(win_sb_hex).strip().lower() != detail_rec["saved_body_hex"]:
                raise ValueError(
                    f"saved_body mismatch for doc_key={dk!r}: window={win_sb_hex!r}, details={detail_rec['saved_body_hex']!r}"
                )

            tw_spec = str(win.get("text_window_spec") or DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC)
            if tw_spec not in SUPPORTED_TEXT_WINDOW_SPECS:
                raise ValueError(f"Unsupported text_window_spec {tw_spec!r} for doc_key={dk!r}.")

            raw_ctx: dict[str, Any] = dict(release_ctx_by_lk.get(lk_hex, {}))
            if detail_rec.get("saved_bytes") is not None and int(detail_rec["saved_bytes"]) > 0:
                raw_ctx.setdefault("saved_bytes", int(detail_rec["saved_bytes"]))

            page_count = detail_rec.get("page_count")
            if not (page_count is not None and int(page_count) > 0):
                page_count = rescue_pages.get(detail_rec["saved_body_hex"])
            if not (page_count is not None and int(page_count) > 0):
                declared_pages = win.get("declared_page_count")
                if declared_pages is not None and int(declared_pages) > 0:
                    page_count = int(declared_pages)
            if page_count is not None and int(page_count) > 0:
                raw_ctx.setdefault("page_count", int(page_count))

            for field_name in ("congress_gov_doc_title", "source_link_text"):
                val = detail_rec.get(field_name)
                if isinstance(val, str) and val.strip() and field_name not in raw_ctx:
                    raw_ctx[field_name] = val.strip()

            if context_overrides_by_doc_key and dk in context_overrides_by_doc_key:
                override_ctx = sanitize_channel2_context(context_overrides_by_doc_key[dk])
                raw_ctx.update(override_ctx)

            cleaned_doc, user_prompt, tw_sha256, ctx_sha256 = build_two_channel_prompt_and_hashes(
                win.get("p12_text"),
                context=raw_ctx or None,
                filename_for_filter=str(win.get("filename") or ""),
            )
            eff_sha_hex_dedup = str(detail_rec["effective_body_sha_hex"])
            dedup_key = compute_dedup_key(eff_sha_hex_dedup, tw_sha256, ctx_sha256)

            is_det, det_status, det_reason = _deterministic_disposition(
                win,
                preextract_non_usable=preextract_non_usable,
            )
            det_core = (
                _build_deterministic_core(
                    det_status,
                    reason=str(det_reason or "non_usable"),
                    text_status=str(win.get("text_status") or ""),
                )
                if is_det and det_status is not None
                else None
            )
            det_source = f"deterministic_v7:{det_reason}" if is_det else None

            yield {
                "list_row": int(win["list_row"]) if win.get("list_row") is not None else detail_rec["list_row"],
                "link_key": lk_bytes,
                "link_key_hex": lk_hex,
                "doc_key": dk,
                "saved_body": detail_rec["saved_body"],
                "saved_body_hex": detail_rec["saved_body_hex"],
                "effective_body_sha": detail_rec["effective_body_sha"],
                "effective_body_sha_hex_for_dedup": eff_sha_hex_dedup,
                "effective_body_sha_hex": (
                    detail_rec["effective_body_sha"].hex() if detail_rec["effective_body_sha"] is not None else None
                ),
                "package_id": detail_rec["package_id"],
                "text_window_spec": tw_spec,
                "text_window_sha256": tw_sha256,
                "context_sha256": ctx_sha256,
                "dedup_key": dedup_key,
                "cleaned_doc_text": cleaned_doc,
                "user_prompt": user_prompt,
                "text_status": str(win.get("text_status") or ""),
                "window_source": str(win.get("window_source") or ""),
                "p3_rescued": bool(win.get("p3_rescued", False)),
                "is_deterministic": is_det,
                "deterministic_docmeta_source": det_source,
                "deterministic_core": det_core,
            }
    finally:
        # Release large lookup structures immediately once window streaming completes.
        details_by_lk.clear()
        omitted_by_lk.clear()
        release_ctx_by_lk.clear()
        rescue_pages.clear()
        seen_streamed_pairs.clear()


def _load_jsonl_tolerant_tail(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Stream an append-only JSONL file in binary mode, ignoring only a crash-truncated trailing line."""
    rows: list[dict[str, Any]] = []
    truncated_tail = 0
    pending_bad: tuple[int, Exception] | None = None
    line_no = 0
    with path.open("rb") as fh:
        for raw_line in fh:
            line_no += 1
            if not raw_line.strip():
                continue
            if pending_bad is not None:
                bad_no, bad_exc = pending_bad
                raise ValueError(f"Corrupt JSONL line {bad_no} in {path}: {bad_exc}") from bad_exc
            try:
                text_line = raw_line.decode("utf-8")
                obj = json.loads(text_line)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                pending_bad = (line_no, exc)
                continue
            if not isinstance(obj, dict):
                raise ValueError(f"Expected JSON object on line {line_no} in {path}.")
            rows.append(obj)
    if pending_bad is not None:
        truncated_tail = 1
    return rows, truncated_tail


def _load_checkpoint_state(
    checkpoints_dir: str | Path,
    *,
    expected_codebook_version: str | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, int]]:
    """Load validated `shard_*.jsonl` records separately from unvalidated `raw_qwen3_stream.jsonl`."""
    ckpt_path = Path(checkpoints_dir)
    if not ckpt_path.exists():
        return (
            {},
            {},
            {
                "shard_files": 0,
                "loaded_records": 0,
                "raw_stream_candidates": 0,
                "truncated_tail_lines": 0,
            },
        )

    loaded_shards: dict[str, dict[str, Any]] = {}
    truncated_total = 0
    shard_files = sorted(ckpt_path.glob("shard_*.jsonl"))
    for sf in shard_files:
        rows, trunc = _load_jsonl_tolerant_tail(sf)
        truncated_total += trunc
        for rec in rows:
            rec_cb = rec.get("codebook_version")
            if expected_codebook_version is not None and rec_cb is not None and rec_cb != expected_codebook_version:
                raise ValueError(
                    f"Checkpoint shard {sf} has codebook_version={rec_cb!r}, expected {expected_codebook_version!r}."
                )
            dkey = str(rec.get("dedup_key") or "").strip().lower()
            if _SHA256_HEX_RE.fullmatch(dkey) and isinstance(rec.get("core"), Mapping):
                loaded_shards[dkey] = rec

    raw_candidates: dict[str, dict[str, Any]] = {}
    raw_stream = ckpt_path / RAW_STREAM_CHECKPOINT_FILENAME
    if raw_stream.is_file():
        rows, trunc = _load_jsonl_tolerant_tail(raw_stream)
        truncated_total += trunc
        for rec in rows:
            dkey = str(rec.get("dedup_key") or rec.get("doc_key") or "").strip().lower()
            if _SHA256_HEX_RE.fullmatch(dkey) and dkey not in loaded_shards:
                raw_candidates[dkey] = rec

    return loaded_shards, raw_candidates, {
        "shard_files": len(shard_files),
        "loaded_records": len(loaded_shards),
        "raw_stream_candidates": len(raw_candidates),
        "truncated_tail_lines": truncated_total,
    }


def load_checkpoint_predictions(
    checkpoints_dir: str | Path,
    *,
    expected_codebook_version: str | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Load completed `dedup_key -> prediction` records from append-only `shard_*.jsonl` checkpoints."""
    loaded_shards, _, stats = _load_checkpoint_state(
        checkpoints_dir,
        expected_codebook_version=expected_codebook_version,
    )
    return loaded_shards, stats


def _inspect_shard_for_append(path: Path, max_records_per_shard: int) -> tuple[bool, int]:
    """Return `(is_clean_to_append, valid_line_count)` checking binary newline termination & UTF-8/JSON tail."""
    size = path.stat().st_size
    if size == 0:
        return True, 0
    raw = path.read_bytes()
    if not raw.endswith(b"\n"):
        return False, max_records_per_shard
    non_empty_lines = [ln for ln in raw.splitlines() if ln.strip()]
    if len(non_empty_lines) >= max_records_per_shard:
        return False, len(non_empty_lines)
    try:
        last_obj = json.loads(non_empty_lines[-1].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False, max_records_per_shard
    if not isinstance(last_obj, dict):
        return False, max_records_per_shard
    return True, len(non_empty_lines)


def _parse_shard_index(path: Path) -> int | None:
    stem = path.stem
    if not stem.startswith("shard_"):
        return None
    suffix = stem[len("shard_") :]
    return int(suffix) if suffix.isdigit() else None


def _append_checkpoint_records(
    ckpt_dir: Path,
    records: Sequence[Mapping[str, Any]],
    *,
    max_records_per_shard: int = _MAX_RECORDS_PER_SHARD,
) -> list[Path]:
    """Append records across rotated `shard_NNNNNN.jsonl` files bounded by `max_records_per_shard`."""
    if not records:
        return []
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    written_paths: list[Path] = []
    existing = sorted(
        ckpt_dir.glob("shard_*.jsonl"),
        key=lambda p: (n if (n := _parse_shard_index(p)) is not None else -1, p.name),
    )

    idx = 0
    total = len(records)
    parsed_nums = [n for n in (_parse_shard_index(p) for p in existing) if n is not None]
    next_shard_num = (max(parsed_nums) + 1) if parsed_nums else len(existing)
    if existing:
        is_clean, cur_count = _inspect_shard_for_append(existing[-1], max_records_per_shard)
        if is_clean and cur_count < max_records_per_shard:
            take = min(total, max_records_per_shard - cur_count)
            _append_jsonl_atomic(existing[-1], records[:take])
            written_paths.append(existing[-1])
            idx += take

    while idx < total:
        target = ckpt_dir / f"shard_{next_shard_num:06d}.jsonl"
        next_shard_num += 1
        chunk = records[idx : idx + max_records_per_shard]
        _append_jsonl_atomic(target, chunk)
        written_paths.append(target)
        idx += len(chunk)

    return written_paths


def _invoke_infer_batch_fn(
    infer_batch_fn: Callable[..., Any],
    batch: Sequence[Mapping[str, Any]],
    *,
    core_schema: Mapping[str, Any],
    max_tokens: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    sig = inspect.signature(infer_batch_fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if accepts_var_kw or "core_schema" in params:
        kwargs["core_schema"] = core_schema
    if accepts_var_kw or "max_tokens" in params:
        kwargs["max_tokens"] = max_tokens
    raw_res = infer_batch_fn(batch, **kwargs)
    if isinstance(raw_res, tuple) and len(raw_res) == 2:
        items, stats = raw_res
        return [dict(x) for x in items], dict(stats or {})
    return [dict(x) for x in raw_res], {}


def _run_qwen3_runtime_infer(
    pending_examples: Sequence[Mapping[str, Any]],
    *,
    core_schema: Mapping[str, Any],
    lora_adapter: str | Path,
    model_dir: str = "4b",
    max_tokens: int = DEFAULT_MAX_TOKENS,
    batch_size: int = 8,
    chunk_size: int = 64,
    rolling: bool = False,
    raw_stream_jsonl: Path | None,
    check_preflight: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Lazily import `student_train` + `student_data` ONLY for live `--lora-adapter` sweeps."""
    try:
        from .student_data import COMPACT_STAGE1_SYSTEM_PROMPT
        from .student_train import run_qwen3_inference_batch
    except ImportError as exc:
        raise RuntimeError(
            "Local student runtime requires `congress_docmeta.v7.student_train` and "
            "`congress_docmeta.v7.student_data` (from ct-pqi5). Use `infer_batch_fn` or `--dry-run` "
            "for CPU-only execution."
        ) from exc

    adapter_examples = [
        {
            **dict(ex),
            "doc_key": str(ex["dedup_key"]),
            "system_prompt": str(ex.get("system_prompt") or COMPACT_STAGE1_SYSTEM_PROMPT),
        }
        for ex in pending_examples
    ]
    kwargs: dict[str, Any] = {
        "core_schema": core_schema,
        "lora_adapter": lora_adapter,
        "model_dir": model_dir,
        "max_tokens": max_tokens,
        "batch_size": batch_size,
        "chunk_size": chunk_size,
        "out_jsonl": raw_stream_jsonl,
        "check_preflight": check_preflight,
    }
    if rolling:
        kwargs["rolling"] = True
    raw_results, stats = run_qwen3_inference_batch(
        adapter_examples,
        **kwargs,
    )
    by_dedup = {str(r["doc_key"]): r for r in raw_results}
    ordered: list[dict[str, Any]] = []
    for ex in pending_examples:
        dk_dedup = str(ex["dedup_key"])
        res = by_dedup.get(dk_dedup)
        if res is None:
            raise RuntimeError(f"Runtime student adapter omitted result for dedup_key={dk_dedup}.")
        ordered.append({**res, "dedup_key": dk_dedup, "doc_key": ex["doc_key"]})
    return ordered, stats


def plan_sweep(
    *,
    body_text_root: str | Path,
    detail_parquet: str | Path,
    details_parquet: str | Path | None = None,
    ocr_rescue_parquet: str | Path | None = None,
    handoff: str | Path | None = None,
    list_parquet: str | Path | None = None,
    links_parquet: str | Path | None = None,
    sources_parquet: str | Path | None = None,
    meetings_parquet: str | Path | None = None,
    out_dir: str | Path | None = None,
    limit: int | None = None,
    preextract_non_usable: bool = False,
    require_pointer: bool = True,
    verify_file_sha256: bool = False,
    verify_row_hashes: bool = True,
    use_release_context: bool = True,
    omit_null_saved_body: bool = False,
) -> dict[str, Any]:
    """Stream windows + join `details` + compute SHA-256 deduplication plan without running inference."""
    total_rows = 0
    deterministic_rows = 0
    deterministic_reasons: Counter[str] = Counter()
    text_statuses: Counter[str] = Counter()
    window_sources: Counter[str] = Counter()
    unique_dedup_keys: set[str] = set()
    context_populated = 0
    inferred_rows = 0
    omissions: list[dict[str, str]] = []

    for row in _iter_streamed_sweep_rows(
        body_text_root=body_text_root,
        detail_parquet=detail_parquet,
        details_parquet=details_parquet,
        ocr_rescue_parquet=ocr_rescue_parquet,
        handoff=handoff,
        list_parquet=list_parquet,
        links_parquet=links_parquet,
        sources_parquet=sources_parquet,
        meetings_parquet=meetings_parquet,
        limit=limit,
        require_pointer=require_pointer,
        verify_file_sha256=verify_file_sha256,
        verify_row_hashes=verify_row_hashes,
        preextract_non_usable=preextract_non_usable,
        use_release_context=use_release_context,
        omit_null_saved_body=omit_null_saved_body,
        omissions_collector=omissions,
    ):
        total_rows += 1
        text_statuses[row["text_status"]] += 1
        window_sources[row["window_source"]] += 1
        if "<<<DOCUMENT_CONTEXT>>>" in row["user_prompt"]:
            context_populated += 1
        if row["is_deterministic"]:
            deterministic_rows += 1
            deterministic_reasons[str(row["deterministic_docmeta_source"])] += 1
        else:
            inferred_rows += 1
            unique_dedup_keys.add(row["dedup_key"])

    ckpt_stats = {
        "shard_files": 0,
        "loaded_records": 0,
        "raw_stream_candidates": 0,
        "truncated_tail_lines": 0,
    }
    completed_hits = 0
    if out_dir is not None:
        ckpt_map, ckpt_stats = load_checkpoint_predictions(
            Path(out_dir) / CHECKPOINTS_DIRNAME,
            expected_codebook_version=codebook_version(),
        )
        completed_hits = sum(1 for k in unique_dedup_keys if k in ckpt_map)

    return {
        "status": "planned",
        "codebook_version": codebook_version(),
        "text_window_spec": DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
        "total_rows": total_rows,
        "omitted_null_saved_body_count": len(omissions),
        "deterministic_rows": deterministic_rows,
        "deterministic_breakdown": dict(sorted(deterministic_reasons.items())),
        "inferred_rows": inferred_rows,
        "unique_dedup_tuples": len(unique_dedup_keys),
        "dedup_saved_rows": inferred_rows - len(unique_dedup_keys),
        "completed_checkpoint_tuples": completed_hits,
        "pending_infer_tuples": len(unique_dedup_keys) - completed_hits,
        "context_populated_rows": context_populated,
        "text_status_counts": dict(sorted(text_statuses.items())),
        "window_source_counts": dict(sorted(window_sources.items())),
        "checkpoint_state": ckpt_stats,
    }


def _row_to_manifest_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "list_row": row["list_row"],
        "link_key_hex": row["link_key_hex"],
        "doc_key": row["doc_key"],
        "saved_body_hex": row["saved_body_hex"],
        "effective_body_sha_hex": row["effective_body_sha_hex"],
        "package_id": row["package_id"],
        "text_window_spec": row["text_window_spec"],
        "text_window_sha256": row["text_window_sha256"],
        "context_sha256": row["context_sha256"],
        "dedup_key": row["dedup_key"],
        "text_status": row["text_status"],
        "window_source": row["window_source"],
        "is_deterministic": bool(row["is_deterministic"]),
        "deterministic_docmeta_source": row["deterministic_docmeta_source"],
        "deterministic_core": row["deterministic_core"],
    }


def _is_decode_failure(res: Mapping[str, Any]) -> bool:
    return (
        res.get("valid_json") is False
        or res.get("valid_schema") is False
        or res.get("finish_reason") == "length"
    )


def run_sweep(
    *,
    body_text_root: str | Path,
    detail_parquet: str | Path,
    out_dir: str | Path,
    details_parquet: str | Path | None = None,
    ocr_rescue_parquet: str | Path | None = None,
    handoff: str | Path | None = None,
    list_parquet: str | Path | None = None,
    links_parquet: str | Path | None = None,
    sources_parquet: str | Path | None = None,
    meetings_parquet: str | Path | None = None,
    context_overrides_by_doc_key: Mapping[str, Mapping[str, Any]] | None = None,
    lora_adapter: str | Path | None = None,
    infer_batch_fn: Callable[..., Any] | None = None,
    run_name: str = "qwen35_4b_r2_sft",
    docmeta_source_prefix: str = "student_v7_3b",
    model_dir: str = "4b",
    max_tokens: int = DEFAULT_MAX_TOKENS,
    batch_size: int = 8,
    chunk_size: int = 64,
    macro_batch_size: int = DEFAULT_MACRO_BATCH_SIZE,
    rolling: bool = False,
    limit: int | None = None,
    resume: bool = False,
    dry_run: bool = False,
    preextract_non_usable: bool = False,
    check_preflight: bool = True,
    require_pointer: bool = True,
    verify_file_sha256: bool = False,
    verify_row_hashes: bool = True,
    use_release_context: bool = True,
    omit_null_saved_body: bool = False,
    quarantine_decode_failures: bool = False,
    system_prompt: str | None = None,
) -> dict[str, Any]:
    """Execute the resumable CPU-orchestrated sweep with bounded macro-batches and SHA-256 deduplication."""
    if batch_size <= 0:
        raise ValueError(f"batch_size must be positive; got {batch_size}")
    if max_tokens <= 0:
        raise ValueError(f"max_tokens must be positive; got {max_tokens}")
    if chunk_size <= 0:
        raise ValueError(f"chunk_size must be positive; got {chunk_size}")
    if macro_batch_size <= 0:
        raise ValueError(f"macro_batch_size must be positive; got {macro_batch_size}")
    if not run_name or not run_name.strip():
        raise ValueError("run_name must be non-empty.")
    if not docmeta_source_prefix or not docmeta_source_prefix.strip():
        raise ValueError("docmeta_source_prefix must be non-empty.")

    has_adapter = bool(lora_adapter and str(lora_adapter).strip())
    if not dry_run and infer_batch_fn is None and not has_adapter:
        raise ValueError("Either `infer_batch_fn`, `lora_adapter`, or `dry_run=True` must be supplied.")
    if not dry_run and infer_batch_fn is None and has_adapter:
        adapter_path = Path(str(lora_adapter)).expanduser()
        if not adapter_path.exists():
            raise FileNotFoundError(f"Missing --lora-adapter path: {adapter_path}")

    out_path = Path(out_dir).resolve()
    ckpt_dir = out_path / CHECKPOINTS_DIRNAME
    has_existing_ckpt = ckpt_dir.is_dir() and (
        any(ckpt_dir.glob("shard_*.jsonl")) or (ckpt_dir / RAW_STREAM_CHECKPOINT_FILENAME).is_file()
    )
    if has_existing_ckpt and not resume and not dry_run:
        raise FileExistsError(
            f"Checkpoints already exist in {ckpt_dir}. Pass resume=True (--resume) or use a fresh out_dir."
        )

    cb_ver = codebook_version()
    default_source = f"{docmeta_source_prefix}:{run_name}"
    meta_path = out_path / SWEEP_META_FILENAME
    if resume and meta_path.is_file():
        prev_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if prev_meta.get("codebook_version") and prev_meta["codebook_version"] != cb_ver:
            raise ValueError(
                f"Cannot resume across codebook_version change: checkpoint={prev_meta['codebook_version']} vs current={cb_ver}"
            )
        if prev_meta.get("run_name") and prev_meta["run_name"] != run_name:
            raise ValueError(
                f"Cannot resume across run_name mismatch: checkpoint={prev_meta['run_name']!r} vs current={run_name!r}"
            )
        if prev_meta.get("docmeta_source_prefix") and prev_meta["docmeta_source_prefix"] != docmeta_source_prefix:
            raise ValueError(
                "Cannot resume across docmeta_source_prefix mismatch: "
                f"checkpoint={prev_meta['docmeta_source_prefix']!r} vs current={docmeta_source_prefix!r}"
            )
        if prev_meta.get("text_window_spec") and prev_meta["text_window_spec"] != DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC:
            raise ValueError(
                f"Cannot resume across text_window_spec change: {prev_meta['text_window_spec']!r}"
            )

    if resume:
        loaded_shards, raw_stream_candidates, ckpt_load_stats = _load_checkpoint_state(
            ckpt_dir,
            expected_codebook_version=cb_ver,
        )
        completed_shard_keys: set[str] = set(loaded_shards.keys())
        loaded_shards.clear()
    else:
        completed_shard_keys = set()
        raw_stream_candidates = {}
        ckpt_load_stats = {
            "shard_files": 0,
            "loaded_records": 0,
            "raw_stream_candidates": 0,
            "truncated_tail_lines": 0,
        }

    core_schema = strict_json_schema(CoreEnvelopeExtraction)
    newly_inferred = 0
    retried_decode_count = 0
    quarantined_decode_failure_count = 0
    promoted_raw_stream_count = 0
    rejected_raw_stream_count = 0
    inference_stats_list: list[dict[str, Any]] = []
    decode_failures_path = out_path / DECODE_FAILURES_FILENAME
    raw_stream_path = ckpt_dir / RAW_STREAM_CHECKPOINT_FILENAME

    if not dry_run:
        out_path.mkdir(parents=True, exist_ok=True)
        ckpt_dir.mkdir(parents=True, exist_ok=True)

    def _correlate_results(
        examples: Sequence[Mapping[str, Any]],
        raw_results: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        by_dedup = {str(r["dedup_key"]): dict(r) for r in raw_results if r.get("dedup_key")}
        by_doc_key = {str(r["doc_key"]): dict(r) for r in raw_results if r.get("doc_key")}
        matched: list[dict[str, Any]] = []
        for idx, ex in enumerate(examples):
            dkey = str(ex["dedup_key"])
            dk = str(ex["doc_key"])
            res = by_dedup.get(dkey) or by_doc_key.get(dk)
            if res is None and len(raw_results) == len(examples):
                res = dict(raw_results[idx])
            if res is None:
                raise RuntimeError(f"Inference callback omitted output for doc_key={dk!r}, dedup_key={dkey}.")
            matched.append(res)
        return matched

    def _infer_one_slice(
        examples: Sequence[Mapping[str, Any]],
        *,
        effective_max_tokens: int,
        stream_path: Path | None,
    ) -> list[dict[str, Any]]:
        if not examples:
            return []
        if infer_batch_fn is not None:
            raw_results, batch_stats = _invoke_infer_batch_fn(
                infer_batch_fn,
                examples,
                core_schema=core_schema,
                max_tokens=effective_max_tokens,
            )
            if batch_stats:
                inference_stats_list.append(batch_stats)
            return _correlate_results(examples, raw_results)

        raw_results, rt_stats = _run_qwen3_runtime_infer(
            examples,
            core_schema=core_schema,
            lora_adapter=str(lora_adapter),
            model_dir=model_dir,
            max_tokens=effective_max_tokens,
            batch_size=batch_size,
            chunk_size=chunk_size,
            rolling=rolling,
            raw_stream_jsonl=stream_path,
            check_preflight=check_preflight,
        )
        if rt_stats:
            inference_stats_list.append(rt_stats)
        return _correlate_results(examples, raw_results)

    def _build_ckpt_record(
        ex: Mapping[str, Any],
        res: Mapping[str, Any],
        norm_core: dict[str, Any],
        norm_spec: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return {
            "dedup_key": str(ex["dedup_key"]),
            "effective_body_sha_hex": ex["effective_body_sha_hex"],
            "text_window_sha256": ex["text_window_sha256"],
            "context_sha256": ex["context_sha256"],
            "rep_doc_key": str(ex["doc_key"]),
            "docmeta_source": str(res.get("docmeta_source") or default_source),
            "codebook_version": cb_ver,
            "core": norm_core,
            "specialist": norm_spec,
        }

    def _process_inferred_slice(
        slice_examples: Sequence[dict[str, Any]],
        pass1_results: Sequence[dict[str, Any]],
    ) -> tuple[bool, bool]:
        nonlocal newly_inferred, retried_decode_count, quarantined_decode_failure_count
        valid_ckpt_recs: list[dict[str, Any]] = []
        retry_examples: list[dict[str, Any]] = []
        non_decode_errors: list[Exception] = []

        for ex, res in zip(slice_examples, pass1_results):
            if _is_decode_failure(res):
                retry_examples.append(ex)
                continue
            core_raw = res.get("core") if "core" in res else res
            spec_raw = res.get("specialist")
            doc_txt = _extract_doc_text_from_prompt(str(ex["user_prompt"]))
            try:
                norm_core, norm_spec = _validate_and_normalize_prediction(
                    core_raw=core_raw,
                    specialist_raw=spec_raw,
                    cleaned_doc_text=doc_txt,
                )
            except ValueError as exc:
                non_decode_errors.append(exc)
                continue
            valid_ckpt_recs.append(_build_ckpt_record(ex, res, norm_core, norm_spec))

        persistent_failures: list[dict[str, Any]] = []
        if retry_examples:
            retried_decode_count += len(retry_examples)
            retry_max_tokens = max(max_tokens + 256, 1024)
            retry_results = _infer_one_slice(
                retry_examples,
                effective_max_tokens=retry_max_tokens,
                stream_path=None,
            )
            for ex, r_res in zip(retry_examples, retry_results):
                if _is_decode_failure(r_res):
                    persistent_failures.append(
                        {
                            "dedup_key": str(ex["dedup_key"]),
                            "rep_doc_key": str(ex["doc_key"]),
                            "effective_body_sha_hex": ex["effective_body_sha_hex"],
                            "text_window_sha256": ex["text_window_sha256"],
                            "context_sha256": ex["context_sha256"],
                            "valid_json": r_res.get("valid_json"),
                            "valid_schema": r_res.get("valid_schema"),
                            "finish_reason": r_res.get("finish_reason"),
                            "raw_text": r_res.get("raw_text"),
                            "retry_max_tokens": retry_max_tokens,
                            "error": "persistent_decode_failure",
                        }
                    )
                    continue
                core_raw = r_res.get("core") if "core" in r_res else r_res
                spec_raw = r_res.get("specialist")
                doc_txt = _extract_doc_text_from_prompt(str(ex["user_prompt"]))
                try:
                    norm_core, norm_spec = _validate_and_normalize_prediction(
                        core_raw=core_raw,
                        specialist_raw=spec_raw,
                        cleaned_doc_text=doc_txt,
                    )
                except ValueError as exc:
                    persistent_failures.append(
                        {
                            "dedup_key": str(ex["dedup_key"]),
                            "rep_doc_key": str(ex["doc_key"]),
                            "effective_body_sha_hex": ex["effective_body_sha_hex"],
                            "text_window_sha256": ex["text_window_sha256"],
                            "context_sha256": ex["context_sha256"],
                            "valid_json": r_res.get("valid_json"),
                            "valid_schema": r_res.get("valid_schema"),
                            "finish_reason": r_res.get("finish_reason"),
                            "raw_text": r_res.get("raw_text"),
                            "retry_max_tokens": retry_max_tokens,
                            "error": str(exc),
                        }
                    )
                    continue
                valid_ckpt_recs.append(_build_ckpt_record(ex, r_res, norm_core, norm_spec))

        # Always flush valid items in this slice BEFORE failing or quarantining failures.
        if valid_ckpt_recs:
            _append_checkpoint_records(ckpt_dir, valid_ckpt_recs)
            for rec in valid_ckpt_recs:
                completed_shard_keys.add(str(rec["dedup_key"]))
            newly_inferred += len(valid_ckpt_recs)

        if persistent_failures:
            _append_jsonl_atomic(decode_failures_path, persistent_failures)
            quarantined_decode_failure_count += len(persistent_failures)
            if not quarantine_decode_failures:
                raise ValueError(
                    f"Persistent decode failure(s) for {len(persistent_failures)} item(s); "
                    f"logged to {decode_failures_path}."
                )

        if non_decode_errors:
            raise non_decode_errors[0]

        return (bool(persistent_failures), bool(non_decode_errors))

    def _flush_macro_batch(macro_examples: list[dict[str, Any]]) -> None:
        if not macro_examples:
            return

        if infer_batch_fn is not None:
            # Validate, retry, and checkpoint each chunk_size slice so mid-macro crashes keep prior chunks.
            for start in range(0, len(macro_examples), chunk_size):
                chunk = macro_examples[start : start + chunk_size]
                pass1_results = _infer_one_slice(
                    chunk,
                    effective_max_tokens=max_tokens,
                    stream_path=None,
                )
                _process_inferred_slice(chunk, pass1_results)
        else:
            if raw_stream_path.is_file():
                raw_stream_path.unlink(missing_ok=True)
            pass1_results = _infer_one_slice(
                macro_examples,
                effective_max_tokens=max_tokens,
                stream_path=raw_stream_path,
            )
            had_fail, had_err = _process_inferred_slice(macro_examples, pass1_results)
            if raw_stream_path.is_file() and not had_fail and not had_err:
                raw_stream_path.unlink(missing_ok=True)

        macro_examples.clear()

    total_rows = 0
    seen_dedup_keys: set[str] = set()
    macro_batch: list[dict[str, Any]] = []
    promoted_buffer: list[dict[str, Any]] = []
    deterministic_rows = 0
    inferred_rows = 0
    reused_from_ckpt = 0
    reused_unique_tuples = 0
    pending_dry_run_tuples = 0
    text_statuses: Counter[str] = Counter()
    window_sources: Counter[str] = Counter()
    omissions: list[dict[str, str]] = []

    manifest_path = out_path / ROWS_MANIFEST_FILENAME
    tmp_manifest_path: Path | None = None
    manifest_fh = None
    if not dry_run:
        fd_m, tmp_m_name = tempfile.mkstemp(prefix=f".{ROWS_MANIFEST_FILENAME}.", suffix=".tmp", dir=str(out_path))
        tmp_manifest_path = Path(tmp_m_name)
        manifest_fh = os.fdopen(fd_m, "w", encoding="utf-8")

    try:
        for row in _iter_streamed_sweep_rows(
            body_text_root=body_text_root,
            detail_parquet=detail_parquet,
            details_parquet=details_parquet,
            ocr_rescue_parquet=ocr_rescue_parquet,
            handoff=handoff,
            list_parquet=list_parquet,
            links_parquet=links_parquet,
            sources_parquet=sources_parquet,
            meetings_parquet=meetings_parquet,
            context_overrides_by_doc_key=context_overrides_by_doc_key,
            limit=limit,
            require_pointer=require_pointer,
            verify_file_sha256=verify_file_sha256,
            verify_row_hashes=verify_row_hashes,
            preextract_non_usable=preextract_non_usable,
            use_release_context=use_release_context,
            omit_null_saved_body=omit_null_saved_body,
            omissions_collector=omissions,
        ):
            total_rows += 1
            text_statuses[row["text_status"]] += 1
            window_sources[row["window_source"]] += 1
            if manifest_fh is not None:
                manifest_fh.write(json.dumps(_row_to_manifest_entry(row), ensure_ascii=False, separators=(",", ":")) + "\n")

            if row["is_deterministic"]:
                deterministic_rows += 1
                continue

            inferred_rows += 1
            dkey = row["dedup_key"]
            first_seen = dkey not in seen_dedup_keys
            seen_dedup_keys.add(dkey)

            if dkey in completed_shard_keys:
                reused_from_ckpt += 1
                if first_seen:
                    reused_unique_tuples += 1
                continue

            if first_seen and dkey in raw_stream_candidates:
                raw_rec = raw_stream_candidates.pop(dkey)
                if not _is_decode_failure(raw_rec):
                    try:
                        norm_core, norm_spec = _validate_and_normalize_prediction(
                            core_raw=raw_rec.get("core") if "core" in raw_rec else raw_rec,
                            specialist_raw=raw_rec.get("specialist"),
                            cleaned_doc_text=row["cleaned_doc_text"],
                        )
                    except ValueError:
                        rejected_raw_stream_count += 1
                    else:
                        ckpt_rec = {
                            "dedup_key": dkey,
                            "effective_body_sha_hex": row["effective_body_sha_hex_for_dedup"],
                            "text_window_sha256": row["text_window_sha256"],
                            "context_sha256": row["context_sha256"],
                            "rep_doc_key": row["doc_key"],
                            "docmeta_source": str(raw_rec.get("docmeta_source") or default_source),
                            "codebook_version": cb_ver,
                            "core": norm_core,
                            "specialist": norm_spec,
                        }
                        if not dry_run:
                            promoted_buffer.append(ckpt_rec)
                            if len(promoted_buffer) >= _MAX_RECORDS_PER_SHARD:
                                _append_checkpoint_records(ckpt_dir, promoted_buffer)
                                promoted_buffer.clear()
                        completed_shard_keys.add(dkey)
                        promoted_raw_stream_count += 1
                        reused_from_ckpt += 1
                        reused_unique_tuples += 1
                        continue
                else:
                    rejected_raw_stream_count += 1

            if first_seen:
                if dry_run:
                    pending_dry_run_tuples += 1
                    continue
                ex_dict: dict[str, Any] = {
                    "doc_key": row["doc_key"],
                    "dedup_key": dkey,
                    "effective_body_sha_hex": row["effective_body_sha_hex_for_dedup"],
                    "text_window_sha256": row["text_window_sha256"],
                    "context_sha256": row["context_sha256"],
                    "user_prompt": row["user_prompt"],
                }
                if system_prompt is not None:
                    ex_dict["system_prompt"] = system_prompt
                macro_batch.append(ex_dict)
                if len(macro_batch) >= macro_batch_size:
                    _flush_macro_batch(macro_batch)

        if dry_run:
            return {
                "status": "dry_run",
                "dry_run": True,
                "run_name": run_name,
                "codebook_version": cb_ver,
                "text_window_spec": DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
                "total_rows": total_rows,
                "omitted_null_saved_body_count": len(omissions),
                "deterministic_rows": deterministic_rows,
                "inferred_rows": inferred_rows,
                "unique_dedup_tuples": len(seen_dedup_keys),
                "dedup_saved_rows": inferred_rows - len(seen_dedup_keys),
                "reused_from_checkpoint_tuples": reused_unique_tuples,
                "promoted_raw_stream_count": promoted_raw_stream_count,
                "rejected_raw_stream_count": rejected_raw_stream_count,
                "pending_infer_tuples": pending_dry_run_tuples,
                "newly_inferred_tuples": 0,
                "text_status_counts": dict(sorted(text_statuses.items())),
                "window_source_counts": dict(sorted(window_sources.items())),
                "checkpoint_state": ckpt_load_stats,
            }

        # Promote validated raw_qwen3_stream records into rotated shard_*.jsonl EVEN when pending == 0!
        if promoted_buffer:
            _append_checkpoint_records(ckpt_dir, promoted_buffer)
            promoted_buffer.clear()

        if macro_batch:
            _flush_macro_batch(macro_batch)

        if raw_stream_path.is_file() and not raw_stream_candidates:
            raw_stream_path.unlink(missing_ok=True)
        elif raw_stream_path.is_file() and raw_stream_candidates and limit is None:
            # All valid records in the full stream were promoted; drop remaining unreferenced/invalid entries.
            raw_stream_path.unlink(missing_ok=True)

        assert manifest_fh is not None and tmp_manifest_path is not None
        manifest_fh.flush()
        os.fsync(manifest_fh.fileno())
        manifest_fh.close()
        manifest_fh = None
        os.replace(tmp_manifest_path, manifest_path)
        _fsync_dir(out_path)
        tmp_manifest_path = None
    except BaseException:
        if manifest_fh is not None:
            manifest_fh.close()
        if tmp_manifest_path is not None and tmp_manifest_path.exists():
            tmp_manifest_path.unlink(missing_ok=True)
        raise

    if omit_null_saved_body or omissions:
        omissions_payload = "".join(
            json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n" for entry in omissions
        ).encode("utf-8")
        _write_atomic_bytes(out_path / OMISSIONS_FILENAME, omissions_payload)

    _write_atomic_json(
        meta_path,
        {
            "run_name": run_name,
            "docmeta_source_prefix": docmeta_source_prefix,
            "docmeta_source": default_source,
            "codebook_version": cb_ver,
            "text_window_spec": DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
            "lora_adapter": str(lora_adapter) if lora_adapter else None,
            "omit_null_saved_body": bool(omit_null_saved_body),
            "omitted_null_saved_body_count": len(omissions),
        },
    )

    summary = {
        "status": "completed",
        "dry_run": False,
        "run_name": run_name,
        "docmeta_source": default_source,
        "codebook_version": cb_ver,
        "text_window_spec": DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
        "total_rows": total_rows,
        "omitted_null_saved_body_count": len(omissions),
        "deterministic_rows": deterministic_rows,
        "inferred_rows": inferred_rows,
        "unique_dedup_tuples": len(seen_dedup_keys),
        "dedup_saved_rows": inferred_rows - len(seen_dedup_keys),
        "reused_from_checkpoint_tuples": reused_unique_tuples,
        "reused_from_checkpoint_rows": reused_from_ckpt,
        "promoted_raw_stream_count": promoted_raw_stream_count,
        "rejected_raw_stream_count": rejected_raw_stream_count,
        "newly_inferred_tuples": newly_inferred,
        "retried_decode_count": retried_decode_count,
        "quarantined_decode_failure_count": quarantined_decode_failure_count,
        "text_status_counts": dict(sorted(text_statuses.items())),
        "window_source_counts": dict(sorted(window_sources.items())),
        "checkpoint_state": ckpt_load_stats,
        "inference_stats": inference_stats_list,
        "out_dir": str(out_path),
        "rows_manifest_path": str(manifest_path),
        "checkpoints_dir": str(ckpt_dir),
    }
    _write_atomic_json(out_path / RUN_SUMMARY_FILENAME, summary)
    return summary


def _iter_manifest_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"Expected JSON object on line {line_no} of {path}.")
            yield obj


def assemble_docmeta_v7_sidecar(
    rows: Iterable[Mapping[str, Any]],
    predictions_by_dedup_key: Mapping[str, Mapping[str, Any]],
    *,
    out_dir: str | Path,
    predictions_by_doc_key: Mapping[str, Mapping[str, Any]] | None = None,
    default_docmeta_source: str = "student_v7_3b:default",
    base_url: str = DEFAULT_BASE_URL,
    version: str = DEFAULT_DATASET_VERSION,
    date_published: str | None = None,
) -> dict[str, Any]:
    """Assemble, validate fail-closed, and atomically emit `docmeta_v7.parquet`, Croissant, and DCAT-3."""
    cb_ver = codebook_version()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    base = base_url.rstrip("/")
    pub_date = date_published or datetime.now(timezone.utc).date().isoformat()

    seen_links: set[bytes] = set()
    seen_docs: set[str] = set()
    seen_pairs: set[tuple[bytes, str]] = set()
    sidecar_rows: list[dict[str, Any]] = []
    source_counts: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    genre_counts: Counter[str] = Counter()

    for idx, row in enumerate(rows):
        raw_lk = row.get("link_key")
        if raw_lk is None and row.get("link_key_hex"):
            lk_hex = str(row["link_key_hex"]).strip().lower()
            raw_lk = bytes.fromhex(lk_hex) if _LINK_HEX_RE.fullmatch(lk_hex) else lk_hex
        raw_sb = row.get("saved_body")
        if raw_sb is None and row.get("saved_body_hex"):
            sb_hex = str(row["saved_body_hex"]).strip().lower()
            raw_sb = bytes.fromhex(sb_hex) if _SHA256_HEX_RE.fullmatch(sb_hex) else sb_hex
        raw_eff = row.get("effective_body_sha")
        if raw_eff is None and row.get("effective_body_sha_hex"):
            raw_eff = row.get("effective_body_sha_hex")

        lk, dk, sb, eff_sb = _validate_identity_fields(
            link_key=raw_lk,
            doc_key=row.get("doc_key"),
            saved_body=raw_sb,
            effective_body_sha=raw_eff,
            row_label=f"row[{idx}]",
        )
        assert sb is not None
        pair = (lk, dk)
        if lk in seen_links:
            raise ValueError(f"Duplicate link_key in sidecar assembly: {lk.hex()}.")
        if dk in seen_docs:
            raise ValueError(f"Duplicate doc_key in sidecar assembly: {dk!r}.")
        if pair in seen_pairs:
            raise ValueError(f"Duplicate (link_key, doc_key) pair in sidecar assembly: ({lk.hex()}, {dk!r}).")
        seen_links.add(lk)
        seen_docs.add(dk)
        seen_pairs.add(pair)

        tw_spec = str(row.get("text_window_spec") or DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC)
        if tw_spec not in SUPPORTED_TEXT_WINDOW_SPECS:
            raise ValueError(f"Unsupported text_window_spec {tw_spec!r} for doc_key={dk!r}.")

        raw_window_text = row.get("cleaned_doc_text")
        if raw_window_text is None:
            raw_window_text = row.get("p12_text")
        if raw_window_text is not None:
            cleaned_win = strip_invisible_format_chars(str(raw_window_text))
            tw_sha = _sha256_bytes(cleaned_win.encode("utf-8"))
            provided_sha = row.get("text_window_sha256")
            if provided_sha is not None and str(provided_sha).strip().lower() != tw_sha:
                raise ValueError(
                    f"text_window_sha256 mismatch for doc_key={dk!r}: "
                    f"expected {tw_sha}, got {provided_sha!r}."
                )
        else:
            cleaned_win = None
            tw_sha = str(row.get("text_window_sha256") or "").strip().lower()
            if not _SHA256_HEX_RE.fullmatch(tw_sha):
                raise ValueError(f"Invalid text_window_sha256 for doc_key={dk!r}: {tw_sha!r}.")

        if row.get("is_deterministic") and row.get("deterministic_core") is not None:
            core_raw = row["deterministic_core"]
            spec_raw = None
            docmeta_source = str(row.get("deterministic_docmeta_source") or "deterministic_v7:non_usable")
        else:
            pred = None
            dkey = str(row.get("dedup_key") or "").strip().lower()
            if dkey and dkey in predictions_by_dedup_key:
                pred = predictions_by_dedup_key[dkey]
            elif predictions_by_doc_key and dk in predictions_by_doc_key:
                pred = predictions_by_doc_key[dk]
            if pred is None:
                raise KeyError(f"Missing prediction for doc_key={dk!r}, dedup_key={dkey!r}.")
            core_raw = pred.get("core") if "core" in pred else pred
            spec_raw = pred.get("specialist")
            docmeta_source = str(pred.get("docmeta_source") or row.get("docmeta_source") or default_docmeta_source)

        core_norm, spec_norm = _validate_and_normalize_prediction(
            core_raw=core_raw,
            specialist_raw=spec_raw,
            cleaned_doc_text=cleaned_win,
        )

        status_val = str(core_norm["status"])
        status_counts[status_val] += 1
        source_counts[docmeta_source] += 1

        if status_val == DocStatus.usable.value:
            genre_val = str(core_norm["primary_genre"])
            genre_counts[genre_val] += 1
            subkind_val = core_norm.get("subkind")
            arch_dk = map_genre_to_document_kind(genre_val, subkind=subkind_val)
            cg_types = map_genre_to_congress_gov(genre_val)
            dh_codes = map_genre_to_docs_house_gov(genre_val)
            lcgft_uris = map_genre_to_lcgft(genre_val)
            spec_json = (
                json.dumps(spec_norm, ensure_ascii=False, separators=(",", ":"))
                if spec_norm is not None
                else None
            )
            media_fmt = core_norm.get("media_format")
            is_pkt = bool(core_norm.get("is_packet", False))
            contains_g = list(core_norm.get("contains_genres") or [])
            spec_fam = core_norm.get("specialist_family")
        else:
            genre_val = None
            subkind_val = None
            arch_dk = None
            cg_types = []
            dh_codes = []
            lcgft_uris = []
            spec_json = None
            media_fmt = None
            is_pkt = False
            contains_g = []
            spec_fam = None

        pkg_raw = row.get("package_id")
        pkg_val = str(pkg_raw) if isinstance(pkg_raw, str) and pkg_raw.strip() else None

        sidecar_rows.append(
            {
                "link_key": lk,
                "doc_key": dk,
                "saved_body": sb,
                "effective_body_sha": eff_sb,
                "package_id": pkg_val,
                "docmeta_source": docmeta_source,
                "codebook_version": cb_ver,
                "text_window_spec": tw_spec,
                "text_window_sha256": tw_sha,
                "status": status_val,
                "media_format": media_fmt,
                "is_packet": is_pkt,
                "contains_genres": contains_g,
                "primary_genre": genre_val,
                "archive_document_kind": arch_dk,
                "specialist_family": spec_fam,
                "subkind": subkind_val,
                "verbatim_title": core_norm.get("verbatim_title"),
                "doc_date": core_norm.get("doc_date"),
                "chamber": core_norm.get("chamber"),
                "congress": int(core_norm["congress"]) if core_norm.get("congress") is not None else None,
                "committees": list(core_norm.get("committees") or []),
                "gist": core_norm.get("gist"),
                "topics": list(core_norm.get("topics") or []),
                "specialist_payload_json": spec_json,
                "strict_v7_valid": True,
                "crosswalk_congress_gov_types": cg_types,
                "crosswalk_docs_house_codes": dh_codes,
                "crosswalk_lcgft_uris": lcgft_uris,
            }
        )

    schema = release_sidecar_arrow_schema()
    table = pa.Table.from_pylist(sidecar_rows, schema=schema)
    sidecar_errors = validate_release_sidecar_table(table)
    if sidecar_errors:
        raise ValueError(f"Release sidecar validation failed ({len(sidecar_errors)} errors): {sidecar_errors[:10]}")

    parquet_path = out_path / SIDECAR_FILENAME
    croissant_path = out_path / CROISSANT_FILENAME
    dcat3_path = out_path / DCAT3_FILENAME

    fd_pq, tmp_pq_name = tempfile.mkstemp(prefix=f".{SIDECAR_FILENAME}.", suffix=".tmp", dir=str(out_path))
    os.close(fd_pq)
    tmp_pq = Path(tmp_pq_name)

    fd_cr, tmp_cr_name = tempfile.mkstemp(prefix=f".{CROISSANT_FILENAME}.", suffix=".tmp", dir=str(out_path))
    tmp_cr = Path(tmp_cr_name)

    fd_dc, tmp_dc_name = tempfile.mkstemp(prefix=f".{DCAT3_FILENAME}.", suffix=".tmp", dir=str(out_path))
    tmp_dc = Path(tmp_dc_name)

    try:
        pq.write_table(table, tmp_pq, compression="zstd")
        with tmp_pq.open("r+b") as pq_fh:
            pq_fh.flush()
            os.fsync(pq_fh.fileno())
        pq_sha = _sha256_file(tmp_pq)
        pq_size = tmp_pq.stat().st_size

        parquet_url = f"{base}/{SIDECAR_FILENAME}"
        croissant_url = f"{base}/{CROISSANT_FILENAME}"
        crosswalk_url = f"{base}/crosswalk_v7_0.yaml"
        codebook_url = f"{base}/codebook_v7_0.yaml"

        croissant = build_croissant_manifest(
            dataset_id=base,
            url=base,
            version=version,
            date_published=pub_date,
            parquet_filename=SIDECAR_FILENAME,
            parquet_url=parquet_url,
            parquet_sha256=pq_sha,
            parquet_byte_size=pq_size,
            crosswalk_url=crosswalk_url,
            codebook_url=codebook_url,
            codebook_ver=cb_ver,
            record_count=table.num_rows,
            fields_spec=SIDECAR_CROISSANT_FIELDS_SPEC,
            annotation_protocol=(
                f"Versioned codebook_v7.0 (sha256={cb_ver}); V7.3b Apple Silicon local student "
                f"with Two-Channel Context (`{DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC}`), "
                "Pydantic v2 CoreEnvelopeExtraction validation, and deterministic fallback for held/empty bodies."
            ),
        )
        cr_errs = validate_croissant_manifest(croissant, expected_columns=table.column_names)
        if cr_errs:
            raise ValueError(f"Croissant manifest validation failed: {cr_errs}")
        cr_bytes = (json.dumps(croissant, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        with os.fdopen(fd_cr, "wb") as cr_fh:
            fd_cr = -1
            cr_fh.write(cr_bytes)
            cr_fh.flush()
            os.fsync(cr_fh.fileno())
        cr_sha = _sha256_bytes(cr_bytes)

        dcat3 = build_dcat3_catalog(
            dataset_id=base,
            version=version,
            issued=pub_date,
            modified=pub_date,
            parquet_url=parquet_url,
            parquet_sha256=pq_sha,
            parquet_byte_size=pq_size,
            croissant_url=croissant_url,
            croissant_sha256=cr_sha,
            crosswalk_url=crosswalk_url,
            codebook_ver=cb_ver,
            version_notes=f"DocMeta V7 release sidecar ({version}) locked to codebook_v7.0 sha256={cb_ver}",
        )
        dc_errs = validate_dcat3_catalog(dcat3)
        if dc_errs:
            raise ValueError(f"DCAT-3 catalog validation failed: {dc_errs}")
        dc_bytes = (json.dumps(dcat3, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        with os.fdopen(fd_dc, "wb") as dc_fh:
            fd_dc = -1
            dc_fh.write(dc_bytes)
            dc_fh.flush()
            os.fsync(dc_fh.fileno())

        os.replace(tmp_pq, parquet_path)
        os.replace(tmp_cr, croissant_path)
        os.replace(tmp_dc, dcat3_path)
        _fsync_dir(out_path)
    except BaseException:
        for open_fd in (fd_cr, fd_dc):
            if open_fd >= 0:
                try:
                    os.close(open_fd)
                except OSError:
                    pass
        for t in (tmp_pq, tmp_cr, tmp_dc):
            if t.exists():
                t.unlink(missing_ok=True)
        raise

    summary = {
        "status": "assembled",
        "rows": table.num_rows,
        "parquet_path": str(parquet_path),
        "parquet_sha256": pq_sha,
        "parquet_byte_size": pq_size,
        "croissant_path": str(croissant_path),
        "croissant_sha256": cr_sha,
        "dcat3_path": str(dcat3_path),
        "codebook_version": cb_ver,
        "docmeta_source_counts": dict(sorted(source_counts.items())),
        "status_counts": dict(sorted(status_counts.items())),
        "genre_counts": dict(sorted(genre_counts.items())),
    }
    _write_atomic_json(out_path / ASSEMBLE_SUMMARY_FILENAME, summary)
    return summary


def assemble_from_sweep_dir(
    out_dir: str | Path,
    *,
    body_text_root: str | Path | None = None,
    detail_parquet: str | Path | None = None,
    details_parquet: str | Path | None = None,
    ocr_rescue_parquet: str | Path | None = None,
    handoff: str | Path | None = None,
    list_parquet: str | Path | None = None,
    links_parquet: str | Path | None = None,
    sources_parquet: str | Path | None = None,
    meetings_parquet: str | Path | None = None,
    limit: int | None = None,
    run_name: str = "qwen35_4b_r2_sft",
    docmeta_source_prefix: str = "student_v7_3b",
    base_url: str = DEFAULT_BASE_URL,
    version: str = DEFAULT_DATASET_VERSION,
    date_published: str | None = None,
    preextract_non_usable: bool = False,
    require_pointer: bool = True,
    verify_file_sha256: bool = False,
    verify_row_hashes: bool = True,
    omit_null_saved_body: bool = False,
) -> dict[str, Any]:
    """Assemble `docmeta_v7.parquet`, Croissant, and DCAT-3 from a sweep directory's checkpoints."""
    out_path = Path(out_dir).resolve()
    cb_ver = codebook_version()
    ckpt_dir = out_path / CHECKPOINTS_DIRNAME
    preds_by_dedup, _ = load_checkpoint_predictions(ckpt_dir, expected_codebook_version=cb_ver)

    failures_path = out_path / DECODE_FAILURES_FILENAME
    if failures_path.is_file():
        failure_rows, _ = _load_jsonl_tolerant_tail(failures_path)
        unresolved = [
            f
            for f in failure_rows
            if str(f.get("dedup_key") or "").strip().lower() not in preds_by_dedup
        ]
        if unresolved:
            raise ValueError(
                f"Cannot assemble sidecar: {len(unresolved)} unresolved decode failure(s) remain in {failures_path}."
            )

    meta_path = out_path / SWEEP_META_FILENAME
    default_source = f"{docmeta_source_prefix}:{run_name}"
    omitted_count = 0
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("docmeta_source"):
            default_source = str(meta["docmeta_source"])
        if meta.get("omitted_null_saved_body_count") is not None:
            omitted_count = int(meta["omitted_null_saved_body_count"])

    omissions_path = out_path / OMISSIONS_FILENAME
    if omissions_path.is_file():
        omitted_rows, _ = _load_jsonl_tolerant_tail(omissions_path)
        omitted_count = max(omitted_count, len(omitted_rows))

    manifest_path = out_path / ROWS_MANIFEST_FILENAME
    omissions_live: list[dict[str, str]] = []
    if manifest_path.is_file():
        rows_iter: Iterable[Mapping[str, Any]] = _iter_manifest_jsonl(manifest_path)
    elif body_text_root is not None and detail_parquet is not None:
        rows_iter = (
            _row_to_manifest_entry(r)
            for r in _iter_streamed_sweep_rows(
                body_text_root=body_text_root,
                detail_parquet=detail_parquet,
                details_parquet=details_parquet,
                ocr_rescue_parquet=ocr_rescue_parquet,
                handoff=handoff,
                list_parquet=list_parquet,
                links_parquet=links_parquet,
                sources_parquet=sources_parquet,
                meetings_parquet=meetings_parquet,
                limit=limit,
                require_pointer=require_pointer,
                verify_file_sha256=verify_file_sha256,
                verify_row_hashes=verify_row_hashes,
                preextract_non_usable=preextract_non_usable,
                omit_null_saved_body=omit_null_saved_body,
                omissions_collector=omissions_live,
            )
        )
    else:
        raise FileNotFoundError(
            f"Missing {manifest_path}; pass --body-text-root and --detail-parquet to stream rows for assembly."
        )

    summary = assemble_docmeta_v7_sidecar(
        rows_iter,
        preds_by_dedup,
        out_dir=out_path,
        default_docmeta_source=default_source,
        base_url=base_url,
        version=version,
        date_published=date_published,
    )
    if omissions_live:
        omitted_count = max(omitted_count, len(omissions_live))
    summary["omitted_null_saved_body_count"] = omitted_count
    _write_atomic_json(out_path / ASSEMBLE_SUMMARY_FILENAME, summary)
    return summary


def validate_sweep_outputs(
    out_dir: str | Path,
    *,
    parquet_path: str | Path | None = None,
    croissant_path: str | Path | None = None,
    dcat3_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate `docmeta_v7.parquet`, Croissant JSON-LD, and DCAT-3 JSON-LD parity fail-closed."""
    out_path = Path(out_dir).resolve()
    pq_p = Path(parquet_path).resolve() if parquet_path is not None else (out_path / SIDECAR_FILENAME)
    cr_p = Path(croissant_path).resolve() if croissant_path is not None else (out_path / CROISSANT_FILENAME)
    dc_p = Path(dcat3_path).resolve() if dcat3_path is not None else (out_path / DCAT3_FILENAME)

    errors: list[str] = []
    if not pq_p.is_file():
        errors.append(f"Missing Parquet sidecar: {pq_p}")
        return {"ok": False, "errors": errors}

    table = pq.read_table(pq_p)
    errors.extend(validate_release_sidecar_table(table))
    pq_sha = _sha256_file(pq_p)
    pq_size = pq_p.stat().st_size

    cr_sha: str | None = None
    if not cr_p.is_file():
        errors.append(f"Missing Croissant manifest: {cr_p}")
    else:
        try:
            cr_obj = json.loads(cr_p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid Croissant JSON in {cr_p}: {exc}")
            cr_obj = None
        if cr_obj is not None:
            cr_sha = _sha256_file(cr_p)
            errors.extend(validate_croissant_manifest(cr_obj, expected_columns=table.column_names))
            pq_dists = [
                d
                for d in (cr_obj.get("distribution") or [])
                if isinstance(d, Mapping) and d.get("@id") == "docmeta-v7-parquet"
            ]
            if not pq_dists:
                errors.append("Croissant manifest missing 'docmeta-v7-parquet' distribution.")
            else:
                d0 = pq_dists[0]
                if d0.get("sha256") != pq_sha:
                    errors.append(f"Croissant parquet sha256 mismatch: {d0.get('sha256')} != {pq_sha}")
                expected_size = f"{pq_size} B"
                if d0.get("contentSize") is None:
                    errors.append("Croissant parquet distribution missing required contentSize.")
                elif d0.get("contentSize") != expected_size:
                    errors.append(f"Croissant parquet contentSize mismatch: {d0.get('contentSize')} != {expected_size}")
            rs_list = cr_obj.get("recordSet") or []
            rec_cnt = None
            if rs_list and isinstance(rs_list[0], Mapping):
                data_entries = rs_list[0].get("data") or []
                if data_entries and isinstance(data_entries[0], Mapping):
                    rec_cnt = data_entries[0].get("recordCount")
            if rec_cnt is None:
                errors.append("Croissant recordSet[0] missing required data[0].recordCount.")
            elif int(rec_cnt) != table.num_rows:
                errors.append(f"Croissant recordCount mismatch: {rec_cnt} != {table.num_rows}")

    if not dc_p.is_file():
        errors.append(f"Missing DCAT-3 catalog: {dc_p}")
    else:
        try:
            dc_obj = json.loads(dc_p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid DCAT-3 JSON in {dc_p}: {exc}")
            dc_obj = None
        if dc_obj is not None:
            errors.extend(validate_dcat3_catalog(dc_obj))
            datasets = [
                ds
                for ds in (dc_obj.get("dcat:dataset") or [])
                if isinstance(ds, Mapping) and ds.get("@type") == "dcat:Dataset"
            ]
            if datasets:
                dists = datasets[0].get("dcat:distribution") or []
                pq_dc = [d for d in dists if isinstance(d, Mapping) and str(d.get("@id", "")).endswith("#dist-parquet")]
                if not pq_dc:
                    errors.append("DCAT-3 catalog missing '#dist-parquet' distribution.")
                else:
                    chk = (pq_dc[0].get("spdx:checksum") or {}).get("spdx:checksumValue")
                    if chk != pq_sha:
                        errors.append(f"DCAT-3 parquet checksum mismatch: {chk} != {pq_sha}")
                    bs = pq_dc[0].get("dcat:byteSize")
                    if bs is None:
                        errors.append("DCAT-3 parquet distribution missing required dcat:byteSize.")
                    elif int(bs) != pq_size:
                        errors.append(f"DCAT-3 parquet byteSize mismatch: {bs} != {pq_size}")
                if cr_sha is not None:
                    cr_dc = [
                        d for d in dists if isinstance(d, Mapping) and str(d.get("@id", "")).endswith("#dist-croissant")
                    ]
                    if not cr_dc:
                        errors.append("DCAT-3 catalog missing '#dist-croissant' distribution.")
                    else:
                        cr_chk = (cr_dc[0].get("spdx:checksum") or {}).get("spdx:checksumValue")
                        if cr_chk != cr_sha:
                            errors.append(f"DCAT-3 croissant checksum mismatch: {cr_chk} != {cr_sha}")

    return {
        "ok": len(errors) == 0,
        "rows": table.num_rows,
        "parquet_path": str(pq_p),
        "parquet_sha256": pq_sha,
        "parquet_byte_size": pq_size,
        "croissant_path": str(cr_p),
        "croissant_sha256": cr_sha,
        "dcat3_path": str(dc_p),
        "errors": errors,
    }


__all__ = [
    "ASSEMBLE_SUMMARY_FILENAME",
    "CHECKPOINTS_DIRNAME",
    "CROISSANT_FILENAME",
    "DCAT3_FILENAME",
    "DECODE_FAILURES_FILENAME",
    "DEFAULT_BASE_URL",
    "DEFAULT_DATASET_VERSION",
    "DEFAULT_MACRO_BATCH_SIZE",
    "DEFAULT_MAX_TOKENS",
    "OMISSIONS_FILENAME",
    "RAW_STREAM_CHECKPOINT_FILENAME",
    "ROWS_MANIFEST_FILENAME",
    "RUN_SUMMARY_FILENAME",
    "SIDECAR_CROISSANT_FIELDS_SPEC",
    "SIDECAR_FILENAME",
    "SWEEP_META_FILENAME",
    "assemble_docmeta_v7_sidecar",
    "assemble_from_sweep_dir",
    "build_two_channel_prompt_and_hashes",
    "compute_dedup_key",
    "load_checkpoint_predictions",
    "load_details_index",
    "load_release_context_maps",
    "plan_sweep",
    "run_sweep",
    "sanitize_channel2_context",
    "validate_sweep_outputs",
]

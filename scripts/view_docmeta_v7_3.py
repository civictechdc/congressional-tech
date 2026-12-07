"""Local interactive corpus viewer for DocMeta V7.3a.1 (`docmeta_v7_3.parquet`).

Serves a zero-CDN interactive web inspector on localhost backed by DuckDB and a
lightweight byte-offset index into the paired 9K source-text candidate JSONL files,
plus published-release joins (`detail.parquet`, `sources.parquet`) and a `/api/raw/`
caching proxy for inline PDF/HTML/XML inspection and download.

Usage:
    .venv/bin/python scripts/view_docmeta_v7_3.py
    .venv/bin/python scripts/view_docmeta_v7_3.py --port 8733 --no-open
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import sys
import threading
from typing import Any
import urllib.error
from urllib.parse import parse_qs, unquote, urlparse
import urllib.request
import webbrowser
import zlib

import duckdb

from congress_shared.custody import write_atomic_bytes

ROOT = Path(__file__).resolve().parents[1]
_PKG_SRC = ROOT / "packages" / "congress_docmeta" / "src"
if _PKG_SRC.is_dir() and str(_PKG_SRC) not in sys.path:
    sys.path.insert(0, str(_PKG_SRC))

from congress_docmeta.v7.ppi_anchor import (  # noqa: E402
    AnchorReviewStore,
    DEFAULT_ANCHOR_SEED,
    DEFAULT_ANCHOR_SIZE,
    DEFAULT_ANCHOR_SPLIT,
    _file_sha256,
    extract_4tuple,
    sample_stratified_anchor,
    score_prediction_against_gold,
    summarize_ppi_anchor,
)
from congress_docmeta.v7.safeguards import (  # noqa: E402
    RoutingConfig,
    evaluate_promotion_gate,
    route_predictions_for_escalation,
)

try:
    from viewer_publication.body_text_slices import strip_invisible_format_chars
except ImportError:  # pragma: no cover - fallback when run outside package env
    _INVISIBLE_FORMAT_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f\ufeff\u00ad]")

    def strip_invisible_format_chars(text: str) -> str:
        """Strip bidi/zero-width invisible format characters matching `body_text_slices`."""
        return _INVISIBLE_FORMAT_RE.sub("", text) if text else text


DEFAULT_ARCHIVE_ROOT = ROOT / ".cache/archive-release"
DEFAULT_PARQUET = DEFAULT_ARCHIVE_ROOT / "docmeta-v7-corpus/sealed/docmeta_v7_3.parquet"
DEFAULT_RELEASE_ROOT = DEFAULT_ARCHIVE_ROOT / "published-releases"
DEFAULT_BLOB_CACHE = ROOT / ".cache/docmeta-viewer-blobs"
DEFAULT_RAW_BASE = "https://congressional-data.spicygov.ai"
DEFAULT_HTML = Path(__file__).resolve().with_name("docmeta_v7_3_viewer.html")
NULL_SENTINEL = "__NULL__"

FACET_COLUMNS: tuple[tuple[str, str], ...] = (
    ("split", "varchar"),
    ("status", "varchar"),
    ("primary_genre", "varchar"),
    ("specialist_family", "varchar"),
    ("verdict", "varchar"),
    ("chamber", "varchar"),
    ("media_format", "varchar"),
    ("specialist_teacher", "varchar"),
    ("is_packet", "bool"),
)

SORT_CLAUSES: dict[str, str] = {
    "default": "g.split ASC, g.primary_genre ASC NULLS LAST, g.doc_key ASC",
    "date_desc": "g.doc_date DESC NULLS LAST, g.congress DESC NULLS LAST, g.doc_key ASC",
    "date_asc": "g.doc_date ASC NULLS LAST, g.congress ASC NULLS LAST, g.doc_key ASC",
    "title_asc": "lower(coalesce(g.verbatim_title, c.filename, g.doc_key)) ASC, g.doc_key ASC",
    "congress_desc": "g.congress DESC NULLS LAST, g.doc_date DESC NULLS LAST, g.doc_key ASC",
    "random": "random()",
}

FORMAT_MEDIA_MAP: dict[str, str] = {
    "pdf": "application/pdf",
    "html": "text/html",
    "xml": "application/xml",
    "text": "text/plain",
    "txt": "text/plain",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "doc": "application/msword",
    "zip": "application/zip",
}

MEDIA_EXT_MAP: dict[str, str] = {
    "application/pdf": ".pdf",
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/plain": ".txt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/zip": ".zip",
}


def _json_safe(value: Any) -> Any:
    """Recursively convert DuckDB / NumPy / Arrow values into plain JSON types."""
    if value is None:
        return None
    if isinstance(value, (str, bool, int, float)):
        return value
    if hasattr(value, "tolist"):
        return [_json_safe(item) for item in value.tolist()]
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _safe_json_loads(raw: Any) -> Any:
    if raw is None or not isinstance(raw, str):
        return raw if isinstance(raw, (dict, list)) else None
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _exact_slice(text: str | None, start: int, end: int, quote: str) -> bool:
    if not text or not quote or start < 0 or end <= start or end > len(text):
        return False
    return text[start:end] == quote


def _extract_nested_spans(node: Any, path: str, out: list[tuple[str, dict[str, Any]]]) -> None:
    """Walk nested JSON structures and collect every `{quote, start, end}` span object."""
    if isinstance(node, dict):
        quote = node.get("quote")
        start = node.get("start")
        end = node.get("end")
        if (
            isinstance(quote, str)
            and isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
        ):
            out.append((path, node))
        for key, val in node.items():
            child_path = f"{path}.{key}" if path else str(key)
            _extract_nested_spans(val, child_path, out)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _extract_nested_spans(item, f"{path}[{idx}]", out)


def collect_spans(
    row: dict[str, Any],
    raw_text: str | None,
    clean_text: str | None,
) -> list[dict[str, Any]]:
    """Collect and verify title, date, and specialist spans against raw and bidi-clean text."""
    collected: list[tuple[str, str, dict[str, Any]]] = []

    title_span = _safe_json_loads(row.get("title_span_json"))
    if isinstance(title_span, dict) and isinstance(title_span.get("quote"), str):
        collected.append(("title", "title_span", title_span))

    date_spans = _safe_json_loads(row.get("date_spans_json"))
    if isinstance(date_spans, dict) and isinstance(date_spans.get("quote"), str):
        collected.append(("date", "date_spans[0]", date_spans))
    elif isinstance(date_spans, list):
        for idx, item in enumerate(date_spans):
            if isinstance(item, dict) and isinstance(item.get("quote"), str):
                collected.append(("date", f"date_spans[{idx}]", item))

    specialist_payload = _safe_json_loads(row.get("specialist_payload_json"))
    if specialist_payload is not None:
        nested: list[tuple[str, dict[str, Any]]] = []
        _extract_nested_spans(specialist_payload, "", nested)
        for path, item in nested:
            collected.append(("specialist", path or "specialist", item))

    spans: list[dict[str, Any]] = []
    for category, field, item in collected:
        quote = item.get("quote")
        start = item.get("start")
        end = item.get("end")
        if not isinstance(quote, str) or not isinstance(start, int) or not isinstance(end, int):
            continue

        raw_match = _exact_slice(raw_text, start, end, quote)
        clean_match = _exact_slice(clean_text, start, end, quote)
        clean_start: int | None = start if clean_match else None
        clean_end: int | None = end if clean_match else None

        if clean_match:
            status = "exact" if raw_match or raw_text is None else "clean_exact"
        elif raw_match:
            status = "raw_exact"
            if clean_text:
                pos = clean_text.find(quote)
                if pos != -1:
                    clean_start = pos
                    clean_end = pos + len(quote)
                    status = "bidi_reanchored"
        elif clean_text and quote in clean_text:
            pos = clean_text.find(quote)
            clean_start = pos
            clean_end = pos + len(quote)
            status = "substring_fallback"
        elif raw_text is None and clean_text is None:
            status = "no_text"
        else:
            status = "mismatch"

        spans.append(
            {
                "category": category,
                "field": field,
                "quote": quote,
                "start": start,
                "end": end,
                "clean_start": clean_start,
                "clean_end": clean_end,
                "status": status,
                "raw_match": raw_match,
                "clean_match": clean_match,
            }
        )

    spans.sort(key=lambda s: (s["start"], s["end"], s["category"], s["field"]))
    return spans


_ARC_HEADER_RE = re.compile(r"^(\S+)\s+\S+\s+\d{8,14}\s+(\S+)\s+(\d+)$")


def _extract_http_response(payload: bytes) -> tuple[bytes, str | None]:
    """Strip HTTP status/header lines from a captured response block and extract Content-Type."""
    if not payload.startswith(b"HTTP/"):
        return payload, None
    http_sep_len = 4
    http_end = payload.find(b"\r\n\r\n")
    if http_end == -1:
        http_end = payload.find(b"\n\n")
        http_sep_len = 2
    if http_end == -1:
        return payload, None
    http_hdr = payload[:http_end].decode("latin-1", errors="replace")
    ct: str | None = None
    for hline in http_hdr.splitlines()[1:]:
        if ":" in hline:
            hk, hv = hline.split(":", 1)
            if hk.strip().lower() == "content-type":
                ct = hv.split(";", 1)[0].strip().lower() or None
                break
    return payload[http_end + http_sep_len :], ct


def unwrap_warc_or_arc(data: bytes) -> tuple[bytes, str | None]:
    """Unwrap the first HTTP response payload and Content-Type from a WARC or legacy ARC container."""
    total = len(data)
    if data.startswith(b"WARC/"):
        pos = 0
        while pos < total:
            while pos < total and data[pos : pos + 1] in (b"\r", b"\n"):
                pos += 1
            if pos >= total or not data[pos:].startswith(b"WARC/"):
                break

            sep_len = 4
            hdr_end = data.find(b"\r\n\r\n", pos)
            if hdr_end == -1:
                hdr_end = data.find(b"\n\n", pos)
                sep_len = 2
            if hdr_end == -1:
                break

            hdr_text = data[pos:hdr_end].decode("latin-1", errors="replace")
            warc_headers: dict[str, str] = {}
            for line in hdr_text.splitlines()[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    warc_headers[k.strip().lower()] = v.strip()

            try:
                content_len = int(warc_headers.get("content-length", "0"))
            except ValueError:
                break
            body_start = hdr_end + sep_len
            body_end = min(total, body_start + max(0, content_len))
            payload = data[body_start:body_end]
            pos = body_end

            if warc_headers.get("warc-type", "").lower() == "response":
                return _extract_http_response(payload)
        return data, None

    # Legacy Internet Archive ARC v1/v2 container
    pos = 0
    first_nl = data.find(b"\n")
    if first_nl != -1:
        first_line = data[:first_nl].decode("latin-1", errors="replace").rstrip("\r\n")
        if _ARC_HEADER_RE.match(first_line):
            while pos < total:
                while pos < total and data[pos : pos + 1] in (b"\r", b"\n"):
                    pos += 1
                if pos >= total:
                    break
                nl = data.find(b"\n", pos)
                if nl == -1:
                    break
                arc_line = data[pos:nl].decode("latin-1", errors="replace").rstrip("\r\n")
                m = _ARC_HEADER_RE.match(arc_line)
                if not m:
                    break
                rec_url, arc_ct, rec_len_str = m.groups()
                rec_len = int(rec_len_str)
                body_start = nl + 1
                body_end = min(total, body_start + rec_len)
                payload = data[body_start:body_end]
                pos = body_end
                if rec_url.startswith("filedesc://"):
                    continue
                body, http_ct = _extract_http_response(payload)
                fallback_ct = arc_ct.lower() if "/" in arc_ct else None
                return body, http_ct or fallback_ct

    return data, None


def verified_archive_payload(blob: bytes, expected_sha: str) -> bytes | None:
    """Check the archived body before preparing it for source preview."""
    try:
        payload = gzip.decompress(blob) if blob.startswith(b"\x1f\x8b") else blob
    except (OSError, EOFError, zlib.error):
        return None
    if hashlib.sha256(blob).hexdigest() == expected_sha:
        return payload
    if payload is not blob and hashlib.sha256(payload).hexdigest() == expected_sha:
        return payload
    return None


def sniff_media_type(payload: bytes, fallback: str | None) -> str:
    """Detect the true MIME type from leading magic bytes, falling back to metadata."""
    head = payload[:16]
    if b"%PDF-" in head:
        return "application/pdf"
    probe = payload[:512].lstrip().lower()
    if probe.startswith(b"<?xml"):
        return "application/xml"
    if probe.startswith(b"<!doctype html") or probe.startswith(b"<html"):
        return "text/html"
    return fallback or "application/octet-stream"


def sanitize_filename(name: str | None, fallback_sha: str, media_type: str) -> str:
    """Return a header-safe ASCII filename preserving extension when known."""
    cleaned = ""
    if name:
        cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(name).name).strip(" .")
    if not cleaned:
        ext = MEDIA_EXT_MAP.get(media_type, "")
        cleaned = f"{fallback_sha[:16]}{ext}"
    elif "." not in cleaned and media_type in MEDIA_EXT_MAP:
        cleaned = f"{cleaned}{MEDIA_EXT_MAP[media_type]}"
    return cleaned[:180]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def discover_candidate_paths(parquet_path: Path, explicit: list[Path] | None = None) -> list[Path]:
    if explicit is not None:
        return [p for p in explicit if p.exists()]
    parent_corpus = parquet_path.resolve().parent.parent
    defaults = [
        parent_corpus / "candidates_v7_3.jsonl",
        parent_corpus / "topup_budget/candidates_budget_topup.jsonl",
    ]
    return [p for p in defaults if p.exists()]


def discover_release_dir(explicit: Path | None = None) -> Path | None:
    """Return the newest published release directory containing `detail.parquet`."""
    if explicit is not None:
        return explicit if (explicit / "detail.parquet").exists() else None
    if not DEFAULT_RELEASE_ROOT.exists():
        return None
    dirs = [d for d in DEFAULT_RELEASE_ROOT.iterdir() if d.is_dir() and (d / "detail.parquet").exists()]
    if not dirs:
        return None
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    return dirs[0]


def discover_predictions_path(
    split: str = DEFAULT_ANCHOR_SPLIT,
    explicit: Path | None = None,
    *,
    archive_root: Path | None = None,
) -> Path | None:
    """Discover the newest non-empty student predictions JSONL matching ``{split}_predictions.jsonl``."""
    if explicit is not None:
        return explicit if explicit.is_file() else None
    search_root = Path(archive_root) if archive_root is not None else DEFAULT_ARCHIVE_ROOT
    if not search_root.is_dir():
        return None
    candidates = [
        p
        for p in search_root.glob(f"docmeta-v7-student-*/eval/*/{split}_predictions.jsonl")
        if p.is_file() and p.stat().st_size > 0
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.stat().st_size), reverse=True)
    return candidates[0]


class DocMetaCorpusStore:
    """In-memory DuckDB + byte-offset JSONL + release/blob store backing the corpus inspector API."""

    def __init__(
        self,
        parquet_path: Path,
        *,
        candidate_paths: list[Path] | None = None,
        release_dir: Path | None = None,
        raw_base: str = DEFAULT_RAW_BASE,
        blob_cache_dir: Path | None = None,
        predictions_path: Path | None = None,
        baseline_predictions_path: Path | None = None,
        shadow_predictions_path: Path | None = None,
        anchor_split: str = DEFAULT_ANCHOR_SPLIT,
        anchor_size: int = DEFAULT_ANCHOR_SIZE,
        anchor_seed: int = DEFAULT_ANCHOR_SEED,
        anchor_file: Path | None = None,
    ) -> None:
        self.parquet_path = Path(parquet_path).resolve()
        if not self.parquet_path.exists():
            raise FileNotFoundError(f"Parquet file not found: {self.parquet_path}")

        self.sealed_dir = self.parquet_path.parent
        self.candidate_paths = discover_candidate_paths(self.parquet_path, candidate_paths)
        self.release_dir = Path(release_dir).resolve() if release_dir is not None else None
        self.raw_base = (raw_base or DEFAULT_RAW_BASE).rstrip("/")
        self.blob_cache_dir = Path(blob_cache_dir or DEFAULT_BLOB_CACHE).resolve()
        self.predictions_path = Path(predictions_path).resolve() if predictions_path is not None else None
        self.baseline_predictions_path = (
            Path(baseline_predictions_path).resolve() if baseline_predictions_path is not None else None
        )
        self.shadow_predictions_path = (
            Path(shadow_predictions_path).resolve() if shadow_predictions_path is not None else None
        )
        self.anchor_split = str(anchor_split or DEFAULT_ANCHOR_SPLIT)
        self.anchor_size = max(1, int(anchor_size))
        self.anchor_seed = int(anchor_seed)
        if anchor_file is not None:
            self.anchor_file = Path(anchor_file).resolve()
        else:
            pred_tag = ""
            if self.predictions_path is not None:
                pred_sha = _file_sha256(self.predictions_path) or hashlib.sha256(
                    str(self.predictions_path).encode("utf-8")
                ).hexdigest()
                pred_tag = f"_{pred_sha[:8]}"
            safe_split = re.sub(r"[^A-Za-z0-9._-]+", "_", self.anchor_split).strip("._-") or "split"
            self.anchor_file = (
                self.sealed_dir.parent
                / "ppi_anchor"
                / f"anchor_{safe_split}_n{self.anchor_size}_s{self.anchor_seed}{pred_tag}.jsonl"
            )

        self._lock = threading.Lock()
        self._con = duckdb.connect(":memory:")
        self._con.execute("CREATE TABLE gold AS SELECT * FROM read_parquet(?)", [str(self.parquet_path)])
        self._con.execute(
            """
            CREATE TABLE candidates_meta (
                doc_key VARCHAR,
                filename VARCHAR,
                stratum VARCHAR,
                effective_format VARCHAR,
                source_pool VARCHAR
            )
            """
        )

        self._text_index: dict[str, tuple[Path, int]] = {}
        self._cand_meta: dict[str, dict[str, Any]] = {}
        self._index_candidates()

        self._predictions_by_doc: dict[str, dict[str, Any]] = {}
        if self.predictions_path is not None and self.predictions_path.exists():
            for row in _read_jsonl(self.predictions_path):
                dk = row.get("doc_key")
                if isinstance(dk, str) and dk:
                    self._predictions_by_doc[dk] = row
        self._baseline_predictions_by_doc: dict[str, dict[str, Any]] = {}
        if self.baseline_predictions_path is not None and self.baseline_predictions_path.exists():
            for row in _read_jsonl(self.baseline_predictions_path):
                dk = row.get("doc_key")
                if isinstance(dk, str) and dk:
                    self._baseline_predictions_by_doc[dk] = row
        self._shadow_predictions_by_doc: dict[str, dict[str, Any]] = {}
        if self.shadow_predictions_path is not None and self.shadow_predictions_path.exists():
            for row in _read_jsonl(self.shadow_predictions_path):
                dk = row.get("doc_key")
                if isinstance(dk, str) and dk:
                    self._shadow_predictions_by_doc[dk] = row
        self._anchor_store: AnchorReviewStore | None = None

        self._detail_meta: dict[str, dict[str, Any]] = {}
        self._sources_by_doc: dict[str, list[dict[str, Any]]] = {}
        self._preload_release_links()

        self._quarantined = _read_jsonl(self.sealed_dir / "quarantined_v7_3.jsonl")
        self._deadlocks = _read_jsonl(self.sealed_dir / "deadlocks_v7_3.jsonl")
        manifest_path = self.sealed_dir / "MANIFEST.json"
        self._manifest: dict[str, Any] | None = (
            json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
        )

        self._gold_count = int(self._con.execute("SELECT count(*) FROM gold").fetchone()[0])
        self._text_covered_count = int(
            self._con.execute(
                "SELECT count(*) FROM gold g JOIN candidates_meta c ON g.doc_key = c.doc_key"
            ).fetchone()[0]
        )

    def _index_candidates(self) -> None:
        batch: list[tuple[str, str | None, str | None, str | None, str | None]] = []
        for path in self.candidate_paths:
            with path.open("rb") as fh:
                while True:
                    offset = fh.tell()
                    raw_line = fh.readline()
                    if not raw_line:
                        break
                    if not raw_line.strip():
                        continue
                    obj = json.loads(raw_line)
                    doc_key = obj.get("doc_key")
                    if not isinstance(doc_key, str) or doc_key in self._text_index:
                        continue
                    self._text_index[doc_key] = (path, offset)
                    meta = {
                        "filename": obj.get("filename"),
                        "stratum": obj.get("stratum"),
                        "effective_format": obj.get("effective_format"),
                        "source_pool": obj.get("source_pool"),
                    }
                    self._cand_meta[doc_key] = meta
                    batch.append(
                        (
                            doc_key,
                            meta["filename"],
                            meta["stratum"],
                            meta["effective_format"],
                            meta["source_pool"],
                        )
                    )
        if batch:
            self._con.executemany("INSERT INTO candidates_meta VALUES (?, ?, ?, ?, ?)", batch)

    def _preload_release_links(self) -> None:
        if self.release_dir is None:
            return
        detail_path = self.release_dir / "detail.parquet"
        if not detail_path.exists():
            return

        rows = self._con.execute(
            """
            SELECT
                g.doc_key,
                lower(hex(d.saved_body)) AS saved_body_hex,
                d.saved_suffix,
                d.saved_media_type,
                d.saved_bytes,
                d.format AS detail_format,
                d.filename AS detail_filename,
                d.src_start,
                d.src_len
            FROM gold g
            JOIN read_parquet(?) d
              ON regexp_matches(g.link_key_hex, '^[0-9a-fA-F]+$')
             AND length(g.link_key_hex) % 2 = 0
             AND d.link_key = from_hex(g.link_key_hex)
            """,
            [str(detail_path)],
        ).fetchall()

        ranges: list[tuple[str, int, int]] = []
        for (
            doc_key,
            saved_body_hex,
            saved_suffix,
            saved_media_type,
            saved_bytes,
            detail_format,
            detail_filename,
            src_start,
            src_len,
        ) in rows:
            self._detail_meta[doc_key] = {
                "saved_body_hex": saved_body_hex or None,
                "saved_suffix": saved_suffix if saved_suffix is not None else "",
                "saved_media_type": saved_media_type,
                "saved_bytes": int(saved_bytes) if saved_bytes is not None else None,
                "detail_format": detail_format,
                "detail_filename": detail_filename,
                "src_start": int(src_start) if src_start is not None else None,
                "src_len": int(src_len) if src_len is not None else None,
            }
            if src_start is not None and src_len is not None and int(src_len) > 0:
                ranges.append((doc_key, int(src_start), int(src_len)))

        sources_path = self.release_dir / "sources.parquet"
        if not sources_path.exists() or not ranges:
            return

        self._con.execute(
            "CREATE TEMP TABLE _matched_ranges (doc_key VARCHAR, src_start BIGINT, src_len BIGINT)"
        )
        try:
            self._con.executemany("INSERT INTO _matched_ranges VALUES (?, ?, ?)", ranges)
            src_rows = self._con.execute(
                """
                WITH numbered_sources AS (
                    SELECT
                        row_number() OVER () - 1 AS rn,
                        url,
                        listed_on,
                        link_text,
                        is_saved,
                        CAST(first_seen AS VARCHAR) AS first_seen,
                        doc_type
                    FROM read_parquet(?)
                )
                SELECT
                    r.doc_key,
                    s.rn,
                    s.url,
                    s.listed_on,
                    s.link_text,
                    s.is_saved,
                    s.first_seen,
                    s.doc_type
                FROM _matched_ranges r
                JOIN numbered_sources s
                  ON s.rn >= r.src_start AND s.rn < r.src_start + r.src_len
                ORDER BY r.doc_key, s.is_saved DESC NULLS LAST, s.rn ASC
                """,
                [str(sources_path)],
            ).fetchall()
            for doc_key, rn, url, listed_on, link_text, is_saved, first_seen, doc_type in src_rows:
                bucket = self._sources_by_doc.setdefault(doc_key, [])
                if len(bucket) >= 20:
                    continue
                bucket.append(
                    {
                        "ordinal": int(rn),
                        "url": url,
                        "listed_on": listed_on,
                        "link_text": link_text,
                        "is_saved": bool(is_saved) if is_saved is not None else False,
                        "first_seen": first_seen,
                        "doc_type": doc_type,
                    }
                )
        finally:
            self._con.execute("DROP TABLE IF EXISTS _matched_ranges")

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def build_raw_file_info(self, doc_key: str, row: dict[str, Any]) -> dict[str, Any]:
        """Build raw file location, media type, inline preview mode, and source links for `doc_key`."""
        detail = self._detail_meta.get(doc_key) or {}
        cand = self._cand_meta.get(doc_key) or {}

        sha256_hex = (
            detail.get("saved_body_hex")
            or row.get("effective_body_sha_hex")
            or row.get("body_sha256")
            or ""
        ).lower()
        has_detail_body = bool(detail.get("saved_body_hex"))
        saved_suffix = detail["saved_suffix"] if has_detail_body else ".gz"

        filename = cand.get("filename") or detail.get("detail_filename") or ""
        fmt = (cand.get("effective_format") or detail.get("detail_format") or "").lower()
        inferred_mt = FORMAT_MEDIA_MAP.get(fmt)
        if not inferred_mt and filename:
            ext = Path(filename).suffix.lower().lstrip(".")
            inferred_mt = FORMAT_MEDIA_MAP.get(ext)
        media_type = (detail.get("saved_media_type") or inferred_mt or "application/octet-stream").lower()

        is_container = media_type in {
            "application/warc+gzip",
            "application/arc+gzip",
            "application/warc",
            "application/arc",
        }
        if media_type == "application/pdf":
            preview_kind = "pdf"
        elif (is_container or media_type == "application/octet-stream") and filename.lower().endswith(".pdf"):
            preview_kind = "pdf"
        elif media_type in {"text/html", "application/xhtml+xml"} or is_container:
            preview_kind = "html"
        elif media_type in {"application/xml", "text/xml"} or media_type.endswith("+xml"):
            preview_kind = "xml"
        elif media_type == "application/octet-stream" and filename.lower().endswith(".xml"):
            preview_kind = "xml"
        elif media_type.startswith("text/"):
            preview_kind = "text"
        else:
            preview_kind = "download_only"

        archive_url = (
            f"{self.raw_base}/bodies/sha256/{sha256_hex[:2]}/{sha256_hex}{saved_suffix}"
            if len(sha256_hex) >= 2
            else None
        )

        return {
            "available": bool(sha256_hex),
            "sha256": sha256_hex or None,
            "saved_suffix": saved_suffix,
            "suffix_inferred": not has_detail_body,
            "media_type": media_type,
            "saved_bytes": detail.get("saved_bytes"),
            "preview_kind": preview_kind,
            "archive_url": archive_url,
            "viewer_url": f"/api/raw/{doc_key}" if sha256_hex else None,
            "download_url": f"/api/raw/{doc_key}?download=1" if sha256_hex else None,
            "source_mode_url": f"/api/raw/{doc_key}?mode=source" if sha256_hex else None,
            "sources": self._sources_by_doc.get(doc_key, []),
        }

    def fetch_raw_file(self, doc_key: str) -> tuple[bytes, str, str]:
        """Fetch (via cache or remote R2), gunzip/unwrap, and sniff raw bytes for `doc_key`."""
        with self._lock:
            cur = self._con.execute(
                "SELECT doc_key, effective_body_sha_hex, body_sha256, media_format FROM gold WHERE doc_key = ? LIMIT 1",
                [doc_key],
            )
            row_tuple = cur.fetchone()
        if row_tuple is None:
            raise KeyError(doc_key)

        row = {
            "doc_key": row_tuple[0],
            "effective_body_sha_hex": row_tuple[1],
            "body_sha256": row_tuple[2],
            "media_format": row_tuple[3],
        }
        info = self.build_raw_file_info(doc_key, row)
        sha = info["sha256"]
        if not sha:
            raise FileNotFoundError(f"No SHA-256 associated with doc_key={doc_key}")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"Invalid archive SHA-256 for doc_key={doc_key}: {sha!r}")

        cand = self._cand_meta.get(doc_key) or {}
        detail = self._detail_meta.get(doc_key) or {}
        filename_hint = cand.get("filename") or detail.get("detail_filename")

        if info["suffix_inferred"]:
            candidate_suffixes = [".gz", ".pdf", ""]
        elif info["saved_suffix"] in {"", ".gz", ".pdf"}:
            candidate_suffixes = [info["saved_suffix"]]
        else:
            candidate_suffixes = [info["saved_suffix"] if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", info["saved_suffix"]) else ".gz"]

        candidates = []
        for suffix in candidate_suffixes:
            cache_path = (self.blob_cache_dir / sha[:2] / f"{sha}{suffix}").resolve()
            if not cache_path.is_relative_to(self.blob_cache_dir):
                raise ValueError(f"Refusing cache path outside blob directory: {cache_path}")
            candidates.append((suffix, cache_path))
            if cache_path.is_file():
                payload = verified_archive_payload(cache_path.read_bytes(), sha)
                if payload is not None:
                    break
        else:
            payload = None

        if payload is None:
            invalid_body = any(cache_path.is_file() for _, cache_path in candidates)
            saw_not_found = False
            last_err: Exception | None = None
            for suffix, cache_path in candidates:
                url = f"{self.raw_base}/bodies/sha256/{sha[:2]}/{sha}{suffix}"
                req = urllib.request.Request(url, headers={"User-Agent": "congressional-tech-viewer/1.0"})
                try:
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        fetched = resp.read()
                except urllib.error.HTTPError as exc:
                    last_err = exc
                    if exc.code == HTTPStatus.NOT_FOUND:
                        saw_not_found = True
                        continue
                    raise RuntimeError(f"Upstream HTTP {exc.code} fetching {url}") from exc
                except OSError as exc:
                    raise RuntimeError(f"Upstream fetch failed for {url}: {exc}") from exc

                payload = verified_archive_payload(fetched, sha)
                if payload is None:
                    invalid_body = True
                    continue

                # Preserve mismatched cache bytes before replacing the cache entry.
                if cache_path.is_file():
                    previous = cache_path.read_bytes()
                    if verified_archive_payload(previous, sha) is None:
                        previous_sha = hashlib.sha256(previous).hexdigest()
                        invalid_path = cache_path.with_name(f"{cache_path.name}.invalid-{previous_sha}")
                        write_atomic_bytes(invalid_path, previous)
                write_atomic_bytes(cache_path, fetched)
                break

            if payload is None:
                if invalid_body:
                    raise RuntimeError(f"Raw body failed SHA-256 verification for {doc_key} ({sha})")
                if saw_not_found:
                    raise FileNotFoundError(f"Archive object not found for {doc_key} ({sha})")
                raise RuntimeError(f"Unable to fetch raw file for {doc_key}: {last_err}")

        unwrapped_ct: str | None = None
        if info["media_type"] in {"application/warc+gzip", "application/arc+gzip", "application/warc", "application/arc"} or payload.startswith(b"WARC/"):
            payload, unwrapped_ct = unwrap_warc_or_arc(payload)

        content_type = sniff_media_type(payload, unwrapped_ct or info["media_type"])
        safe_name = sanitize_filename(filename_hint, sha, content_type)
        return payload, content_type, safe_name

    def get_source_text(self, doc_key: str) -> dict[str, Any] | None:
        loc = self._text_index.get(doc_key)
        if loc is None:
            return None
        path, offset = loc
        with path.open("rb") as fh:
            fh.seek(offset)
            obj = json.loads(fh.readline())
        raw_text = obj.get("text")
        clean_text = strip_invisible_format_chars(raw_text) if isinstance(raw_text, str) else None
        bidi_removed = (len(raw_text) - len(clean_text)) if (raw_text is not None and clean_text is not None) else 0
        return {
            "doc_key": doc_key,
            "filename": obj.get("filename"),
            "stratum": obj.get("stratum"),
            "effective_format": obj.get("effective_format"),
            "source_pool": obj.get("source_pool"),
            "raw_text": raw_text,
            "clean_text": clean_text,
            "bidi_chars_removed": bidi_removed,
        }

    def _build_where(
        self,
        params: dict[str, str],
        *,
        exclude_facet: str | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        args: list[Any] = []

        for col, kind in FACET_COLUMNS:
            if col == exclude_facet:
                continue
            val = (params.get(col) or "").strip()
            if not val:
                continue
            if val == NULL_SENTINEL:
                clauses.append(f"g.{col} IS NULL")
            elif kind == "bool":
                if val.lower() in {"true", "1", "yes"}:
                    clauses.append(f"g.{col} IS TRUE")
                elif val.lower() in {"false", "0", "no"}:
                    clauses.append(f"g.{col} IS FALSE")
            else:
                clauses.append(f"g.{col} = ?")
                args.append(val)

        congress_val = (params.get("congress") or "").strip()
        if congress_val:
            if congress_val == NULL_SENTINEL:
                clauses.append("g.congress IS NULL")
            else:
                try:
                    clauses.append("g.congress = ?")
                    args.append(int(congress_val))
                except ValueError:
                    pass

        q = (params.get("q") or "").strip()
        if q:
            like_pat = f"%{q.lower()}%"
            clauses.append(
                "("
                "lower(coalesce(g.doc_key, '')) LIKE ? OR "
                "lower(coalesce(g.link_key_hex, '')) LIKE ? OR "
                "lower(coalesce(g.verbatim_title, '')) LIKE ? OR "
                "lower(coalesce(g.gist, '')) LIKE ? OR "
                "lower(coalesce(g.subkind, '')) LIKE ? OR "
                "lower(coalesce(g.rationale, '')) LIKE ? OR "
                "lower(coalesce(c.filename, '')) LIKE ? OR "
                "lower(array_to_string(coalesce(g.topics, []), ' ')) LIKE ?"
                ")"
            )
            args.extend([like_pat] * 8)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, args

    def _facet_counts_locked(self, params: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
        facets: dict[str, list[dict[str, Any]]] = {}
        for col, kind in FACET_COLUMNS:
            where_sql, args = self._build_where(params, exclude_facet=col)
            rows = self._con.execute(
                f"""
                SELECT g.{col} AS val, count(*) AS cnt
                FROM gold g
                LEFT JOIN candidates_meta c ON g.doc_key = c.doc_key
                {where_sql}
                GROUP BY 1
                ORDER BY 2 DESC, 1 ASC NULLS LAST
                """,
                args,
            ).fetchall()
            out_list: list[dict[str, Any]] = []
            for raw_val, cnt in rows:
                if raw_val is None:
                    key = NULL_SENTINEL
                    label = "(none)"
                elif kind == "bool":
                    key = "true" if raw_val else "false"
                    label = "Packet" if raw_val else "Single doc"
                else:
                    key = str(raw_val)
                    label = key
                out_list.append({"value": key, "label": label, "count": int(cnt)})
            facets[col] = out_list
        return facets

    def get_meta(self) -> dict[str, Any]:
        with self._lock:
            facets = self._facet_counts_locked({})
        manifest_summary: dict[str, Any] | None = None
        if self._manifest is not None:
            manifest_summary = {
                "sealed_at": self._manifest.get("sealed_at"),
                "codebook_version": self._manifest.get("codebook_version"),
                "total_processed": self._manifest.get("total_processed"),
                "gold_count": self._manifest.get("gold_count"),
                "quarantined_count": self._manifest.get("quarantined_count"),
                "deadlock_count": self._manifest.get("deadlock_count"),
            }
        return {
            "parquet_path": str(self.parquet_path),
            "release_dir": str(self.release_dir) if self.release_dir else None,
            "raw_base": self.raw_base,
            "total_gold": self._gold_count,
            "quarantined_count": len(self._quarantined),
            "deadlock_count": len(self._deadlocks),
            "text_covered_count": self._text_covered_count,
            "detail_matched_count": len(self._detail_meta),
            "sources_matched_count": len(self._sources_by_doc),
            "manifest": manifest_summary,
            "facets": facets,
        }

    def query_records(self, params: dict[str, str]) -> dict[str, Any]:
        try:
            page = max(1, int(params.get("page") or 1))
        except ValueError:
            page = 1
        try:
            page_size = min(200, max(1, int(params.get("page_size") or 50)))
        except ValueError:
            page_size = 50
        sort_key = params.get("sort") or "default"
        order_sql = SORT_CLAUSES.get(sort_key, SORT_CLAUSES["default"])
        offset = (page - 1) * page_size

        with self._lock:
            where_sql, args = self._build_where(params)
            total = int(
                self._con.execute(
                    f"""
                    SELECT count(*)
                    FROM gold g
                    LEFT JOIN candidates_meta c ON g.doc_key = c.doc_key
                    {where_sql}
                    """,
                    args,
                ).fetchone()[0]
            )
            cur = self._con.execute(
                f"""
                SELECT
                    g.doc_key,
                    g.link_key_hex,
                    g.split,
                    g.status,
                    g.media_format,
                    g.is_packet,
                    g.primary_genre,
                    g.specialist_family,
                    g.subkind,
                    g.verdict,
                    g.consensus_families,
                    g.specialist_teacher,
                    g.verbatim_title,
                    g.gist,
                    g.doc_date,
                    g.chamber,
                    g.congress,
                    g.committees,
                    c.filename,
                    c.effective_format,
                    c.stratum
                FROM gold g
                LEFT JOIN candidates_meta c ON g.doc_key = c.doc_key
                {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                [*args, page_size, offset],
            )
            cols = [desc[0] for desc in cur.description]
            items = [{col: _json_safe(val) for col, val in zip(cols, row)} for row in cur.fetchall()]
            facets = self._facet_counts_locked(params)

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items,
            "facets": facets,
        }

    def get_record(self, doc_key: str) -> dict[str, Any] | None:
        with self._lock:
            cur = self._con.execute("SELECT * FROM gold WHERE doc_key = ? LIMIT 1", [doc_key])
            row_tuple = cur.fetchone()
            if row_tuple is None:
                return None
            cols = [desc[0] for desc in cur.description]
            row = {col: _json_safe(val) for col, val in zip(cols, row_tuple)}

        text_info = self.get_source_text(doc_key)
        cand_meta = self._cand_meta.get(doc_key, {})
        raw_text = text_info["raw_text"] if text_info else None
        clean_text = text_info["clean_text"] if text_info else None

        spans = collect_spans(row, raw_text, clean_text)
        row["filename"] = cand_meta.get("filename")
        row["stratum"] = cand_meta.get("stratum")
        row["effective_format"] = cand_meta.get("effective_format")
        row["source_pool"] = cand_meta.get("source_pool")
        row["raw_text"] = raw_text
        row["clean_text"] = clean_text
        row["bidi_chars_removed"] = text_info["bidi_chars_removed"] if text_info else 0
        row["title_span"] = _safe_json_loads(row.get("title_span_json"))
        row["date_spans"] = _safe_json_loads(row.get("date_spans_json"))
        row["specialist_payload"] = _safe_json_loads(row.get("specialist_payload_json"))
        row["spans"] = spans
        row["raw_file"] = self.build_raw_file_info(doc_key, row)
        row["student_prediction"] = self._format_student_prediction(row, self._predictions_by_doc.get(doc_key))
        return row

    def _format_student_prediction(
        self,
        gold_row: dict[str, Any],
        pred: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if pred is None:
            return None
        core = pred.get("core") if isinstance(pred.get("core"), dict) else {}
        return {
            "has_prediction": True,
            "split": pred.get("split"),
            "valid_json": bool(pred.get("valid_json", False)),
            "valid_schema": bool(pred.get("valid_schema", False)),
            "finish_reason": pred.get("finish_reason"),
            "elapsed_sec": pred.get("elapsed_sec"),
            "raw_ungrounded_fields": list(pred.get("raw_ungrounded_fields") or []),
            "core": {
                "status": core.get("status"),
                "media_format": core.get("media_format"),
                "is_packet": core.get("is_packet"),
                "primary_genre": core.get("primary_genre"),
                "specialist_family": core.get("specialist_family"),
                "subkind": core.get("subkind"),
                "verbatim_title": core.get("verbatim_title"),
                "doc_date": core.get("doc_date"),
                "chamber": core.get("chamber"),
                "congress": core.get("congress"),
                "committees": core.get("committees"),
                "gist": core.get("gist"),
                "rationale": core.get("rationale"),
            },
            "specialist": pred.get("specialist"),
            "diff": score_prediction_against_gold(gold_row, pred),
        }

    def _load_anchor_split_rows_locked(self) -> list[dict[str, Any]]:
        cur = self._con.execute(
            """
            SELECT
                g.doc_key,
                g.link_key_hex,
                g.effective_body_sha_hex,
                g.body_sha256,
                g.split,
                g.verdict,
                g.consensus_families,
                g.specialist_teacher,
                g.status,
                g.media_format,
                g.is_packet,
                g.contains_genres,
                g.primary_genre,
                g.specialist_family,
                g.subkind,
                g.verbatim_title,
                g.doc_date,
                g.chamber,
                g.congress,
                g.committees,
                g.gist,
                g.rationale,
                g.specialist_payload_json,
                c.filename,
                c.stratum
            FROM gold g
            LEFT JOIN candidates_meta c ON g.doc_key = c.doc_key
            WHERE g.split = ?
            ORDER BY g.doc_key ASC
            """,
            [self.anchor_split],
        )
        cols = [desc[0] for desc in cur.description]
        return [{col: _json_safe(val) for col, val in zip(cols, r)} for r in cur.fetchall()]

    def _ensure_anchor_store_locked(
        self,
        split_rows: list[dict[str, Any]],
    ) -> AnchorReviewStore:
        if self._anchor_store is None:
            self._anchor_store = AnchorReviewStore(self.anchor_file)
        pred_str = str(self.predictions_path) if self.predictions_path is not None else None
        if not self._anchor_store.doc_keys and split_rows:
            matched_rows = [r for r in split_rows if r["doc_key"] in self._predictions_by_doc]
            pool = matched_rows if len(matched_rows) >= min(2, self.anchor_size) else split_rows
            sampled = sample_stratified_anchor(
                pool,
                n=self.anchor_size,
                seed=self.anchor_seed,
                stratum_key="primary_genre",
            )
            self._anchor_store.ensure_initialized(
                sampled,
                split=self.anchor_split,
                seed=self.anchor_seed,
                predictions_path=pred_str,
            )
        elif self._anchor_store.doc_keys and pred_str is not None:
            self._anchor_store.ensure_initialized(
                [],
                split=self.anchor_split,
                seed=self.anchor_seed,
                predictions_path=pred_str,
            )
        return self._anchor_store

    def _build_anchor_item(
        self,
        row: dict[str, Any],
        reviews: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        dk = str(row["doc_key"])
        g_tuple = extract_4tuple(row)
        raw_info = self.build_raw_file_info(dk, row)
        st_pred = self._format_student_prediction(row, self._predictions_by_doc.get(dk))
        rev = reviews.get(dk) or {
            "doc_key": dk,
            "student_ok": None,
            "gold_ok": None,
            "notes": "",
            "reviewed_at": None,
        }
        return {
            "doc_key": dk,
            "split": row.get("split"),
            "filename": row.get("filename"),
            "stratum": row.get("stratum"),
            "verdict": row.get("verdict"),
            "consensus_families": row.get("consensus_families") or [],
            "specialist_teacher": row.get("specialist_teacher"),
            "gold": {
                "status": g_tuple[0],
                "media_format": g_tuple[1],
                "is_packet": g_tuple[2],
                "primary_genre": g_tuple[3],
                "specialist_family": row.get("specialist_family"),
                "subkind": row.get("subkind"),
                "verbatim_title": row.get("verbatim_title"),
                "doc_date": row.get("doc_date"),
                "chamber": row.get("chamber"),
                "congress": row.get("congress"),
                "committees": row.get("committees") or [],
                "gist": row.get("gist"),
                "rationale": row.get("rationale"),
                "specialist_payload": _safe_json_loads(row.get("specialist_payload_json")),
            },
            "student_prediction": st_pred,
            "raw_file": raw_info,
            "review": rev,
        }

    def get_ppi_anchor(self) -> dict[str, Any]:
        """Return the stratified owner calibration anchor set, predictions, and live PPI++ summary."""
        with self._lock:
            split_rows = self._load_anchor_split_rows_locked()
            anchor_store = self._ensure_anchor_store_locked(split_rows)
            row_by_key = {str(r["doc_key"]): r for r in split_rows}
            doc_keys = list(anchor_store.doc_keys)
            reviews = dict(anchor_store.reviews)

        items = [self._build_anchor_item(row_by_key[dk], reviews) for dk in doc_keys if dk in row_by_key]
        summary = summarize_ppi_anchor(
            split_rows,
            self._predictions_by_doc,
            doc_keys,
            reviews,
            seed=self.anchor_seed,
        )
        return {
            "split": self.anchor_split,
            "anchor_size": self.anchor_size,
            "seed": self.anchor_seed,
            "anchor_file": str(self.anchor_file),
            "predictions_path": str(self.predictions_path) if self.predictions_path else None,
            "summary": summary,
            "items": items,
        }

    def save_ppi_review(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist one owner verdict (`student_ok`, `gold_ok`, `notes`) and return refreshed PPI++ stats."""
        doc_key = payload.get("doc_key")
        if not isinstance(doc_key, str) or not doc_key.strip():
            raise ValueError("Missing or invalid string field 'doc_key'")
        doc_key = doc_key.strip()
        student_ok = payload.get("student_ok")
        gold_ok = payload.get("gold_ok")
        if student_ok is not None and not isinstance(student_ok, bool):
            raise ValueError("student_ok must be a boolean or null")
        if gold_ok is not None and not isinstance(gold_ok, bool):
            raise ValueError("gold_ok must be a boolean or null")
        notes = payload.get("notes", "")
        if notes is None:
            notes = ""
        if not isinstance(notes, str):
            raise ValueError("notes must be a string")

        with self._lock:
            split_rows = self._load_anchor_split_rows_locked()
            anchor_store = self._ensure_anchor_store_locked(split_rows)
            row_by_key = {str(r["doc_key"]): r for r in split_rows}
            anchor_store.upsert_review(
                doc_key,
                student_ok=student_ok,
                gold_ok=gold_ok,
                notes=notes,
            )
            doc_keys = list(anchor_store.doc_keys)
            reviews = dict(anchor_store.reviews)

        if doc_key not in row_by_key:
            raise KeyError(doc_key)
        item = self._build_anchor_item(row_by_key[doc_key], reviews)
        summary = summarize_ppi_anchor(
            split_rows,
            self._predictions_by_doc,
            doc_keys,
            reviews,
            seed=self.anchor_seed,
        )
        return {"item": item, "summary": summary}

    def export_ppi_anchor_report(self) -> dict[str, Any]:
        """Build a standalone JSON export report combining summary statistics and graded anchor items."""
        data = self.get_ppi_anchor()
        return {
            "report_version": "docmeta_v7_ppi_anchor_v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "split": data["split"],
            "seed": data["seed"],
            "anchor_file": data["anchor_file"],
            "predictions_path": data["predictions_path"],
            "summary": data["summary"],
            "items": [
                {
                    "doc_key": it["doc_key"],
                    "filename": it["filename"],
                    "verdict": it["verdict"],
                    "consensus_families": it["consensus_families"],
                    "gold_tuple": {
                        k: it["gold"][k]
                        for k in ("status", "media_format", "is_packet", "primary_genre")
                    },
                    "student_diff": (it["student_prediction"] or {}).get("diff"),
                    "review": it["review"],
                }
                for it in data["items"]
            ],
        }

    def _compute_safeguards_raw(
        self,
        *,
        target_rate: float = 0.10,
        include_gold_consensus: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
        with self._lock:
            split_rows = self._load_anchor_split_rows_locked()
            anchor_store = self._ensure_anchor_store_locked(split_rows)
            row_by_key = {str(r["doc_key"]): r for r in split_rows}
            doc_keys = list(anchor_store.doc_keys)
            reviews = dict(anchor_store.reviews)

        gate_report = evaluate_promotion_gate(
            split_rows,
            self._predictions_by_doc,
            split=self.anchor_split,
            baseline_predictions_by_key=self._baseline_predictions_by_doc or None,
            shadow_predictions_by_key=self._shadow_predictions_by_doc or None,
            anchor_doc_keys=doc_keys,
            reviews_by_key=reviews,
            seed=self.anchor_seed,
        ).to_dict()

        split_preds = {dk: p for dk, p in self._predictions_by_doc.items() if dk in row_by_key}
        routing_preds = split_preds if split_preds else self._predictions_by_doc
        raw_rate = float(target_rate) if math.isfinite(float(target_rate)) else 0.10
        clamped_rate = min(max(raw_rate, 0.01), 0.50)
        routing = route_predictions_for_escalation(
            routing_preds,
            gold_rows=split_rows,
            shadow_predictions_by_key=self._shadow_predictions_by_doc or None,
            config=RoutingConfig(
                target_escalation_rate=clamped_rate,
                include_gold_consensus=bool(include_gold_consensus),
            ),
        )
        return gate_report, routing, row_by_key

    def get_safeguards(
        self,
        *,
        target_rate: float = 0.10,
        include_gold_consensus: bool = False,
    ) -> dict[str, Any]:
        """Compute RLVR/SFT pre-promotion gate report and selective escalation queue for UI/API."""
        gate_report, routing, row_by_key = self._compute_safeguards_raw(
            target_rate=target_rate,
            include_gold_consensus=include_gold_consensus,
        )
        top_escalated: list[dict[str, Any]] = []
        for entry in routing["escalated"][:100]:
            dk = str(entry["doc_key"])
            row = row_by_key.get(dk)
            enriched = dict(entry)
            if row is not None:
                enriched["filename"] = row.get("filename")
                enriched["raw_file"] = self.build_raw_file_info(dk, row)
            else:
                enriched["filename"] = None
                enriched["raw_file"] = None
            top_escalated.append(enriched)

        return {
            "split": self.anchor_split,
            "predictions_path": str(self.predictions_path) if self.predictions_path else None,
            "baseline_predictions_path": (
                str(self.baseline_predictions_path) if self.baseline_predictions_path else None
            ),
            "shadow_predictions_path": (
                str(self.shadow_predictions_path) if self.shadow_predictions_path else None
            ),
            "gate": gate_report,
            "routing": {
                "config": routing["config"],
                "summary": routing["summary"],
                "reason_counts": routing["reason_counts"],
                "target_counts": routing["target_counts"],
                "curve": routing["curve"],
                "escalated": top_escalated,
                "escalated_total": len(routing["escalated"]),
            },
        }

    def export_escalation_queue_jsonl(
        self,
        *,
        target_rate: float = 0.10,
        include_gold_consensus: bool = False,
    ) -> str:
        """Export all escalated prediction records as newline-delimited JSON."""
        _, routing, row_by_key = self._compute_safeguards_raw(
            target_rate=target_rate,
            include_gold_consensus=include_gold_consensus,
        )
        lines: list[str] = []
        for entry in routing["escalated"]:
            dk = str(entry["doc_key"])
            row = row_by_key.get(dk)
            payload = dict(entry)
            payload["filename"] = row.get("filename") if row is not None else None
            lines.append(json.dumps(payload, ensure_ascii=False))
        return ("\n".join(lines) + "\n") if lines else ""

    def get_overview(self) -> dict[str, Any]:
        with self._lock:
            split_by_genre = self._con.execute(
                """
                SELECT coalesce(primary_genre, '(none)') AS genre, split, count(*) AS cnt
                FROM gold
                GROUP BY 1, 2
                ORDER BY 1, 2
                """
            ).fetchall()
            split_by_status = self._con.execute(
                """
                SELECT status, split, count(*) AS cnt
                FROM gold
                GROUP BY 1, 2
                ORDER BY 1, 2
                """
            ).fetchall()
            split_by_verdict = self._con.execute(
                """
                SELECT verdict, split, count(*) AS cnt
                FROM gold
                GROUP BY 1, 2
                ORDER BY 1, 2
                """
            ).fetchall()
            consensus_counts = self._con.execute(
                """
                SELECT array_to_string(coalesce(consensus_families, []), ' + ') AS combo, count(*) AS cnt
                FROM gold
                GROUP BY 1
                ORDER BY 2 DESC, 1 ASC
                """
            ).fetchall()
            congress_counts = self._con.execute(
                """
                SELECT congress, count(*) AS cnt
                FROM gold
                WHERE congress IS NOT NULL
                GROUP BY 1
                ORDER BY 1 DESC
                LIMIT 25
                """
            ).fetchall()
            facets = self._facet_counts_locked({})

        return {
            "total_gold": self._gold_count,
            "quarantined_count": len(self._quarantined),
            "deadlock_count": len(self._deadlocks),
            "facets": facets,
            "split_by_genre": [
                {"genre": str(g), "split": str(s), "count": int(c)} for g, s, c in split_by_genre
            ],
            "split_by_status": [
                {"status": str(st), "split": str(s), "count": int(c)} for st, s, c in split_by_status
            ],
            "split_by_verdict": [
                {"verdict": str(v), "split": str(s), "count": int(c)} for v, s, c in split_by_verdict
            ],
            "consensus_counts": [
                {"combo": combo or "(none)", "count": int(c)} for combo, c in consensus_counts
            ],
            "congress_counts": [
                {"congress": int(cong), "count": int(c)} for cong, c in congress_counts
            ],
        }

    def get_quarantined(self) -> dict[str, Any]:
        return {
            "quarantined": self._quarantined,
            "deadlocks": self._deadlocks,
        }


def make_handler(store: DocMetaCorpusStore, html_path: Path) -> type[BaseHTTPRequestHandler]:
    """Create a request handler bound to `store` and static viewer `html_path`."""

    class ViewerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            status: int,
            content_type: str,
            body: bytes,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", body)

        def _parse_clamped_rate(self, raw_qs: dict[str, list[str]], default: float = 0.10) -> float:
            try:
                rate = float((raw_qs.get("target_rate") or [str(default)])[-1])
            except (TypeError, ValueError):
                return default
            if not math.isfinite(rate):
                return default
            return min(max(rate, 0.01), 0.50)

        def _safe_header_token(self, val: str, fallback: str = "split") -> str:
            return re.sub(r"[^A-Za-z0-9._-]+", "_", str(val or "")).strip("._-") or fallback

        def _handle_raw(self, doc_key: str, query_str: str) -> None:
            qs = parse_qs(query_str, keep_blank_values=True)
            download = (qs.get("download") or [""])[-1] == "1"
            mode = (qs.get("mode") or [""])[-1]
            try:
                payload, content_type, safe_name = store.fetch_raw_file(doc_key)
            except KeyError:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown doc_key: {doc_key}"})
                return
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except Exception as exc:  # noqa: BLE001
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
                return

            headers: dict[str, str] = {"X-Content-Type-Options": "nosniff"}
            if download:
                headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
                if content_type != "application/pdf":
                    headers["Content-Security-Policy"] = "sandbox"
                self._send_bytes(HTTPStatus.OK, content_type, payload, extra_headers=headers)
                return

            if content_type == "application/pdf":
                headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
                self._send_bytes(HTTPStatus.OK, "application/pdf", payload, extra_headers=headers)
                return

            if content_type in {"text/html", "application/xhtml+xml"}:
                headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
                headers["Content-Security-Policy"] = "sandbox"
                served_ct = "text/plain; charset=utf-8" if mode == "source" else "text/html; charset=utf-8"
                self._send_bytes(HTTPStatus.OK, served_ct, payload, extra_headers=headers)
                return

            if content_type in {"application/xml", "text/xml", "text/plain"} or content_type.startswith("text/"):
                headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
                headers["Content-Security-Policy"] = "sandbox"
                self._send_bytes(HTTPStatus.OK, "text/plain; charset=utf-8", payload, extra_headers=headers)
                return

            headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
            headers["Content-Security-Policy"] = "sandbox"
            self._send_bytes(HTTPStatus.OK, content_type, payload, extra_headers=headers)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                if not html_path.exists():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Missing HTML UI at {html_path}"})
                    return
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_path.read_bytes())
                return

            if path == "/api/meta":
                self._send_json(HTTPStatus.OK, store.get_meta())
                return

            if path == "/api/records":
                raw_qs = parse_qs(parsed.query, keep_blank_values=True)
                params = {k: vals[-1] for k, vals in raw_qs.items() if vals}
                self._send_json(HTTPStatus.OK, store.query_records(params))
                return

            if path.startswith("/api/records/"):
                doc_key = unquote(path[len("/api/records/") :].strip("/"))
                rec = store.get_record(doc_key)
                if rec is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown doc_key: {doc_key}"})
                    return
                self._send_json(HTTPStatus.OK, rec)
                return

            if path.startswith("/api/raw/"):
                doc_key = unquote(path[len("/api/raw/") :].strip("/"))
                self._handle_raw(doc_key, parsed.query)
                return

            if path.startswith("/api/text/"):
                doc_key = unquote(path[len("/api/text/") :].strip("/"))
                text_info = store.get_source_text(doc_key)
                if text_info is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"No source text for doc_key: {doc_key}"})
                    return
                self._send_json(HTTPStatus.OK, text_info)
                return

            if path == "/api/overview":
                self._send_json(HTTPStatus.OK, store.get_overview())
                return

            if path == "/api/quarantined":
                self._send_json(HTTPStatus.OK, store.get_quarantined())
                return

            if path == "/api/ppi-anchor":
                self._send_json(HTTPStatus.OK, store.get_ppi_anchor())
                return

            if path == "/api/ppi-anchor/export":
                report = store.export_ppi_anchor_report()
                body = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
                safe_split = self._safe_header_token(store.anchor_split)
                self._send_bytes(
                    HTTPStatus.OK,
                    "application/json; charset=utf-8",
                    body,
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="ppi_anchor_report_{safe_split}.json"'
                    },
                )
                return

            if path == "/api/safeguards":
                raw_qs = parse_qs(parsed.query, keep_blank_values=True)
                rate = self._parse_clamped_rate(raw_qs, default=0.10)
                inc_raw = str((raw_qs.get("include_gold_consensus") or ["0"])[-1]).strip().lower()
                include_gold = inc_raw in {"1", "true", "yes"}
                self._send_json(
                    HTTPStatus.OK,
                    store.get_safeguards(target_rate=rate, include_gold_consensus=include_gold),
                )
                return

            if path == "/api/safeguards/escalation-queue":
                raw_qs = parse_qs(parsed.query, keep_blank_values=True)
                rate = self._parse_clamped_rate(raw_qs, default=0.10)
                inc_raw = str((raw_qs.get("include_gold_consensus") or ["0"])[-1]).strip().lower()
                include_gold = inc_raw in {"1", "true", "yes"}
                body = store.export_escalation_queue_jsonl(
                    target_rate=rate,
                    include_gold_consensus=include_gold,
                ).encode("utf-8")
                safe_split = self._safe_header_token(store.anchor_split)
                self._send_bytes(
                    HTTPStatus.OK,
                    "application/x-ndjson; charset=utf-8",
                    body,
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="escalation_queue_{safe_split}.jsonl"'
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Not found: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/ppi-anchor/review":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Not found: {parsed.path}"})
                return

            try:
                content_len = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length header"})
                return
            if content_len <= 0 or content_len > 65536:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Request body must be between 1 and 65536 bytes"})
                return

            raw_body = self.rfile.read(content_len)
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON body: {exc}"})
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON payload must be an object"})
                return

            try:
                result = store.save_ppi_review(payload)
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown anchor doc_key: {exc}"})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)

    return ViewerHandler


def _print_ppi_anchor_report(report: dict[str, Any]) -> None:
    s = report["summary"]
    items = report["items"]
    by_stratum: dict[str, int] = {}
    for it in items:
        gt = it["gold_tuple"]
        st = gt["primary_genre"] if gt["status"] == "usable" else f"non_usable:{gt['status']}"
        by_stratum[str(st)] = by_stratum.get(str(st), 0) + 1
    print(f"DocMeta V7 PPI++ Anchor Report (split={report['split']}, seed={report['seed']})")
    print(f"  anchor_file: {report['anchor_file']}")
    print(f"  predictions_path: {report['predictions_path'] or '(none)'}")
    print(
        f"  counts: anchor={s['anchor_size']} | split_total={s['split_total']} "
        f"| pred_matched={s['predictions_matched_count']} | auto_diffs={s['anchor_auto_diffs']} "
        f"| reviewed_student={s['reviewed_student_count']} | reviewed_gold={s['reviewed_gold_count']}"
    )
    if s["raw_student_exact_4tuple"] is not None:
        print(
            f"  raw_student_matched: exact_4tuple={s['raw_student_exact_4tuple']:.4f} "
            f"| primary_genre={s['raw_student_primary_genre']:.4f}"
        )
    if s["student_exact_4tuple_ppi"] is not None:
        bt = s["student_exact_4tuple_ppi"]["bootstrap_t"]
        print(
            f"  ppi_student_exact_4tuple (bootstrap_t): theta={bt['theta_ppi']:.4f} "
            f"CI95=[{bt['ci_low']:.4f}, {bt['ci_high']:.4f}] bias={bt['judge_bias_estimate']:+.4f} "
            f"lambda={bt['lambda_hat']:.3f} misalign={bt['judge_misaligned']}"
        )
    if s["sealed_gold_ppi"] is not None:
        bt_g = s["sealed_gold_ppi"]["bootstrap_t"]
        print(
            f"  ppi_sealed_gold (bootstrap_t): theta={bt_g['theta_ppi']:.4f} "
            f"CI95=[{bt_g['ci_low']:.4f}, {bt_g['ci_high']:.4f}] lambda={bt_g['lambda_hat']:.3f}"
        )
    print("  stratum_counts:", json.dumps(dict(sorted(by_stratum.items())), ensure_ascii=False))


def _print_safeguards_report(payload: dict[str, Any]) -> None:
    gate = payload["gate"]
    routing = payload["routing"]
    s = routing["summary"]
    print(f"DocMeta V7 Safeguards Report (split={payload['split']}, verdict={gate['verdict']})")
    print(f"  predictions_path: {payload['predictions_path'] or '(none)'}")
    print(
        f"  gate: passed={gate['passed']} | matched={gate['matched_predictions']}/{gate['total_gold_docs']} "
        f"| blocking={len(gate['blocking_failures'])} | warnings={len(gate['warnings'])}"
    )
    for item in gate["blocking_failures"]:
        print(f"    BLOCK: {item}")
    for item in gate["warnings"]:
        print(f"    WARN: {item}")
    print(
        f"  escalation: escalated={s['escalated_count']}/{s['total_docs']} ({s['escalated_rate']:.1%}) "
        f"| fallback_model={s['fallback_model_count']} | human_queue={s['human_queue_count']}"
    )
    if "full_accuracy" in s:
        print(
            f"  kept_accuracy: full={s['full_accuracy']:.4f} -> kept={s['kept_accuracy']:.4f} "
            f"({s['accuracy_lift_pp']:+.2f}pp) | error_capture={s['error_capture_rate']:.4f}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Interactive localhost viewer for docmeta_v7_3.parquet")
    parser.add_argument("--parquet", type=Path, default=DEFAULT_PARQUET, help="Path to docmeta_v7_3.parquet")
    parser.add_argument(
        "--candidates",
        type=Path,
        nargs="*",
        default=None,
        help="Optional candidate JSONL files containing 9K source text",
    )
    parser.add_argument(
        "--release-dir",
        type=Path,
        default=None,
        help="Published release directory containing detail.parquet and sources.parquet (default: newest local)",
    )
    parser.add_argument("--predictions", type=Path, default=None, help="Student predictions JSONL file for PPI++ Anchor")
    parser.add_argument("--baseline-predictions", type=Path, default=None, help="Baseline student predictions JSONL for regression gate")
    parser.add_argument("--shadow-predictions", type=Path, default=None, help="Shadow/secondary model predictions JSONL for cross-model disagreement gate & routing")
    parser.add_argument("--no-predictions", action="store_true", help="Disable auto-discovery of student predictions JSONL")
    parser.add_argument("--anchor-split", default=DEFAULT_ANCHOR_SPLIT, help="Split used for PPI++ owner anchor (default: sealed_temporal_2026)")
    parser.add_argument("--anchor-size", type=int, default=DEFAULT_ANCHOR_SIZE, help="Number of stratified anchor docs (default: 40)")
    parser.add_argument("--anchor-seed", type=int, default=DEFAULT_ANCHOR_SEED, help="Deterministic seed for anchor sampling")
    parser.add_argument("--anchor-file", type=Path, default=None, help="Override path to persistent anchor review JSONL")
    parser.add_argument("--ppi-anchor-report", action="store_true", help="Print PPI++ Anchor summary report and exit without starting server")
    parser.add_argument("--safeguards-report", action="store_true", help="Print promotion gate and escalation routing report and exit")
    parser.add_argument("--fail-on-block", action="store_true", help="Exit with status 2 when --safeguards-report gate verdict is BLOCK")
    parser.add_argument("--escalation-rate", type=float, default=0.10, help="Target selective escalation fraction (default: 0.10)")
    parser.add_argument("--raw-base", default=DEFAULT_RAW_BASE, help="Public R2 raw archive base URL")
    parser.add_argument("--blob-cache-dir", type=Path, default=DEFAULT_BLOB_CACHE, help="Local cache dir for fetched raw files")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8733, help="Bind port (default: 8733)")
    parser.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    args = parser.parse_args()

    resolved_release = discover_release_dir(args.release_dir)
    resolved_predictions = (
        None
        if args.no_predictions
        else discover_predictions_path(args.anchor_split, args.predictions)
    )
    store = DocMetaCorpusStore(
        args.parquet,
        candidate_paths=args.candidates,
        release_dir=resolved_release,
        raw_base=args.raw_base,
        blob_cache_dir=args.blob_cache_dir,
        predictions_path=resolved_predictions,
        baseline_predictions_path=args.baseline_predictions,
        shadow_predictions_path=args.shadow_predictions,
        anchor_split=args.anchor_split,
        anchor_size=args.anchor_size,
        anchor_seed=args.anchor_seed,
        anchor_file=args.anchor_file,
    )
    if args.safeguards_report:
        try:
            payload = store.get_safeguards(target_rate=args.escalation_rate)
            _print_safeguards_report(payload)
            if args.fail_on_block and not payload["gate"]["passed"]:
                return 2
        finally:
            store.close()
        return 0
    if args.ppi_anchor_report:
        try:
            report = store.export_ppi_anchor_report()
            _print_ppi_anchor_report(report)
        finally:
            store.close()
        return 0
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store, DEFAULT_HTML))
    url = f"http://{args.host}:{server.server_port}"
    print(
        f"DocMeta V7.3 viewer listening on {url} "
        f"({store._gold_count:,} gold, {store._text_covered_count:,} text-matched, "
        f"{len(store._detail_meta):,} release-linked, {len(store._quarantined)} quarantined, "
        f"{len(store._deadlocks)} deadlocks)",
        flush=True,
    )
    if not args.no_open:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

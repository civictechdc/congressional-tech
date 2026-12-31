"""Read a release-bound body_text export, either a single file or the shards in current.json.

Provides verified, zero-drift consumption of the published/staged `body_text` export across:
  1. Reader & page-view consumers (exact UTF-8 byte-offset `slice_pages` respecting truncated rows).
  2. `DocMeta` & `corpus_quality` consumers (bounded `head_tail_window` preserving both `p1..p2`
     headers and tail signers/rosters/colophons on `>8,000`-char HTMLs and multi-page PDFs).
  3. SereneDB full-text indexing (`iter_serenedb_documents` streaming `detail.parquet` + `export.parquet`
     without redundant text sidecars).
  4. Point & batch lookups (`get_many`) using Parquet row-group `[min, max]` pruning on ordered
     `saved_body` keys (`row_group_rows = 256`).
"""
from __future__ import annotations

import bisect
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq

from viewer_publication.body_text_export import COLUMNS, export_parts, file_facts, footer_sha256
from viewer_publication.body_text_slices import (
    DOCMETA_V7_WINDOW_MAX_CHARS,
    DOCMETA_V7_WINDOW_SPEC,
    TAIL_JOINER_SINGLE_PAGE,
    docmeta_v7_window,
    head_tail_window,
    slice_pages,
)


def _verify_file_pin(path: Path, pin: dict[str, Any], *, label: str) -> None:
    if path.stat().st_size != pin.get("size", pin.get("bytes")):
        raise ValueError(f"{label} byte size differs from its pin")
    if file_facts(path)["sha256"] != pin.get("sha256"):
        raise ValueError(f"{label} digest differs from its pin")


@dataclass(frozen=True, slots=True)
class BodyTextRecord:
    """Verified single-body record from `export.parquet`."""

    saved_body: bytes
    text: str
    page_offsets: tuple[int, ...]
    text_sha256: bytes

    @property
    def saved_body_hex(self) -> str:
        return self.saved_body.hex()

    @property
    def text_sha256_hex(self) -> str:
        return self.text_sha256.hex()

    @property
    def declared_page_count(self) -> int:
        return len(self.page_offsets)

    def slice_pages(self, *, start_page: int = 0, max_pages: int | None = 2) -> str:
        return slice_pages(self.text, self.page_offsets, start_page=start_page, max_pages=max_pages)

    def head_tail_window(
        self,
        *,
        max_chars: int = 8000,
        head_pages: int = 2,
        tail_chars: int = 2400,
    ) -> str:
        return head_tail_window(
            self.text,
            self.page_offsets,
            max_chars=max_chars,
            head_pages=head_pages,
            tail_chars=tail_chars,
        )


def _normalize_sha_bytes(value: bytes | str) -> bytes:
    if isinstance(value, bytes):
        if len(value) != 32:
            raise ValueError(f"Expected 32-byte saved_body digest, got {len(value)} bytes")
        return value
    if isinstance(value, str):
        clean = value.strip().lower()
        if len(clean) != 64:
            raise ValueError(f"Expected 64-hex saved_body digest, got {value!r}")
        return bytes.fromhex(clean)
    raise TypeError(f"Unsupported saved_body digest type: {type(value).__name__}")


def resolve_ssot_paths(path_or_dir: str | Path) -> tuple[Path, Path | None]:
    """Return the local export and optional pointer. For v2 the pointer names the whole export."""
    target = Path(path_or_dir).resolve()
    if target.is_dir():
        pointer_path = target / "current.json"
        if pointer_path.is_file():
            return resolve_ssot_paths(pointer_path)
        export_path = target / "export.parquet"
        if export_path.is_file():
            return export_path, None
        raise FileNotFoundError(f"No export.parquet or pointer-named Parquet found in {target}")

    if target.name == "current.json" and target.is_file():
        pointer = json.loads(target.read_text(encoding="utf-8"))
        if pointer.get("version") == 2:
            return target, target
        sibling = target.parent / "export.parquet"
        if sibling.is_file():
            return sibling, target
        named = Path(pointer.get("key", "")).name
        cand = target.parent / named
        if named and cand.is_file():
            return cand, target
        raise FileNotFoundError(f"Pointer {target} has no matching Parquet file beside it")

    if target.is_file():
        sibling_ptr = target.parent / "current.json"
        return target, sibling_ptr if sibling_ptr.is_file() else None

    raise FileNotFoundError(f"Body-text SSOT path does not exist: {target}")


def verify_ssot_export(
    path_or_dir: str | Path,
    *,
    require_pointer: bool = True,
    verify_file_sha256: bool = True,
    prefix: str | None = None,
) -> dict[str, Any]:
    """Verify the schema, footer, row count and optional full file digest of every part."""
    export_path, pointer_path = resolve_ssot_paths(path_or_dir)
    if require_pointer and pointer_path is None:
        raise ValueError(f"Missing current.json pointer alongside {export_path}")

    pointer = json.loads(pointer_path.read_text(encoding="utf-8")) if pointer_path else None
    parts = export_parts(pointer, prefix=prefix) if pointer is not None else [None]
    paths = []
    rows = groups = size = 0
    for part in parts:
        path = export_path if part is pointer else pointer_path.parent / Path(part["key"]).name
        paths.append(str(path))
        with pq.ParquetFile(path) as pf:
            cols = list(pf.schema_arrow.names)
            if cols != COLUMNS:
                raise ValueError(f"Invalid body_text export columns {cols}; expected {COLUMNS}")
            meta = pf.metadata
            actual_size = path.stat().st_size
            actual_footer = footer_sha256(path)
            rows += meta.num_rows
            groups += meta.num_row_groups
            size += actual_size
            if part is None:
                continue
            if part.get("bytes") != actual_size:
                raise ValueError(f"Export byte size mismatch: pointer={part.get('bytes')} actual={actual_size}")
            if part.get("rows") != meta.num_rows:
                raise ValueError(f"Export row count mismatch: pointer={part.get('rows')} actual={meta.num_rows}")
            if part.get("footer_sha256") != actual_footer:
                raise ValueError(f"Export footer_sha256 mismatch for {path.name}")
            if part is not pointer:
                if not meta.num_row_groups:
                    raise ValueError(f"Missing row groups for {path.name}")
                first = meta.row_group(0).column(0).statistics
                last = meta.row_group(meta.num_row_groups - 1).column(0).statistics
                if any(stats is None or not stats.has_min_max for stats in (first, last)):
                    raise ValueError(f"Missing saved_body range statistics for {path.name}")
                if first.min.hex() != part["first"] or last.max.hex() != part["last"]:
                    raise ValueError(f"Export key range mismatch for {path.name}")
            if verify_file_sha256 and file_facts(path)["sha256"] != part.get("sha256"):
                raise ValueError(f"Export sha256 mismatch for {path.name}")

    return {
        "export_path": str(export_path),
        "export_paths": paths,
        "pointer_path": str(pointer_path) if pointer_path is not None else None,
        "rows": rows,
        "num_row_groups": groups,
        "bytes": size,
        "footer_sha256": actual_footer if parts[0] is pointer else None,
        "pointer": pointer,
    }


def split_pages_utf8(text: str, page_offsets: Sequence[int]) -> list[str]:
    """Split `text` into per-page strings using UTF-8 byte offsets from `body_text.page_offsets`.

    Respects `body_text_export` truncation: offsets beyond `len(text.encode('utf-8'))` represent
    pages cut by `max_text_json_bytes` and are omitted cleanly.
    """
    if not page_offsets:
        return [text] if text else []
    encoded = text.encode("utf-8")
    total_bytes = len(encoded)
    valid_offsets = [int(o) for o in page_offsets if 0 <= int(o) <= total_bytes]
    if not valid_offsets:
        return [text]
    pages: list[str] = []
    for idx, start_b in enumerate(valid_offsets):
        if idx + 1 < len(valid_offsets):
            next_b = valid_offsets[idx + 1]
            # Consecutive pages are joined by a single '\n' byte in spicy-docs / body_text.py.
            end_b = next_b - 1 if next_b > start_b and encoded[next_b - 1 : next_b] == b"\n" else next_b
        else:
            end_b = total_bytes
        pages.append(encoded[start_b:end_b].decode("utf-8", errors="replace"))
    return pages


def _load_ocr_rescue_map(path: str | Path | None) -> dict[str, tuple[str, str]]:
    """Load `{saved_body_hex: (rescued_status, rescued_text)}` from `rescued_p15.parquet`."""
    if path is None:
        return {}
    pq_path = Path(path).resolve()
    if not pq_path.is_file():
        raise FileNotFoundError(f"OCR rescue Parquet does not exist: {pq_path}")
    tbl = pq.read_table(pq_path, columns=["saved_body", "rescued_status", "rescued_text"])
    out: dict[str, tuple[str, str]] = {}
    for row in tbl.to_pylist():
        sb = row.get("saved_body")
        st = row.get("rescued_status")
        txt = row.get("rescued_text")
        if isinstance(sb, (bytes, bytearray)) and len(sb) == 32 and st == "ok" and isinstance(txt, str) and txt.strip():
            out[bytes(sb).hex()] = (str(st), txt)
    return out


class BodyTextSSOT:
    """Verified reader over one release, in pointer order."""

    def __init__(
        self,
        path_or_dir: str | Path,
        *,
        require_pointer: bool = True,
        verify_file_sha256: bool = False,
        prefix: str | None = None,
    ) -> None:
        info = verify_ssot_export(
            path_or_dir,
            require_pointer=require_pointer,
            verify_file_sha256=verify_file_sha256,
            prefix=prefix,
        )
        self.export_path = Path(info["export_path"])
        self.export_paths = info["export_paths"]
        self.pointer_path = Path(info["pointer_path"]) if info["pointer_path"] else None
        self.pointer: dict[str, Any] | None = info["pointer"]
        self.rows: int = int(info["rows"])
        self.num_row_groups: int = int(info["num_row_groups"])
        self._rg_bounds: dict[str, list[tuple[bytes, bytes]]] = {}

    def _load_row_group_bounds(self, path: str, pf: pq.ParquetFile) -> list[tuple[bytes, bytes]]:
        if path in self._rg_bounds:
            return self._rg_bounds[path]
        bounds: list[tuple[bytes, bytes]] = []
        meta = pf.metadata
        for rg_idx in range(meta.num_row_groups):
            stats = meta.row_group(rg_idx).column(0).statistics
            if stats is not None and stats.has_min_max and stats.min is not None and stats.max is not None:
                mn = bytes(stats.min) if not isinstance(stats.min, bytes) else stats.min
                mx = bytes(stats.max) if not isinstance(stats.max, bytes) else stats.max
                bounds.append((mn, mx))
            else:
                bounds.append((b"\x00" * 32, b"\xff" * 32))
        self._rg_bounds[path] = bounds
        return bounds

    @staticmethod
    def _row_to_record(row: dict[str, Any], *, verify_hash: bool = True) -> BodyTextRecord:
        sb = bytes(row["saved_body"])
        txt = row["text"]
        tsha = bytes(row["text_sha256"])
        if verify_hash:
            actual = sha256(txt.encode("utf-8")).digest()
            if actual != tsha:
                raise ValueError(
                    f"Integrity check failed for saved_body {sb.hex()}: "
                    f"expected text_sha256={tsha.hex()}, got {actual.hex()}"
                )
        offs = tuple(int(x) for x in (row["page_offsets"] or ()))
        return BodyTextRecord(
            saved_body=sb,
            text=txt,
            page_offsets=offs,
            text_sha256=tsha,
        )

    def iter_records(
        self,
        *,
        batch_size: int = 256,
        verify_row_hashes: bool = True,
    ) -> Iterator[BodyTextRecord]:
        """Stream verified `BodyTextRecord` items in ascending `saved_body` order."""
        for path in self.export_paths:
            with pq.ParquetFile(path) as pf:
                for batch in pf.iter_batches(batch_size=batch_size, columns=COLUMNS):
                    for row in batch.to_pylist():
                        yield self._row_to_record(row, verify_hash=verify_row_hashes)

    def get_many(
        self,
        saved_body_shas: Iterable[bytes | str],
        *,
        verify_row_hashes: bool = True,
    ) -> dict[bytes, BodyTextRecord]:
        """Fetch an arbitrary subset of `saved_body` keys using Parquet row-group min/max pruning."""
        targets = sorted({_normalize_sha_bytes(k) for k in saved_body_shas})
        if not targets:
            return {}

        target_set = set(targets)
        found: dict[bytes, BodyTextRecord] = {}
        shards = (self.pointer or {}).get("shards")
        for idx, path in enumerate(self.export_paths):
            if shards:
                pos = bisect.bisect_left(targets, bytes.fromhex(shards[idx]["first"]))
                if pos == len(targets) or targets[pos] > bytes.fromhex(shards[idx]["last"]):
                    continue
            with pq.ParquetFile(path) as pf:
                for rg_idx, (mn, mx) in enumerate(self._load_row_group_bounds(path, pf)):
                    pos = bisect.bisect_left(targets, mn)
                    if pos == len(targets) or targets[pos] > mx:
                        continue
                    for row in pf.read_row_group(rg_idx, columns=COLUMNS).to_pylist():
                        sb = bytes(row["saved_body"])
                        if sb in target_set:
                            found[sb] = self._row_to_record(row, verify_hash=verify_row_hashes)
        return found

    def get(self, saved_body_sha: bytes | str, *, verify_row_hash: bool = True) -> BodyTextRecord | None:
        key = _normalize_sha_bytes(saved_body_sha)
        return self.get_many([key], verify_row_hashes=verify_row_hash).get(key)

    def iter_serenedb_documents(
        self,
        detail_parquet: str | Path,
        *,
        max_pages: int | None = None,
        verify_row_hashes: bool = True,
        batch_size: int = 512,
        limit: int | None = None,
        handoff: str | Path | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Read every detail row against pinned text, preserving explicit coverage outcomes.

        A newer release or a legacy export without a detail pin requires an explicit
        reconciled handoff. Missing/held/excluded text yields ``text=None`` and its
        ``text_status``; callers can select searchable rows without losing the inventory.
        """
        detail_p = Path(detail_parquet).resolve()
        if batch_size <= 0 or (limit is not None and limit < 0):
            raise ValueError("batch_size must be positive and limit nonnegative")
        binding = self._bind_detail(detail_p, handoff=handoff)
        det_q = str(detail_p).replace("'", "''")
        coverage_join = ""
        status_sql = "CASE WHEN e.saved_body IS NULL THEN 'missing' WHEN e.text='' THEN 'unassessed_empty' ELSE 'available' END"
        digest_sql = "lower(hex(e.text_sha256))"
        if handoff is not None:
            coverage_p = Path(binding["coverage"]["path"])
            _verify_file_pin(coverage_p, binding["coverage"], label="coverage")
            coverage_q = str(coverage_p).replace("'", "''")
            coverage_join = f"LEFT JOIN read_parquet('{coverage_q}') c ON d.saved_body=from_hex(c.body_sha256)"
            status_sql = "coalesce(c.text_status, 'unassessed')"
            digest_sql = "c.text_sha256"
        lim_sql = f"LIMIT {int(limit)}" if limit is not None else ""
        con = duckdb.connect(config={"memory_limit": "1GB", "threads": 2})
        try:
            con.read_parquet(self.export_paths).create_view("export_text")
            if handoff is not None and con.execute(
                f"SELECT body_sha256 FROM read_parquet('{coverage_q}') GROUP BY body_sha256 HAVING count(*)<>1 LIMIT 1"
            ).fetchone():
                raise ValueError("Coverage contains duplicate body identities")
            if handoff is not None and con.execute(
                f"""SELECT 1 FROM read_parquet('{det_q}') d ANTI JOIN read_parquet('{coverage_q}') c
                    ON d.saved_body=from_hex(c.body_sha256) WHERE d.saved_body IS NOT NULL LIMIT 1"""
            ).fetchone():
                raise ValueError("Coverage omits a release body identity")
            cur = con.execute(
                f"""
                WITH d_raw AS (
                    SELECT row_number() OVER () - 1 AS list_row, *
                    FROM read_parquet('{det_q}')
                ), d_selected AS (
                    SELECT * FROM d_raw ORDER BY list_row {lim_sql}
                )
                SELECT
                    d.list_row,
                    lower(hex(d.link_key)) AS link_key_hex,
                    lower(hex(d.saved_body)) AS saved_body_hex,
                    COALESCE(d.filename, '') AS filename,
                    d.title,
                    d.format,
                    d.congress,
                    d.chambers,
                    d.committee_keys,
                    CAST(d.document_date AS VARCHAR) AS document_date,
                    e.text,
                    e.page_offsets,
                    e.text_sha256,
                    {status_sql} AS text_status,
                    {digest_sql} AS selected_text_sha256
                FROM d_selected d
                LEFT JOIN export_text e ON d.saved_body = e.saved_body
                {coverage_join}
                ORDER BY d.list_row
                """
            )
            while True:
                rows = cur.fetchmany(batch_size)
                if not rows:
                    break
                for r in rows:
                    status = r[13]
                    if status not in {"available", "valid_empty", "missing", "excluded", "unsupported",
                                      "held", "refused", "unassessed", "unassessed_empty"}:
                        raise ValueError(f"Unknown text coverage outcome: {status}")
                    txt = r[10]
                    if status in {"available", "valid_empty"} and txt is None:
                        raise ValueError(f"Coverage claims missing text is available: {r[2]}")
                    if status not in {"available", "valid_empty"}:
                        txt = None
                    offs = tuple(int(x) for x in (r[11] or ()))
                    tsha = bytes(r[12]) if txt is not None else None
                    if tsha is not None and tsha.hex() != r[14]:
                        raise ValueError(f"Selected text digest differs from coverage: {r[2]}")
                    if status == "valid_empty" and txt:
                        raise ValueError(f"Coverage claims nonempty text is a valid empty: {r[2]}")
                    if status == "available" and txt == "":
                        raise ValueError(f"Coverage claims unqualified empty text is available: {r[2]}")
                    if verify_row_hashes and txt is not None and sha256(txt.encode("utf-8")).digest() != tsha:
                        raise ValueError(f"Integrity check failed on saved_body {r[2]}")
                    body_out = (
                        slice_pages(txt, offs, start_page=0, max_pages=max_pages)
                        if max_pages is not None and txt is not None
                        else txt
                    )
                    yield {
                        "list_row": int(r[0]),
                        "link_key_hex": r[1],
                        "saved_body_hex": r[2],
                        "filename": r[3],
                        "title": r[4],
                        "format": r[5],
                        "congress": int(r[6]) if r[6] is not None else None,
                        "chambers": list(r[7] or ()),
                        "committee_keys": list(r[8] or ()),
                        "document_date": r[9],
                        "text": body_out,
                        "text_status": status,
                        "release_id": binding.get("release_id"),
                        "page_offsets": list(offs),
                        "declared_page_count": len(offs),
                        "text_sha256": tsha.hex() if tsha is not None else None,
                    }
        finally:
            con.close()

    def _bind_detail(self, detail: Path, *, handoff: str | Path | None) -> dict[str, Any]:
        pointer = self.pointer or {}
        binding = pointer
        if handoff is not None:
            handoff_path = Path(handoff).resolve()
            binding = json.loads(handoff_path.read_text())
            if (binding.get("version") != 1
                    or binding.get("export_sha256") != pointer.get("sha256")
                    or binding.get("source_release_id") != pointer.get("release_id")
                    or not binding.get("release_id")):
                raise ValueError("Handoff does not bind this text export and its source release")
            if binding.get("coverage") is None:
                raise ValueError("A reconciled handoff requires explicit coverage")
            if self.pointer_path is None or not isinstance(binding.get("export_pointer"), dict):
                raise ValueError("A reconciled handoff requires its retained export pointer pin")
            _verify_file_pin(self.pointer_path, binding["export_pointer"], label="export pointer")
            binding = dict(binding)
            binding["coverage"] = dict(binding["coverage"])
            coverage_path = Path(binding["coverage"]["path"])
            if not coverage_path.is_absolute():
                binding["coverage"]["path"] = str(handoff_path.parent / coverage_path)
        pin = binding.get("detail")
        if not isinstance(pin, dict):
            raise ValueError("Export has no detail binding; provide a reconciled handoff")
        _verify_file_pin(detail, pin, label="detail/release")
        return binding

    def iter_docmeta_windows(
        self,
        detail_parquet: str | Path,
        *,
        max_chars: int = DOCMETA_V7_WINDOW_MAX_CHARS,
        head_pages: int = 2,
        tail_chars: int = 2400,
        verify_row_hashes: bool = True,
        batch_size: int = 512,
        limit: int | None = None,
        handoff: str | Path | None = None,
        ocr_rescue_parquet: str | Path | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream canonical V7 `p12_clean_plus_p3_bidi_clean_9000` windows per `detail.parquet` row."""
        rescue_map = _load_ocr_rescue_map(ocr_rescue_parquet)
        for doc in self.iter_serenedb_documents(
            detail_parquet,
            max_pages=None,
            verify_row_hashes=verify_row_hashes,
            batch_size=batch_size,
            limit=limit,
            handoff=handoff,
        ):
            full_text = doc.pop("text")
            sb_hex = str(doc.get("saved_body_hex") or "").lower()
            allow_rescue = doc.get("text_status") not in {"held", "refused"}
            rescued_st, rescued_txt = rescue_map.get(sb_hex, (None, None)) if allow_rescue else (None, None)
            offs = doc["page_offsets"]
            win = docmeta_v7_window(
                full_text,
                offs,
                rescued_text=rescued_txt,
                rescued_status=rescued_st,
                max_chars=max_chars,
                head_pages=head_pages,
                tail_chars=tail_chars,
            )
            doc["p12_text"] = win["text"]
            doc["text_window_spec"] = win["text_window_spec"]
            doc["text_window_sha256"] = win["text_window_sha256"]
            doc["window_source"] = win["window_source"]
            doc["p3_rescued"] = win["p3_rescued"]
            doc["full_text_chars"] = len(full_text) if full_text is not None else None
            yield doc

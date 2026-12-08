"""Raw `.pdf.gz` fetcher and BSD-3-Clause `pypdf` AcroForm widget/checkbox pre-pass for Rule XI forms.

House Committee Truth-in-Testimony (Rule XI, clause 2(g)(5)) PDFs from C118+ are often interactive
AcroForms whose filled widget values and checked Yes/No radio states are dropped or garbled in
flattened `body_text`. This module:
1. Fetches gzipped raw PDFs on demand from `bodies/sha256/{sha[:2]}/{sha}.gz` with an explicit
   `User-Agent`, gunzips, verifies SHA-256 byte identity against `saved_body`, and caches strictly
   outside any git repository using thread-safe atomic writes.
2. Inspects AcroForm fields (`PdfReader.get_fields()`) AND per-page `/Annots` `/Widget` dictionaries
   (walking full `/Parent` ancestry for `/T`, `/TU`, `/FT`, `/V`, `/AS`, `/Opt`, `/Rect`) using
   already-locked `pypdf==6.21.4` (`BSD-3-Clause`; NEVER `fitz`/`pymupdf`).
3. Preserves multi-row Rule XI disclosure tables (`*Row1`, `*Row2`, `*Row1_2`, ...) and repeatable
   disclosure fields intact, and appends `[ACROFORM FIELDS]` on a synthetic non-OCR page so digital
   AcroForm quotes never inherit `on_ocr_page=True`.
4. Provides `is_explicit_na_disclosure()` which runs ONLY AFTER inspecting AcroForm widgets AND
   verifying flattened `body_text` sections (fail-closed on Adobe Fill-&-Sign empty-widget PDFs).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import logging
import os
import re
import secrets
import threading
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from pypdf import PdfReader

DEFAULT_BODY_URL_TEMPLATE = "https://congressional-data.spicygov.ai/bodies/sha256/{prefix}/{sha}.gz"
DEFAULT_USER_AGENT = "congressional-tech-witness-claims/1.0 (+https://spicygov.ai)"


def default_pdf_cache_dir() -> Path:
    """Resolve default PDF cache directory outside git from env or user cache directory."""
    env_val = os.environ.get("CT_WITNESS_PDF_CACHE_DIR")
    if env_val:
        return Path(env_val)
    return Path.home() / ".cache" / "congressional-tech" / "witness-pdf-cache"


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_GENERIC_FIELD_RE = re.compile(r"^(?:text|button|check\s*box|checkbox|field|radio|group)\s*\d+$", re.IGNORECASE)
_ROW_FIELD_RE = re.compile(r"^(?P<col>.+?)\s*Row(?P<row>\d+)(?:_(?P<tbl>\d+))?$", re.IGNORECASE)
_OFF_STATES = frozenset({"", "off", "/off", "none", "null", "false"})

_REPEATABLE_DISCLOSURE_ROLES = frozenset({"federal_grants", "foreign_payments", "fiduciary", "represented_entity"})

_NA_VALUE_RE = re.compile(
    r"^(?:"
    r"n/?a|n\.a\.?|none|no|no\.|nil|not\s+applicable|nothing(?:\s+to\s+report)?|"
    r"none(?:\s+to\s+report|\s+received|\s+applicable|\s+known)?|"
    r"no\s+(?:federal\s+)?(?:grants?|contracts?|funding|payments?|fiduciary|disclosures?)(?:\s+(?:received|to\s+report))?|"
    r"zero|\$?\s*0+(?:\.0+)?|[-–—_./xX*]+|"
    r"i\s+(?:have|am)\s+not\s+(?:received|a\s+fiduciary)[^$]{0,120}"
    r")\.?$",
    re.IGNORECASE,
)

_PROSE_NEGATIVE_RE = re.compile(
    r"\b(?:has|have)\s+not\s+received\s+any\s+(?:federal|foreign)\s+"
    r"(?:grants?|contracts?|funding|payments?)\b|"
    r"\b(?:has|have)\s+not\s+received\s+any\s+(?:grants?|contracts?|funding|payments?)\s+"
    r"(?:from|originating\s+with)\s+a\s+foreign\s+government\b|"
    r"\bno\s+(?:federal\s+grants?|foreign\s+(?:government\s+)?(?:grants?|contracts?|payments?|funding))\b|"
    r"\bnot\s+a\s+fiduciary\b",
    re.IGNORECASE,
)

_NONZERO_DOLLAR_RE = re.compile(r"\$\s*[1-9]\d{0,2}(?:,\d{3})*(?:\.\d+)?|\$\s*0\.\d*[1-9]")
_NUMERIC_AMOUNT_RE = re.compile(r"^\$?\s*[1-9]\d{0,2}(?:,\d{3})*(?:\.\d+)?$")
_DATE_LIKE_RE = re.compile(
    r"^(?:\d{1,2}[/\-.]\d{1,2}[/\-.](?:19|20)?\d{2}|(?:19|20)\d{2}[/\-.]\d{1,2}[/\-.]\d{1,2}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\s*,?\s+(?:19|20)\d{2})$",
    re.IGNORECASE,
)

logging.getLogger("pypdf").setLevel(logging.ERROR)


def _norm_ws(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _clean_pdf_obj(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "get_object"):
        val = val.get_object()
    if isinstance(val, dict):
        return ""
    return str(val).strip()


def _is_checked_state(state: str | None) -> bool:
    if not state:
        return False
    return state.strip().lower() not in _OFF_STATES


def _ensure_outside_git_repo(cache_dir: Path) -> None:
    """Always refuse to write downloaded PDFs inside any git checkout or worktree."""
    resolved = cache_dir.resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise ValueError(
                f"Refusing to cache downloaded PDFs inside a git repository: {cache_dir} (git root: {parent})"
            )


def fetch_pdf_bytes(
    body_sha: str,
    *,
    cache_dir: Path | None = None,
    url_template: str = DEFAULT_BODY_URL_TEMPLATE,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout_s: float = 30.0,
) -> Path:
    """Fetch gzipped raw PDF, gunzip, SHA-256 verify against `body_sha`, and cache outside git."""
    sha = body_sha.lower().strip()
    if not _HEX64_RE.fullmatch(sha):
        raise ValueError(f"Expected 64-char lowercase hex SHA-256, got {body_sha!r}")
    dest_dir = cache_dir if cache_dir is not None else default_pdf_cache_dir()
    _ensure_outside_git_repo(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"{sha}.pdf"
    if target.is_file():
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual == sha:
            return target
        target.unlink(missing_ok=True)

    url = url_template.format(prefix=sha[:2], sha=sha)
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        gz_bytes = resp.read()
    raw = gzip.decompress(gz_bytes)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != sha:
        raise ValueError(f"SHA-256 mismatch for {url}: expected {sha}, got {actual}")
    tmp_path = dest_dir / f".{sha}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
    try:
        tmp_path.write_bytes(raw)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


@dataclass(frozen=True)
class WidgetField:
    """One extracted AcroForm field or widget annotation."""

    name: str
    canonical_role: str
    field_type: str  # text | button | choice | signature | other
    raw_value: str
    resolved_value: str
    appearance_state: str | None
    checked: bool | None
    page: int | None  # 1-based page number if attached to a page widget
    rect: tuple[float, float, float, float] | None
    tooltip: str | None = None
    nearby_label: str | None = None
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class AcroFormReport:
    """Structured summary of all AcroForm fields, multi-row tables & checkboxes recovered from a PDF."""

    has_acroform: bool
    page_count: int
    widgets: tuple[WidgetField, ...] = ()
    non_signature_fields_total: int = 0
    filled_text_fields: int = 0
    checked_buttons: int = 0
    unchecked_buttons: int = 0
    semantic_values: dict[str, str] = field(default_factory=dict)
    semantic_multi_values: dict[str, tuple[str, ...]] = field(default_factory=dict)
    table_rows: tuple[dict[str, Any], ...] = ()
    missing_from_body_text: tuple[str, ...] = ()
    checkbox_states_recovered: tuple[str, ...] = ()
    parse_error: str | None = None

    def field_values_for_role(self, role: str) -> list[str]:
        vals: list[str] = []
        seen: set[str] = set()
        for w in self.widgets:
            if w.canonical_role == role and w.resolved_value:
                k = w.resolved_value.casefold()
                if k not in seen:
                    seen.add(k)
                    vals.append(w.resolved_value)
        return vals


@dataclass(frozen=True)
class NaDecision:
    """Post-widget deterministic decision on whether a Rule XI disclosure is explicitly N/A / blank."""

    is_explicit_na: bool
    reason: str
    acroform_checked: bool
    has_substantive_grant: bool
    has_substantive_foreign: bool
    has_substantive_fiduciary: bool


def _walk_parent_chain(obj: Any, max_depth: int = 16) -> list[dict[str, Any]]:
    """Return `[obj, parent, grandparent, ...]` safely traversing nested AcroForm `/Parent` trees."""
    chain: list[dict[str, Any]] = []
    seen: set[int] = set()
    cur = obj
    for _ in range(max_depth):
        if cur is None:
            break
        try:
            resolved = cur.get_object() if hasattr(cur, "get_object") else cur
        except Exception:
            break
        if not isinstance(resolved, dict) or id(resolved) in seen:
            break
        seen.add(id(resolved))
        chain.append(resolved)
        cur = resolved.get("/Parent")
    return chain


def _resolve_inherited_attr(chain: Sequence[dict[str, Any]], key: str) -> Any:
    """First non-None value for `key` walking from widget up through `/Parent` ancestors."""
    for node in chain:
        if key in node and node.get(key) is not None:
            return node.get(key)
    return None


def _resolve_full_field_name(chain: Sequence[dict[str, Any]]) -> str:
    """Resolve full hierarchical `/T` name (e.g. `Parent.Child`) or leaf `/T`."""
    parts: list[str] = []
    for node in reversed(chain):
        t = _clean_pdf_obj(node.get("/T"))
        if t and (not parts or parts[-1] != t):
            parts.append(t)
    return ".".join(parts) if len(parts) > 1 else (parts[0] if parts else "")


def _extract_page_text_positions(page: Any) -> list[tuple[float, float, str]]:
    """Extract `(x, y, text)` spans from a pypdf Page for spatial label lookup on generic widgets."""
    spans: list[tuple[float, float, str]] = []

    def visitor(text: str, cm: Any, tm: Any, font_dict: Any, font_size: Any) -> None:
        del cm, font_dict, font_size
        cleaned = _norm_ws(text)
        if cleaned and tm and len(tm) >= 6:
            try:
                spans.append((float(tm[4]), float(tm[5]), cleaned))
            except (TypeError, ValueError):
                pass

    try:
        page.extract_text(visitor_text=visitor)
    except Exception:
        return []
    return spans


def _nearest_label_for_rect(
    rect: tuple[float, float, float, float] | None,
    spans: Sequence[tuple[float, float, str]],
    *,
    is_button: bool = False,
) -> str | None:
    """Find the closest page text label to a widget rect (right-first for checkboxes, left/above for text)."""
    if not rect or not spans:
        return None
    x0, y0, x1, y1 = rect
    y_mid = 0.5 * (y0 + y1)
    right_same_row: list[tuple[float, str]] = []
    left_same_row: list[tuple[float, str]] = []
    above: list[tuple[float, str]] = []

    for sx, sy, stext in spans:
        dy = sy - y_mid
        if abs(dy) <= 10.0:
            if sx >= x1 - 4.0 and sx <= x1 + 60.0:
                right_same_row.append((max(0.0, sx - x1), stext))
            elif sx < x0 + 6.0 and (x0 - sx) <= 220.0:
                left_same_row.append((max(0.0, x0 - sx), stext))
        elif 8.0 < dy <= 65.0 and abs(sx - x0) <= 140.0:
            above.append((dy + 0.15 * abs(sx - x0), stext))

    if is_button:
        if right_same_row:
            right_same_row.sort(key=lambda pair: pair[0])
            return _norm_ws(right_same_row[0][1])
        if left_same_row:
            left_same_row.sort(key=lambda pair: pair[0])
            return _norm_ws(left_same_row[0][1])
    else:
        if left_same_row:
            left_same_row.sort(key=lambda pair: pair[0])
            return _norm_ws(" ".join(t for _, t in left_same_row[:2]))
        if right_same_row:
            right_same_row.sort(key=lambda pair: pair[0])
            return _norm_ws(right_same_row[0][1])
    if above:
        above.sort(key=lambda pair: pair[0])
        return _norm_ws(" ".join(t for _, t in above[:2]))
    return None


def _classify_role(
    name: str,
    tooltip: str | None,
    nearby_label: str | None,
    field_type: str,
    page: int | None,
    value: str,
) -> str:
    """Map raw widget `/T`, `/TU`, and spatial label to a canonical House Rule XI role."""
    combined = " ".join(part for part in (name, tooltip or "", nearby_label or "") if part).lower()

    if field_type == "signature" or "envelopeid" in combined or ("signature" in combined and "date" not in combined):
        return "signature"
    if name.strip().lower() == "hearing" and field_type == "choice":
        return "hearing_label_choice"
    if "witness name" in combined or (combined.startswith("name") and "hearing" not in combined):
        return "witness_name"
    if "position" in combined or ("title" in combined and "hearing" not in combined and "subject" not in combined):
        return "position_title"
    if field_type == "button" and (
        "entity type" in combined or "witness type" in combined or "governmental" in combined
    ):
        return "entity_type"
    if field_type == "button" and (
        "representation" in combined
        or "representing yourself" in combined
        or "capacity in which appearing" in combined
        or "self" in combined
        or "organization" in combined
    ):
        return "representation"
    if (
        "entities representing" in combined
        or "entity/entities" in combined
        or "entity representing" in combined
        or name.strip().lower() == "represented"
        or (field_type == "text" and "representing" in combined)
    ):
        return "represented_entity"
    if "fiduciary" in combined:
        return "fiduciary"
    if "foreign payment" in combined or "foreign government" in combined or "foreign grant" in combined or "foreign contract" in combined:
        return "foreign_payments"
    if (
        "federal grant" in combined
        or "federal agency" in combined
        or "grants or contracts" in combined
        or "federal contract" in combined
        or "dollar value" in combined
        or "subject of contract" in combined
        or "contractgrant payment" in combined
    ):
        return "federal_grants"
    if "written statement" in combined:
        return "written_statement"
    if "curriculum vitae" in combined or "biography" in combined or "resume" in combined:
        return "curriculum_vitae"
    if "subcommittee" in combined:
        return "hearing_subcommittee"
    if "committee" in combined and "subcommittee" not in combined:
        return "hearing_committee"
    if "subject of hearing" in combined or "hearing subject" in combined or "hearing title" in combined:
        return "hearing_subject"
    if "date of hearing" in combined or "hearing date" in combined:
        return "hearing_date"
    if (
        "signature date" in combined
        or "date signed" in combined
        or name.strip().lower() == "date"
        or (
            field_type == "text"
            and (page or 0) >= 2
            and _DATE_LIKE_RE.fullmatch(value.strip())
            and "hearing" not in combined
        )
    ):
        return "signature_date"
    return "other_button" if field_type == "button" else "other_text"


def _resolve_button_semantic(
    role: str,
    name: str,
    raw_value: str,
    appearance_state: str | None,
    options: Sequence[str],
    widget_index_in_group: int,
    group_size: int,
    nearby_label: str | None,
) -> tuple[bool | None, str]:
    """Resolve checkbox/radio state prioritizing explicit value/label tokens over positional fallback."""
    state = appearance_state if appearance_state is not None else raw_value
    checked = _is_checked_state(state)
    if not checked:
        return False, ""

    is_named_radio = group_size >= 2 and bool(name) and not _GENERIC_FIELD_RE.match(name)
    lbl = (nearby_label or "").lower()
    clean = state.lstrip("/").lower()

    # Check explicit semantic state tokens FIRST (never let widget_index==0 override explicit state!)
    if role == "entity_type":
        if clean in {"non-governmental", "nongovernmental", "non_governmental", "choice2", "1"}:
            return True, "Non-governmental"
        if clean in {"governmental", "choice1", "0"}:
            return True, "Governmental"
        if "non-gov" in lbl or "nongov" in lbl:
            return True, "Non-governmental"
        if "gov" in lbl:
            return True, "Governmental"
        if is_named_radio:
            return True, ("Governmental" if widget_index_in_group == 0 else "Non-governmental")

    if role == "representation":
        if clean in {"organization", "representative", "choice2", "1"}:
            return True, "Organization"
        if clean in {"self", "individual", "choice1", "0"}:
            return True, "Self"
        if "org" in lbl and "self" not in lbl:
            return True, "Organization"
        if "self" in lbl and "org" not in lbl:
            return True, "Self"
        if is_named_radio:
            return True, ("Self" if widget_index_in_group == 0 else "Organization")

    if options:
        clean_raw = state.lstrip("/")
        if clean_raw.isdigit() and int(clean_raw) < len(options):
            return True, str(options[int(clean_raw)])
    return True, "Yes" if clean in {"yes", "on", "true", "1", "0"} else state.lstrip("/")


def _field_type_label(ft_raw: str) -> str:
    ft = ft_raw.strip()
    if ft == "/Tx":
        return "text"
    if ft == "/Btn":
        return "button"
    if ft == "/Ch":
        return "choice"
    if ft == "/Sig":
        return "signature"
    return "other"


def _group_table_rows(widgets: Sequence[WidgetField]) -> tuple[list[dict[str, Any]], set[int]]:
    """Group multi-row `*Row<N>(_T)?` widgets into structured rows; return `(rows, consumed_indices)`."""
    grouped: dict[tuple[int, int, int], list[tuple[int, str, WidgetField]]] = {}
    consumed: set[int] = set()

    for idx, w in enumerate(widgets):
        if w.field_type not in ("text", "choice") or not w.resolved_value:
            continue
        m = _ROW_FIELD_RE.match(w.name)
        if not m:
            continue
        col = _norm_ws(m.group("col"))
        row_num = int(m.group("row"))
        tbl_num = int(m.group("tbl")) if m.group("tbl") else 0
        key = (w.page or 0, tbl_num, row_num)
        grouped.setdefault(key, []).append((idx, col, w))
        consumed.add(idx)

    rows: list[dict[str, Any]] = []
    for (page, tbl_num, row_num), items in sorted(grouped.items()):
        cells: dict[str, str] = {}
        col_blob_parts: list[str] = []
        for _, col, w in items:
            if col not in cells:
                cells[col] = w.resolved_value
            col_blob_parts.append(col.lower())
        blob = " ".join(col_blob_parts)
        if "foreign" in blob:
            section = "foreign_payments"
        elif "fiduciary" in blob or ("organization or entity" in blob and "federal" not in blob and "dollar" not in blob):
            section = "fiduciary"
        elif "federal" in blob or "grant" in blob or "contract" in blob or "dollar" in blob:
            section = "federal_grants"
        else:
            section = "disclosure_table"
        rows.append(
            {
                "section": section,
                "page": page,
                "table_index": tbl_num,
                "row_index": row_num,
                "cells": cells,
            }
        )
    return rows, consumed


def extract_acroform(
    pdf_source: Path | bytes | io.BytesIO,
    *,
    body_text: str | None = None,
) -> AcroFormReport:
    """Inspect all AcroForm fields, multi-row tables & per-page widgets using `pypdf` (BSD-3-Clause)."""
    try:
        if isinstance(pdf_source, Path):
            reader = PdfReader(str(pdf_source), strict=False)
        elif isinstance(pdf_source, bytes):
            reader = PdfReader(io.BytesIO(pdf_source), strict=False)
        else:
            reader = PdfReader(pdf_source, strict=False)
    except Exception as exc:
        return AcroFormReport(has_acroform=False, page_count=0, parse_error=f"pypdf_read_error: {exc}")

    page_count = len(reader.pages)
    try:
        doc_fields = reader.get_fields() or {}
    except Exception:
        doc_fields = {}

    raw_page_widgets: list[dict[str, Any]] = []
    seen_field_names: set[str] = set()

    for page_idx, page in enumerate(reader.pages, start=1):
        annots = page.get("/Annots")
        if annots is None:
            continue
        if hasattr(annots, "get_object"):
            annots = annots.get_object()
        if not isinstance(annots, list):
            continue
        page_spans: list[tuple[float, float, str]] | None = None
        for annot_ref in annots:
            try:
                ao = annot_ref.get_object() if hasattr(annot_ref, "get_object") else annot_ref
            except Exception:
                continue
            if not isinstance(ao, dict) or str(ao.get("/Subtype") or "") != "/Widget":
                continue

            chain = _walk_parent_chain(ao)
            name = _resolve_full_field_name(chain)
            tooltip = _clean_pdf_obj(_resolve_inherited_attr(chain, "/TU")) or None
            ft_raw = _clean_pdf_obj(_resolve_inherited_attr(chain, "/FT"))
            ftype = _field_type_label(ft_raw)
            v_obj = _resolve_inherited_attr(chain, "/V")
            if isinstance(v_obj, dict) and str(v_obj.get("/Type") or "") == "/Sig":
                ftype = "signature"
            raw_val = _clean_pdf_obj(v_obj)
            as_raw = _clean_pdf_obj(ao.get("/AS")) or None
            opts_obj = _resolve_inherited_attr(chain, "/Opt")
            options: tuple[str, ...] = ()
            if isinstance(opts_obj, list):
                options = tuple(_clean_pdf_obj(o) for o in opts_obj)

            rect_obj = ao.get("/Rect")
            rect: tuple[float, float, float, float] | None = None
            if rect_obj is not None and len(rect_obj) == 4:
                try:
                    rect = (float(rect_obj[0]), float(rect_obj[1]), float(rect_obj[2]), float(rect_obj[3]))
                except (TypeError, ValueError):
                    rect = None

            nearby: str | None = None
            if (not name or _GENERIC_FIELD_RE.match(name) or ftype == "button") and rect is not None:
                if page_spans is None:
                    page_spans = _extract_page_text_positions(page)
                nearby = _nearest_label_for_rect(rect, page_spans, is_button=(ftype == "button"))

            raw_page_widgets.append(
                {
                    "name": name,
                    "tooltip": tooltip,
                    "field_type": ftype,
                    "raw_value": raw_val,
                    "appearance_state": as_raw,
                    "options": options,
                    "page": page_idx,
                    "rect": rect,
                    "nearby_label": nearby,
                }
            )
            if name:
                seen_field_names.add(name)
                # Also mark leaf name so doc_fields doesn't duplicate nested field
                leaf = _clean_pdf_obj(ao.get("/T"))
                if leaf:
                    seen_field_names.add(leaf)

    group_members: dict[tuple[str, int | None], list[dict[str, Any]]] = {}
    for w in raw_page_widgets:
        if w["field_type"] == "button" and w["name"]:
            group_members.setdefault((w["name"], w["page"]), []).append(w)
    for members in group_members.values():
        members.sort(key=lambda m: (m["rect"][0] if m["rect"] else 0.0, -(m["rect"][1] if m["rect"] else 0.0)))

    widgets: list[WidgetField] = []
    for w in raw_page_widgets:
        if w["field_type"] == "signature":
            continue
        role = _classify_role(
            w["name"], w["tooltip"], w["nearby_label"], w["field_type"], w["page"], w["raw_value"]
        )
        if role == "signature":
            continue
        checked: bool | None = None
        resolved = _norm_ws(w["raw_value"])
        if w["field_type"] == "button":
            grp = group_members.get((w["name"], w["page"]), [w])
            idx = grp.index(w)
            checked, resolved = _resolve_button_semantic(
                role,
                w["name"],
                w["raw_value"],
                w["appearance_state"],
                w["options"],
                idx,
                len(grp),
                w["nearby_label"],
            )
        widgets.append(
            WidgetField(
                name=w["name"],
                canonical_role=role,
                field_type=w["field_type"],
                raw_value=w["raw_value"],
                resolved_value=resolved,
                appearance_state=w["appearance_state"],
                checked=checked,
                page=w["page"],
                rect=w["rect"],
                tooltip=w["tooltip"],
                nearby_label=w["nearby_label"],
                options=w["options"],
            )
        )

    for fname, fdict in doc_fields.items():
        if fname in seen_field_names or not isinstance(fdict, dict):
            continue
        ft_raw = _clean_pdf_obj(fdict.get("/FT"))
        ftype = _field_type_label(ft_raw)
        v_obj = fdict.get("/V")
        if isinstance(v_obj, dict) and str(v_obj.get("/Type") or "") == "/Sig":
            ftype = "signature"
        if ftype == "signature":
            continue
        raw_val = _clean_pdf_obj(v_obj)
        tooltip = _clean_pdf_obj(fdict.get("/TU")) or None
        role = _classify_role(fname, tooltip, None, ftype, None, raw_val)
        if role == "signature":
            continue
        checked = None
        resolved = _norm_ws(raw_val)
        if ftype == "button":
            checked, resolved = _resolve_button_semantic(role, fname, raw_val, None, (), 0, 1, None)
        widgets.append(
            WidgetField(
                name=fname,
                canonical_role=role,
                field_type=ftype,
                raw_value=raw_val,
                resolved_value=resolved,
                appearance_state=None,
                checked=checked,
                page=None,
                rect=None,
                tooltip=tooltip,
            )
        )

    non_sig_total = len(widgets)
    has_acroform = non_sig_total > 0

    table_rows, consumed_table_idxs = _group_table_rows(widgets)

    semantic_values: dict[str, str] = {}
    multi_lists: dict[str, list[str]] = {}
    filled_text = 0
    checked_btns = 0
    unchecked_btns = 0
    checkbox_recovered: list[str] = []

    seen_name_val: set[tuple[str, str]] = set()
    for idx, w in enumerate(widgets):
        if w.field_type == "button":
            if w.checked:
                checked_btns += 1
                tag = f"{w.canonical_role}:{w.resolved_value}" if w.canonical_role != "other_button" else f"{w.name}:checked"
                if tag not in checkbox_recovered:
                    checkbox_recovered.append(tag)
                if w.canonical_role not in ("other_button", "written_statement", "curriculum_vitae") and w.resolved_value:
                    semantic_values.setdefault(w.canonical_role, w.resolved_value)
                elif w.canonical_role in ("written_statement", "curriculum_vitae"):
                    semantic_values[w.canonical_role] = "Yes"
            else:
                unchecked_btns += 1
        elif w.resolved_value:
            key = (w.name or w.canonical_role, w.resolved_value)
            if key not in seen_name_val:
                seen_name_val.add(key)
                filled_text += 1
            if idx in consumed_table_idxs:
                continue
            if w.canonical_role in _REPEATABLE_DISCLOSURE_ROLES:
                bucket = multi_lists.setdefault(w.canonical_role, [])
                if all(existing.casefold() != w.resolved_value.casefold() for existing in bucket):
                    bucket.append(w.resolved_value)
                semantic_values.setdefault(w.canonical_role, w.resolved_value)
            elif w.canonical_role != "other_text" and w.canonical_role not in semantic_values:
                semantic_values[w.canonical_role] = w.resolved_value
            elif w.canonical_role == "other_text":
                semantic_values.setdefault(f"field:{w.name or len(semantic_values)}", w.resolved_value)

    semantic_multi = {k: tuple(v) for k, v in multi_lists.items()}

    missing_from_bt: list[str] = []
    if body_text is not None:
        bt_fold = _norm_ws(body_text).casefold()
        for w in widgets:
            if w.field_type in ("text", "choice") and w.resolved_value and len(w.resolved_value) >= 2:
                if w.resolved_value.casefold() not in bt_fold:
                    label = w.canonical_role if w.canonical_role != "other_text" else (w.name or "unnamed")
                    entry = f"{label}={w.resolved_value[:80]}"
                    if entry not in missing_from_bt:
                        missing_from_bt.append(entry)

    return AcroFormReport(
        has_acroform=has_acroform,
        page_count=page_count,
        widgets=tuple(widgets),
        non_signature_fields_total=non_sig_total,
        filled_text_fields=filled_text,
        checked_buttons=checked_btns,
        unchecked_buttons=unchecked_btns,
        semantic_values=semantic_values,
        semantic_multi_values=semantic_multi,
        table_rows=tuple(table_rows),
        missing_from_body_text=tuple(missing_from_bt),
        checkbox_states_recovered=tuple(checkbox_recovered),
    )


def render_acroform_block(report: AcroFormReport) -> str:
    """Render recovered AcroForm header fields, multi-value disclosures & table rows verbatim."""
    if not report.has_acroform:
        return ""
    lines: list[str] = []
    header_roles = (
        ("witness_name", "Witness Name"),
        ("position_title", "Position/Title"),
        ("entity_type", "Witness Type (checked)"),
        ("representation", "Representation (checked)"),
        ("signature_date", "Signature Date"),
        ("hearing_committee", "Committee"),
        ("hearing_subcommittee", "Subcommittee"),
        ("hearing_date", "Date of Hearing"),
        ("hearing_subject", "Subject of Hearing"),
    )
    emitted_values: set[str] = set()
    for role, label in header_roles:
        val = report.semantic_values.get(role)
        if val:
            lines.append(f"{label}: {val}")
            emitted_values.add(val.casefold())

    # Preserve ALL distinct non-empty values for repeatable disclosure roles (never drop rows 2..N!)
    repeatable_labels = (
        ("represented_entity", "Entity/Entities Representing"),
        ("fiduciary", "Fiduciary"),
        ("federal_grants", "Federal Grants"),
        ("foreign_payments", "Foreign Payments"),
    )
    for role, label in repeatable_labels:
        vals = report.semantic_multi_values.get(role)
        if not vals:
            single = report.semantic_values.get(role)
            vals = (single,) if single else ()
        for val in vals:
            if val:
                lines.append(f"{label}: {val}")
                emitted_values.add(val.casefold())

    # Emit ALL grouped multi-row table entries cleanly (e.g. Lockheed Row1..Row20 + foreign payments!)
    section_titles = {
        "federal_grants": "Federal Grant/Contract Table Row",
        "foreign_payments": "Foreign Payment Table Row",
        "fiduciary": "Fiduciary Table Row",
        "disclosure_table": "Disclosure Table Row",
    }
    for row in report.table_rows:
        cells = row.get("cells") or {}
        if not cells:
            continue
        sec_label = section_titles.get(row.get("section", ""), "Disclosure Table Row")
        row_tag = f"{row['row_index']}" if not row.get("table_index") else f"{row['table_index']}.{row['row_index']}"
        cell_parts = [f"{col}: {val}" for col, val in cells.items()]
        lines.append(f"{sec_label} {row_tag}: " + " | ".join(cell_parts))

    # Include any non-empty generic/unclassified text fields not already emitted
    for key, val in sorted(report.semantic_values.items()):
        if key.startswith("field:") and val and val.casefold() not in emitted_values:
            lines.append(f"{key.removeprefix('field:')}: {val}")
            emitted_values.add(val.casefold())

    if not lines:
        return ""
    return "\n\n[ACROFORM FIELDS]\n" + "\n".join(lines) + "\n"


def augment_text_with_acroform(
    body_text: str,
    page_offsets: Sequence[int],
    report: AcroFormReport | None = None,
    *,
    rendered_block: str | None = None,
) -> tuple[str, list[int], bool]:
    """Append recovered AcroForm block on a synthetic non-OCR page so digital widgets never inherit `on_ocr_page=True`.

    Accepts either a live `AcroFormReport` (rendered via `render_acroform_block`) or a
    pre-rendered `rendered_block` string from `acroform_rendered_blocks_internal.parquet`.
    """
    offsets = list(page_offsets) if page_offsets else ([0] if body_text else [])
    if rendered_block is not None:
        block = rendered_block
    elif report is not None and report.has_acroform:
        block = render_acroform_block(report)
    else:
        return body_text, offsets, False
    if not block or not block.strip():
        return body_text, offsets, False
    # Add a synthetic non-OCR page start right at the boundary of the `[ACROFORM FIELDS]` block
    # (using >= so a trailing 0-byte OCR page still advances to a distinct synthetic non-OCR page).
    block_start_byte = len(body_text.encode("utf-8"))
    if not offsets or block_start_byte >= offsets[-1]:
        offsets.append(block_start_byte)
    return body_text + block, offsets, True


def _is_negative_or_blank(val: str | None) -> bool:
    s = _norm_ws(val)
    if not s:
        return True
    if _NONZERO_DOLLAR_RE.search(s):
        return False
    if _NA_VALUE_RE.fullmatch(s):
        return True
    if _PROSE_NEGATIVE_RE.search(s) and not _NONZERO_DOLLAR_RE.search(s):
        return True
    return False


def _is_explicit_negative_answer(val: str | None) -> bool:
    """Return True ONLY when a field contains a non-empty explicit negative answer (NOT blank!)."""
    s = _norm_ws(val)
    if not s:
        return False
    return _is_negative_or_blank(s)


_BOILERPLATE_STRIP_RE = re.compile(
    r"(?:FOR\s+WITNESSES\s+APPEARING\s+IN\s+A\s+NON-?GOVERNMENTAL\s+CAPACITY|"
    r"Please\s+complete\s+the\s+following\s+fields\.?\s*"
    r"(?:If\s+necessary,\s+attach\s+additional\s+sheet\(s\)\s+to\s+provide\s+more\s+information\.?)?|"
    r"Page\s*\d+(?:\s*of\s*\d+)?)",
    re.IGNORECASE,
)


def _body_text_section_answers(body_text: str) -> dict[str, str]:
    """Extract post-prompt answer windows from flattened `body_text` for Rule XI sections."""
    anchors = [
        ("fiduciary", re.compile(r"are\s+you\s+a\s+fiduciary.*?organization\(s\)\s+or\s+entities\.?", re.I | re.S)),
        (
            "federal_grants",
            re.compile(
                r"please\s+list\s+any\s+federal\s+grants\s+or\s+contracts.*?"
                r"(?:include\s+the\s+source\s+and\s+amount\s+of\s+each\s+grant\s+or\s+contract\.?|"
                r"amount\s+of\s+each\s+grant\s+or\s+contract\.?)",
                re.I | re.S,
            ),
        ),
        (
            "foreign_payments",
            re.compile(
                r"please\s+list\s+any\s+contracts,\s*grants,\s*or\s+payments\s+originating\s+with\s+a\s+foreign\s+government.*?"
                r"(?:source\s+and\s+amount\s+of\s+each\s+(?:contract,\s*grant,?\s*or\s+payment|grant,\s*contract,?\s*or\s+payment|payment)\.?|"
                r"or\s+payment\.)",
                re.I | re.S,
            ),
        ),
        (
            "end",
            re.compile(
                r"(?:false\s+statements\s+(?:act|certification)|knowingly\s+providing\s+material\s+false|"
                r"please\s+attach\s+your|i\s+have\s+attached\s+(?:a\s+written\s+statement|my\s+curriculum\s+vitae)|"
                r"witness\s+signature|i\s+certify\s+that|check\s+all\s+that\s+apply|attach\s+the\s+following|"
                r"\*\s*rule\s+xi,\s*clause)",
                re.I,
            ),
        ),
    ]
    hits: list[tuple[int, int, str]] = []
    for name, pat in anchors:
        m = pat.search(body_text)
        if m:
            hits.append((m.start(), m.end(), name))
    hits.sort(key=lambda x: x[0])
    out: dict[str, str] = {}
    for i, (s, e, name) in enumerate(hits):
        if name == "end":
            continue
        nxt = hits[i + 1][0] if i + 1 < len(hits) else min(len(body_text), e + 600)
        raw_ans = _BOILERPLATE_STRIP_RE.sub(" ", body_text[e:nxt])
        out[name] = _norm_ws(raw_ans)
    return out


def _strip_known_acroform_values(section_text: str, acroform: AcroFormReport) -> str:
    """Remove already-classified AcroForm widget values from a flattened `body_text` section window.

    In C118+ House Rule XI AcroForms, `pdftotext` often emits all page-1 header widget values
    (Committee, Subcommittee, Hearing Date, Subject, Witness Name, Position/Title, Represented Entity)
    in a block right after the 'Are you a fiduciary...' label. Stripping those already-inspected
    widget values lets us detect genuine extra content-stream text (Fill-&-Sign / hybrid edits)
    without false-triggering on the form's own header fields.
    """
    rem = section_text
    known_vals = sorted(
        {
            _norm_ws(w.resolved_value)
            for w in acroform.widgets
            if w.field_type in ("text", "choice") and w.resolved_value and len(_norm_ws(w.resolved_value)) >= 2
        },
        key=len,
        reverse=True,
    )
    for kv in known_vals:
        rem = re.sub(re.escape(kv), " ", rem, flags=re.IGNORECASE)
    rem = _BOILERPLATE_STRIP_RE.sub(" ", rem)
    # Strip standalone page numbers, checkbox glyphs, and bare dates left after widget removal
    rem = re.sub(r"[✔✓☑☐■□•—–\-]+", " ", rem)
    rem = re.sub(r"\b\d{1,2}[/\-.]\d{1,2}[/\-.](?:19|20)?\d{2}\b", " ", rem)
    rem = re.sub(r"(?:^|\s)[A-Z0-9]{1,2}(?=\s|$)", " ", rem)
    return _norm_ws(rem)


def _body_text_substantive_flags(
    body_text: str,
    *,
    acroform: AcroFormReport | None = None,
) -> tuple[bool, bool, bool, dict[str, str]]:
    """Inspect flattened `body_text` sections for substantive fiduciary/grant/foreign disclosures."""
    sections = _body_text_section_answers(body_text or "")
    cleaned: dict[str, str] = {}
    for k, v in sections.items():
        if acroform is not None and acroform.has_acroform and acroform.filled_text_fields >= 2:
            cleaned[k] = _strip_known_acroform_values(v, acroform)
        else:
            cleaned[k] = v
    bt_fid = "fiduciary" in cleaned and not _is_negative_or_blank(cleaned["fiduciary"])
    bt_grant = "federal_grants" in cleaned and not _is_negative_or_blank(cleaned["federal_grants"])
    bt_foreign = "foreign_payments" in cleaned and not _is_negative_or_blank(cleaned["foreign_payments"])
    return bt_fid, bt_grant, bt_foreign, cleaned


def is_explicit_na_disclosure(
    body_text: str,
    acroform: AcroFormReport | None,
    *,
    page_count: int | None = None,
) -> NaDecision:
    """Deterministically detect blank/N/A Rule XI disclosures ONLY AFTER inspecting AcroForm widgets & body_text.

    Fail-closed contract:
    - If `acroform is None`, ALWAYS returns `is_explicit_na=False` (`acroform_not_inspected`).
    - Never short-circuits Adobe Fill-&-Sign PDFs where AcroForm template widgets are blank
      (`filled_text_fields <= 1` on non-empty `body_text`) or where `body_text` sections contain
      substantive disclosures!
    - Requires explicit non-empty negative answers in disclosure widgets (or Governmental witness
      with filled header widgets) AND zero substantive `body_text` disclosures / dollar amounts.
    """
    if acroform is None:
        return NaDecision(
            is_explicit_na=False,
            reason="acroform_not_inspected",
            acroform_checked=False,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    eff_pages = page_count if page_count is not None else acroform.page_count
    bt_fid, bt_grant, bt_foreign, sections = _body_text_substantive_flags(body_text or "", acroform=acroform)
    bt_has_dollar = bool(_NONZERO_DOLLAR_RE.search(body_text or ""))

    if acroform.has_acroform:
        grants_vals = acroform.field_values_for_role("federal_grants")
        foreign_vals = acroform.field_values_for_role("foreign_payments")
        fid_vals = acroform.field_values_for_role("fiduciary")

        has_grant = any(not _is_negative_or_blank(v) for v in grants_vals)
        has_foreign = any(not _is_negative_or_blank(v) for v in foreign_vals)
        has_fid = any(not _is_negative_or_blank(v) for v in fid_vals)

        # Check all multi-row table entries
        for row in acroform.table_rows:
            sec = row.get("section")
            cells = row.get("cells") or {}
            if any(not _is_negative_or_blank(v) for v in cells.values()):
                if sec == "foreign_payments":
                    has_foreign = True
                elif sec == "fiduciary":
                    has_fid = True
                else:
                    has_grant = True

        header_roles = {
            "witness_name",
            "position_title",
            "represented_entity",
            "hearing_committee",
            "hearing_subcommittee",
            "hearing_subject",
            "hearing_date",
            "hearing_label_choice",
            "signature_date",
        }
        other_substantive = False
        for w in acroform.widgets:
            if w.field_type in ("text", "choice") and w.canonical_role not in header_roles | {
                "federal_grants",
                "foreign_payments",
                "fiduciary",
            }:
                v = w.resolved_value
                if not v or _is_negative_or_blank(v) or _DATE_LIKE_RE.fullmatch(v):
                    continue
                if _NONZERO_DOLLAR_RE.search(v) or _NUMERIC_AMOUNT_RE.fullmatch(v):
                    has_grant = True
                    other_substantive = True
                elif (w.page or 0) >= 2 and len(v) >= 6:
                    other_substantive = True

        if bt_has_dollar:
            has_grant = True

        if has_grant or has_foreign or has_fid or other_substantive:
            return NaDecision(
                is_explicit_na=False,
                reason="acroform_has_substantive_disclosure",
                acroform_checked=True,
                has_substantive_grant=has_grant,
                has_substantive_foreign=has_foreign,
                has_substantive_fiduciary=has_fid,
            )

        # P0-3 Guard #1: Adobe Fill-&-Sign PDFs leave template AcroForm widgets blank (filled_text_fields <= 1)
        # while placing witness answers directly in the content stream (`body_text`)!
        if acroform.filled_text_fields <= 1 and (body_text or "").strip():
            if bt_fid or bt_grant or bt_foreign:
                return NaDecision(
                    is_explicit_na=False,
                    reason="fill_and_sign_body_text_disclosure",
                    acroform_checked=True,
                    has_substantive_grant=bt_grant,
                    has_substantive_foreign=bt_foreign,
                    has_substantive_fiduciary=bt_fid,
                )
            return NaDecision(
                is_explicit_na=False,
                reason="acroform_blank_template_requires_llm",
                acroform_checked=True,
                has_substantive_grant=False,
                has_substantive_foreign=False,
                has_substantive_fiduciary=False,
            )

        # P0-3 Guard #2: Even with filled widgets, never short-circuit if `body_text` sections hold substantive answers!
        if bt_fid or bt_grant or bt_foreign:
            return NaDecision(
                is_explicit_na=False,
                reason="body_text_has_substantive_disclosure",
                acroform_checked=True,
                has_substantive_grant=bt_grant,
                has_substantive_foreign=bt_foreign,
                has_substantive_fiduciary=bt_fid,
            )

        if eff_pages and eff_pages > 3:
            return NaDecision(
                is_explicit_na=False,
                reason="multi_page_attachment_requires_llm",
                acroform_checked=True,
                has_substantive_grant=False,
                has_substantive_foreign=False,
                has_substantive_fiduciary=False,
            )

        if acroform.semantic_values.get("entity_type") == "Governmental" and acroform.filled_text_fields >= 2:
            return NaDecision(
                is_explicit_na=True,
                reason="governmental_witness_no_disclosures",
                acroform_checked=True,
                has_substantive_grant=False,
                has_substantive_foreign=False,
                has_substantive_fiduciary=False,
            )

        # P0-3 Guard #3: Require EXPLICIT non-empty negative answers in at least the grant & foreign widgets
        # (never short-circuit on blank template widgets alone!).
        has_explicit_neg_grant = any(_is_explicit_negative_answer(v) for v in grants_vals)
        has_explicit_neg_foreign = any(_is_explicit_negative_answer(v) for v in foreign_vals)
        has_explicit_neg_fid = any(_is_explicit_negative_answer(v) for v in fid_vals)
        if has_explicit_neg_grant and has_explicit_neg_foreign and (has_explicit_neg_fid or not fid_vals):
            return NaDecision(
                is_explicit_na=True,
                reason="acroform_explicit_na",
                acroform_checked=True,
                has_substantive_grant=False,
                has_substantive_foreign=False,
                has_substantive_fiduciary=False,
            )

        # Fall through fail-closed if widgets were partially blank rather than explicitly negative
        return NaDecision(
            is_explicit_na=False,
            reason="acroform_incomplete_requires_llm",
            acroform_checked=True,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    # Flattened / scanned PDF (no AcroForm fields): inspect `body_text` conservatively.
    low_bt = (body_text or "").lower()
    if "truth in testimony" not in low_bt and "rule xi" not in low_bt:
        return NaDecision(
            is_explicit_na=False,
            reason="not_recognized_ttf_form",
            acroform_checked=True,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    if bt_has_dollar:
        return NaDecision(
            is_explicit_na=False,
            reason="body_text_has_dollar_amount",
            acroform_checked=True,
            has_substantive_grant=True,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    if eff_pages and eff_pages > 3:
        return NaDecision(
            is_explicit_na=False,
            reason="multi_page_attachment_requires_llm",
            acroform_checked=True,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    if not sections:
        return NaDecision(
            is_explicit_na=False,
            reason="sections_not_parsed",
            acroform_checked=True,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    if bt_fid or bt_grant or bt_foreign:
        return NaDecision(
            is_explicit_na=False,
            reason="body_text_has_substantive_disclosure",
            acroform_checked=True,
            has_substantive_grant=bt_grant,
            has_substantive_foreign=bt_foreign,
            has_substantive_fiduciary=bt_fid,
        )

    if (
        "federal_grants" in sections
        and "foreign_payments" in sections
        and _is_explicit_negative_answer(sections["federal_grants"])
        and _is_explicit_negative_answer(sections["foreign_payments"])
    ):
        return NaDecision(
            is_explicit_na=True,
            reason="body_text_explicit_na",
            acroform_checked=True,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    return NaDecision(
        is_explicit_na=False,
        reason="ambiguous_requires_llm",
        acroform_checked=True,
        has_substantive_grant=False,
        has_substantive_foreign=False,
        has_substantive_fiduciary=False,
    )

"""Raw `.pdf.gz` fetcher and BSD-3-Clause `pypdf` AcroForm widget/checkbox pre-pass for Rule XI forms.

House Committee Truth-in-Testimony (Rule XI, clause 2(g)(5)) PDFs from C118+ are often interactive
AcroForms whose filled widget values and checked Yes/No radio states are dropped or garbled in
flattened `body_text`. This module:
1. Fetches gzipped raw PDFs on demand from `bodies/sha256/{sha[:2]}/{sha}.gz` with an explicit
   `User-Agent`, gunzips, verifies SHA-256 byte identity against `saved_body`, and caches outside git.
2. Inspects AcroForm fields (`PdfReader.get_fields()`) AND per-page `/Annots` `/Widget` dictionaries
   (`/T`, `/TU`, `/FT`, `/V`, `/AS`, `/Opt`, `/Rect`) using already-locked `pypdf==6.21.4`
   (`BSD-3-Clause`; NEVER `fitz`/`pymupdf`).
3. Provides `is_explicit_na_disclosure()` which runs ONLY AFTER inspecting AcroForm widgets
   (fail-closed if AcroForm was not checked) so genuinely blank/N/A Rule XI disclosures skip LLM
   calls cleanly while filled C118+ grant/foreign-payment forms are 100% preserved.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import logging
import os
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from pypdf import PdfReader

DEFAULT_BODY_URL_TEMPLATE = "https://congressional-data.spicygov.ai/bodies/sha256/{prefix}/{sha}.gz"
DEFAULT_USER_AGENT = "congressional-tech-witness-claims/1.0 (+https://spicygov.ai)"
DEFAULT_PDF_CACHE_DIR = Path("/Users/mikewolfd/Work/artifacts/ct-witness-bio-canary/pdf_cache")

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_GENERIC_FIELD_RE = re.compile(r"^(?:text|button|check\s*box|checkbox|field|radio|group)\s*\d+$", re.IGNORECASE)
_OFF_STATES = frozenset({"", "off", "/off", "none", "null", "false"})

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

# Clear prose negative attestations inside C118+ grant/foreign fields (only when no non-zero $ amount).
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
_DATE_LIKE_RE = re.compile(
    r"^(?:\d{1,2}[/\-.]\d{1,2}[/\-.](?:19|20)?\d{2}|(?:19|20)\d{2}-\d{2}-\d{2}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+(?:19|20)\d{2})$",
    re.IGNORECASE,
)

# Silence noisy pypdf warnings on malformed House committee PDF headers during batch scans.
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
    s = str(val).strip()
    return s


def _is_checked_state(state: str | None) -> bool:
    if not state:
        return False
    low = state.strip().lower()
    return low not in _OFF_STATES


def _ensure_outside_git_repo(cache_dir: Path) -> None:
    """Refuse to write downloaded PDFs inside a git checkout."""
    resolved = cache_dir.resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise ValueError(
                f"Refusing to cache downloaded PDFs inside a git repository: {cache_dir} (git root: {parent})"
            )


def fetch_pdf_bytes(
    body_sha: str,
    *,
    cache_dir: Path = DEFAULT_PDF_CACHE_DIR,
    url_template: str = DEFAULT_BODY_URL_TEMPLATE,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout_s: float = 30.0,
    allow_cache_inside_tmp: bool = False,
) -> Path:
    """Fetch gzipped raw PDF, gunzip, SHA-256 verify against `body_sha`, and cache on disk."""
    sha = body_sha.lower().strip()
    if not _HEX64_RE.fullmatch(sha):
        raise ValueError(f"Expected 64-char lowercase hex SHA-256, got {body_sha!r}")
    if not allow_cache_inside_tmp:
        _ensure_outside_git_repo(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"{sha}.pdf"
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
    tmp_path = cache_dir / f".{sha}.{os.getpid()}.tmp"
    tmp_path.write_bytes(raw)
    os.replace(tmp_path, target)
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
    """Structured summary of all AcroForm fields & checkboxes recovered from a PDF."""

    has_acroform: bool
    page_count: int
    widgets: tuple[WidgetField, ...] = ()
    non_signature_fields_total: int = 0
    filled_text_fields: int = 0
    checked_buttons: int = 0
    unchecked_buttons: int = 0
    semantic_values: dict[str, str] = field(default_factory=dict)
    missing_from_body_text: tuple[str, ...] = ()
    checkbox_states_recovered: tuple[str, ...] = ()
    parse_error: str | None = None

    def field_values_for_role(self, role: str) -> list[str]:
        vals: list[str] = []
        for w in self.widgets:
            if w.canonical_role == role and w.resolved_value:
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
    if "position" in combined or ("title" in combined and "hearing" not in combined):
        return "position_title"
    if field_type == "button" and (
        "entity type" in combined or "witness type" in combined or "governmental" in combined
    ):
        return "entity_type"
    if field_type == "button" and (
        "representation" in combined
        or "representing yourself" in combined
        or "self" in combined
        or "organization" in combined
    ):
        return "representation"
    if (
        "entities representing" in combined
        or "entity/entities" in combined
        or "entity representing" in combined
        or (field_type == "text" and "representing" in combined)
    ):
        return "represented_entity"
    if "fiduciary" in combined:
        return "fiduciary"
    if "federal grant" in combined or "grants or contracts" in combined or "federal contract" in combined:
        return "federal_grants"
    if "foreign payment" in combined or "foreign government" in combined or "foreign grant" in combined:
        return "foreign_payments"
    if "written statement" in combined:
        return "written_statement"
    if "curriculum vitae" in combined or "biography" in combined or "resume" in combined:
        return "curriculum_vitae"
    if "subcommittee" in combined:
        return "hearing_subcommittee"
    if "committee" in combined and "subcommittee" not in combined:
        return "hearing_committee"
    if "subject of hearing" in combined or "hearing title" in combined:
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
    """Resolve checkbox / radio button checked state and human-readable value."""
    state = appearance_state if appearance_state is not None else raw_value
    checked = _is_checked_state(state)
    if not checked:
        return False, ""

    is_named_radio = group_size >= 2 and bool(name) and not _GENERIC_FIELD_RE.match(name)
    lbl = (nearby_label or "").lower()
    clean = state.lstrip("/").lower()

    if role == "entity_type":
        if is_named_radio:
            if clean in {"0", "choice1", "governmental"} or widget_index_in_group == 0:
                return True, "Governmental"
            if clean in {"1", "choice2", "non-governmental", "nongovernmental"} or widget_index_in_group == 1:
                return True, "Non-governmental"
        if "non-gov" in lbl or "nongov" in lbl:
            return True, "Non-governmental"
        if "gov" in lbl:
            return True, "Governmental"
        if clean in {"0", "choice1", "governmental"}:
            return True, "Governmental"
        if clean in {"1", "choice2", "non-governmental", "nongovernmental"}:
            return True, "Non-governmental"
    if role == "representation":
        if is_named_radio:
            if clean in {"0", "choice1", "self"} or widget_index_in_group == 0:
                return True, "Self"
            if clean in {"1", "choice2", "organization"} or widget_index_in_group == 1:
                return True, "Organization"
        if "self" in lbl and "org" not in lbl:
            return True, "Self"
        if "org" in lbl and "self" not in lbl:
            return True, "Organization"
        if clean in {"0", "choice1", "self"}:
            return True, "Self"
        if clean in {"1", "choice2", "organization"}:
            return True, "Organization"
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


def extract_acroform(
    pdf_source: Path | bytes | io.BytesIO,
    *,
    body_text: str | None = None,
) -> AcroFormReport:
    """Inspect all AcroForm fields & per-page widgets using `pypdf` (BSD-3-Clause)."""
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

    # Walk per-page `/Annots` widgets first to preserve page number, `/Rect`, and per-widget `/AS`.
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
            parent_ref = ao.get("/Parent")
            po = {}
            if parent_ref is not None:
                try:
                    po = parent_ref.get_object() if hasattr(parent_ref, "get_object") else parent_ref
                    if not isinstance(po, dict):
                        po = {}
                except Exception:
                    po = {}

            name = _clean_pdf_obj(ao.get("/T") or po.get("/T"))
            tooltip = _clean_pdf_obj(ao.get("/TU") or po.get("/TU")) or None
            ft_raw = _clean_pdf_obj(ao.get("/FT") or po.get("/FT"))
            ftype = _field_type_label(ft_raw)
            v_obj = ao.get("/V") if "/V" in ao else po.get("/V")
            if isinstance(v_obj, dict) and str(v_obj.get("/Type") or "") == "/Sig":
                ftype = "signature"
            raw_val = _clean_pdf_obj(v_obj)
            as_raw = _clean_pdf_obj(ao.get("/AS")) or None
            opts_obj = ao.get("/Opt") if "/Opt" in ao else po.get("/Opt")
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

    # Group radio buttons sharing the same field name & page so left-to-right ordering is deterministic.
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

    # Also capture any document-level AcroForm fields not attached to a page `/Annots` widget.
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

    # Deduplicate semantic values per canonical role (ignoring repeated header fields on page 2/3).
    semantic_values: dict[str, str] = {}
    filled_text = 0
    checked_btns = 0
    unchecked_btns = 0
    checkbox_recovered: list[str] = []

    seen_name_val: set[tuple[str, str]] = set()
    for w in widgets:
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
            if w.canonical_role not in ("other_text",) and w.canonical_role not in semantic_values:
                semantic_values[w.canonical_role] = w.resolved_value
            elif w.canonical_role == "other_text" and w.resolved_value:
                # Keep informative generic text fields under their field name so nothing is dropped.
                semantic_values.setdefault(f"field:{w.name or len(semantic_values)}", w.resolved_value)

    # Check which filled text values were missing from flattened `body_text`.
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
        missing_from_body_text=tuple(missing_from_bt),
        checkbox_states_recovered=tuple(checkbox_recovered),
    )


def render_acroform_block(report: AcroFormReport) -> str:
    """Render recovered AcroForm values and checked states as a clean verbatim text block."""
    if not report.has_acroform:
        return ""
    lines: list[str] = []
    role_labels = (
        ("witness_name", "Witness Name"),
        ("position_title", "Position/Title"),
        ("entity_type", "Witness Type (checked)"),
        ("representation", "Representation (checked)"),
        ("represented_entity", "Entity/Entities Representing"),
        ("fiduciary", "Fiduciary"),
        ("federal_grants", "Federal Grants"),
        ("foreign_payments", "Foreign Payments"),
        ("signature_date", "Signature Date"),
        ("hearing_committee", "Committee"),
        ("hearing_subcommittee", "Subcommittee"),
        ("hearing_date", "Date of Hearing"),
        ("hearing_subject", "Subject of Hearing"),
    )
    emitted_values: set[str] = set()
    for role, label in role_labels:
        val = report.semantic_values.get(role)
        if val:
            lines.append(f"{label}: {val}")
            emitted_values.add(val.casefold())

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
    report: AcroFormReport | None,
) -> tuple[str, list[int], bool]:
    """Append recovered AcroForm fields to `body_text` while keeping existing `page_offsets` valid."""
    offsets = list(page_offsets) if page_offsets else ([0] if body_text else [])
    if report is None or not report.has_acroform:
        return body_text, offsets, False
    block = render_acroform_block(report)
    if not block:
        return body_text, offsets, False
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
                r"(?:false\s+statements\s+act|please\s+attach\s+your|witness\s+signature|"
                r"i\s+certify\s+that|check\s+all\s+that\s+apply|attach\s+the\s+following)",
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


def is_explicit_na_disclosure(
    body_text: str,
    acroform: AcroFormReport | None,
    *,
    page_count: int | None = None,
) -> NaDecision:
    """Deterministically detect blank/N/A Rule XI disclosures ONLY AFTER inspecting AcroForm widgets.

    Fail-closed contract:
    - If `acroform is None`, ALWAYS returns `is_explicit_na=False` (`acroform_not_inspected`).
    - If `acroform.has_acroform`, inspects EVERY grant/foreign/fiduciary widget AND unclassified
      non-header text widgets before allowing any short-circuit.
    - Any non-zero dollar figure (`$...`) anywhere in widgets or body text blocks short-circuiting.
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

    if acroform.has_acroform:
        grants_vals = acroform.field_values_for_role("federal_grants")
        foreign_vals = acroform.field_values_for_role("foreign_payments")
        fid_vals = acroform.field_values_for_role("fiduciary")

        has_grant = any(not _is_negative_or_blank(v) for v in grants_vals)
        has_foreign = any(not _is_negative_or_blank(v) for v in foreign_vals)
        has_fid = any(not _is_negative_or_blank(v) for v in fid_vals)

        # Also inspect any generic/unclassified text fields (e.g. Text1..18) so unnamed grant boxes are never skipped!
        header_roles = {
            "witness_name",
            "position_title",
            "represented_entity",
            "hearing_committee",
            "hearing_subcommittee",
            "hearing_subject",
            "hearing_date",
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
                if _NONZERO_DOLLAR_RE.search(v):
                    has_grant = True
                    other_substantive = True
                elif (w.page or 0) >= 2 and len(v) >= 6:
                    # Page 2+ substantive unnamed box could hold grants/foreign payments/fiduciary list
                    other_substantive = True

        # Check body_text for non-zero dollar amounts (e.g., attached grant schedule on page 3+)
        if _NONZERO_DOLLAR_RE.search(body_text or ""):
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

        if eff_pages and eff_pages > 3:
            return NaDecision(
                is_explicit_na=False,
                reason="multi_page_attachment_requires_llm",
                acroform_checked=True,
                has_substantive_grant=False,
                has_substantive_foreign=False,
                has_substantive_fiduciary=False,
            )

        if acroform.semantic_values.get("entity_type") == "Governmental":
            return NaDecision(
                is_explicit_na=True,
                reason="governmental_witness_no_disclosures",
                acroform_checked=True,
                has_substantive_grant=False,
                has_substantive_foreign=False,
                has_substantive_fiduciary=False,
            )

        # Named Rule XI fields explicitly blank/N/A/None
        if (
            grants_vals
            or foreign_vals
            or fid_vals
            or any(
                w.canonical_role in {"federal_grants", "foreign_payments", "fiduciary"}
                for w in acroform.widgets
            )
        ):
            return NaDecision(
                is_explicit_na=True,
                reason="acroform_explicit_na",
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

    if _NONZERO_DOLLAR_RE.search(body_text or ""):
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

    sections = _body_text_section_answers(body_text or "")
    if not sections:
        return NaDecision(
            is_explicit_na=False,
            reason="sections_not_parsed",
            acroform_checked=True,
            has_substantive_grant=False,
            has_substantive_foreign=False,
            has_substantive_fiduciary=False,
        )

    has_fid = "fiduciary" in sections and not _is_negative_or_blank(sections["fiduciary"])
    has_grant = "federal_grants" in sections and not _is_negative_or_blank(sections["federal_grants"])
    has_foreign = "foreign_payments" in sections and not _is_negative_or_blank(sections["foreign_payments"])
    if has_fid or has_grant or has_foreign:
        return NaDecision(
            is_explicit_na=False,
            reason="body_text_has_substantive_disclosure",
            acroform_checked=True,
            has_substantive_grant=has_grant,
            has_substantive_foreign=has_foreign,
            has_substantive_fiduciary=has_fid,
        )

    if "federal_grants" in sections and "foreign_payments" in sections:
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

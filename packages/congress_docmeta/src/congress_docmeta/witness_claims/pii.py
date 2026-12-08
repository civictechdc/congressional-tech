"""4-layer deterministic PII scrubber, internal-only dedupe signals, and public 0% leak gate.

Boundary contract (strictly separating internal entity resolution from public outputs):
1. Input text is NOT pre-scrubbed before extraction/verification so internal entity resolution
   retains full disambiguation power (`work_email_domains`, keyed contact/address HMACs, work
   `City, ST`, ORCID, bar admissions, career years) in a strictly `internal_evidence_only` table.
2. Layer 1: Strict schema allowlist (`schema.py` has zero contact/DOB/SSN/home-address/family fields).
3. Layer 2: Deterministic layered regex + checksum scrubber WITH an explicit domain negative-list
   allowlist so federal grant/award IDs, bill numbers, EINs, congressional districts, career year
   ranges, legal citations, ORCID iDs, and dollar figures are never over-redacted.
4. Layer 3: Enforce deterministic PII scrubbing + document-level (0% page-leak) assertion gate
   STRICTLY at the PUBLIC output boundary (`verify.py`, `scrub_public_record`, `audit_emitted_records`)
   across every emitted public quote, value, normalized value, and public metadata string.
5. Layer 4: Mark raw OCR/LLM prompt caches and `internal_dedupe_signals.parquet` strictly
   `internal_evidence_only` (`AgentLeak` guard — never published).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

CACHE_AUDIENCE = "internal_evidence_only"

REDACTION_TOKENS: dict[str, str] = {
    "email": "[REDACTED_EMAIL]",
    "phone": "[REDACTED_PHONE]",
    "ssn": "[REDACTED_SSN]",
    "dob": "[REDACTED_DOB]",
    "address": "[REDACTED_ADDRESS]",
}

# US state and territory postal codes (for address-tied ZIP / City, ST ZIP detection).
_US_STATES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|"
    "NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC|PR|VI|GU|AS|MP"
)
_STATE_TOKEN = rf"(?:{_US_STATES}|D\.C\.)"

_STREET_SUFFIXES = (
    r"Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Drive|Dr\.?|Lane|Ln\.?|Court|Ct\.?|"
    r"Circle|Cir\.?|Way|Place|Pl\.?|Terrace|Ter\.?|Parkway|Pkwy\.?|Trail|Trl\.?|Highway|Hwy\.?|"
    r"Pike|Turnpike|Plaza|Square|Sq\.?|Alley|Loop|Run|Pass|Path|Crossing|Xing|Commons|Heights|Hts\.?"
)

_UNIT_PART = (
    r"(?:,?\s*(?:Apt\.?|Apartment|Suite|Ste\.?|Unit|Floor|Fl\.?|Rm\.?|Room|Bldg\.?|#)\s*"
    r"[A-Za-z0-9][A-Za-z0-9\-]{0,8})"
)

_CITY_STATE_ZIP_PART = (
    rf"(?:(?:,\s*|\s*\n\s*)[A-Za-z][A-Za-z.\- ]{{1,32}},?\s+{_STATE_TOKEN}\s+\d{{5}}(?:-\d{{4}})?)"
)

# --- Domain Negative-List Allowlist (MathEd-PII protection) ---
# Any span overlapping one of these domain-legitimate tokens is NEVER redacted.
_ALLOWLIST_PATTERNS: tuple[re.Pattern[str], ...] = (
    # ORCID iD: 0000-0002-1825-0097 (4-4-4-4)
    re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b"),
    # Federal grant / award / contract identifiers (NIH, DOE, NSF, DOD/FAR, HHS, NASA, etc.)
    re.compile(
        r"\b(?:R\d{2}|U\d{2}|P\d{2}|K\d{2}|T\d{2}|F\d{2}|DE|NSF|DMS|OAC|CHE|CNS|IIS|CCF|ECCS|CBET|"
        r"CMMI|SES|BCS|FA\d{4}|W\d{3}[A-Z]{2}|N\d{5}|HR\d{4}|HDTRA\d?|HHSN\d+|75N\d+|693JJ\d+|"
        r"80NSSC\w+|NNX\w+|NNH\w+|GS-\d{2}[A-Z]|47Q[A-Z0-9]+)"
        r"(?:-[A-Z0-9]{2,12}){1,4}\b",
        re.IGNORECASE,
    ),
    # Explicitly labeled Grant / Award / Contract / Cooperative Agreement / Docket numbers
    re.compile(
        r"\b(?:grant|award|contract|subgrant|subcontract|agreement|docket|project|cfda|aln|fain|"
        r"uei|duns|cage|ein|tin|tax\s*id|irs)\s*(?:no\.?|number|id|#|:)?\s*[:#]?\s*"
        r"[A-Z0-9][A-Z0-9\-/.]{3,28}\b",
        re.IGNORECASE,
    ),
    # EIN format (XX-XXXXXXX)
    re.compile(r"\b\d{2}-\d{7}\b"),
    # Congressional bills, resolutions, public laws, statutes, CFR/USC citations
    re.compile(
        r"\b(?:H\.?\s*R\.?|S\.?|H\.?\s*J\.?\s*Res\.?|S\.?\s*J\.?\s*Res\.?|"
        r"H\.?\s*Con\.?\s*Res\.?|S\.?\s*Con\.?\s*Res\.?|H\.?\s*Res\.?|S\.?\s*Res\.?|"
        r"P\.?\s*L\.?|Pub\.?\s*L\.?)\s*\d{1,5}(?:-\d{1,5})?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d{1,3}\s+(?:U\.?S\.?C\.?|C\.?F\.?R\.?|Stat\.?)\s+§?\s*\d[\w.\-()]*\b", re.IGNORECASE),
    # Legal case reporter citations (e.g., "112 S. Ct. 1234", "410 U.S. 113", "850 F.3d 100")
    re.compile(r"\b\d{1,4}\s+(?:S\.?\s*Ct\.?|L\.?\s*Ed\.?(?:\s*2d)?|F\.?\s*(?:2d|3d|4th|Supp\.?(?:\s*[23]d)?))\b", re.IGNORECASE),
    # Congressional districts: CA-12, NY-14, TX-07, DC-AL
    re.compile(rf"\b(?:{_US_STATES})-(?:\d{{1,2}}|AL)\b"),
    # Career year ranges: 2008-2014, 1999–2005, 2018-present
    re.compile(r"\b(?:19|20)\d{2}\s*[-–—]\s*(?:(?:19|20)\d{2}|present|current)\b", re.IGNORECASE),
    # Federal dollar figures
    re.compile(
        r"\$\s*\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?(?:\s*(?:million|billion|thousand|M|B|K))?\b",
        re.IGNORECASE,
    ),
)

# --- Layer 2 PII Detectors (ordered from most specific / structured to broader patterns) ---
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])"
    r"[A-Za-z0-9][A-Za-z0-9._%+\-]{0,63}"
    r"\s*@\s*"
    r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*"
    r"\.[A-Za-z]{2,24}"
    r"(?![A-Za-z0-9\-])"
)

_SSN_CUE_RE = re.compile(
    r"\b(?:SSN|S\.S\.N\.|Social\s+Security(?:\s+(?:No\.?|Number|#))?)\s*[:#\-]?\s*"
    r"(?!000|666|9\d\d)\d{3}[-\s]?(?!00)\d{2}[-\s]?(?!0000)\d{4}\b",
    re.IGNORECASE,
)

_SSN_BARE_RE = re.compile(
    r"(?<![A-Za-z0-9\-/])"
    r"(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}"
    r"(?![A-Za-z0-9\-/])"
)

_DOB_RE = re.compile(
    r"\b(?:DOB|D\.O\.B\.|Date\s+of\s+Birth|Birth\s*date|Born(?:\s+on)?)\s*[:\-]?\s*"
    r"(?:"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
    r"\d{1,2},?\s+(?:19|20)\d{2}"
    r"|\d{1,2}[/\-]\d{1,2}[/\-](?:19|20)?\d{2}"
    r"|(?:19|20)\d{2}-\d{2}-\d{2}"
    r")\b",
    re.IGNORECASE,
)

# Phones with explicit cue prefix or suffix (cell, home, mobile, phone, tel, fax, (c), (h), (m))
_PHONE_CUED_RE = re.compile(
    r"(?:"
    r"\b(?:cell|mobile|home|phone|tel(?:ephone)?|fax|direct|office|work|ph\.?|c|m|h)\s*[:#.]\s*"
    r"|\([cmh]\)\s*"
    r"|\b(?:cell|mobile|home|phone|tel(?:ephone)?|fax)\s+"
    r")"
    r"(?:\+?1[-.\s]?)?"
    r"(?:\([2-9]\d{2}\)|[2-9]\d{2})[-.\s]?[2-9]\d{2}[-.\s]?\d{4}"
    r"(?:\s*(?:ext\.?|x)\s*\d{1,5})?"
    r"(?!\d)",
    re.IGNORECASE,
)

# Bare US/NANP 10-digit phone numbers (requires valid NANP area code & exchange, separators)
_PHONE_NANP_RE = re.compile(
    r"(?<![A-Za-z0-9\-/$])"
    r"(?:\+?1[-.\s])?"
    r"(?:\([2-9]\d{2}\)[-.\s]?|[2-9]\d{2}[-.\s])"
    r"[2-9]\d{2}[-.\s]\d{4}"
    r"(?:\s*\((?:c|m|h|cell|mobile|home|work|office|fax|direct)\))?"
    r"(?:\s*(?:ext\.?|x)\s*\d{1,5})?"
    r"(?![A-Za-z0-9\-])",
    re.IGNORECASE,
)

# International phone numbers (+CC followed by 8–14 digits with separators)
_PHONE_INTL_RE = re.compile(
    r"(?<![A-Za-z0-9\-/])"
    r"\+(?:[2-9]\d{0,2}|1)[-.\s]"
    r"(?:\(\d{1,4}\)[-.\s]?)?"
    r"(?:\d[-.\s]?){7,13}\d"
    r"(?![A-Za-z0-9\-])"
)

# PO Box addresses (with optional trailing City, ST ZIP)
_PO_BOX_RE = re.compile(
    rf"\bP\.?\s*O\.?\s*Box\s+\d{{1,6}}(?:\s*{_CITY_STATE_ZIP_PART})?\b",
    re.IGNORECASE,
)

# Street addresses (single-line street core, optional multi-line City, ST ZIP tail)
_STREET_ADDR_RE = re.compile(
    r"(?<![A-Za-z0-9\-/$])"
    r"\d{1,6}[ \t]+"
    r"(?:(?:[NSEW]\.?|North|South|East|West)[ \t]+)?"
    r"(?:(?:[A-Za-z0-9'.\-]+)[ \t]+){1,5}"
    rf"(?:{_STREET_SUFFIXES})\b"
    rf"(?:,?[ \t]*(?:NW|NE|SW|SE|N\.W\.|N\.E\.|S\.W\.|S\.E\.))?"
    rf"(?:{_UNIT_PART})?"
    rf"(?:{_CITY_STATE_ZIP_PART})?",
    re.IGNORECASE,
)

# Standalone labeled residential/mailing address line (same line only; never eats org name on next line)
_LABELED_ADDR_RE = re.compile(
    r"\b(?:Home[ \t]+Address|Residential[ \t]+Address|Mailing[ \t]+Address|Street[ \t]+Address|Address)[ \t]*:[ \t]*"
    r"(?=\d|P\.?\s*O\.?\s*Box)[^\n]{6,120}",
    re.IGNORECASE,
)

# Address-tied State + ZIP5 or ZIP+4 (single-line city prefix; never matches bare "Bethesda, MD" or "MD-08")
_STATE_ZIP_RE = re.compile(
    rf"\b(?:[A-Z][A-Za-z.\-]{{1,24}}(?:[ \t]+[A-Z][A-Za-z.\-]{{1,20}}){{0,2}},[ \t]*)?"
    rf"{_STATE_TOKEN}[ \t]+\d{{5}}(?:-\d{{4}})?\b"
)

# Street-address false-positive guard: institutional building/program phrases that aren't residential streets
_NON_ADDRESS_STREET_RE = re.compile(
    r"\b(?:century|congress|amendment|chapter|section|title|article|rule|clause|year|years|month|"
    r"months|day|days|million|billion|thousand|percent|fiscal|session|hearing)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PiiFinding:
    """One detected PII span before scrubbing (or residual leak if found post-scrub)."""

    kind: str  # email | phone | ssn | dob | address
    start: int  # char offset
    end: int
    matched: str


@dataclass(frozen=True)
class ScrubResult:
    """Result of deterministic PII scrubbing on a text string."""

    scrubbed_text: str
    findings: tuple[PiiFinding, ...]
    counts: dict[str, int]
    redacted: bool


def _allowlisted_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pat in _ALLOWLIST_PATTERNS:
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    return spans


def _overlaps_any(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    for a, b in spans:
        if start < b and a < end:
            return True
    return False


def _valid_nanp_digits(raw: str) -> bool:
    """Check NANP area code/exchange structure and reject obvious non-phones (e.g. 2020-2024)."""
    digits = [c for c in raw if c.isdigit()]
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if len(digits) < 10:
        return False
    # Area code [2-9]XX, exchange [2-9]XX
    if digits[0] in "01" or digits[3] in "01":
        return False
    return True


def _is_valid_street_candidate(text: str, start: int, end: int) -> bool:
    """Reject narrative number+word+suffix false positives like '100 ways' or '12 years on the Court'."""
    snippet = text[start:end]
    # Reject bare lowercase narrative phrases like "3 ways", "20 places", "5 runs", "2 circles"
    low = snippet.lower()
    if _NON_ADDRESS_STREET_RE.search(low):
        return False
    # If the suffix is an ambiguous English noun (Way, Court, Place, Run, Pass, Loop, Circle, Drive, Park),
    # require either Title-Case/UPPER-CASE on the street words OR a trailing unit/quadrant/ZIP.
    tokens = snippet.split()
    if len(tokens) < 3:
        return False
    # Check street body tokens (after house number)
    body_tokens = tokens[1:]
    ambiguous_suffixes = {"way", "court", "place", "run", "pass", "path", "loop", "circle", "drive", "square", "commons"}
    last_clean = body_tokens[-1].rstrip(".,").lower()
    has_location_anchor = bool(
        re.search(r"(?:Apt|Suite|Ste|Unit|#|NW|NE|SW|SE|\d{5})", snippet, re.IGNORECASE)
    )
    if not has_location_anchor:
        # At least the street name token AND the street suffix must start uppercase
        # (prevents "15 years in the court" or "20 different ways")
        if last_clean in ambiguous_suffixes and not body_tokens[-1][0].isupper():
            return False
        if not any(t[0].isupper() for t in body_tokens[:-1]):
            return False
        # Reject common prose words directly before an ambiguous suffix ("10 different Ways", "2008 Economic Court")
        first_word = body_tokens[0].lower().rstrip(".,")
        if first_word in {
            "a", "an", "the", "of", "in", "on", "to", "for", "with", "from", "by", "at",
            "more", "less", "other", "new", "different", "major", "federal", "supreme", "district",
            "circuit", "appellate", "military", "bankruptcy", "tax", "claims", "international",
        } and last_clean in {"court", "way", "place", "run", "pass", "path", "loop", "circle"}:
            return False
        # Require at least one real street-type cue when suffix is "Court" (avoid "4th U.S. Circuit Court")
        if last_clean == "court" and not re.search(r"(?:^|\s)\d{1,5}\s+[A-Z][a-z]+\s+Court\b", snippet):
            return False
    return True


def scan_pii(text: str | None) -> list[PiiFinding]:
    """Deterministically detect all non-allowlisted PII spans in `text` (non-overlapping, sorted)."""
    if not text:
        return []
    allow = _allowlisted_spans(text)
    candidates: list[PiiFinding] = []

    def add(kind: str, m: re.Match[str], *, check_street: bool = False, check_nanp: bool = False) -> None:
        s, e = m.start(), m.end()
        if _overlaps_any(s, e, allow):
            return
        if check_nanp and not _valid_nanp_digits(m.group(0)):
            return
        if check_street and not _is_valid_street_candidate(text, s, e):
            return
        candidates.append(PiiFinding(kind=kind, start=s, end=e, matched=m.group(0)))

    for m in _EMAIL_RE.finditer(text):
        add("email", m)
    for m in _SSN_CUE_RE.finditer(text):
        add("ssn", m)
    for m in _SSN_BARE_RE.finditer(text):
        add("ssn", m)
    for m in _DOB_RE.finditer(text):
        add("dob", m)
    for m in _PHONE_CUED_RE.finditer(text):
        add("phone", m, check_nanp=True)
    for m in _PHONE_NANP_RE.finditer(text):
        add("phone", m, check_nanp=True)
    for m in _PHONE_INTL_RE.finditer(text):
        add("phone", m)
    for m in _LABELED_ADDR_RE.finditer(text):
        add("address", m)
    for m in _PO_BOX_RE.finditer(text):
        add("address", m)
    for m in _STREET_ADDR_RE.finditer(text):
        add("address", m, check_street=True)
    for m in _STATE_ZIP_RE.finditer(text):
        add("address", m)

    # Deduplicate overlapping spans: prefer earliest start, then longest match.
    candidates.sort(key=lambda f: (f.start, -(f.end - f.start)))
    resolved: list[PiiFinding] = []
    last_end = -1
    for f in candidates:
        if f.start < last_end:
            continue
        resolved.append(f)
        last_end = f.end
    return resolved


def scrub_text(text: str) -> ScrubResult:
    """Replace all detected PII spans in `text` with typed redaction placeholders."""
    if not text:
        return ScrubResult(scrubbed_text=text, findings=(), counts={}, redacted=False)
    findings = scan_pii(text)
    if not findings:
        return ScrubResult(scrubbed_text=text, findings=(), counts={}, redacted=False)
    parts: list[str] = []
    counts: dict[str, int] = {}
    pos = 0
    for f in findings:
        parts.append(text[pos : f.start])
        parts.append(REDACTION_TOKENS[f.kind])
        counts[f.kind] = counts.get(f.kind, 0) + 1
        pos = f.end
    parts.append(text[pos:])
    scrubbed = "".join(parts)
    # Second-pass idempotency check: if any boundary pattern emerged after redaction, scrub once more.
    residual = scan_pii(scrubbed)
    if residual:
        parts2: list[str] = []
        pos2 = 0
        extra: list[PiiFinding] = list(findings)
        for f in residual:
            parts2.append(scrubbed[pos2 : f.start])
            parts2.append(REDACTION_TOKENS[f.kind])
            counts[f.kind] = counts.get(f.kind, 0) + 1
            extra.append(f)
            pos2 = f.end
        parts2.append(scrubbed[pos2:])
        scrubbed = "".join(parts2)
        findings = extra
    return ScrubResult(
        scrubbed_text=scrubbed,
        findings=tuple(findings),
        counts=counts,
        redacted=True,
    )


def scrub_document(
    text: str,
    page_offsets: Sequence[int],
) -> tuple[ScrubResult, list[int]]:
    """Scrub a multi-page document page-by-page while keeping UTF-8 `page_offsets` exact.

    Also performs a cross-boundary check on the reassembled scrubbed document so multi-line PII
    spanning a page break cannot slip through.
    """
    raw_bytes = text.encode("utf-8")
    if not page_offsets:
        res = scrub_text(text)
        return res, [0] if res.scrubbed_text else []

    new_chunks: list[str] = []
    new_offsets: list[int] = []
    all_findings: list[PiiFinding] = []
    counts: dict[str, int] = {}
    byte_cursor = 0
    char_cursor = 0

    for i, start_b in enumerate(page_offsets):
        end_b = page_offsets[i + 1] if i + 1 < len(page_offsets) else len(raw_bytes)
        page_str = raw_bytes[start_b:end_b].decode("utf-8", errors="replace")
        res = scrub_text(page_str)
        new_offsets.append(byte_cursor)
        new_chunks.append(res.scrubbed_text)
        byte_cursor += len(res.scrubbed_text.encode("utf-8"))
        for f in res.findings:
            all_findings.append(
                PiiFinding(kind=f.kind, start=char_cursor + f.start, end=char_cursor + f.end, matched=f.matched)
            )
        for k, v in res.counts.items():
            counts[k] = counts.get(k, 0) + v
        char_cursor += len(page_str)

    joined = "".join(new_chunks)
    # Cross-page boundary safety check: if any PII straddled a page break, scrub joined text cleanly.
    cross = scan_pii(joined)
    if cross:
        res2 = scrub_text(joined)
        joined = res2.scrubbed_text
        for k, v in res2.counts.items():
            counts[k] = counts.get(k, 0) + v
        all_findings.extend(res2.findings)
        # Re-clamp offsets to stay within valid UTF-8 length
        max_b = len(joined.encode("utf-8"))
        new_offsets = [min(o, max_b) for o in new_offsets]

    return (
        ScrubResult(
            scrubbed_text=joined,
            findings=tuple(all_findings),
            counts=counts,
            redacted=bool(all_findings),
        ),
        new_offsets,
    )


EMITTED_PII_CHECK_FIELDS: tuple[str, ...] = (
    "evidence_quote",
    "verbatim",
    "organization",
    "parent_body",
    "title",
    "field",
    "value",
    "normalized_value",
    "normalized_organization",
    "normalized_title",
    "normalized_field",
    "normalized_parent_body",
    "recipient_entity",
    "foreign_entity",
    "amount_raw",
    "fiscal_years",
    "signature_date",
    "subject_quote",
    "quote",
)


def audit_emitted_records(
    records: Iterable[Mapping[str, Any]],
    *,
    fields: Sequence[str] = EMITTED_PII_CHECK_FIELDS,
    doc_id_field: str = "body_sha",
) -> dict[str, Any]:
    """Document-level (0% page-leak) PII audit across emitted records.

    Returns exact counts of leaking documents, leaking records, and per-kind leaks.
    """
    leaks: list[dict[str, Any]] = []
    leaking_docs: set[str] = set()
    by_kind: dict[str, int] = {}
    total_records = 0

    for idx, rec in enumerate(records):
        total_records += 1
        doc_id = str(rec.get(doc_id_field) or f"row:{idx}")
        for fname in fields:
            val = rec.get(fname)
            if not isinstance(val, str) or not val:
                continue
            hits = scan_pii(val)
            if hits:
                leaking_docs.add(doc_id)
                for h in hits:
                    by_kind[h.kind] = by_kind.get(h.kind, 0) + 1
                    leaks.append(
                        {
                            "doc_id": doc_id,
                            "field": fname,
                            "kind": h.kind,
                            "start": h.start,
                            "end": h.end,
                        }
                    )
    return {
        "total_records": total_records,
        "leaking_docs": len(leaking_docs),
        "leaking_doc_ids": sorted(leaking_docs),
        "total_leaks": len(leaks),
        "leaks_by_kind": by_kind,
        "leaks": leaks,
        "passed": len(leaks) == 0,
    }


def assert_zero_page_pii_leak(
    text: str,
    page_offsets: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Verify 0% page-level PII leakage across a scrubbed document.

    Returns a receipt dict `{pages_checked, pages_with_leak, leaks_by_kind, passed}`.
    """
    raw_bytes = text.encode("utf-8")
    offsets = list(page_offsets) if page_offsets else ([0] if raw_bytes else [])
    pages_with_leak: list[int] = []
    leaks_by_kind: dict[str, int] = {}

    for i, start_b in enumerate(offsets):
        end_b = offsets[i + 1] if i + 1 < len(offsets) else len(raw_bytes)
        page_str = raw_bytes[start_b:end_b].decode("utf-8", errors="replace")
        hits = scan_pii(page_str)
        if hits:
            pages_with_leak.append(i + 1)
            for h in hits:
                leaks_by_kind[h.kind] = leaks_by_kind.get(h.kind, 0) + 1

    # Also check full joined string in case anything spans a page boundary
    if not pages_with_leak:
        whole_hits = scan_pii(text)
        if whole_hits:
            pages_with_leak.append(0)
            for h in whole_hits:
                leaks_by_kind[h.kind] = leaks_by_kind.get(h.kind, 0) + 1

    return {
        "pages_checked": len(offsets),
        "pages_with_leak": pages_with_leak,
        "leaks_by_kind": leaks_by_kind,
        "passed": len(pages_with_leak) == 0,
    }


# --- Internal-Only Dedupe Signal Extraction (strictly `internal_evidence_only`, NEVER published) ---

CONSUMER_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "ymail.com",
        "rocketmail.com",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "aol.com",
        "protonmail.com",
        "proton.me",
        "pm.me",
        "comcast.net",
        "verizon.net",
        "att.net",
        "sbcglobal.net",
        "bellsouth.net",
        "cox.net",
        "charter.net",
        "earthlink.net",
        "optonline.net",
        "fastmail.com",
        "gmx.com",
        "gmx.net",
        "mail.com",
        "zoho.com",
        "hey.com",
    }
)

_ORCID_RE = re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b")
_BAR_ADMISSION_RE = re.compile(
    r"\b(?:(?:admitted\s+to\s+(?:the\s+)?|member\s+of\s+(?:the\s+)?)[A-Z][A-Za-z.\s]{1,35}\bBar\b|"
    r"(?:State\s+Bar(?:\s+of\s+[A-Z][a-z]+)?|Bar\s+(?:No\.?|Number|ID|#))\s*[:#]?\s*[A-Z0-9\-]{2,16})",
    re.IGNORECASE,
)
_CAREER_YEAR_RE = re.compile(r"(?<!\d)(?:19[5-9]\d|20[0-2]\d)(?!\d)")
_CITY_STATE_RE = re.compile(
    rf"\b([A-Z][a-zA-Z.\-]{{1,22}}(?:[ \t]+[A-Z][a-zA-Z.\-]{{1,18}}){{0,2}}),[ \t]*({_US_STATES}|D\.C\.)\b"
)


def _hmac_hex(key: bytes, namespace: str, normalized_value: str) -> str:
    msg = f"{namespace}:{normalized_value}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def load_or_create_internal_hmac_key(enclave_dir: Path) -> bytes:
    """Load or create a local 32-byte internal enclave HMAC key strictly outside git repos."""
    resolved = enclave_dir.resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise ValueError(f"Refusing to store internal HMAC key inside git repo: {enclave_dir}")
    enclave_dir.mkdir(parents=True, exist_ok=True)
    key_path = enclave_dir / ".internal_hmac_key"
    if key_path.is_file():
        data = key_path.read_bytes()
        if len(data) >= 32:
            return data[:32]
    key = secrets.token_bytes(32)
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    return key


def _normalize_phone_digits(raw: str) -> str:
    digits = "".join(c for c in raw if c.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _normalize_address_for_hmac(raw: str) -> str:
    s = re.sub(r"[^a-z0-9]+", " ", raw.casefold()).strip()
    return s


def extract_internal_dedupe_signals(
    raw_text: str,
    *,
    body_sha: str,
    hmac_key: bytes,
    witness_key: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """Extract internal-only disambiguation signals from unmodified witness text.

    STRICTLY `audience="internal_evidence_only"` — NEVER exported to public R2 or public tables.
    Stores institutional/work email domains (excluding consumer domains), keyed HMAC-SHA256 digests
    of normalized email/phone/address (zero plaintext personal phone/email/street/SSN/DOB), work
    `City, ST`, ORCIDs, bar admission cues, and career/graduation year anchors.
    """
    if len(hmac_key) < 16:
        raise ValueError("Internal HMAC key must be at least 16 bytes")

    findings = scan_pii(raw_text)
    work_domains: set[str] = set()
    email_hmacs: set[str] = set()
    phone_hmacs: set[str] = set()
    address_hmacs: set[str] = set()
    has_consumer_email = False
    has_phone = False
    has_street_address = False
    has_dob = False
    has_ssn = False

    for f in findings:
        if f.kind == "email":
            norm_email = re.sub(r"\s+", "", f.matched).casefold()
            email_hmacs.add(_hmac_hex(hmac_key, "email", norm_email))
            if "@" in norm_email:
                dom = norm_email.rsplit("@", 1)[1]
                if dom in CONSUMER_EMAIL_DOMAINS:
                    has_consumer_email = True
                else:
                    work_domains.add(dom)
        elif f.kind == "phone":
            has_phone = True
            digits = _normalize_phone_digits(f.matched)
            if len(digits) >= 7:
                phone_hmacs.add(_hmac_hex(hmac_key, "phone", digits))
        elif f.kind == "address":
            has_street_address = True
            norm_addr = _normalize_address_for_hmac(f.matched)
            if norm_addr:
                address_hmacs.add(_hmac_hex(hmac_key, "address", norm_addr))
        elif f.kind == "dob":
            has_dob = True
        elif f.kind == "ssn":
            has_ssn = True

    # Geographic City, ST disambiguators (no street number or ZIP code)
    city_states: set[str] = set()
    for m in _CITY_STATE_RE.finditer(raw_text):
        city = re.sub(r"\s+", " ", m.group(1)).strip()
        st = "DC" if m.group(2).upper() == "D.C." else m.group(2).upper()
        # Exclude common false-positive prefixes like "Street, NW" or boilerplate words
        if city.casefold() in {"street", "avenue", "road", "drive", "suite", "box", "floor", "room"}:
            continue
        city_states.add(f"{city}, {st}")

    orcids = sorted(set(_ORCID_RE.findall(raw_text)))
    bar_cues = sorted({re.sub(r"\s+", " ", m.group(0)).strip() for m in _BAR_ADMISSION_RE.finditer(raw_text)})[:12]
    career_years = sorted({int(y) for y in _CAREER_YEAR_RE.findall(raw_text)})

    return {
        "audience": CACHE_AUDIENCE,
        "body_sha": body_sha,
        "witness_key": witness_key,
        "kind": kind,
        "work_email_domains": sorted(work_domains),
        "email_hmacs": sorted(email_hmacs),
        "phone_hmacs": sorted(phone_hmacs),
        "address_hmacs": sorted(address_hmacs),
        "work_city_states": sorted(city_states)[:20],
        "orcids": orcids,
        "bar_admissions": bar_cues,
        "career_years": career_years,
        "has_consumer_email": has_consumer_email,
        "has_phone": has_phone,
        "has_street_address": has_street_address,
        "has_dob": has_dob,
        "has_ssn": has_ssn,
    }


def scrub_public_record(
    record: Mapping[str, Any],
    *,
    fields: Sequence[str] = EMITTED_PII_CHECK_FIELDS,
) -> dict[str, Any]:
    """Scrub all public-facing string fields on a record at the public output boundary."""
    out = dict(record)
    for fname in fields:
        val = out.get(fname)
        if isinstance(val, str) and val:
            out[fname] = scrub_text(val).scrubbed_text
    return out


def export_public_records(
    records: Iterable[Mapping[str, Any]],
    *,
    fields: Sequence[str] = EMITTED_PII_CHECK_FIELDS,
    doc_id_field: str = "body_sha",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrub all records for public export and enforce the 0% document-level PII leak gate."""
    cleaned = [scrub_public_record(r, fields=fields) for r in records]
    audit = audit_emitted_records(cleaned, fields=fields, doc_id_field=doc_id_field)
    if not audit["passed"]:
        raise ValueError(
            f"Public output boundary 0% PII leak gate FAILED: {audit['leaks_by_kind']} "
            f"(leaking_docs={audit['leaking_docs']})"
        )
    return cleaned, audit


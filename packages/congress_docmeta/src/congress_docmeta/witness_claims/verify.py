"""C2 verifier (hardened Slice 2): ground quotes in UTF-8 bytes, enforce WIT-R fixes, Rule XI & PII gate.

Verifications enforced deterministically:
1. Verbatim span grounding: every quote occurs in the document text after NFKC and whitespace collapse
   (case-sensitive). Only on OCR pages may it match an OCR-damaged window under V7's `_ocr_fuzzy_similar`
   thresholds (`ocr_repaired=True`). Every non-null value lies inside its evidence_quote (supporting
   abbreviated 2-digit end years such as `2007-10` / `1994-97`).
2. Document-type & Rule XI gating: rejects all claims when `document_type == "other"`; requires
   `kind == "ttf"` AND `document_type == "disclosure_form"` for `TTF_ONLY` claim types; validates
   `federal_grant_contract`, `foreign_gov_payment`, and `signature_date` (`as_of`), rejecting negative
   placeholders / `$0`-only disclosures and non-USD `$` currencies in `parse_amount_usd()`.
3. WIT-R Slice-2 fixes:
   (a) Organization sub-body fragments: requires grounded `parent_body` or rejects standalone generic
       fragments ("Trustees", "Intelligence", "Executive Board", "Finance Committee", "Program Committee").
   (b) PDF line-break & end-of-line hyphenation: preserves verbatim `evidence_quote` while emitting
       clean de-hyphenated `normalized_value` (explicit compound allowlist; routine words like
       `Pre-\nsident`, `Co-\nmmittee`, `Special Edu-\ncation` de-hyphenate cleanly) + `parent_body`
       propagation into `normalized_value`.
   (c) Combined multi-role year ranges: emits `date_scope` ("entry_span" vs "role_exact") without
       double-matching single compound titles such as "Chief Executive Officer".
4. Layer 3 PII Gate: scans every emitted subject quote, evidence_quote, value, and normalized string
   with `pii.scan_pii()` — any residual PII immediately rejects the claim (`pii_leak_detected`).
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from congress_docmeta.v7.models import _ocr_fuzzy_similar

from . import pii
from .schema import CLAIM_TYPES, DATE_SCOPES, GRANT_CONTRACT_TYPES, TTF_ONLY

VERIFIER_VERSION = "witness-claims-verifier@2"
MAX_QUOTE_CHARS = 400
YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
EMPLOYMENT_CUE_RE = re.compile(
    r"\b(?:served|serves|serving|joined|join|worked|works|working|was|were|previously|formerly|former|prior|"
    r"before|until|since|from|appointed|named|elected|held|led|directed|managed|spent|began|started|"
    r"became|retired|tenure|career|position|role|employed|commissioned|assigned|nominated|confirmed)\b",
    re.IGNORECASE,
)
SENTENCE_END_RE = re.compile(r"[.!?;](?=\s)|\n\s*\n")
DEGREE_LEVELS = (  # (level, pattern over the casefolded, de-dotted degree text); first match wins
    ("law", r"\b(?:jd|j d|juris doctor|llm|ll m|llb|ll b)\b"),
    ("medical", r"\b(?:md|m d|do|dds|dmd|dvm|doctor of medicine)\b"),
    ("doctorate", r"\b(?:phd|ph d|dphil|edd|ed d|scd|drph|doctor(?:ate)?)\b"),
    ("master", r"\b(?:ma|ms|msc|mba|mpa|mpp|mph|msw|med|mfa|meng|mas|master'?s?|masters)\b"),
    ("bachelor", r"\b(?:ba|bs|bsc|ab|bba|bfa|bsn|beng|bachelor'?s?|baccalaureate|undergraduate)\b"),
    ("associate", r"\b(?:aa|as|aas|associate)\b"),
)

# --- WIT-R Fix (a): Standalone generic sub-body fragments requiring a grounded `parent_body` ---
STANDALONE_SUBBODY_FRAGMENTS: frozenset[str] = frozenset(
    {
        "trustees",
        "board of trustees",
        "board of directors",
        "board of governors",
        "board of regents",
        "board of advisors",
        "board",
        "executive board",
        "executive committee",
        "finance committee",
        "audit committee",
        "advisory board",
        "advisory committee",
        "steering committee",
        "oversight committee",
        "nominating committee",
        "compensation committee",
        "governance committee",
        "policy committee",
        "legislative committee",
        "ethics committee",
        "program committee",
        "election committee",
        "membership committee",
        "awards committee",
        "search committee",
        "planning committee",
        "publications committee",
        "editorial board",
        "review panel",
        "intelligence",
        "judiciary",
        "finance",
        "armed services",
        "appropriations",
        "budget",
        "ways and means",
        "subcommittee",
        "committee",
        "council",
        "commission",
        "section",
        "division",
        "department",
        "office",
        "bureau",
        "task force",
        "working group",
        "panel",
        "faculty",
        "senate",
        "house",
        "leadership",
    }
)

_UNQUALIFIED_SUBBODY_RE = re.compile(
    r"^(?:the\s+)?(?:section|subcommittee|working\s+group|task\s+force)\s+(?:on|of)\s+[a-z0-9][a-z0-9\s,&'\-]{1,60}$",
    re.IGNORECASE,
)

# --- WIT-R Fix (b): De-hyphenation with explicit compound allowlist (P1-3 fix) ---
# True hyphenated lowercase compounds that SHOULD keep their hyphen when wrapped across a line.
# Routine words like "Pre-\nsident", "Pro-\ngram", "Re-\nsearch", "Ex-\necutive", "Inter-\nnational",
# "Trans-\nportation", "Co-\nmmittee", "Sub-\ncommittee" are NOT in this allowlist and de-hyphenate cleanly.
_EXPLICIT_COMPOUND_HYPHENS: frozenset[str] = frozenset(
    {
        "co-chair",
        "co-chairs",
        "co-chaired",
        "co-chairing",
        "co-chairman",
        "co-chairwoman",
        "co-chairperson",
        "co-founder",
        "co-founders",
        "co-director",
        "co-directors",
        "co-author",
        "co-authors",
        "non-profit",
        "non-profits",
        "non-governmental",
        "vice-president",
        "vice-presidents",
        "ex-officio",
        "self-employed",
        "mid-level",
        "long-term",
        "short-term",
        "full-time",
        "part-time",
        "well-known",
    }
)

_SOFT_HYPHEN_WRAP_RE = re.compile(r"([A-Za-z]{2,})[-\u2010\u2011\u00ad][ \t]*\r?\n[ \t]*([a-z]{2,})")
_COMPOUND_HYPHEN_WRAP_RE = re.compile(r"([A-Za-z0-9.])[-\u2010\u2011][ \t]*\r?\n[ \t]*([A-Z])")

# --- WIT-R Fix (c): Combined multi-role entry detection (P1-7: compound titles matched atomically!) ---
_ROLE_TITLE_NOUN_RE = re.compile(
    r"\b(?:"
    r"chief\s+(?:executive|operating|financial|technology|information|legal|administrative|medical|science|"
    r"compliance|strategy|investment|revenue|marketing|human\s+resources)\s+officer|"
    r"chief\s+of\s+staff|"
    r"(?:executive|senior|assistant|associate|deputy)\s+vice\s+president|"
    r"(?:deputy|associate|assistant|senior)\s+general\s+counsel|"
    r"general\s+counsel|"
    r"(?:managing|executive|deputy|associate|assistant|senior)\s+director|"
    r"(?:vice|co-?)\s*chair(?:man|woman|person)?|"
    r"chair(?:man|woman|person)?|"
    r"vice\s+president|"
    r"president|"
    r"director|"
    r"chief\s+counsel|"
    r"counsel|"
    r"chief|"
    r"deputy|"
    r"manager|"
    r"analyst|"
    r"senior\s+associate|"
    r"associate|"
    r"partner|"
    r"(?:council|board)\s+member|"
    r"member|"
    r"officer|"
    r"secretary|"
    r"treasurer|"
    r"commissioner|"
    r"fellow|"
    r"professor|"
    r"dean|"
    r"commander|"
    r"superintendent|"
    r"trustee|"
    r"advis[eo]r|"
    r"specialist|"
    r"attorney|"
    r"engineer|"
    r"scientist|"
    r"coordinator|"
    r"administrator|"
    r"supervisor|"
    r"representative|"
    r"leader|"
    r"head"
    r")\b",
    re.IGNORECASE,
)
_MULTI_ROLE_PROGRESSION_RE = re.compile(
    r"\b(?:progressing\s+from|rising\s+from|successively|sequentially|various\s+(?:roles|positions)|"
    r"several\s+(?:roles|positions)|multiple\s+(?:roles|positions)|including\s+serving\s+as)\b",
    re.IGNORECASE,
)

# --- Rule XI negative placeholders & USD amount / signature date parsing (P1-7 fixes) ---
_NEGATIVE_PLACEHOLDER_RE = re.compile(
    r"^(?:n/?a|n\.a\.?|none|no|no\.|nil|not\s+applicable|nothing(?:\s+to\s+report)?|"
    r"none(?:\s+to\s+report|\s+received)?|self|myself|[-–—_./xX]+|\$?\s*0+(?:\.0+)?)\.?$",
    re.IGNORECASE,
)

# Non-USD currency prefixes or suffixes that MUST NOT be parsed as USD!
_NON_USD_CURRENCY_RE = re.compile(
    r"(?:\b(?:CAD|CA|AUD|AU|NZD|NZ|HKD|HK|SGD|SG|MXN|MX|TWD|NT|ARS|CLP|COP|BBD|BMD|FJD|JMD|TTD|"
    r"EUR|GBP|JPY|CHF|CNY|RMB|INR|KRW|BRL|ZAR)\s*\$|"
    r"(?<![A-Za-z])[CANHS]\s*\$|"
    r"\$\s*\d[\d,]*(?:\.\d+)?\s*(?:thousand|million|billion|trillion|[kmb])?\s*"
    r"(?:CAD|AUD|NZD|HKD|SGD|MXN|TWD)\b|"
    r"[€£¥₹])",
    re.IGNORECASE,
)

_USD_AMOUNT_RE = re.compile(
    r"(?:US\s*)?\$\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(thousand|million|billion|trillion|[kmb])?\b",
    re.IGNORECASE,
)
_USD_MULTIPLIERS = {
    "k": 1_000.0,
    "thousand": 1_000.0,
    "m": 1_000_000.0,
    "million": 1_000_000.0,
    "b": 1_000_000_000.0,
    "billion": 1_000_000_000.0,
    "trillion": 1_000_000_000_000.0,
}

_ABBREV_MONTH_RE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.",
    re.IGNORECASE,
)

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%m.%d.%Y",
    "%m/%d/%y",
    "%m-%d-%y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%b %d %Y",
    "%d %B %Y",
    "%d %b %Y",
)


def normalize_map(text: str) -> tuple[str, list[int]]:
    """NFKC per character, whitespace runs collapsed to one space; map each output char to its raw index."""
    out: list[str] = []
    idx: list[int] = []
    in_ws = False
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch):
            if c.isspace():
                if not in_ws and out:
                    out.append(" ")
                    idx.append(i)
                in_ws = True
            else:
                out.append(c)
                idx.append(i)
                in_ws = False
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


def norm(text: str) -> str:
    return normalize_map(text)[0]


def fold(text: str) -> str:
    return norm(text).casefold()


def normalize_join_value(text: str | None) -> str | None:
    """De-hyphenate PDF line breaks and normalize whitespace for downstream joins (WIT-R fix #2 & P1-3).

    Examples:
        "Special Edu-\\ncation" -> "Special Education"
        "Pre-\\nsident" -> "President"
        "Co-\\nmmittee" -> "Committee"
        "co-\\nchair" -> "co-chair"
        "U.S.\\nTreasury Department" -> "U.S. Treasury Department"
        "U.S.-\\nChina Commission" -> "U.S.-China Commission"
    """
    if text is None:
        return None
    s = unicodedata.normalize("NFKC", str(text))
    # Preserve capitalized compound wraps ("U.S.-\nChina" -> "U.S.-China", "Vice-\nPresident" -> "Vice-President")
    s = _COMPOUND_HYPHEN_WRAP_RE.sub(lambda m: f"{m.group(1)}-{m.group(2)}", s)

    # For lowercase continuation wraps, keep hyphen ONLY if the combined word is in the explicit compound allowlist
    def _join_soft(m: re.Match[str]) -> str:
        left, right = m.group(1), m.group(2)
        if f"{left}-{right}".casefold() in _EXPLICIT_COMPOUND_HYPHENS:
            return f"{left}-{right}"
        return f"{left}{right}"

    s = _SOFT_HYPHEN_WRAP_RE.sub(_join_soft, s)
    s = s.replace("\u00ad", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s or None


def is_standalone_subbody_fragment(org: str | None, parent_body: str | None = None) -> bool:
    """Return True if `org` is a generic standalone sub-body fragment without a `parent_body` (WIT-R fix #1)."""
    if parent_body and normalize_join_value(parent_body):
        return False
    cleaned = normalize_join_value(org)
    if not cleaned:
        return False
    low = re.sub(r"^(?:the)\s+", "", cleaned.casefold()).strip(" .,;:-")
    if low in STANDALONE_SUBBODY_FRAGMENTS:
        return True
    if _UNQUALIFIED_SUBBODY_RE.fullmatch(low):
        return True
    return False


def infer_date_scope(
    claim: Mapping[str, Any],
    evidence_text: str,
    surrounding_line: str = "",
) -> str | None:
    """Determine `date_scope` ('entry_span' vs 'role_exact' vs None) for dated claims (WIT-R fix #3)."""
    if not (claim.get("start_year") or claim.get("end_year")):
        return None
    proposed = claim.get("date_scope")
    if proposed == "entry_span":
        return "entry_span"

    window = normalize_join_value(evidence_text) or ""
    if surrounding_line and len(surrounding_line) <= 320:
        line_norm = normalize_join_value(surrounding_line) or ""
        if window and window in line_norm:
            window = line_norm

    if _MULTI_ROLE_PROGRESSION_RE.search(window):
        return "entry_span"

    years_found = YEAR_RE.findall(window)
    has_single_span = len(years_found) <= 2

    if has_single_span and ";" in window:
        segments = [seg.strip() for seg in window.split(";") if seg.strip()]
        role_segments = [seg for seg in segments if _ROLE_TITLE_NOUN_RE.search(seg)]
        if len(role_segments) >= 2:
            segs_with_years = sum(1 for seg in role_segments if YEAR_RE.search(seg))
            if segs_with_years <= 1:
                return "entry_span"

    if has_single_span:
        matches = _ROLE_TITLE_NOUN_RE.findall(window)
        distinct_roles = {re.sub(r"\s+", " ", m.strip().casefold()) for m in matches}
        if len(distinct_roles) >= 3 and ("," in window or " and " in window.casefold()):
            return "entry_span"
        if len(distinct_roles) >= 2 and "," in window and re.search(
            r",\s*(?:and\s+)?(?:vice\s+|deputy\s+|senior\s+|assistant\s+|chief\s+|associate\s+)?"
            r"(?:chair(?:man|woman|person)?|director|president|counsel|partner|member|manager|officer|chief)",
            window,
            re.IGNORECASE,
        ):
            return "entry_span"

    return "role_exact"


def parse_amount_usd(raw: str | None) -> float | None:
    """Parse a verbatim USD dollar figure (`$1,250,000`, `$4.5 million`, `$250K`) to float; reject non-USD currencies."""
    if not raw:
        return None
    cleaned = normalize_join_value(raw)
    if not cleaned:
        return None
    if _NON_USD_CURRENCY_RE.search(cleaned):
        return None
    m = _USD_AMOUNT_RE.search(cleaned)
    if not m:
        return None
    try:
        base = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    unit = (m.group(2) or "").lower()
    mult = _USD_MULTIPLIERS.get(unit, 1.0)
    return round(base * mult, 2)


def parse_signature_date_iso(raw: str | None) -> str | None:
    """Parse a verbatim TTF signature date into ISO `YYYY-MM-DD` (handles `Feb. 14, 2025`, `May 25 , 2023`, `YYYY/MM/DD`)."""
    cleaned = normalize_join_value(raw)
    if not cleaned:
        return None
    # Normalize OCR space before comma ("May 25 , 2023" -> "May 25, 2023")
    cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
    # Strip ordinal suffixes ("June 2nd, 2025" -> "June 2, 2025")
    cleaned = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE).strip(" .")
    # Normalize abbreviated months with periods ("Feb. 14, 2025" -> "Feb 14, 2025", "Sept." -> "Sep")
    cleaned = _ABBREV_MONTH_RE.sub(lambda m: "Sep" if m.group(1).lower() == "sept" else m.group(1), cleaned)
    cleaned = re.sub(r"\bSept\b", "Sep", cleaned, flags=re.IGNORECASE)
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            if 1990 <= dt.year <= 2035:
                return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


@dataclass
class Located:
    start: int  # UTF-8 byte offsets, half-open
    end: int
    char_start: int
    char_end: int
    ocr_repaired: bool
    on_ocr_page: bool


@dataclass
class Doc:
    text: str
    page_offsets: list[int]  # UTF-8 byte offset of each page start
    ocr_pages: list[int]  # 1-based page numbers
    _norm: str = field(init=False, repr=False)
    _map: list[int] = field(init=False, repr=False)
    _byte_of: list[int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._norm, self._map = normalize_map(self.text)
        acc, pos = [], 0
        for ch in self.text:
            acc.append(pos)
            pos += len(ch.encode())
        acc.append(pos)
        self._byte_of = acc

    def byte(self, char_index: int) -> int:
        return self._byte_of[char_index]

    def page_of_byte(self, b: int) -> int:
        return bisect_right(self.page_offsets, b)  # 1-based

    def on_ocr(self, start_b: int, end_b: int) -> bool:
        ocr = set(self.ocr_pages)
        return any(p in ocr for p in range(self.page_of_byte(start_b), self.page_of_byte(max(start_b, end_b - 1)) + 1))

    def _span(self, ns: int, ne: int, repaired: bool) -> Located:
        cs, ce = self._map[ns], self._map[ne - 1] + 1
        bs, be = self.byte(cs), self.byte(ce)
        return Located(bs, be, cs, ce, repaired, self.on_ocr(bs, be))

    def locate(self, quote: str) -> tuple[Located | None, str | None]:
        q = norm(quote or "")
        if not q:
            return None, "empty_quote"
        if len(q) > MAX_QUOTE_CHARS:
            return None, "quote_too_long"
        first = self._norm.find(q)
        if first >= 0:
            return self._span(first, first + len(q), False), None
        if self.ocr_pages:
            hit = self._ocr_window(q)
            if hit is not None:
                return hit, None
        return None, "quote_not_in_text"

    def _ocr_window(self, q: str) -> Located | None:
        """Best same-token-count window on an OCR page that passes V7's OCR similarity thresholds."""
        toks = [(m.start(), m.end()) for m in re.finditer(r"\S+", self._norm)]
        n = len(q.split(" "))
        best: tuple[float, int, int] | None = None
        from difflib import SequenceMatcher

        for i in range(0, max(0, len(toks) - n + 1)):
            ns, ne = toks[i][0], toks[i + n - 1][1]
            cand = self._norm[ns:ne]
            if not _ocr_fuzzy_similar(q.casefold(), cand.casefold()):
                continue
            loc = self._span(ns, ne, True)
            if not loc.on_ocr_page:
                continue
            ratio = SequenceMatcher(None, q.casefold(), cand.casefold()).ratio()
            if best is None or ratio > best[0]:
                best = (ratio, ns, ne)
        return None if best is None else self._span(best[1], best[2], True)

    def sentence_around(self, loc: Located) -> str:
        """The raw text from the previous sentence end to the next one, around a located span."""
        t = self.text
        starts = [m.end() for m in SENTENCE_END_RE.finditer(t, 0, loc.char_start)]
        s = starts[-1] if starts else 0
        m = SENTENCE_END_RE.search(t, loc.char_end)
        e = m.end() if m else len(t)
        return t[s:e]

    def line_around(self, loc: Located) -> str:
        """The raw text line containing `loc`."""
        t = self.text
        s = t.rfind("\n", 0, loc.char_start)
        e = t.find("\n", loc.char_end)
        return t[0 if s < 0 else s + 1 : len(t) if e < 0 else e]


def degree_level(title: str | None) -> str | None:
    if not title:
        return None
    t = re.sub(r"[.’']", "", fold(title))
    t = re.sub(r"\s+", " ", t)
    for level, pat in DEGREE_LEVELS:
        if re.search(pat, t):
            return level
    return "other"


def fuzzy_contains(value: str, evidence: str) -> bool:
    """Inside an OCR-repaired span only: some same-length token window passes V7's OCR thresholds."""
    vt, et = value.split(), evidence.split()
    n = len(vt)
    return any(_ocr_fuzzy_similar(value, " ".join(et[i : i + n])) for i in range(0, max(0, len(et) - n + 1)))


def _abbreviated_end_year_in_evidence(
    start_year: str | None,
    end_year: str,
    evidence: str,
) -> bool:
    """Ground 4-digit `end_year` against abbreviated 2-digit CV spans like `2007-10` or `1994–97`."""
    sy = norm(str(start_year or ""))
    ey = norm(str(end_year))
    if not (YEAR_RE.fullmatch(sy) and YEAR_RE.fullmatch(ey)):
        return False
    if int(ey) < int(sy) or sy[:2] != ey[:2]:
        return False
    pat = re.compile(rf"(?<!\d){re.escape(sy)}\s*[-–—]\s*{re.escape(ey[-2:])}(?!\d)")
    return bool(pat.search(evidence))


VALUE_FIELDS = (
    "organization",
    "parent_body",
    "title",
    "field",
    "value",
    "start_year",
    "end_year",
    "year",
    "recipient_entity",
    "foreign_entity",
    "amount_raw",
    "fiscal_years",
)

PII_CHECK_CLAIM_FIELDS = (
    "evidence_quote",
    "organization",
    "parent_body",
    "title",
    "field",
    "value",
    "recipient_entity",
    "foreign_entity",
    "amount_raw",
    "fiscal_years",
)


def _primary_normalized_value(c: Mapping[str, Any]) -> str | None:
    """Compute primary clean join value (`normalized_value`), preserving `parent_body` for sub-body claims (P1-5)."""
    ctype = c.get("type")
    if ctype == "foreign_gov_payment":
        for f in ("foreign_entity", "organization", "value"):
            nv = normalize_join_value(c.get(f))
            if nv:
                return nv
    if ctype == "orcid":
        return normalize_join_value(c.get("value"))

    norm_org = normalize_join_value(c.get("organization"))
    norm_parent = normalize_join_value(c.get("parent_body"))
    if norm_org:
        if norm_parent and norm_parent.casefold() not in norm_org.casefold():
            return f"{norm_parent} — {norm_org}"
        return norm_org

    for f in ("value", "title", "field"):
        nv = normalize_join_value(c.get(f))
        if nv:
            return nv
    return None


def verify_payload(payload: dict[str, Any], doc: Doc, *, kind: str) -> dict[str, Any]:
    """Return grounded subjects, optional TTF signature_date, and per-claim verdicts with PII gate."""
    doc_type = payload.get("document_type")
    subjects = []
    pii_leaks_detected = 0
    for i, s in enumerate(payload.get("subjects") or []):
        name_q = s.get("name_quote", "")
        if pii.scan_pii(name_q):
            pii_leaks_detected += 1
            subjects.append({"index": i, "quote": name_q, "loc": None, "error": "pii_leak_detected"})
            continue
        loc, err = doc.locate(name_q)
        subjects.append({"index": i, "quote": name_q, "loc": loc, "error": err})

    # Verify optional TTF signature_date (as_of)
    sig_raw = payload.get("signature_date")
    sig_info: dict[str, Any] = {"quote": None, "iso": None, "loc": None, "grounded": False, "error": None}
    if isinstance(sig_raw, str) and sig_raw.strip():
        if kind != "ttf" or doc_type == "other":
            sig_info = {"quote": sig_raw, "iso": None, "loc": None, "grounded": False, "error": "signature_date_on_bio"}
        elif pii.scan_pii(sig_raw):
            pii_leaks_detected += 1
            sig_info = {"quote": sig_raw, "iso": None, "loc": None, "grounded": False, "error": "pii_leak_detected"}
        else:
            sloc, serr = doc.locate(sig_raw)
            iso = parse_signature_date_iso(sig_raw) if sloc is not None else None
            sig_info = {
                "quote": sig_raw,
                "iso": iso,
                "loc": sloc,
                "grounded": sloc is not None,
                "error": serr,
            }

    claims = []
    for j, c in enumerate(payload.get("claims") or []):
        res = _verify_claim(j, c, doc, subjects, kind, document_type=doc_type)
        if "pii_leak_detected" in res["reasons"]:
            pii_leaks_detected += 1
        claims.append(res)

    return {
        "document_type": doc_type,
        "signature_date": sig_info,
        "subjects": subjects,
        "claims": claims,
        "pii_leaks_detected": pii_leaks_detected,
    }


def _verify_claim(
    j: int,
    c: dict[str, Any],
    doc: Doc,
    subjects: list[dict],
    kind: str,
    *,
    document_type: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"index": j, "claim": c, "reasons": []}
    ctype = c.get("type")

    # P1-2: Never emit verified claims from misfiled non-bio/non-disclosure documents (`document_type == "other"`).
    if document_type == "other":
        out["reasons"].append("document_type_other")

    if ctype not in CLAIM_TYPES:
        out["reasons"].append("unknown_type")
    if ctype in TTF_ONLY:
        if kind != "ttf":
            out["reasons"].append("ttf_only_type_on_biography")
        elif document_type is not None and document_type != "disclosure_form":
            out["reasons"].append("ttf_only_type_non_disclosure_doc")

    si = c.get("subject_index")
    if not isinstance(si, int) or not (0 <= si < len(subjects)) or subjects[si]["loc"] is None:
        out["reasons"].append("subject_not_grounded")

    raw_date_scope = c.get("date_scope")
    if raw_date_scope is not None and raw_date_scope not in DATE_SCOPES:
        out["reasons"].append("invalid_date_scope")
    raw_grant_type = c.get("grant_or_contract_type")
    if raw_grant_type is not None and raw_grant_type not in GRANT_CONTRACT_TYPES:
        out["reasons"].append("invalid_grant_or_contract_type")

    loc, err = doc.locate(c.get("evidence_quote", ""))
    out["loc"] = loc
    verbatim_text = ""
    if loc is None:
        out["reasons"].append(f"evidence_{err}")
    else:
        verbatim_text = doc.text[loc.char_start : loc.char_end]
        evidence = fold(verbatim_text)
        for f in VALUE_FIELDS:
            v = c.get(f)
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            if f.endswith("year"):
                ny = norm(str(v))
                if not YEAR_RE.fullmatch(ny):
                    out["reasons"].append(f"{f}_not_a_year")
                    continue
                if not (1900 <= int(ny) <= 2035):
                    out["reasons"].append(f"{f}_out_of_range")
                    continue
            fv = fold(str(v))
            if fv in evidence:
                continue
            # P1-7: Support abbreviated 2-digit end years (`2007-10`, `1994-97`)
            if f == "end_year" and _abbreviated_end_year_in_evidence(c.get("start_year"), str(v), evidence):
                continue
            if loc.ocr_repaired and fuzzy_contains(fv, evidence):
                continue
            out["reasons"].append(f"{f}_not_in_evidence")

        sy_norm = norm(str(c.get("start_year") or ""))
        ey_norm = norm(str(c.get("end_year") or ""))
        yr_norm = norm(str(c.get("year") or ""))
        eff_sy = int(sy_norm) if YEAR_RE.fullmatch(sy_norm) else None
        eff_ey = int(ey_norm) if YEAR_RE.fullmatch(ey_norm) else None
        eff_yr = int(yr_norm) if YEAR_RE.fullmatch(yr_norm) else None
        if ctype == "education" and eff_ey is None and eff_yr is not None:
            eff_ey = eff_yr
        elif ctype == "bar_admission" and eff_sy is None and eff_yr is not None:
            eff_sy = eff_yr
        if eff_sy is not None and eff_ey is not None and eff_ey < eff_sy:
            out["reasons"].append("end_year_before_start_year")

        if ctype == "federal_grant_contract":
            has_value = any(c.get(f) for f in ("organization", "value", "amount_raw"))
        elif ctype == "foreign_gov_payment":
            has_value = any(c.get(f) for f in ("foreign_entity", "organization", "value", "amount_raw"))
        else:
            has_value = any(c.get(f) for f in ("organization", "title", "value"))
        if not has_value:
            out["reasons"].append("no_value")

        # P1-7: Reject explicit negative placeholder values AND `$0`-only Rule XI disclosures
        if ctype in TTF_ONLY:
            key_fields = (
                ("foreign_entity", "organization", "value", "amount_raw")
                if ctype == "foreign_gov_payment"
                else ("organization", "value", "recipient_entity", "amount_raw")
            )
            non_empty_vals = [normalize_join_value(c.get(f)) for f in key_fields if c.get(f)]
            non_empty_vals = [v for v in non_empty_vals if v]
            if non_empty_vals and all(_NEGATIVE_PLACEHOLDER_RE.fullmatch(v) for v in non_empty_vals):
                out["reasons"].append("negative_placeholder_value")
            elif ctype in ("federal_grant_contract", "foreign_gov_payment") and c.get("amount_raw"):
                amt_check = parse_amount_usd(c.get("amount_raw"))
                if amt_check is not None and amt_check <= 0.0:
                    out["reasons"].append("negative_placeholder_value")

        # WIT-R Fix (a): Reject standalone generic sub-body fragments lacking a grounded `parent_body`
        if ctype in ("employment", "fiduciary", "represented_entity") and c.get("organization"):
            if is_standalone_subbody_fragment(c.get("organization"), c.get("parent_body")):
                out["reasons"].append("organization_subbody_fragment")
            elif c.get("parent_body") and is_standalone_subbody_fragment(c.get("parent_body"), None):
                out["reasons"].append("parent_body_subbody_fragment")

        if ctype == "employment" and c.get("current") is not True:
            sentence = doc.sentence_around(loc)
            if not (EMPLOYMENT_CUE_RE.search(sentence) or YEAR_RE.search(sentence)):
                out["reasons"].append("past_role_without_cue_or_year")

    norm_org = normalize_join_value(c.get("organization"))
    norm_parent = normalize_join_value(c.get("parent_body"))
    norm_title = normalize_join_value(c.get("title"))
    norm_field = normalize_join_value(c.get("field"))
    norm_val = _primary_normalized_value(c)

    surrounding = doc.line_around(loc) if loc is not None else ""
    resolved_date_scope = infer_date_scope(c, verbatim_text or str(c.get("evidence_quote") or ""), surrounding)

    amount_usd = parse_amount_usd(c.get("amount_raw")) if ctype in ("federal_grant_contract", "foreign_gov_payment") else None

    # Layer 3 Deterministic PII Gate on every emitted string of this claim
    pii_hits: list[dict[str, Any]] = []
    check_pairs = [(f, c.get(f)) for f in PII_CHECK_CLAIM_FIELDS] + [
        ("verbatim", verbatim_text),
        ("normalized_value", norm_val),
        ("normalized_organization", norm_org),
        ("normalized_title", norm_title),
        ("normalized_field", norm_field),
        ("normalized_parent_body", norm_parent),
    ]
    for fname, fval in check_pairs:
        if isinstance(fval, str) and fval:
            for h in pii.scan_pii(fval):
                pii_hits.append({"field": fname, "kind": h.kind, "start": h.start, "end": h.end})
    if pii_hits:
        out["reasons"].append("pii_leak_detected")

    out["degree_level"] = degree_level(c.get("title")) if ctype == "education" else None
    out["normalized_value"] = norm_val
    out["normalized_organization"] = norm_org
    out["normalized_parent_body"] = norm_parent
    out["normalized_title"] = norm_title
    out["normalized_field"] = norm_field
    out["date_scope"] = resolved_date_scope
    out["amount_usd"] = amount_usd
    out["pii_findings"] = pii_hits
    out["verified"] = not out["reasons"]
    return out

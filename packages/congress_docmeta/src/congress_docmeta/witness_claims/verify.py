"""C2 verifier: decide which proposed quotes are in the text, and where, in UTF-8 bytes.

A quote is grounded when it occurs in the text after NFKC and whitespace collapse (casefold is not applied:
the quote must be the text). Only on OCR pages may it instead match an OCR-damaged window under V7's
`_ocr_fuzzy_similar` thresholds; such claims are flagged `ocr_repaired`. Every claim value must then occur
inside its evidence (casefolded, same normalization) -- "point to the words". A past role also needs an
employment cue or a year in the same sentence. Offsets are recomputed here; the model supplies none.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any

from congress_docmeta.v7.models import _ocr_fuzzy_similar

from .schema import CLAIM_TYPES, TTF_ONLY

VERIFIER_VERSION = "witness-claims-verifier@1"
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
            if self._norm.find(q, first + 1) >= 0:
                # Repeated text: the first occurrence is the span; identical bytes either way.
                pass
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
    return any(_ocr_fuzzy_similar(value, " ".join(et[i:i + n])) for i in range(0, max(0, len(et) - n + 1)))


VALUE_FIELDS = ("organization", "title", "field", "value", "start_year", "end_year", "year")


def verify_payload(payload: dict[str, Any], doc: Doc, *, kind: str) -> dict[str, Any]:
    """Return grounded subjects and per-claim verdicts. Nothing here reads metadata about the witness."""
    subjects = []
    for i, s in enumerate(payload.get("subjects") or []):
        loc, err = doc.locate(s.get("name_quote", ""))
        subjects.append({"index": i, "quote": s.get("name_quote"), "loc": loc, "error": err})
    claims = []
    for j, c in enumerate(payload.get("claims") or []):
        claims.append(_verify_claim(j, c, doc, subjects, kind))
    return {"document_type": payload.get("document_type"), "subjects": subjects, "claims": claims}


def _verify_claim(j: int, c: dict[str, Any], doc: Doc, subjects: list[dict], kind: str) -> dict[str, Any]:
    out: dict[str, Any] = {"index": j, "claim": c, "reasons": []}
    ctype = c.get("type")
    if ctype not in CLAIM_TYPES:
        out["reasons"].append("unknown_type")
    if ctype in TTF_ONLY and kind != "ttf":
        out["reasons"].append("ttf_only_type_on_biography")
    si = c.get("subject_index")
    if not isinstance(si, int) or not (0 <= si < len(subjects)) or subjects[si]["loc"] is None:
        out["reasons"].append("subject_not_grounded")
    loc, err = doc.locate(c.get("evidence_quote", ""))
    out["loc"] = loc
    if loc is None:
        out["reasons"].append(f"evidence_{err}")
    else:
        evidence = fold(doc.text[loc.char_start:loc.char_end])
        for f in VALUE_FIELDS:
            v = c.get(f)
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            if f.endswith("year") and not YEAR_RE.fullmatch(norm(str(v))):
                out["reasons"].append(f"{f}_not_a_year")
                continue
            if fold(str(v)) not in evidence and not (loc.ocr_repaired and fuzzy_contains(fold(str(v)), evidence)):
                out["reasons"].append(f"{f}_not_in_evidence")
        has_value = any(c.get(f) for f in ("organization", "title", "value"))
        if not has_value:
            out["reasons"].append("no_value")
        if ctype == "employment" and c.get("current") is not True:
            sentence = doc.sentence_around(loc)
            if not (EMPLOYMENT_CUE_RE.search(sentence) or YEAR_RE.search(sentence)):
                out["reasons"].append("past_role_without_cue_or_year")
    out["degree_level"] = degree_level(c.get("title")) if ctype == "education" else None
    out["verified"] = not out["reasons"]
    return out

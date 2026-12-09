"""Deterministic UTF-8-as-Latin1 / UTF-8-as-CP1252 mojibake repair for CT titles and descriptions."""
from __future__ import annotations

import re

_CP1252_CONT = (
    r"[\u0080-\u00bf\u20ac\u201a\u0192\u201e\u2026\u2020\u2021\u02c6\u2030"
    r"\u0160\u2039\u0152\u017d\u2018\u2019\u201c\u201d\u2022\u2013\u2014"
    r"\u02dc\u2122\u0161\u203a\u0153\u017e\u0178]"
)
_LATIN1_MOJI_RE = re.compile(r"[\u00c2-\u00f4][\u0080-\u00bf]{1,3}")
_CP1252_MOJI_RE = re.compile(
    rf"(?:[\u00e0-\u00ef]{_CP1252_CONT}{{2}}|[\u00f0-\u00f4]{_CP1252_CONT}{{3}}|[\u00c2-\u00df]{_CP1252_CONT})"
)
_STRAY_NBSP_MOJI_RE = re.compile(r"Â(?=[ \u00a0\u2013\u2014.,;:!?)\]])")
_MOJI_FAST_RE = re.compile(
    r"[\u0080-\u009f]|â€|Â[\u00a0 \u2013\u2014.,;:!?§©®°±·]|Ã[\u0080-\u00bf\u2018-\u2026\u0152-\u017e]|ï»¿"
)


def repair_utf8_mojibake(value: str | None) -> str | None:
    """Repair UTF-8 bytes mis-decoded as Latin-1 or Windows-1252 without altering valid UTF-8.

    Examples:
        - ``'Public Law 111â\\x80\\x93148'`` -> ``'Public Law 111–148'``
        - ``'Officeâ€™s report'`` -> ``'Office’s report'``
        - ``'Washington, D.C.Â â\\x80\\x93'`` -> ``'Washington, D.C. –'``
    """
    if value is None:
        return None
    if not value or not _MOJI_FAST_RE.search(value):
        return value
    orig = value

    def _fix_latin1(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            return raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return raw

    def _fix_cp1252(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            return raw.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return raw

    fixed = _LATIN1_MOJI_RE.sub(_fix_latin1, orig)
    fixed = _CP1252_MOJI_RE.sub(_fix_cp1252, fixed)
    fixed = _STRAY_NBSP_MOJI_RE.sub("", fixed)
    if "\ufeff" in fixed and "\ufeff" not in orig:
        fixed = fixed.replace("\ufeff", "")
    return fixed


__all__ = ["repair_utf8_mojibake"]

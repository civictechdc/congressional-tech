"""Bounded page-windowing / packet slicing for >=10-page bundled witness PDFs.

Bundled committee hearing PDFs (10–998 pages) frequently package a witness's written testimony,
exhibits, biography/CV, and Truth-in-Testimony disclosure form inside one file. Feeding 100 pages
of testimony wastes tokens and risks extracting roles of third parties mentioned in the testimony;
blindly truncating to the first N characters drops bios/TTFs appended at the back of the packet.

`slice_packet()` scores each page deterministically for biography and Rule XI disclosure cues,
isolates a bounded contiguous window (up to `max_pages` pages and `max_chars` characters), and
recomputes exact UTF-8 `page_offsets` and remapped 1-based `ocr_pages` so downstream byte-span
verification and OCR-page flags remain 100% faithful.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

DEFAULT_PACKET_PAGE_THRESHOLD = 10
DEFAULT_MAX_WINDOW_PAGES = 6
DEFAULT_MAX_WINDOW_CHARS = 24_000

_TTF_STRONG_RE = re.compile(
    r"\b(?:truth\s+in\s+testimony|rule\s+xi|clause\s+2\s*\(\s*g\s*\)\s*\(\s*5\s*\)|"
    r"federal\s+grants\s+or\s+contracts|originating\s+with\s+a\s+foreign\s+government|"
    r"appearing\s+in\s+a\s+non-?governmental\s+capacity|witness\s+disclosure\s+form|"
    r"fiduciary\s*[—\-–]\s*including)\b",
    re.IGNORECASE,
)
_TTF_MEDIUM_RE = re.compile(
    r"\b(?:witness\s+name\s*:|position\s*/\s*title\s*:|witness\s+type\s*:|"
    r"are\s+you\s+representing\s+yourself|entity\s*/\s*entities\s+representing|"
    r"foreign\s+payments|false\s+statements\s+act|18\s+u\.?s\.?c\.?\s*§?\s*1001)\b",
    re.IGNORECASE,
)

_BIO_STRONG_RE = re.compile(
    r"\b(?:curriculum\s+vitae|biographical\s+(?:sketch|statement|summary|information)|"
    r"witness\s+biography|biography\s+of\b|professional\s+biography|short\s+biography|"
    r"employment\s+history|professional\s+experience|work\s+experience|career\s+highlights)\b",
    re.IGNORECASE,
)
_BIO_MEDIUM_RE = re.compile(
    r"\b(?:biography|education|degrees?\s*:|b\.?a\.?|b\.?s\.?|m\.?a\.?|m\.?s\.?|m\.?b\.?a\.?|"
    r"m\.?p\.?p\.?|j\.?d\.?|ph\.?d\.?|m\.?d\.?|served\s+as|previously\s+served|"
    r"board\s+of\s+(?:directors|trustees)|joined\s+the|began\s+(?:his|her|their)\s+career)\b",
    re.IGNORECASE,
)

_TESTIMONY_PENALTY_RE = re.compile(
    r"\b(?:mr\.?\s+chairman|madam\s+chair|ranking\s+member|thank\s+you\s+for\s+the\s+opportunity\s+to\s+testify|"
    r"members\s+of\s+the\s+(?:sub)?committee|good\s+(?:morning|afternoon)\s*,?\s*(?:chairman|chairwoman|chair)|"
    r"written\s+testimony\s+of|statement\s+for\s+the\s+record)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PacketWindow:
    """Bounded page slice of a document with exact recomputed UTF-8 byte offsets."""

    text: str
    page_offsets: list[int]
    ocr_pages: list[int]  # 1-based indices within the sliced window
    selected_original_pages: list[int]  # 1-based indices from the original PDF
    total_pages: int
    windowed: bool
    window_reason: str  # under_threshold | genre_scored | head_tail_fallback
    truncated_chars: bool


def split_pages(text: str, page_offsets: Sequence[int]) -> list[str]:
    """Slice `text` into per-page strings using UTF-8 byte `page_offsets`."""
    raw = text.encode("utf-8")
    if not page_offsets:
        return [text] if text else []
    pages: list[str] = []
    for i, start_b in enumerate(page_offsets):
        end_b = page_offsets[i + 1] if i + 1 < len(page_offsets) else len(raw)
        pages.append(raw[start_b:end_b].decode("utf-8", errors="replace"))
    return pages


def score_page_for_kind(page_text: str, kind: str) -> float:
    """Deterministic relevance score for one page targeting `kind` ('bio' or 'ttf')."""
    if not page_text or not page_text.strip():
        return -1.0
    ttf_strong = len(_TTF_STRONG_RE.findall(page_text))
    ttf_med = len(_TTF_MEDIUM_RE.findall(page_text))
    bio_strong = len(_BIO_STRONG_RE.findall(page_text))
    bio_med = len(_BIO_MEDIUM_RE.findall(page_text))
    testimony_hits = len(_TESTIMONY_PENALTY_RE.findall(page_text))

    if kind == "ttf":
        score = 5.0 * ttf_strong + 2.0 * ttf_med + 0.3 * bio_strong
        if ttf_strong == 0 and ttf_med == 0:
            score -= 1.5 * testimony_hits
        return score

    # kind == "bio"
    score = 5.0 * bio_strong + 1.2 * min(bio_med, 8) + 0.5 * ttf_strong
    if bio_strong == 0 and bio_med < 2:
        score -= 1.5 * testimony_hits
    return score


def _expand_best_window(
    scores: Sequence[float],
    *,
    max_pages: int,
) -> tuple[list[int], str]:
    """Pick up to `max_pages` 0-based page indices around the strongest genre-scored cluster(s)."""
    n = len(scores)
    positive = [i for i, sc in enumerate(scores) if sc >= 2.0]
    if not positive:
        # Head + tail fallback: witness bios/TTFs in packets sit at the front cover or back appendix.
        head_n = min(4, n)
        tail_n = min(max(0, max_pages - head_n), max(0, n - head_n))
        picked = list(range(head_n)) + list(range(n - tail_n, n))
        return sorted(set(picked))[:max_pages], "head_tail_fallback"

    # Anchor on the highest-scoring page, then greedily include high-scoring pages and
    # immediate ±1 continuation pages (to keep multi-page forms/CVs intact).
    ranked = sorted(positive, key=lambda i: (-scores[i], i))
    selected: set[int] = set()
    for anchor in ranked:
        if len(selected) >= max_pages:
            break
        selected.add(anchor)
        # Include immediate next page if it is a likely continuation (score > 0 or blank-ish form page 2)
        if anchor + 1 < n and len(selected) < max_pages and scores[anchor + 1] > 0.0:
            selected.add(anchor + 1)
        if anchor + 2 < n and len(selected) < max_pages and scores[anchor + 2] >= 2.0:
            selected.add(anchor + 2)
        if anchor - 1 >= 0 and len(selected) < max_pages and scores[anchor - 1] >= 1.5:
            selected.add(anchor - 1)

    return sorted(selected)[:max_pages], "genre_scored"


def slice_packet(
    text: str,
    page_offsets: Sequence[int],
    ocr_pages: Sequence[int],
    *,
    kind: str,
    threshold_pages: int = DEFAULT_PACKET_PAGE_THRESHOLD,
    max_pages: int = DEFAULT_MAX_WINDOW_PAGES,
    max_chars: int = DEFAULT_MAX_WINDOW_CHARS,
) -> PacketWindow:
    """Return a bounded page slice when `len(page_offsets) >= threshold_pages`, else full doc."""
    pages = split_pages(text, page_offsets)
    total = len(pages)
    if total < threshold_pages:
        return PacketWindow(
            text=text,
            page_offsets=list(page_offsets) if page_offsets else ([0] if text else []),
            ocr_pages=sorted(set(ocr_pages)),
            selected_original_pages=list(range(1, total + 1)),
            total_pages=total,
            windowed=False,
            window_reason="under_threshold",
            truncated_chars=False,
        )

    scores = [score_page_for_kind(p, kind) for p in pages]
    picked_0, reason = _expand_best_window(scores, max_pages=max_pages)
    ocr_set = set(ocr_pages)

    # P2 fix: allocate `max_chars` budget in descending page-score order so a verbose low-scoring
    # early page can never truncate a higher-scoring bio/TTF page, then emit in ascending page order.
    budget_left = max_chars
    allocated: dict[int, str] = {}
    truncated_chars = False
    for orig_idx in sorted(picked_0, key=lambda i: (-scores[i], i)):
        chunk = pages[orig_idx]
        if budget_left <= 0:
            truncated_chars = True
            continue
        if len(chunk) > budget_left:
            allocated[orig_idx] = chunk[:budget_left]
            budget_left = 0
            truncated_chars = True
        else:
            allocated[orig_idx] = chunk
            budget_left -= len(chunk)

    out_chunks: list[str] = []
    out_offsets: list[int] = []
    out_ocr: list[int] = []
    selected_1: list[int] = []
    byte_pos = 0

    for orig_idx in sorted(allocated):
        chunk = allocated[orig_idx]
        new_page_1 = len(selected_1) + 1
        out_offsets.append(byte_pos)
        out_chunks.append(chunk)
        byte_pos += len(chunk.encode("utf-8"))
        selected_1.append(orig_idx + 1)
        if (orig_idx + 1) in ocr_set:
            out_ocr.append(new_page_1)

    return PacketWindow(
        text="".join(out_chunks),
        page_offsets=out_offsets,
        ocr_pages=out_ocr,
        selected_original_pages=selected_1,
        total_pages=total,
        windowed=True,
        window_reason=reason,
        truncated_chars=truncated_chars,
    )

"""Source-local measure evidence for selected congressional archive records."""

from datetime import date, datetime
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

import pyarrow.parquet as pq
from house_naming.values import date_to_congress_constitutional
from spicy_docs_citations.keys import congressional_report_key
from spicy_docs_citations.bill_context import BillTitleIndex, bill_spans

VERSION = "archive-bill-evidence-v4"
_FLOOR_PATH = re.compile(r"/billsthisweek/(\d{8})/\1\.xml", re.I)
_REPORT = re.compile(r"\bH\.\s*Rept\.\s*(\d{1,3})[-–]\d+\b", re.I)
_FLOOR_ACTION = re.compile(
    r"\b(?:to accompany|the text of|consideration of the (?:bill|resolution)\s*\(?)\s*$",
    re.I,
)
_BILL_PACKAGE = re.compile(
    r"BILLS-(\d+)(hconres|sconres|hjres|sjres|hres|sres|hr|s)(\d+)[a-z]+", re.I
)
_BILL_URL = re.compile(
    r"/bill/([1-9]\d*)(?:st|nd|rd|th)-congress/([a-z-]+)/(\d+)(?:/[^?#]*)?/?"
)
MEASURE_TYPES = {
    "house-bill": "hr",
    "senate-bill": "s",
    "house-resolution": "hres",
    "senate-resolution": "sres",
    "house-joint-resolution": "hjres",
    "senate-joint-resolution": "sjres",
    "house-concurrent-resolution": "hconres",
    "senate-concurrent-resolution": "sconres",
}


def load_titles(path: Path | str | None):
    if path is None:
        return BillTitleIndex.from_rows(())
    file = pq.ParquetFile(path)
    columns = [
        c for c in ("bill_id", "title", "short_title") if c in file.schema_arrow.names
    ]
    if "bill_id" not in columns or len(columns) < 2:
        raise ValueError(
            "Bill title evidence requires bill_id and a published bill title"
        )
    rows = (
        row for batch in file.iter_batches(columns=columns) for row in batch.to_pylist()
    )
    return BillTitleIndex.from_rows(
        (r["bill_id"], r[name]) for r in rows for name in columns if name != "bill_id"
    )


def _parse_http_url(url):
    try:
        parsed = urlsplit(url or "")
        if (
            parsed.scheme in {"https", "http"}
            and parsed.hostname
            and not (parsed.username or parsed.password)
        ):
            return parsed
    except ValueError:
        return None


def linked_id(url):
    link = _parse_http_url(url)
    if link is None or link.hostname not in {"www.congress.gov", "congress.gov"}:
        return None
    match = _BILL_URL.fullmatch(link.path)
    if match and match[2] in MEASURE_TYPES:
        return f"{match[1]}-{MEASURE_TYPES[match[2]]}-{match[3]}"


def floor_schedule_congress(text, url, day):
    loc = _parse_http_url(url)
    if (
        loc is None
        or loc.scheme != "https"
        or loc.hostname != "docs.house.gov"
        or loc.path.casefold() != "/floor/download.aspx"
        or day is None
    ):
        return None
    source_path = parse_qs(loc.query).get("file", [])
    m = _FLOOR_PATH.fullmatch(source_path[0]) if len(source_path) == 1 else None
    if not m or day.strftime("%Y%m%d") != m[1]:
        return None
    congress = date_to_congress_constitutional(day)
    if set(_REPORT.findall(text)) == {str(congress)}:
        return congress


def _scheduled_spans(text, congress, spans):
    # The publisher prints each scheduled designation on its own line.
    # Only a subordinate drafting reference to a listed measure shares this proof.
    direct = {}
    measures = set()
    for start, end, kind, number in spans:
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        if (
            not text[line_start:start].strip()
            and not text[end : line_end if line_end >= 0 else None].strip()
        ):
            direct[start, end] = f"{congress}-{kind}-{number}"
            measures.add((kind, number))
    for start, end, kind, number in spans:
        if (kind, number) in measures and _FLOOR_ACTION.search(
            text[max(0, start - 50) : start]
        ):
            direct[start, end] = f"{congress}-{kind}-{number}"
    for start, end, kind, number in spans:
        prefix = text[max(0, start - 150) : start]
        if _FLOOR_AMENDMENT.search(prefix) or re.search(
            r"H\.\s*Rept\.\s*"
            + str(congress)
            + r"[-–]\d+\s*[–—-]\s*Report to accompany\s+$",
            prefix,
            re.I,
        ):
            direct[start, end] = f"{congress}-{kind}-{number}"
    return direct


def _hearing_spans(text, title, congress, spans):
    # A hearing can discuss older bills with the same number. Require subject
    # words from the corresponding official hearing-title entry at this mention.
    title_spans = list(bill_spans(title))
    subjects = {}
    for i, (start, end, kind, number) in enumerate(title_spans):
        following = title[
            end : title_spans[i + 1][0] if i + 1 < len(title_spans) else len(title)
        ]
        words = re.findall(r"[a-z0-9]+", following.casefold().split(";", 1)[0])
        phrases = {
            tuple(words[j : j + 3])
            for j in range(len(words) - 2)
            if all(
                len(w) > 2
                and w.isalpha()
                and w not in {"the", "and", "for", "act", "with", "from", "bill"}
                for w in words[j : j + 3]
            )
        }
        if len(words) >= 4:
            subjects[kind, number] = (" ".join(words), phrases)
    proofs = {}
    for i, (start, end, kind, number) in enumerate(spans):
        subject = subjects.get((kind, number))
        if not subject:
            continue
        next_start = spans[i + 1][0] if i + 1 < len(spans) else len(text)
        nearby = text[end : min(end + 260, next_start)].split("\n\n", 1)[0]
        official_title, phrases = subject
        # The adjacent title can follow a sponsor credit on the hearing page.
        introduction = re.sub(
            r'^\s*(?:\((?:Rep|Sen)\.\s+[^()\n]{1,80}\))?[\s,:"“]*(?:the\s+)?',
            "",
            nearby,
            flags=re.I,
        )
        title_words = " ".join(re.findall(r"[a-z0-9]+", introduction.casefold()))
        named = (title_words + " ").startswith(official_title + " ")
        prospective = re.match(r"\s*,?\s*(?:which\s+)?(?:would|will)\b", nearby, re.I)
        clause = re.split(r"[.!?;]\s", nearby, maxsplit=1)[0]
        clause_words = re.findall(r"[a-z]+", clause.casefold())
        describes = prospective and any(
            tuple(clause_words[j : j + 3]) in phrases
            for j in range(len(clause_words) - 2)
        )
        if named or describes:
            proofs[start, end] = f"{congress}-{kind}-{number}"
    return proofs


_REPORT_PACKAGE = re.compile(r"CRPT-(\d{1,3})([hs])rpt([1-9]\d{0,4})", re.I)
_PRINTED_CONGRESS = re.compile(r"\b(\d{1,3})(?:st|nd|rd|th)\s+Congress\b", re.I)
_CONSIDER = re.compile(
    r"\b(?:consideration\s+of|consider\s+in\s+the\s+House)\s+the\s+"
    r"(?:bill|(?:concurrent\s+)?resolu(?:-\s*)?tion)\s*\(\s*$",
    re.I,
)
_SUBJECT = re.compile(r"(?:\[\s*To\s+accompany\s+|\nON\s*\n\s*)$", re.I)
_CURRENT_ACTION = re.compile(
    r"\b(?:having\s+had\s+under\s+consideration|consideration\s+of|amend\s+the\s+rule\s+to|"
    r"was\s+referred\s+the\s+bill\s*\(?)\s*$",
    re.I,
)
_PRESENT = re.compile(
    r"^\s*(?:would|will|contains?\s+no\s+unfunded\s+mandates|,\s*[\w’' -]{1,75},\s*"
    r"(?:directs?|requires?|authorizes?|amends?))\b",
    re.I,
)
_DATED_ACTION = re.compile(
    r"^\s*,?\s*(?:was\s+introduced\s+on|agreed\s+to)\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\b",
    re.I,
)
_REPORT_LABEL = re.compile(
    r"\[\s*(Report No\.\s*(\d{1,3})[-–]([1-9]\d{0,4}))\s*\]", re.I
)
_FLOOR_AMENDMENT = re.compile(
    r"(?:^|\n)(?:Senate|House) Amendment to (?:(?:Senate|House) Amendment to )?$", re.I
)


def _printed_package(text, package, congress, url):
    loc = _parse_http_url(url)
    if (
        not loc
        or loc.hostname not in {"www.govinfo.gov", "www.congress.gov"}
        or not package
        or not congress
    ):
        return None
    if not re.search(
        r"(?:^|/)" + re.escape(package) + r"\.(?:pdf|xml|html?)$", loc.path, re.I
    ):
        return None
    report = _REPORT_PACKAGE.fullmatch(package)
    bill = _BILL_PACKAGE.fullmatch(package)
    if not (report or bill) or int((report or bill)[1]) != congress:
        return None
    cover = text[:1700]
    if {int(n) for n in _PRINTED_CONGRESS.findall(cover)} != {congress}:
        return None
    if report and not re.search(rf"\b{congress}[-–]{report[3]}\b", cover):
        return None
    return report or bill


def _package_bills(text, congress, spans):
    proofs = {}
    subjects = set()
    for start, end, kind, number in spans:
        if start >= 2500:
            break
        prefix = text[max(0, start - 130) : start]
        if _CONSIDER.search(prefix) or _SUBJECT.search(prefix):
            subjects.add((kind, number))
            proofs[start, end] = f"{congress}-{kind}-{number}"
    for start, end, kind, number in spans:
        following = text[end : end + 130]
        target = None
        if action := _DATED_ACTION.match(following):
            try:
                day = datetime.strptime(" ".join(action[1].split()), "%B %d, %Y").date()
            except ValueError:
                continue
            if not (day.year % 2 and day.month == 1 and day.day == 3):
                target = date_to_congress_constitutional(day)
        elif (kind, number) in subjects:
            prefix = text[max(0, start - 130) : start]
            if (
                _CURRENT_ACTION.search(prefix)
                or _CONSIDER.search(prefix)
                or _PRESENT.match(following)
            ):
                target = congress
        if target is not None:
            proofs[start, end] = f"{target}-{kind}-{number}"
    return proofs


def body_report_occurrences(text, package, congress, url):
    identity = _printed_package(text, package, congress, url)
    if not identity or identity.re != _BILL_PACKAGE:
        return ()
    # A reported print's opening cover identifies its own chamber and report.
    # Admit the bracketed cover label only, with the printed Congress and RH/RS agreeing.
    chamber = identity[2][0].lower()
    if not package.lower().endswith("r" + chamber):
        return ()
    return tuple(
        dict(
            cited_reference="committee_report:"
            + congressional_report_key(congress, chamber + "rpt", m[3]),
            source_field="body",
            span_start=m.start(1),
            span_end=m.end(1),
            matched_text=m[1],
        )
        for m in _REPORT_LABEL.finditer(text, 0, min(len(text), 1700))
        if int(m[2]) == congress
    )


_STATEMENT_START = re.compile(r"(?im)^\s*Prepared Statement of Hon\. [^\n]+\n")
_WITNESS_END = re.compile(r"(?m)^\s*(?:Prepared Statement of|(?:Mr|Ms|Mrs|Dr)\. [A-Z][\w'-]{1,35}\.|Chair(?:man|woman) [A-Z][\w'-]+\.)")
_INTRODUCED = re.compile(r"\bon\s+([A-Z][a-z]+\s+\d{1,2},\s*\d{4}),?\s+I\s+introduced\s+$")
_SUPPORT = re.compile(r"\b(?:testify(?:ing)?\s+today\s+)?in\s+support\s+of\s+including\s+$", re.I)


def _prepared_statement_bills(text, spans, congress, day):
    proofs = {}
    for header in _STATEMENT_START.finditer(text):
        start = header.end()
        end = min(start + 12000, len(text))
        if boundary := _WITNESS_END.search(text, start, end):
            end = boundary.start()
        named = {}
        supported = []
        for a, b, kind, number in spans:
            if not start <= a < end:
                continue
            before = text[max(start,a-120):a]
            if match := _INTRODUCED.search(before):
                try:
                    introduced = datetime.strptime(" ".join(match[1].split()), "%B %d, %Y").date()
                except ValueError:
                    continue
                if introduced <= day and not (introduced.year % 2 and introduced.month == 1 and introduced.day == 3):
                    named.setdefault((kind,number),set()).add(date_to_congress_constitutional(introduced))
                    supported.append((a,b,kind,number))
            elif _SUPPORT.search(before):
                supported.append((a,b,kind,number))
        for a,b,kind,number in supported:
            if named.get((kind,number)) == {congress}:
                proofs[a,b] = f"{congress}-{kind}-{number}"
    return proofs


def body_occurrences(catalog, text, *, url, title, package, congress, day):
    if not text:
        return ()
    proofs = {}
    weekly = floor_schedule_congress(text, url, day)
    if weekly is not None:
        proofs = _scheduled_spans(text, weekly, list(bill_spans(text)))
    elif (
        title
        and congress
        and day
        and date_to_congress_constitutional(day) == congress
        and (package or "").startswith(f"CHRG-{congress}")
    ):
        spans = list(bill_spans(text))
        proofs = _hearing_spans(text, title, congress, spans)
        proofs.update(_prepared_statement_bills(text, spans, congress, day))
    elif _printed_package(text, package, congress, url):
        proofs = _package_bills(text, congress, list(bill_spans(text)))
    hits = catalog.occurrences(text, corroborated_ids=proofs)
    own = _BILL_PACKAGE.fullmatch(package or "")
    if own:
        own_key = "bill_number:" + "-".join(own.groups()).lower()
        return tuple(hit for hit in hits if hit["cited_reference"] != own_key)
    return hits


_SPOKEN_BILL = re.compile(r"(?<![\w’'])Senate\s+bill,?\s+([1-9]\d{0,4})(?![\w-])", re.I)
_TITLE_BEFORE = re.compile(
    r"\b(?:pass|consider|support)\s+(?:the\s+)?([a-z][a-z '-]{5,120}?\s+act)\.\s*$", re.I,
)
_TITLE_AFTER = re.compile(r",\s*(?:the\s+)?([a-z][a-z '-]{5,120}?\s+act)(?![a-z])", re.I)
_AGENDA_CAPTION_NUMBER = re.compile(
    r"(?<![\w’'])S(?:\.\s*)?(?P<n>[1-9]\d{0,3})(?:\s+(?P<tail>\d{2,3}))?(?=,)", re.I,
)
_PLURAL_ACT = re.compile(r",\s*(?:the\s+)?([a-z][a-z '-]{5,90}?\s+act)s(?=\s+and\s+\d+\s+)", re.I)


def _title_proof(catalog, number, title, selector):
    sample = f"S. {number}, {title}."
    return any(hit["cited_reference"] == selector for hit in catalog.occurrences(sample))


def spoken_measure_occurrences(text, catalog, congress, agenda, track_titles):
    """Corroborate speech variants with a native catalog title and a dated, selected recording."""
    if not congress or catalog is None:
        return ()
    result = []
    for match in _SPOKEN_BILL.finditer(text):
        if re.search(r"\b(?:previous|prior|former|last)\s+(?:session|Congress)\b|\b\d+(?:th|nd|rd|st)\s+Congress\b",
                     text[max(0, match.start()-65):match.end()+90], re.I):
            continue
        number = match[1]
        key = f"bill_number:{congress}-s-{number}"
        before = _TITLE_BEFORE.search(text[max(0, match.start() - 155):match.start()])
        after = _TITLE_AFTER.match(text, match.end())
        previous = track_titles.get(key, ())
        direct = {tuple(title[1].casefold().split()) for title in (before, after)
                  if title and _title_proof(catalog, number, title[1], key)}
        if direct:
            track_titles.setdefault(key, set()).update(direct)
        # The source can mishear the opening word of a previously printed title.
        # Preserve both number and distinctive complete title tail in this recording.
        same_tail = False
        if after and len(previous) == 1:
            title = tuple(after[1].casefold().split())
            known, = previous
            same_tail = (len(title) >= 5 and len(known) == len(title) and title[1:] == known[1:]
                         and title[0][:1] == known[0][:1] and title[0][-4:] == known[0][-4:])
        if direct or same_tail:
            result.append(dict(cited_reference=key, source_field="body", matched_text=match[0],
                               span_start=match.start(), span_end=match.end(), bill_identity_proof=True))
    for match in _AGENDA_CAPTION_NUMBER.finditer(text):
        number = match["n"]
        if match["tail"]:
            # E.g. the transcriber renders 3135 as "30 135". The lexical
            # number alone cannot prove this reading; require two independent sources.
            if not re.fullmatch(r"[1-9]0", number):
                continue
            number = number[0] + match["tail"]
            title = _TITLE_AFTER.match(text, match.end())
        else:
            title = _PLURAL_ACT.match(text, match.end())
        key = f"bill_number:{congress}-s-{number}"
        if not title or key not in agenda:
            continue
        labels = [title[1]]
        if not match["tail"]:
            # A caption may move a plural from the preceding noun to "Acts".
            noun, _, ending = title[1].rpartition(" ")
            if noun and not noun.lower().endswith("s"):
                labels.append(f"{noun}s {ending}")
        if any(_title_proof(catalog, number, label, key) for label in labels):
            result.append(dict(cited_reference=key, source_field="body", matched_text=match[0],
                               span_start=match.start(), span_end=match.end(), bill_identity_proof=True))
    return tuple(result)


def field_occurrences(catalog, source):
    proof = linked_id(source.source_url) if source.table == "sources" else None
    spans = dict(source.corroborated_bill_ids)
    if proof:
        for start, end, kind, number in bill_spans(source.text):
            if source.text.strip() == source.text[start:end] and proof.endswith(
                f"-{kind}-{number}"
            ):
                spans[start, end] = proof
    hits = catalog.occurrences(source.text, corroborated_ids=spans)
    if source.caption_agenda_bills and _SPOKEN_YEAR_UNIT.search(source.text):
        hits += _spoken_title_occurrences(catalog, source)
    return hits


# The title year rules out an uncorroborated host fallback. It alone cannot identify an older measure.
_HISTORICAL_TITLE = re.compile(
    r'[ \t]*[,(:–—-][ \t]*["“]?(?:(?i:the)\s+)?'
    r"(?:[A-Z][\w’\'-]*\s+(?:(?:and|for|of|on|the|to)\s+)?){1,22}"
    r"(?i:Act\s+of)\s+((?:18|19|20)\d{2})\b"
)


_YEAR_UNITS = "one two three four five six seven eight nine".split()
_SPOKEN_YEAR_UNIT = re.compile(
    r"(?<=0)\s+(" + "|".join(_YEAR_UNITS) + r")(?=\s*(?:[.,;:!?)]|$))", re.I
)


def _spoken_title_occurrences(catalog, source):
    # A caption may spell 2025 as "2020 FIVE". Require both the complete
    # catalog title and this meeting's numbered measure; retain native offsets.
    extra = []
    for start, end, _, _ in bill_spans(source.text):
        title = _HISTORICAL_TITLE.match(source.text, end)
        unit = _SPOKEN_YEAR_UNIT.match(source.text, title.end()) if title else None
        if not unit:
            continue
        year = int(title[1]) + 1 + _YEAR_UNITS.index(unit[1].lower())
        replacement = str(year).ljust(unit.end() - title.start(1))
        lookup = source.text[:title.start(1)] + replacement + source.text[unit.end():]
        for hit in catalog.occurrences(lookup):
            if (hit["span_start"] == start and hit["span_end"] == end
                    and hit["cited_reference"] in source.caption_agenda_bills):
                extra.append(hit)
    return tuple(extra)


def historical_title_spans(text, congress):
    if not congress or not re.search(r"\bAct\s+of\s+(?:18|19|20)\d{2}\b", text, re.I):
        return set()
    result = set()
    for start, end, _, _ in bill_spans(text):
        title = _HISTORICAL_TITLE.match(text, end)
        if (
            title
            and (
                year_congress := date_to_congress_constitutional(
                    date(int(title[1]), 12, 31)
                )
            )
            is not None
            and year_congress < congress
        ):
            result.add((start, end))
    return result

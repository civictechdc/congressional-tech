"""Prepare search rows for individually addressable prose in the archive tables."""

import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from hashlib import sha256
from urllib.parse import urlencode, urlsplit

import pyarrow as pa
import pyarrow.parquet as pq

from spicy_docs_citations import report_identity_from_source_url
from spicy_docs_citations.bills import BILL_NUMBER_PATTERN, bill_type_and_number
from spicy_docs_citations.legislation import senate_vote_nomination_occurrences
from viewer_publication import bill_evidence
from viewer_publication import cited_authorities
from viewer_publication.member_mention_fields import FIELDS as DATED_FIELDS, action_date, calendar_day, values
from viewer_publication.member_mention_retained import public_comment_record

VERSION = "archive-field-citations-v12"
_FIELD_DATES = {(table, item.path): item for table, items in DATED_FIELDS.items() for item in items}
CAPTION_CONTEXT_VERSION = "selected-recording-meeting-context-v2"
SOURCE_ID = "archive-fields"
ARCHIVE_URL = "https://civictechdc.github.io/congressional-tech/archive/"
BILL_TYPES = {value: slug for slug, value in bill_evidence.MEASURE_TYPES.items()}
FIELDS = {
    "bill_actions": ("action_text",),
    "bills": (
        "amendments[].latest_action_text", "amendments[].purpose", "cbo_estimates[].description",
        "committee_activities[].activity", "floor_votes[].question", "latest_action_text",
        "related_bills[].title", "short_title", "title",
    ),
    "committee_records": ("source_description",),
    "detail": ("description", "facts[].value", "page_metadata[].value", "title"),
    "meetings": ("document_references[].description", "document_references[].name", "title", "videos[].name"),
    "nominations": (
        "committee_activities[].activities[].name", "description", "floor_votes[].question", "latest_action_text",
    ),
    "roll_call_votes": (
        "amendments[].purpose", "amendments[].to_document_short_title", "bill_references[].full_action_name",
        "documents[].name", "documents[].short_title", "documents[].title", "question", "vote_desc",
        "vote_question_text", "vote_title",
    ),
    "sources": ("link_text",),
    "videos": ("source_description", "title"),
}
IDENTITIES = {
    "bill_actions": ("bill_id", "action_index"),
    "bills": ("bill_id",),
    "committee_records": ("record_key",),
    "detail": ("link_key",),
    "meetings": ("event_id",),
    "nominations": ("nomination_id",),
    "roll_call_votes": ("vote_id",),
    "sources": ("list_row", "ordinal"),
    "videos": ("video_key",),
}
CONTEXT = {
    "bill_actions": ("action_date",),
    "bills": ("introduced", "latest_action_date"),
    "committee_records": ("event_id", "kind", "url"),
    "detail": ("hidden", "format", "package_id", "congress", "document_date", "document_date_status",
               "published_on", "chambers", "committee_keys", "document_kind", "document_family"),
    "meetings": ("congress", "meeting_date", "chamber", "committees"),
    "nominations": ("received", "latest_action_date"),
    "roll_call_votes": ("congress", "vote_day", "vote_date", "chamber"),
    "sources": ("url", "doc_type"),
    "videos": ("published_at", "video_published_at", "system_code", "congress", "stated_event_ids"),
}
# Selected facts presently contain only classification and copied reference values.
NARRATIVE_FACTS = frozenset({"abstract", "description", "summary", "title"})
NARRATIVE_PAGE_METADATA = frozenset({"description"})
SOURCE_LABEL = re.compile(
    r"\s*(?:(?:click )?here|link|(?:the )?(?:file|document|attachment|website)|"
    r"(?:read|see) more|(?:download|open|view|read)(?: (?:the )?(?:pdf|file|document|testimony|"
    r"statement|report|attachment|transcript))?|https?://\S+|"
    r"\[?(?:pdf|html?|xml|docx?|rtf|txt|zip|csv)\]?)\s*[.!:]?\s*", re.IGNORECASE,
)
@dataclass(frozen=True)
class FieldSource:
    table: str
    record_id: str
    path: str
    text: str
    title: str
    href: str | None = None
    source_url: str | None = None
    document_date: date | None = None
    congress: int | None = None
    chambers: tuple[str, ...] = ()
    committee_keys: tuple[str, ...] = ()
    document_kind: tuple[str, ...] = ()
    document_family: tuple[str, ...] = ()
    package_id: str | None = None
    format: str | None = None
    own_reference: str | None = None
    citation_context: dict = field(default_factory=dict)
    bind: Callable[[int, int, str], dict | None] | None = None
    extra_occurrences: tuple[dict[str, str | int], ...] = ()
    corroborated_bill_ids: dict[tuple[int, int], str] = field(default_factory=dict)
    caption_agenda_bills: frozenset[str] = frozenset()

    @property
    def key(self):
        return sha256(cited_authorities.dumps((self.table, self.record_id, self.path)).encode()).hexdigest()

    def origin(self):
        return {
            "source_table": self.table,
            "source_record_id": self.record_id,
            "source_field_path": self.path,
            **({"source_record_href": self.href} if self.href else {}),
        } | self.citation_context


def _url(value):
    if isinstance(value, str):
        try:
            parsed = urlsplit(value)
        except ValueError:
            return None
        if parsed.scheme in ("https", "http") and parsed.hostname and not (parsed.username or parsed.password):
            return value
    return None


def _archive_href(**params):
    return ARCHIVE_URL + "?" + urlencode(params)


def _ordinal(number):
    ending = number % 100
    suffix = "th" if ending in {11, 12, 13} else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def _bill_href(bill_id, *, actions=False):
    congress, _, suffix = bill_id.partition("-")
    kind, _, number = suffix.partition("-")
    if congress.isdecimal() and number.isdecimal() and kind in BILL_TYPES:
        return (f"https://www.congress.gov/bill/{_ordinal(int(congress))}-congress/{BILL_TYPES[kind]}/{number}"
                + ("/actions" if actions else ""))


def _nomination_href(nomination_id):
    congress, _, number = nomination_id.partition("-pn-")
    if congress.isdecimal() and re.fullmatch(r"\d+(?:-\d+)?", number):
        return f"https://www.congress.gov/nomination/{_ordinal(int(congress))}-congress/{number}"


def _video_href(key):
    if re.fullmatch(r"youtube:[A-Za-z0-9_-]{11}", key):
        return "https://www.youtube.com/watch?v=" + key.removeprefix("youtube:")


def _vote_href(vote_id, day):
    congress, _, rest = vote_id.partition("-")
    chamber, _, rest = rest.partition("-")
    session, _, number = rest.partition("-")
    if not (congress.isdecimal() and session.isdecimal() and number.isdecimal()):
        return None
    if chamber == "house" and day:
        return f"https://clerk.house.gov/Votes/{day.year}{int(number):03d}"
    if chamber == "senate":
        return f"https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{int(number):05}.htm"


def _visible(row):
    return row.get("hidden") is not True and row.get("format") != "zip"


def _rows(path, columns):
    parquet = pq.ParquetFile(path)
    return (
        row for batch in parquet.iter_batches(columns=columns, batch_size=1024)
        for row in batch.to_pylist()
    )


def _as_congress(value):
    if value is not None and str(value).isdecimal():
        number = int(value)
        if 1 <= number <= 32767:
            return number


def _context(table, row):
    congress = _as_congress(row.get("congress"))
    if congress is None and table in ("bills", "bill_actions", "nominations", "roll_call_votes"):
        congress = _as_congress(row[IDENTITIES[table][0]].split("-", 1)[0])
    day = next((day for key in (
        "action_date", "meeting_date", "vote_day", "vote_date", "document_date",
        "published_on", "introduced", "received", "video_published_at", "published_at",
    ) if (key != "document_date" or row.get("document_date_status") == "accepted")
        and (day := calendar_day(row.get(key))) is not None), None)
    chamber = row.get("chamber")
    committees = row.get("committee_keys")
    if committees is None and table == "meetings":
        committees = [c["system_code"] for c in row.get("committees") or () if c and c.get("system_code")]
    if committees is None and table == "videos" and row.get("system_code"):
        committees = [row["system_code"]]
    return {
        "congress": congress, "document_date": day,
        "chambers": tuple(row.get("chambers") or ([chamber] if chamber else ())),
        "committee_keys": tuple(committees or ()),
        "document_kind": tuple(row.get("document_kind") or ()),
        "document_family": tuple(row.get("document_family") or ()),
        "package_id": row.get("package_id"), "format": row.get("format"),
    }


def _admitted(table, field_path, container):
    if field_path == "facts[].value":
        return container.get("field") in NARRATIVE_FACTS
    if field_path == "page_metadata[].value":
        return container.get("field") in NARRATIVE_PAGE_METADATA and container.get("selected") is True
    if table == "sources":
        return not public_comment_record(container.get("doc_type"), container.get("url"))
    if table == "committee_records":
        return not public_comment_record(container.get("kind"), container.get("url"))
    if field_path.startswith("document_references[]"):
        return not public_comment_record(container.get("role"), container.get("url"))
    return True


def _columns(table, fields):
    return sorted(set(IDENTITIES[table]) | set(CONTEXT[table]) | {
        path.split(".", 1)[0].removesuffix("[]") for path in fields
    })


def _source_href(table, row, identity, context):
    if table in ("bill_actions", "bills"):
        bill = row["bill_id"]
        return _bill_href(bill, actions=table == "bill_actions"), f"bill_number:{bill}"
    if table == "nominations":
        return _nomination_href(identity), None
    if table == "roll_call_votes":
        return _vote_href(identity, context["document_date"]), None
    if table == "meetings":
        return _archive_href(hearing=identity), None
    if table == "committee_records":
        return _archive_href(hearing=row["event_id"]) if row.get("event_id") is not None else _url(row.get("url")), None
    if table == "videos":
        return _video_href(identity), None
    return _archive_href(key=identity), None


def fields_from_table(
    table, path, *, documents=None, meeting_context=None, recording_events=None, bill_names=None, stats=None,
) -> Iterator[FieldSource]:
    """Preserve source wording and array positions for each eligible cell."""
    if stats is None:
        stats = Counter()
    fields = FIELDS[table]
    selected = pq.ParquetFile(path).schema_arrow.names
    required = set(IDENTITIES[table])
    if not required.issubset(selected):
        raise ValueError(f"Missing identity columns in {table}.parquet")
    present = [name for name in _columns(table, fields) if name in selected]
    for field_path in fields:
        stats[f"{table}.{field_path}:eligible"] = 0
        root = field_path.split(".", 1)[0].removesuffix("[]")
        if root not in present:
            stats[f"{table}.{field_path}:unavailable_in_selected_schema"] = 1
    if table == "sources" and documents is None:
        raise ValueError("Source link labels require their selected archive document rows")
    agendas = _markup_agendas(meeting_context or {}) if table == "videos" else {}
    for row in _rows(path, present):
        video_proof = {}
        if table == "detail" and not _visible(row):
            continue
        source = _url(row.get("url"))
        if table == "sources":
            parent = documents.get(row["list_row"])
            if parent is None:
                continue
            identity = f"{parent['link_key'].hex()}:{row['ordinal']}"
            parent_key = parent["link_key"].hex()
            context = _context("detail", parent)
            href = _archive_href(key=parent_key)
            own_reference = None
            title = parent.get("title")
        else:
            parts = [row[key] for key in IDENTITIES[table]]
            if any(part is None or part == "" for part in parts):
                raise ValueError(f"Missing record identity in {table}.parquet")
            identity = ":".join(part.hex() if isinstance(part, bytes) else str(part) for part in parts)
            context = _context(table, row)
            if table == "committee_records" and meeting_context and row["event_id"] in meeting_context:
                context.update(meeting_context[row["event_id"]])
            if table == "videos" and context["congress"] is None:
                congress, events, basis = _video_congress(
                    row, meeting_context or {}, recording_events or {}, agendas, bill_names or {},
                )
                if congress is not None:
                    context["congress"] = congress
                    video_proof = {"bill_congress_basis": basis, "bill_congress_event_ids": events}
                    stats[f"video_congress:{basis}"] += 1
            href, own_reference = _source_href(table, row, identity, context)
            title = row.get("title") or row.get("vote_title")
        vote_tallies = _recorded_committee_tallies(row) if table == "meetings" else set()
        for field_path in fields:
            if field_path.split(".", 1)[0].removesuffix("[]") not in present:
                continue
            for container, native, _, text in values(row, field_path):
                if not isinstance(text, str) or not text.strip():
                    continue
                if not _admitted(table, field_path, container) or (
                    table == "sources" and SOURCE_LABEL.fullmatch(text)
                ):
                    stats[f"{table}.{field_path}:excluded"] += 1
                    continue
                stats[f"{table}.{field_path}:eligible"] += 1
                source_url = _url(container.get("url") or container.get("context_url")) or source
                native_id = container.get("path") if field_path == "page_metadata[].value" else None
                field_context = context
                binding = _FIELD_DATES.get((table, field_path))
                if binding and (binding.day or table == "roll_call_votes"):
                    complete_row = {"vote_day": None, "vote_date": None} | row if table == "roll_call_votes" else row
                    native_day, _ = action_date(table, complete_row, container, binding)
                    field_context = context | {"document_date": native_day}
                if field_path == "related_bills[].title":
                    related_id = container.get("bill_id") or ""
                    field_context = field_context | {"congress": _as_congress(related_id.split("-", 1)[0])}
                extras = (senate_vote_nomination_occurrences(text, row)
                          if table == "roll_call_votes" and native == "vote_question_text" else ())
                if table == "roll_call_votes" and field_path == "documents[].name":
                    # This native label identifies its own document. A vote can also
                    # list unrelated documents, which must never lend it an identity.
                    number = str(container.get("number", ""))
                    stated = container.get("congress")
                    if (container.get("type") == "PN" and stated is not None
                            and str(stated) == str(row.get("congress"))
                            and text == "PN" + number and re.fullmatch(r"[1-9]\d*(?:-[1-9]\d*)?", number)):
                        identifier = f"{stated}-pn-{number}"
                        if container.get("nomination_id") in (None, "", identifier):
                            document = dict(container, nomination_id=identifier)
                            extras = senate_vote_nomination_occurrences(text, dict(row, documents=[document]))
                binding = None
                if field_path.startswith("document_references[]") and container.get("role") in {
                    "Committee Recorded Vote", "Committee Amendment",
                }:
                    local = frozenset(m.span("label") for m in _TALLY.finditer(text) if m.groups() in vote_tallies)
                    binding = partial(_committee_vote_label, spans=local, recorded=container["role"] == "Committee Recorded Vote")
                elif table == "bills" and field_path == "amendments[].latest_action_text":
                    binding = _amendment_vote
                yield FieldSource(
                    table, identity, native, text, title or f"{table.replace('_', ' ').title()} {identity}",
                    href=href, source_url=source_url or href,
                    own_reference=own_reference, **field_context,
                    citation_context={"source_item_path": native_id} if native_id else video_proof,
                    extra_occurrences=extras,
                    bind=binding,
                )


def meeting_contexts(path, *, include_title=False):
    """Read context from the selected meetings, including the stated Congress."""
    if path is None:
        return {}
    wanted = {"event_id", *CONTEXT["meetings"]}
    if include_title:
        wanted.add("title")
    columns = [name for name in pq.ParquetFile(path).schema_arrow.names if name in wanted]
    return {
        row["event_id"]: _context("meetings", row) | ({"title": row.get("title") or ""} if include_title else {})
        for row in _rows(path, columns)
    }


def recording_context(event_ids, meetings, field):
    """Accept an event fact only when every selected recording event supplies the same value."""
    values = {meetings.get(event_id, {}).get(field) for event_id in event_ids}
    if len(values) == 1:
        return values.pop()


def recording_congress(event_ids, meetings):
    return recording_context(event_ids, meetings, "congress")


_MARKUP_TITLE_DATE = re.compile(
    r"^\s*(?P<month>[1-9]|0[1-9]|1[0-2])(?P<sep>[./-])"
    r"(?P<day>[1-9]|0[1-9]|[12]\d|3[01])(?P=sep)(?P<year>(?:20)?\d\d)\b[^\n]*\bmarkup\b",
    re.IGNORECASE,
)
_AGENDA_BILL = re.compile(BILL_NUMBER_PATTERN)
_AGENDA_BLOCK = re.compile(r"\r?\n[ \t]*\r?\n")
_AGENDA_NAME = re.compile(r'“([^”]+)”[ \t]*$|"([^"]+)"[ \t]*$')


def _agenda_name(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _video_markup_context(row, agenda_index, bill_names):
    """Corroborate an unlinked video from its stated markup date, committee and full list."""
    title_date = _MARKUP_TITLE_DATE.match(row.get("title") or "")
    if title_date is None or not row.get("system_code"):
        return None
    year = int(title_date["year"])
    try:
        day = date(year + 2000 if year < 100 else year, int(title_date["month"]), int(title_date["day"]))
    except ValueError:
        return None
    agendas = agenda_index.get((day, row["system_code"]), ())
    if not agendas:
        return None
    labels = {}
    for block in _AGENDA_BLOCK.split((row.get("source_description") or "").strip()):
        bill = _AGENDA_BILL.match(block.lstrip())
        key = bill_type_and_number(bill[0]) if bill else None
        if key is None or key in labels:
            return None
        name = _AGENDA_NAME.search(block)
        labels[key] = _agenda_name(name[1] or name[2]) if name else ""
    if len(labels) < 2:
        return None
    agreed = []
    for event_id, meeting in agendas:
        agenda = meeting["title"]
        bills = {bill_type_and_number(item[0]) for item in _AGENDA_BILL.finditer(agenda)}
        if len(labels.keys() & bills) < 2:
            continue
        names = " " + _agenda_name(agenda) + " "
        if all(key in bills or (
            name and len(name.split()) >= 4 and f" {name} " in names
            and name in bill_names.get((meeting["congress"], *key), ())
        ) for key, name in labels.items()):
            agreed.append((meeting["congress"], event_id))
    return agreed[0] if len(agreed) == 1 else None


def _video_congress(row, meetings, recordings, agendas, bill_names):
    declared = row.get("stated_event_ids") or ()
    selected = recordings.get(row["video_key"], ())
    events = tuple(sorted(set(declared) | set(selected)))
    if events:
        congress = recording_congress(events, meetings)
        basis = "publisher_stated_video_event" if declared else "selected_recording_event"
        return congress, events, basis
    markup = _video_markup_context(row, agendas, bill_names)
    if markup is not None:
        congress, event = markup
        return congress, (event,), "corroborated_markup_agenda"
    return None, (), None


def _markup_agendas(meetings):
    agendas = defaultdict(list)
    for event_id, meeting in meetings.items():
        if (meeting.get("congress") and meeting.get("document_date")
                and re.search(r"\bmarkup\b", meeting.get("title") or "", re.IGNORECASE)):
            for committee in meeting.get("committee_keys", ()):
                agendas[meeting["document_date"], committee].append((event_id, meeting))
    return agendas


def _selected_bill_names(path):
    if path is None:
        return {}
    wanted = {"bill_id", "title", "short_title"}
    columns = [name for name in pq.ParquetFile(path).schema_arrow.names if name in wanted]
    result = {}
    for row in _rows(path, columns):
        congress, kind, number = row["bill_id"].split("-", 2)
        result[int(congress), kind, number] = {
            _agenda_name(row[column]) for column in ("title", "short_title") if row.get(column)
        }
    return result


def source_rows(locate, table, stats):
    path = locate(table + ".parquet")
    if path is None:
        return
    documents = None
    meetings = None
    recording_events = {}
    if table == "sources":
        detail = locate("detail.parquet")
        columns = [name for name in _columns("detail", ("title",)) if name in pq.ParquetFile(detail).schema_arrow.names]
        documents = {number: row for number, row in enumerate(_rows(detail, columns)) if _visible(row)}
    if table in {"committee_records", "videos"}:
        meetings = meeting_contexts(locate("meetings.parquet"), include_title=table == "videos")
    if table == "videos" and (recordings := locate("recordings.parquet")) is not None:
        recording_events = {
            row["video_key"]: row["event_ids"] or () for row in _rows(recordings, ("video_key", "event_ids"))
        }
    bill_names = _selected_bill_names(locate("bills.parquet")) if table == "videos" else {}
    yield from fields_from_table(table, path, documents=documents, meeting_context=meetings,
                                 recording_events=recording_events, bill_names=bill_names, stats=stats)


def _field_label(source):
    return re.sub(r"\[[0-9]+\]", "", source.path).replace("_", " ").replace(".", " · ")


def _source_role(source):
    if source.table == "recordings":
        return "caption_speech"
    if source.path.endswith(("action_text", "full_action_name", ".activity")):
        return "legislative_action"
    if source.path.endswith(("description", "purpose", "value")):
        return "source_description"
    if source.path.endswith(("question", "question_text")):
        return "vote_question"
    return "source_label"


def _amendment_vote(start, end, selector):
    # A floor vote number repeats across chambers and sessions. Its unqualified
    # selector cannot link the identified amendment action to a unique vote.
    return None if selector.startswith(("roll_call_vote:roll_call-", "roll_call_vote:record_vote-")) else {}


_TALLY = re.compile(
    r"\b(?:not\s+)?agreed\s+to\s+by\s+a\s+recorded\s+vote\s+of\s+"
    r"(\d+)\s+yeas?\s+and\s+(\d+)\s+nays?\s*\(\s*"
    r"(?P<label>roll\s+call\s+vote\s+(?:no\.?\s*|#\s*)[1-9]\d*)\s*\)", re.I,
)


def _recorded_committee_tallies(row):
    return {m.groups() for doc in row.get("document_references") or ()
            if doc and doc.get("role") == "Committee Recorded Vote"
            for key in ("name", "description") for m in _TALLY.finditer(doc.get(key) or "")}


def _committee_vote_label(start, end, selector, *, spans, recorded):
    # Amendments can mention actual floor votes too. Require the corresponding
    # recorded vote entry from the same meeting to match this tally and label.
    return _amendment_vote(start, end, selector) if (recorded and start == 0) or (start, end) in spans else {}


def _bind(source, citations, entries):
    if cited_authorities.is_govinfo_mods(source.format, source.source_url):
        cited_authorities.bind_publisher_metadata(entries)
    else:
        if citations.public_laws and source.package_id:
            cited_authorities.bind_public_law_role(source.package_id, entries)
        if citations.committee_reports and source.package_id:
            cited_authorities.bind_committee_report_role(source.package_id, entries)
        if citations.catalog_reports and source.format == "pdf" and source.source_url:
            report = report_identity_from_source_url(source.source_url)
            if report is not None:
                cited_authorities.bind_own_reference(f"{report.kind}:{report.target_key}", entries)
    if source.own_reference:
        cited_authorities.bind_own_reference(source.own_reference, entries)
    if citations.register_originals:
        cited_authorities.bind_register_evidence(citations.register_originals, entries, text=source.text)


def prepare_rows(path, schema, sources, citations, stats):
    """Use the same extraction policy and prepared dataset schema as archived bodies."""
    from spicy_docs_citations.source_segments import source_quote, validated_segments
    from viewer_publication.caption_citations import (
        abbreviated_section_occurrences, complete_spoken_section, contextual_name_occurrences, reviewed_code_cue,
    )
    buffer = []
    written = 0
    partial = path.with_suffix(".partial")
    with pq.ParquetWriter(partial, schema, compression="zstd", compression_level=3) as writer:
        for source in sources:
            text = source.text
            digest = sha256(text.encode()).hexdigest()
            extras = tuple(hit for hit in source.extra_occurrences
                           if hit["cited_reference"].partition(":")[0] in citations.kinds)
            if getattr(citations, "enacted_names", None) is not None:
                extras = (*extras, *citations.enacted_occurrences(text, source.document_date))
                if source.table == "recordings":
                    for contextual in (abbreviated_section_occurrences, contextual_name_occurrences):
                        extras += contextual(text, source.document_date, citations.enacted_names, citations.kinds)
            titles = getattr(citations, "bill_titles", None)
            sponsors = getattr(citations, "bill_sponsors", None)
            if sponsors is not None and "bill_number" in citations.kinds:
                extras += sponsors.occurrences(source)
            if titles is not None and "bill_number" in citations.kinds:
                extras = (*extras, *bill_evidence.field_occurrences(titles, source))
            doc_ctx = cited_authorities._build_document_context(
                document_date=source.document_date,
                chambers=source.chambers,
                committee_keys=source.committee_keys,
            )
            status, error, entries = citations.find(
                text, None, digest, None, pdf=False, verified_digest=True, source_congress=source.congress,
                extra_occurrences=extras, document_context=doc_ctx,
            )
            if status != "completed":
                raise ValueError(f"Reading {source.table}/{source.record_id}/{source.path}: {error or status}")
            conflicts = bill_evidence.historical_title_spans(text, source.congress) if "bill_number" in citations.kinds else ()
            if conflicts:
                # A dated title is inconsistent with the host Congress. Keep any
                # independently corroborated or locally printed identity at that mention.
                no_host_status, no_host_error, no_host = citations.find(
                    text, None, digest, None, pdf=False, verified_digest=True, extra_occurrences=extras,
                    document_context=doc_ctx,
                )
                if no_host_status != "completed":
                    raise ValueError(f"Reading historical title in {source.record_id}: {no_host_error or no_host_status}")
                proven = {(e["span_start"], e["span_end"], e["cited_reference"]) for e in no_host}
                entries = [e for e in entries if (e["span_start"], e["span_end"]) not in conflicts
                           or not (e["cited_reference"] or "").startswith(f"bill_number:{source.congress}-")
                           or (e["span_start"], e["span_end"], e["cited_reference"]) in proven]
            _bind(source, citations, entries)
            origin = source.origin() | {"source_role": _source_role(source)}
            visible = []
            selectors = set()
            for entry in entries:
                if source.table == "recordings":
                    entry = complete_spoken_section(text, entry)
                start, end = entry["span_start"], entry["span_end"]
                segments = entry.get("source_segments")
                if "source_segments" in entry:
                    validated_segments(segments, start, end)
                if source_quote(text, start, end, segments) != entry["matched_text"] or entry["text_sha256"] != digest:
                    raise ValueError(f"Invalid span for {source.table}/{source.record_id}/{source.path}")
                selector = entry["cited_reference"]
                if not selector:
                    stats["excluded_occurrences"] += 1
                    continue
                if segments and source.table == "recordings" and source.bind is not None:
                    binding = source.bind(start, end, selector, source_segments=segments)
                else:
                    binding = source.bind(start, end, selector) if source.bind is not None else {}
                if binding is None:
                    stats["unbound_occurrences"] += 1
                    continue
                if source.table == "recordings":
                    entry = reviewed_code_cue(entry, binding)
                selectors.add(entry["cited_reference"])
                selectors.update(entry.get("cited_reference_aliases", ()))
                item = {key: value for key, value in entry.items() if key not in cited_authorities.LEDGER_READING_FIELDS}
                item.update(origin)
                item.update(binding)
                visible.append(item)
            stats["occurrences"] += len(visible)
            stats["rows_with_citations"] += bool(visible)
            buffer.append({
                "source_id": SOURCE_ID, "member_key": source.key, "edition_id": source.key,
                "edition_label": _field_label(source), "title": source.title, "archive_title": source.title,
                "body": text, "text_sha256": digest, "source_url": source.source_url, "listed_on": source.href,
                "document_date": source.document_date, "chambers": source.chambers,
                "congress": source.congress, "committee_keys": source.committee_keys,
                "document_kind": source.document_kind, "document_family": source.document_family,
                "identifiers": [origin["source_record_id"]], "text_status": "Selected archive field",
                "cited_reference": sorted(selectors), "citation_occurrences": cited_authorities.dumps(visible),
            })
            if len(buffer) == 2048:
                writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
                written += len(buffer)
                buffer.clear()
                citations.db.commit()
        if buffer:
            writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
            written += len(buffer)
        citations.db.commit()
    with partial.open("rb") as file:
        os.fsync(file.fileno())
    partial.replace(path)
    return written

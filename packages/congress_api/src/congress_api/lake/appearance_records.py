"""Lake producer and parsers for `appearance_records` (Phase 2 Track D4).

Extracts context-free `appearance_records` rows from four sources:
- `house_xml`: `docs.house.gov` `<witness-list>` XML (`HouseWitnessListXML`).
- `congress_gov`: Congress.gov `/v3/committee-meeting` detail JSON/XML bodies and inline
  `congress/meetings` receipt records (`CommitteeMeeting.witnesses`).
- `senate_page`: Senate committee hearing page HTML (`parsers.senate_page`).
- `mods`: GovInfo `CHRG` MODS XML (`parsers.gpo.parse_mods_document` + `parsers.witness_names`).

Rules ([[PHASE-2]] §1.3 & [[DATA-MODEL]] §3, §7.2):
- Context-free parsing: reads body facts once per `(record_sha, source, parser_version)`.
  Does not select a capture URL or resolve relative links; literal links are stored in
  `document_links` and resolved per eligible context in the model.
- Subject identity (`event_id`, `package_id`), `declared_base`, and `collection_state`
  (`present`, `empty`, `absent`, `unrecognized`) are stored on the row outside `appearances`
  so an explicit empty list retains its subject and collection state.
- Every source occurrence is preserved in source order with a deterministic `source_locator`.
- `name_key`: `NFKC` -> `casefold()` -> strip Unicode punctuation (`category.startswith('P')`)
  -> collapse whitespace (`" ".join(s.split())`); `None` when unnamed. `name_key` is a
  grouping/diagnostic attribute, never used to deduplicate occurrences.
"""

from __future__ import annotations

from hashlib import sha256
import itertools
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence
from urllib.parse import urljoin

import lxml.html as lhtml
import pyarrow as pa
from spicy_docs_persons.witnesses import agency_witness, witness_label

from ..models.congress import CommitteeMeeting
from ..parsers.gpo import ModsDocument, parse_mods_document
from ..parsers.gpo_hearings import mods_title
from ..parsers.house_documents import NAME, active, number, value
from ..parsers.house_xml import (
    HOUSE_MEETING_PREFIXES,
    HouseWitnessListXML,
    parse_house_witnesses,
    strip_house_meeting_prefix,
)
from ..parsers.xml_repair import parse_xml_with_repairs
from ..parsers.senate_page import plain_testimony_address, plain_witness_links
from ..parsers.senate_page import witness_occurrences as senate_witness_occurrences
from ..parsers.text import text as clean_text
from ..parsers.witness_names import (
    FOOTNOTE_TEXT,
    LABEL_NAME,
    TITLE as WITNESS_TITLE,
    drop_footnote_text,
    is_name,
    peel_leading_position_credentials,
    split_rank_and_credentials,
    strip_contents_markers,
    witness as parse_gpo_witness,
)
from .mods_person_fields import MODS_JOINED_LINES, MODS_PERSON_FIELDS
from .mods_record_entries import MODS_MIXED_RECORD_ENTRIES, MODS_RECORD_ENTRIES
from ._record_producer import (
    CANDIDATE_APPEARANCE_RECORDS_SQL,
    INLINE_CONGRESS_MEETINGS_SQL,
    PK,
    append_record_table,
    build_record_table,
    create_record_table,
    filter_unprocessed_inputs as _shared_filter_unprocessed_inputs,
    normalize_record_sha,
    source_ast_digest,
    stage_record_table,
    unwrap_congress_gov_payload,
)
from .versions import producer_version, version_digest

ROOT = Path(__file__).resolve().parents[5]
TABLE_SCHEMA = ROOT / "model/lake/appearance-records.schema.json"

VALID_SOURCES = frozenset({"house_xml", "congress_gov", "senate_page", "mods"})

DEFAULT_BASE_URLS = {
    "house_xml": "https://docs.house.gov",
    "congress_gov": "https://www.congress.gov",
    "senate_page": "https://www.senate.gov",
    "mods": "https://www.govinfo.gov",
}

APPEARANCE_STRUCT = pa.struct(
    [
        pa.field("source_locator", pa.string(), nullable=False),
        pa.field("name_key", pa.string(), nullable=True),
        pa.field("name", pa.string(), nullable=True),
        pa.field("honorific", pa.string(), nullable=True),
        pa.field("given", pa.string(), nullable=True),
        pa.field("middle", pa.string(), nullable=True),
        pa.field("family", pa.string(), nullable=True),
        pa.field("suffix", pa.string(), nullable=True),
        pa.field("position", pa.string(), nullable=True),
        pa.field("organization", pa.string(), nullable=True),
        pa.field("on_behalf_of", pa.string(), nullable=True),
        pa.field("location", pa.string(), nullable=True),
        pa.field("panel", pa.string(), nullable=True),
        pa.field("panel_order", pa.int32(), nullable=True),
        pa.field("display_order", pa.int32(), nullable=True),
        pa.field("witness_type", pa.string(), nullable=True),
        pa.field("testified", pa.bool_(), nullable=True),
        pa.field("bioguide_id", pa.string(), nullable=True),
        pa.field("document_links", pa.list_(pa.field("element", pa.string(), nullable=False)), nullable=False),
        pa.field("rank", pa.string(), nullable=True),
        pa.field("credentials", pa.string(), nullable=True),
    ]
)

ARROW_SCHEMA = pa.schema(
    [
        pa.field("record_sha", pa.binary(32), nullable=False),
        pa.field("parser_version", pa.string(), nullable=False),
        pa.field("status", pa.string(), nullable=False),
        pa.field("error_type", pa.string(), nullable=True),
        pa.field("source", pa.string(), nullable=False),
        pa.field("event_id", pa.int64(), nullable=True),
        pa.field("package_id", pa.string(), nullable=True),
        pa.field("declared_base", pa.string(), nullable=True),
        pa.field("collection_state", pa.string(), nullable=True),
        pa.field("appearances", pa.list_(pa.field("element", APPEARANCE_STRUCT, nullable=False)), nullable=False),
        # GovInfo MODS only: the print's held dates (ISO) and published title; empty and null elsewhere.
        pa.field("held_dates", pa.list_(pa.field("element", pa.string(), nullable=False)), nullable=True),
        pa.field("title", pa.string(), nullable=True),
        # House XML only: the witness list's create-date as stated.
        pa.field("created", pa.string(), nullable=True),
        # GovInfo MODS only: the print's committees (congCommittee authorityId, lower case) and their members
        # (congMember bioGuideId, role COMMMEMBER), each once in the publisher's order; null elsewhere.
        pa.field("committees", pa.list_(pa.field("element", pa.string(), nullable=False)), nullable=True),
        pa.field("committee_members", pa.list_(pa.field("element", pa.string(), nullable=False)), nullable=True),
    ]
)
SCHEMA = ARROW_SCHEMA

# Every column ARROW_SCHEMA carries besides the shared record columns; a field missing here is written null.
_EXTRA_COLS = ("event_id", "package_id", "declared_base", "collection_state", "held_dates", "title", "created",
               "committees", "committee_members")

# The table write shapes every staged row, so every source's version covers it (a column it dropped was written
# null under unchanged versions, 3fb41ddd).
_TABLE_SYMBOLS = ("_EXTRA_COLS", "_normalize_row_for_table", "table", "build_appearance_record_row")

_SOURCE_SYMBOLS: dict[str, tuple[str, ...]] = {
    "house_xml": (
        "APPEARANCE_STRUCT",
        "ARROW_SCHEMA",
        "normalize_name_key",
        "compute_name_key",
        "_opt_str",
        "_opt_int",
        "_opt_bool",
        "_clean_links",
        "preserve_appearances",
        "extract_house_xml_observation",
        "extract_house_xml_appearances",
        *_TABLE_SYMBOLS,
    ),
    "congress_gov": (
        "APPEARANCE_STRUCT",
        "ARROW_SCHEMA",
        "normalize_name_key",
        "compute_name_key",
        "_opt_str",
        "_opt_int",
        "_opt_bool",
        "_clean_links",
        "preserve_appearances",
        "extract_congress_gov_observation",
        "extract_congress_gov_appearances",
        *_TABLE_SYMBOLS,
    ),
    "senate_page": (
        "APPEARANCE_STRUCT",
        "ARROW_SCHEMA",
        "normalize_name_key",
        "compute_name_key",
        "_opt_str",
        "_opt_int",
        "_opt_bool",
        "_clean_links",
        "preserve_appearances",
        "_extract_declared_base",
        "_fallback_senate_cards",
        "_classify_senate_empty_state",
        "_SENATE_REVIEWED_ROSTER_FIELDS",
        "extract_senate_page_observation",
        "extract_senate_page_appearances",
        *_TABLE_SYMBOLS,
    ),
    "mods": (
        "APPEARANCE_STRUCT",
        "ARROW_SCHEMA",
        "normalize_name_key",
        "compute_name_key",
        "_opt_str",
        "_opt_int",
        "_opt_bool",
        "_clean_links",
        "preserve_appearances",
        "_PACKAGE_ID_IN_URL_RE",
        "mods_held_dates",
        "mods_committee_facts",
        "_MEMBER_STYLE",
        "_MEMBER_STATEMENT",
        "_RECORD_ENTRY",
        "_RECORD_OPENING",
        "_RETAINED_IN_FILES",
        "_STATEMENT_WORD",
        "_MEMBER_SUBMISSION",
        "_WITNESS_HEADING",
        "_TESTIFIED_WORDS",
        "mods_entry_kind",
        "_MODS_ORGANIZATION_DOCUMENT",
        "_MODS_HON",
        "_MODS_CHAMBER_TITLE",
        "_MODS_COMMITTEE_TITLE",
        "_MODS_NAME_WORD",
        "_MODS_MENTION",
        "_MODS_PLACE_WORD",
        "_MODS_MEMBER_STYLE",
        "_MODS_PAGES",
        "_MODS_MENTION_GAP",
        "_MODS_ASKED_BY",
        "_MODS_ASKED_TO",
        "_MODS_ANSWERER",
        "_MODS_ASKED_FOR",
        "_MODS_PERSON",
        "_MODS_WRITTEN_ANSWER",
        "_MODS_SUFFIX",
        "_mods_roster",
        "_mods_member",
        "_mods_hon",
        "_mods_on_roster",
        "_mods_answerers",
        "_mods_mentions",
        "_mods_asker_text",
        "_mods_askers_named",
        "_MODS_REPRESENTATIVE",
        "_MODS_REP_PRINT",
        "_MODS_REP_COMPANION",
        "_MODS_REP_ROLE",
        "_MODS_REP_RUNON",
        "_MODS_REP_PERSON_NAME",
        "_mods_representative_value",
        "_MODS_ORGANIZATION_WORD",
        "_MODS_ORGANIZATION_NAME",
        "_MODS_STATE",
        "_mods_organization_first",
        "_MODS_NOT_ORGANIZATION",
        "_MODS_CIVIL_TITLE",
        "_MODS_SURNAME",
        "_MODS_GIVEN",
        "_MODS_PAGE_GIVEN",
        "_mods_surname_first",
        "_mods_witness_fields",
        "_mods_family",
        "_mods_same_person",
        "_mods_document_text",
        "_MODS_SENTENCE_BREAK",
        "_MODS_SPEAKER_TURN",
        "_mods_prose",
        "_mods_accompanied",
        "_MODS_OPENING_WORDS",
        "_MODS_OPENING_HEADING",
        "_MODS_DATE_HEADING",
        "_MODS_HON_ENTRY",
        "_mods_member_line",
        "_mods_member_entry",
        "_MODS_NOTE_TAIL",
        "_MODS_ABBREVIATION",
        "_MODS_BIOGRAPHY_APPENDIX",
        "_MODS_BIOGRAPHY",
        "_mods_entry_before_heading",
        "_mods_record_rows",
        "extract_mods_observation",
        "extract_mods_appearances",
        *_TABLE_SYMBOLS,
    ),
}


def current_version(source: str | None = None, *, root: Path = ROOT) -> str:
    root = Path(root)
    pkg_dir = Path(__file__).resolve().parents[1]
    this_file = Path(__file__)
    if source is None:
        return version_digest(
            packages={},
            files={},
            values={"sources": current_versions(root=root)},
        )
    if source == "mods":
        return producer_version(
            root=root,
            module=this_file,
            files={
                "record_producer": pkg_dir / "lake/_record_producer.py",
                "models_gpo": pkg_dir / "models/gpo.py",
                "parsers_gpo": pkg_dir / "parsers/gpo.py",
                "parsers_gpo_hearings": pkg_dir / "parsers/gpo_hearings.py",
                "parsers_xml": pkg_dir / "parsers/xml.py",
                "parsers_witness_names": pkg_dir / "parsers/witness_names.py",
                "reviewed_mods_person_fields": pkg_dir / "lake/mods_person_fields.py",
                "reviewed_mods_record_entries": pkg_dir / "lake/mods_record_entries.py",
                "lake_schema": root / "model/lake/appearance-records.schema.json",
            },
            values={
                "source": "mods",
                "ast": source_ast_digest(this_file, _SOURCE_SYMBOLS["mods"]),
            },
        )
    if source == "congress_gov":
        return producer_version(
            root=root,
            module=this_file,
            files={
                "record_producer": pkg_dir / "lake/_record_producer.py",
                "models_congress": pkg_dir / "models/congress.py",
                "parsers_congress": pkg_dir / "parsers/congress.py",
                "parsers_witness_names": pkg_dir / "parsers/witness_names.py",
                "lake_schema": root / "model/lake/appearance-records.schema.json",
            },
            values={
                "source": "congress_gov",
                "ast": source_ast_digest(this_file, _SOURCE_SYMBOLS["congress_gov"]),
            },
        )
    if source == "house_xml":
        return producer_version(
            root=root,
            module=this_file,
            files={
                "record_producer": pkg_dir / "lake/_record_producer.py",
                "parsers_house_xml": pkg_dir / "parsers/house_xml.py",
                "parsers_xml_repair": pkg_dir / "parsers/xml_repair.py",
                "parsers_house_documents": pkg_dir / "parsers/house_documents.py",
                "parsers_witness_names": pkg_dir / "parsers/witness_names.py",
                "lake_schema": root / "model/lake/appearance-records.schema.json",
            },
            values={
                "source": "house_xml",
                "prefixes": list(HOUSE_MEETING_PREFIXES),
                "parsers_text_ast": source_ast_digest(pkg_dir / "parsers/text.py", ("text",)),
                "ast": source_ast_digest(this_file, _SOURCE_SYMBOLS["house_xml"]),
            },
        )
    if source == "senate_page":
        return producer_version(
            root=root,
            module=this_file,
            files={
                "record_producer": pkg_dir / "lake/_record_producer.py",
                "parsers_senate_page": pkg_dir / "parsers/senate_page.py",
                "parsers_witness_names": pkg_dir / "parsers/witness_names.py",
                "lake_schema": root / "model/lake/appearance-records.schema.json",
            },
            values={
                "source": "senate_page",
                "parsers_text_ast": source_ast_digest(pkg_dir / "parsers/text.py", ("text",)),
                "ast": source_ast_digest(this_file, _SOURCE_SYMBOLS["senate_page"]),
            },
        )
    raise ValueError(f"Unsupported appearance_records source {source!r}; expected one of {sorted(VALID_SOURCES)}")


def current_versions(*, root: Path = ROOT) -> dict[str, str]:
    return {
        source: current_version(source, root=root)
        for source in ("house_xml", "congress_gov", "senate_page", "mods")
    }


DEFAULT_PARSER_VERSION = "appearance-records-v2"


def normalize_name_key(name: str | None) -> str:
    """Normalize a witness name: NFKC -> casefold -> drop punctuation (`P*`) -> collapse whitespace."""
    if not name or not isinstance(name, str):
        return ""
    norm = unicodedata.normalize("NFKC", name).casefold()
    no_punct = "".join(ch for ch in norm if not unicodedata.category(ch).startswith("P"))
    return " ".join(no_punct.split())


def compute_name_key(name: str | None, position_1based: int | None = None) -> str | None:
    """Return normalized `name_key`, or `None` when unnamed/empty ([[PHASE-2]] §1.3)."""
    if position_1based is not None and position_1based < 1:
        raise ValueError(f"position_1based must be >= 1, got {position_1based}")
    key = normalize_name_key(name)
    return key if key else None


def resolve_document_url(href: str | None, base_url: str, declared_base: str | None = None) -> str | None:
    """Resolve a witness document link against an optional declared base and source URL ([[DATA-MODEL]] §7.2)."""
    if not href or not isinstance(href, str):
        return None
    cleaned = href.strip()
    if not cleaned:
        return None
    effective_base = urljoin(base_url, declared_base.strip()) if declared_base and declared_base.strip() else base_url
    return urljoin(effective_base, cleaned)


def _opt_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _opt_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if not s:
        return None
    if re.fullmatch(r"-?[0-9]+", s):
        return int(s)
    return None


def _opt_bool(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("true", "yes", "y", "1"):
        return True
    if s in ("false", "no", "n", "0"):
        return False
    return None


def _clean_links(links: Iterable[Any] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in links or ():
        href = raw.get("url") if isinstance(raw, Mapping) else raw
        s = _opt_str(href)
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    return cleaned


def preserve_appearances(
    raw_appearances: Sequence[Mapping[str, Any]],
    *,
    default_source: str = "occurrence",
) -> list[dict[str, Any]]:
    """Normalize appearance occurrence fields while preserving every occurrence in source order."""
    preserved: list[dict[str, Any]] = []
    seen_locators: set[str] = set()
    for pos, item in enumerate(raw_appearances, start=1):
        name_val = _opt_str(item.get("name"))
        raw_nk = _opt_str(item.get("name_key"))
        if raw_nk and not raw_nk.startswith("#"):
            name_key = normalize_name_key(raw_nk) or raw_nk
        else:
            name_key = compute_name_key(name_val)
        loc = _opt_str(item.get("source_locator")) or f"{default_source}:witness[{pos}]"
        if loc in seen_locators:
            loc = f"{loc}@{pos}"
        seen_locators.add(loc)
        raw_links = item.get("document_links")
        if raw_links is None:
            raw_links = item.get("document_urls")
        doc_links = _clean_links(raw_links)
        kind = _opt_str(item.get("witness_type"))
        # The House and Congress.gov repeat unfilled slots as witness names. GovInfo
        # also prints headings as people. Retain each occurrence and its evidence,
        # but keep the same exclusion from person resolution as other record material.
        if witness_label(name_val):
            kind = "record_material"
        preserved.append(
            {
                "source_locator": loc,
                "name_key": name_key,
                "name": name_val,
                "honorific": _opt_str(item.get("honorific")),
                "given": _opt_str(item.get("given")),
                "middle": _opt_str(item.get("middle")),
                "family": _opt_str(item.get("family")),
                "suffix": _opt_str(item.get("suffix")),
                "position": _opt_str(item.get("position")),
                "organization": _opt_str(item.get("organization")),
                "on_behalf_of": _opt_str(item.get("on_behalf_of")),
                "location": _opt_str(item.get("location")),
                "panel": _opt_str(item.get("panel")),
                "panel_order": _opt_int(item.get("panel_order")),
                "display_order": _opt_int(item.get("display_order")) or pos,
                "witness_type": kind,
                "testified": _opt_bool(item.get("testified")),
                "bioguide_id": _opt_str(item.get("bioguide_id")),
                "document_links": doc_links,
                "rank": _opt_str(item.get("rank")),
                "credentials": _opt_str(item.get("credentials")),
            }
        )
    return preserved


# Backward-compatible alias that now preserves all source occurrences per PHASE-2 §1.3 / GB5.
deduplicate_appearances = preserve_appearances


def extract_house_xml_observation(
    payload: bytes | str | HouseWitnessListXML,
    *,
    event_id: int | str | None = None,
) -> dict[str, Any]:
    """Extract context-free observation metadata and appearances from a `docs.house.gov` `<witness-list>` XML body."""
    explicit_event_id = _opt_int(strip_house_meeting_prefix(str(event_id)) if event_id is not None else None)
    if isinstance(payload, HouseWitnessListXML):
        root = payload
    else:
        raw_bytes = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        if not raw_bytes.strip():
            return {
                "event_id": explicit_event_id,
                "package_id": None,
                "declared_base": None,
                "collection_state": "unrecognized",
                "appearances": [],
            }
        xml_root = parse_xml_with_repairs(raw_bytes).root
        try:
            root = parse_house_witnesses(xml_root)
        except ValueError:
            if xml_root.tag == "committee-meeting":
                raw_mid = (xml_root.get("meeting-id") or "").strip()
                resolved_eid = _opt_int(strip_house_meeting_prefix(raw_mid)) or explicit_event_id
                return {
                    "event_id": resolved_eid,
                    "package_id": None,
                    "declared_base": None,
                    "collection_state": "absent",
                    "appearances": [],
                }
            return {
                "event_id": explicit_event_id,
                "package_id": None,
                "declared_base": None,
                "collection_state": "unrecognized",
                "appearances": [],
            }

    raw_meeting_id = (root.get("meeting-id") or "").strip()
    resolved_event_id = _opt_int(strip_house_meeting_prefix(raw_meeting_id)) or explicit_event_id

    if root.tag != "witness-list" or not active(root):
        return {
            "event_id": resolved_event_id,
            "package_id": None,
            "declared_base": None,
            "collection_state": "absent",
            "appearances": [],
        }

    panels = [p for p in root.findall("panel") if active(p)]
    panels.sort(key=lambda p: number(p.get("sort-order", "")))

    raw_rows: list[dict[str, Any]] = []
    for p_idx, panel in enumerate(panels, start=1):
        panel_sort_raw = (panel.get("sort-order") or "").strip()
        panel_label = _opt_str(panel.get("panel-name")) or _opt_str(panel_sort_raw)
        panel_order = int(panel_sort_raw) if panel_sort_raw.isdigit() else p_idx

        witness_elems = [w for w in panel.findall("witness") if active(w)]
        for w_idx, w_elem in enumerate(witness_elems, start=1):
            w_name_elem = w_elem.find("witness-name")
            name_node = w_name_elem if w_name_elem is not None else w_elem
            name_parts = {field: value(name_node, tag) for field, tag in NAME}
            full_name = clean_text(" ".join(v for v in name_parts.values() if v)) or None

            split_rc = split_rank_and_credentials(
                full_name,
                honorific=_opt_str(name_parts.get("honorific")),
                given=_opt_str(name_parts.get("first")),
                family=_opt_str(name_parts.get("last")),
                suffix=_opt_str(name_parts.get("suffix")),
                retired=_opt_str(name_parts.get("retired")),
                strip_civil_from_name=True,
            )
            full_name = _opt_str(split_rc["name"])
            honorific = _opt_str(split_rc["honorific"])
            rank = _opt_str(split_rc["rank"])
            credentials = _opt_str(split_rc["credentials"])
            given = _opt_str(split_rc["given"])
            middle = _opt_str(name_parts.get("middle"))
            family = _opt_str(split_rc["family"])
            suffix = _opt_str(split_rc["suffix"])

            raw_pos = _opt_str(value(w_elem, "position") or value(w_elem, "title"))
            position, credentials = peel_leading_position_credentials(raw_pos, credentials)
            organization = _opt_str(value(w_elem, "organization"))
            on_behalf_of = _opt_str(value(w_elem, "behalf-of") or value(w_elem, "on-behalf-of"))

            loc_elem = w_elem.find("witness-location")
            if loc_elem is not None:
                loc_parts = [value(loc_elem, t) for t in ("city", "state", "country")]
                loc_parts = [p for p in loc_parts if p]
                location = ", ".join(loc_parts) if loc_parts else _opt_str(value(w_elem, "location"))
            else:
                location = _opt_str(value(w_elem, "location") or value(w_elem, "city"))

            disp_raw = (w_elem.get("display-order") or value(w_elem, "display-order") or "").strip()
            display_order = int(disp_raw) if disp_raw.isdigit() else w_idx

            witness_type = _opt_str(w_elem.get("witness-type") or value(w_elem, "witness-type"))
            # The House records oath-taking separately from speaking on this listing.
            testimony = w_elem.get("testified") or value(w_elem, "testified")
            testified = False if testimony == "No, but took Oath" else _opt_bool(testimony)
            bioguide_id = _opt_str(
                w_elem.get("bioguideID")
                or w_elem.get("bioguide-id")
                or value(w_elem, "bioguideID")
                or value(w_elem, "bioguide-id")
            )

            doc_links: list[str] = []
            w_docs_container = w_elem.find("witness-documents")
            doc_elems = (
                w_docs_container.findall("witness-document")
                if w_docs_container is not None
                else w_elem.findall("witness-document")
            )
            for doc_elem in doc_elems:
                if not active(doc_elem):
                    continue
                files_container = doc_elem.find("files")
                file_elems = (
                    files_container.findall("file")
                    if files_container is not None
                    else doc_elem.findall("file")
                )
                for f_elem in file_elems:
                    if not active(f_elem):
                        continue
                    raw_href = _opt_str(f_elem.get("doc-url") or f_elem.get("url") or (f_elem.text or ""))
                    if raw_href and raw_href not in doc_links:
                        doc_links.append(raw_href)

            w_id = _opt_str(w_elem.get("id") or w_elem.get("witness-id"))
            locator = f"house_xml:id[{w_id}]" if w_id else f"house_xml:panel[{p_idx}]/witness[{w_idx}]"
            raw_rows.append(
                {
                    "source_locator": locator,
                    "name": full_name,
                    "honorific": honorific,
                    "rank": rank,
                    "credentials": credentials,
                    "given": given,
                    "middle": middle,
                    "family": family,
                    "suffix": suffix,
                    "position": position,
                    "organization": organization,
                    "on_behalf_of": on_behalf_of,
                    "location": location,
                    "panel": panel_label,
                    "panel_order": panel_order,
                    "display_order": display_order,
                    "witness_type": witness_type,
                    "testified": testified,
                    "bioguide_id": bioguide_id,
                    "document_links": doc_links,
                }
            )

    appearances = preserve_appearances(raw_rows, default_source="house_xml")
    return {
        "event_id": resolved_event_id,
        "package_id": None,
        "declared_base": None,
        "collection_state": "present" if appearances else "empty",
        "appearances": appearances,
        # When the list was made: an empty list made before its hearing is a placeholder (111420), not a
        # statement that no one testified.
        "created": _opt_str(root.get("create-date")),
    }


def extract_house_xml_appearances(
    payload: bytes | str | HouseWitnessListXML,
    *,
    source_url: str | None = None,
    event_id: int | str | None = None,
) -> list[dict[str, Any]]:
    """Extract appearances from a `docs.house.gov` `<witness-list>` XML body."""
    del source_url
    return extract_house_xml_observation(payload, event_id=event_id)["appearances"]


def extract_congress_gov_observation(
    payload: bytes | str | Mapping[str, Any] | CommitteeMeeting,
    *,
    event_id: int | str | None = None,
) -> dict[str, Any]:
    """Extract context-free observation metadata and appearances from a Congress.gov meeting payload."""
    explicit_event_id = _opt_int(event_id)
    try:
        unwrapped = unwrap_congress_gov_payload(payload, allow_list_page=False)
    except Exception:
        return {
            "event_id": explicit_event_id,
            "package_id": None,
            "declared_base": None,
            "collection_state": "unrecognized",
            "appearances": [],
        }
    if not unwrapped:
        return {
            "event_id": explicit_event_id,
            "package_id": None,
            "declared_base": None,
            "collection_state": "absent",
            "appearances": [],
        }
    meeting_dict = unwrapped[0]
    resolved_event_id = _opt_int(meeting_dict.get("eventId") or meeting_dict.get("event_id")) or explicit_event_id

    if "witnesses" not in meeting_dict or meeting_dict.get("witnesses") is None:
        return {
            "event_id": resolved_event_id,
            "package_id": None,
            "declared_base": None,
            "collection_state": "absent",
            "appearances": [],
        }

    witness_list = meeting_dict.get("witnesses")
    if not isinstance(witness_list, Sequence) or isinstance(witness_list, (str, bytes)):
        return {
            "event_id": resolved_event_id,
            "package_id": None,
            "declared_base": None,
            "collection_state": "unrecognized",
            "appearances": [],
        }

    raw_rows: list[dict[str, Any]] = []
    for idx, w in enumerate(witness_list, start=1):
        if not isinstance(w, Mapping):
            continue
        w_name = _opt_str(w.get("name"))
        w_pos = _opt_str(w.get("position") or w.get("title"))
        w_org = _opt_str(w.get("organization"))
        w_behalf = _opt_str(w.get("onBehalfOf") or w.get("on_behalf_of"))
        w_loc = _opt_str(w.get("location"))
        w_panel = _opt_str(w.get("panel"))
        w_panel_order = _opt_int(w.get("panelOrder") or w.get("panel_order"))
        w_disp_order = _opt_int(w.get("displayOrder") or w.get("display_order")) or idx
        w_type = _opt_str(w.get("witnessType") or w.get("witness_type") or w.get("type"))
        w_testified = _opt_bool(w.get("testified"))
        w_bioguide = _opt_str(w.get("bioguideId") or w.get("bioguide_id") or w.get("bioguideID"))

        doc_links = _clean_links(w.get("document_links") or w.get("document_urls") or w.get("documents"))
        split_rc = split_rank_and_credentials(
            w_name,
            honorific=_opt_str(w.get("honorific")),
            given=_opt_str(w.get("given") or w.get("firstName")),
            family=_opt_str(w.get("family") or w.get("lastName")),
            suffix=_opt_str(w.get("suffix")),
            strip_civil_from_name=True,
        )
        w_creds = _opt_str(w.get("credentials")) or _opt_str(split_rc["credentials"])
        w_pos, w_creds = peel_leading_position_credentials(w_pos, w_creds)

        raw_rows.append(
            {
                "source_locator": _opt_str(w.get("source_locator")) or f"congress_gov:witness[{idx}]",
                "name": _opt_str(split_rc["name"]),
                "honorific": _opt_str(split_rc["honorific"]),
                "rank": _opt_str(w.get("rank")) or _opt_str(split_rc["rank"]),
                "credentials": w_creds,
                "given": _opt_str(split_rc["given"]),
                "middle": _opt_str(w.get("middle") or w.get("middleName")),
                "family": _opt_str(split_rc["family"]),
                "suffix": _opt_str(split_rc["suffix"]),
                "position": w_pos,
                "organization": w_org,
                "on_behalf_of": w_behalf,
                "location": w_loc,
                "panel": w_panel,
                "panel_order": w_panel_order,
                "display_order": w_disp_order,
                "witness_type": w_type,
                "testified": w_testified,
                "bioguide_id": w_bioguide,
                "document_links": doc_links,
            }
        )

    appearances = preserve_appearances(raw_rows, default_source="congress_gov")
    return {
        "event_id": resolved_event_id,
        "package_id": None,
        "declared_base": None,
        "collection_state": "present" if appearances else ("unrecognized" if witness_list else "empty"),
        "appearances": appearances,
    }


def extract_congress_gov_appearances(
    payload: bytes | str | Mapping[str, Any] | CommitteeMeeting,
    *,
    source_url: str | None = None,
    event_id: int | str | None = None,
) -> list[dict[str, Any]]:
    """Extract appearances from a Congress.gov meeting detail body or inline receipt record."""
    del source_url
    return extract_congress_gov_observation(payload, event_id=event_id)["appearances"]


def _extract_declared_base(html_text: str) -> str | None:
    """Extract literal `<base href='...'>` from HTML if present."""
    try:
        root = lhtml.fromstring(html_text)
    except Exception:
        return None
    for b in root.xpath("//base[@href]"):
        href = _opt_str(b.get("href"))
        if href:
            return href
    return None


def _fallback_senate_cards(html_text: str) -> list[dict[str, Any]]:
    """Fallback witness card parser for generic `<div/li class='...witness...'>` structures."""
    try:
        root = lhtml.fromstring(html_text)
    except Exception:
        return []
    cards = root.xpath(
        '//*[contains(concat(" ", normalize-space(@class), " "), " witness ") '
        'or contains(normalize-space(@class), "witness-card") '
        'or contains(normalize-space(@class), "witness_card") '
        'or contains(normalize-space(@class), "witness-item")]'
    )
    rows: list[dict[str, Any]] = []
    for idx, card in enumerate(cards, start=1):
        name_nodes = card.xpath(
            './/*[contains(@class, "name") or contains(@class, "title") or self::h3 or self::h4 or self::strong]'
        )
        raw_name = clean_text(name_nodes[0].text_content()) if name_nodes else None
        pos_nodes = card.xpath('.//*[contains(@class, "position") or contains(@class, "role") or contains(@class, "title")]')
        pos_val = None
        for pn in pos_nodes:
            candidate = clean_text(pn.text_content())
            if candidate and candidate != raw_name:
                pos_val = candidate
                break
        org_nodes = card.xpath('.//*[contains(@class, "org") or contains(@class, "affiliation")]')
        org_val = clean_text(org_nodes[0].text_content()) if org_nodes else None
        loc_nodes = card.xpath('.//*[contains(@class, "location") or contains(@class, "locality")]')
        loc_val = clean_text(loc_nodes[0].text_content()) if loc_nodes else None

        doc_links: list[str] = []
        for a in card.xpath(".//a[@href]"):
            raw_href = _opt_str(a.get("href"))
            if raw_href and raw_href not in doc_links:
                doc_links.append(raw_href)

        split_rc = split_rank_and_credentials(raw_name, strip_civil_from_name=True)
        pos_val, fb_creds = peel_leading_position_credentials(pos_val, _opt_str(split_rc["credentials"]))
        rows.append(
            {
                "source_locator": f"senate_page:card[{idx}]",
                "name": _opt_str(split_rc["name"]) or raw_name,
                "honorific": _opt_str(split_rc["honorific"]),
                "rank": _opt_str(split_rc["rank"]),
                "credentials": fb_creds,
                "position": pos_val,
                "organization": org_val,
                "location": loc_val,
                "display_order": idx,
                "document_links": doc_links,
            }
        )
    return rows


def _classify_senate_empty_state(html_text: str) -> str:
    """Classify a zero-witness Senate HTML page as `empty`, `absent`, or `unrecognized`."""
    try:
        root = lhtml.fromstring(html_text)
    except Exception:
        return "unrecognized"

    if re.search(r"\bwitness(?:es|\s+list)?\s*:\s*(?:none|n/a|no\s+witnesses)\b", html_text, re.IGNORECASE):
        return "empty"

    containers = root.xpath(
        '//*[@id="witnesses" or @id="witness-list" '
        'or contains(normalize-space(@class), "witness-list") '
        'or contains(normalize-space(@class), "witnesses-container")]'
    )
    for c in containers:
        txt = clean_text(c.text_content() or "").lower()
        if not txt or txt in ("witnesses", "witness list", "none", "no witnesses"):
            return "empty"
        return "unrecognized"

    headings = root.xpath("//h1 | //h2 | //h3 | //h4")
    for h in headings:
        htxt = clean_text(h.text_content() or "").lower().rstrip(":")
        if htxt in ("witnesses", "witness list"):
            sibs = [s for s in h.itersiblings() if clean_text(s.text_content() or "")]
            if not sibs:
                return "empty"
            first_sib_txt = clean_text(sibs[0].text_content() or "").lower()
            if first_sib_txt in ("none", "no witnesses"):
                return "empty"
            return "unrecognized"

    # The visible section can contain testimony buttons with an address as
    # their preceding paragraph. That is an unread roster, not an absent one.
    if html_text.lstrip().startswith("<") and any(
        plain_testimony_address(clean_text(anchor.text_content()), line)
        for anchor, line, _ in plain_witness_links(root)
    ):
        return "unrecognized"
    return "absent"


# These two JEC pages give the witness fields on distinct lines. The generic
# link reader joined them to a testimony label or to the next line.
_SENATE_REVIEWED_ROSTER_FIELDS = {
    "Read Ms. Amy Swearer's TestimonyWhen: July": (
        "016db65d9ba38ba1449db5a0b0e4782f7ace62d5473a56931e1d9969ba1bf9d0",
        dict(name="Amy Swearer", honorific="Ms.", position="Legal Fellow",
             organization="The Heritage Foundation", location="Washington, DC"),
    ),
    "Wendy EdelbergDirector": (
        "9198248596289256b7ea359948e438ef4cdc12ad2a939a83a2f3ffa5d5442187",
        dict(name="Wendy Edelberg", honorific="Dr.", position="Director, The Hamilton Project; Senior Fellow in Economic Studies",
             organization="Brookings Institution", location="Washington, DC"),
    ),
}


def extract_senate_page_observation(
    payload: bytes | str | Mapping[str, Any],
) -> dict[str, Any]:
    """Extract context-free observation metadata and appearances from a Senate committee hearing page."""
    explicit_state: str | None = None
    explicit_base: str | None = None

    if isinstance(payload, Mapping):
        explicit_state = _opt_str(payload.get("collection_state"))
        explicit_base = _opt_str(payload.get("declared_base"))
        if isinstance(payload.get("raw_html"), Mapping):
            from ..retention.body_files import content_bytes

            html_text = content_bytes(payload["raw_html"]).decode("utf-8", "replace")
        elif isinstance(payload.get("html"), str):
            html_text = payload["html"]
        elif isinstance(payload.get("witnesses"), Sequence) and not isinstance(
            payload.get("witnesses"), (str, bytes, bytearray)
        ):
            raw_witnesses = list(payload.get("witnesses") or ())
            raw_rows: list[dict[str, Any]] = []
            for idx, w in enumerate(raw_witnesses, start=1):
                if isinstance(w, Mapping):
                    w_name = _opt_str(w.get("name"))
                    if not w_name:
                        continue
                    doc_links = _clean_links(w.get("document_links") or w.get("document_urls") or w.get("documents"))
                    raw_rows.append(
                        {
                            "source_locator": _opt_str(w.get("source_locator")) or f"senate_page:witness[{idx}]",
                            "name": w_name,
                            "honorific": _opt_str(w.get("honorific")),
                            "rank": _opt_str(w.get("rank")),
                            "credentials": _opt_str(w.get("credentials")),
                            "position": _opt_str(w.get("position") or w.get("title")),
                            "organization": _opt_str(w.get("organization")),
                            "location": _opt_str(w.get("location")),
                            "panel": _opt_str(w.get("panel")),
                            "display_order": _opt_int(w.get("display_order")) or idx,
                            "document_links": doc_links,
                        }
                    )
            appearances = preserve_appearances(raw_rows, default_source="senate_page")
            return {
                "event_id": None,
                "package_id": None,
                "declared_base": explicit_base,
                "collection_state": explicit_state
                or ("present" if appearances else ("unrecognized" if raw_witnesses else "empty")),
                "appearances": appearances,
            }
        else:
            return {
                "event_id": None,
                "package_id": None,
                "declared_base": explicit_base,
                "collection_state": explicit_state or "absent",
                "appearances": [],
            }
    elif isinstance(payload, (bytes, bytearray, memoryview)):
        html_text = bytes(payload).decode("utf-8", "replace")
    elif isinstance(payload, str):
        html_text = payload
    else:
        raise TypeError(f"Unsupported senate_page payload type: {type(payload)!r}")

    if not html_text.strip():
        return {
            "event_id": None,
            "package_id": None,
            "declared_base": explicit_base,
            "collection_state": explicit_state or "unrecognized",
            "appearances": [],
        }

    declared_base = explicit_base or _extract_declared_base(html_text)
    people = senate_witness_occurrences(html_text, plain=True, exclude_address_fallback=True, qualify_roster=True)
    if people:
        if len(people) == 1 and (reviewed := _SENATE_REVIEWED_ROSTER_FIELDS.get(people[0]["name"])):
            if sha256(html_text.encode()).hexdigest() == reviewed[0]:
                people[0].update(reviewed[1])
        # The reviewed Commerce page names McCullough in both the testimony
        # card and the linked vita. Bind that association to this source body.
        vita_url = "http://www.mresearch.com/wp-content/uploads/20200723-Robert-McCullough-Longform-Vita.pdf"
        if (vita_url in html_text and sha256(html_text.encode()).hexdigest()
                == "b973ea07bb808a91231cb5f549afe6596d489dd12e3cb031cf01aa791113c762"):
            testimony_url = ("https://www.commerce.senate.gov/wp-content/uploads/meetings/"
                             "5D9FF420-4819-4644-82B0-8B680366DFFA/McCullough%20Testimony.pdf")
            testimony = next(row for row in people if testimony_url in row["document_links"])
            vita = next(row for row in people if vita_url in row["document_links"])
            testimony["document_links"].append(vita_url)
            vita["related_file"] = True
        raw_rows = []
        for idx, p in enumerate(people):
            raw_rows.append(
                {
                    "source_locator": p.get("source_locator") or f"senate_page:witness[{idx + 1}]",
                    "name": _opt_str(p.get("name")),
                    "honorific": _opt_str(p.get("honorific")),
                    "rank": _opt_str(p.get("rank")),
                    "credentials": _opt_str(p.get("credentials")),
                    "position": _opt_str(p.get("position")),
                    "organization": _opt_str(p.get("organization")),
                    "location": _opt_str(p.get("location")),
                    "panel": _opt_str(p.get("panel")),
                    "display_order": idx + 1,
                    "witness_type": ("directory_evidence" if "hearing_urls" in p else
                                     "record_material" if p.get("related_file") else p.get("witness_type")),
                    # Directory cards link to hearing pages. The model separates those links
                    # from witness documents using the explicit occurrence type.
                    "document_links": list(p.get("hearing_urls", p.get("document_links")) or ()),
                }
            )
        appearances = preserve_appearances(raw_rows, default_source="senate_page")
        return {
            "event_id": None,
            "package_id": None,
            "declared_base": declared_base,
            "collection_state": explicit_state or "present",
            "appearances": appearances,
        }

    fallback_rows = _fallback_senate_cards(html_text)
    appearances = preserve_appearances(fallback_rows, default_source="senate_page")
    state = explicit_state or ("present" if appearances else _classify_senate_empty_state(html_text))
    return {
        "event_id": None,
        "package_id": None,
        "declared_base": declared_base,
        "collection_state": state,
        "appearances": appearances,
    }


def extract_senate_page_appearances(
    payload: bytes | str | Mapping[str, Any],
    *,
    source_url: str | None = None,
) -> list[dict[str, Any]]:
    """Extract appearances and card-scoped `document_links` from a Senate committee hearing page."""
    del source_url
    return extract_senate_page_observation(payload)["appearances"]


_PACKAGE_ID_IN_URL_RE = re.compile(r"\b(CHRG-\d+[hsj]hrg\d+)\b", re.IGNORECASE)


# One reader of a Member's style, both chambers, with or without the article: "a U.S. Senator from", "U.S. Senator
# from", "a Senator from", "a Representative in Congress from", "U.S. Representative in Congress from", "U.S.
# Representative from", "a Delegate in Congress from", "Resident Commissioner", "Congressman", "Member of Congress"
# (round 7). "State Senator from", "a representative from the X Association" are no Member's.
_MEMBER_STYLE = re.compile(
    r"\b(?:(?:a |the )?(?:(?:u\.\s?s\.|united states)\s+)?representative\s+in\s+congress"
    r"|(?:u\.\s?s\.|united states)\s+representative\s+from|a\s+delegate\s+(?:in\s+congress\s+)?from"
    r"|delegate\s+in\s+congress\s+from|resident\s+commissioner|congress(?:man|woman)\b"
    r"|united\s+states\s+house\s+of\s+representatives|member\s+of\s+congress"
    r"|(?:\ba\s+|\bthe\s+|(?:u\.\s?s\.|united\s+states)\s+)senator\s+from)", re.I)
# The styles read before round 7 (no "U.S."), for which a prepared statement alone still makes a Member's statement.
# For the styles read since, a prepared statement waits for the hearing transcript to say whether the Member
# testified (owner decision 2026-11-10, "Transcripts decide in the rule"); a line that names a submission does not.
_MEMBER_STATEMENT = re.compile(
    r"\b(?:a representative in congress|a delegate (?:in congress )?from|resident commissioner|congress(?:man|woman)\b"
    r"|united states house of representatives|member of congress|a (?:united states )?senator from)", re.I)
# Explicit record entries only (red-f3): something submitted for the record by someone who did not testify. A
# witness's own entries, their prepared statement or their answers to submitted questions, mark that they
# testified (D4 gate); a name a parser cannot read is not evidence of a statement.
_RECORD_ENTRY = re.compile(
    r"\b(?:statements? (?:for|submitted for) the record|submitted for the record|submissions? (?:for|to) the record"
    r"|(?:statements?|letters?|information|materials?|testimony) submitted by|prepared statement only"
    r"|letters? (?:dated|from|to|of|submitted|regarding|re\b|in support|on behalf))", re.I)
# A Member's statement: a Member's line that names a prepared statement or a submission. A Member who appears,
# or gives an oral statement, is a witness (red-f3). A submission is also the document the line names after the
# Member's style ("Courtney, Hon. Joe, a Representative in Congress from the State of Connecticut: Hartford Courant
# article: ...", "...: May 2008 Executive Summary ...", "..., letter, dated Sept. 3, 2014"; round 5).
_STATEMENT_WORD = re.compile(r"\b(?:prepared|written) statements?\b", re.I)
_MEMBER_SUBMISSION = re.compile(
    r"\b(?:articles?|(?:executive )?summary|letters?|reports?|editorials?|op-eds?|memorand(?:um|a)|press releases?"
    r"|submitted|on behalf of)\b", re.I)
# A line that says the person testified or was the nominee is a witness whatever else it says.
_TESTIFIED_WORDS = re.compile(r"\b(?:testimony|testified|nominee|nominated)\b", re.I)
# ...unless the line opens with a record entry's own marker ("Letter from the nominee to the Office of General
# Counsel", "Submittals for the record: ... and the testimony of ..."), or is GPO's note that an item "has been
# retained in committee files": then it names the entry, and later words describe its contents. Responses to
# questions are an entry when the line names who asked ("submitted by: Hon. Jon Tester") and the asker rule
# (_mods_askers_named) names no Member on it.
_RECORD_OPENING = re.compile(
    r"^\W*(?:letters?\b|(?:additional |supplemental )?(?:information|material|materials|submissions?|submittals?|(?:oral )?comments)"
    r"(?: (?:presented|submitted))? for the record\b|additional (?:information|materials?|submissions?)\b|articles? by\b"
    r"|responses? to [^.]*?questions[^.]*?\b(?:by|from)\b)", re.I)
_WITNESS_HEADING = re.compile(r"^\W*(?:opening )?statements?\b", re.I)
# GPO's note that an item has been retained, when it is the line's opening and no name follows it.
_RETAINED_IN_FILES = re.compile(r"^\W*[^\\]*?\b(?:has|have|are) been retained in (?:committee|the files)", re.I)
# A line read as an organization alone that ends in a document of its own ("Paralyzed Veterans of America,
# statement", "National Restaurant Association, letter, dated Sept. 8, 2014", "Federalist Society, Washington,
# D.C., paper") is that organization's submission for the record (ct-3aap). A person's line ending the same way
# ("Coston, James E., Attorney, Chicago, IL, prepared statement") is their own entry, so this reads only lines
# with no name.
_MODS_ORGANIZATION_DOCUMENT = re.compile(
    r"(?:,\s*(?:prepared |submitted )?(?:statement|letter|memorandum|article|paper|report|resolution)s?(?: and attachments?)?"
    r"(?:,\s*dated\b[^,]*(?:,\s*\d{4})?)?\s*$"
    r"|^\W*(?:prepared |written |submitted )?statements?\s+(?:of|by|from)\b)", re.I)
# Questions for the record (owner decisions 2026-11-10). A Member who asked questions for the record, or asked
# during the hearing for information, did not testify: each Member a contents line names as an asker is a
# record_material row of that line, named as the line prints them ("Grassley" when it prints only that), in printed
# order. A line names askers in four places (_mods_askers_named):
#   - after a heading's "from", "by" or "of", wherever the heading stands in the line ("Responses to additional
#     questions from: Senators Boxer and Carper", "Response to request arising during the hearing by: Hon. Jon
#     Tester.....29,30 Hon. Mazie K. Hirono", "Questions from Hon. Richard Blumenthal to Justin Brookman, ...",
#     "Responses to questions for the record from Hon. Don Young, a Representative in Congress from ...");
#   - before ", questions submitted for the record to:" ("Chairwoman Foxx, questions submitted for the record to:");
#   - alone, on a line under such a heading or under a line of askers ("Specter, Hon. Arlen");
#   - alone with no heading, when the line names two Members or more ("Senators Warner, Cotton, Tillis, and Jones",
#     "Hon. Jon Tester.....22,32 Hon. Roland W. Burris": one person's own entry never names two Members), or one
#     by a chamber or committee title with page numbers ("Senator Graham..........23,").
# A name is a Member's only by the print's own record (_mods_member): a chamber title ("Senator", "Senators",
# "Representative", "Delegate"), the House style after the name ("a Representative in Congress from ...", "of
# Missouri"), a committee title ("Chairman", "Ranking Member") under a question heading, or the family name (and
# the given name's initial, when printed) of one of the print's <congMember> entries. "Hon." is any official's
# ("Hon. Gene L. Dodaro"), and a Member's own paged entry prints it too ("Honorable Jim Bunning.....1,"), so it makes a
# Member only beside one: a "Hon." name in a heading's list (that line's, or the lines under it) is a Member when the
# print's <congMember> list confirms another name of the same list (owner decision 2026-11-10, "use the rule": the
# Veterans' Affairs prints omit Rockefeller, Jeffords, Manchin and Sanders). The answerer after "to" or "for" is never
# in the list ("... from Hon. Richard Burr to Hon. William P. Greene, Jr., Chief Judge"). A line naming anyone else the
# record does not make a Member is read as the other rules read it.
# What else the line prints keeps its reading (a witness's entry before or after the askers, a document run into the
# heading) and the askers follow it. The answerer the line names ("... to Caitlin Thompson, Ph.D", "for Mr.
# Martynuska from", "questions submitted for the record to: Dr. Rue") keeps or gains a row of their own beside the
# askers (owner decision 2026-11-10, "show both the asker and the answerer"). So does the official a written-answer
# line names ("Submitted questions: Avalos, Hon. Edward M", "Responses by Robert Raben, ...", "Answers from Caroline
# Beteta, ..."). An answerer with a testimony row of their own in the print is typed as that row; one with none
# answered only in writing, a statement for the record (owner decision 2026-11-10, round 6); never record material.
_MODS_WRITTEN_ANSWER = re.compile(
    r"^\W*(?:submitted questions:\s"
    r"|(?:responses?|answers?)\s+(?:by|from)\s+(?=[A-Z])"
    r"|answers? to (?:submitted |additional )?questions(?:\s*\\\*\\|\s*,)\s*"
    r"|responses? to (?:(?:submitted |additional |written )?questions|question submitted for the record)\s+by\s+(?=[A-Z]))",
    re.I,
)
_MODS_HON = r"(?:The Honorable|Honorable|Hon\.)"
_MODS_CHAMBER_TITLE = r"(?:Senator|Sen\.|Representative|Rep\.|Congress(?:man|woman)|Delegate)"
_MODS_COMMITTEE_TITLE = r"(?:Chairman|Chairwoman|Ranking Member)"
# A name word is capitalised, never a title, and takes a period only as an initial or abbreviation ("K.", "Jr."),
# never the first dot of a leader ("Murray......45,").
_MODS_NAME_WORD = (rf"(?!(?:{_MODS_HON}|{_MODS_CHAMBER_TITLE}|{_MODS_COMMITTEE_TITLE}|Senators|Representatives)(?!\w))"
                   r"[A-Z][\w'’-]*(?:\.(?!\.))?")
_MODS_MENTION = re.compile(
    rf"(?P<plural>Senators|Representatives)\s+(?P<list>{_MODS_NAME_WORD}(?:\s+{_MODS_NAME_WORD})?"
    rf"(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_MODS_NAME_WORD}(?:\s+{_MODS_NAME_WORD})?)*)"
    rf"|(?:(?P<committee>{_MODS_COMMITTEE_TITLE})|(?P<title>{_MODS_HON}|{_MODS_CHAMBER_TITLE}))\s+"
    rf"(?P<name>{_MODS_NAME_WORD}(?:\s+{_MODS_NAME_WORD}){{0,4}})"
    rf"|(?P<surname>{_MODS_NAME_WORD}(?:\s+{_MODS_NAME_WORD})?),\s+(?:Hon\.|Honorable)\s+"
    rf"(?P<given>{_MODS_NAME_WORD}(?:\s+{_MODS_NAME_WORD}){{0,2}})")
_MODS_PLACE_WORD = rf"(?!{_MODS_HON})[A-Z](?:[\w'’-]|\.(?=[A-Z]))*(?:\.(?!\.))?"  # "Columbia", "D.C.", not "Hon."
_MODS_MEMBER_STYLE = re.compile(
    r",?\s+(?:a (?P<congress>Representative|Delegate|Resident Commissioner|Senator) in Congress from|of)\s+"
    rf"(?P<place>(?:the )?(?:State of |Commonwealth of )?{_MODS_PLACE_WORD}(?:\s+(?:of\s+)?{_MODS_PLACE_WORD}){{0,3}})")
_MODS_PAGES = re.compile(r"\s*\.{2,}\s*[\d,\s-]*")
_MODS_MENTION_GAP = re.compile(r"\s*\.{2,}\s*[\d,\s-]*|\s*,\s*(?:and\s+)?|\s+and\s+|\s+")
# Who asked: a question or request, then "from", "by" or "of" ("Response to request arising during the hearing by:",
# "Questions for the record for Mr. Martynuska from", "Responses to written questions of:"); its list can open with
# the words that describe it ("the following majority subcommittee members:"). Words before "questions" are the
# heading's only after "Responses to" or in lower case ("additional"), so a name before it stays the line's own.
_MODS_ASKED_BY = re.compile(
    r"(?:\b(?:(?:written|additional|supplemental) )?(?:responses?|answers?) to (?:[\w()-]+ ){0,3}?"
    r"|\b(?:(?-i:[a-z])[\w()-]* ){0,3}?)(?:questions?|requests?)\b(?:(?!\.\.)[^:]){0,80}?\b(?:from|by|of)\b"
    r"\s*:?\s*(?:the following [^:]*:\s*)?", re.I)
_MODS_ASKED_TO = re.compile(r",\s*questions submitted (?:for the record )?to\b\s*:?\s*", re.I)
_MODS_ANSWERER = re.compile(r"\s+(?:to|for)\s")
# The answerer a heading names before its askers ("Questions for the record for Mr. Martynuska from Hon. Lou Barletta").
_MODS_ASKED_FOR = re.compile(r"\bfor\s+(?P<who>(?:Mr|Ms|Mrs|Dr)\.\s+[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)?)\s+(?:from|by)\b")
# One person's name, for reading a list of answerers ("Justin Brookman, Alan Davidson, ..., and Guy ``Bud'' Tribble").
_MODS_PERSON = re.compile(r"(?:(?:Mr|Ms|Mrs|Dr|Hon)\.\s+)?[A-Z][a-z'’-]+(?:\s+(?:[A-Z]\.|[A-Z][a-z'’-]+|``[A-Za-z]+''))*"
                          r"\s+[A-Z][A-Za-z'’-]+")
_MODS_SUFFIX = re.compile(r"(?:\s+(?:[IVX]+|Jr|Sr)\.?)+$")


def _mods_roster(members: Iterable[Any] | None) -> dict[tuple[str, ...], set[str]]:
    """The print's <congMember> entries: each family name, as lower-case words without a suffix, with the first
    letters of the given names its name forms print ("Manchin, Joe, III" and "Joe Manchin III": manchin -> {j})."""
    roster: dict[tuple[str, ...], set[str]] = {}
    for member in members or ():
        names = {n.type: (n.text or "").strip() for n in getattr(member, "names", None) or () if n.text}
        family, _, given = names.get("authority-lnf", "").partition(",")
        family = _MODS_SUFFIX.sub("", family.strip())
        if family:
            initials = roster.setdefault(tuple(family.lower().split()), set())
            for text in (given, names.get("authority-fnf", "")):
                if word := text.strip()[:1]:
                    initials.add(word.upper())
    return roster


def _mods_member(mention: re.Match[str], style: re.Match[str] | None, roster: Mapping[tuple[str, ...], set[str]],
                 asked: bool) -> bool:
    """Does the print's record make this name a Member's (see above)? `asked` says it stands under a question
    heading, where a committee title is a Member's too."""
    if mention["plural"] or mention["title"] and re.fullmatch(_MODS_CHAMBER_TITLE, mention["title"]):
        return True
    if style and (style["congress"] or _MODS_STATE.fullmatch(re.sub(r"^(?:the )?(?:State of |Commonwealth of )?", "",
                                                                    style["place"]))):
        return True
    if mention["committee"] and asked:
        return True
    return _mods_on_roster(mention, roster)


def _mods_hon(mention: re.Match[str]) -> bool:
    """Is this a name printed with "Hon." alone ("Hon. Joe Manchin", "Rockefeller IV, Hon. John D")?"""
    return bool(mention["surname"] or mention["title"] and re.fullmatch(_MODS_HON, mention["title"]))


def _mods_on_roster(mention: re.Match[str], roster: Mapping[tuple[str, ...], set[str]]) -> bool:
    """Is this name's family (and the given name's initial, when printed) one of the print's <congMember> entries?"""
    if mention["plural"]:
        return False
    words = (mention["name"] or f"{mention['given']} {mention['surname']}").split()
    words = _MODS_SUFFIX.sub("", " ".join(words)).split()
    for size in (2, 1):
        family = tuple(word.lower() for word in words[-size:])
        if len(words) >= size and family in roster:
            given = words[:-size]
            return not given or given[0][:1].upper() in roster[family]
    return False


def _mods_mentions(line: str, at: int) -> tuple[list[tuple[re.Match[str], re.Match[str] | None]], int]:
    """Members' names printed one after another from `at`, each with the House style after it, and where the list
    ends (its page numbers included). After the first name, only a titled name continues a line's list: a surname
    first after page numbers opens another entry ("...Senator Smith.....73-77 Sessions, Hon. Jeff, U.S. Senator")."""
    found, pos = [], at
    end = (pages.end() if (pages := _MODS_PAGES.match(line, at)) else at)
    while (mention := _MODS_MENTION.match(line, pos)) and not (found and mention["surname"]):
        style = _MODS_MEMBER_STYLE.match(line, mention.end())
        found.append((mention, style))
        end = (pages.end() if (pages := _MODS_PAGES.match(line, (style or mention).end()))
               else (style or mention).end())
        if not (gap := _MODS_MENTION_GAP.match(line, (style or mention).end())):
            break
        pos = gap.end()
    return found, end


def _mods_asker_text(mention: re.Match[str], style: re.Match[str] | None) -> list[tuple[int, str]]:
    """The text to read for each asker a name stands for, at its printed position, without a committee title
    ("Senators Boxer and Carper" -> "Senator Boxer", "Senator Carper")."""
    if mention["plural"]:
        title = "Senator" if mention["plural"] == "Senators" else "Representative"
        return [(mention.start(), f"{title} {name}")
                for name in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", mention["list"]) if name]
    # The style reads after a comma, as the name parser expects ("Hon. Frank A. LoBiondo of New Jersey").
    text = mention.group() if not mention["committee"] else mention["name"]
    return [(mention.start(), text + (", " + style.group().lstrip(", ") if style else ""))]


def _mods_answerers(text: str) -> list[str]:
    """The text to read for each answerer an answerer's phrase names: a list when every item is a person's name,
    else the phrase as one person with their post ("Hon. William P. Greene, Jr., Chief Judge, U.S. Court of ...")."""
    text = _MODS_PAGES.sub(" ", text).strip(" ,;:")
    parts = [part.strip() for part in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", text) if part.strip()]
    return parts if len(parts) > 1 and all(_MODS_PERSON.fullmatch(part) for part in parts) else [text] if text else []


def _mods_askers_named(line: str, roster: Mapping[tuple[str, ...], set[str]], after_question: int
                       ) -> tuple[list[tuple[int, str]], list[tuple[int, str]], bool, int]:
    """The askers a line names (see above) and the answerers it names, each as (printed position, text to read);
    whether the line prints nothing else (headings, askers, answerers, page numbers); and whether a list of askers may
    continue on the next line (0 no, 1 yes, 2 yes and the print's <congMember> list confirmed a name of it). A line
    naming anyone the print's record does not make a Member names no askers."""
    covered: list[tuple[int, int]] = []  # spans of headings, askers, their page numbers and answerers
    lists: list[tuple[list[tuple[re.Match[str], re.Match[str] | None]], int]] = []  # (names, under a heading)
    answerers: list[tuple[int, str]] = []
    pos, closed = 0, False  # closed: the line's last list ends at its answerer, so no list runs on to the next line
    for head in _MODS_ASKED_BY.finditer(line):
        found, end = _mods_mentions(line, head.end())
        if head.start() < pos or not found and line[end:].strip():
            continue  # a heading inside another's list, or one that names no Member where its askers stand
        if not lists and found:
            before, at = _mods_mentions(line, 0)  # askers printed before the heading ("Hon. Patty Murray....45,47")
            if before and not line[at:head.start()].strip(" ,;"):
                lists.append((before, 0))
                covered.append((0, head.start()))
        lists.append((found, 1))
        covered.append((head.start(), end))
        if found and (who := _MODS_ASKED_FOR.search(line, head.start(), head.end())):
            answerers.append((who.start("who"), who["who"]))
        if closed := bool(answer := _MODS_ANSWERER.match(line, end)):
            end = nxt.start() if (nxt := _MODS_ASKED_BY.search(line, answer.end())) else len(line)
            covered.append((answer.start(), end))
            answerers.append((answer.end(), line[answer.end():end]))
        pos = end
    heading = bool(lists)
    if not heading and (to := _MODS_ASKED_TO.search(line)):
        found, end = _mods_mentions(line, 0)
        if found and not line[end:to.start()].strip(" ,"):
            heading = closed = True
            lists.append((found, 1))
            covered.append((0, len(line)))
            answerers.append((to.end(), line[to.end():]))
    whole, end = ([], 0) if heading else _mods_mentions(line, 0)
    alone = bool(whole) and end == len(line)
    if alone:
        lists.append((whole, after_question))
        covered.append((0, len(line)))
    # A heading's list is confirmed when the print's <congMember> list names one of its names, on this line or on the
    # list's earlier lines; in a confirmed list a "Hon." name is a Member too.
    confirmed = (alone and after_question == 2) or any(
        asked and _mods_on_roster(mention, roster) for found, asked in lists for mention, _ in found)
    askers, members = [], True
    for found, asked in lists:
        for mention, style in found:
            members = members and (_mods_member(mention, style, roster, bool(asked))
                                   or bool(asked) and confirmed and _mods_hon(mention))
            askers += _mods_asker_text(mention, style)
    # A line of names alone is a list of askers under a heading, when it names two Members or more, or when its one
    # Member has a chamber or committee title and page numbers.
    paged = bool(re.search(r"\.{2,}\s*\d", line)) and all(
        mention["committee"] or mention["title"] and not re.fullmatch(_MODS_HON, mention["title"])
        for mention, _ in whole)
    if not members or not (heading or alone and (after_question or len(askers) > 1 or paged)):
        return [], [], False, after_question if alone else 0
    only = not re.search(r"[A-Za-z]", "".join(ch for i, ch in enumerate(line)
                                              if not any(a <= i < b for a, b in covered)))
    return askers, answerers, only, (2 if confirmed else 1) if only and not closed else 0


def mods_entry_kind(line: str, name: str | None, organization: str | None = None) -> str | None:
    """A print's <witness> line is sometimes a record entry (a letter, a submission, questions for the
    record) or a Member's prepared statement, not a witness. Only explicit markers say so; a Member who
    appears (Member Day panels, "Green, Hon. Al") and a nominee or anyone said to testify is a witness.
    The model also treats anyone the meeting's own list names as a witness. The Members a line names as
    askers are typed by _mods_askers_named, not here."""
    line = line or ""
    if _RECORD_OPENING.match(line) or (_RETAINED_IN_FILES.match(line) and not drop_footnote_text(line)):
        # A question heading's opening belongs to the answers it lists, not to the entry run in after it ("Responses to
        # additional questions from: Senator Inhofe ... Sessions, Hon. Jeff, U.S. Senator from ..."): its Member typing
        # keeps the earlier styles until the transcript says who testified.
        style = _MEMBER_STATEMENT if re.match(r"\W*responses? to", line, re.I) else _MEMBER_STYLE
        return "member_statement" if style.search(line) else "statement_for_record"
    organization_document = bool(not name and organization and _MODS_ORGANIZATION_DOCUMENT.search(line))
    # Footnote text that runs into a witness's line says nothing about that witness (green-f4).
    text = drop_footnote_text(line)
    # "to be Director" names a nomination; "to be included in the record" does not (capital follows).
    if _TESTIFIED_WORDS.search(text) or re.search(r"\b[Tt]o be (?:an? |the )?[A-Z]", text):
        return "statement_for_record" if organization_document else None
    member = _MEMBER_STYLE.search(text)
    if member and (_RECORD_ENTRY.search(text) or _MEMBER_SUBMISSION.search(text, member.end())
                   or _STATEMENT_WORD.search(text) and _MEMBER_STATEMENT.search(text)):
        return "member_statement"
    return "statement_for_record" if _RECORD_ENTRY.search(text) or organization_document else None


def mods_committee_facts(doc: ModsDocument) -> dict[str, list[str]]:
    """The committees and their members the print states, root and constituent items (a print in parts states them
    on its items only, CHRG-117hhrg49906), each once in the publisher's order: every <congCommittee> authorityId,
    lower case, and every <congMember> bioGuideId whose role is COMMMEMBER."""
    scopes = (doc.root, *(doc.related_items or ()))
    committees = ((c.authority_id or "").strip().lower() for scope in scopes for c in scope.committees or ())
    members = ((m.bio_guide_id or "").strip() for scope in scopes for m in scope.members or ()
               if (m.role or "").strip().upper() == "COMMMEMBER")
    return {"committees": list(dict.fromkeys(filter(None, committees))),
            "committee_members": list(dict.fromkeys(filter(None, members)))}


def mods_held_dates(doc: ModsDocument) -> list[str]:
    """Every heldDate the print states, root and constituent items, as distinct sorted ISO dates."""
    found = set()
    for scope in (doc.root, *(doc.related_items or ())):
        for value in getattr(scope, "held_dates", None) or ():
            text = (value or "").strip()[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                found.add(text)
    return sorted(found)


_MODS_REPRESENTATIVE = re.compile(r"(?:^|,\s*)on behalf of\s+", re.I)
_MODS_REP_PRINT = re.compile(
    r"[,;:]\s*(?:(?:oral|prepared|written)\s+statements?\b|testimony\b|statement\s+submitted\b)"
    r"|\s+written\s+statements?\s*$"
    r"|,\s*(?:[A-Za-z]+\s+\d{1,2},\s+\d{4},\s*)?submitted\s+for\s+the\s+record\b", re.I,
)
_MODS_REP_COMPANION = re.compile(
    r"[,;]\s*(?:accompanied\s+by|(?:husband|wife|father|mother|son-in-law|daughter)\s+of)\b", re.I,
)
_MODS_REP_ROLE = re.compile(
    r"^(?:and\s+)?(?:(?:former|current|executive|vice|assistant|deputy|clinical)\s+)*"
    r"(?:chair(?:man|woman)?|president|chief|secretary|director)(?=\s|$)", re.I,
)
_MODS_REP_RUNON = re.compile(r"\s+(?:Mr\.|Ms\.|Mrs\.|Dr\.|Hon\.|MG|LTG|COL)\s+[A-Z]|\s+and Owner\b")
_MODS_REP_PERSON_NAME = re.compile(r"[A-Z][A-Za-z]+(?:\s+(?:[A-Z]\.|[A-Z][A-Za-z]+)){1,4}$")


def _mods_representative_value(text: str) -> str | None:
    # Name parsing drops credentials and retirement annotations. Representation
    # must instead keep the represented party's own literal qualifications.
    marker = _MODS_REPRESENTATIVE.search(text)
    if marker is None:
        return None
    value = text[marker.end():].strip()
    ends = [match.start() for rule in (_MODS_REP_PRINT, _MODS_REP_COMPANION)
            if (match := rule.search(value))]
    if ends:
        value = value[:min(ends)]
    title = WITNESS_TITLE.match(re.sub(r"^the ", "The ", value))
    if (_MODS_REP_RUNON.search(value[title.end() if title else 0:])
            or _MODS_REPRESENTATIVE.search(value)):
        return None
    first = value[title.end() if title else 0:].split(",", 1)[0]
    may_represent_person = is_name(first) and (title is not None or _MODS_REP_PERSON_NAME.fullmatch(first))
    if not may_represent_person:
        parts = re.split(r"([,;]\s*)", value)
        for i in range(2, len(parts), 2):
            if _MODS_REP_ROLE.match(parts[i]):
                # A name followed by a role can be a second speaker; the raw
                # occurrence retains that text without assigning it to a party.
                if i >= 4 and _MODS_REP_PERSON_NAME.fullmatch(parts[i - 2]) and is_name(parts[i - 2]):
                    return None
                value = "".join(parts[:i - 1])
                break
    return re.sub(r"\s+", " ", value).rstrip(" ,:") or None


# GPO writes some witness lines organization first ("Vietnam Veterans of America, Richard F. Weidman, Executive
# Director ...", "U.S. Department of Veterans Affairs"), and the name parser then reads the organization as the
# name (ct-rg34). An organization's name ends in one of these words or continues from it ("Department of ...");
# "Council", "Chamber(s)", "Board" and "Trust" are also surnames ("LaVerne Council", "Kevin Chambers"), so they
# count only before "of", "for" or "on" ("Chamber of Commerce").
_MODS_ORGANIZATION_WORD = re.compile(
    r"\b(?:Department|Office|Administration|Agency|Bureau|Service|Commission|Association|Institute|Foundation"
    r"|Federation|Union|League|Society|Coalition|Committee|Center|Legion|Veterans|Project|Fund|Group|Corporation"
    r"|Company|Inc|L\.?L\.?C|L\.?L\.?P|Ltd|Clinic|Hospital|University|College|Organization|Alliance|Network|Program"
    r"|Conference|Authority|Partnership|Corps|Panel|Initiative|Institution|Lab|Laboratory|Museum|Library|School|Academy)s?\b")
# A name that is a sentence ("American Council of Life Insurers given by Stephen E. Rahn", "Testimony before House
# Small Business Committee") or a person run into their post, rank or title ("Robert K. Stumberg Professor of Law
# and Director of Harrison Institute ...", "First Class Cadet Kyra Grace Holmstrup ...", "Committee on Agriculture
# The Honorable Bob Goodlatte") is not an organization's name.
_MODS_NOT_ORGANIZATION = re.compile(
    r"(?:^|\s)(?!(?:of|and|for|the|on|in|to|at|de|la|del|du)\b)[a-z]+\b"
    r"|^[A-Z][a-z]+(?: [A-Z]\.)? [A-Z][A-Za-z'-]+ (?:Professor|Director|President|Chair(?:man|woman)?|Secretary"
    r"|Commissioner|Administrator|Counsel|Manager|Officer|Executive|Vice)\b"
    r"|\b(?:Cadet|Midshipman|Corporal|Seaman|Airman|Sergeant|Lieutenant|Captain|Colonel|Admiral|Honorable) [A-Z]"
    r"|\b(?:Hon|Mr|Ms|Mrs|Dr)\. [A-Z]")
_MODS_ORGANIZATION_NAME = re.compile(
    _MODS_ORGANIZATION_WORD.pattern + r"\.?(?=$|\s+(?:of|for|on|and|to|in|&)\b)"
    r"|\b(?:Council|Chambers?|Board|Trust)(?=\s+(?:of|for|on)\b)")
# A place before a state ("Falls Church, Virginia", "Cleveland Heights, OH") is not the person the line names.
_MODS_STATE = re.compile(
    r"Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho"
    r"|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi"
    r"|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota"
    r"|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont"
    r"|Virginia|Washington|West Virginia|Wisconsin|Wyoming|District of Columbia|Puerto Rico|Guam|D\.C\."
    r"|A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[DLNA]|K[SY]|LA|M[EDAINSOT]|N[EVHJMYCD]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[TA]|W[AVIY]"
    r"|Ala\.|Ariz\.|Ark\.|Calif\.|Colo\.|Conn\.|Del\.|Fla\.|Ga\.|Ill\.|Ind\.|Kans?\.|Ky\.|La\.|Md\.|Mass\."
    r"|Mich\.|Minn\.|Miss\.|Mo\.|Mont\.|Nebr?\.|Nev\.|N\. ?[HJMYCD]\.|Okla\.|Ore\.|Pa\.|R\. ?I\.|S\. ?[CD]\."
    r"|Tenn\.|Tex\.|Vt\.|Va\.|Wash\.|W\. ?Va\.|Wis\.|Wyo\.")


def _mods_organization_first(line: str, parsed: dict[str, Any]) -> tuple[dict[str, Any], str | None] | None:
    """An organization-first line read as the first person named after the organization, with the
    organization to follow their own; or, with no person, no name and the whole reading as the organization.
    None for any other line, a titled person's, a nominee's and a record entry's, which keeps its label."""
    name = parsed["name"]
    is_acronym_org = bool(re.fullmatch(r"[A-Z]{2,6}", name) and any(c.islower() for c in line))
    # "Nomination of Patrick W. Dunne to be Under Secretary ... of Veterans Affairs" names its nominee.
    if (not name or (not _MODS_ORGANIZATION_NAME.search(name) and not is_acronym_org) or _MODS_NOT_ORGANIZATION.search(name)
            or re.search(r"\b[Nn]omination\b", name) or mods_entry_kind(line, name)):
        return None
    text = strip_contents_markers(line)
    # "the Honorable Norman E. D'Amours" is titled; "17th Judicial Circuit: Lee Cohen" and
    # "Robert A. Zarzar; accompanied by ..." name a person after the separator.
    parts = [re.sub(r"^the\b", "The", part.strip()) for part in re.split(r"[,:;]", text) if part.strip()]
    if WITNESS_TITLE.match(text) or not parts or name not in parts[0]:
        return None

    def place_follows(i: int) -> bool:
        # A two-letter state that is also a credential ("MD", "MA", "MS", "PA") may end a person's entry.
        nxt = parts[i + 1] if i + 1 < len(parts) else ""
        return bool(_MODS_STATE.fullmatch(nxt)) and nxt not in ("MD", "MA", "MS", "PA")

    def person_at(i: int) -> dict[str, Any] | None:
        candidate = WITNESS_TITLE.sub("", parts[i] + " ").strip()
        # A surname alone opens a surname-first entry that ends the line ("..., Hill, James A", "..., Dann, Dr. C. Richard");
        # a firm's names ("Akin, Gump, Strauss, Hauer & Feld") run on past theirs.
        next_given = _MODS_CIVIL_TITLE.sub("", (parts[i + 1] + " ") if i + 1 < len(parts) else "").strip()
        surname = (
            re.fullmatch(r"[A-Z][a-z]+(?:-[A-Z][a-z]+)?", candidate)
            and i + 2 == len(parts)
            and bool(re.fullmatch(r"(?:[A-Z]\. )?[A-Z][a-z'’-]+(?: [A-Z]\.?)?", next_given))
            and not _MODS_STATE.fullmatch(parts[i + 1])
        )
        if (not (is_name(candidate) or surname) or _MODS_ORGANIZATION_WORD.search(candidate) or "&" in candidate
                or re.search(r"[`'\"’]$", candidate)
                or _MODS_STATE.fullmatch(candidate) or place_follows(i)):
            return None
        person = parse_gpo_witness(", ".join(parts[i:]))
        last = ([word for word in person["name"].split() if not re.fullmatch(r"(?:Jr|Sr|II|III|IV)\.?", word)] or [""])[-1]
        # A name ends in a surname, never an initial ("Daniel K." of "Akaka, Daniel K.") or letters ("Watan USA").
        if (not is_name(person["name"]) or _MODS_ORGANIZATION_WORD.search(person["name"])
                or re.fullmatch(r"[A-Z]\.?|[A-Z]{2,}", last) or (surname and last != candidate)):
            return None
        return person

    # The rule abstains (the line reads as before) whenever it is unsure. A segment marked as a person's, by a
    # civil title or an initial between names ("Hon. Allen Johnson", "James R. White", "C. Anderson Hedberg"),
    # is read first; a marked segment the rule cannot read ("Stephen G. Kellison and Marilyn Moon") means the
    # line names someone it would miss, so it abstains. Without a mark, a segment can be a place, a chapter or
    # another organization whose name lacks the words above ("Vietnam Veterans of America, Maine State Council,
    # John Wallace, President"), so the line is read only when exactly one segment could be the person, in at
    # most three words ("National Disease Clusters Alliance, Putting Children Above Politics" stays). Known
    # misses, left as they were: "Fraternal Order of Police, Chuck Canterbury", "Nature Conservancy, Steven J.
    # McCormick".
    def marked(part: str) -> bool:
        return bool(_MODS_CIVIL_TITLE.match(part + " ")
                    or re.search(r"(?:^|[A-Z][a-z]+ )[A-Z]\. (?:[A-Z]\. )?[A-Z][a-z'’]", part))

    people = {i: person for i in range(1, len(parts)) if (person := person_at(i))}
    read = [
        i
        for i in people
        if marked(parts[i])
        or (
            " " not in parts[i]
            and i + 2 == len(parts)
            and i + 1 < len(parts)
            and bool(_MODS_CIVIL_TITLE.match(parts[i + 1] + " "))
        )
    ]
    unmarked = [i for i in people if i not in read
                and len([w for w in people[i]["name"].split() if not re.fullmatch(r"(?:Jr|Sr|II|III|IV)\.?", w)]) <= 3]
    if read or (len(people) == len(unmarked) == 1 and not any(marked(part) for part in parts[1:])):
        i = (read or list(people))[0]
        return people[i], ", ".join(parts[:i])
    # With no person read, the line is an organization alone, its whole reading the organization, only when no
    # later segment could open a person's name; otherwise ("..., David Brailer National Coordinator ...",
    # "A Panel, consisting of: Sligh, Jr., Albert B., ...") it reads as before.
    if people or any((re.match(r"(?:[A-Z][a-z'’-]+|[A-Z]\.) (?:[A-Z]\. )?[A-Z][a-z'’-]+", part)
                      or re.fullmatch(r"[A-Z][a-z'’-]+", part))
                     and not _MODS_STATE.fullmatch(part) and not _MODS_ORGANIZATION_WORD.search(part)
                     and part.lower() not in {"statement", "statements", "letter", "letters", "memorandum", "article", "articles", "paper", "report", "reports", "resolution", "resolutions"}
                     for part in parts[1:]):
        return None
    whole = ", ".join(filter(None, (name, parsed["position"], parsed["organization"])))
    return dict(parsed, name="", honorific="", rank="", credentials="", position="", organization=whole), None


# A surname of more than one word, written first ("Torres Small, Hon. Xochitl, Under Secretary ..."), or a
# surname after the contents heading "Page" ("Page Robinson, Mr. Alfred, ..."), leaves the name parser with the
# surname as the name and the title and given name as the position (ct-rg34). The given name is one word, with
# initials before or after it ("Larry J.", "J. Beckwith"); after "Page", up to three words. Two full words after
# a title ("Brookings Institution, Hon. Bill Frenzel") name a whole person and stay as they are.
_MODS_SURNAME = re.compile(
    r"(?P<page>Page )?(?P<surname>(?:(?:de|la|van|von|del|der|di|da|du|le) )*(?:[A-Z]['’])?[A-Z][a-z][A-Za-z'’-]*"
    r"(?: (?:(?:de|la|van|von|del|der|di|da|du|le) )*(?:[A-Z]['’])?[A-Z][a-z][A-Za-z'’-]*){0,3})")
_MODS_CIVIL_TITLE = re.compile(
    r"(?:[Tt]he )?(?:Hon|Honorables?|Mr|Ms|Mrs|Miss|Mx|Dr|Rep|Representative|Senator|Sen|Rev|Reverend)\.?(?: +|(?<=\.)(?=[A-Z]))"
)
_MODS_GIVEN = re.compile(r"(?:[A-Z]\. )?[A-Z][a-z'’-]+(?: [A-Z]\.)*")
_MODS_PAGE_GIVEN = re.compile(r"(?:[A-Z]\.|[A-Z][a-z'’-]+)(?: (?:[A-Z]\.|[A-Z][a-z'’-]+)){0,2}")


def _mods_surname_first(line: str, parsed: dict[str, Any]) -> dict[str, Any] | None:
    """The fields of a surname-first line whose surname the name parser could not see as one. Only a civil
    title marks the given name: "Chief", "Staff" and "President" also open posts ("Chief Scientist")."""
    name, position = parsed["name"] or "", parsed["position"] or ""
    title = _MODS_CIVIL_TITLE.match(position)
    surname = _MODS_SURNAME.fullmatch(name)
    text = strip_contents_markers(line)
    # The surname must open the line as printed: "Blunt, Lisa, Hon. Rochester" already reads "Lisa Blunt".
    if (not title or not surname or _MODS_ORGANIZATION_WORD.search(name) or LABEL_NAME.match(name)
            or WITNESS_TITLE.match(text) or not re.sub(r"^Page ", "", text).startswith(surname["surname"] + ",")):
        return None
    given = position[title.end():].strip()
    if not (surname["page"] and _MODS_PAGE_GIVEN.fullmatch(given) or _MODS_GIVEN.fullmatch(given)):
        return None
    if given.split()[-1] == surname["surname"].split()[-1]:
        return None
    person = f"{position[:title.end()]}{given} {surname['surname']}"
    if not is_name(WITNESS_TITLE.sub("", person + " ").strip()):
        return None
    return parse_gpo_witness(", ".join(filter(None, (person, parsed["organization"]))))


def _mods_witness_fields(
    line: str, *, package_id: str | None = None, source_index: int | None = None,
) -> dict[str, Any]:
    parsed = parse_gpo_witness(line)
    if agency := agency_witness(line):
        # Preserve portfolio commas in the position and the agency as employer.
        parsed = parse_gpo_witness(agency.person)
        parsed.update(position=agency.position, organization=agency.organization)
        reading = None
    else:
        reading = _mods_organization_first(line, parsed)
    parsed, organization_first = reading or (_mods_surname_first(line, parsed) or parsed, None)
    position, organization = parsed["position"], parsed["organization"]
    affiliation = ", ".join(part for part in (position, organization) if part)
    representative = _MODS_REPRESENTATIVE.search(affiliation)
    # An organization alone keeps its whole text, a representation marker included.
    if representative and not (reading and not parsed["name"]):
        previous_party = _opt_str(affiliation[representative.end():].rstrip(":"))
        parsed["on_behalf_of"] = previous_party
        if previous_party:
            text = strip_contents_markers(line)
            # A removed parenthetical may contain an unrelated marker. Keep
            # the existing party when the two readings select different text.
            if len(_MODS_REPRESENTATIVE.findall(text)) == len(_MODS_REPRESENTATIVE.findall(affiliation)):
                parsed["on_behalf_of"] = _mods_representative_value(text)
        # Keep the original name parser's field split before the marker.
        position, _, organization = affiliation[:representative.start()].partition(", ")
        parsed.update(position=position or None, organization=organization or None)
    if organization_first:
        parsed["organization"] = ", ".join(filter(None, (parsed["organization"], organization_first)))

    reviewed = MODS_PERSON_FIELDS.get(package_id or "", {}).get(source_index)
    if reviewed and sha256(line.strip().encode()).hexdigest() == reviewed[0]:
        parsed.update(reviewed[1])
    return parsed


def _mods_family(name: str | None) -> str:
    """A name's family word, lower case, without a suffix ("William P. Greene Jr." -> greene)."""
    found = _MODS_SUFFIX.sub("", name or "").split()
    return re.sub(r"[^\w'’-]", "", found[-1].lower()) if found else ""


def _mods_same_person(name: str, other: str) -> bool:
    """Do two names read the same person: one family word and, when both print a given name, one initial ("Rue" and
    "Penny Rue", "Guy ``Bud'' Tribble" and "Guy ``Bud Tribble")?"""
    given = [re.sub(r"^(?:Mr|Ms|Mrs|Dr|Hon)\.\s+", "", n).split()[:-1] for n in (name, other)]
    return (_mods_family(name) == _mods_family(other) != ""
            and (not all(given) or given[0][0][:1].upper() == given[1][0][:1].upper()))


def _mods_document_text(line: str) -> str | None:
    """A document's own text as its line prints it, without a question heading run into it or its page numbers
    ("Report, Arsenic and Old Laws, NRDC........267-285 Responses to ..." -> "Report, Arsenic and Old Laws, NRDC")."""
    head = _MODS_ASKED_BY.search(line)
    text = re.split(r"\.{2,}", line[:head.start()] if head else line, maxsplit=1)[0]
    return re.sub(r"(?<=[A-Za-z])\d[\d,-]*\s*$", "", text.strip()).strip(" ,;:") or None


# A print's appendix of its witnesses' biographies (House Science prints of the 108th: "Appendix 1: Biographies,
# Financial Disclosures, and Answers to Post- Hearing Questions Dr. Donald Scavia, Chief Scientist, ... Biography",
# then one line per witness ending "Biography"): the heading runs into its first entry, and each entry is the
# person's biography, record material named for them (round 5; it replaced sixteen reviewed entries).
_MODS_BIOGRAPHY_APPENDIX = re.compile(r"^\W*Appendix\s+\w+:\s*Biographies\b[^.]*?\bQuestions\s+", re.I)
_MODS_BIOGRAPHY = re.compile(r"\s*\bBiography\s*$", re.I)


def _mods_entry_before_heading(line: str, roster: Mapping[tuple[str, ...], set[str]]) -> str:
    """A line's own entry when a question heading and its askers follow it and end the line ("Apostolakis, Hon.
    George, Commissioner Responses to additional questions from Senator Boxer" -> "Apostolakis, Hon. George,
    Commissioner"); otherwise the line."""
    for head in _MODS_ASKED_BY.finditer(line):
        before = line[:head.start()].rstrip(" .,;:")
        if before and _mods_askers_named(line[head.start():], roster, 0)[2]:
            return before
    return line


# Transcript text printed as witness lines (CHRG-109hhrg29389, CHRG-109hhrg29726, CHRG-115hhrg30357): a line that
# opens in lower case mid-sentence and holds two sentence breaks, or one in forty words or more, is a fragment of
# prose, record material that names no one (round 7: it replaced twenty reviewed entries). GPO's footnote text and an
# "accompanied by" list also open in lower case and hold people, so neither is prose here.
_MODS_SENTENCE_BREAK = re.compile(r"([A-Za-z]*[a-z]{2,})[.?!]['’\"]*\s+[A-Z][a-z]")
# ...but an honorific's or a title's abbreviation ends no sentence ("de Lugo, Hon. Ron, ... Hon. Oscar ...", round 9).
_MODS_ABBREVIATION = frozenset(
    ("hon", "mrs", "messrs", "sen", "rep", "gen", "col", "capt", "sgt", "prof", "esq", "rev", "adm", "cmdr",
     "gov", "maj", "amb", "sec", "inc", "corp")
)
# A speaker's turn run in after a panel's names ("... R STREET INSTITUTE Mr. Yoder. We will call forward ...").
_MODS_SPEAKER_TURN = re.compile(r"^(?:Mr|Ms|Mrs|Dr|Chairman|Chairwoman|Senator)\.?\s+[A-Z][A-Za-z'’-]+\.\s+[A-Z]")


def _mods_prose(line: str) -> bool:
    """Is a line a fragment of transcript prose run into the witness list (see above)?"""
    if not re.match(r"[a-z$]", line) or FOOTNOTE_TEXT.search(line) or re.search(r"\baccompanied by\b", line, re.I):
        return False
    breaks = sum(word.lower() not in _MODS_ABBREVIATION for word in _MODS_SENTENCE_BREAK.findall(line))
    return breaks >= 2 or breaks >= 1 and len(line.split()) >= 40


def _mods_accompanied(text: str, name: str) -> bool:
    """Does a witness's printed entry list this person after "accompanied by" (an official at the witness table)?"""
    listed = re.search(r"\baccompanied by\b", text, re.I)
    return bool(listed) and bool(re.search(rf"(?<![\w'’-]){re.escape(name)}(?![\w'’-])", text[listed.end():], re.I))


# A Member's opening statement (round 8): the model step types it from the committee's roster, so the row keeps the
# words in its organization, from the line's own text or from an opening statements heading over the Member lines that
# follow it. GPO runs such a heading, or a sitting's heading (its date, or its subcommittee and weekday), into the
# first entry under it ("OPENING STATEMENTS Crapo, Hon. Michael D., U.S. Senator from the State of Idaho", "Overview of
# Previous Debt Proposals Opening Statements Hensarling, Hon. Jeb, ...", "Appendix Opening statements:..... Talent,
# Hon. James M", "Tuesday, May 24, 2016--Subcommittee on Livestock and Foreign Agriculture Costa, Hon. Jim, ...",
# "Subcommittee on General Farm Commodities and Risk Management, Tuesday, Boswell, Hon. Leonard L., ..."). The heading
# names no one.
_MODS_OPENING_WORDS = re.compile(r"\bopening\s+statements?\b", re.I)
_MODS_OPENING_HEADING = re.compile(r"\bopening\s+statements?:?(?:\.{3,})?$", re.I)
_MODS_DATE_HEADING = re.compile(
    r"^\W*(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,\s+)?(?:January|February|March|April|May|June|July|August"
    r"|September|October|November|December)\s+\d{1,2},\s+\d{4}\s*--|^Subcommittee\b.*,\s*(?:Mon|Tues|Wednes|Thurs"
    r"|Fri|Satur|Sun)day,?$", re.I)
_MODS_HON_ENTRY = re.compile(r"(?<![\w'’-])[A-Z][\w'’-]+,\s+Hon\.\s")


def _mods_member_line(text: str, roster: Mapping[tuple[str, ...], set[str]]) -> bool:
    """Is this a Member's line: a Member's style, or an entry "Family, Hon. Given" whose family the print's
    <congMember> roster names ("Velazquez, Hon. Nydia")?"""
    if _MEMBER_STYLE.search(text):
        return True
    entry = re.match(r"\W*([A-Z][\w'’ -]*?),\s+Hon\.\s", text)
    return bool(entry) and tuple(_MODS_SUFFIX.sub("", entry.group(1)).lower().split()) in roster


def _mods_member_entry(line: str, roster: Mapping[tuple[str, ...], set[str]]) -> tuple[str, bool]:
    """A Member's entry without the heading run into it (see above), and whether that heading is an opening
    statements heading. The entry starts at its "Family, Hon." (earlier for a family of more words the roster
    names) and counts only when it reads as a Member's line. A given name run into the Member's style with no comma
    ("Thompson, Hon. Glenn a Representative in Congress from Pennsylvania") takes one."""
    entry, opening = line, False
    found = _MODS_HON_ENTRY.search(line)
    head = line[:found.start()].strip() if found else ""
    if head and ", Hon." not in head and (_MODS_DATE_HEADING.search(head) or _MODS_OPENING_HEADING.search(head)):
        words, family = head.split(), line[found.start():].split(",", 1)[0]
        take = next((k for k in (2, 1) if len(words) > k
                     and tuple(w.lower() for w in (*words[-k:], family)) in roster), 0)
        candidate = " ".join([*words[len(words) - take:], line[found.start():]])
        if _mods_member_line(candidate, roster):
            entry, opening = candidate, bool(_MODS_OPENING_HEADING.search(" ".join(words[:len(words) - take])))
    style, given = _MEMBER_STYLE.search(entry), re.match(r"\W*[^,]+,\s+Hon\.\s+([^,]+)", entry)
    if style and given and given.start(1) < style.start() < given.end(1):
        entry = entry[:style.start()].rstrip() + ", " + entry[style.start():]
    return entry, opening


# A note's last sentence run in before a witness's entry on a line that opens in lower case ("are available at:
# docs.house.gov. Brenda Leong, ...", "record. Scott Cleland, ...", round 9): the entry starts at the person after it.
# The line's type is still read from the whole line.
_MODS_NOTE_TAIL = re.compile(r"^[a-z][^,]*?[a-z]{2,}\.\s+(?=[A-Z][a-z]+(?:\s+[A-Z]\.)?\s+[A-Z][\w'’-]+,\s)")


def _mods_record_rows(names: Sequence[str | None], locators: Iterable[str], witness_type: str,
                      **kept: str | None) -> list[dict[str, Any]]:
    """A reviewed entry's rows, one per name, at the line's next locators."""
    return [{"source_locator": locator, "name": name, **kept, "witness_type": witness_type, "document_links": []}
            for name, locator in zip(names, locators)]


def extract_mods_observation(
    payload: bytes | str | Mapping[str, Any] | ModsDocument,
    *,
    package_id: str | None = None,
) -> dict[str, Any]:
    """Extract context-free observation metadata and appearances from a GovInfo MODS XML document."""
    resolved_pkg = _opt_str(package_id)

    if isinstance(payload, Mapping) and not isinstance(payload, ModsDocument):
        resolved_pkg = resolved_pkg or _opt_str(payload.get("package_id") or payload.get("packageId"))
        explicit_state = _opt_str(payload.get("collection_state"))
        if "witnesses" not in payload or payload.get("witnesses") is None:
            return {
                "event_id": None,
                "package_id": resolved_pkg,
                "declared_base": None,
                "collection_state": explicit_state or "absent",
                "appearances": [],
            }
        raw_witnesses = payload.get("witnesses") or []
        raw_rows: list[dict[str, Any]] = []
        for idx, w in enumerate(raw_witnesses, start=1):
            if isinstance(w, str):
                parsed = _mods_witness_fields(w, package_id=resolved_pkg, source_index=idx)
                w_name = _opt_str(parsed.get("name"))
                if not w_name:
                    continue
                raw_rows.append(
                    {
                        "source_locator": f"mods:witness[{idx}]",
                        "name": w_name,
                        "honorific": _opt_str(parsed.get("honorific")),
                        "rank": _opt_str(parsed.get("rank")),
                        "credentials": _opt_str(parsed.get("credentials")),
                        "position": _opt_str(parsed.get("position")),
                        "organization": _opt_str(parsed.get("organization")),
                        "on_behalf_of": _opt_str(parsed.get("on_behalf_of")),
                        "display_order": idx,
                        "document_links": [],
                    }
                )
            elif isinstance(w, Mapping):
                w_name = _opt_str(w.get("name"))
                if not w_name:
                    continue
                raw_rows.append(
                    {
                        "source_locator": _opt_str(w.get("source_locator")) or f"mods:witness[{idx}]",
                        "name": w_name,
                        "honorific": _opt_str(w.get("honorific")),
                        "rank": _opt_str(w.get("rank")),
                        "credentials": _opt_str(w.get("credentials")),
                        "position": _opt_str(w.get("position")),
                        "organization": _opt_str(w.get("organization")),
                        "on_behalf_of": _opt_str(w.get("on_behalf_of")),
                        "bioguide_id": _opt_str(w.get("bioguide_id") or w.get("bioGuideId")),
                        "display_order": _opt_int(w.get("display_order")) or idx,
                        "document_links": _clean_links(w.get("document_links") or w.get("document_urls")),
                    }
                )
        appearances = preserve_appearances(raw_rows, default_source="mods")
        return {
            "event_id": None,
            "package_id": resolved_pkg,
            "declared_base": None,
            "collection_state": explicit_state
            or ("present" if appearances else ("unrecognized" if raw_witnesses else "empty")),
            "appearances": appearances,
        }

    if isinstance(payload, ModsDocument):
        doc = payload
    else:
        raw_xml_bytes = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        if not raw_xml_bytes.strip():
            return {
                "event_id": None,
                "package_id": resolved_pkg,
                "declared_base": None,
                "collection_state": "unrecognized",
                "appearances": [],
            }
        try:
            doc = parse_mods_document(raw_xml_bytes)
        except Exception:
            return {
                "event_id": None,
                "package_id": resolved_pkg,
                "declared_base": None,
                "collection_state": "unrecognized",
                "appearances": [],
            }

    if not resolved_pkg:
        for scope in (doc.root, *(doc.related_items or ())):
            for raw_acc in getattr(scope, "access_ids", None) or ():
                if raw_acc and raw_acc.strip():
                    candidate = raw_acc.strip()
                    m = _PACKAGE_ID_IN_URL_RE.search(candidate)
                    resolved_pkg = m.group(1) if m else candidate
                    break
            if resolved_pkg:
                break

    # What the print states about its sitting: every held date and its published title, so a
    # package-to-meeting link can be checked against the meeting's own date and title (ct-dx22); and its
    # committees and their members, so the model can tell a Member's own statement from a witness's (ct-kw85).
    facts = {"held_dates": mods_held_dates(doc), "title": _opt_str(mods_title(doc.root)), **mods_committee_facts(doc)}

    member_bioguides: dict[str, str] = {}
    for mem in doc.members or []:
        role = (getattr(mem, "role", None) or "").strip().upper()
        bg = (getattr(mem, "bio_guide_id", None) or getattr(mem, "bioGuideId", None) or "").strip()
        if bg and role == "WITNESS":
            for n_obj in getattr(mem, "names", None) or []:
                if n_obj.text:
                    nk = normalize_name_key(parse_gpo_witness(n_obj.text).get("name") or n_obj.text)
                    if nk:
                        member_bioguides[nk] = bg

    raw_witness_lines = list(doc.witnesses or ())
    if not raw_witness_lines:
        return {
            "event_id": None,
            "package_id": resolved_pkg,
            "declared_base": None,
            "collection_state": "absent",
            "appearances": [],
            **facts,
        }

    raw_rows: list[dict[str, Any]] = []
    answering: list[dict[str, Any]] = []  # answerer rows, typed once the whole print is read
    printed: dict[int, str] = {}  # each line-read row's printed line, for the answerers it lists as accompanying

    def row(locator: str, parsed: Mapping[str, Any], kind: str | None) -> dict[str, Any]:
        w_name = _opt_str(parsed.get("name"))
        nk = normalize_name_key(w_name)
        return {
            "source_locator": locator,
            "name": w_name,
            "honorific": _opt_str(parsed.get("honorific")),
            "rank": _opt_str(parsed.get("rank")),
            "credentials": _opt_str(parsed.get("credentials")),
            "position": _opt_str(parsed.get("position")),
            "organization": _opt_str(parsed.get("organization")),
            "on_behalf_of": _opt_str(parsed.get("on_behalf_of")),
            "bioguide_id": member_bioguides.get(nk) if nk else None,
            "witness_type": kind,
            "document_links": [],
        }

    def emit(found: list[tuple[int, dict[str, Any]]], askers: Sequence[tuple[int, str]], parts: Iterator[str],
             answerers: Sequence[tuple[int, str]] = (), lead: str | None = None) -> None:
        """A line's rows: what it reads as (`found`, at their locators); then, at the line's next locators, the
        answerer the line's own reading named (`lead`: that reading's name, the row a reader saw) first, each
        Member it names as an asker, and each other answerer, when no row of the line names them yet; numbered for
        display in printed order. Answerers are typed once the whole print is read."""
        named = {normalize_name_key(r.get("name")) for _, r in found} - {""}
        people = []  # (printed position, fields) of each answerer
        for at, text in answerers:
            for person in _mods_answerers(text):
                fields = _mods_witness_fields(person)
                name = _opt_str(fields.get("name"))
                if name and (is_name(name) or re.match(r"(?:Mr|Ms|Mrs|Dr|Hon)\.\s+[A-Z]", person)):
                    people.append((at + max(text.find(person), 0), fields))
        lead_words = set(re.findall(r"[\w'’-]+", (lead or "").lower()))
        leading = next((p for p in people if _mods_family(p[1].get("name")) in lead_words), None)
        queue = ([("answerer", leading)] if leading else []) + [
            ("asker", (at, _mods_witness_fields(text))) for at, text in askers] + [
            ("answerer", p) for p in people if p is not leading]
        for role, (at, fields) in queue:
            if not (nk := normalize_name_key(fields.get("name"))) or nk in named:
                continue
            named.add(nk)
            r = row(next(parts), fields, "record_material" if role == "asker" else None)
            if role == "answerer":
                answering.append(r)
            found.append((at, r))
        for n, (_, r) in enumerate(sorted(found, key=lambda item: item[0]), start=len(raw_rows) + 1):
            r["display_order"] = n
        raw_rows.extend(r for _, r in found)

    roster = _mods_roster(doc.members)
    reviewed_entries = MODS_RECORD_ENTRIES.get(resolved_pkg or "", {})
    after_question, biographies, carried = 0, False, False
    for idx, w_line in enumerate(raw_witness_lines, start=1):
        cleaned_line = (w_line or "").strip()
        # The entry without a heading run into it; a Member's line keeps an opening statement its own text or an
        # opening statements heading over it says (see _MODS_OPENING_WORDS). A reviewed reading keeps its line.
        entry_line, heading = (_mods_member_entry(cleaned_line, roster) if idx not in MODS_PERSON_FIELDS.get(
            resolved_pkg or "", {}) else (cleaned_line, False))
        member_line = _mods_member_line(entry_line, roster)
        carried = member_line and (heading or carried)
        opening = member_line and (carried or bool(_MODS_OPENING_WORDS.search(cleaned_line)))
        # A line's first row reads at its locator; a joined line's second entry at /part[2]; every further row the
        # line yields (a Member who asked) at the next part.
        parts = (f"mods:witness[{idx}]" + (f"/part[{n}]" if n > 1 else "") for n in itertools.count(1))
        reviewed = reviewed_entries.get(idx)
        reviewed = reviewed if reviewed and sha256(cleaned_line.encode()).hexdigest() == reviewed[0] else None
        segments = [entry_line]
        if reviewed:
            names = reviewed[1] if isinstance(reviewed[1], tuple) else (reviewed[1],)
            how = reviewed[2] if len(reviewed) == 3 else None
            entry_type = "member_statement" if _MEMBER_STATEMENT.search(cleaned_line) else "record_material"
            # A reviewed document (a title, or the testifying body's own statement) keeps the line's organization
            # reading, as an organization's letter does.
            kept = {}
            if how == "document":
                fields = _mods_witness_fields(cleaned_line, package_id=resolved_pkg, source_index=idx)
                kept = {"organization": _opt_str(fields.get("organization"))}
            elif how == "title":  # a document run into a question heading: its own printed text
                kept = {"organization": _mods_document_text(cleaned_line)}
            elif len(names) == 1 and names[0]:
                fields = _mods_witness_fields(cleaned_line, package_id=resolved_pkg, source_index=idx)
                if fields.get("rank"):
                    kept["rank"] = _opt_str(fields.get("rank"))
                if fields.get("credentials"):
                    kept["credentials"] = _opt_str(fields.get("credentials"))
            found = [(0, r) for r in _mods_record_rows(names, parts, "record_material" if how in ("document", "title")
                                                       else how or entry_type, **kept)]
            if (resolved_pkg, idx) in MODS_MIXED_RECORD_ENTRIES:
                emit(found, (), parts)
                segments = [re.split(r"\.{4,}", cleaned_line, maxsplit=1)[1].strip()]
            else:
                # The reviewed reading is the line's own; the Members it names as askers, and its answerers, follow.
                askers, answerers, _, after_question = _mods_askers_named(cleaned_line, roster, after_question)
                emit(found, askers, parts, answerers)
                continue
        appendix = _MODS_BIOGRAPHY_APPENDIX.match(cleaned_line)
        biographies = biographies or bool(appendix)
        if biographies and _MODS_BIOGRAPHY.search(cleaned_line):
            person = _MODS_BIOGRAPHY.sub("", cleaned_line[appendix.end():] if appendix else cleaned_line)
            name = _opt_str(_mods_witness_fields(person).get("name"))
            after_question = 0
            emit([(0, r) for r in _mods_record_rows([name], parts, "record_material")], (), parts)
            continue
        part_fields: dict[int, dict[str, str | None]] = {}
        joined = MODS_JOINED_LINES.get(resolved_pkg or "", {}).get(idx)
        if joined and sha256(cleaned_line.encode()).hexdigest() == joined[0]:
            if len(joined) == 3:
                part_fields = joined[2]
            segments = [part.strip() for part in re.split(joined[1], cleaned_line)]
            # A speaker's turn run in after the entries is transcript, no entry.
            segments = segments[:1] + [segment for segment in segments[1:] if not _MODS_SPEAKER_TURN.match(segment)]
        # Reserve each segment's locator before appending any questioners.
        located = [(next(parts), segment) for segment in segments]
        for part, (source_locator, cleaned_line) in enumerate(located, start=1):
            if not cleaned_line:
                after_question = 0
                emit([(0, {"source_locator": source_locator, "name": None, "document_links": []})], (), parts)
                continue
            if _mods_prose(cleaned_line):
                after_question = 0
                emit([(0, row(source_locator, {}, "record_material"))], (), parts)
                continue
            askers, answerers, only, after_question = _mods_askers_named(cleaned_line, roster, after_question)
            # The line's own reading: what it reads as when it is more than askers, and on a line of askers and
            # answerers the row a reader saw before the rule (which then named an answerer, "...to Caitlin Thompson").
            # A question heading and its askers after the entry are not the entry's (a reviewed reading keeps its line).
            reviewed_fields = idx in MODS_PERSON_FIELDS.get(resolved_pkg or "", {})
            entry = (_mods_entry_before_heading(cleaned_line, roster) if askers and not only and not reviewed_fields
                     else cleaned_line)
            entry = entry if reviewed_fields else _MODS_NOTE_TAIL.sub("", entry, count=1)
            parsed = _mods_witness_fields(entry, package_id=resolved_pkg, source_index=idx)
            if part in part_fields:
                parsed.update(part_fields[part])
            w_name = _opt_str(parsed.get("name"))
            kind = mods_entry_kind(cleaned_line, w_name, _opt_str(parsed.get("organization")))
            # "Prepared statement, dated October 22, 2015" is an entry of the witness above it (green-f4).
            skip = w_name and (LABEL_NAME.match(w_name) and not _WITNESS_HEADING.match(w_name) or not is_name(
                w_name) and any(phrase in cleaned_line.lower() for phrase in (
                    "answers to questions", "printed hearing record", "submitted for the record")))
            found = []
            if only and not askers:
                found.append((0, row(source_locator, {}, "record_material")))  # a heading that names no one
            elif not only and not skip:
                at = cleaned_line.find((w_name or "").split()[-1]) if w_name else 0
                own = row(source_locator, parsed, kind)
                found.append((max(at, 0), own))
                if opening and w_name and not _MODS_OPENING_WORDS.search(own["organization"] or ""):
                    own["organization"] = ", ".join(filter(None, (own["organization"], "opening statement")))
                printed[id(own)] = cleaned_line
                if w_name and _MODS_WRITTEN_ANSWER.match(cleaned_line):
                    answering.append(own)
            lead = w_name if only and askers and w_name and not skip else None
            emit(found, askers, itertools.chain([] if found else [source_locator], parts), answerers, lead)

    # An answerer is typed as their own testimony row in the print (another row of the same person); one a witness's
    # entry lists as accompanying them sat at the table and appeared; anyone else answered only in writing, a
    # statement for the record (owner decisions 2026-11-10). Never as record material.
    for r in answering:
        same = next((o for o in raw_rows if o.get("name") and all(o is not a for a in answering)
                     and o.get("witness_type") != "record_material" and _mods_same_person(o["name"], r["name"])), None)
        table = next((o for o in raw_rows if o.get("witness_type") is None and all(o is not a for a in answering)
                      and _mods_accompanied(printed.get(id(o), ""), r["name"])), None)
        r["witness_type"] = (same or table or {"witness_type": "statement_for_record"}).get("witness_type")

    appearances = preserve_appearances(raw_rows, default_source="mods")
    return {
        "event_id": None,
        "package_id": resolved_pkg,
        "declared_base": None,
        "collection_state": "present" if appearances else "empty",
        "appearances": appearances,
        **facts,
    }


def extract_mods_appearances(
    payload: bytes | str | Mapping[str, Any] | ModsDocument,
    *,
    source_url: str | None = None,
    package_id: str | None = None,
) -> list[dict[str, Any]]:
    """Extract appearances from a GovInfo MODS XML document (`mods_witnesses`)."""
    del source_url
    return extract_mods_observation(payload, package_id=package_id)["appearances"]


def build_appearance_record_row(
    record_sha: str | bytes,
    source: str,
    payload: Any,
    *,
    parser_version: str = DEFAULT_PARSER_VERSION,
    source_url: str | None = None,
    event_id: int | str | None = None,
    package_id: str | None = None,
) -> dict[str, Any]:
    """Parse one input from `house_xml`, `congress_gov`, `senate_page`, or `mods` into a context-free `appearance_records` row."""
    del source_url
    if source not in VALID_SOURCES:
        raise ValueError(f"Unsupported appearance_records source {source!r}; expected one of {sorted(VALID_SOURCES)}")
    sha_hex = normalize_record_sha(record_sha)
    if source == "house_xml":
        obs = extract_house_xml_observation(payload, event_id=event_id)
    elif source == "congress_gov":
        obs = extract_congress_gov_observation(payload, event_id=event_id)
    elif source == "senate_page":
        obs = extract_senate_page_observation(payload)
    else:
        obs = extract_mods_observation(payload, package_id=package_id)

    return {
        "record_sha": sha_hex,
        "parser_version": str(parser_version),
        "status": "completed",
        "error_type": None,
        "source": source,
        "event_id": obs["event_id"],
        "package_id": obs["package_id"],
        "declared_base": obs["declared_base"],
        "collection_state": obs["collection_state"],
        "appearances": obs["appearances"],
        "held_dates": obs.get("held_dates"),
        "title": obs.get("title"),
        "created": obs.get("created"),
        "committees": obs.get("committees"),
        "committee_members": obs.get("committee_members"),
    }


def compute_v1_witness_key(occasion: str, name_key: str) -> str:
    """Compute the legacy v1 name-derived `witness_key` for migration/redirect checks."""
    payload = json.dumps(["witness", occasion, name_key], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return sha256(payload).hexdigest()[:16]


def resolve_old_witness_key(
    old_key: str,
    resolved_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Map a legacy v1 name-derived `witness_key` to v2 occurrence key(s), preserving 1-to-many and unresolved cases."""
    matches: list[str] = []
    for row in resolved_rows:
        occ = _opt_str(row.get("occasion"))
        w_key = _opt_str(row.get("witness_key"))
        nk = _opt_str(row.get("name_key")) or normalize_name_key(_opt_str(row.get("name")))
        if not occ or not w_key or not nk:
            continue
        if compute_v1_witness_key(occ, nk) == old_key and w_key not in matches:
            matches.append(w_key)
    if len(matches) == 1:
        return {
            "old_witness_key": old_key,
            "status": "mapped",
            "witness_key": matches[0],
            "witness_keys": matches,
        }
    if len(matches) > 1:
        return {
            "old_witness_key": old_key,
            "status": "ambiguous",
            "witness_key": None,
            "witness_keys": matches,
        }
    return {
        "old_witness_key": old_key,
        "status": "unresolved",
        "witness_key": None,
        "witness_keys": [],
    }


def _normalize_row_for_table(row: Mapping[str, Any]) -> dict[str, Any]:
    src = str(row["source"])
    status = row.get("status") or "completed"
    raw_apps = list(row.get("appearances") or ())
    norm_apps = preserve_appearances(raw_apps, default_source=src)
    ev_id = _opt_int(row.get("event_id"))
    if ev_id is None and raw_apps:
        ev_id = _opt_int(raw_apps[0].get("event_id"))
    pkg_id = _opt_str(row.get("package_id"))
    if pkg_id is None and raw_apps:
        pkg_id = _opt_str(raw_apps[0].get("package_id"))
    coll_state = _opt_str(row.get("collection_state")) or (
        "failed" if status != "completed" else ("present" if norm_apps else "empty")
    )
    return {
        "record_sha": row["record_sha"],
        "parser_version": row.get("parser_version") or DEFAULT_PARSER_VERSION,
        "status": status,
        "error_type": row.get("error_type"),
        "source": src,
        "event_id": ev_id,
        "package_id": pkg_id,
        "declared_base": _opt_str(row.get("declared_base")),
        "collection_state": coll_state,
        "appearances": norm_apps,
        "held_dates": list(row["held_dates"]) if row.get("held_dates") is not None else None,
        "title": _opt_str(row.get("title")),
        "created": _opt_str(row.get("created")),
        **{column: list(row[column]) if row.get(column) is not None else None
           for column in ("committees", "committee_members")},
    }


def table(rows: Sequence[Mapping[str, Any]]) -> pa.Table:
    """Convert `appearance_records` row dicts into a sorted PyArrow Table conforming to `ARROW_SCHEMA`."""
    normalized = [_normalize_row_for_table(r) for r in rows]
    return build_record_table(
        normalized,
        payload_col="appearances",
        schema=ARROW_SCHEMA,
        extra_cols=_EXTRA_COLS,
    )


def filter_unprocessed_inputs(
    inputs: Iterable[Mapping[str, Any]],
    existing: pa.Table | Sequence[Mapping[str, Any]] | None = None,
    *,
    parser_version: str | Mapping[str, str] = DEFAULT_PARSER_VERSION,
) -> list[dict[str, Any]]:
    """Anti-join candidate inputs on `(record_sha, source, parser_version)` before parsing payloads."""
    return _shared_filter_unprocessed_inputs(inputs, existing, parser_version=parser_version)


def produce_appearance_records(
    inputs: Iterable[Mapping[str, Any]],
    *,
    existing: pa.Table | Sequence[Mapping[str, Any]] | None = None,
    parser_version: str | Mapping[str, str] = DEFAULT_PARSER_VERSION,
) -> pa.Table:
    """Incrementally parse only unprocessed `(record_sha, source, parser_version)` inputs into a PyArrow Table."""
    todo = filter_unprocessed_inputs(inputs, existing, parser_version=parser_version)
    rows = [
        build_appearance_record_row(
            item["record_sha"],
            item["source"],
            item["payload"],
            parser_version=item["parser_version"],
            event_id=item.get("event_id"),
            package_id=item.get("package_id"),
        )
        for item in todo
    ]
    return table(rows)


def stage(
    *,
    captures: Any,
    engine: Any,
    work: Path,
    existing: Any = None,
    local_root: Path | str | None = None,
    raw_store: Any = None,
    unreadable_files: Sequence[Mapping[str, Any]] = (),
    parser_version: str | Mapping[str, str] | None = None,
    max_work_items: int | None = None,
    decided_at: str | None = None,
    unreadable_store: Any = None,
    readings: Any = None,
) -> dict[str, Any]:
    """Stage missing `appearance_records` rows from `captures` via native anti-join."""
    version = current_versions() if parser_version is None else parser_version
    return stage_record_table(
        parser_name="appearance_records",
        out_filename="appearance-records.parquet",
        candidate_sql=CANDIDATE_APPEARANCE_RECORDS_SQL,
        inline_sql=INLINE_CONGRESS_MEETINGS_SQL,
        build_row_fn=build_appearance_record_row,
        table_fn=table,
        captures=captures,
        engine=engine,
        work=work,
        version=version,
        existing=existing,
        local_root=local_root,
        raw_store=raw_store,
        unreadable_files=unreadable_files,
        max_work_items=max_work_items,
        decided_at=decided_at,
        unreadable_store=unreadable_store,
        pass_source_url=False,
        readings=readings,
    )


def create_table(
    *,
    engine: Any,
    work: Path,
    catalog_root: Path | None,
    table: dict[str, Any],
    location: str,
    create_namespace: bool = False,
) -> Any:
    return create_record_table(
        schema_path=TABLE_SCHEMA,
        engine=engine,
        work=work,
        catalog_root=catalog_root,
        table=table,
        location=location,
        create_namespace=create_namespace,
    )


def append(
    staged_parquet: Path | Mapping[str, Any],
    *,
    engine: Any,
    work: Path,
    catalog_root: Path | None,
    table: dict[str, Any],
    parser_version: str | Mapping[str, str] | None = None,
) -> Any:
    return append_record_table(
        staged_parquet,
        parser_name="appearance_records",
        default_version=DEFAULT_PARSER_VERSION,
        current_version_fn=current_versions,
        engine=engine,
        work=work,
        catalog_root=catalog_root,
        table=table,
        parser_version=parser_version,
    )

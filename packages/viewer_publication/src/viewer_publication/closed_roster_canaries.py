"""Closed-roster person attribution and mention canaries for GPO HTML transcripts and Senate VTT captions.

Implements Wave 4B-CT of the Stack-Wide Civic Person Resolution plan on top of
``spicy_docs_persons.PersonMentionIndex``:

1. **Canary 1 — CT GPO HTML Hearing Transcripts (`detail.parquet`):**
   - Deterministically extracts hearing date, Congress, committee, subcommittee,
     and presiding officer from ``page_metadata`` + opening GPO transcript header.
   - Builds a dated closed roster ``R(committee, date)`` from ``members.parquet``
     (+ ``rosters.parquet`` when available, or the GPO printed committee header +
     hearing witnesses grounded to ``members.parquet`` when ``rosters.parquet``
     predates coverage).
   - Strictly separates speaker attribution (``speaker_turns`` via
     ``PersonMentionIndex.scan_speakers``) from prose mentions
     (``mentioned_person: list[str]`` + ``person_occurrences: str`` JSON with
     ``source_digest`` SHA-256 parity aligned with the Wave 4B full PDF pass),
     preserving explicit ``NIL`` and ``AMBIGUOUS`` abstention with margin ``delta``.

2. **Canary 2 — Dual-Format Senate VTT Deduplicator (`caption_resources.parquet`):**
   - Handles both live Senate WebVTT formats cleanly:
     * Format A (pop-on mixed-case, ``msl3archive``): sorts segments by ``ordinal``
       and drops exact duplicate ``(start_ts, end_ts, norm_text)`` boundary cues.
     * Format B (ALL-CAPS 3-line CEA-608 incremental roll-up, ``media-srs``):
       collapses incremental roll-up frames via longest suffix-prefix token overlap
       (plus partial-word completion and transient scroll-back flicker handling),
       emitting only novel tokens with preserved cue timestamps.
   - Scans deduplicated text against a dated Senate committee + hearing witness
     closed roster ``R(committee, date)`` with temporal seat-predecessor resolution
     and undated-snapshot chair corroboration.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
import gzip
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import random
import re
from typing import Any
from urllib.parse import urlsplit
import urllib.request

from congress_api.parsers.captions import parsed_cues
from spicy_docs_persons import (
    DEFAULT_MARGIN_DELTA,
    LinkStatus,
    PersonMentionIndex,
    PersonRosterEntry,
    check_middle_initial_guard,
    check_suffix_guard,
    fold_text,
    formal_names_for,
    is_non_person_or_error_name,
    nicknames_for,
    normalize_person_name,
)
from spicy_docs_persons.roster import _SPEAKER_LINE_RE, _STATES


CANARY_SCHEMA_VERSION = "closed-roster-canaries-v1"
USER_AGENT = "spicyentities-verify/1.0"
DEFAULT_BODIES_BASE_URL = "https://congressional-data.spicygov.ai/bodies/sha256"
CT_RELEASE_679A3112_ID = "679a31123e4dee717043efe5090834c111364b6fd81655c89ee2f1bb916f06bf"

FROZEN_SENATE_VTT_CANARY_VIDEOS: tuple[str, ...] = (
    "senate:ag051226",
    "senate:budget021225",
    "senate:aging051326",
    "senate:judiciary011525",
    "senate:appropsA071025",
)

_MONTHS: dict[str, int] = {
    "JANUARY": 1,
    "FEBRUARY": 2,
    "MARCH": 3,
    "APRIL": 4,
    "MAY": 5,
    "JUNE": 6,
    "JULY": 7,
    "AUGUST": 8,
    "SEPTEMBER": 9,
    "OCTOBER": 10,
    "NOVEMBER": 11,
    "DECEMBER": 12,
}
_MONTH_PATTERN = "|".join(_MONTHS)
_HEADER_DATE_RE = re.compile(
    rf"\b(?P<month>{_MONTH_PATTERN})\s+(?P<day>\d{{1,2}})"
    rf"(?:\s*(?:,|AND|-|–)\s*(?:(?:{_MONTH_PATTERN})\s+)?\d{{1,2}})*\s*,\s*(?P<year>\d{{4}})\b",
    re.IGNORECASE,
)

_CONGRESS_ORDINALS: dict[str, int] = {
    "FIRST": 1,
    "SECOND": 2,
    "THIRD": 3,
    "FOURTH": 4,
    "FIFTH": 5,
    "SIXTH": 6,
    "SEVENTH": 7,
    "EIGHTH": 8,
    "NINTH": 9,
    "TENTH": 10,
    "ELEVENTH": 11,
    "TWELFTH": 12,
    "THIRTEENTH": 13,
    "FOURTEENTH": 14,
    "FIFTEENTH": 15,
    "SIXTEENTH": 16,
    "SEVENTEENTH": 17,
    "EIGHTEENTH": 18,
    "NINETEENTH": 19,
    "TWENTIETH": 20,
    "TWENTY-FIRST": 21,
    "TWENTY FIRST": 21,
    "TWENTY-SECOND": 22,
    "TWENTY SECOND": 22,
}
_CONGRESS_WORDS_RE = re.compile(
    r"\bONE\s+HUNDRED(?:\s+AND)?\s+(?P<ord>[A-Z]+(?:[-\s][A-Z]+)?)\s+CONGRESS\b",
    re.IGNORECASE,
)
_CONGRESS_NUM_RE = re.compile(r"\b(?P<num>1\d{2})(?:ST|ND|RD|TH)\s+CONGRESS\b", re.IGNORECASE)
_SERIAL_NO_RE = re.compile(r"\bSERIAL\s+No\.?\s*(?P<cong>\d{2,3})[-–](?P<seq>\d+[A-Za-z]?)\b", re.IGNORECASE)

_GPO_HEADER_CUE_RE = re.compile(
    r"(?:U\.S\.\s+GOVERNMENT\s+(?:PRINTING|PUBLISHING)\s+OFFICE|"
    r"HEARING\s+BEFORE\s+THE|SERIAL\s+No\.?\s*\d{2,3}[-–]\d+)",
    re.IGNORECASE,
)

_STATES_TITLE_PATTERN = "|".join(
    re.escape(name).replace(r"\ ", r"\s+") for name in sorted(_STATES, key=len, reverse=True)
)
_ROSTER_LINE_RE = re.compile(
    rf"^(?P<name>[A-Z][A-Za-zÀ-ÿ'’.\- ]+(?:,\s*(?:JR\.?|SR\.?|II|III|IV))?),\s*"
    rf"(?P<state>{_STATES_TITLE_PATTERN})"
    rf"(?:,\s*(?P<role>Chairman|Chairwoman|Chairperson|Chair|Ranking(?:\s+Member)?|Vice\s+Chair(?:man|woman)?))?\s*$",
    re.MULTILINE | re.IGNORECASE,
)
_VISITING_MEMBER_RE = re.compile(
    rf"^(?P<last>[A-Z][A-Za-zÀ-ÿ'’.\- ]+),\s*Hon\.?\s*(?P<first>[A-Z][A-Za-zÀ-ÿ'’.\- ]+?),\s*"
    rf"a\s+(?P<kind>Representative\s+in\s+Congress|U\.S\.\s+Senator|Senator|Delegate|Resident\s+Commissioner)\s+"
    rf"from\s+(?:the\s+(?:State|Commonwealth)\s+of\s+)?(?P<state>{_STATES_TITLE_PATTERN})\b",
    re.MULTILINE | re.IGNORECASE,
)
_PRESIDING_RE = re.compile(
    r"The\s+(?:Subcommittee|Subcommittees|Committee)\s+met[^\n]*?\bHon\.\s+"
    r"(?P<name>[A-Z][A-Za-zÀ-ÿ'’.\- ]+?)\s*(?:\[|\(|,\s*(?:Chair|Presiding))",
    re.IGNORECASE,
)

# Multi-line ALL-CAPS "STATEMENT(S) OF ..." heading inside the hearing body.
_STATEMENT_HEADING_START_RE = re.compile(r"^(?:OPENING\s+)?STATEMENTS?\s+OF\s+", re.MULTILINE)
_ALLCAPS_CONT_LINE_RE = re.compile(r"^[A-Z0-9][A-Z0-9 ,.;:()'’/\-&]+$")

# Witness list entry paired with "Prepared statement of <Title> <Surname>" in CONTENTS -> WITNESSES.
_PREPARED_STMT_RE = re.compile(
    r"^Prepared[ \t]+statement[ \t]+of[ \t]+"
    r"(?P<title>(?:Mr\.|Mrs\.|Ms\.|Miss|Dr\.|Secretary|General|Major[ \t]+General|Lieutenant[ \t]+General|"
    r"Brigadier[ \t]+General|MG|LTG|BG|Rear[ \t]+Admiral|Vice[ \t]+Admiral|Admiral|RADM|VADM|ADM|"
    r"Colonel|COL|Captain|CAPT|Commander|CMDR|Major|MAJ|Corporal|Sergeant|Chaplain|Judge|Chief[ \t]+Judge|"
    r"Hon\.|Congressman|Congresswoman|Representative|Senator|Director|Commissioner))"
    r"[ \t]+(?P<surname>[A-Z][A-Za-zÀ-ÿ'’\-]+(?:[ \t]+(?:de|del|van|von|la|le|da|di|du|st\.?)?[ \t]*[A-Z][A-Za-zÀ-ÿ'’\-]+)?)",
    re.MULTILINE | re.IGNORECASE,
)

_WITNESS_ROLE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:SECRETARY|UNDER\s+SECRETARY|DEPUTY\s+SECRETARY|ASSISTANT\s+SECRETARY)\b", re.I), "sec"),
    (
        re.compile(
            r"\b(?:GENERAL|ADMIRAL|COLONEL|MAJOR|CAPTAIN|COMMANDER|LIEUTENANT|BRIGADIER|"
            r"SERGEANT|CORPORAL|ADJUTANT\s+GENERAL|NATIONAL\s+GUARD|USA|USAF|USN|USMC|USCG|"
            r"MG|LTG|BG|RADM|VADM|ADM|COL)\b",
            re.I,
        ),
        "military",
    ),
    (re.compile(r"\b(?:CHIEF\s+JUDGE|JUDGE)\b", re.I), "judge"),
    (re.compile(r"\b(?:DIRECTOR|EXECUTIVE\s+DIRECTOR|ASSOCIATE\s+DIRECTOR)\b", re.I), "director"),
    (re.compile(r"\bCOMMISSIONER\b", re.I), "commissioner"),
    (re.compile(r"\bGOVERNOR\b", re.I), "gov"),
    (re.compile(r"\bAMBASSADOR\b", re.I), "amb"),
    (re.compile(r"\bATTORNEY\s+GENERAL\b", re.I), "ag"),
    (re.compile(r"\bINSPECTOR\s+GENERAL\b", re.I), "ig"),
)

_TITLE_PREFIX_STRIP_RE = re.compile(
    r"^(?:(?:THE\s+)?HONORABLE|HON\.?|CHAIRMAN|CHAIRWOMAN|CHAIRPERSON|CHAIR|"
    r"CONGRESSMAN|CONGRESSWOMAN|REPRESENTATIVE|REP\.?|SENATOR|SEN\.?|"
    r"SECRETARY|DEPUTY\s+SECRETARY|UNDER\s+SECRETARY|ASSISTANT\s+SECRETARY|"
    r"CHIEF\s+JUDGE|JUDGE|GENERAL|LIEUTENANT\s+GENERAL|MAJOR\s+GENERAL|BRIGADIER\s+GENERAL|"
    r"MG|LTG|BG|ADMIRAL|VICE\s+ADMIRAL|REAR\s+ADMIRAL|RADM|VADM|ADM|"
    r"COLONEL|LIEUTENANT\s+COLONEL|COL|MAJOR|CAPTAIN|COMMANDER|CORPORAL|SERGEANT|CHAPLAIN|"
    r"DR\.?|MR\.?|MRS\.?|MS\.?|MISS)\s+",
    re.IGNORECASE,
)
_CREDENTIAL_OR_SUFFIX_RE = re.compile(
    r"^(?:JR\.?|SR\.?|II|III|IV|M\.?D\.?|PH\.?D\.?|ED\.?D\.?|ESQ\.?|D\.?O\.?|J\.?D\.?|"
    r"R\.?N\.?|L\.?C\.?S\.?W\.?|M\.?P\.?H\.?|M\.?S\.?W\.?|M\.?B\.?A\.?|P\.?E\.?|C\.?P\.?A\.?|"
    r"USA|USAF|USN|USMC|USCG|USAR|ARNG|\(RET\.?\)|RET\.?)$",
    re.IGNORECASE,
)
_SUFFIX_ONLY_RE = re.compile(r"^(?:JR\.?|SR\.?|II|III|IV)$", re.IGNORECASE)

_VTT_MARKUP_RE = re.compile(
    r"</?(?:c|v|lang|b|i|u|ruby|rt)(?:[.\s][^<>]*)?>"
    r"|<(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}>"
)
_WORD_TOK_RE = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")

# Bare-chair institutional qualifiers (case-insensitive) that refer to an external/generic
# or subcommittee chair rather than the full committee presiding chair.
_LOWERCASE_EXTERNAL_CHAIR_RE = re.compile(
    r"^[ \t]+(?:of|for)[ \t]+(?:the[ \t]+)?(?:(?:sub)?committee|board|commission|panel|federal|bank|agency|department|united\s+states)\b",
    re.IGNORECASE,
)

# Explicit in-transcript chair anchor detector for corroborating undated snapshot chairs.
_EXPLICIT_CHAIR_MENTION_RE = re.compile(
    r"\b(?P<title>CHAIR(?:MAN|WOMAN|PERSON)?)[ \t]+(?P<surname>[A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+)?)\b",
    re.IGNORECASE,
)

_RECASE_TITLE_WORDS: frozenset[str] = frozenset(
    {
        "sen",
        "senator",
        "senators",
        "sens",
        "rep",
        "representative",
        "representatives",
        "reps",
        "congressman",
        "congresswoman",
        "chairman",
        "chairwoman",
        "chairperson",
        "chair",
        "ranking",
        "member",
        "mr",
        "mrs",
        "ms",
        "miss",
        "mx",
        "dr",
        "hon",
        "honorable",
        "prof",
        "professor",
        "rev",
        "reverend",
        "madam",
        "the",
        "attorney",
        "general",
        "inspector",
        "solicitor",
        "surgeon",
        "secretary",
        "director",
        "commissioner",
        "governor",
        "gov",
        "ambassador",
        "amb",
        "judge",
        "justice",
        "chief",
        "presiding",
        "officer",
        "gen",
        "adm",
        "admiral",
        "col",
        "colonel",
        "maj",
        "major",
        "capt",
        "captain",
        "cmdr",
        "commander",
        "sgt",
        "sergeant",
        "state",
        "former",
        "retired",
    }
)

_HOST_TO_COMMITTEE_KEY: dict[str, str] = {
    "veterans.house.gov": "hsvr00",
    "democrats-veterans.house.gov": "hsvr00",
    "republicans-veterans.house.gov": "hsvr00",
}

_COMMITTEE_NAME_FALLBACK: dict[tuple[str, str], str] = {
    ("house", "committee on veterans' affairs"): "hsvr00",
    ("house", "committee on veterans affairs"): "hsvr00",
}


def sha256_text(text: str) -> str:
    """Return canonical lowercase SHA-256 hex digest of UTF-8 text."""
    return sha256(text.encode("utf-8")).hexdigest()


def compact_json(value: Any) -> str:
    """Compact deterministic JSON matching ``cited_authorities.dumps``."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def congress_from_date(day: date) -> int:
    """Derive U.S. Congress number from a calendar date (Jan 3 noon boundary)."""
    cong = (day.year - 1789) // 2 + 1
    if day.month == 1 and day.day < 3 and day.year % 2 == 1:
        cong -= 1
    return cong


def _coerce_optional_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        return date.fromisoformat(value.strip()[:10])
    return None


@dataclass(frozen=True, slots=True)
class MemberTerm:
    chamber: str
    state: str
    start: date | None
    end: date | None
    party: str | None = None
    district: int | None = None

    def active_on(self, day: date | None) -> bool:
        if day is None:
            return True
        if self.start is not None and day < self.start:
            return False
        if self.end is not None and day > self.end:
            return False
        return True


@dataclass(frozen=True, slots=True)
class MemberRecord:
    bioguide_id: str
    name: str
    terms: tuple[MemberTerm, ...]


@dataclass(frozen=True, slots=True)
class CommitteeRosterRow:
    congress: int
    system_code: str
    bioguide_id: str
    title: str | None = None
    rank: int | None = None
    party: str | None = None
    edition_date: date | None = None


@dataclass(frozen=True, slots=True)
class HearingWitnessRow:
    witness_key: str
    name: str
    person_key: str | None = None
    position: str | None = None
    organization: str | None = None
    bioguide_id: str | None = None
    matched_bioguide_id: str | None = None
    witness_type: str | None = None


@dataclass(frozen=True, slots=True)
class GpoHearingMetadata:
    hearing_date: date | None
    date_basis: str | None
    congress: int | None
    congress_basis: str | None
    committee_key: str | None
    committee_basis: str | None
    chamber: str | None
    subcommittee_names: tuple[str, ...]
    is_subcommittee_hearing: bool
    is_joint_hearing: bool
    serial_no: str | None
    presiding_name: str | None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["hearing_date"] = self.hearing_date.isoformat() if self.hearing_date else None
        data["subcommittee_names"] = list(self.subcommittee_names)
        return data


@dataclass(frozen=True, slots=True)
class SpeakerTurnRecord:
    turn_index: int
    span_start: int
    span_end: int
    matched_text: str
    speaker_person_id: str | None
    status: str
    rule: str
    candidates: tuple[str, ...]
    score: float
    margin: float
    reason: str | None
    source_field: str
    source_digest: str

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["candidates"] = list(self.candidates)
        return data


@dataclass(frozen=True, slots=True)
class ProseMentionOutput:
    source_digest: str
    mentioned_person: tuple[str, ...]
    person_occurrences: str
    abstained_mentions: tuple[dict[str, Any], ...]
    matched_count: int
    ambiguous_count: int
    nil_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_digest": self.source_digest,
            "mentioned_person": list(self.mentioned_person),
            "person_occurrences": self.person_occurrences,
            "abstained_mentions": list(self.abstained_mentions),
            "matched_count": self.matched_count,
            "ambiguous_count": self.ambiguous_count,
            "nil_count": self.nil_count,
        }


@dataclass(frozen=True, slots=True)
class GpoTranscriptCanaryResult:
    link_key: str
    title: str | None
    metadata: GpoHearingMetadata
    roster_size: int
    roster_member_count: int
    roster_witness_count: int
    chair_ids: tuple[str, ...]
    same_surname_groups: dict[str, list[str]]
    source_digest: str
    speaker_turns: tuple[SpeakerTurnRecord, ...]
    prose: ProseMentionOutput

    def to_dict(self) -> dict[str, Any]:
        return {
            "link_key": self.link_key,
            "title": self.title,
            "metadata": self.metadata.to_dict(),
            "roster_size": self.roster_size,
            "roster_member_count": self.roster_member_count,
            "roster_witness_count": self.roster_witness_count,
            "chair_ids": list(self.chair_ids),
            "same_surname_groups": self.same_surname_groups,
            "source_digest": self.source_digest,
            "speaker_turns": [t.to_dict() for t in self.speaker_turns],
            "prose": self.prose.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class VttCue:
    ordinal: int
    start: str
    end: str
    text: str


@dataclass(frozen=True, slots=True)
class VttDedupToken:
    text: str
    start: str
    end: str
    char_start: int
    char_end: int


@dataclass(frozen=True, slots=True)
class VttDedupResult:
    format_kind: str
    raw_cue_count: int
    emitted_cue_count: int
    dropped_cue_count: int
    raw_token_count: int
    dedup_token_count: int
    token_reduction_pct: float
    text: str
    source_digest: str
    tokens: tuple[VttDedupToken, ...]


@dataclass(frozen=True, slots=True)
class SenateVttCanaryResult:
    video_key: str
    event_id: int | None
    hearing_date: date | None
    congress: int | None
    committee_key: str | None
    format_kind: str
    roster_size: int
    roster_member_count: int
    roster_witness_count: int
    chair_ids: tuple[str, ...]
    seat_predecessor_substitutions: tuple[tuple[str, str], ...]
    same_surname_groups: dict[str, list[str]]
    dedup: VttDedupResult
    prose: ProseMentionOutput


class MemberCatalog:
    """Dated congressional member lookup supporting exact grounding and seat-predecessor resolution."""

    def __init__(self, members: Iterable[MemberRecord]) -> None:
        self.by_bioguide: dict[str, MemberRecord] = {}
        self._by_role_state: dict[tuple[str, str], list[tuple[str, str, Any, MemberTerm]]] = defaultdict(list)
        entries: list[PersonRosterEntry] = []

        for rec in members:
            self.by_bioguide[rec.bioguide_id] = rec
            norm = normalize_person_name(rec.name)
            for term in rec.terms:
                role = "rep" if term.chamber.lower() == "house" else "sen"
                st = (term.state or "").upper()
                entries.append(
                    PersonRosterEntry(
                        entity_id=rec.bioguide_id,
                        full_name=rec.name,
                        roles=(role,),
                        state=st or None,
                        active_start=term.start,
                        active_end=term.end,
                    )
                )
                if st:
                    self._by_role_state[(role, st)].append((rec.bioguide_id, rec.name, norm, term))

        self.index = PersonMentionIndex(entries, end_inclusive=True)

    @classmethod
    def from_parquet(cls, members_path: Path | str) -> MemberCatalog:
        import pyarrow.parquet as pq

        table = pq.read_table(members_path, columns=["bioguide_id", "name", "terms"])
        records: list[MemberRecord] = []
        for row in table.to_pylist():
            terms = tuple(
                MemberTerm(
                    chamber=str(t.get("chamber") or "").lower(),
                    state=str(t.get("state") or "").upper(),
                    start=_coerce_optional_date(t.get("start")),
                    end=_coerce_optional_date(t.get("end")),
                    party=t.get("party"),
                    district=t.get("district"),
                )
                for t in (row.get("terms") or ())
            )
            records.append(MemberRecord(bioguide_id=row["bioguide_id"], name=row["name"], terms=terms))
        return cls(records)

    def active_term(self, bioguide_id: str, as_of: date | None, *, chamber: str | None = None) -> MemberTerm | None:
        rec = self.by_bioguide.get(bioguide_id)
        if rec is None:
            return None
        for term in rec.terms:
            if chamber and term.chamber != chamber.lower():
                continue
            if term.active_on(as_of):
                return term
        return None

    def ground_member(
        self,
        raw_name: str,
        *,
        state: str | None,
        role: str,
        as_of: date | None,
    ) -> str | None:
        """Deterministically ground a printed Member name to ``bioguide_id`` (fail-closed)."""
        st_code = _normalize_state_code(state)
        res = self.index.resolve_mention(
            raw_name,
            as_of=as_of,
            role=role,
            state=st_code,
            allow_bare_surname=False,
        )
        if res.status == LinkStatus.MATCHED and res.entity_id:
            return res.entity_id
        if not st_code:
            return None
        parsed = normalize_person_name(raw_name)
        if not parsed.last:
            return None
        pool = [
            (bio, name, nm)
            for bio, name, nm, term in self._by_role_state.get((role, st_code), ())
            if term.active_on(as_of)
        ]
        # 1. Unique active surname within (role, state, as_of) with suffix & middle-initial guards
        #    (handles nicknames like "Cliff Stearns" -> "Clifford Stearns", "Vic Snyder" -> "Victor Snyder").
        sur_hits = {
            bio
            for bio, _name, nm in pool
            if (nm.last == parsed.last or nm.last.replace(" ", "") == parsed.last.replace(" ", ""))
            and check_suffix_guard(parsed.suffix, nm.suffix)
            and check_middle_initial_guard(parsed.middle, nm.middle)
        }
        if len(sur_hits) == 1:
            return next(iter(sur_hits))
        # 2. Unique maiden/married name token subset (e.g. "Stephanie Herseth" -> "Stephanie Herseth Sandlin").
        p_toks = set((*parsed.given_tokens, *parsed.family_tokens))
        if len(p_toks) >= 2:
            sub_hits = {
                bio
                for bio, _name, nm in pool
                if p_toks.issubset(set((*nm.given_tokens, *nm.family_tokens)))
            }
            if len(sub_hits) == 1:
                return next(iter(sub_hits))
        return None

    def resolve_seat_predecessor(
        self,
        successor_bioguide_id: str,
        *,
        chamber: str,
        as_of: date,
        max_gap_days: int = 180,
    ) -> str | None:
        """Resolve an undated-roster successor to the exact same-seat predecessor active on ``as_of``.

        When a Congress-level ``rosters.parquet`` snapshot reflects a late-Congress appointment
        (e.g. a Senator seated on 2026-07-14 replacing a predecessor whose term ended 2026-07-11),
        a hearing from 2025-02-12 must resolve the seat back to the predecessor active on ``as_of``.
        """
        succ = self.by_bioguide.get(successor_bioguide_id)
        if succ is None:
            return None
        chamber_l = chamber.lower()
        role = "rep" if chamber_l == "house" else "sen"
        future_terms = sorted(
            (t for t in succ.terms if t.chamber == chamber_l and t.start is not None and t.start > as_of),
            key=lambda t: t.start or date.max,
        )
        if not future_terms:
            return None
        succ_term = future_terms[0]
        assert succ_term.start is not None
        candidates: set[str] = set()
        for bio, _name, _nm, term in self._by_role_state.get((role, succ_term.state), ()):
            if bio == successor_bioguide_id:
                continue
            if not term.active_on(as_of):
                continue
            if term.end is None:
                continue
            gap = (succ_term.start - term.end).days
            if 0 <= gap <= max_gap_days:
                if succ_term.district is not None and term.district is not None and term.district != succ_term.district:
                    continue
                if succ_term.party and term.party and succ_term.party != term.party:
                    continue
                candidates.add(bio)
        return next(iter(candidates)) if len(candidates) == 1 else None


def _normalize_state_code(state: str | None) -> str | None:
    if not state:
        return None
    cleaned = " ".join(fold_text(state).split())
    if not cleaned:
        return None
    if len(cleaned) == 2:
        return cleaned.upper()
    return _STATES.get(cleaned)


def _normalize_committee_name(name: str) -> str:
    folded = name.replace("’", "'").replace("`", "'")
    return " ".join(folded.lower().split())


def load_committee_name_lookup(committees_path: Path | str) -> dict[tuple[str, str], str]:
    """Load ``(chamber, normalized_committee_name) -> system_code`` from ``committees.parquet``."""
    import pyarrow.parquet as pq

    table = pq.read_table(committees_path, columns=["system_code", "name", "chamber", "names"])
    lookup: dict[tuple[str, str], str] = dict(_COMMITTEE_NAME_FALLBACK)
    for row in table.to_pylist():
        code = row["system_code"]
        chamber = str(row.get("chamber") or "").lower()
        if not code or not chamber:
            continue
        if row.get("name"):
            lookup[(chamber, _normalize_committee_name(row["name"]))] = code
        for hist in row.get("names") or ():
            if hist.get("name"):
                lookup[(chamber, _normalize_committee_name(hist["name"]))] = code
    return lookup


def load_committee_rosters(rosters_path: Path | str) -> dict[tuple[int, str], list[CommitteeRosterRow]]:
    """Load ``(congress, system_code) -> list[CommitteeRosterRow]`` from ``rosters.parquet``."""
    import pyarrow.parquet as pq

    table = pq.read_table(
        rosters_path,
        columns=["congress", "system_code", "bioguide_id", "title", "rank", "party", "edition_date"],
    )
    grouped: dict[tuple[int, str], list[CommitteeRosterRow]] = defaultdict(list)
    for row in table.to_pylist():
        if row["congress"] is None or not row["system_code"] or not row["bioguide_id"]:
            continue
        grouped[(int(row["congress"]), str(row["system_code"]))].append(
            CommitteeRosterRow(
                congress=int(row["congress"]),
                system_code=str(row["system_code"]),
                bioguide_id=str(row["bioguide_id"]),
                title=row.get("title"),
                rank=row.get("rank"),
                party=row.get("party"),
                edition_date=_coerce_optional_date(row.get("edition_date")),
            )
        )
    return dict(grouped)


# ---------------------------------------------------------------------------
# Canary 1: GPO HTML Hearing Transcripts
# ---------------------------------------------------------------------------


def is_gpo_multispeaker_transcript(text: str | None) -> bool:
    """Return True when inline HTML text is a multi-speaker GPO hearing transcript."""
    if not text or not text.strip():
        return False
    matches = list(_SPEAKER_LINE_RE.finditer(text))
    if len(matches) < 2:
        return False
    labels = {m.group("label").strip().upper() for m in matches}
    if len(labels) < 2:
        return False
    return bool(_GPO_HEADER_CUE_RE.search(text[:3500]))


def extract_gpo_hearing_metadata(
    text: str,
    *,
    document_date: date | str | None = None,
    congress: int | None = None,
    committee_keys: Sequence[str] | None = None,
    page_metadata: Sequence[Mapping[str, Any]] | None = None,
    title: str | None = None,
    committees_lookup: Mapping[tuple[str, str], str] | None = None,
) -> GpoHearingMetadata:
    """Deterministically extract hearing date, Congress, committee, and presiding metadata."""
    head = text[:3500]
    head_norm = head.replace("’", "'")

    # 1. Hearing date
    hearing_date = _coerce_optional_date(document_date)
    date_basis: str | None = "detail.document_date" if hearing_date else None
    if hearing_date is None:
        dm = _HEADER_DATE_RE.search(head_norm)
        if dm is not None:
            hearing_date = date(int(dm.group("year")), _MONTHS[dm.group("month").upper()], int(dm.group("day")))
            date_basis = "gpo_header_date"
    if hearing_date is None and page_metadata:
        for item in page_metadata:
            candidate = _coerce_optional_date(item.get("date"))
            if candidate is not None:
                hearing_date = candidate
                date_basis = "page_metadata.date"
                break

    # 2. Serial number & Congress
    serial_m = _SERIAL_NO_RE.search(head_norm)
    serial_no = f"{serial_m.group('cong')}-{serial_m.group('seq')}" if serial_m else None

    resolved_congress: int | None = int(congress) if congress is not None else None
    congress_basis: str | None = "detail.congress" if resolved_congress is not None else None
    if resolved_congress is None:
        cm = _CONGRESS_WORDS_RE.search(head_norm)
        if cm is not None:
            ord_key = " ".join(cm.group("ord").upper().split())
            ord_val = _CONGRESS_ORDINALS.get(ord_key) or _CONGRESS_ORDINALS.get(ord_key.replace(" ", "-"))
            if ord_val is not None:
                resolved_congress = 100 + ord_val
                congress_basis = "gpo_header_congress"
    if resolved_congress is None:
        num_m = _CONGRESS_NUM_RE.search(head_norm)
        if num_m is not None:
            resolved_congress = int(num_m.group("num"))
            congress_basis = "gpo_header_congress_num"
    if resolved_congress is None and serial_m is not None:
        resolved_congress = int(serial_m.group("cong"))
        congress_basis = "gpo_serial_no"
    if resolved_congress is None and hearing_date is not None:
        resolved_congress = congress_from_date(hearing_date)
        congress_basis = "derived_from_date"

    # 3. Chamber
    chamber: str | None = None
    if re.search(r"HOUSE\s+OF\s+REPRESENTATIVES", head_norm, re.IGNORECASE):
        chamber = "house"
    elif re.search(r"UNITED\s+STATES\s+SENATE", head_norm, re.IGNORECASE):
        chamber = "senate"

    # 4. Committee key (detail.committee_keys -> page_metadata host -> header/title lookup)
    committee_key: str | None = None
    committee_basis: str | None = None
    if committee_keys:
        committee_key = str(committee_keys[0]).lower()
        committee_basis = "detail.committee_keys"
        if chamber is None:
            chamber = "house" if committee_key.startswith("h") else ("senate" if committee_key.startswith("s") else None)
    if committee_key is None and page_metadata:
        for item in page_metadata:
            ctx_url = item.get("context_url") or ""
            host = (urlsplit(ctx_url).hostname or "").lower()
            if host in _HOST_TO_COMMITTEE_KEY:
                committee_key = _HOST_TO_COMMITTEE_KEY[host]
                committee_basis = "page_metadata.context_url"
                break
    if committee_key is None:
        lookup = committees_lookup or _COMMITTEE_NAME_FALLBACK
        for m in re.finditer(r"(?:^|\n)(COMMITTEE\s+ON\s+[^\n]+)", head_norm, re.IGNORECASE):
            cname = _normalize_committee_name(m.group(1))
            if chamber and (chamber, cname) in lookup:
                committee_key = lookup[(chamber, cname)]
                committee_basis = "gpo_header_committee"
                break
        if committee_key is None and title:
            title_norm = _normalize_committee_name(title)
            for (ch, cname), code in lookup.items():
                if (chamber is None or ch == chamber) and cname in title_norm:
                    committee_key = code
                    committee_basis = "detail.title"
                    break

    # 5. Subcommittee & joint-hearing detection
    before_block = head_norm[:1400]
    sub_names = tuple(
        dict.fromkeys(
            " ".join(m.group(0).split()).upper()
            for m in re.finditer(r"SUBCOMMITTEE\s+ON\s+[A-Z0-9 '&\-]+", before_block)
        )
    )
    is_subcommittee = bool(sub_names) or bool(re.search(r"BEFORE\s+THE\s+SUBCOMMITTEES?\s+ON", before_block, re.I))
    is_joint = (
        len(sub_names) >= 2
        or bool(re.search(r"\bJOINT\s+(?:SUBCOMMITTEE\s+)?HEARING\b", before_block, re.I))
        or bool(re.search(r"\bThe\s+Subcommittees\s+met\b", text[:20000], re.I))
    )

    # 6. Explicit presiding officer from opening procedural sentence
    pres_m = _PRESIDING_RE.search(text[:25000])
    presiding_name = " ".join(pres_m.group("name").split()) if pres_m else None

    return GpoHearingMetadata(
        hearing_date=hearing_date,
        date_basis=date_basis,
        congress=resolved_congress,
        congress_basis=congress_basis,
        committee_key=committee_key,
        committee_basis=committee_basis,
        chamber=chamber,
        subcommittee_names=sub_names,
        is_subcommittee_hearing=is_subcommittee,
        is_joint_hearing=is_joint,
        serial_no=serial_no,
        presiding_name=presiding_name,
    )


def _extract_witness_roles(text_segment: str) -> tuple[str, ...]:
    roles = ["witness"]
    for pattern, role in _WITNESS_ROLE_PATTERNS:
        if pattern.search(text_segment):
            roles.append(role)
    return tuple(dict.fromkeys(roles))


def _strip_witness_titles(raw_name: str) -> str:
    cleaned = raw_name.strip(" .,;:")
    while True:
        nxt = _TITLE_PREFIX_STRIP_RE.sub("", cleaned).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    return cleaned


def _parse_witness_name_from_segment(segment: str) -> tuple[str, tuple[str, ...]] | None:
    seg = " ".join(segment.split()).strip(" .,;:")
    if not seg:
        return None
    # Strip leading article typo ("A HON. GUS M. BILIRAKIS") and split "X ON BEHALF OF Y" to speaker X.
    seg = re.sub(r"^(?:A|THE)\s+(?=(?:HON\.?|HONORABLE)\b)", "", seg, flags=re.IGNORECASE)
    seg = re.split(r"\s+ON\s+BEHALF\s+OF\s+", seg, maxsplit=1, flags=re.IGNORECASE)[0].strip(" .,;:")
    if not seg:
        return None
    roles = _extract_witness_roles(seg)
    chunks = [c.strip() for c in seg.split(",")]
    name_parts = [chunks[0]]
    for chunk in chunks[1:]:
        if _CREDENTIAL_OR_SUFFIX_RE.fullmatch(chunk):
            if _SUFFIX_ONLY_RE.fullmatch(chunk):
                name_parts.append(chunk)
            continue
        break
    cleaned = _strip_witness_titles(", ".join(name_parts))
    if not cleaned or len(cleaned.split()) < 2:
        return None
    if is_non_person_or_error_name(cleaned):
        return None
    return cleaned, roles


def _extract_statement_headings(body: str) -> list[str]:
    """Collect single- and multi-line ALL-CAPS ``STATEMENT(S) OF ...`` headings from hearing body."""
    headings: list[str] = []
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        m = _STATEMENT_HEADING_START_RE.match(line)
        if m is not None:
            rest = [line[m.end() :].strip()]
            j = i + 1
            while j < len(lines):
                nxt = lines[j].strip()
                if not nxt or _SPEAKER_LINE_RE.match(nxt) or not _ALLCAPS_CONT_LINE_RE.fullmatch(nxt):
                    break
                rest.append(nxt)
                j += 1
            headings.append(" ".join(p for p in rest if p))
            i = j
            continue
        i += 1
    return headings


def _extract_witnesses_from_contents(witnesses_section: str) -> list[tuple[str, tuple[str, ...], str]]:
    """Extract ``(full_name, roles, raw_line)`` entries from the GPO ``WITNESSES`` table of contents."""
    results: list[tuple[str, tuple[str, ...], str]] = []
    lines = [ln.strip() for ln in witnesses_section.splitlines()]
    for idx, line in enumerate(lines):
        pm = _PREPARED_STMT_RE.match(line)
        if pm is None or idx == 0:
            continue
        surname_tokens = fold_text(pm.group("surname")).split()
        if not surname_tokens:
            continue
        surname_tail = surname_tokens[-1]
        # Gather up to 3 preceding lines belonging to this witness entry (stopping at prior Prepared statement / heading)
        prev_chunks: list[str] = []
        for back in range(1, min(idx, 3) + 1):
            prev = lines[idx - back]
            if not prev or _PREPARED_STMT_RE.match(prev) or prev.endswith(":") or prev.isupper():
                break
            prev_chunks.insert(0, prev)
        if not prev_chunks:
            continue
        joined = " ".join(prev_chunks)
        # Skip visiting Members of Congress (handled separately via _VISITING_MEMBER_RE)
        if re.search(r"\ba\s+(?:Representative\s+in\s+Congress|U\.S\.\s+Senator|Delegate)\b", joined, re.I):
            continue
        roles = _extract_witness_roles(f"{pm.group('title')} {joined}")
        # Find the comma-delimited chunk containing the witness's surname (works for both
        # "Kay L. Daly, Director..." and "MicroTech, LLC, Vienna, VA, Anthony R. Jimenez, President...").
        comma_parts = [c.strip() for c in joined.split(",")]
        for c_idx, chunk in enumerate(comma_parts):
            toks = [t.strip(".").lower() for t in re.findall(r"[A-Za-zÀ-ÿ'’\-]+", chunk)]
            if surname_tail in toks:
                # Handle inverted "Bohan, David, Gladstone, OR"
                if c_idx == 0 and len(toks) == 1 and c_idx + 1 < len(comma_parts):
                    given_cand = comma_parts[c_idx + 1].strip()
                    if 1 <= len(given_cand.split()) <= 3 and not _CREDENTIAL_OR_SUFFIX_RE.fullmatch(given_cand):
                        cand = f"{given_cand} {chunk}"
                        cleaned = _strip_witness_titles(cand)
                        if cleaned and len(cleaned.split()) >= 2 and not is_non_person_or_error_name(cleaned):
                            results.append((cleaned, roles, joined))
                            break
                # Handle suffix in next comma chunk ("Henry E. Brown, Jr.")
                cand = chunk
                if c_idx + 1 < len(comma_parts) and _SUFFIX_ONLY_RE.fullmatch(comma_parts[c_idx + 1]):
                    cand = f"{cand}, {comma_parts[c_idx + 1]}"
                cleaned = _strip_witness_titles(cand)
                if cleaned and len(cleaned.split()) >= 2 and not is_non_person_or_error_name(cleaned):
                    results.append((cleaned, roles, joined))
                    break
    return results


def _same_surname_groups(entries: Sequence[PersonRosterEntry]) -> dict[str, list[str]]:
    by_last: dict[str, set[str]] = defaultdict(set)
    for entry in entries:
        nm = normalize_person_name(entry.full_name)
        if nm.last:
            by_last[nm.last].add(entry.entity_id)
    return {last: sorted(ids) for last, ids in sorted(by_last.items()) if len(ids) >= 2}


def build_gpo_closed_roster(
    text: str,
    metadata: GpoHearingMetadata,
    catalog: MemberCatalog,
    *,
    doc_id: str,
    rosters: Mapping[tuple[int, str], Sequence[CommitteeRosterRow]] | None = None,
) -> tuple[list[PersonRosterEntry], tuple[str, ...], dict[str, list[str]]]:
    """Build dated closed roster ``R(committee, date)`` for a GPO HTML hearing transcript."""
    day = metadata.hearing_date
    chamber = metadata.chamber or "house"
    default_role = "sen" if chamber == "senate" else "rep"

    roster_members: dict[str, dict[str, Any]] = {}
    chair_candidates: set[str] = set()

    # 1. Committee roster: use rosters.parquet if available for (congress, committee_key),
    #    else parse the GPO printed committee + subcommittee header roster.
    parquet_rows = (
        rosters.get((metadata.congress, metadata.committee_key), ())
        if (rosters and metadata.congress is not None and metadata.committee_key)
        else ()
    )
    if parquet_rows:
        for row in parquet_rows:
            bio = row.bioguide_id
            rec = catalog.by_bioguide.get(bio)
            if rec is None:
                continue
            term = catalog.active_term(bio, day, chamber=chamber)
            if term is None and day is not None:
                pred = catalog.resolve_seat_predecessor(bio, chamber=chamber, as_of=day)
                if pred and pred in catalog.by_bioguide:
                    bio = pred
                    rec = catalog.by_bioguide[bio]
                    term = catalog.active_term(bio, day, chamber=chamber)
            if term is None:
                continue
            roster_members[bio] = {
                "name": rec.name,
                "state": term.state,
                "aliases": set(),
                "roles": {default_role},
            }
            if row.title and "chair" in row.title.lower() and "vice" not in row.title.lower():
                chair_candidates.add(bio)
    else:
        contents_m = re.search(r"\nC\s*O\s*N\s*T\s*E\s*N\s*T\s*S\b", text)
        head = text[: contents_m.start()] if contents_m else text[:6000]
        sub_m = re.search(r"\nSUBCOMMITTEE\s+ON\s+", head)
        sections = [(head[: sub_m.start()], False), (head[sub_m.start() :], True)] if sub_m else [(head, False)]
        for section, is_sub_sec in sections:
            for m in _ROSTER_LINE_RE.finditer(section):
                raw_name = " ".join(m.group("name").split())
                st_raw = m.group("state").strip()
                role_str = (m.group("role") or "").strip()
                bio = catalog.ground_member(raw_name, state=st_raw, role=default_role, as_of=day)
                if bio is None:
                    continue
                rec = catalog.by_bioguide[bio]
                st_code = _normalize_state_code(st_raw)
                info = roster_members.setdefault(
                    bio,
                    {"name": rec.name, "state": st_code, "aliases": set(), "roles": {default_role}},
                )
                if fold_text(raw_name) != fold_text(rec.name):
                    info["aliases"].add(raw_name)
                if role_str and "chair" in role_str.lower() and "vice" not in role_str.lower():
                    if (metadata.is_subcommittee_hearing and is_sub_sec) or (
                        not metadata.is_subcommittee_hearing and not is_sub_sec
                    ):
                        chair_candidates.add(bio)

    # 2. Visiting Members of Congress listed in WITNESSES or "Also Present:" lines.
    met_m = re.search(r"\nThe\s+(?:Subcommittee|Subcommittees|Committee)\s+met\b", text, re.IGNORECASE)
    w_m = re.search(r"\nWITNESSES\n", text)
    witnesses_section = ""
    if w_m is not None:
        w_end = met_m.start() if (met_m and met_m.start() > w_m.start()) else min(len(text), w_m.start() + 12000)
        witnesses_section = text[w_m.start() : w_end]
        stop_m = re.search(
            r"\n(?:SUBMISSIONS\s+FOR\s+THE\s+RECORD|MATERIAL\s+SUBMITTED\s+FOR\s+THE\s+RECORD|APPENDIX)\b",
            witnesses_section,
        )
        if stop_m is not None:
            witnesses_section = witnesses_section[: stop_m.start()]
        for vm in _VISITING_MEMBER_RE.finditer(witnesses_section):
            v_name = f"{vm.group('first').strip()} {vm.group('last').strip()}"
            v_role = "sen" if "senator" in vm.group("kind").lower() else "rep"
            bio = catalog.ground_member(v_name, state=vm.group("state").strip(), role=v_role, as_of=day)
            if bio and bio not in roster_members:
                rec = catalog.by_bioguide[bio]
                st_code = _normalize_state_code(vm.group("state").strip())
                roster_members[bio] = {
                    "name": rec.name,
                    "state": st_code,
                    "aliases": {v_name} if fold_text(v_name) != fold_text(rec.name) else set(),
                    "roles": {v_role},
                }

    # 3. Presiding chair resolution: explicit procedural "Hon. X [...] presiding." overrides
    #    header role ambiguity (especially on joint subcommittee hearings).
    presiding_bio: str | None = None
    if metadata.presiding_name:
        pres_res = catalog.index.resolve_mention(
            metadata.presiding_name,
            as_of=day,
            role=default_role,
            allow_bare_surname=False,
        )
        if pres_res.status == LinkStatus.MATCHED and pres_res.entity_id and pres_res.entity_id in roster_members:
            presiding_bio = pres_res.entity_id

    if presiding_bio is not None:
        final_chairs = (presiding_bio,)
    elif len(chair_candidates) == 1 and not metadata.is_joint_hearing:
        final_chairs = tuple(sorted(chair_candidates))
    else:
        final_chairs = ()

    member_entries = [
        PersonRosterEntry(
            entity_id=bio,
            full_name=info["name"],
            aliases=tuple(sorted(info["aliases"])),
            roles=tuple(sorted(info["roles"])),
            state=info["state"],
            active_start=day,
            active_end=day,
            is_chair=(bio in final_chairs),
        )
        for bio, info in sorted(roster_members.items())
    ]
    member_only_index = PersonMentionIndex(member_entries, end_inclusive=True)

    # 4. Hearing witnesses from both body STATEMENT(S) OF headings and CONTENTS WITNESSES.
    witness_by_key: dict[str, dict[str, Any]] = {}

    def _register_witness(wname: str, wroles: tuple[str, ...], raw_context: str) -> None:
        # Skip if already matched to a committee/visiting Member in this hearing.
        if member_only_index.resolve_mention(wname, as_of=day, allow_bare_surname=False).status == LinkStatus.MATCHED:
            return
        # Check if an explicit Member title ("Hon. Nick Lampson") grounds to a visiting Member.
        if re.search(r"\b(?:HON\.?|CONGRESSMAN|CONGRESSWOMAN|REPRESENTATIVE|SENATOR)\b", raw_context, re.I):
            m_check = catalog.index.resolve_mention(wname, as_of=day, allow_bare_surname=False)
            if m_check.status == LinkStatus.MATCHED and m_check.entity_id:
                bio = m_check.entity_id
                if bio not in roster_members:
                    rec = catalog.by_bioguide[bio]
                    term = catalog.active_term(bio, day)
                    role = "sen" if (term and term.chamber == "senate") else "rep"
                    roster_members[bio] = {
                        "name": rec.name,
                        "state": term.state if term else None,
                        "aliases": {wname} if fold_text(wname) != fold_text(rec.name) else set(),
                        "roles": {role},
                    }
                return
        norm = normalize_person_name(wname)
        if not norm.name_key or not norm.last:
            return
        # Deduplicate witness entries that share surname + compatible given name within the same hearing
        # (e.g. "Glenn D. Haggstrom" in CONTENTS + "GLENN HAGGSTROM" in STATEMENT OF).
        existing_key: str | None = None
        for key, existing in witness_by_key.items():
            ex_norm = existing["norm"]
            if ex_norm.last == norm.last and (
                ex_norm.effective_given == norm.effective_given
                or ex_norm.first == norm.first
                or (
                    ex_norm.effective_given
                    and norm.effective_given
                    and (
                        norm.effective_given in nicknames_for(ex_norm.effective_given)
                        or ex_norm.effective_given in nicknames_for(norm.effective_given)
                    )
                )
            ):
                existing_key = key
                break
        if existing_key is not None:
            witness_by_key[existing_key]["roles"].update(wroles)
            if fold_text(wname) != fold_text(witness_by_key[existing_key]["name"]):
                witness_by_key[existing_key]["aliases"].add(wname)
            return
        wid = f"witness:{sha256(f'{doc_id}:{norm.name_key}'.encode('utf-8')).hexdigest()[:12]}"
        witness_by_key[wid] = {
            "name": wname,
            "norm": norm,
            "roles": set(wroles),
            "aliases": set(),
        }

    body_start = met_m.start() if met_m is not None else 0
    for heading in _extract_statement_headings(text[body_start:]):
        if re.match(r"^(?:CHAIRMAN|CHAIRWOMAN|CHAIRPERSON|RANKING)\b", heading, re.I):
            continue
        segments = re.split(r"[;,]\s*ACCOMPANIED\s+BY\s+|;\s*(?:AND\s+)?", heading, flags=re.I)
        for seg in segments:
            parsed_w = _parse_witness_name_from_segment(seg)
            if parsed_w is not None:
                _register_witness(parsed_w[0], parsed_w[1], seg)

    if witnesses_section:
        for wname, wroles, raw_line in _extract_witnesses_from_contents(witnesses_section):
            _register_witness(wname, wroles, raw_line)

    final_entries: list[PersonRosterEntry] = [
        PersonRosterEntry(
            entity_id=bio,
            full_name=info["name"],
            aliases=tuple(sorted(info["aliases"])),
            roles=tuple(sorted(info["roles"])),
            state=info["state"],
            active_start=day,
            active_end=day,
            is_chair=(bio in final_chairs),
        )
        for bio, info in sorted(roster_members.items())
    ]
    for wid, winfo in sorted(witness_by_key.items()):
        final_entries.append(
            PersonRosterEntry(
                entity_id=wid,
                full_name=winfo["name"],
                aliases=tuple(sorted(winfo["aliases"])),
                roles=tuple(sorted(winfo["roles"])),
                active_start=day,
                active_end=day,
            )
        )

    return final_entries, final_chairs, _same_surname_groups(final_entries)


# ---------------------------------------------------------------------------
# Shared Prose Mention Extractor (Strict Separation + source_digest Parity)
# ---------------------------------------------------------------------------


def _build_recase_vocab(entries: Sequence[PersonRosterEntry]) -> frozenset[str]:
    vocab: set[str] = set(_RECASE_TITLE_WORDS)
    for st in _STATES:
        vocab.update(st.split())
    for entry in entries:
        for raw in (entry.full_name, *entry.aliases):
            nm = normalize_person_name(raw)
            for tok in (*nm.given_tokens, *nm.family_tokens):
                if tok:
                    vocab.add(tok)
                    vocab.update(nicknames_for(tok))
                    vocab.update(formal_names_for(tok))
            if nm.suffix:
                vocab.add(nm.suffix)
        if entry.nickname:
            vocab.add(fold_text(entry.nickname))
    return frozenset(vocab)


def recase_allcaps_preserving_offsets(text: str, entries: Sequence[PersonRosterEntry]) -> str:
    """Selectively recase ALL-CAPS CEA-608 text while preserving exact 1:1 character offsets.

    ``PersonMentionIndex.scan`` relies on capitalization to distinguish proper-name boundaries
    from surrounding prose words. In ALL-CAPS CEA-608 captions, every word starts uppercase,
    causing the following-proper-word guard to drop valid mentions such as
    ``THANK YOU SENATOR GRASSLEY FOR HOLDING THIS HEARING``. Lowercasing non-vocabulary words
    while preserving token character length restores full recall with exact offset parity.
    """
    proper_vocab = _build_recase_vocab(entries)

    def _repl(match: re.Match[str]) -> str:
        word = match.group(0)
        base = word.split("'")[0].split("’")[0].lower()
        out = (word[0].upper() + word[1:].lower()) if base in proper_vocab else word.lower()
        return out if len(out) == len(word) else word

    recased = _WORD_TOK_RE.sub(_repl, text)
    if len(recased) != len(text):
        raise ValueError("ALL-CAPS recasing altered character offsets")
    return recased


def _token_time_bounds(
    tokens: Sequence[VttDedupToken] | None,
    span_start: int,
    span_end: int,
) -> tuple[str | None, str | None]:
    if not tokens:
        return None, None
    # Binary search for first token with char_end > span_start
    lo, hi = 0, len(tokens)
    while lo < hi:
        mid = (lo + hi) // 2
        if tokens[mid].char_end <= span_start:
            lo = mid + 1
        else:
            hi = mid
    starts: list[str] = []
    ends: list[str] = []
    idx = lo
    while idx < len(tokens) and tokens[idx].char_start < span_end:
        starts.append(tokens[idx].start)
        ends.append(tokens[idx].end)
        idx += 1
    if not starts:
        return None, None
    return starts[0], ends[-1]


def extract_prose_mentions(
    index: PersonMentionIndex,
    raw_text: str,
    *,
    as_of: date | str | None,
    scan_text: str | None = None,
    exclude_spans: Sequence[tuple[int, int]] = (),
    source_field: str = "body",
    vtt_tokens: Sequence[VttDedupToken] | None = None,
    margin_delta: float = DEFAULT_MARGIN_DELTA,
    include_chair_coref: bool = True,
) -> ProseMentionOutput:
    """Scan prose mentions with strict span/digest verification and ``NIL``/``AMBIGUOUS`` abstention.

    Any match overlapping ``exclude_spans`` (such as GPO speaker-label prefixes) is excluded
    so structured speaker attribution and prose mentions remain strictly disjoint.
    """
    text_to_scan = raw_text if scan_text is None else scan_text
    if len(text_to_scan) != len(raw_text):
        raise ValueError("scan_text must have identical character length to raw_text for offset parity")
    source_digest = sha256_text(raw_text)
    raw_matches = index.scan(
        text_to_scan,
        as_of=as_of,
        include_chair_coref=include_chair_coref,
        margin_delta=margin_delta,
    )

    matched_occurrences: list[dict[str, Any]] = []
    abstained: list[dict[str, Any]] = []
    mentioned_ids: set[str] = set()
    ambiguous_count = 0
    nil_count = 0

    for m in raw_matches:
        if any(m.start < ex_end and m.end > ex_start for ex_start, ex_end in exclude_spans):
            continue
        if not (0 <= m.start < m.end <= len(raw_text)):
            raise ValueError(f"Mention span ({m.start}, {m.end}) outside text bounds ({len(raw_text)})")
        verbatim_quote = raw_text[m.start : m.end]
        if verbatim_quote.lower() != m.quote.lower():
            raise ValueError(f"Offset parity mismatch: raw={verbatim_quote!r} vs match={m.quote!r}")

        # Guard against lowercase institutional bare-chair qualifiers ("the chair of the subcommittee").
        status = m.status
        entity_id = m.entity_id
        reason = m.reason
        if status == LinkStatus.MATCHED and m.rule.endswith("chair_coref"):
            tail = raw_text[m.end : m.end + 80]
            if _LOWERCASE_EXTERNAL_CHAIR_RE.match(tail):
                status = LinkStatus.NIL
                entity_id = None
                reason = "external_chair_qualifier"

        cue_start, cue_end = _token_time_bounds(vtt_tokens, m.start, m.end)

        if status == LinkStatus.MATCHED and entity_id is not None:
            mentioned_ids.add(entity_id)
            occ: dict[str, Any] = {
                "person_id": entity_id,
                "matched_text": verbatim_quote,
                "source_field": source_field,
                "source_digest": source_digest,
                "span_start": m.start,
                "span_end": m.end,
                "rule": m.rule,
                "score": m.score,
                "margin": m.margin,
            }
            if cue_start is not None and cue_end is not None:
                occ["cue_start"] = cue_start
                occ["cue_end"] = cue_end
            matched_occurrences.append(occ)
        else:
            if status == LinkStatus.AMBIGUOUS:
                ambiguous_count += 1
            else:
                nil_count += 1
            ab: dict[str, Any] = {
                "status": status.value,
                "matched_text": verbatim_quote,
                "source_field": source_field,
                "source_digest": source_digest,
                "span_start": m.start,
                "span_end": m.end,
                "rule": m.rule,
                "candidates": list(m.candidates),
                "score": m.score,
                "margin": m.margin,
                "reason": reason,
            }
            if cue_start is not None and cue_end is not None:
                ab["cue_start"] = cue_start
                ab["cue_end"] = cue_end
            abstained.append(ab)

    return ProseMentionOutput(
        source_digest=source_digest,
        mentioned_person=tuple(sorted(mentioned_ids)),
        person_occurrences=compact_json(matched_occurrences),
        abstained_mentions=tuple(abstained),
        matched_count=len(matched_occurrences),
        ambiguous_count=ambiguous_count,
        nil_count=nil_count,
    )


def analyze_gpo_transcript(
    text: str,
    *,
    link_key: str,
    catalog: MemberCatalog,
    title: str | None = None,
    document_date: date | str | None = None,
    congress: int | None = None,
    committee_keys: Sequence[str] | None = None,
    page_metadata: Sequence[Mapping[str, Any]] | None = None,
    rosters: Mapping[tuple[int, str], Sequence[CommitteeRosterRow]] | None = None,
    committees_lookup: Mapping[tuple[str, str], str] | None = None,
    margin_delta: float = DEFAULT_MARGIN_DELTA,
) -> GpoTranscriptCanaryResult:
    """Run Canary 1 (closed-roster speaker attribution + separated prose mentions) on one GPO transcript."""
    metadata = extract_gpo_hearing_metadata(
        text,
        document_date=document_date,
        congress=congress,
        committee_keys=committee_keys,
        page_metadata=page_metadata,
        title=title,
        committees_lookup=committees_lookup,
    )
    entries, chair_ids, same_surnames = build_gpo_closed_roster(
        text,
        metadata,
        catalog,
        doc_id=link_key,
        rosters=rosters,
    )
    index = PersonMentionIndex(entries, end_inclusive=True, margin_delta=margin_delta)
    source_digest = sha256_text(text)

    raw_turns = index.scan_speakers(text, as_of=metadata.hearing_date, margin_delta=margin_delta)
    speaker_turns: list[SpeakerTurnRecord] = []
    speaker_spans: list[tuple[int, int]] = []
    for turn_idx, m in enumerate(raw_turns):
        if text[m.start : m.end] != m.quote:
            raise ValueError(f"Speaker span mismatch in {link_key} at turn {turn_idx}")
        speaker_spans.append((m.start, m.end))
        speaker_turns.append(
            SpeakerTurnRecord(
                turn_index=turn_idx,
                span_start=m.start,
                span_end=m.end,
                matched_text=m.quote,
                speaker_person_id=m.entity_id,
                status=m.status.value,
                rule=m.rule,
                candidates=m.candidates,
                score=m.score,
                margin=m.margin,
                reason=m.reason,
                source_field="body",
                source_digest=source_digest,
            )
        )

    prose = extract_prose_mentions(
        index,
        text,
        as_of=metadata.hearing_date,
        exclude_spans=speaker_spans,
        source_field="body",
        margin_delta=margin_delta,
    )

    witness_count = sum(1 for e in entries if e.entity_id.startswith("witness:"))
    member_count = len(entries) - witness_count

    return GpoTranscriptCanaryResult(
        link_key=link_key,
        title=title,
        metadata=metadata,
        roster_size=len(entries),
        roster_member_count=member_count,
        roster_witness_count=witness_count,
        chair_ids=chair_ids,
        same_surname_groups=same_surnames,
        source_digest=source_digest,
        speaker_turns=tuple(speaker_turns),
        prose=prose,
    )


# ---------------------------------------------------------------------------
# Canary 2: Dual-Format Senate VTT Deduplicator & Closed-Roster Scanner
# ---------------------------------------------------------------------------


def clean_vtt_cue_text(lines: Sequence[str]) -> str:
    """Strip inline WebVTT tags/entities and collapse internal whitespace."""
    joined = " ".join(line.strip() for line in lines if line and line.strip())
    stripped = _VTT_MARKUP_RE.sub("", joined)
    return " ".join(unescape(stripped).split())


def parse_vtt_segment_cues(vtt_text: str, *, ordinal: int) -> list[VttCue]:
    """Parse one WebVTT segment into normalized ``VttCue`` rows."""
    cues: list[VttCue] = []
    for cue in parsed_cues(vtt_text):
        cleaned = clean_vtt_cue_text(cue.text)
        if cleaned:
            cues.append(VttCue(ordinal=ordinal, start=cue.start, end=cue.end, text=cleaned))
    return cues


def _tok_norm(token: str) -> str:
    stripped = token.rstrip(".,!?;:\"'").upper()
    return stripped or token.upper()


def detect_vtt_format(cues: Sequence[VttCue], *, source_url: str | None = None) -> str:
    """Detect whether a Senate WebVTT track is ``pop_on`` (``msl3archive``) or ``cea608_rollup`` (``media-srs``)."""
    if source_url:
        host = (urlsplit(source_url).hostname or "").lower()
        if "media-srs" in host:
            return "cea608_rollup"
        if "msl3archive" in host:
            return "pop_on"
    alpha_total = 0
    alpha_upper = 0
    overlap_pairs = 0
    checked_pairs = 0
    prev_norms: list[str] = []
    for cue in cues[:200]:
        for ch in cue.text:
            if ch.isalpha():
                alpha_total += 1
                if ch.isupper():
                    alpha_upper += 1
        norms = [_tok_norm(t) for t in cue.text.split()]
        if prev_norms and norms:
            checked_pairs += 1
            limit = min(len(prev_norms), len(norms))
            if any(prev_norms[-k:] == norms[:k] for k in range(limit, 1, -1)):
                overlap_pairs += 1
        prev_norms = norms
    upper_ratio = (alpha_upper / alpha_total) if alpha_total else 0.0
    if upper_ratio >= 0.85 and (checked_pairs == 0 or overlap_pairs / checked_pairs >= 0.25):
        return "cea608_rollup"
    return "pop_on"


def _finalize_vtt_tokens(
    raw_tokens: Sequence[tuple[str, str, str]],
) -> tuple[str, str, tuple[VttDedupToken, ...]]:
    parts: list[str] = []
    out_tokens: list[VttDedupToken] = []
    cursor = 0
    for idx, (tok, start, end) in enumerate(raw_tokens):
        if idx > 0:
            parts.append(" ")
            cursor += 1
        char_start = cursor
        char_end = cursor + len(tok)
        parts.append(tok)
        out_tokens.append(VttDedupToken(text=tok, start=start, end=end, char_start=char_start, char_end=char_end))
        cursor = char_end
    text = "".join(parts)
    return text, sha256_text(text), tuple(out_tokens)


def deduplicate_pop_on_cues(cues: Sequence[VttCue]) -> VttDedupResult:
    """Format A (``msl3archive`` pop-on): sort by ordinal and drop boundary duplicate cues."""
    ordered = [cue for _, cue in sorted(enumerate(cues), key=lambda item: (item[1].ordinal, item[0]))]
    recent: deque[tuple[str, str, str]] = deque(maxlen=64)
    recent_set: set[tuple[str, str, str]] = set()
    prev_ordinal: int | None = None

    raw_token_count = 0
    emitted_cue_count = 0
    dropped_cue_count = 0
    emitted_tokens: list[tuple[str, str, str]] = []

    for cue in ordered:
        toks = cue.text.split()
        if not toks:
            continue
        raw_token_count += len(toks)
        sig = (cue.start, cue.end, cue.text)
        if prev_ordinal is not None and (cue.ordinal - prev_ordinal) <= 1 and sig in recent_set:
            dropped_cue_count += 1
            continue
        emitted_cue_count += 1
        for tok in toks:
            emitted_tokens.append((tok, cue.start, cue.end))
        if len(recent) == recent.maxlen:
            oldest = recent.popleft()
            if oldest not in recent:
                recent_set.discard(oldest)
        recent.append(sig)
        recent_set.add(sig)
        prev_ordinal = cue.ordinal

    text, digest, token_records = _finalize_vtt_tokens(emitted_tokens)
    dedup_token_count = len(token_records)
    reduction_pct = round(100.0 * (raw_token_count - dedup_token_count) / raw_token_count, 2) if raw_token_count else 0.0
    return VttDedupResult(
        format_kind="pop_on",
        raw_cue_count=len(ordered),
        emitted_cue_count=emitted_cue_count,
        dropped_cue_count=dropped_cue_count,
        raw_token_count=raw_token_count,
        dedup_token_count=dedup_token_count,
        token_reduction_pct=reduction_pct,
        text=text,
        source_digest=digest,
        tokens=token_records,
    )


def deduplicate_cea608_rollup_cues(cues: Sequence[VttCue], *, tail_window: int = 64) -> VttDedupResult:
    """Format B (``media-srs`` ALL-CAPS 3-line CEA-608 roll-up): collapse via longest suffix-prefix overlap."""
    ordered = [cue for _, cue in sorted(enumerate(cues), key=lambda item: (item[1].ordinal, item[0]))]
    emitted: list[list[str]] = []  # [token_str, start_ts, end_ts]
    emitted_norm: list[str] = []

    raw_token_count = 0
    emitted_cue_count = 0
    dropped_cue_count = 0

    for cue in ordered:
        toks = cue.text.split()
        if not toks:
            continue
        raw_token_count += len(toks)
        norms = [_tok_norm(t) for t in toks]
        tail = emitted_norm[-tail_window:] if emitted_norm else []

        # 1. Longest suffix-prefix token overlap: max k where emitted_tail[-k:] == cue_tokens[:k].
        best_k = 0
        for k in range(min(len(tail), len(norms)), 0, -1):
            if tail[-k:] == norms[:k]:
                best_k = k
                break

        # 2. Partial-word typing completion at cue end (e.g. "EFFORT T" -> "EFFORT TO", "ONE" -> "ONE,").
        replaced_last = False
        if best_k == 0 and len(tail) >= 2 and len(norms) >= 2:
            for k in range(min(len(tail) - 1, len(norms) - 1), 0, -1):
                if tail[-(k + 1) : -1] == norms[:k]:
                    prev_t, cand_t = emitted[-1][0], toks[k]
                    prev_n, cand_n = tail[-1], norms[k]
                    if (cand_n.startswith(prev_n) and len(cand_n) > len(prev_n)) or (
                        cand_n == prev_n and len(cand_t) > len(prev_t)
                    ):
                        emitted[-1] = [cand_t, emitted[-1][1], cue.end]
                        emitted_norm[-1] = cand_n
                        best_k = k + 1
                        replaced_last = True
                        break

        # Refine trailing punctuation when exact normalized suffix grew punctuation in the next cue.
        if not replaced_last and best_k > 0 and best_k <= len(toks):
            if len(toks[best_k - 1]) > len(emitted[-1][0]) and norms[best_k - 1] == emitted_norm[-1]:
                emitted[-1][0] = toks[best_k - 1]
                emitted[-1][2] = cue.end

        # 3. Scroll-back flicker: entire cue already appears contiguously in recent emitted tail.
        if best_k == 0 and not replaced_last and len(norms) >= 2 and len(tail) >= len(norms):
            if any(tail[i : i + len(norms)] == norms for i in range(len(tail) - len(norms), -1, -1)):
                dropped_cue_count += 1
                continue

        # 4. Single-token partial-word completion.
        if best_k == 0 and not replaced_last and len(norms) == 1 and len(tail) >= 1:
            if norms[0].startswith(tail[-1]) and len(norms[0]) > len(tail[-1]):
                emitted[-1] = [toks[0], emitted[-1][1], cue.end]
                emitted_norm[-1] = norms[0]
                emitted_cue_count += 1
                continue

        novel_toks = toks[best_k:]
        novel_norms = norms[best_k:]
        if not novel_toks and not replaced_last:
            dropped_cue_count += 1
            continue

        emitted_cue_count += 1
        for tok, norm in zip(novel_toks, novel_norms):
            emitted.append([tok, cue.start, cue.end])
            emitted_norm.append(norm)

    text, digest, token_records = _finalize_vtt_tokens([(e[0], e[1], e[2]) for e in emitted])
    dedup_token_count = len(token_records)
    reduction_pct = round(100.0 * (raw_token_count - dedup_token_count) / raw_token_count, 2) if raw_token_count else 0.0
    return VttDedupResult(
        format_kind="cea608_rollup",
        raw_cue_count=len(ordered),
        emitted_cue_count=emitted_cue_count,
        dropped_cue_count=dropped_cue_count,
        raw_token_count=raw_token_count,
        dedup_token_count=dedup_token_count,
        token_reduction_pct=reduction_pct,
        text=text,
        source_digest=digest,
        tokens=token_records,
    )


def deduplicate_vtt_segments(
    segments: Sequence[tuple[int, str]],
    *,
    source_url: str | None = None,
    format_hint: str = "auto",
) -> VttDedupResult:
    """Parse and deduplicate ordered ``(ordinal, raw_vtt_text)`` segments across both formats."""
    cues: list[VttCue] = []
    for ordinal, raw_vtt in sorted(segments, key=lambda item: item[0]):
        cues.extend(parse_vtt_segment_cues(raw_vtt, ordinal=ordinal))
    fmt = detect_vtt_format(cues, source_url=source_url) if format_hint == "auto" else format_hint
    if fmt == "cea608_rollup":
        return deduplicate_cea608_rollup_cues(cues)
    if fmt == "pop_on":
        return deduplicate_pop_on_cues(cues)
    raise ValueError(f"Unsupported VTT format_hint: {format_hint!r}")


def verify_zero_word_loss(cues: Sequence[VttCue], dedup: VttDedupResult) -> tuple[bool, list[str]]:
    """Verify every complete word in ``cues`` appears in ``dedup`` (excluding mid-word typing prefixes).

    A token at the final position of cue ``i`` that is a strict prefix of a token in cue ``i+1``
    (e.g. ``EFFORT T`` followed by ``EFFORT TO``) is a partial typing frame, not a dropped word.
    """
    ordered = [cue for _, cue in sorted(enumerate(cues), key=lambda item: (item[1].ordinal, item[0]))]
    dedup_words = {_tok_norm(t.text) for t in dedup.tokens}
    missing: list[str] = []
    seen_missing: set[str] = set()

    for idx, cue in enumerate(ordered):
        norms = [_tok_norm(t) for t in cue.text.split()]
        lookahead_norms: list[str] = []
        for step in range(1, 4):
            if idx + step < len(ordered):
                lookahead_norms.extend(_tok_norm(t) for t in ordered[idx + step].text.split())
        for t_idx, norm in enumerate(norms):
            if not any(ch.isalpha() for ch in norm):
                continue
            if norm in dedup_words:
                continue
            # Partial typing frame at the end of a roll-up cue extended within the next few cues
            # (HLS segment boundaries may repeat the partial frame once before completing the word).
            if t_idx == len(norms) - 1 and any(n.startswith(norm) and len(n) > len(norm) for n in lookahead_norms):
                continue
            if norm not in seen_missing:
                seen_missing.add(norm)
                missing.append(norm)
    return len(missing) == 0, missing


def _corroborate_chair_ids(
    entries_without_chair: Sequence[PersonRosterEntry],
    snapshot_chair_ids: set[str],
    *,
    has_dated_roster: bool,
    transcript_text: str | None,
    as_of: date | None,
) -> tuple[str, ...]:
    """Validate snapshot chair identity against explicit in-transcript chair anchors.

    When ``rosters.parquet`` carries an undated Congress-wide snapshot (``edition_date IS NULL``),
    a mid-Congress chair succession can make the snapshot chair stale for an earlier hearing
    (e.g. Feb 2025 Budget Committee chaired by Lindsey Graham before a July 2026 succession).
    We trust a snapshot chair if dated OR corroborated by the transcript (or if the transcript
    names no contradicting chair). If the transcript explicitly anchors a single *different*
    active roster member via ``CHAIR <SURNAME>``, we switch to that corroborated chair; if
    contradictory chairs appear without clear resolution, we abstain (``()``).
    """
    if has_dated_roster:
        return tuple(sorted(snapshot_chair_ids)) if len(snapshot_chair_ids) == 1 else ()
    if not transcript_text:
        return tuple(sorted(snapshot_chair_ids)) if len(snapshot_chair_ids) == 1 else ()

    probe_idx = PersonMentionIndex(entries_without_chair, end_inclusive=True)
    explicit_chair_counts: Counter[str] = Counter()
    for m in _EXPLICIT_CHAIR_MENTION_RE.finditer(transcript_text):
        # Ignore "Vice Chair <Name>" (ranking/vice chair, not presiding full chair)
        prefix = transcript_text[max(0, m.start() - 12) : m.start()].lower()
        if prefix.rstrip().endswith("vice"):
            continue
        raw = f"Sen. {m.group('surname')}"
        res = probe_idx.resolve_mention(raw, as_of=as_of, allow_bare_surname=True)
        if res.status == LinkStatus.MATCHED and res.entity_id:
            explicit_chair_counts[res.entity_id] += 1

    if snapshot_chair_ids and len(snapshot_chair_ids) == 1:
        snap_id = next(iter(snapshot_chair_ids))
        if not explicit_chair_counts or explicit_chair_counts.get(snap_id, 0) > 0:
            return (snap_id,)
        # Snapshot chair has 0 explicit chair mentions in the transcript while another active
        # roster member is explicitly addressed as Chair/Chairman!
        top_chairs = [eid for eid, cnt in explicit_chair_counts.most_common() if cnt >= 2]
        if len(top_chairs) == 1:
            return (top_chairs[0],)
        return ()

    top_chairs = [eid for eid, cnt in explicit_chair_counts.most_common() if cnt >= 2]
    return (top_chairs[0],) if len(top_chairs) == 1 else ()


def build_senate_video_closed_roster(
    *,
    committee_key: str,
    hearing_date: date,
    congress: int,
    catalog: MemberCatalog,
    rosters: Mapping[tuple[int, str], Sequence[CommitteeRosterRow]],
    witnesses: Sequence[HearingWitnessRow] = (),
    transcript_text: str | None = None,
) -> tuple[list[PersonRosterEntry], tuple[str, ...], tuple[tuple[str, str], ...], dict[str, list[str]]]:
    """Build dated closed roster ``R(committee, date)`` for a Senate committee video."""
    rows = rosters.get((congress, committee_key), ())
    has_dated_roster = any(r.edition_date is not None for r in rows)

    member_info: dict[str, dict[str, Any]] = {}
    snapshot_chairs: set[str] = set()
    substitutions: list[tuple[str, str]] = []

    for row in rows:
        bio = row.bioguide_id
        rec = catalog.by_bioguide.get(bio)
        if rec is None:
            continue
        term = catalog.active_term(bio, hearing_date, chamber="senate")
        if term is None:
            pred = catalog.resolve_seat_predecessor(bio, chamber="senate", as_of=hearing_date)
            if pred and pred in catalog.by_bioguide:
                substitutions.append((bio, pred))
                bio = pred
                rec = catalog.by_bioguide[bio]
                term = catalog.active_term(bio, hearing_date, chamber="senate")
        if term is None:
            continue
        member_info[bio] = {
            "name": rec.name,
            "state": term.state,
            "roles": ("sen",),
            "titles": (row.title,) if row.title else (),
            "start": term.start,
            "end": term.end,
        }
        if row.title and "chair" in row.title.lower() and "vice" not in row.title.lower():
            snapshot_chairs.add(bio)

    witness_entries: list[PersonRosterEntry] = []
    seen_witness_ids: set[str] = set()
    for w in witnesses:
        if (w.witness_type or "").lower() in {"record_material", "statement_for_record"}:
            continue
        member_bio = w.bioguide_id or w.matched_bioguide_id
        if member_bio:
            if member_bio not in member_info and member_bio in catalog.by_bioguide:
                rec = catalog.by_bioguide[member_bio]
                term = catalog.active_term(member_bio, hearing_date)
                role = "sen" if (term and term.chamber == "senate") else "rep"
                member_info[member_bio] = {
                    "name": rec.name,
                    "state": term.state if term else None,
                    "roles": (role,),
                    "titles": (),
                    "start": term.start if term else hearing_date,
                    "end": term.end if term else hearing_date,
                }
            continue
        if not w.name or is_non_person_or_error_name(w.name):
            continue
        wid = f"witness:{w.person_key or w.witness_key}"
        if wid in seen_witness_ids:
            continue
        seen_witness_ids.add(wid)
        wroles = _extract_witness_roles(w.position or "")
        witness_entries.append(
            PersonRosterEntry(
                entity_id=wid,
                full_name=w.name,
                roles=wroles,
                org=w.organization,
                active_start=hearing_date,
                active_end=hearing_date,
            )
        )

    base_entries = [
        PersonRosterEntry(
            entity_id=bio,
            full_name=info["name"],
            roles=info["roles"],
            titles=tuple(t for t in info["titles"] if "chair" not in t.lower()),
            state=info["state"],
            active_start=info["start"],
            active_end=info["end"],
            is_chair=False,
        )
        for bio, info in sorted(member_info.items())
    ]

    chair_ids = _corroborate_chair_ids(
        base_entries,
        snapshot_chairs,
        has_dated_roster=has_dated_roster,
        transcript_text=transcript_text,
        as_of=hearing_date,
    )

    final_entries: list[PersonRosterEntry] = [
        PersonRosterEntry(
            entity_id=bio,
            full_name=info["name"],
            roles=info["roles"],
            titles=info["titles"] if bio in chair_ids else tuple(t for t in info["titles"] if "chair" not in t.lower()),
            state=info["state"],
            active_start=info["start"],
            active_end=info["end"],
            is_chair=(bio in chair_ids),
        )
        for bio, info in sorted(member_info.items())
    ] + witness_entries

    return final_entries, chair_ids, tuple(sorted(set(substitutions))), _same_surname_groups(final_entries)


def analyze_senate_vtt_video(
    *,
    video_key: str,
    segments: Sequence[tuple[int, str]],
    committee_key: str,
    hearing_date: date,
    congress: int | None = None,
    event_id: int | None = None,
    source_url: str | None = None,
    format_hint: str = "auto",
    catalog: MemberCatalog,
    rosters: Mapping[tuple[int, str], Sequence[CommitteeRosterRow]],
    witnesses: Sequence[HearingWitnessRow] = (),
    margin_delta: float = DEFAULT_MARGIN_DELTA,
) -> SenateVttCanaryResult:
    """Run Canary 2 (dual-format VTT deduplication + closed-roster mention scan) on one Senate video."""
    resolved_congress = congress if congress is not None else congress_from_date(hearing_date)
    dedup = deduplicate_vtt_segments(segments, source_url=source_url, format_hint=format_hint)
    entries, chair_ids, substitutions, same_surnames = build_senate_video_closed_roster(
        committee_key=committee_key,
        hearing_date=hearing_date,
        congress=resolved_congress,
        catalog=catalog,
        rosters=rosters,
        witnesses=witnesses,
        transcript_text=dedup.text,
    )
    index = PersonMentionIndex(entries, end_inclusive=True, margin_delta=margin_delta)
    scan_text = (
        recase_allcaps_preserving_offsets(dedup.text, entries)
        if dedup.format_kind == "cea608_rollup"
        else dedup.text
    )
    prose = extract_prose_mentions(
        index,
        dedup.text,
        scan_text=scan_text,
        as_of=hearing_date,
        source_field="tracks.cues.text",
        vtt_tokens=dedup.tokens,
        margin_delta=margin_delta,
    )
    witness_count = sum(1 for e in entries if e.entity_id.startswith("witness:"))
    member_count = len(entries) - witness_count
    return SenateVttCanaryResult(
        video_key=video_key,
        event_id=event_id,
        hearing_date=hearing_date,
        congress=resolved_congress,
        committee_key=committee_key,
        format_kind=dedup.format_kind,
        roster_size=len(entries),
        roster_member_count=member_count,
        roster_witness_count=witness_count,
        chair_ids=chair_ids,
        seat_predecessor_substitutions=substitutions,
        same_surname_groups=same_surnames,
        dedup=dedup,
        prose=prose,
    )


def fetch_gzip_body(
    body_sha256: str,
    *,
    cache_dir: Path | None = None,
    base_url: str = DEFAULT_BODIES_BASE_URL,
    user_agent: str = USER_AGENT,
    timeout: float = 30.0,
) -> str:
    """Read a digest-verified gzipped WebVTT body from local cache or live HTTPS."""
    if not re.fullmatch(r"[0-9a-f]{64}", body_sha256):
        raise ValueError(f"Invalid SHA-256 digest: {body_sha256!r}")
    if cache_dir is not None:
        cached = cache_dir / body_sha256[:2] / f"{body_sha256}.gz"
        if cached.is_file():
            raw = gzip.decompress(cached.read_bytes())
            if sha256(raw).hexdigest() != body_sha256:
                raise ValueError(f"Cached body SHA-256 mismatch for {body_sha256}")
            return raw.decode("utf-8-sig", errors="replace")
    url = f"{base_url.rstrip('/')}/{body_sha256[:2]}/{body_sha256}.gz"
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        compressed = resp.read()
    raw = gzip.decompress(compressed)
    if sha256(raw).hexdigest() != body_sha256:
        raise ValueError(f"Downloaded body SHA-256 mismatch for {body_sha256}")
    if cache_dir is not None:
        dest = cache_dir / body_sha256[:2] / f"{body_sha256}.gz"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(compressed)
    return raw.decode("utf-8-sig", errors="replace")


# ---------------------------------------------------------------------------
# Deterministic Blind Audit Samplers
# ---------------------------------------------------------------------------


def sample_gpo_speaker_audit(
    results: Sequence[GpoTranscriptCanaryResult],
    texts_by_link_key: Mapping[str, str],
    *,
    sample_size: int = 50,
    seed: int = 20261208,
    only_matched: bool = True,
) -> list[dict[str, Any]]:
    """Draw a deterministic blind audit sample of speaker attributions with surrounding context."""
    population: list[tuple[GpoTranscriptCanaryResult, SpeakerTurnRecord]] = []
    for res in sorted(results, key=lambda r: r.link_key):
        for turn in res.speaker_turns:
            if only_matched and turn.status != LinkStatus.MATCHED.value:
                continue
            population.append((res, turn))
    rng = random.Random(seed)
    chosen = rng.sample(population, min(sample_size, len(population)))
    audit_rows: list[dict[str, Any]] = []
    for res, turn in chosen:
        text = texts_by_link_key[res.link_key]
        ctx_start = max(0, turn.span_start - 100)
        ctx_end = min(len(text), turn.span_end + 180)
        audit_rows.append(
            {
                "link_key": res.link_key,
                "hearing_date": res.metadata.hearing_date.isoformat() if res.metadata.hearing_date else None,
                "congress": res.metadata.congress,
                "committee_key": res.metadata.committee_key,
                "turn_index": turn.turn_index,
                "matched_text": turn.matched_text,
                "speaker_person_id": turn.speaker_person_id,
                "status": turn.status,
                "rule": turn.rule,
                "score": turn.score,
                "margin": turn.margin,
                "context": text[ctx_start:ctx_end].replace("\n", " \\n "),
            }
        )
    return audit_rows


def sample_vtt_mention_audit(
    results: Sequence[SenateVttCanaryResult],
    *,
    sample_size: int = 50,
    seed: int = 20261208,
) -> list[dict[str, Any]]:
    """Draw a deterministic blind audit sample across matched Senate VTT mentions."""
    population: list[tuple[SenateVttCanaryResult, dict[str, Any]]] = []
    for res in sorted(results, key=lambda r: r.video_key):
        for occ in json.loads(res.prose.person_occurrences):
            population.append((res, occ))
    rng = random.Random(seed)
    chosen = rng.sample(population, min(sample_size, len(population)))
    audit_rows: list[dict[str, Any]] = []
    for res, occ in chosen:
        text = res.dedup.text
        s, e = occ["span_start"], occ["span_end"]
        audit_rows.append(
            {
                "video_key": res.video_key,
                "format_kind": res.format_kind,
                "hearing_date": res.hearing_date.isoformat() if res.hearing_date else None,
                "committee_key": res.committee_key,
                "matched_text": occ["matched_text"],
                "person_id": occ["person_id"],
                "rule": occ["rule"],
                "cue_start": occ.get("cue_start"),
                "cue_end": occ.get("cue_end"),
                "context": text[max(0, s - 90) : min(len(text), e + 110)],
            }
        )
    return audit_rows


__all__ = [
    "CANARY_SCHEMA_VERSION",
    "CT_RELEASE_679A3112_ID",
    "DEFAULT_BODIES_BASE_URL",
    "FROZEN_SENATE_VTT_CANARY_VIDEOS",
    "USER_AGENT",
    "CommitteeRosterRow",
    "GpoHearingMetadata",
    "GpoTranscriptCanaryResult",
    "HearingWitnessRow",
    "MemberCatalog",
    "MemberRecord",
    "MemberTerm",
    "ProseMentionOutput",
    "SenateVttCanaryResult",
    "SpeakerTurnRecord",
    "VttCue",
    "VttDedupResult",
    "VttDedupToken",
    "analyze_gpo_transcript",
    "analyze_senate_vtt_video",
    "build_gpo_closed_roster",
    "build_senate_video_closed_roster",
    "clean_vtt_cue_text",
    "congress_from_date",
    "deduplicate_cea608_rollup_cues",
    "deduplicate_pop_on_cues",
    "deduplicate_vtt_segments",
    "detect_vtt_format",
    "extract_gpo_hearing_metadata",
    "extract_prose_mentions",
    "fetch_gzip_body",
    "is_gpo_multispeaker_transcript",
    "load_committee_name_lookup",
    "load_committee_rosters",
    "parse_vtt_segment_cues",
    "recase_allcaps_preserving_offsets",
    "sample_gpo_speaker_audit",
    "sample_vtt_mention_audit",
    "sha256_text",
    "verify_zero_word_loss",
]

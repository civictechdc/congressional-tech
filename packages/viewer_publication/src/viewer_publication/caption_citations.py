"""Prepare citeable speech from release-selected, digest-verified WebVTT tracks."""

from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime
import gzip
from hashlib import sha256
from html import unescape
from io import BytesIO
from itertools import groupby
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit
from zlib import error as ZlibError

import duckdb

from spicy_docs_citations.bill_context import bill_spans

from congress_api.parsers.senate_player import COMM, STREAM
from congress_api.parsers.captions import IncompleteCaptionsError, parsed_cues, playlist_uris


FIELD_PATH = "tracks.cues.text"
VERSION = "webvtt-cue-spans-v12"
MAX_BODY_BYTES = 32 << 20
WINDOW_CHARS = 4096
CONTEXT_CHARS = 768
MAX_CUE_GAP = 2.0
_MARKUP = re.compile(r"</?(?:c|v|lang|b|i|u|ruby|rt)(?:[.\s][^<>]*)?>"
                     r"|<(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}>"
                     r"|&(?:amp|lt|gt|lrm|rlm|nbsp);")
_TIMESTAMP_MAP = re.compile(r"X-TIMESTAMP-MAP=LOCAL:(?P<local>(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}),MPEGTS:(?P<mpeg>[0-9]+)")
_YOUTUBE_KEY = re.compile(r"youtube:([\w-]{11})", re.ASCII)
_COMMA_ACT = re.compile(r"(?:sec(?:tion)?s?\.?|§{1,2})\s*[0-9]+[A-Za-z]?(?:\s*\([^()]+\))*\s*,", re.IGNORECASE)

# Undotted "S 13" in speech may be a split word or the gang MS-13.
# A source-level vote, bill, or agenda phrase can independently identify a measure.
_SPOKEN_SENATE_NUMBER = re.compile(r"S\s+[1-9]\d{0,4}", re.I)
_MEASURE_INTRO = re.compile(
    r"\b(?:bill(?:s? (?:are|is))?|(?:vot(?:e|ing|ed)|amendment|amendments)\s+on|"
    r"(?:proceed|next we (?:will|shall) go)\s+to|consideration(?:\s+of)?|"
    r"(?:motion|move)\s+(?:that|on)|(?:final\s+)?passage\s+of|"
    r"(?:the (?:first|next|last) one (?:is|was)|(?:complete )?substitute to|ruling of the chair that)|"
    r"(?:support|co-?sponsor|introduc(?:e|ing|ed))\s+(?:of\s+)?)\s*$", re.I,
)
_AGENDA_MOTION = re.compile(
    r"\b(?:amendment\s+(?:one|two|three|four|five|six|seven|eight|nine|ten|[1-9]\d?)\s+to|"
    r"(?:move\s+to|speak\s+on))\s+$", re.I,
)
_MEASURE_NAME = re.compile(r'^\s*,\s*(?:the\s+)?(?:[\w’\'-]+\s+){1,16}Act\b', re.I)


_SPOKEN_TITLES = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
_SPOKEN_CODE = re.compile(
    r"\bsection\s+([1-9]\d{0,5}[a-z]?)\s+of\s+title\s+(" + "|".join(_SPOKEN_TITLES)
    + r")\s+of\s+the\s+(?:U\.?\s*S\.?|United States)\s+Code\b", re.I,
)


def spoken_code_occurrences(text):
    return tuple(dict(cited_reference=f"usc_section:{1+_SPOKEN_TITLES.index(match[2].lower())}-{match[1].lower()}",
                      matched_text=match[0], source_field="body", span_start=match.start(), span_end=match.end())
                 for match in _SPOKEN_CODE.finditer(text))


# A split Code section must be restated intact in the same discussion.
_SPLIT_CODE = re.compile(r"(?P<title>[1-9]\d?)\s+U\.?\s*S\.?\s*C\.?\s+(?:SECTION|§)\s+(?P<head>[1-9]\d{0,3})", re.I)
_CODE_CONTINUATION = re.compile(r" +(?P<tail>\d{1,3})(?=,\s+the (?:[\w-]+ ){1,8}Act\b)", re.I)
_RESTATED_SECTION = re.compile(r"\b(?:enforce|under|pursuant to) section (\d{2,6})\b(?!\s+of\b)", re.I)


def complete_spoken_section(text, entry):
    """Keep both printed digit groups when an independent restatement identifies the section."""
    if not (entry.get("cited_reference") or "").startswith("usc_section:") or entry.get("source_segments"):
        return entry
    match = _SPLIT_CODE.fullmatch(entry["matched_text"])
    if not match:
        return entry
    tail = _CODE_CONTINUATION.match(text, entry["span_end"])
    if not tail:
        return entry
    section = match["head"] + tail["tail"]
    discussion = text[tail.end():tail.end() + 560]
    restatements = set(_RESTATED_SECTION.findall(discussion))
    if restatements != {section} or entry["cited_reference"] != f"usc_section:{match['title']}-{match['head']}":
        return entry
    return dict(entry, span_end=tail.end(), matched_text=text[entry["span_start"]:tail.end()],
                cited_reference=f"usc_section:{match['title']}-{section}", cited_reference_aliases=[],
                literal_cited_reference=entry["cited_reference"], correction_basis="same-caption section restatement")


# Two verified publisher transcription errors. These apply only to the
# original WebVTT bytes and exact printed quote. See ss-ll9m for the
# OLRC section text, the 2025 CFR granule and State Department rule 2020-01218.
_REVIEWED_CODE_CUES = {
    ("usc_section:26-72-17", "26 USC 72-17"):
        ("e00ae64332e88b2577b69da2276cc89bc19c0925429617fe7154cd7f159ab490", "usc_section:26-7217"),
    ("cfr_section:21-41.31", "21 CFR 41.31"):
        ("e75e325c5dea7c00a35ccc8dee36735ef74c4b6d92b509dd3b0c7a99d481beea", "cfr_section:22-41.31"),
}


def reviewed_code_cue(entry, binding):
    replacement = _REVIEWED_CODE_CUES.get((entry["cited_reference"], entry["matched_text"]))
    if replacement and {part["resource_sha256"] for part in binding.get("cue_spans", ())} == {replacement[0]}:
        return dict(entry, cited_reference=replacement[1], cited_reference_aliases=[],
                    literal_cited_reference=entry["cited_reference"], correction_basis="reviewed native cue ss-ll9m")
    return entry


# Official use: Federal Register 00-19728, CRS summaries of 119-HR-8322 and
# 115-HR-1625. Limit these abbreviations to the provision and subject checked
# against that body's dated enactment and the OLRC Act-to-Code table.
_ABBREVIATED_SECTIONS = {
    "exchange act": ("Securities Exchange Act of 1934", "31", date(1934, 6, 6),
                     re.compile(r"\b(?:SEC|Securities and Exchange Commission)\b", re.I)),
    "dodd-frank": ("Dodd-Frank Wall Street Reform and Consumer Protection Act", "1013", date(2010, 7, 21),
                   re.compile(r"\b(?:CFPB|consumer (?:complaints?|financial protection))\b", re.I)),
    "fisa": ("Foreign Intelligence Surveillance Act of 1978", "702", date(2008, 7, 10),
             re.compile(r"\b(?:FBI|intelligence community|foreign intelligence|national security)\b", re.I)),
}
_ABBREVIATED_SECTION = re.compile(
    r"\b(?:section\s+(?P<after_number>[1-9]\d{0,3})\s+of\s+(?:the\s+)?"
    r"(?P<after>Exchange Act|Dodd[-–]Frank(?: Act)?|FISA)|"
    r"(?P<before>FISA|Dodd[-–]Frank(?: Act)?|Exchange Act)\s+section\s+(?P<before_number>[1-9]\d{0,3}))"
    r"(?![\w(]|\s+(?:Amendments|Reauthorization|of\s+\d{4}))", re.I,
)


def abbreviated_section_occurrences(text, day, index, kinds):
    """Require printed attachment, dated subject context and one verified Code coordinate."""
    if not isinstance(day, date) or not {"act_relative", "usc_section"}.intersection(kinds):
        return ()
    hits = []
    for m in _ABBREVIATED_SECTION.finditer(text):
        label = (m["after"] or m["before"]).lower().replace("–", "-")
        if label == "dodd-frank act":
            label = "dodd-frank"
        name, section, effective, evidence = _ABBREVIATED_SECTIONS[label]
        if day < effective or (m["after_number"] or m["before_number"]) != section:
            continue
        context = text[max(0, m.start()-400):m.end()+400]
        if not evidence.search(context):
            continue
        # "Exchange Act" is also used for other legal instruments. Here the
        # SEC's transaction fees distinguish the federal provision directly.
        if label == "exchange act" and not re.search(r"\btransaction fees?\b", context, re.I):
            continue
        code = index.resolve_act_section(name, section, as_of=day.isoformat())
        if not code:
            continue
        act = f"act_relative:{name.lower()}:{section}"
        primary = act if "act_relative" in kinds else code
        aliases = [code] if primary == act and "usc_section" in kinds else []
        hits.append(dict(cited_reference=primary, cited_reference_aliases=aliases, matched_text=m[0],
                         source_field="body", span_start=m.start(), span_end=m.end()))
    return tuple(hits)


# FDA's 2011-19331 title abbreviates the Act named in its abstract. EPA's
# California waiver decisions concern the federal Clean Air Act. IRS 2018-27714
# identifies the 2017 tax law by its familiar title and Public Law number.
_CONTEXTUAL_NAME = re.compile(
    r"\b(?:meet(?:ing)? the (?P<food>Food Safety Modernization Act) requirements?\b|"
    r"(?:overturn|revok(?:e|ing)|withdraw|restore|grant|deny)(?:ed|s)? California['’]s "
    r"(?P<air>Clean Air Act) waivers?\b|"
    r"(?:expiration|implementation) of the (?P<tax>Tax Cuts and Jobs Act)\b)", re.I,
)


def contextual_name_occurrences(text, day, index, kinds):
    """Resolve precisely scoped agency shorthand from the printed native hearing."""
    if not isinstance(day, date) or not {"public_law", "statutes_at_large"}.intersection(kinds):
        return ()
    hits = []
    for match in _CONTEXTUAL_NAME.finditer(text):
        which = match.lastgroup
        surrounding = text[max(0, match.start()-1100):match.end()+950]
        if which == "tax":
            after = text[match.end():match.end()+220]
            if (not re.search(r"\bsection 199A\b.{0,100}\bpass[- ]through tax\b", after, re.I)
                    or not index.confirmed_law_enactment("115-97", as_of=day.isoformat())):
                continue
            key = "public_law:115-public-97"
        else:
            if which == "air":
                agency = r"\b(?:EPA|Environmental Protection Agency)\b"
                full_name = "Clean Air Act"
            else:
                agency = r"\b(?:FDA|Food and Drug Administration)\b"
                full_name = "FDA Food Safety Modernization Act"
            if not re.search(agency, surrounding, re.I):
                continue
            # Use the pinned catalog's origin and enactment rules for the full
            # official title. Only the words actually spoken become the highlight.
            actual = index.occurrences(full_name, as_of=day.isoformat())
            keys = {r["cited_reference"] for r in actual if r["matched_text"] == full_name}
            if len(keys) != 1:
                continue
            key, = keys
        if key.partition(":")[0] in kinds:
            start, end = match.span(which)
            hits.append(dict(cited_reference=key, matched_text=text[start:end], source_field="body",
                             span_start=start, span_end=end))
    return tuple(hits)


_STUDIO_ID = re.compile(r"senate:([a-z]+)(?:[A-Z])?(\d{6})")
_SPLIT_BILL = re.compile(r"(?<![\w’'])S\.?\s*(?P<first>[1-9]\d{0,3})\s+(?P<last>\d{1,3})(?![\w.]*\d)", re.I)


def studio_identity(video, href):
    """Verify the Senate Recording Studio's committee/date filename at its selected playlist."""
    match = _STUDIO_ID.fullmatch(video)
    if not match or match[1] not in STREAM or not href:
        return None
    url = urlsplit(href)
    if (url.scheme != "https" or url.hostname not in {
        "www-senate-gov-msl3archive.akamaized.net", "www-senate-gov-media-srs.akamaized.net",
    } or not any(part in (video[7:], video[7:] + "_1") for part in url.path.split("/"))):
        return None
    try:
        return match[1], datetime.strptime(match[2], "%m%d%y").date()
    except ValueError:
        return None


def studio_meetings(meetings):
    by_day = defaultdict(set)
    for event, meeting in meetings.items():
        for committee in meeting["committee_keys"]:
            channel = COMM.get(committee[:4] + "00")
            if channel and meeting["document_date"]:
                by_day[channel, meeting["document_date"]].add(event)
    return by_day


def agenda_selectors(events, meetings):
    return frozenset(
        f"bill_number:{meeting['congress']}-{kind}-{number}"
        for event in events if (meeting := meetings.get(event)) and meeting["congress"]
        for _, _, kind, number in bill_spans(meeting.get("title") or "")
    )


def local_body_reader(roots):
    """Open a known hash in an archive mirror or central raw store, without copying it."""
    directories = tuple(Path(root) / name / "sha256" for root in roots
                        for name in ("bodies", "objects", "acquisitions"))

    def read(digest, suffix):
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or suffix not in (None, "", ".gz"):
            raise ValueError("Invalid caption storage key")
        names = dict.fromkeys((digest + (suffix or ""), digest, digest + ".gz"))
        for directory in directories:
            for name in names:
                try:
                    with (directory / digest[:2] / name).open("rb") as source:
                        return source.read(MAX_BODY_BYTES + 1)
                except FileNotFoundError:
                    continue
        return None

    return read


def _verified_text(read_body, digest, suffix):
    stored = read_body(digest, suffix)
    if stored is None:
        raise FileNotFoundError(digest)
    if len(stored) > MAX_BODY_BYTES:
        raise ValueError("Caption source exceeds its byte limit")
    raw = stored
    if sha256(raw).hexdigest() != digest and raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=BytesIO(raw)) as source:
            raw = source.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES or sha256(raw).hexdigest() != digest:
        raise ValueError("Caption source bytes differ from the selected digest or exceed the byte limit")
    return raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def _seconds(stamp):
    return sum(float(part) * 60 ** index for index, part in enumerate(reversed(stamp.split(":"))))


@dataclass(frozen=True)
class _Cue:
    ordinal: int
    body_sha256: str
    index: int
    start: str
    end: str
    start_seconds: float
    end_seconds: float
    text: str
    clock: tuple[str, int] | None


@dataclass(frozen=True)
class _Word:
    text: str
    source_positions: tuple[tuple[int, int], ...]
    cue: _Cue
    original_core: "_Word | None" = None

    def original_ranges(self, start, end):
        # Punctuation can change in a later display of the same spoken word.
        if self.original_core is not None:
            boundary = len(_word_core(self))
            if start < boundary:
                previous = self.original_core
                yield previous.cue, previous.source_positions[start][0], previous.source_positions[min(end, boundary)-1][1]
            start = max(start, boundary)
        if start < end:
            yield self.cue, self.source_positions[start][0], self.source_positions[end-1][1]


def _words(cue):
    text = cue.text
    pieces = []
    positions = []
    cursor = 0
    for markup in _MARKUP.finditer(text):
        pieces.append(text[cursor:markup.start()])
        positions.extend((index, index + 1) for index in range(cursor, markup.start()))
        if markup[0].startswith("&"):
            decoded = unescape(markup[0])
            pieces.append(decoded)
            positions.extend([(markup.start(), markup.end())] * len(decoded))
        cursor = markup.end()
    pieces.append(text[cursor:])
    positions.extend((index, index + 1) for index in range(cursor, len(text)))
    for item in re.finditer(r"\S+", "".join(pieces)):
        yield _Word(item[0], tuple(positions[item.start():item.end()]), cue)


@dataclass(frozen=True)
class CaptionField:
    record_id: str
    text: str
    title: str
    source_record_href: str | None
    citation_context: dict
    _words: tuple[_Word, ...]
    _owned_start: int
    _playback_base: str | None
    field_path: str = FIELD_PATH

    def compact_agenda_proofs(self, congress, agenda_bills):
        """Use a numbered agenda measure and local language at this exact mention."""
        proofs = {}
        if not agenda_bills:
            return proofs
        for start, end, kind, number in bill_spans(self.text):
            key = f"{congress}-{kind}-{number}"
            if ("bill_number:" + key in agenda_bills
                    and (_MEASURE_INTRO.search(self.text[max(0, start-100):start])
                         or _AGENDA_MOTION.search(self.text[max(0, start-100):start])
                         or _MEASURE_NAME.match(self.text[end:])
                         or re.fullmatch(r"S\.\s*\d+|H\.R\.\s*\d+", self.text[start:end], re.I))):
                proofs[start, end] = key
        return proofs

    def agenda_split_occurrences(self, agenda_bills):
        """Join separated digits only when the selected numbered agenda agrees."""
        results = []
        for match in _SPLIT_BILL.finditer(self.text):
            number = match["first"] + match["last"]
            if len(number) > 5:
                continue
            targets = [key for key in agenda_bills if key.endswith("-s-" + number)]
            if len(targets) == 1:
                results.append(dict(cited_reference=targets[0], matched_text=match[0], source_field="body",
                                    span_start=match.start(), span_end=match.end()))
        return tuple(results)

    def bind(self, start, end, selector=None, *, agenda_bills=frozenset(), source_segments=None):
        """Map character offsets in this reading to original cue payload offsets."""
        if not 0 <= start < end <= len(self.text):
            raise ValueError("Caption citation offsets are outside the selected text")
        if end <= self._owned_start:
            return None  # The preceding window owns this occurrence.
        if selector and selector.startswith("bill_number:"):
            if start and self.text[start - 1] in ("'", "’"):
                return None
            split = _SPLIT_BILL.match(self.text, start)
            if (split and end < split.end()
                    and (any(key.endswith("-s-" + split["first"] + split["last"]) for key in agenda_bills)
                         or _MEASURE_NAME.match(self.text[split.end():]))):
                return None
        if selector and selector.startswith("bill_number:") and _SPOKEN_SENATE_NUMBER.fullmatch(self.text[start:end]):
            prefix = self.text[max(0, start - 100):start]
            if prefix.endswith(("'", "’")) or re.search(r"\bM\s+$", prefix, re.I):
                return None
            if not (selector in agenda_bills or _MEASURE_INTRO.search(prefix) or _MEASURE_NAME.match(self.text[end:])):
                return None
        if (selector and selector.startswith("act_relative:") and _COMMA_ACT.match(self.text, start, end)
                and not self.text[end:].lstrip().startswith((",", ".", ";", ")", ":"))):
            # A forward comma can introduce a new clause in speech. Require closing punctuation
            # for the comma-apposition form, while the shared reader handles explicit relationships.
            return None
        spans = []
        if source_segments is None:
            parts = ((start, end),)
        else:
            from spicy_docs_citations.source_segments import validated_segments
            parts = validated_segments(source_segments, start, end)
        for part_start, part_end in parts:
            offset = 0
            previous = None
            for word in self._words:
                stop = offset + len(word.text)
                if offset >= part_end:
                    break
                if stop > part_start:
                    for cue, left, right in word.original_ranges(max(part_start-offset, 0), min(part_end-offset, len(word.text))):
                        if cue is previous and left >= spans[-1]["text_end"]:
                            spans[-1]["text_end"] = right
                        else:
                            part = dict(resource_ordinal=cue.ordinal, resource_sha256=cue.body_sha256, cue_index=cue.index,
                                        text_start=left, text_end=right, cue_start=cue.start, cue_end=cue.end)
                            if cue.clock is not None:
                                part["timestamp_map"] = dict(local=cue.clock[0], mpegts=cue.clock[1], timescale=90000)
                            spans.append(part)
                        previous = cue
                offset = stop + 1
        if not spans:
            return None
        result = dict(cue_spans=spans, cue_offset_unit="unicode_code_points")
        if self._playback_base:
            seconds = [_seconds(span["cue_start"]) for span in spans]
            result.update(playback_start_seconds=min(seconds),
                          playback_end_seconds=max(_seconds(span["cue_end"]) for span in spans),
                          playback_url=f"{self._playback_base}&t={int(min(seconds))}s")
        return result


def _cue_rows(text, digest, ordinal):
    header = text.split("\n\n", 1)[0]
    maps = [line for line in header.splitlines() if line.startswith("X-TIMESTAMP-MAP")]
    clock = None
    if maps:
        match = _TIMESTAMP_MAP.fullmatch(maps[0])
        if len(maps) != 1 or match is None or int(match["mpeg"]) >= 2**33:
            raise ValueError("Invalid WebVTT timestamp map")
        clock = match["local"], int(match["mpeg"])
    return [_Cue(ordinal, digest, index, cue.start, cue.end, _seconds(cue.start), _seconds(cue.end),
                 "\n".join(cue.text), clock)
            for index, cue in enumerate(parsed_cues(text))]


def _playlist_segments(text):
    playlist = playlist_uris(text)
    if playlist["status"] != "completed" or playlist["playlists"]:
        raise ValueError("Expected a retained subtitle media playlist")
    discontinuities = set()
    ordinal = 1
    unsupported = ("#EXT-X-KEY:", "#EXT-X-BYTERANGE:", "#EXT-X-MAP:", "#EXT-X-STREAM-INF:", "#EXT-X-MEDIA:")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(unsupported):
            raise ValueError("Unsupported subtitle media playlist declarations")
        if line == "#EXT-X-DISCONTINUITY":
            discontinuities.add(ordinal)
        elif line and not line.startswith("#"):
            ordinal += 1
    return playlist["segments"], discontinuities


def _word_core(word):
    return word.text.rstrip(",.!?;:") or word.text


def _continued_speaker_words(previous_display, current, previous):
    """Drop the carried old line and a speaker boundary already handled in the preceding cue."""
    if current[0].cue.start_seconds - previous.end_seconds > 0.1:
        return current
    old_marker = next((i for i in range(len(previous_display) - 1, -1, -1)
                       if previous_display[i].text == ">>"), None)
    new_marker = next((i for i in range(len(current) - 1, -1, -1) if current[i].text == ">>"), None)
    if old_marker is None or new_marker is None:
        return current
    old_lead, new_lead = previous_display[:old_marker], current[:new_marker]
    old_speech, new_speech = previous_display[old_marker + 1:], current[new_marker + 1:]
    leading = len(new_lead)
    if leading:
        if leading < 2 or leading > len(old_lead) or any(
            _word_core(a) != _word_core(b) for a, b in zip(old_lead[-leading:], new_lead, strict=True)
        ):
            return current
    elif not (old_lead and old_speech and new_speech):
        return current
    if any(_word_core(a) != _word_core(b) for a, b in zip(old_speech, new_speech)):
        return current
    return new_speech


def _rollup_suffix(words, current, previous, owned_words):
    """Align the visible old line(s) of an adjacent roll-up cue with the prior text."""
    if current[0].cue.start_seconds - previous.end_seconds > 0.1:
        return 0, 0, 0
    limit = min(len(words), len(current))
    for count in range(limit, 0, -1):
        if count == 1 and len(current) > 1 and len(words) > 1:
            continue
        old_tail, new_tail = words[-1], current[count - 1]
        old_value, new_value = _word_core(old_tail), _word_core(new_tail)
        same_tail = old_value == new_value
        # A rolling cue can expose a partial last word, then complete just
        # that word. Require the adjacent original cue and three identical
        # preceding words so a new utterance is not folded into this update.
        extended_tail = (count >= 4 and old_tail.cue == previous and new_value.startswith(old_value)
                         and ((old_tail.text.isalpha() and new_value.isalpha()) or
                              (re.fullmatch(r"(?:S\.?|H\.?R\.?)(?:[0-9]{1,4})?|[0-9]{1,4}", old_tail.text, re.I)
                               and new_value[len(old_value):].isdecimal())))
        if (same_tail or extended_tail) and all(
            _word_core(old) == _word_core(new) for old, new in zip(words[-count:-1], current[:count - 1])
        ):
            width_change = owned_change = 0
            for index, new in enumerate(current[:count], start=len(words) - count):
                if words[index].text != new.text:
                    change = len(new.text) - len(words[index].text)
                    width_change += change
                    if index < owned_words:
                        owned_change += change
                    old = words[index]
                    # Keep the first source cue for a complete, unchanged word.
                    # New punctuation still points to the cue where it appeared.
                    if _word_core(old) == _word_core(new):
                        new = replace(new, original_core=old.original_core or old)
                    words[index] = new
            return count, width_change, owned_change
    return 0, 0, 0


def _track_fields(track, cue_stream, *, outcomes):
    video, events, root, _suffix, fmt, language, production, source_href = track
    identity = sha256(f"captions:{video}:{root}:{language or ''}:{production or ''}".encode()).hexdigest()
    context = dict(caption_track_id=identity, video_key=video, caption_root_sha256=root,
                   caption_language=language, caption_production=production, caption_event_ids=events or [],
                   caption_reader_version=VERSION)
    direct_youtube = _YOUTUBE_KEY.fullmatch(video) if fmt == "vtt" else None
    playback_base = f"https://www.youtube.com/watch?v={direct_youtube[1]}" if direct_youtube else None
    source_href = playback_base or source_href
    words = []
    raw_chars = 0
    owned_start = 0
    owned_words = 0
    previous = None
    previous_display = []
    rendered = 0
    recent = deque(maxlen=64)

    def field():
        nonlocal rendered
        rendered += 1
        outcomes["text_windows"] += 1
        return CaptionField(f"{identity}:{rendered}", " ".join(word.text for word in words),
                            f"Captions for {video}", source_href, context, tuple(words), owned_start,
                            playback_base if all(word.cue.clock is None for word in words) else None)

    for cue in cue_stream:
        if cue is not None:
            current = list(_words(cue))
            if not current:
                continue
            signature = cue.start, cue.end, cue.text, cue.clock
            if previous and signature in recent and (cue.ordinal - previous.ordinal) <= 1:
                outcomes["repeated_cues"] += 1
                continue
        if cue is None or (previous is not None and (
            cue.ordinal not in (previous.ordinal, previous.ordinal + 1)
            or cue.clock != previous.clock
            or cue.start_seconds < previous.start_seconds
            or cue.start_seconds - previous.end_seconds > MAX_CUE_GAP
        )):
            if words and raw_chars > owned_start:
                yield field()
            words, raw_chars, owned_start, owned_words, previous = [], 0, 0, 0, None
            previous_display = []
            recent.clear()
        if cue is None:
            continue
        display = current
        if previous:
            current = _continued_speaker_words(previous_display, current, previous)
        if words and previous and current:
            overlap, width_change, owned_change = _rollup_suffix(words, current, previous, owned_words)
            raw_chars += width_change
            owned_start += owned_change
        else:
            overlap = 0
        for word in current[overlap:]:
            if word.text == ">>" and words:
                if raw_chars > owned_start:
                    yield field()
                words, raw_chars, owned_start, owned_words = [], 0, 0, 0
            raw_chars += len(word.text) + bool(words)
            words.append(word)
        previous = cue
        previous_display = display
        recent.append(signature)
        if raw_chars >= WINDOW_CHARS:
            yield field()
            kept_chars = 0
            keep_from = len(words)
            while keep_from > 1 and kept_chars < CONTEXT_CHARS:
                keep_from -= 1
                kept_chars += len(words[keep_from].text) + 1
            words = words[keep_from:]
            owned_start = raw_chars = kept_chars - 1
            owned_words = len(words)
    if words and raw_chars > owned_start:
        yield field()


def _retained_cues(track, resources, read_body, outcomes):
    _video, _events, root, suffix, fmt, _language, _production, _href = track
    if fmt not in ("vtt", "m3u8"):
        outcomes["unsupported_tracks"] += 1
        return
    if fmt == "m3u8" and (not resources or resources[0][0] != 0 or resources[0][3] != root
                          or resources[0][6] != "retained"):
        outcomes["unverified_track_maps"] += 1
        return
    try:
        text = _verified_text(read_body, root, suffix)
        if fmt == "vtt":
            direct = _cue_rows(text, root, 0)
            outcomes["verified_tracks"] += 1
            outcomes["verified_resources"] += 1
            outcomes["cues"] += len(direct)
            yield from direct
            return
        declarations, discontinuities = _playlist_segments(text)
        root_url = resources[0][1]
        if len(resources) != len(declarations) + 1 or any(
            resource[0] != ordinal or resource[2] != uri or resource[1] != urljoin(root_url, uri)
            for ordinal, (uri, resource) in enumerate(zip(declarations, resources[1:]), start=1)
        ):
            outcomes["unverified_track_maps"] += 1
            return
    except FileNotFoundError:
        outcomes["missing_track_bodies"] += 1
        return
    except (ValueError, OSError, EOFError, ZlibError, IncompleteCaptionsError):
        outcomes["unreadable_track_bodies"] += 1
        return
    outcomes["verified_tracks"] += 1
    for ordinal, _url, _uri, digest, saved_suffix, source_format, status in resources[1:]:
        if ordinal in discontinuities:
            yield None
        if not digest or status != "retained":
            outcomes["unretained_resources"] += 1
        elif source_format != "vtt":
            outcomes["unsupported_resources"] += 1
        else:
            try:
                cues = _cue_rows(_verified_text(read_body, digest, saved_suffix), digest, ordinal)
            except FileNotFoundError:
                outcomes["missing_resource_bodies"] += 1
            except (ValueError, OSError, EOFError, ZlibError, IncompleteCaptionsError):
                outcomes["unreadable_resource_bodies"] += 1
            else:
                outcomes["verified_resources"] += 1
                outcomes["cues"] += len(cues)
                yield from cues
                continue
        yield None


def iter_fields(recordings_path, resources_path, read_body, *, outcomes):
    """Yield source-bound text windows from the selected archive's caption resources."""
    if recordings_path is None:
        return
    with closing(duckdb.connect(config={"threads": 1})) as db:
        # Read the resource map once, keeping the primary scan independent of point reads.
        tracks = db.execute("""
            SELECT DISTINCT video_key,event_ids,lower(hex(t.body)),t.suffix,t.format,t.language,t.production
            FROM read_parquet(?),unnest(tracks) u(t)
            WHERE t.body IS NOT NULL ORDER BY 1,3,6,7
        """, [str(recordings_path)]).fetchall()
        if not tracks:
            return
        db.execute("CREATE TEMP TABLE caption_tracks(video VARCHAR, root VARCHAR)")
        db.executemany("INSERT INTO caption_tracks VALUES (?, ?)", list({(track[0], track[2]) for track in tracks}))
        if resources_path is not None:
            resources = db.execute("""
                SELECT video,root,ordinal,source_url,declared_uri,lower(hex(body)),suffix,format,status
                FROM read_parquet(?) r JOIN caption_tracks t ON r.video_key=t.video AND r.track_body=unhex(t.root)
                ORDER BY video,root,ordinal
            """, [str(resources_path)])

            def rows():
                while batch := resources.fetchmany(512):
                    yield from batch

            groups = iter(groupby(rows(), key=lambda row: row[:2]))
        else:
            groups = iter(())
        active_key, active = next(groups, (None, ()))
        matched = []
        previous_key = None
        for track in tracks:
            key = track[0], track[2]
            if key != previous_key:
                while active_key is not None and active_key < key:
                    active_key, active = next(groups, (None, ()))
                matched = [row[2:] for row in active] if active_key == key else []
                if active_key == key:
                    active_key, active = next(groups, (None, ()))
            previous_key = key
            outcomes["selected_tracks"] += 1
            href = matched[0][1] if matched else None
            if href and urlsplit(href).scheme != "https":
                href = None
            track = (*track, href)
            yield from _track_fields(track, _retained_cues(track, matched, read_body, outcomes), outcomes=outcomes)

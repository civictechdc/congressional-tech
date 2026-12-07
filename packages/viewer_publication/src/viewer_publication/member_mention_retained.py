"""Read pinned unpublished source records for the local member-mention writer."""

from dataclasses import dataclass
from datetime import date
import gzip
from hashlib import sha256
import json
from pathlib import Path
from collections.abc import Mapping
import re
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

from congress_api.lake.meeting_records import extract_congress_gov_meetings
from congress_api.parsers.captions import parsed_cues
from congress_api.parsers.gpo import parse_mods_document, parse_transcript_html
from congress_api.parsers.gpo_hearings import hearing_days, is_multi_hearing_volume
from viewer_publication.member_mention_fields import calendar_day


MEETING_ROUTE = re.compile(r"/v3/committee-meeting/(\d+)/(house|senate|joint)/(\d+)")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
PACKAGE_ID = re.compile(r"(?:BILLS|BILLSTATUS|CHRG|CPRT|CRPT|CREC|PLAW|STATUTE|USCODE)-[A-Za-z0-9_-]+")
MODS_PACKAGE_URI = re.compile(r"https://www\.govinfo\.gov/app/details/([A-Za-z0-9_-]+)")
MODS = "{http://www.loc.gov/mods/v3}"
HEARING_URL = re.compile(r"/content/pkg/(CHRG-(\d+)[hsj]hrg[A-Za-z0-9_-]+)/html/\1\.html?", re.I)
HEARING_HEADER = re.compile(
    r"\[[^\]]*Hearing,? (\d+)"
    r"(?: Congress|[-\d]*(?P<division>, (?:Part|Volume) (?:\d+|[IVXLCDM]{1,8}))?)\]",
    re.I,
)
HEARING_PUBLISHER = re.compile(r"^\[From the U\.S\. Government (?:Publishing|Printing) Office\][ \t]*$", re.M)
FIELDS = {
    "congress_meeting_json": (
        "committeeMeeting.title", "committeeMeeting.description", "committeeMeeting.meetingDocuments[].name",
        "committeeMeeting.meetingDocuments[].description", "committeeMeeting.witnessDocuments[].name",
        "committeeMeeting.witnessDocuments[].description", "committeeMeeting.videos[].name",
        "committeeMeeting.videos[].title",
    ),
    "govinfo_mods": ("mods.titleInfo[].title", "mods.titleInfo[].subTitle", "mods.abstract[]"),
    "youtube_webvtt": ("webvtt.cues[].text",),
    "govinfo_hearing_html": ("govinfo_hearing_html.text",),
}


@dataclass(frozen=True)
class NativeProse:
    identity: str
    field: str
    pointer: str
    text: str
    as_of: date | None
    date_basis: str | None
    source_url: str | None = None
    congress: int | None = None
    item: str | None = None


def verified_bytes(entry):
    path = Path(entry["path"])
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != entry["sha256"] and raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    if sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("retained-native-byte-mismatch")
    return raw


def public_comment_record(role, url):
    """Regulatory comment and attachment roles are outside mention inputs."""
    if isinstance(role, str) and re.fullmatch(
        r"(?:(?:public|regulatory|submitted) )?comments?(?: (?:attachment|letter|submission)s?)?",
        " ".join(role.lower().split()),
    ):
        return True
    if isinstance(url, str):
        host = urlsplit(url).hostname
        path = urlsplit(url).path
        return host in {"regulations.gov", "www.regulations.gov", "downloads.regulations.gov", "api.regulations.gov"}             and bool(re.search(r"/comments?(?:/|$)", path, flags=re.I))
    return False


def meeting_prose(raw, entry):
    payload = json.loads(raw)
    if not isinstance(payload, Mapping):
        raise ValueError("unverified-congress-meeting-payload")
    original = payload.get("committeeMeeting")
    request = payload.get("request") or {}
    if not isinstance(request, Mapping):
        raise ValueError("unverified-congress-meeting-request")
    source_url = entry.get("source_url") or request.get("url") or ""
    publisher = urlsplit(source_url)
    route = MEETING_ROUTE.fullmatch(publisher.path)
    if not isinstance(original, dict) or publisher.hostname != "api.congress.gov" or route is None:
        raise ValueError("unverified-congress-meeting-route")
    readings = extract_congress_gov_meetings(raw)
    congress, chamber, event = route.groups()
    native_request = (request.get("congress"), request.get("chamber"), request.get("eventId"))
    if all(value is not None for value in native_request) and tuple(map(str, native_request)) != (
        congress, chamber, event
    ):
        raise ValueError("congress-meeting-request-route-conflict")
    if len(readings) != 1 or (
        readings[0]["congress"], readings[0]["chamber"], str(readings[0]["event_id"])
    ) != (int(congress), chamber, event):
        raise ValueError("congress-meeting-identity-conflict")
    day = calendar_day(original.get("date"))
    basis = "committeeMeeting.date" if day else None
    common = {"identity": f"{congress}/{chamber}/{event}", "as_of": day, "date_basis": basis,
              "congress": int(congress)}
    for name in ("title", "description"):
        if isinstance(original.get(name), str):
            yield NativeProse(**common, field=f"committeeMeeting.{name}", pointer=f"/committeeMeeting/{name}",
                              text=original[name], source_url=publisher.geturl())
    for collection, names in (
        ("meetingDocuments", ("name", "description")), ("witnessDocuments", ("name", "description")),
        ("videos", ("name", "title")),
    ):
        for ordinal, item in enumerate(original.get(collection) or ()):
            if not isinstance(item, dict) or public_comment_record(
                item.get("documentType") or item.get("type"), item.get("url")
            ):
                continue
            for name in names:
                if isinstance(item.get(name), str):
                    yield NativeProse(**common, field=f"committeeMeeting.{collection}[].{name}",
                                      pointer=f"/committeeMeeting/{collection}/{ordinal}/{name}",
                                      text=item[name], source_url=item.get("url") or publisher.geturl(),
                                      item=f"{collection}:{ordinal}")


def mods_prose(raw):
    mods = parse_mods_document(raw)
    ids = {value for value in mods.root.access_ids if value and PACKAGE_ID.fullmatch(value)}
    if len(ids) > 1:
        # The root URI identifies this metadata; other access IDs can name its parts or aliases.
        ids &= {
            uri[1] for node in mods.xml.findall(f"{MODS}identifier")
            if node.get("type") == "uri" and (uri := MODS_PACKAGE_URI.fullmatch(node.text or ""))
        }
    if len(ids) != 1:
        raise ValueError("unverified-govinfo-package-identity")
    package, = ids
    native_dates = {day for value in mods.root.held_dates if (day := calendar_day(value)) is not None}
    basis = "mods.extension.heldDate"
    if not native_dates and not mods.root.held_dates:
        native_dates = {day for node in mods.xml.findall(f"{MODS}originInfo/{MODS}dateIssued")
                        if (day := calendar_day(node.text)) is not None}
        basis = "mods.originInfo.dateIssued"
    day = next(iter(native_dates)) if len(native_dates) == 1 else None
    congresses = {int(value) for value in mods.root.congresses if value and value.isdecimal()}
    common = {
        "identity": package, "as_of": day, "date_basis": basis if day else None,
        "source_url": f"https://www.govinfo.gov/metadata/pkg/{package}/mods.xml",
        "congress": next(iter(congresses)) if len(congresses) == 1 else None,
    }
    for i, entry in enumerate(mods.root.titles, 1):
        for name, value in (("title", entry.title), ("subTitle", entry.subtitle)):
            if value:
                yield NativeProse(**common, field=f"mods.titleInfo[].{name}", text=value,
                                  pointer=f"/mods/titleInfo[{i}]/{name}")
    for i, node in enumerate(mods.xml.findall(f"{MODS}abstract"), 1):
        yield NativeProse(**common, field="mods.abstract[]", text="".join(node.itertext()),
                          pointer=f"/mods/abstract[{i}]")


def hearing_prose(raw, entry):
    url = entry.get("source_url") or ""
    address = urlsplit(url)
    route = HEARING_URL.fullmatch(address.path)
    if address.hostname != "www.govinfo.gov" or route is None:
        raise ValueError("unverified-govinfo-hearing-route")
    package, congress = route.groups()
    text = parse_transcript_html(raw).text
    title_page = text[:2200]
    header = HEARING_HEADER.search(title_page)
    if header is None or header[1] != congress:
        raise ValueError("unverified-govinfo-hearing-header")
    # Keep the current Publishing Office marker for existing undivided title pages.
    known_publisher = HEARING_PUBLISHER.search(title_page) or (
        not header["division"] and "U.S. Government Publishing Office" in title_page
    )
    if not known_publisher:
        raise ValueError("unverified-govinfo-hearing-header")
    days = hearing_days(text, int(congress), volume=is_multi_hearing_volume(text.split("[", 1)[0]))
    day = calendar_day(days[0]) if len(days) == 1 else None
    yield NativeProse(package, "govinfo_hearing_html.text", "/", text, day,
                      "govinfo.hearing_day_header" if day else None, url, int(congress))


def webvtt_prose(raw, entry, dates):
    proof = entry.get("proof")
    if not isinstance(proof, dict):
        raise ValueError("missing-caption-collector-receipt")
    receipt = json.loads(verified_bytes(proof))
    video = receipt.get("video_id")
    selected = Path(entry["path"]).name
    scope = receipt.get("scope") or {}
    url = f"https://www.youtube.com/watch?v={video}"
    if (not isinstance(video, str) or not VIDEO_ID.fullmatch(video)
            or scope.get("kind") != "youtube_english_webvtt" or scope.get("video_url") != url
            or receipt.get("kind") not in {"manual", "auto"}
            or selected != receipt.get("selected_track") or selected not in (receipt.get("track_files") or ())):
        raise ValueError("unverified-caption-track-identity")
    key = f"youtube:{video}"
    days = dates.get(key, set())
    day = next(iter(days)) if len(days) == 1 and None not in days else None
    cues = parsed_cues(raw.decode("utf-8"), url)
    for i, cue in enumerate(cues):
        yield NativeProse(key, "webvtt.cues[].text", f"/cues/{i}/text", "\n".join(cue.text), day,
                          "meetings.meeting_date:exact_video_link" if day else None, url,
                          item=f"{cue.start}/{cue.end}")


def read_unpublished(manifest, dates, consume):
    data = manifest.read_bytes()
    plan = json.loads(data)
    if plan.get("schema_version") != 1 or not isinstance(plan.get("inputs"), list):
        raise ValueError("Invalid retained member-mention manifest")
    outcomes = []
    seen = set()
    for entry in plan["inputs"]:
        kind = entry["kind"]
        digest = entry["sha256"]
        if kind not in FIELDS:
            raise ValueError(f"Unapproved retained prose route: {kind}")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or (kind, digest) in seen:
            raise ValueError("Invalid or duplicated retained prose source digest")
        seen.add((kind, digest))
        outcome = {"kind": kind, "path": entry["path"], "sha256": digest}
        for field in ("proof", "source_url", "source_evidence"):
            if field in entry:
                outcome[field] = entry[field]
        try:
            raw = verified_bytes(entry)
            if kind == "congress_meeting_json":
                values = list(meeting_prose(raw, entry))
            elif kind == "govinfo_mods":
                values = list(mods_prose(raw))
            elif kind == "govinfo_hearing_html":
                values = list(hearing_prose(raw, entry))
            else:
                values = list(webvtt_prose(raw, entry, dates))
        except (OSError, ValueError, KeyError, TypeError, ParseError, RuntimeError) as error:
            outcomes.append(outcome | {"status": "held", "reason": str(error)})
            continue
        for value in values:
            consume(value, entry)
        outcomes.append(outcome | {"status": "read", "field_values": len(values)})
    return {"path": str(manifest.resolve()), "sha256": sha256(data).hexdigest(), "inputs": outcomes}

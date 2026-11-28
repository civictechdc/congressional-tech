"""Check reviewed print links against original MODS headlines and a frozen meeting rollup.

Use on a bounded, manually selected case set with distinctive exact headlines.
The case file lists a package_id, the event_id of its reviewed sitting, and
other_event_ids to check for erroneous links. A joint sitting can be listed
separately for each co-host. If a co-host uses a different headline, supply
both reviewed headlines as print_headline and meeting_headline. In that case
the rollup must also state the print's congress and jacket. The check reads
the primary MODS cover and held date and the independent Congress.gov rollup;
witness tokenization, word overlap, and MODS eventIds do not enter it.
For identical headlines, an optional roster_affiliation is a reviewed phrase
from the print's roster and the sitting's official organization field.
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from typing import NamedTuple
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import pyarrow.parquet as pq


NS = {"m": "http://www.loc.gov/mods/v3"}
EASTERN = ZoneInfo("America/New_York")


class Cover(NamedTuple):
    title: str
    dates: set[str]
    roster: list[str]


def headline(value):
    return " ".join((value or "").strip(' "“”').casefold().split())


def print_cover(path):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    title = root.findtext("m:titleInfo/m:title", namespaces=NS)
    dates = {element.text for element in root.findall(".//m:heldDate", NS) if element.text}
    roster = [headline(" ".join(w.itertext())) for w in root.findall(".//m:witness", NS)]
    return Cover(headline(title), dates, roster)


def sitting_day(meeting):
    if meeting is None or not meeting.get("meeting_date"):
        return None
    try:
        start = datetime.fromisoformat(meeting["meeting_date"])
    except ValueError:
        return None
    return start.astimezone(EASTERN).date().isoformat() if start.tzinfo else None


def has_jacket(package, meeting):
    parts = re.fullmatch(r"CHRG-(\d+)[hsj]hrg0*(\d+)", package)
    return (parts is not None and str(meeting.get("congress")) == parts[1]
            and any(j.lstrip("0") == parts[2] for j in meeting.get("hearing_jackets") or () if j))


def organizations(meeting):
    return {headline(w["organization"]) for w in meeting.get("witnesses") or () if w.get("organization")}


def check_sitting(case, cover, meeting):
    day = sitting_day(meeting)
    if cover is None or day is None:
        return "missing or unreadable MODS, event, or event date"
    stated = headline(meeting["title"])
    if not cover.title or not stated or day not in cover.dates:
        return "raw headline and date do not establish the reviewed sitting"
    if cover.title != stated and not (
        cover.title == headline(case.get("print_headline")) and stated == headline(case.get("meeting_headline"))
        and has_jacket(case["package_id"], meeting)
    ):
        return "raw headline and date do not establish the reviewed sitting"
    affiliation = headline(case.get("roster_affiliation"))
    if affiliation and (not any(affiliation in line for line in cover.roster)
                        or affiliation not in organizations(meeting)):
        return "reviewed affiliation absent from the print roster or official organizations"
    return None


def check_links(cases, meetings, cover_dir, observed):
    """Return checked additions/omissions and every pair without sufficient raw evidence."""
    accepted, rejected, unread = set(), set(), {}
    covers = {package: print_cover(cover_dir / f"{package}.xml") for package in {c["package_id"] for c in cases}}
    recognized_headlines = {}
    for case in cases:
        package, event = case["package_id"], case["event_id"]
        pair = (package, event)
        cover = covers[package]
        meeting = meetings.get(event)
        if reason := check_sitting(case, cover, meeting):
            unread[pair] = reason
        else:
            accepted.add(pair)
            recognized_headlines.setdefault(package, {cover.title}).add(headline(meeting["title"]))
    for case in cases:
        package = case["package_id"]
        for other in case["other_event_ids"]:
            negative = (package, other)
            other_meeting = meetings.get(other)
            other_day = sitting_day(other_meeting)
            if (package not in recognized_headlines or other_day is None or not headline(other_meeting["title"])):
                unread[negative] = "missing independently identified sitting or competing headline"
            elif other_day in covers[package].dates and headline(other_meeting["title"]) in recognized_headlines[package]:
                affiliation = headline(case.get("roster_affiliation"))
                other_organizations = organizations(other_meeting)
                if ((package, case["event_id"]) in accepted and affiliation and other_organizations
                        and affiliation not in other_organizations):
                    rejected.add(negative)
                else:
                    unread[negative] = "competing headline is identical; inspect the underlying sitting"
            else:
                rejected.add(negative)
    # Conflicting case designations are not assertions in either direction.
    for pair in accepted & rejected:
        unread[pair] = "conflicting reviewed sitting and competing record"
    accepted.difference_update(unread)
    rejected.difference_update(unread)
    return {
        "checked": len(accepted) + len(rejected),
        "missing": sorted(accepted - observed),
        "wrong": sorted(rejected & observed),
        "unread": [[*pair, reason] for pair, reason in sorted(unread.items())],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cases", "meetings", "covers", "links"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text())
    ids = sorted({str(event) for row in cases for event in (row["event_id"], *row["other_event_ids"])})
    meetings = pq.read_table(args.meetings, columns=["event_id", "title", "meeting_date", "congress", "hearing_jackets", "witnesses"],
                             filters=[("event_id", "in", ids)]).to_pylist()
    link_rows = json.loads(args.links.read_text())
    report = check_links(cases, {int(row["event_id"]): row for row in meetings}, args.covers,
                         {(row["package_id"], row["event_id"]) for row in link_rows})
    print(json.dumps(report, indent=2))
    return int(bool(report["missing"] or report["wrong"] or report["unread"]))


if __name__ == "__main__":
    raise SystemExit(main())

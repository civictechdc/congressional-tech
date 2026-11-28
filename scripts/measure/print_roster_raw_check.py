"""Check reviewed print links against original MODS headlines and a frozen meeting rollup.

Use on a bounded, manually selected case set with distinctive exact headlines.
The case file lists a package_id, the event_id of its reviewed sitting, and
other_event_ids to check for erroneous links. Suitability is checked by reading
the primary MODS title and held date against the independent Congress.gov
rollup; witness tokenization, eligibility thresholds, and MODS eventIds do
not enter the check. It is not a matcher for arbitrary package candidates.
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import pyarrow.parquet as pq


NS = {"m": "http://www.loc.gov/mods/v3"}
EASTERN = ZoneInfo("America/New_York")


def headline(value):
    return " ".join((value or "").strip(' "“”').casefold().split())


def print_cover(path):
    if not path.is_file():
        return None
    root = ET.parse(path).getroot()
    title = root.findtext("m:titleInfo/m:title", namespaces=NS)
    dates = {element.text for element in root.findall(".//m:heldDate", NS)}
    return headline(title), dates


def check_links(cases, meetings, cover_dir, observed):
    """Return checked additions/omissions and every pair without sufficient raw evidence."""
    accepted, rejected, unread = set(), set(), {}
    for case in cases:
        package, event = case["package_id"], case["event_id"]
        pair = (package, event)
        cover = print_cover(cover_dir / f"{package}.xml")
        meeting = meetings.get(event)
        if cover is None or meeting is None or not meeting["meeting_date"]:
            unread[pair] = "missing MODS, event, or event date"
        else:
            start = datetime.fromisoformat(meeting["meeting_date"]).astimezone(EASTERN)
            if not cover[0] or cover[0] != headline(meeting["title"]) or start.date().isoformat() not in cover[1]:
                unread[pair] = "raw headline and date do not establish the reviewed sitting"
            else:
                accepted.add(pair)
        for other in case["other_event_ids"]:
            negative = (package, other)
            other_meeting = meetings.get(other)
            if pair not in accepted or other_meeting is None or not headline(other_meeting["title"]):
                unread[negative] = "missing independently identified sitting or competing headline"
            elif cover[0] == headline(other_meeting["title"]):
                unread[negative] = "competing headline is identical; inspect the underlying sitting"
            else:
                rejected.add(negative)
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
    meetings = pq.read_table(args.meetings, columns=["event_id", "title", "meeting_date"],
                             filters=[("event_id", "in", ids)]).to_pylist()
    link_rows = json.loads(args.links.read_text())
    report = check_links(cases, {int(row["event_id"]): row for row in meetings}, args.covers,
                         {(row["package_id"], row["event_id"]) for row in link_rows})
    print(json.dumps(report, indent=2))
    return int(bool(report["missing"] or report["wrong"] or report["unread"]))


if __name__ == "__main__":
    raise SystemExit(main())

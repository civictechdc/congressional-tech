"""The opt-in writer preserves independent archive fields and body provenance."""

from datetime import date
from hashlib import sha256
import json
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication.archive_format import release_identity
from viewer_publication.member_mentions import main, selected_inputs


def write_json(path, contents):
    path.write_text(json.dumps(contents))
    return path


def build_inputs(root):
    archive = root / "archive"
    archive.mkdir()
    text = "Réunion. The senior Senator from Vermont then introduced the measure."
    saved = sha256(b"The separately retained document bytes").digest()
    body_path = root / "body_text.parquet"
    pq.write_table(pa.Table.from_pylist([
        {"saved_body": saved, "text": text, "text_sha256": sha256(text.encode()).digest()},
    ]), body_path)
    doc = {
        "saved_body": saved, "hidden": False, "format": "pdf", "congress": 119,
        "title": "Senator Bernie Sanders", "description": "A statement from Senator Peter Welch",
        "document_date": date(2025, 5, 3), "document_date_status": "accepted", "published_on": None,
        "page_metadata": [
            {"field": "description", "selected": True, "value": "A statement from Senator Peter Welch",
             "path": "/og/description", "context_url": "https://example.invalid/document"},
            {"field": "description", "selected": False, "value": "Statement by Senator Bernie Sanders",
             "path": "/twitter/description", "context_url": "https://example.invalid/document"},
        ],
    }
    per_event = {
        "event_id": 456, "congress": 119, "meeting_date": date(2025, 5, 3),
        "title": "Hearing with Senator Bernie Sanders",
        "document_references": [{
            "collection": "meetingDocuments", "ordinal": 4, "url": "https://example.invalid/exact-doc",
            "description": "Written testimony by Senator Peter Welch", "name": "Statement of Senator Bernie Sanders",
        }],
        "videos": [{
            "name": "Remarks by the senior Senator from Vermont", "url": "https://example.invalid/video",
            "video_key": "youtube:video",
        }],
    }
    tables = {
        "detail": [
            dict(doc, link_key=b"modernid"),
            dict(doc, link_key=b"historid", document_date=date(2015, 3, 1), congress=114, description=None),
            dict(doc, link_key=b"unknown1", document_date_status="refused", description=None),
            dict(doc, link_key=b"hiddenid", hidden=True),
            dict(doc, link_key=b"zip___id", format="zip"),
            dict(doc, link_key=b"nobody__", saved_body=None, description=None),
        ],
        "sources": [
            {"list_row": 0, "ordinal": 0, "url": "https://example.invalid/source", "link_text": "Senator Bernie Sanders"},
            {"list_row": 3, "ordinal": 0, "url": "https://example.invalid/hidden", "link_text": "Senator Bernie Sanders"},
        ],
        "meetings": [per_event],
        "videos": [{
            "video_key": "youtube:video", "title": "Senator Bernie Sanders",
            "source_description": "Introductory remarks by Senator Peter Welch",
            "video_published_at": None, "published_at": date(2025, 5, 4),
        }],
        "committee_records": [{
            "record_key": "event-record", "event_id": 456, "url": "https://example.invalid/vote-link",
            "source_description": "Written remarks by Senator Peter Welch",
        }],
        "bills": [
            {"bill_id": "119-s-1", "title": "Remarks by Senator Peter Welch", "short_title": None,
             "introduced": None, "latest_action_date": date(2025, 5, 5), "latest_action_text": "Introduced in Senate."},
            {"bill_id": "119-s-2", "title": "Remarks by Senator Peter Welch", "short_title": None,
             "introduced": None, "latest_action_date": date(2025, 5, 5), "latest_action_text": "Referred to the Committee"},
            {"bill_id": "119-s-3", "title": "Remarks by Senator Peter Welch", "short_title": None,
             "introduced": date(2025, 5, 1), "latest_action_date": date(2025, 5, 5),
             "latest_action_text": "Introduced in Senate."},
        ],
    }
    entries = []
    for name, rows in tables.items():
        path = archive / (name + ".parquet")
        pq.write_table(pa.Table.from_pylist(rows), path)
        entries.append({"name": path.name, "rows": len(rows), "sha256": sha256(path.read_bytes()).hexdigest(),
                        "size": path.stat().st_size})
    release = release_identity(1, entries)
    write_json(archive / "manifest.json", {"release_id": release, "files": entries, "schema_version": 1})
    pin = write_json(root / "body-pin.json", {
        "release_id": release, "detail": {k: entries[0][k] for k in ("sha256", "size")},
        "sha256": sha256(body_path.read_bytes()).hexdigest(), "bytes": body_path.stat().st_size, "rows": 1,
    })
    historical = write_json(root / "historical.json", [{
        "id": {"bioguide": "L000174"}, "name": {"first": "Patrick", "last": "Leahy"},
        "terms": [{"type": "sen", "state": "VT", "start": "1975-01-03", "end": "2023-01-03", "class": 3}],
    }])
    current = write_json(root / "current.json", [
        {
            "id": {"bioguide": "S000033"}, "name": {"first": "Bernard", "nickname": "Bernie", "last": "Sanders",
                                                  "official_full": "Bernard Sanders"},
            "terms": [{"type": "sen", "state": "VT", "start": "2007-01-03", "end": "2031-01-03", "class": 1}],
        },
        {
            "id": {"bioguide": "W000800"}, "name": {"first": "Peter", "last": "Welch"},
            "terms": [{"type": "sen", "state": "VT", "start": "2023-01-03", "end": "2029-01-03", "class": 3}],
        },
    ])
    return archive, body_path, pin, historical, current, text


def test_body_export_requires_exact_local_bytes(tmp_path):
    archive, body, pin, *_ = build_inputs(tmp_path)
    with body.open("ab") as stream:
        stream.write(b"invalid suffix")
    with pytest.raises(ValueError, match="File size mismatch"):
        selected_inputs(archive, body, pin)


@pytest.mark.skipif(sys.version_info >= (3, 13), reason="SpicyDocs members reader requires Python 3.12")
def test_normal_local_writer_reads_fields_with_their_independent_dates_and_offsets(tmp_path):
    archive, body, pin, historical, current, text = build_inputs(tmp_path)
    output = tmp_path / "evidence"
    args = [
        "--archive-dir", str(archive), "--body-text", str(body), "--body-text-pin", str(pin),
        "--legislators-historical", str(historical), "--legislators-current", str(current),
        "--roster-as-of", "2026-10-05", "--output", str(output),
    ]
    main(args)
    evidence = pq.read_table(output / "member_mentions.parquet").to_pylist()
    rec = {r["record_id"]: r for r in evidence if r["source_field"] == "body_text.text"}
    assert set(rec) == {raw.hex() for raw in (b"modernid", b"historid", b"unknown1")}
    assert rec[b"modernid".hex()]["bioguide"] == "S000033"
    assert rec[b"historid".hex()]["bioguide"] == "L000174"
    assert rec[b"unknown1".hex()]["status"] == "unresolved"
    assert rec[b"unknown1".hex()]["bioguide"] is None
    assert rec[b"unknown1".hex()]["as_of"] is None
    for row in rec.values():
        assert row["source_text_sha256"] == sha256(text.encode()).hexdigest()
        assert row["quote"] == text[row["span_start"]:row["span_end"]]
    meeting_refs = [r for r in evidence if r["source_field"].startswith("meetings.document_references[]")]
    assert {r["source_field"].split(".")[-1] for r in meeting_refs} == {"name", "description"}
    assert {r["source_item_id"] for r in meeting_refs} == {"meetingDocuments:4"}
    assert {r["source_index"] for r in meeting_refs} == {0}
    assert {r["bioguide"] for r in meeting_refs} == {"S000033", "W000800"}
    assert {r["source_field"] for r in evidence} >= {
        "detail.title", "detail.description", "meetings.title", "meetings.videos[].name",
        "videos.title", "videos.source_description",
    }
    links = [r for r in evidence if r["source_field"] == "sources.link_text"]
    assert len(links) == 1 and links[0]["record_id"] == b"modernid".hex()
    descriptions = [r for r in evidence if r["source_field"] == "detail.page_metadata[].value"]
    assert descriptions and {r["source_item_id"] for r in descriptions} == {"/og/description"}
    dates = {r["record_id"]: (r["as_of"], r["date_basis"]) for r in evidence
             if r["source_field"] in {"bills.title", "committee_records.source_description", "videos.source_description"}}
    assert dates == {
        "119-s-1": (date(2025, 5, 5), "bills.latest_action_date:introduction"),
        "119-s-2": (None, None),
        "119-s-3": (date(2025, 5, 1), "bills.introduced"),
        "event-record": (date(2025, 5, 3), "meetings.meeting_date"),
        "youtube:video": (date(2025, 5, 4), "videos.published_at"),
    }
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["coverage"]["meetings.description"]["unavailable_in_selected_schema"]
    assert manifest["coverage"]["body_text.text"]["source_values"] == 4
    assert manifest["coverage"]["body_text.text"]["empty_or_missing"] == 1
    assert manifest["date_coverage"]["bills.title"] == {
        "no_source_date": 1, "bills.introduced": 1, "bills.latest_action_date:introduction": 1,
    }
    assert manifest["occurrence_rows"] == len(evidence)
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 1
    assert pq.read_metadata(output / "member_mentions.parquet").num_rows == len(evidence)


def test_additional_field_keeps_the_native_child_location_and_date():
    from viewer_publication import member_mention_fields as fields

    row = {
        "nomination_id": "114-pn-42",
        "committee_activities": [
            {"activities": []},
            {"activities": [
                {"date": "2016-10-19T00:15:00-04:00", "name": "Senator Tester"},
                {"date": "2016-10-20", "name": "Senator Grassley"},
            ]},
        ],
    }
    rule = next(b for b in fields.FIELDS["nominations"] if "committee_activities" in b.path)
    parent, pointer, ordinal, text = next(fields.values(row, rule.path))
    assert (pointer, ordinal, text) == ("committee_activities[1].activities[0].name", 0, "Senator Tester")
    assert fields.action_date("nominations", row, parent, rule) == (
        date(2016, 10, 19), "nominations.committee_activities[].activities[].date",
    )
    assert fields.vote_day({"vote_day": "2016-10-20", "vote_date": "2016-10-21"}) == (
        None, "conflicting_native_vote_dates",
    )
    assert fields.vote_day({"vote_day": "2016-10-20", "vote_date": "October 20, 2016"}) == (
        date(2016, 10, 20), "roll_call_votes.vote_day",
    )


def test_retained_meeting_checks_native_identity_and_excludes_comment_attachments(tmp_path):
    from viewer_publication.member_mention_retained import meeting_prose, read_unpublished

    raw = {
        "request": {"congress": "119", "chamber": "house", "eventId": "119999"},
        "committeeMeeting": {
            "congress": 119, "chamber": "House", "eventId": "119999", "date": "2026-05-01T18:00:00Z",
            "title": "Testimony from Representative Courtney",
            "meetingDocuments": [
                {"name": "Public comment by Representative Courtney", "documentType": "Public Comment"},
                {"name": "Comment attachment", "url": "https://www.regulations.gov/comment/EXAMPLE-42"},
                {"name": "Testimony by Representative Courtney", "documentType": "Witness Statement"},
            ],
        },
    }
    url = "https://api.congress.gov/v3/committee-meeting/119/house/119999"
    originals = json.dumps(raw).encode()
    values = list(meeting_prose(originals, {"source_url": url}))
    assert [(v.pointer, v.as_of) for v in values] == [
        ("/committeeMeeting/title", date(2026, 5, 1)),
        ("/committeeMeeting/meetingDocuments/2/name", date(2026, 5, 1)),
    ]
    with pytest.raises(ValueError, match="request-route-conflict"):
        list(meeting_prose(originals, {"source_url": url + "1"}))
    source = tmp_path / "meeting.json"
    source.write_bytes(originals)
    manifest = write_json(tmp_path / "inputs.json", {"schema_version": 1, "inputs": [{
        "kind": "congress_meeting_json", "path": str(source), "sha256": "0" * 64, "source_url": url,
    }]})
    read = read_unpublished(manifest, {}, lambda *_: pytest.fail("mismatched original was consumed"))
    assert [(x["status"], x["reason"]) for x in read["inputs"]] == [("held", "retained-native-byte-mismatch")]


@pytest.mark.parametrize(("header", "office"), [
    ("[Senate Hearing 116-91, Part 1]", "[From the U.S. Government Publishing Office]"),
    ("[Senate Hearing 116-91, Volume 2]", "[From the U.S. Government Publishing Office]"),
    ("[Senate Hearing 116-91, PART III]", "[From the U.S. Government Publishing Office]"),
    ("[Senate Hearing 116-91]", "[From the U.S. Government Printing Office]"),
    ("[Senate Hearing 116-]", "[From the U.S. Government Publishing Office]"),
    ("[Joint House and Senate Hearing, 116 Congress]", "[From the U.S. Government Publishing Office]"),
])
def test_retained_hearing_accepts_distinct_publisher_title_page_forms(header, office):
    from viewer_publication.member_mention_retained import hearing_prose

    url = "https://www.govinfo.gov/content/pkg/CHRG-116shrg38478/html/CHRG-116shrg38478.htm"
    text = f"{header}\n{office}\n\nWEDNESDAY, MARCH 4, 2020\nSenator Leahy.\n"
    reading, = hearing_prose(f"<pre>{text}</pre>".encode(), {"source_url": url})
    assert (reading.identity, reading.congress, reading.pointer, reading.as_of, reading.text) == (
        "CHRG-116shrg38478", 116, "/", date(2020, 3, 4), text,
    )
    for altered in (
        text.replace("Hearing, 116", "Hearing, 115").replace("Hearing 116", "Hearing 115"),
        text.replace(office, "A site mentioning a printing office"),
    ):
        with pytest.raises(ValueError, match="unverified-govinfo-hearing-header"):
            list(hearing_prose(altered.encode(), {"source_url": url}))


def test_retained_mods_uses_unique_native_root_package_uri():
    from viewer_publication.member_mention_retained import mods_prose

    uri = '<identifier type="uri">https://www.govinfo.gov/app/details/CRPT-108hrpt155</identifier>'
    xml = f'<mods xmlns="http://www.loc.gov/mods/v3">{uri}<extension>' \
          '<accessId>CRPT-108hrpt155</accessId><accessId>CRPT-108hrpt155-pt1</accessId>' \
          '</extension><originInfo><dateIssued>2003-06-10</dateIssued></originInfo>' \
          '<titleInfo><title>Title for Representative Collins</title></titleInfo></mods>'
    value, = mods_prose(xml.encode())
    assert (value.identity, value.as_of, value.pointer) == (
        "CRPT-108hrpt155", date(2003, 6, 10), "/mods/titleInfo[1]/title",
    )
    part = uri.replace("CRPT-108hrpt155", "CRPT-108hrpt155-pt1")
    for altered in (xml.replace(uri, ""), xml.replace(uri, uri + part),
                    xml.replace("www.govinfo.gov", "example.gov")):
        with pytest.raises(ValueError, match="unverified-govinfo-package-identity"):
            list(mods_prose(altered.encode()))

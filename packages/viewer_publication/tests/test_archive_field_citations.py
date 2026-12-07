import json
import re
from collections import Counter
from contextlib import closing
from datetime import date
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from viewer_publication import archive_field_citations as fields
from viewer_publication import cited_authorities


@pytest.mark.parametrize("rigor", cited_authorities.CLI_RIGOR_TIERS)
def test_meeting_reference_uses_native_congress_and_exact_array_index(tmp_path, rigor):
    text = "Plans for H.R. 1505"
    document_references = [
        {"name": "Before", "role": "witness-document"},
        {"name": text, "role": "bill"},
        {"name": "Public Law 123-456", "role": "public comment"},
    ]
    meetings = tmp_path / "meetings.parquet"
    pq.write_table(pa.Table.from_pylist([
        {"event_id": 10, "congress": 118, "title": text, "document_references": document_references},
        {"event_id": 20, "congress": 119, "title": text, "document_references": document_references},
    ]), meetings)
    source_fields = list(fields.fields_from_table("meetings", meetings))
    assert [value.path for value in source_fields if value.record_id == "10"] == [
        "document_references[0].name", "document_references[1].name", "title",
    ]

    result = tmp_path / "rows.parquet"
    schema = pa.schema([
        ("member_key", pa.string()), ("body", pa.string()), ("text_sha256", pa.string()),
        ("cited_reference", pa.list_(pa.string())), ("citation_occurrences", pa.string()),
    ])
    with closing(cited_authorities.CitationGeneration(
        tmp_path, tmp_path / "cache.sqlite", {"coverage": {"truncated": 0}}, {}, rigor=rigor
    )) as reader:
        written = fields.prepare_rows(result, schema, source_fields, reader, Counter())
        status, _, unscoped = reader.find(text, None, sha256(text.encode()).hexdigest(), None, pdf=False)
        assert status == "completed"
        assert not any(entry["cited_reference"] for entry in unscoped)
    assert written == len(source_fields)
    parsed = [json.loads(row["citation_occurrences"]) for row in pq.read_table(result).to_pylist()]
    actual = [item for row in parsed for item in row]
    assert {
        (item["source_record_id"], item["source_field_path"], item["cited_reference"])
        for item in actual
    } == {
        (event, path, f"bill_number:{congress}-hr-1505")
        for event, congress in (("10", 118), ("20", 119))
        for path in ("document_references[1].name", "title")
    }
    assert all(text[item["span_start"]:item["span_end"]] == item["matched_text"] for item in actual)


def test_conditional_metadata_selects_prose_and_leaves_out_legacy_classification_facts(tmp_path):
    path = tmp_path / "detail.parquet"
    pq.write_table(pa.Table.from_pylist([{
        "link_key": bytes.fromhex("0011223344556677"),
        "description": "Selected prose.",
        "facts": [
            {"field": "document_kind", "value": "testimony"},
            {"field": "measure_references", "value": "H.R. 1505"},
        ],
        "page_metadata": [
            {"field": "description", "value": "Publisher text.", "selected": False},
            {"field": "declared_url", "value": "https://example.org/", "selected": True},
            {"field": "description", "value": "Selected publisher text.",
             "selected": True, "path": "/html/head/meta"},
        ],
    }]), path)
    counts = Counter()
    values = list(fields.fields_from_table("detail", path, stats=counts))
    assert [(value.path, value.text) for value in values] == [
        ("description", "Selected prose."), ("page_metadata[2].value", "Selected publisher text."),
    ]
    assert values[1].citation_context == {"source_item_path": "/html/head/meta"}
    assert counts["detail.facts[].value:eligible"] == 0
    assert counts["detail.facts[].value:excluded"] == 2


def test_recording_bill_context_requires_agreement_from_every_selected_meeting(tmp_path):
    meetings = tmp_path / "meetings.parquet"
    pq.write_table(pa.Table.from_pylist([
        {"event_id": 1, "congress": 114, "meeting_date": "2015-10-27"},
        {"event_id": 2, "congress": 114, "meeting_date": "2015-11-04"},
        {"event_id": 3, "congress": 119, "meeting_date": "2025-02-01"},
        {"event_id": 4, "congress": None, "meeting_date": "2015-10-27"},
    ]), meetings)
    contexts = fields.meeting_contexts(meetings)
    assert fields.recording_congress([1], contexts) == 114
    assert fields.recording_congress([1, 2], contexts) == 114
    for events in ([], [1, 3], [1, 4], [1, 5], [4]):
        assert fields.recording_congress(events, contexts) is None
    assert fields.recording_congress([1], fields.meeting_contexts(None)) is None


def test_video_uses_a_unique_selected_congress_and_withholds_conflicting_matches(tmp_path):
    rows = [
        {"video_key": "youtube:--phjdRAmUA", "title": "Hearing: H.R. 2278 (EventID=100978)",
         "published_at": "2015-10-07", "stated_event_ids": [100978]},
        {"video_key": "youtube:missingcase", "title": "Hearing: H.R. 2278", "stated_event_ids": [999]},
        {"video_key": "youtube:contradicts", "title": "Hearing: H.R. 2278", "stated_event_ids": [100978, 103049]},
        {"video_key": "youtube:directscope", "title": "Hearing: H.R. 2278", "stated_event_ids": [103049],
         "congress": 113},
    ]
    selected = {100978: {"congress": 113}, 103049: {"congress": 114}}
    path = tmp_path / "videos.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=pa.schema([
        ("video_key", pa.string()), ("title", pa.string()), ("published_at", pa.string()),
        ("stated_event_ids", pa.list_(pa.int64())), ("congress", pa.int64()),
    ])), path)
    sources = list(fields.fields_from_table("videos", path, meeting_context=selected))

    assert [(item.record_id, item.congress) for item in sources] == [
        ("youtube:--phjdRAmUA", 113),
        ("youtube:missingcase", None),
        ("youtube:contradicts", None),
        ("youtube:directscope", 113),
    ]
    assert sources[0].citation_context["bill_congress_basis"] == "publisher_stated_video_event"


def test_unlinked_dated_video_requires_complete_unique_agenda_and_independent_bill_name(tmp_path):
    video = {
        "video_key": "youtube:af03PHHKG5U", "title": "1.10.18 FC Markup 10:00 AM", "system_code": "hsii00",
        "source_description": "H.R. 219 Swan Lake Hydroelectric Project Boundary Correction Act\n\n"
        "H.R. 1220 To establish the Adams Memorial Commission\n\n"
        "H.R. 801 “Route 66 National Historic Trail Designation Act”",
    }
    context = {"congress": 115, "document_date": date(2018, 1, 10), "committee_keys": ["hsii00"],
               "title": "Markup on H.R. 219, H.R. 1220, and Route 66 National Historic Trail Designation Act"}
    known_name = "route 66 national historic trail designation act"
    authoritative = {(115, "hr", "801"): {known_name}, (116, "hr", "801"): {"reserve component act"}}
    path = tmp_path / "videos.parquet"
    pq.write_table(pa.Table.from_pylist([video]), path)
    candidates = list(fields.fields_from_table(
        "videos", path, meeting_context={106759: context}, bill_names=authoritative,
    ))
    assert {candidate.congress for candidate in candidates} == {115}
    assert candidates[0].citation_context["bill_congress_basis"] == "corroborated_markup_agenda"

    for meetings, names in (({106759: context, 106760: context}, authoritative), ({106759: context}, {})):
        assert all(candidate.congress is None for candidate in fields.fields_from_table(
            "videos", path, meeting_context=meetings, bill_names=names,
        ))


def test_metadata_historical_title_vote_role_and_nomination_labels(tmp_path):
    from viewer_publication import bill_evidence

    old = "H.R. 1448, VA Hospital Quality Report Card Act of 2007, seeks to establish a reporting requirement."
    agenda = "S.288, to amend the Indian Civil Rights Act of 1968 to extend tribal jurisdiction"
    assert bill_evidence.historical_title_spans(agenda, 116) == set()
    targets = [
        fields.FieldSource("detail", "2011-hearing", "description", old + " H.R. 250", "Witness", congress=112),
        fields.FieldSource("meetings", "326015", "title", agenda, "Business meeting", congress=116),
    ]
    meeting = tmp_path / "meetings.parquet"
    pq.write_table(pa.Table.from_pylist([{"event_id": 119325, "congress": 119, "document_references": [
        {"role": "Committee Recorded Vote", "description": "Roll Call Vote #5 | H.R. 8705 | Failed (15y-19n)"},
    ]}]), meeting)
    targets.extend(fields.fields_from_table("meetings", meeting))
    votes = tmp_path / "votes.parquet"
    pq.write_table(pa.Table.from_pylist([
        {"vote_id": "119-senate-1-37", "chamber": "senate", "congress": 119, "documents": [
            {"type": "PN", "number": "11", "congress": 119, "name": "PN11", "nomination_id": None},
            {"type": "PN", "number": "15", "congress": 118, "name": "PN15", "nomination_id": None},
            {"type": "PN", "number": "17", "congress": 119, "name": "PN17", "nomination_id": "118-pn-17"},
        ]}
    ]), votes)
    targets.extend(fields.fields_from_table("roll_call_votes", votes))
    bills = tmp_path / "bills.parquet"
    pq.write_table(pa.Table.from_pylist([{"bill_id": "118-s-2226", "amendments": [{
        "latest_action_text": "The Senate agreed to the amendment. Record Vote Number: 206. See 5 U.S.C. 552.",
    }]}]), bills)
    targets.extend(fields.fields_from_table("bills", bills))
    result = tmp_path / "prepared.parquet"
    schema = pa.schema([("body", pa.string()), ("cited_reference", pa.list_(pa.string())), ("citation_occurrences", pa.string())])
    with closing(cited_authorities.CitationGeneration(
        tmp_path, tmp_path / "cache.sqlite", {"coverage": {"truncated": 0}}, {}, bill_titles=bill_evidence.load_titles(None),
    )) as writer:
        fields.prepare_rows(result, schema, targets, writer, Counter())
    out = pq.read_table(result).to_pylist()
    assert [row["cited_reference"] for row in out] == [
        ["bill_number:112-hr-250"], ["bill_number:116-s-288"], ["bill_number:119-hr-8705"],
        ["nomination_id:119-PN11"], [], [], ["usc_section:5-552"],
    ]
    for row in out:
        for occurrence in json.loads(row["citation_occurrences"]):
            assert row["body"][occurrence["span_start"]:occurrence["span_end"]] == occurrence["matched_text"]


def test_archive_body_bill_proofs_require_the_actual_mention():
    from viewer_publication import bill_evidence

    catalog = bill_evidence.load_titles(None)
    source = "https://docs.house.gov/floor/Download.aspx?file=/billsthisweek/20250602/20250602.xml"
    text = "H.R. 1135\nListed measure\nH. Rept. 119-20, to accompany H.R. 1135.\nThe old H.R. 1135 was withdrawn."
    def reads(body=text, url=source, title="", package="", day=date(2025, 6, 2)):
        return bill_evidence.body_occurrences(catalog, body, url=url, title=title, package=package, congress=119, day=day)

    assert [(h["span_start"], h["cited_reference"]) for h in reads()] == [
        (0, "bill_number:119-hr-1135"), (text.index("H.R. 1135", 1), "bill_number:119-hr-1135"),
    ]
    assert not reads(url=source.replace("docs.house.gov", "archive.example"))
    assert not reads(day=date(2025, 6, 3))
    assert not reads(body=text.replace("119-20", "118-20"))
    title = 'H.R. 3538, Wildlife Confiscations Network Act of 2025; H.R. 3857, Snow Water Supply Forecasting Program'
    body = ('H.R. 3538 (Rep. Garbarino), "Wildlife Confiscations Network Act of 2025"\n\n'
            "H.R. 3857 would reauthorize the Snow Water Supply Forecasting Program.\n\n"
            "H.R. 3857 never passed. The Snow Water Supply Forecasting Program was later considered.\n\n"
            "H.R. 3538 (105th Congress) was withdrawn.")
    assert [(h["matched_text"], h["span_start"]) for h in reads(body=body, title=title, package="CHRG-119hhrg60951")] == [
        ("H.R. 3538", 0), ("H.R. 3857", body.index("H.R. 3857")),
    ]


def test_report_subject_is_bound_by_its_cover_and_the_specific_mention():
    from viewer_publication import bill_evidence as proof

    package = "CRPT-119hrpt770"
    url = "https://www.govinfo.gov/content/pkg/CRPT-119hrpt770/html/CRPT-119hrpt770.htm"
    text = ("[House Report 119-770]\n119th Congress   }                                     {       Report\n[To accompany H.R. 1693]\n"
            "The Committee, to whom was referred the bill (H.R. 1693) to redesignate the center, recommends passage.\n"
            "H.R. 1693 contains no unfunded mandates.\nAn earlier H.R. 1693 expired.")
    def read(value, source_url):
        return proof.body_occurrences(proof.load_titles(None), value, url=source_url, title="", package=package,
                                      congress=119, day=None)
    hits = read(text, url)
    assert [hit["span_start"] for hit in hits] == [m.start() for m in re.finditer(r"H\.R\. 1693", text)][:3]
    assert {hit["cited_reference"] for hit in hits} == {"bill_number:119-hr-1693"}
    assert not read(text.replace("119th Congress", "118th Congress"), url)
    assert not read(text, url.replace("119hrpt770.htm", "119hrpt771.htm"))


def test_bill_print_cover_report_label_and_native_bill_hyperlink():
    from viewer_publication import bill_evidence as proof

    text = "115th CONGRESS\n1st Session\nH. RES. 242\n[Report No. 115–77]"
    package = "BILLS-115hres242rh"
    url = f"https://www.govinfo.gov/content/pkg/{package}/xml/{package}.xml"
    hit, = proof.body_report_occurrences(text, package, 115, url)
    assert (hit["cited_reference"], text[hit["span_start"]:hit["span_end"]]) == ("committee_report:115-hrpt-77", "Report No. 115–77")
    assert not proof.body_report_occurrences(text, package, 114, url)
    assert not proof.body_report_occurrences(text, package.replace("rh", "ih"), 115, url)
    source = fields.FieldSource("sources", "parent:3", "link_text", "H.J.Res. 2", "Measure",
                                source_url="https://www.congress.gov/bill/108th-congress/house-joint-resolution/2")
    hit, = proof.field_occurrences(proof.load_titles(None), source)
    assert (hit["cited_reference"], hit["matched_text"]) == ("bill_number:108-hjres-2", "H.J.Res. 2")


def test_same_meeting_committee_tally_preserves_unrelated_floor_vote_and_bill(tmp_path):
    tally = "was NOT AGREED TO by a recorded vote of 3 yeas and 5 nays (Roll Call Vote No. 2)"
    amendment = "H.R. 4007 " + tally + ". The earlier House floor record was Roll Call Vote No. 2."
    directory = tmp_path / 'meetings.parquet'
    pq.write_table(pa.Table.from_pylist([{'event_id':102085, 'congress':113, 'document_references':[
        {'role':'Committee Amendment', 'name':amendment},
        {'role':'Committee Recorded Vote', 'name':tally},
        {'role':'Committee Amendment', 'name':tally.replace('3 yeas','4 yeas')},
    ]}]), directory)
    source, recorded, competing = fields.fields_from_table('meetings', directory)
    label='Roll Call Vote No. 2';sel='roll_call_vote:roll_call-2'
    for r in (source,recorded):
        a=r.text.index(label);assert r.bind(a,a+len(label),sel) is None
    a=source.text.rindex(label);assert source.bind(a,a+len(label),sel)=={}
    assert source.bind(0,len('H.R. 4007'),'bill_number:113-hr-4007')=={}
    a=competing.text.index(label);assert competing.bind(a,a+len(label),sel)=={}


def test_spoken_caption_year_requires_both_native_title_and_agenda():
    from spicy_docs_citations.bill_context import BillTitleIndex
    from viewer_publication import bill_evidence

    title = "Unlocking Native Lands and Opportunities for Commerce and Key Economic Developments Act of 2025"
    selector = "bill_number:119-s-3383"
    catalog = BillTitleIndex.from_rows([("119-s-3383", title)])
    spoken = title.upper().replace("2025", "2020 FIVE")
    text = f"WE ARE HERE TO CONSIDER ONE BILL. BILL. S 3383, {spoken}. THIS IS OLD BUSINESS FROM THE LAST CONGRESS."

    def observed(value, agenda):
        field = fields.FieldSource("recordings", "hearing", "tracks.cues.text", value, "Caption",
                                   congress=119, caption_agenda_bills=frozenset(agenda))
        return bill_evidence.field_occurrences(catalog, field)

    hit, = observed(text, {selector})
    assert (hit["cited_reference"], text[hit["span_start"]:hit["span_end"]]) == (selector, "S 3383")
    for value, agenda in (
        (text, {"bill_number:118-s-3383"}),
        (text.replace("KEY ECONOMIC", "NATIONAL ECONOMIC"), {selector}),
        (text.replace("2020 FIVE", "2020"), {selector}),
        (text.replace("2020 FIVE", "2020 FIVE YEARS AGO"), {selector}),
        (text.replace("S 3383", "S 338"), {selector}),
    ):
        assert not observed(value, agenda)


def test_archive_field_writer_counts_each_segmented_law_once(tmp_path):
    citation = "[29 U.S.C. § 1002](https://example.org/law)(2)(A)"
    text = f"🔎 {citation}; separately, {citation}. See 5 U.S.C. 552."
    source = fields.FieldSource("videos", "sample", "source_description", text, "Hearing")
    path = tmp_path / "prepared.parquet"
    schema = pa.schema([("citation_occurrences", pa.string()), ("body", pa.string())])
    with closing(cited_authorities.CitationGeneration(tmp_path, tmp_path / "cache.sqlite",
                                                      {"coverage": {"truncated": 0}}, {})) as writer:
        counts = Counter()
        fields.prepare_rows(path, schema, [source], writer, counts)
    row, = pq.read_table(path).to_pylist()
    import json
    found = json.loads(row["citation_occurrences"])
    split = [hit for hit in found if hit.get("source_segments")]
    assert len(split) == 2 and counts["occurrences"] == len(found)
    assert [h["span_start"] for h in split] == [m.start() + 1 for m in re.finditer(re.escape(citation), text)]
    for h in split:
        assert h["matched_text"] == "29 U.S.C. § 1002(2)(A)"
        assert [row["body"][p["start"]:p["end"]] for p in h["source_segments"]] == ["29 U.S.C. § 1002", "(2)(A)"]
        assert h["text_sha256"] == sha256(text.encode()).hexdigest() and h["source_field_path"] == "source_description"
    assert any(h["matched_text"] == "5 U.S.C. 552" and "source_segments" not in h for h in found)


def test_nested_citation_input_inherits_its_own_action_day(tmp_path):
    native = tmp_path / "bills.parquet"
    pq.write_table(pa.Table.from_pylist([{
        "bill_id": "118-hr-1", "introduced": date(2023, 1, 9),
        "latest_action_date": date(2024, 4, 10), "latest_action_text": "Older Americans Act",
        "cbo_estimates": [{"date": date(2024, 3, 8), "description": "First Step Act"}],
        "title": "Clean Air Act",
    }]), native)
    assert {s.path: s.document_date for s in fields.fields_from_table("bills", native)} == {
        "cbo_estimates[0].description": date(2024, 3, 8), "latest_action_text": date(2024, 4, 10),
        "title": date(2023, 1, 9),
    }


def test_caption_measure_numbers_need_independent_published_sources():
    from spicy_docs_citations.bill_context import BillTitleIndex
    from viewer_publication.bill_evidence import spoken_measure_occurrences

    catalog = BillTitleIndex.from_rows([
        ("118-s-2695", "Parity for Tribal Law Enforcement Act"),
        ("119-s-3135", "Cold Weather Diesel Reliability Act of 2026"),
        ("119-s-1462", "Fix Our Forests Act"),
    ])
    known = {}
    seed = "PASS THE PARITY FOR TRIBAL LAW ENFORCEMENT ACT. SENATE BILL 2695, WHICH WOULD HELP."
    restatement = "REGARDS TO SENATE BILL 2695, THE PRIORITY FOR TRIBAL LAW ENFORCEMENT ACT."
    assert not spoken_measure_occurrences(restatement, catalog, 118, (), {})
    hit, = spoken_measure_occurrences(seed, catalog, 118, (), known)
    assert hit["matched_text"] == "SENATE BILL 2695"
    hit, = spoken_measure_occurrences(restatement, catalog, 118, (), known)
    assert hit["cited_reference"] == "bill_number:118-s-2695"
    assert not spoken_measure_occurrences(restatement.replace("TRIBAL", "STATE"), catalog, 118, (), known)
    assert not spoken_measure_occurrences(restatement, catalog, 119, (), known)
    assert not spoken_measure_occurrences("In the prior Congress, "+restatement, catalog, 118, (), known)
    assert not spoken_measure_occurrences(restatement.replace("PRIORITY", "SUPPORT"), catalog, 118, (), known)

    for text, expected, selector in [
        ("CONSIDER S. 30 135, THE COLD WEATHER DIESEL RELIABILITY ACT.", "S. 30 135", "bill_number:119-s-3135"),
        ("S1462, FIX OUR FOREST ACTS AND 13 LAND EXCHANGE BILLS.", "S1462", "bill_number:119-s-1462"),
    ]:
        hit, = spoken_measure_occurrences(text, catalog, 119, {selector}, {})
        assert hit["cited_reference"] == selector
        assert text[hit["span_start"]:hit["span_end"]] == expected
        assert not spoken_measure_occurrences(text, catalog, 119, (), {})
        assert not spoken_measure_occurrences(text.replace("ACT", "AMENDMENT"), catalog, 119, {selector}, {})

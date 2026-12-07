from collections import Counter
import gzip
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq
from spicy_docs_citations.engine_evidence import extract_document_citation_evidence

from viewer_publication import caption_citations


def _vtt(*cues, mapped=False):
    text = "WEBVTT\n"
    if mapped:
        text += "X-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:183000\n"
    return (text + "\n" + "\n\n".join(f"{start} --> {end}\n{line}" for start, end, line in cues)).encode()


def _archive(tmp_path, tracks):
    recordings = tmp_path / "recordings.parquet"
    resources = tmp_path / "caption_resources.parquet"
    bodies = {}
    recording_rows = []
    resource_rows = []

    def store(body):
        digest = sha256(body).digest()
        bodies[digest.hex()] = gzip.compress(body)
        return digest

    for video, fmt, root, children in tracks:
        root_digest = store(root)
        recording_rows.append(dict(video_key=video, event_ids=[123], tracks=[dict(
            body=root_digest, suffix=".gz", format=fmt, language="en", production="test")]))
        if fmt == "m3u8":
            for ordinal, uri, body in [(0, None, root), *children]:
                resource_rows.append(dict(video_key=video, track_body=root_digest, ordinal=ordinal,
                    source_url=f"https://example.test/{uri or 'root.m3u8'}", declared_uri=uri,
                    body=store(body) if body is not None else None, suffix=".gz",
                    format="m3u8" if ordinal == 0 else "vtt", status="retained" if body else "missing"))
    pq.write_table(pa.Table.from_pylist(recording_rows), recordings)
    if resource_rows:
        pq.write_table(pa.Table.from_pylist(resource_rows), resources)
    return recordings, resources if resource_rows else None, bodies


def _read(recordings, resources, bodies):
    outcomes = Counter()
    fields = list(caption_citations.iter_fields(recordings, resources, lambda sha, _: bodies.get(sha), outcomes=outcomes))
    hits = []
    for field in fields:
        for match in extract_document_citation_evidence({"body": field.text}, kinds=("usc_section",)).occurrences:
            if source := field.bind(match["span_start"], match["span_end"]):
                hits.append((match["cited_reference"], field.citation_context, source))
    return hits, outcomes


def test_rollup_cross_cue_span_and_separate_recordings(tmp_path):
    data = _vtt(
        ("00:01.000", "00:02.000", "as described in <c>5 U.S.C.</c>"),
        ("00:02.000", "00:03.000", "as described in 5 U.S.C. 552"),
        ("00:03.000", "00:04.000", "as described in 5 U.S.C. 552"),
        ("00:09.000", "00:10.000", "5 U.S.C. 552 is also useful."),
    )
    tracks = [("youtube:abcdefghijk", "vtt", data, []), ("youtube:lmnopqrstuv", "vtt", data, [])]
    hits, outcomes = _read(*_archive(tmp_path, tracks))
    assert outcomes["verified_tracks"] == 2
    assert [selector for selector, _, _ in hits] == ["usc_section:5-552"] * 4
    assert len({context["caption_track_id"] for _, context, _ in hits}) == 2
    origin = hits[0][2]
    assert [span["cue_index"] for span in origin["cue_spans"]] == [0, 1]
    assert [(span["text_start"], span["text_end"]) for span in origin["cue_spans"]] == [(19, 27), (25, 28)]
    assert origin["playback_url"] == "https://www.youtube.com/watch?v=abcdefghijk&t=1s"
    assert origin["playback_start_seconds"] == 1.0
    assert origin["playback_end_seconds"] == 3.0


def test_hls_cites_across_adjacent_resources_and_preserves_original_clock(tmp_path):
    root = b"#EXTM3U\n#EXTINF:2\n1.vtt\n#EXTINF:2\n2.vtt\n#EXT-X-ENDLIST\n"
    left = _vtt(("00:01.000", "00:02.000", "as described in 5 U.S.C."), mapped=True)
    right = _vtt(("00:02.000", "00:03.000", "552 of the code"), mapped=True)
    hits, outcomes = _read(*_archive(tmp_path, [("senate:sample", "m3u8", root, [(1, "1.vtt", left), (2, "2.vtt", right)])]))
    assert outcomes["verified_resources"] == 2
    assert [selector for selector, _, _ in hits] == ["usc_section:5-552"]
    source = hits[0][2]
    assert [span["resource_ordinal"] for span in source["cue_spans"]] == [1, 2]
    assert source["cue_spans"][0]["timestamp_map"] == {"local": "00:00:00.000", "mpegts": 183000, "timescale": 90000}
    assert "playback_start_seconds" not in source and "playback_url" not in source


def test_missing_and_discontinuous_resources_do_not_form_citations(tmp_path):
    root = b"#EXTM3U\n#EXTINF:1\n1.vtt\n#EXTINF:1\n2.vtt\n#EXT-X-DISCONTINUITY\n#EXTINF:1\n3.vtt\n#EXTINF:1\n4.vtt\n"
    left = _vtt(("00:01.000", "00:02.000", "as described in 5 U.S.C."))
    right = _vtt(("00:02.000", "00:03.000", "552 of the code"))
    children = [(1, "1.vtt", left), (2, "2.vtt", None), (3, "3.vtt", right), (4, "4.vtt", right)]
    recordings, resources, bodies = _archive(tmp_path, [("senate:sample", "m3u8", root, children)])
    hits, outcomes = _read(recordings, resources, bodies)
    assert not hits
    assert outcomes["unretained_resources"] == 1
    assert outcomes["verified_resources"] == 3
    bodies[sha256(right).hexdigest()] = gzip.compress(b"different body")
    hits, outcomes = _read(recordings, resources, bodies)
    assert not hits
    assert outcomes["unreadable_resource_bodies"] == 2


def test_window_context_cannot_repeat_a_citation(tmp_path, monkeypatch):
    monkeypatch.setattr(caption_citations, "WINDOW_CHARS", 34)
    monkeypatch.setattr(caption_citations, "CONTEXT_CHARS", 23)
    data = _vtt(
        ("00:01.000", "00:02.000", "the following reference is 5 U.S.C. 552"),
        ("00:02.000", "00:03.000", "and here is more material"),
    )
    hits, outcomes = _read(*_archive(tmp_path, [("youtube:abcdefghijk", "vtt", data, [])]))
    assert outcomes["text_windows"] == 2
    assert [match[0] for match in hits] == ["usc_section:5-552"]


def test_act_comma_requires_apposition_in_speech(tmp_path):
    data = _vtt(
        ("00:01.000", "00:02.000", "In the wake of SECTION 230, THE TAKE IT DOWN ACT AS A COMMENDABLE EFFORT."),
        ("00:08.000", "00:11.000", "They cited Sec. 13(a)(15), Fair Labor Standards Act, for the exemption."),
    )
    recordings, resources, bodies = _archive(tmp_path, [("youtube:abcdefghijk", "vtt", data, [])])
    fields = list(caption_citations.iter_fields(recordings, resources, lambda sha, _: bodies[sha], outcomes=Counter()))
    heard = {}
    for field in fields:
        proof = extract_document_citation_evidence({"body": field.text}, kinds=("act_relative",),
            act_names={"take it down act", "fair labor standards act"}, act_names_digest="test-act-names")
        for hit in proof.occurrences:
            ref = hit["cited_reference"]
            heard[ref] = field.bind(hit["span_start"], hit["span_end"], ref)
    assert heard["act_relative:take it down act:230"] is None
    assert heard["act_relative:fair labor standards act:13"]["cue_spans"][0]["cue_index"] == 1


def test_completed_rolling_tail_does_not_duplicate_a_bill_or_merge_a_later_mention(tmp_path):
    data = _vtt(
        ("00:01.000", "00:02.000", "After our reform efforts. S."),
        ("00:02.000", "00:03.000", "After our reform efforts. S. 3014"),
        ("00:03.000", "00:04.000", "After our reform efforts. S. 3014 is also part o"),
        ("00:04.000", "00:05.000", "After our reform efforts. S. 3014 is also part of"),
        ("00:05.000", "00:06.000", "S. 3014 is also part of the Insulin Act."),
        ("00:06.500", "00:08.000", "Next on the agenda, S. 3014 has another sponsor."),
    )
    recordings, resources, bodies = _archive(tmp_path, [("youtube:abcdefghijk", "vtt", data, [])])
    fields = list(caption_citations.iter_fields(recordings, resources, lambda sha, _: bodies[sha], outcomes=Counter()))
    hits = []
    for field in fields:
        parsed = extract_document_citation_evidence(
            {"body": field.text}, kinds=("bill_number",), document_congress=119, allow_document_fallback=True,
        )
        for match in parsed.occurrences:
            if source := field.bind(match["span_start"], match["span_end"], match["cited_reference"]):
                hits.append((match["cited_reference"], source))
    assert len(hits) == 2
    assert [selector for selector, _ in hits] == ["bill_number:119-s-3014"] * 2
    assert [[span["cue_index"] for span in source["cue_spans"]] for _, source in hits] == [[0, 1], [5]]


def test_rolling_speaker_label_does_not_replay_old_line_or_fold_a_new_turn(tmp_path):
    data = _vtt(
        ("00:01.000", "00:02.000", "We begin consideration of S. 3014."),
        ("00:02.000", "00:03.000", "We begin consideration of S. 3014.\n>>"),
        ("00:03.000", "00:04.000", "We begin consideration of S. 3014.\n>> MR."),
        ("00:04.000", "00:05.000", "consideration of S. 3014.\n>> MR. CHAIRMAN"),
        ("00:05.000", "00:06.000", "consideration of S. 3014.\n>> MR. CHAIRMAN acknowledged"),
        ("00:06.000", "00:07.000", ">> MR. CHAIRMAN acknowledged the request."),
        ("00:07.000", "00:08.000", ">> CHAIR CASSIDY: S. 3014 needs a vote today."),
    )
    rec, res, bodies = _archive(tmp_path, [("youtube:abcdefghijk", "vtt", data, [])])
    fields = list(caption_citations.iter_fields(rec, res, lambda sha, _: bodies[sha], outcomes=Counter()))
    mention_cues = []
    for field in fields:
        parsed = extract_document_citation_evidence(
            {"body": field.text}, kinds=("bill_number",), document_congress=119, allow_document_fallback=True,
        )
        for match in parsed.occurrences:
            if origin := field.bind(match["span_start"], match["span_end"], match["cited_reference"]):
                mention_cues.append(origin["cue_spans"][0]["cue_index"])
    assert mention_cues == [0, 6]


def test_spoken_senate_numbers_need_local_measure_evidence(tmp_path):
    lines = [
        ("IT'S 90 DEGREES OUT.", "S 90", False),
        ("PRESIDENT BIDEN'S 2020 CAMPAIGN", "S 2020", False),
        ("ADMINISTRATION’S 2025 DESIGNATION", "S 2025", False),
        ("SECURED DEALS WITH THEM S 13 TO REDUCE HOMICIDES", "S 13", False),
        ("A GANG LEADER FROM M S 13 TO AVOID EXTRADITION", "S 13", False),
        ("VOTING ON S 1884, THE HOLOCAUST EXPROPRIATION ART RECOVERY ACT.", "S 1884", True),
        ("WE SHALL PROCEED TO CONSIDERATION OF S 2292.", "S 2292", True),
        ("WE WILL ALSO VOTE ON S.1829.", "S.1829", True),
    ]
    for position, (text, quote, accepted) in enumerate(lines):
        directory = tmp_path / str(position)
        directory.mkdir()
        recordings, resources, bodies = _archive(directory, [
            ("senate:example", "vtt", _vtt(("00:01.000", "00:02.000", text)), []),
        ])
        field, = caption_citations.iter_fields(recordings, resources, lambda key, _: bodies[key], outcomes=Counter())
        start = text.index(quote)
        bound = field.bind(start, start + len(quote), "bill_number:119-s-1")
        assert bool(bound) is accepted


def test_publisher_agenda_can_corroborate_a_plain_spoken_bill(tmp_path):
    recording, resources, bodies = _archive(tmp_path, [
        ("senate:example", "vtt", _vtt(("00:01.000", "00:02.000", "Communities. S 236 and HR 681")), []),
    ])
    field, = caption_citations.iter_fields(recording, resources, lambda key, _: bodies[key], outcomes=Counter())
    a = field.text.index("S 236")
    selector = "bill_number:119-s-236"
    assert field.bind(a, a + 5, selector) is None
    assert field.bind(a, a + 5, selector, agenda_bills={selector})["cue_spans"][0]["text_start"] == a


def test_rolling_punctuation_keeps_the_first_complete_number_and_later_comma(tmp_path):
    source = _vtt(
        ("00:01.000", "00:02.000", "Today we will consider S."),
        ("00:02.000", "00:03.000", "Today we will consider S. 4753"),
        ("00:03.000", "00:04.000", "Today we will consider S. 4753, the"),
    )
    rec, resources, bodies = _archive(tmp_path, [("senate:example", "vtt", source, [])])
    field, = caption_citations.iter_fields(rec, resources, lambda key, _: bodies[key], outcomes=Counter())
    start = field.text.index("S.")
    spans = field.bind(start, start + len("S. 4753,"), "bill_number:118-s-4753")["cue_spans"]
    assert [(s["cue_index"], s["text_start"], s["text_end"]) for s in spans] == [(0, 23, 25), (1, 26, 30), (2, 30, 31)]


def test_spoken_partial_bill_number_does_not_create_a_second_measure(tmp_path):
    data = _vtt(
        ("00:01.000", "00:02.000", "I MOVED TO CALL UP S8"),
        ("00:02.000", "00:03.000", "I MOVED TO CALL UP S875."),
    )
    rec, resources, bodies = _archive(tmp_path, [("senate:example", "vtt", data, [])])
    field, = caption_citations.iter_fields(rec, resources, lambda key, _: bodies[key], outcomes=Counter())
    assert field.text == "I MOVED TO CALL UP S875."
    a = field.text.index("S875")
    assert field.bind(a, a + 4, "bill_number:119-s-875")["cue_spans"][0]["cue_index"] == 1


def test_supported_compact_bill_needs_the_same_selected_agenda_and_full_number(tmp_path):
    from spicy_docs_citations.bill_context import BillTitleIndex
    source = _vtt(
        ("00:01.000", "00:02.000", "Because of that unique character, I will support S"),
        ("00:02.000", "00:03.000", "Because of that unique character, I will support S2767"),
    )
    rec, resources, bodies = _archive(tmp_path, [("senate:example", "vtt", source, [])])
    field, = caption_citations.iter_fields(rec, resources, lambda key, _: bodies[key], outcomes=Counter())
    assert field.text == "Because of that unique character, I will support S2767"
    agenda = {"bill_number:119-s-2767"}
    start = field.text.index("S2767")
    proofs = field.compact_agenda_proofs(119, agenda)
    assert proofs == {(start, start+5): "119-s-2767"}
    hit, = BillTitleIndex.from_rows(()).occurrences(field.text, corroborated_ids=proofs)
    origin = field.bind(hit['span_start'], hit['span_end'], hit['cited_reference'], agenda_bills=agenda)
    assert origin['cue_spans'][0]['cue_index'] == 1
    assert not field.compact_agenda_proofs(118, agenda)
    assert not field.compact_agenda_proofs(119, {"bill_number:119-s-276"})


def test_native_cue_pieces_exclude_an_intervening_link_destination(tmp_path):
    text = "See [29 U.S.C. § 1002](https://example.org/law)(2)(A)"
    source = _vtt(("00:01.000", "00:03.000", text))
    rec, resources, bodies = _archive(tmp_path, [("senate:example", "vtt", source, [])])
    field, = caption_citations.iter_fields(rec, resources, lambda key, _: bodies[key], outcomes=Counter())
    segments = [{"start": field.text.index(part), "end": field.text.index(part) + len(part)}
                for part in ("29 U.S.C. § 1002", "(2)(A)")]
    evidence = field.bind(segments[0]["start"], segments[-1]["end"], "usc_section:29-1002", source_segments=segments)
    assert [text[v["text_start"]:v["text_end"]] for v in evidence["cue_spans"]] == ["29 U.S.C. § 1002", "(2)(A)"]


def test_split_agenda_number_preserves_cue_and_rejects_intermediate_or_possessive_links(tmp_path):
    text = "Vote on S3 62. NEW YORK'S. 500 71 HOMICIDES. S. 30 135, THE COLD WEATHER DIESEL RELIABILITY ACT."
    source = _vtt(("00:01.000", "00:02.000", text))
    rec, resources, bodies = _archive(tmp_path, [("senate:example", "vtt", source, [])])
    item, = caption_citations.iter_fields(rec, resources, lambda key, _: bodies[key], outcomes=Counter())
    agenda = {"bill_number:119-s-362"}
    hit, = item.agenda_split_occurrences(agenda)
    assert hit["matched_text"] == "S3 62"
    assert item.bind(hit["span_start"], hit["span_end"], hit["cited_reference"], agenda_bills=agenda)["cue_spans"]
    assert not item.agenda_split_occurrences({"bill_number:119-s-3"})
    for label, target in [("S3", "3"), ("S. 500", "500"), ("S. 30", "30")]:
        start = text.index(label)
        assert item.bind(start, start + len(label), "bill_number:119-s-" + target, agenda_bills=agenda) is None


def test_spoken_title_requires_the_complete_code_name():
    positive = "SECTION 192 OF TITLE TWO OF THE U.S. CODE"
    hit, = caption_citations.spoken_code_occurrences("See " + positive + ".")
    assert (hit["cited_reference"], hit["matched_text"]) == ("usc_section:2-192", positive)
    assert not caption_citations.spoken_code_occurrences("section 192 of title two of the local code")


def test_spoken_floor_actions_bind_only_to_matching_numbered_agenda(tmp_path):
    from spicy_docs_citations.bill_context import BillTitleIndex
    text = ("AMENDMENT FIVE TO S 3071. LET'S MOVE TO S 2415. DO ANY MEMBERS WISH TO SPEAK ON S 2415? "
            "WE MOVED TO S 2010. THE FUND'S 3071 EMPLOYEES.")
    source = _vtt(("00:01.000", "00:05.000", text))
    rec, resources, bodies = _archive(tmp_path, [("senate:example", "vtt", source, [])])
    field, = caption_citations.iter_fields(rec, resources, lambda key, _: bodies[key], outcomes=Counter())
    agenda = {"bill_number:118-s-3071", "bill_number:118-s-2415"}
    proofs = field.compact_agenda_proofs(118, agenda)
    hits = BillTitleIndex.from_rows(()).occurrences(field.text, corroborated_ids=proofs)
    assert [h["matched_text"] for h in hits] == ["S 3071", "S 2415", "S 2415"]
    assert not field.compact_agenda_proofs(118, {"bill_number:119-s-3071"})
    assert not field.compact_agenda_proofs(118, set())
    assert all(field.bind(h["span_start"], h["span_end"], h["cited_reference"], agenda_bills=agenda) for h in hits)


def test_abbreviated_sections_need_printed_relation_date_topic_and_unique_code_home():
    from datetime import date
    from viewer_publication.caption_citations import abbreviated_section_occurrences

    coordinate = {"702": "usc_section:50-1881a", "31": "usc_section:15-78ee", "1013": "usc_section:12-5493"}

    class Index:
        def resolve_act_section(self, canonical, section, *, as_of):
            return coordinate.get(section)

    kinds = {"act_relative", "usc_section"}
    day = date(2025, 6, 3)
    for literal, native, section in (
        ("SECTION 31 OF THE EXCHANGE ACT", "SEC transaction fees under {}.", "31"),
        ("Section 1013 of Dodd-Frank", "{}, which requires the CFPB to maintain a hotline.", "1013"),
        ("SECTION 702 OF FISA", "{} involves the intelligence community.", "702"),
        ("FISA section 702", "FBI testimony on the misuse of {}.", "702"),
    ):
        s = native.format(literal)
        hit, = abbreviated_section_occurrences(s, day, Index(), kinds)
        assert s[hit["span_start"]:hit["span_end"]] == hit["matched_text"] == literal
        assert hit["cited_reference_aliases"] == [coordinate[section]]
        assert abbreviated_section_occurrences(s, day, Index(), {"usc_section"})[0]["cited_reference"] == coordinate[section]
        assert not abbreviated_section_occurrences(literal, day, Index(), kinds)
        assert not abbreviated_section_occurrences(s, day, Index(), {"public_law"})
    for s, when in (("FBI raised section 702 and FISA.", day),
                    ("FBI raised section 702 of FISA.", date(2001, 1, 1)),
                    ("SEC transaction fees under section 31 of a state Exchange Act.", day),
                    ("FBI raised section 702 of FISA Amendments.", day),
                    ("CFPB raised section 9 of Dodd-Frank.", day)):
        assert not abbreviated_section_occurrences(s, when, Index(), kinds)


def test_regulator_and_statute_context_resolve_only_attached_native_name():
    from datetime import date
    from viewer_publication.caption_citations import contextual_name_occurrences

    class Index:
        def confirmed_law_enactment(self, law, *, as_of):
            return law == "115-97" and as_of >= "2017-12-22"

        def occurrences(self, name, *, as_of):
            keys = {"FDA Food Safety Modernization Act": "public_law:111-public-353",
                    "Clean Air Act": "statutes_at_large:69-322"}
            return [{"cited_reference": keys[name], "matched_text": name}]

    day, index, kinds = date(2025, 4, 30), Index(), {"public_law", "statutes_at_large"}
    food = "FDA food safety labs need resources to meet the Food Safety Modernization Act requirement."
    air = "The EPA plans to overturn California’s Clean Air Act waivers."
    tax = "Expiration of the Tax Cuts and Jobs Act allows Congress to reform section 199A, the pass-through tax deduction."
    cases = [(food, "Food Safety Modernization Act", "public_law:111-public-353"),
             (air, "Clean Air Act", "statutes_at_large:69-322"), (tax, "Tax Cuts and Jobs Act", "public_law:115-public-97")]
    for source, name, key in cases:
        hit, = contextual_name_occurrences(source, day, index, kinds)
        assert (source[hit["span_start"]:hit["span_end"]], hit["cited_reference"]) == (name, key)
        assert not contextual_name_occurrences(source, day, index, {"usc_section"})
    for s in (food.replace("FDA", "State"), food.replace("the Food", "the New York Food"),
              air.replace("EPA", "State Board"), air.replace("waivers", "grant"),
              tax.replace("199A", "101"), tax.replace("pass-through tax", "state tax")):
        assert not contextual_name_occurrences(s, day, index, kinds)
    assert not contextual_name_occurrences(tax, date(2017, 2, 17), index, kinds)


def test_split_spoken_code_requires_intact_local_restatement():
    literal = '18 USC SECTION 21'
    entry = dict(cited_reference='usc_section:18-21', matched_text=literal, span_start=0, span_end=len(literal))
    suffix = ' 01, THE ANTIRIOT ACT. Will you enforce section 2101?'
    corrected = caption_citations.complete_spoken_section(literal + suffix, entry)
    assert corrected['matched_text'] == '18 USC SECTION 21 01'
    assert corrected['span_end'] == len(corrected['matched_text'])
    assert corrected['literal_cited_reference'] == 'usc_section:18-21'
    assert corrected['cited_reference'] == 'usc_section:18-2101'
    for altered in (suffix.replace('2101', '2102'), suffix.replace('2101?', '2101 of another title?'),
                    suffix.replace('ANTIRIOT ACT', 'following year'), suffix + ' Enforce section 2202.'):
        assert caption_citations.complete_spoken_section(literal + altered, entry) == entry


def test_reviewed_caption_requires_unchanged_native_bytes_and_printed_coordinate():
    for (literal, quote), (digest, expected) in caption_citations._REVIEWED_CODE_CUES.items():
        entry = dict(cited_reference=literal, matched_text=quote)
        binding = {'cue_spans': [{'resource_sha256': digest}]}
        result = caption_citations.reviewed_code_cue(entry, binding)
        assert result['cited_reference'] == expected
        assert result['literal_cited_reference'] == literal
        assert result['matched_text'] == quote
        assert caption_citations.reviewed_code_cue(dict(entry, matched_text=quote+'!'), binding)['cited_reference'] == literal
        for digests in ([], ['x'], [digest, 'x']):
            assert caption_citations.reviewed_code_cue(entry, {'cue_spans': [{'resource_sha256': d} for d in digests]}) == entry

"""Offline unit & contract tests for closed-roster GPO HTML and dual-format Senate VTT canaries."""

from __future__ import annotations

from datetime import date
import json

from viewer_publication.closed_roster_canaries import (
    CommitteeRosterRow,
    HearingWitnessRow,
    MemberCatalog,
    MemberRecord,
    MemberTerm,
    VttCue,
    analyze_gpo_transcript,
    analyze_senate_vtt_video,
    congress_from_date,
    deduplicate_cea608_rollup_cues,
    deduplicate_vtt_segments,
    detect_vtt_format,
    extract_gpo_hearing_metadata,
    is_gpo_multispeaker_transcript,
    recase_allcaps_preserving_offsets,
    sample_gpo_speaker_audit,
    sample_vtt_mention_audit,
    sha256_text,
    verify_zero_word_loss,
)


def _sample_house_catalog() -> MemberCatalog:
    return MemberCatalog(
        [
            MemberRecord(
                "F000116",
                "Bob Filner",
                (MemberTerm("house", "CA", date(2009, 1, 6), date(2011, 1, 3), "Democrat", 51),),
            ),
            MemberRecord(
                "M001167",
                "Harry Mitchell",
                (MemberTerm("house", "AZ", date(2009, 1, 6), date(2011, 1, 3), "Democrat", 5),),
            ),
            MemberRecord(
                "H001037",
                "Stephanie Herseth Sandlin",
                (
                    MemberTerm("house", "SD", date(2007, 1, 4), date(2009, 1, 3), "Democrat", 0),
                    MemberTerm("house", "SD", date(2009, 1, 6), date(2011, 1, 3), "Democrat", 0),
                ),
            ),
            MemberRecord(
                "B000911",
                "Corrine Brown",
                (MemberTerm("house", "FL", date(2009, 1, 6), date(2011, 1, 3), "Democrat", 3),),
            ),
            MemberRecord(
                "B001235",
                "Henry Brown",
                (MemberTerm("house", "SC", date(2009, 1, 6), date(2011, 1, 3), "Republican", 1),),
            ),
            MemberRecord(
                "S000822",
                "Clifford Stearns",
                (MemberTerm("house", "FL", date(2009, 1, 6), date(2011, 1, 3), "Republican", 6),),
            ),
            MemberRecord(
                "B001247",
                "Virginia Brown-Waite",
                (MemberTerm("house", "FL", date(2009, 1, 6), date(2011, 1, 3), "Republican", 5),),
            ),
            MemberRecord(
                "M001144",
                "Jeff Miller",
                (MemberTerm("house", "FL", date(2009, 1, 6), date(2011, 1, 3), "Republican", 1),),
            ),
            MemberRecord(
                "M001154",
                "Brad Miller",
                (MemberTerm("house", "NC", date(2009, 1, 6), date(2011, 1, 3), "Democrat", 13),),
            ),
            MemberRecord(
                "R000582",
                "David Roe",
                (MemberTerm("house", "TN", date(2009, 1, 6), date(2011, 1, 3), "Republican", 1),),
            ),
            MemberRecord(
                "H001039",
                "John Hall",
                (MemberTerm("house", "NY", date(2009, 1, 6), date(2011, 1, 3), "Democrat", 19),),
            ),
        ]
    )


def _sample_senate_catalog() -> MemberCatalog:
    return MemberCatalog(
        [
            MemberRecord(
                "G000359",
                "Lindsey Graham",
                (MemberTerm("senate", "SC", date(2021, 1, 3), date(2026, 7, 11), "Republican"),),
            ),
            MemberRecord(
                "G000608",
                "Darline Graham Nordone",
                (MemberTerm("senate", "SC", date(2026, 7, 14), date(2027, 1, 3), "Republican"),),
            ),
            MemberRecord(
                "J000293",
                "Ron Johnson",
                (MemberTerm("senate", "WI", date(2023, 1, 3), date(2029, 1, 3), "Republican"),),
            ),
            MemberRecord(
                "W000802",
                "Sheldon Whitehouse",
                (MemberTerm("senate", "RI", date(2025, 1, 3), date(2031, 1, 3), "Democrat"),),
            ),
            MemberRecord(
                "G000386",
                "Charles Grassley",
                (MemberTerm("senate", "IA", date(2023, 1, 3), date(2029, 1, 3), "Republican"),),
            ),
            MemberRecord(
                "D000563",
                "Richard Durbin",
                (MemberTerm("senate", "IL", date(2021, 1, 3), date(2027, 1, 3), "Democrat"),),
            ),
            MemberRecord(
                "C001035",
                "Susan Collins",
                (MemberTerm("senate", "ME", date(2021, 1, 3), date(2027, 1, 3), "Republican"),),
            ),
            MemberRecord(
                "M000934",
                "Jerry Moran",
                (MemberTerm("senate", "KS", date(2023, 1, 3), date(2029, 1, 3), "Republican"),),
            ),
            MemberRecord(
                "S001217",
                "Rick Scott",
                (MemberTerm("senate", "FL", date(2025, 1, 3), date(2031, 1, 3), "Republican"),),
            ),
            MemberRecord(
                "S001184",
                "Tim Scott",
                (MemberTerm("senate", "SC", date(2023, 1, 3), date(2029, 1, 3), "Republican"),),
            ),
        ]
    )


_SAMPLE_GPO_TRANSCRIPT = """Printer-Friendly Version
ACQUISITION DEFICIENCIES AT THE U.S. DEPARTMENT OF VETERANS AFFAIRS
HEARING
BEFORE THE
SUBCOMMITTEE ON OVERSIGHT AND INVESTIGATIONS
OF THE
COMMITTEE ON VETERANS' AFFAIRS
U.S. HOUSE OF REPRESENTATIVES
ONE HUNDRED ELEVENTH CONGRESS
FIRST SESSION
DECEMBER 16, 2009
SERIAL No. 111-54
U.S. GOVERNMENT PRINTING OFFICE
COMMITTEE ON VETERANS' AFFAIRS
BOB FILNER, California, Chairman
CORRINE BROWN, Florida
STEPHANIE HERSETH SANDLIN, South Dakota
HARRY E. MITCHELL, Arizona
JOHN J. HALL, New York
CLIFF STEARNS, Florida
HENRY E. BROWN, JR., South Carolina
JEFF MILLER, Florida
GINNY BROWN-WAITE, Florida
DAVID P. ROE, Tennessee
SUBCOMMITTEE ON OVERSIGHT AND INVESTIGATIONS
HARRY E. MITCHELL, Arizona, Chairman
JOHN J. HALL, New York
DAVID P. ROE, Tennessee, Ranking
CLIFF STEARNS, Florida
C O N T E N T S
December 16, 2009
WITNESSES
Miller, Hon. Brad, a Representative in Congress from the State of North Carolina
U.S. Department of Veterans Affairs:
Hon. Eric K. Shinseki, Secretary
Prepared statement of Secretary Shinseki
Glenn D. Haggstrom, Executive Director, Office of Acquisition
Prepared statement of Mr. Haggstrom
The Subcommittee met, pursuant to notice, at 10:05 a.m., Hon. Harry E. Mitchell [Chairman of the Subcommittee] presiding.
The CHAIRMAN. Welcome to today's hearing. I thank Representative Stearns and Representative Herseth Sandlin for joining us.
Mr. MITCHELL. We will hear first from Secretary Shinseki and Mr. Haggstrom.
Secretary SHINSEKI. Thank you, Mr. Chairman, and thank you to Congressman Roe.
Mr. HAGGSTROM. I agree with Chairman Mitchell and Secretary Shinseki.
Mr. BROWN. May I ask a quick question?
Mr. BROWN OF SOUTH CAROLINA. To clarify for the record, Mr. Chairman, I yield back.
Mr. MILLER. Thank you for the invitation to testify before the subcommittee.
Mr. BRAD MILLER. For the record, Representative Brad Miller of North Carolina submits these figures.
Ms. HERSETH SANDLIN. Thank you, Mr. Chairman.
Mr. UNKNOWN. This out-of-roster speaker should abstain as NIL.
"""


def test_gpo_metadata_extractor_handles_header_dates_spacing_and_committee_fallback():
    meta = extract_gpo_hearing_metadata(
        _SAMPLE_GPO_TRANSCRIPT,
        document_date=None,
        congress=None,
        committee_keys=(),
        page_metadata=[{"field": "declared_url", "context_url": "http://veterans.house.gov/hearing-transcript/x"}],
    )
    assert meta.hearing_date == date(2009, 12, 16)
    assert meta.date_basis == "gpo_header_date"
    assert meta.congress == 111
    assert meta.congress_basis == "gpo_header_congress"
    assert meta.committee_key == "hsvr00"
    assert meta.committee_basis == "page_metadata.context_url"
    assert meta.is_subcommittee_hearing is True
    assert meta.serial_no == "111-54"
    assert meta.presiding_name == "Harry E. Mitchell"

    # Space-before-comma typo ("MAY 11 , 2011") and header-only committee fallback.
    typo_text = (
        "HEARING\nBEFORE THE\nCOMMITTEE ON VETERANS' AFFAIRS\n"
        "U.S. HOUSE OF REPRESENTATIVES\nONE HUNDRED TWELFTH CONGRESS\n"
        "MAY 11 , 2011\nSERIAL No. 112-12\nU.S. GOVERNMENT PRINTING OFFICE\n"
    )
    meta2 = extract_gpo_hearing_metadata(typo_text, committee_keys=(), page_metadata=[])
    assert meta2.hearing_date == date(2011, 5, 11)
    assert meta2.congress == 112
    assert meta2.committee_key == "hsvr00"
    assert meta2.committee_basis == "gpo_header_committee"

    assert congress_from_date(date(2025, 1, 2)) == 118
    assert congress_from_date(date(2025, 1, 3)) == 119
    assert is_gpo_multispeaker_transcript(_SAMPLE_GPO_TRANSCRIPT) is True
    assert is_gpo_multispeaker_transcript("Prepared statement of John Doe on veterans affairs.") is False


def test_gpo_canary_same_surname_abstention_chair_coref_and_prose_separation():
    catalog = _sample_house_catalog()
    res = analyze_gpo_transcript(
        _SAMPLE_GPO_TRANSCRIPT,
        link_key="d5c32e69dc22",
        title="Acquisition Deficiencies",
        committee_keys=["hsvr00"],
        catalog=catalog,
    )

    assert res.source_digest == sha256_text(_SAMPLE_GPO_TRANSCRIPT)
    assert res.chair_ids == ("M001167",)  # Subcommittee Chair Harry Mitchell, NOT full committee Chair Bob Filner!
    assert "brown" in res.same_surname_groups
    assert set(res.same_surname_groups["brown"]) == {"B000911", "B001235"}
    assert "miller" in res.same_surname_groups
    assert set(res.same_surname_groups["miller"]) == {"M001144", "M001154"}

    by_quote = {t.matched_text: t for t in res.speaker_turns}
    # Chair coreference resolves to Subcommittee Chair Harry Mitchell (M001167).
    assert by_quote["The CHAIRMAN."].status == "MATCHED"
    assert by_quote["The CHAIRMAN."].speaker_person_id == "M001167"
    assert by_quote["The CHAIRMAN."].rule == "roster_chair_coref"

    # Standard member & compound surname turns.
    assert by_quote["Mr. MITCHELL."].speaker_person_id == "M001167"
    assert by_quote["Ms. HERSETH SANDLIN."].speaker_person_id == "H001037"

    # Witness turns resolve cleanly with extracted civic role ("sec" for Secretary Shinseki).
    assert by_quote["Secretary SHINSEKI."].status == "MATCHED"
    assert (by_quote["Secretary SHINSEKI."].speaker_person_id or "").startswith("witness:")
    assert by_quote["Mr. HAGGSTROM."].status == "MATCHED"
    assert (by_quote["Mr. HAGGSTROM."].speaker_person_id or "").startswith("witness:")

    # Same-surname committee panel ("Corrine Brown" + "Henry Brown") MUST abstain on bare "Mr. BROWN."
    # while resolving state-qualified "Mr. BROWN OF SOUTH CAROLINA." cleanly to B001235.
    assert by_quote["Mr. BROWN."].status == "AMBIGUOUS"
    assert by_quote["Mr. BROWN."].speaker_person_id is None
    assert set(by_quote["Mr. BROWN."].candidates) == {"B000911", "B001235"}
    assert by_quote["Mr. BROWN OF SOUTH CAROLINA."].status == "MATCHED"
    assert by_quote["Mr. BROWN OF SOUTH CAROLINA."].speaker_person_id == "B001235"

    # Same-surname committee member (Jeff Miller) + visiting testifying Member (Brad Miller):
    # bare "Mr. MILLER." MUST abstain as AMBIGUOUS, while "Mr. BRAD MILLER." resolves to M001154.
    assert by_quote["Mr. MILLER."].status == "AMBIGUOUS"
    assert by_quote["Mr. MILLER."].speaker_person_id is None
    assert set(by_quote["Mr. MILLER."].candidates) == {"M001144", "M001154"}
    assert by_quote["Mr. BRAD MILLER."].status == "MATCHED"
    assert by_quote["Mr. BRAD MILLER."].speaker_person_id == "M001154"

    # Out-of-roster speaker MUST abstain as NIL.
    assert by_quote["Mr. UNKNOWN."].status == "NIL"
    assert by_quote["Mr. UNKNOWN."].speaker_person_id is None

    # Strict separation of speaker attribution from prose mentions + source_digest SHA-256 parity!
    occurrences = json.loads(res.prose.person_occurrences)
    speaker_spans = [(t.span_start, t.span_end) for t in res.speaker_turns]
    assert res.prose.source_digest == res.source_digest
    assert set(res.prose.mentioned_person) == {o["person_id"] for o in occurrences}
    assert "S000822" in res.prose.mentioned_person  # Cliff Stearns grounded via nickname fallback!
    assert "R000582" in res.prose.mentioned_person  # Congressman Roe in prose
    assert "M001154" in res.prose.mentioned_person  # Representative Brad Miller in prose
    for occ in occurrences:
        assert occ["source_digest"] == res.source_digest
        assert _SAMPLE_GPO_TRANSCRIPT[occ["span_start"] : occ["span_end"]] == occ["matched_text"]
        assert not any(occ["span_start"] < se and occ["span_end"] > ss for ss, se in speaker_spans)

    # Deterministic blind audit sampling.
    audit_a = sample_gpo_speaker_audit([res], {res.link_key: _SAMPLE_GPO_TRANSCRIPT}, sample_size=5, seed=42)
    audit_b = sample_gpo_speaker_audit([res], {res.link_key: _SAMPLE_GPO_TRANSCRIPT}, sample_size=5, seed=42)
    assert audit_a == audit_b
    assert len(audit_a) == 5
    assert all(row["status"] == "MATCHED" and row["speaker_person_id"] for row in audit_a)


def test_gpo_joint_hearing_without_presiding_abstains_on_bare_chairman():
    catalog = _sample_house_catalog()
    joint_text = """HEARING
BEFORE THE
SUBCOMMITTEE ON OVERSIGHT AND INVESTIGATIONS
AND THE
SUBCOMMITTEE ON DISABILITY ASSISTANCE
OF THE
COMMITTEE ON VETERANS' AFFAIRS
U.S. HOUSE OF REPRESENTATIVES
ONE HUNDRED ELEVENTH CONGRESS
MARCH 3, 2009
SERIAL No. 111-10
U.S. GOVERNMENT PRINTING OFFICE
COMMITTEE ON VETERANS' AFFAIRS
BOB FILNER, California, Chairman
HARRY E. MITCHELL, Arizona
JOHN J. HALL, New York
SUBCOMMITTEE ON OVERSIGHT AND INVESTIGATIONS
HARRY E. MITCHELL, Arizona, Chairman
SUBCOMMITTEE ON DISABILITY ASSISTANCE
JOHN J. HALL, New York, Chairman
C O N T E N T S
The Subcommittees met at 10:00 a.m.
The CHAIRMAN. The joint hearing will come to order.
Mr. MITCHELL. Thank you.
Mr. HALL. Thank you.
"""
    res = analyze_gpo_transcript(joint_text, link_key="joint01", committee_keys=["hsvr00"], catalog=catalog)
    assert res.metadata.is_joint_hearing is True
    assert res.chair_ids == ()
    by_quote = {t.matched_text: t for t in res.speaker_turns}
    assert by_quote["The CHAIRMAN."].status == "NIL"
    assert by_quote["The CHAIRMAN."].speaker_person_id is None
    assert by_quote["Mr. MITCHELL."].speaker_person_id == "M001167"
    assert by_quote["Mr. HALL."].speaker_person_id == "H001039"


def test_vtt_pop_on_boundary_dedup_and_segment_sorting():
    seg2 = (
        "WEBVTT\n\n"
        "00:00:08.341 --> 00:00:10.727 align:center\nGood morning everybody.\n\n"
        "00:00:10.727 --> 00:00:13.313 align:center\nI welcome all of you\n"
    )
    seg3 = (
        "WEBVTT\n\n"
        "00:00:10.727 --> 00:00:13.313 align:center\nI welcome all of you\n\n"
        "00:00:13.313 --> 00:00:17.367 align:center\nto this hearing for Miss Bondi.\n"
    )
    # Pass out-of-order ordinals to verify deterministic ordinal sorting!
    dedup = deduplicate_vtt_segments(
        [(3, seg3), (2, seg2)],
        source_url="https://www-senate-gov-msl3archive.akamaized.net/judiciary/judiciary011525_1/text/2.vtt",
    )
    assert dedup.format_kind == "pop_on"
    assert dedup.dropped_cue_count == 1
    assert dedup.emitted_cue_count == 3
    assert dedup.text == "Good morning everybody. I welcome all of you to this hearing for Miss Bondi."
    assert dedup.source_digest == sha256_text(dedup.text)
    assert all(dedup.text[t.char_start : t.char_end] == t.text for t in dedup.tokens)


def test_vtt_cea608_rollup_dedup_achieves_high_compression_with_zero_word_loss():
    # Realistic 3-line ALL-CAPS CEA-608 incremental roll-up stream including:
    # - 1-word-per-cue increments across a 16-word rolling window
    # - partial typing completion ("EFFORT T" -> "EFFORT TO")
    # - HLS segment boundary duplicate partial frame ("BIL" / "BIL" -> "BILLS")
    # - transient scroll-back flicker cue
    sentence = (
        "CHAIR GRAHAM: THANK YOU SENATOR WHITEHOUSE FOR OFFERING THIS IMPORTANT "
        "AMENDMENT TO REPEAL THE EFFORT TO CUT CRITICAL BILLS FOR AMERICAN FAMILIES TODAY."
    ).split()

    cues: list[VttCue] = []
    window: list[str] = []
    ts_ms = 1000
    for idx, word in enumerate(sentence):
        ordinal = 1 if idx < 17 else 2
        # Inject realistic mid-word typing frames on "TO" and "BILLS"
        if word == "TO":
            partial_win = [*window, "T"][-15:]
            cues.append(VttCue(ordinal, f"00:00:{ts_ms // 1000:02d}.{ts_ms % 1000:03d}", f"00:00:{(ts_ms + 100) // 1000:02d}.{(ts_ms + 100) % 1000:03d}", " ".join(partial_win)))
            ts_ms += 100
        elif word == "BILLS":
            partial_win = [*window, "BIL"][-15:]
            # Duplicate partial-typing frame across HLS segment boundary (end of seg 1, start of seg 2)
            for seg_ord in (1, 2):
                cues.append(VttCue(seg_ord, f"00:00:{ts_ms // 1000:02d}.{ts_ms % 1000:03d}", f"00:00:{(ts_ms + 100) // 1000:02d}.{(ts_ms + 100) % 1000:03d}", " ".join(partial_win)))
                ts_ms += 100
        window.append(word)
        frame = window[-15:]
        cues.append(
            VttCue(
                ordinal,
                f"00:00:{ts_ms // 1000:02d}.{ts_ms % 1000:03d}",
                f"00:00:{(ts_ms + 200) // 1000:02d}.{(ts_ms + 200) % 1000:03d}",
                " ".join(frame),
            )
        )
        ts_ms += 200
        # Inject transient scroll-back flicker frame
        if idx == 12:
            cues.append(VttCue(ordinal, f"00:00:{ts_ms // 1000:02d}.{ts_ms % 1000:03d}", f"00:00:{(ts_ms + 50) // 1000:02d}.{(ts_ms + 50) % 1000:03d}", " ".join(frame[:-2])))
            ts_ms += 50

    assert detect_vtt_format(cues) == "cea608_rollup"
    dedup = deduplicate_cea608_rollup_cues(cues)
    assert dedup.format_kind == "cea608_rollup"
    assert dedup.token_reduction_pct >= 85.0
    assert dedup.text == " ".join(sentence)
    zero_loss, missing = verify_zero_word_loss(cues, dedup)
    assert zero_loss is True
    assert missing == []
    assert dedup.source_digest == sha256_text(dedup.text)
    assert all(dedup.text[t.char_start : t.char_end] == t.text for t in dedup.tokens)


def test_senate_vtt_canary_temporal_seat_predecessor_and_chair_corroboration():
    catalog = _sample_senate_catalog()
    # Undated late-2026 snapshot: G000608 replaced G000359 in July 2026 and J000293 took Chairman.
    rosters = {
        (119, "ssbu00"): [
            CommitteeRosterRow(119, "ssbu00", "G000608", title=None, party="R", edition_date=None),
            CommitteeRosterRow(119, "ssbu00", "J000293", title="Chairman", party="R", edition_date=None),
            CommitteeRosterRow(119, "ssbu00", "W000802", title=None, party="D", edition_date=None),
        ]
    }
    seg = (
        "WEBVTT\n\n"
        "00:01:00.000 --> 00:01:04.000\n"
        "CHAIR GRAHAM: WELCOME. THANK YOU SENATOR JOHNSON.\n\n"
        "00:01:04.000 --> 00:01:08.000\n"
        "THANK YOU SENATOR JOHNSON. SEN. WHITEHOUSE: THANK YOU MR. CHAIRMAN.\n\n"
        "00:01:08.000 --> 00:01:12.000\n"
        "SEN. WHITEHOUSE: THANK YOU MR. CHAIRMAN. CHAIR GRAHAM: WE WILL VOTE.\n"
    )
    res = analyze_senate_vtt_video(
        video_key="senate:budget021225",
        segments=[(1, seg)],
        committee_key="ssbu00",
        hearing_date=date(2025, 2, 12),
        source_url="https://www-senate-gov-media-srs.akamaized.net/hls/live/1/budget/budget021225/1.vtt",
        catalog=catalog,
        rosters=rosters,
    )
    assert res.format_kind == "cea608_rollup"
    # Automatic temporal seat predecessor substitution: G000608 -> G000359!
    assert res.seat_predecessor_substitutions == (("G000608", "G000359"),)
    # Corroborated chair switches from stale late-2026 Ron Johnson to Lindsey Graham!
    assert res.chair_ids == ("G000359",)

    occs = json.loads(res.prose.person_occurrences)
    by_quote = {(o["matched_text"], o["person_id"]) for o in occs}
    assert ("CHAIR GRAHAM", "G000359") in by_quote
    assert ("MR. CHAIRMAN", "G000359") in by_quote
    assert ("SENATOR JOHNSON", "J000293") in by_quote
    assert ("SEN. WHITEHOUSE", "W000802") in by_quote
    # Verify exact verbatim ALL-CAPS quote & source_digest SHA-256 parity + cue timestamps.
    for o in occs:
        assert o["source_digest"] == res.dedup.source_digest
        assert res.dedup.text[o["span_start"] : o["span_end"]] == o["matched_text"]
        assert o["cue_start"] and o["cue_end"]


def test_senate_vtt_canary_pop_on_witness_external_chair_nil_and_same_surname_ambiguous():
    catalog = _sample_senate_catalog()
    rosters = {
        (119, "ssju00"): [
            CommitteeRosterRow(119, "ssju00", "G000386", title="Chairman", party="R"),
            CommitteeRosterRow(119, "ssju00", "D000563", title="Ranking", party="D"),
            CommitteeRosterRow(119, "ssju00", "S001217", title=None, party="R"),
            CommitteeRosterRow(119, "ssju00", "S001184", title=None, party="R"),
        ]
    }
    witnesses = [
        HearingWitnessRow(
            witness_key="w_bondi",
            person_key="c1e7ec22e4591780",
            name="Pamela Jo Bondi",
            position="to be Attorney General of the United States",
        )
    ]
    seg = (
        "WEBVTT\n\n"
        "00:00:10.000 --> 00:00:15.000\n"
        "Chairman Grassley welcomes Miss Bondi and Ranking Member Durbin.\n\n"
        "00:00:15.000 --> 00:00:20.000\n"
        "Thank you Mr. Chairman, and I thank the chair of the subcommittee for his work.\n\n"
        "00:00:20.000 --> 00:00:25.000\n"
        "I agree with Senator Scott and Governor Scott.\n"
    )
    res = analyze_senate_vtt_video(
        video_key="senate:judiciary011525",
        segments=[(1, seg)],
        committee_key="ssju00",
        hearing_date=date(2025, 1, 15),
        source_url="https://www-senate-gov-msl3archive.akamaized.net/judiciary/judiciary011525_1/text/1.vtt",
        catalog=catalog,
        rosters=rosters,
        witnesses=witnesses,
    )
    assert res.format_kind == "pop_on"
    occs = json.loads(res.prose.person_occurrences)
    by_quote = {o["matched_text"]: o["person_id"] for o in occs}
    assert by_quote["Chairman Grassley"] == "G000386"
    assert by_quote["Mr. Chairman"] == "G000386"
    assert by_quote["Miss Bondi"] == "witness:c1e7ec22e4591780"
    assert by_quote["Ranking Member Durbin"] == "D000563"

    # Both Rick Scott and Tim Scott are on the committee -> "Senator Scott" MUST abstain as AMBIGUOUS!
    # "Governor Scott" MUST abstain as NIL (role_mismatch), and "the chair of the subcommittee" as NIL!
    abstained_by_quote = {a["matched_text"]: (a["status"], a["reason"], set(a["candidates"])) for a in res.prose.abstained_mentions}
    assert abstained_by_quote["Senator Scott"][0] == "AMBIGUOUS"
    assert abstained_by_quote["Senator Scott"][2] == {"S001184", "S001217"}
    assert abstained_by_quote["Governor Scott"][0] == "NIL"
    assert abstained_by_quote["Governor Scott"][1] == "role_mismatch"
    assert abstained_by_quote["the chair"][0] == "NIL"
    assert abstained_by_quote["the chair"][1] == "external_chair_qualifier"

    # Abstained entities never leak into mentioned_person or person_occurrences.
    assert "S001217" not in res.prose.mentioned_person
    assert "S001184" not in res.prose.mentioned_person

    audit = sample_vtt_mention_audit([res], sample_size=3, seed=7)
    assert len(audit) == 3
    assert all(row["cue_start"] and row["person_id"] for row in audit)


def test_recase_allcaps_strictly_preserves_length_and_offsets():
    raw = "THANK YOU SENATOR GRASSLEY FOR HOLDING THIS HEARING FOR MISS BONDI."
    from spicy_docs_persons import PersonRosterEntry

    entries = [
        PersonRosterEntry(entity_id="G000386", full_name="Charles Grassley", roles=("sen",)),
        PersonRosterEntry(entity_id="witness:bondi", full_name="Pamela Jo Bondi", roles=("witness",)),
    ]
    recased = recase_allcaps_preserving_offsets(raw, entries)
    assert len(recased) == len(raw)
    assert recased.lower() == raw.lower()
    assert "Senator Grassley" in recased
    assert "Miss Bondi" in recased
    assert " for holding " in recased


def test_margin_delta_abstention_enforced_in_closed_roster_scan():
    # Two same-surname committee members where one is Chair (score boost +0.18 when chair-cued)
    # and another is not: a strict margin_delta above the score gap MUST trigger AMBIGUOUS!
    catalog = _sample_senate_catalog()
    rosters = {
        (119, "spag00"): [
            CommitteeRosterRow(119, "spag00", "S001217", title="Chairman", party="R"),
            CommitteeRosterRow(119, "spag00", "S001184", title=None, party="R"),
        ]
    }
    seg = (
        "WEBVTT\n\n"
        "00:00:05.000 --> 00:00:10.000\n"
        "Chair Scott opens the hearing today.\n"
    )
    # With default delta=0.15, Chair boost (+0.18) exceeds delta -> matches Rick Scott (S001217).
    res_default = analyze_senate_vtt_video(
        video_key="senate:aging051326",
        segments=[(1, seg)],
        committee_key="spag00",
        hearing_date=date(2026, 5, 13),
        source_url="https://www-senate-gov-msl3archive.akamaized.net/aging/aging051326_1/text/1.vtt",
        catalog=catalog,
        rosters=rosters,
        margin_delta=0.15,
    )
    assert "S001217" in res_default.prose.mentioned_person

    # With strict delta=0.25 (> 0.18 chair boost), margin < delta -> MUST abstain as AMBIGUOUS!
    res_strict = analyze_senate_vtt_video(
        video_key="senate:aging051326",
        segments=[(1, seg)],
        committee_key="spag00",
        hearing_date=date(2026, 5, 13),
        source_url="https://www-senate-gov-msl3archive.akamaized.net/aging/aging051326_1/text/1.vtt",
        catalog=catalog,
        rosters=rosters,
        margin_delta=0.25,
    )
    assert res_strict.prose.mentioned_person == ()
    assert res_strict.prose.ambiguous_count == 1
    assert res_strict.prose.abstained_mentions[0]["status"] == "AMBIGUOUS"
    assert res_strict.prose.abstained_mentions[0]["reason"] == "below_margin"
    assert set(res_strict.prose.abstained_mentions[0]["candidates"]) == {"S001184", "S001217"}


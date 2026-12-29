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
    from spicy_docs_persons import PersonMentionIndex, PersonRosterEntry

    raw = (
        "THANK YOU SENATOR GRASSLEY THE BILL IS READY FOR SEN. LUJÁN, "
        "SEN. O'CONNOR, AND MISS BONDI. >> MR. CHAIRMAN THE AYES ARE 9, "
        "AND THE CHAIRMAN OF THE ENERGY AND NATURAL RESOURCES COMMITTEE SPOKE."
    )
    entries = [
        PersonRosterEntry(entity_id="G000386", full_name="Charles Grassley", roles=("sen",), is_chair=True),
        PersonRosterEntry(entity_id="L000570", full_name="Ben Luján", roles=("sen",)),
        PersonRosterEntry(entity_id="O000001", full_name="Sandra O'Connor", roles=("sen",)),
        PersonRosterEntry(entity_id="witness:bondi", full_name="Pamela Jo Bondi", roles=("witness",)),
    ]
    recased = recase_allcaps_preserving_offsets(raw, entries)
    assert len(recased) == len(raw)
    assert recased.lower() == raw.lower()
    # Roster name tokens (incl. Unicode LUJÁN and apostrophe O'CONNOR) are title-cased;
    # stopwords ("the", "for", "and") remain lowercase so adjacent-proper-word guards never misfire!
    assert "senator Grassley the bill" in recased
    assert "sen. Luján" in recased
    assert "sen. O'Connor" in recased
    assert "miss Bondi" in recased

    from viewer_publication.closed_roster_canaries import extract_prose_mentions

    idx = PersonMentionIndex(entries, end_inclusive=True)
    prose = extract_prose_mentions(idx, raw, scan_text=recased, as_of="2025-01-15")
    occs = json.loads(prose.person_occurrences)
    matched_pairs = {(o["matched_text"], o["person_id"]) for o in occs}
    assert ("SENATOR GRASSLEY", "G000386") in matched_pairs
    assert ("SEN. LUJÁN", "L000570") in matched_pairs
    assert ("SEN. O'CONNOR", "O000001") in matched_pairs
    assert ("MISS BONDI", "witness:bondi") in matched_pairs
    assert ("MR. CHAIRMAN", "G000386") in matched_pairs
    # External multi-word committee chair ("THE CHAIRMAN OF THE ENERGY AND NATURAL RESOURCES COMMITTEE") abstains NIL!
    abstained = {(a["matched_text"], a["status"], a["reason"]) for a in prose.abstained_mentions}
    assert ("THE CHAIRMAN", "NIL", "external_chair_qualifier") in abstained
    for o in occs:
        assert raw[o["span_start"] : o["span_end"]] == o["matched_text"]
        assert o["source_digest"] == sha256_text(raw)


def test_gpo_p0_1_cover_subcommittee_wrapped_chairwoman_and_maiden_presiding():
    catalog = MemberCatalog(
        [
            *_sample_house_catalog().by_bioguide.values(),
            MemberRecord(
                "B001276",
                "Ann Marie Buerkle",
                (MemberTerm("house", "NY", date(2011, 1, 5), date(2013, 1, 3), "Republican", 25),),
            ),
            MemberRecord(
                "M001144",
                "Jeff Miller",
                (
                    MemberTerm("house", "FL", date(2009, 1, 6), date(2011, 1, 3), "Republican", 1),
                    MemberTerm("house", "FL", date(2011, 1, 5), date(2013, 1, 3), "Republican", 1),
                ),
            ),
            MemberRecord(
                "M001149",
                "Michael Michaud",
                (MemberTerm("house", "ME", date(2011, 1, 5), date(2013, 1, 3), "Democrat", 2),),
            ),
        ]
    )
    # Reproduces e20cf095b879e787: cover-page SUBCOMMITTEE ON, wrapped ",\nChairwoman", no presiding name,
    # plus line-wrapped vocative "Thank you very much,\nMadam Chair." (P1-5).
    wrapped_chair_text = (
        "OPTIMIZING CARE FOR VETERANS\nHEARING\nBEFORE THE\nSUBCOMMITTEE ON HEALTH\nOF THE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nU.S. HOUSE OF REPRESENTATIVES\nONE HUNDRED TWELFTH CONGRESS\n"
        "JULY 31, 2012\nSERIAL No. 112-72\nU.S. GOVERNMENT PRINTING OFFICE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nJEFF MILLER, Florida, Chairman\nANN MARIE BUERKLE, New York\n"
        "MICHAEL H. MICHAUD, Maine\n"
        "SUBCOMMITTEE ON HEALTH\nANN MARIE BUERKLE, New York,\nChairwoman\n"
        "MICHAEL H. MICHAUD, Maine,\nRanking\n"
        "C O N T E N T S\n"
        "The subcommittee met, pursuant to notice, at 10:05 a.m.\n"
        "The CHAIRWOMAN. The hearing will come to order.\n"
        "Mr. MICHAUD. Thank you very much,\nMadam Chair.\nI yield back, Mr.\nChairman.\n"
        "Ms. BUERKLE. You are welcome.\nMr. Michaud.\n"
        "Mr. MICHAUD. My last question is for\nMs. Buerkle. What about access?\n"
    )
    res = analyze_gpo_transcript(wrapped_chair_text, link_key="e20cf095b879e787", committee_keys=["hsvr00"], catalog=catalog)
    assert res.metadata.is_joint_hearing is False
    # Subcommittee Chairwoman Buerkle (B001276) ONLY — NOT contaminated by Full Committee Chair Jeff Miller!
    assert res.chair_ids == ("B001276",)
    turn_quotes = [t.matched_text for t in res.speaker_turns]
    assert "The CHAIRWOMAN." in turn_quotes
    assert "Mr. MICHAUD." in turn_quotes
    assert "Ms. BUERKLE." in turn_quotes
    # Line-wrapped vocatives, standalone mixed-case recognition lines, and mid-sentence wrapped mentions
    # MUST NOT become false speaker turns — they remain prose mentions!
    assert "Madam Chair." not in turn_quotes
    assert "Chairman." not in turn_quotes
    assert "Mr. Michaud." not in turn_quotes
    assert "Ms. Buerkle." not in turn_quotes
    prose_texts = {o["matched_text"] for o in json.loads(res.prose.person_occurrences)}
    assert "Madam Chair" in prose_texts
    assert "Mr. Michaud" in prose_texts
    assert "Ms. Buerkle" in prose_texts
    chair_turn = next(t for t in res.speaker_turns if t.matched_text == "The CHAIRWOMAN.")
    assert chair_turn.speaker_person_id == "B001276"

    # Reproduces b1058678d5e4ca1d: maiden-name "Stephanie Herseth" in both roster and presiding sentence!
    maiden_text = (
        "EDUCATION BENEFITS\nHEARING\nBEFORE THE\nSUBCOMMITTEE ON ECONOMIC OPPORTUNITY\nOF THE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nU.S. HOUSE OF REPRESENTATIVES\nONE HUNDRED TENTH CONGRESS\n"
        "MARCH 22, 2007\nSERIAL No. 110-10\nU.S. GOVERNMENT PRINTING OFFICE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nBOB FILNER, California, Chairman\nSTEPHANIE HERSETH, South Dakota\n"
        "SUBCOMMITTEE ON ECONOMIC OPPORTUNITY\nSTEPHANIE HERSETH, South Dakota, Chairwoman\n"
        "C O N T E N T S\n"
        "The Subcommittee met, pursuant to notice, at 2:05 p.m., Hon. Stephanie Herseth [Chairwoman of the Subcommittee] presiding.\n"
        "The CHAIRWOMAN. Welcome everyone.\n"
        "Ms. HERSETH. Thank you.\n"
    )
    res_maiden = analyze_gpo_transcript(maiden_text, link_key="b1058678d5e4ca1d", committee_keys=["hsvr00"], catalog=catalog)
    assert res_maiden.chair_ids == ("H001037",)
    by_q = {t.matched_text: t for t in res_maiden.speaker_turns}
    assert by_q["The CHAIRWOMAN."].speaker_person_id == "H001037"
    assert by_q["Ms. HERSETH."].speaker_person_id == "H001037"


def test_gpo_p0_2_long_cover_page_no_false_joint_and_invalid_date_guard():
    padding = "EXAMINING LONG HEARING TITLE DETAILS FOR VETERANS AFFAIRS " * 20
    text = (
        f"{padding}\nHEARING\nBEFORE THE\nSUBCOMMITTEE ON DISABILITY ASSISTANCE AND MEMORIAL AFFAIRS\n"
        "OF THE\nCOMMITTEE ON VETERANS' AFFAIRS\nU.S. HOUSE OF REPRESENTATIVES\nONE HUNDRED ELEVENTH CONGRESS\n"
        "APRIL 31, 2009\nMAY 1, 2009\nSERIAL No. 111-19\nU.S. GOVERNMENT PRINTING OFFICE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nBOB FILNER, California, Chairman\n"
        "SUBCOMMITTEE ON DISABILITY ASSISTANCE AND MEMORIAL AFFAIRS\nJOHN J. HALL, New York, Chairman\n"
    )
    meta = extract_gpo_hearing_metadata(text, committee_keys=["hsvr00"])
    # Cover-page boundary prevents arbitrary [:1400] truncation from fabricating a 2nd subcommittee name!
    assert meta.is_joint_hearing is False
    assert meta.subcommittee_names == ("SUBCOMMITTEE ON DISABILITY ASSISTANCE AND MEMORIAL AFFAIRS",)
    # Invalid calendar date "APRIL 31, 2009" skipped gracefully without raising ValueError -> parses MAY 1, 2009!
    assert meta.hearing_date == date(2009, 5, 1)


def test_gpo_p0_3_and_p1_3_p1_4_multi_author_prepared_stmt_joint_witness_and_hon_guard():
    catalog = _sample_house_catalog()
    text = (
        "HEALING THE WOUNDS\nHEARING\nBEFORE THE\nSUBCOMMITTEE ON HEALTH\nOF THE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nU.S. HOUSE OF REPRESENTATIVES\nONE HUNDRED ELEVENTH CONGRESS\n"
        "MAY 20, 2010\nSERIAL No. 111-78\nU.S. GOVERNMENT PRINTING OFFICE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nBOB FILNER, California, Chairman\nJOHN J. HALL, New York\n"
        "SUBCOMMITTEE ON HEALTH\nJOHN J. HALL, New York, Chairman\n"
        "C O N T E N T S\nWITNESSES\n"
        "U.S. Department of Veterans Affairs, Women's Mental Health and Military Sexual Trauma, "
        "Susan McCutcheon, R.N., Ed.D., and Robert Mayes, Deputy Chief\n"
        "Prepared statement of Mr. Mayes and Dr. McCutcheon\n"
        "The Subcommittee met, pursuant to notice, at 10:00 a.m., Hon. John J. Hall [Chairman] presiding.\n"
        "STATEMENTS OF SERGEANT EDWARD AND SARAH WADE; MASTER CHIEF PETTY OFFICER (P) ALEX CARTER\n"
        "STATEMENT OF HON. DAVID ROE, CHIEF JUDGE, U.S. COURT OF VETERANS CLAIMS\n"
        "STATEMENT OF HON. BRAD MILLER\n"
        "STATEMENT OF HON. BRAD MILLER\n"
        "Mr. HALL. Welcome.\n"
        "Mr. MAYES. Thank you.\n"
        "Dr. MCCUTCHEON. Thank you.\n"
        "Mr. CARTER. Ready to testify.\n"
        "Ms. WADE. Thank you.\n"
        "Judge ROE. Thank you.\n"
        "Mr. BRAD MILLER. Thank you.\n"
    )
    res = analyze_gpo_transcript(text, link_key="p03_repro", committee_keys=["hsvr00"], catalog=catalog)
    from viewer_publication.closed_roster_canaries import build_gpo_closed_roster

    entries, _, _ = build_gpo_closed_roster(text, res.metadata, catalog, doc_id="p03_repro")
    names = [e.full_name for e in entries]
    # P0-3 + R2-P2: Non-person topic phrase MUST NEVER be injected; leading "and " stripped cleanly!
    assert not any("mental health" in n.lower() or "sexual trauma" in n.lower() for n in names)
    assert "Robert Mayes" in names
    assert "Susan McCutcheon" in names
    # P1-4: Joint witness split ("EDWARD AND SARAH WADE") + compound military rank + "(P)" stripped!
    assert any("EDWARD WADE" in n.upper() for n in names)
    assert any("SARAH WADE" in n.upper() for n in names)
    assert any(n.upper() == "ALEX CARTER" for n in names)
    # P1-3: Visiting Member Hon. Brad Miller added ONCE without minting a duplicate witness entry,
    # while "HON. DAVID ROE, CHIEF JUDGE" is guarded from falsely linking to Rep. David Roe (R000582)!
    brad_entries = [e for e in entries if "brad" in e.full_name.lower() and "miller" in e.full_name.lower()]
    assert [e.entity_id for e in brad_entries] == ["M001154"]
    assert all(e.entity_id != "R000582" for e in entries)
    assert any(e.entity_id.startswith("witness:") and e.full_name.upper() == "DAVID ROE" for e in entries)

    by_q = {t.matched_text: t for t in res.speaker_turns}
    assert by_q["Mr. MAYES."].status == "MATCHED"
    assert by_q["Dr. MCCUTCHEON."].status == "MATCHED"
    assert by_q["Mr. CARTER."].status == "MATCHED"
    assert by_q["Judge ROE."].status == "MATCHED"
    assert by_q["Judge ROE."].speaker_person_id.startswith("witness:")
    # Both Edward Wade and Sarah Wade are witnesses -> bare "Ms. WADE." cleanly abstains AMBIGUOUS!
    assert by_q["Ms. WADE."].status == "AMBIGUOUS"
    assert by_q["Mr. BRAD MILLER."].speaker_person_id == "M001154"


def test_cea608_p1_1_punctuation_guard_and_local_zero_word_loss_detection():
    # Reproduces P1-1: "MR. SCOTT. >> NO." followed by "NOW" MUST NOT overwrite "NO." into "NOW"!
    cues = [
        VttCue(1, "00:01:00.000", "00:01:02.000", "MR. GRASSLEY. >> NO."),
        VttCue(2, "00:05:00.000", "00:05:01.000", "MR. SCOTT. >> NO."),
        VttCue(2, "00:05:01.200", "00:05:02.000", "NOW"),
        VttCue(2, "00:05:02.100", "00:05:03.000", "WE CANNOT ACCEPT THAT."),
    ]
    dedup = deduplicate_cea608_rollup_cues(cues)
    assert "MR. SCOTT. >> NO. NOW WE CANNOT ACCEPT THAT." in dedup.text
    zloss, missing = verify_zero_word_loss(cues, dedup)
    assert zloss is True
    assert missing == []

    # Verify k == 1 overlap does NOT collapse across terminal sentence punctuation (.?!).
    cues_punct = [
        VttCue(1, "00:00:01.000", "00:00:02.000", "HE SAID YES."),
        VttCue(1, "00:00:02.100", "00:00:03.000", "YES WE AGREE."),
    ]
    dedup_punct = deduplicate_cea608_rollup_cues(cues_punct)
    assert dedup_punct.text == "HE SAID YES. YES WE AGREE."

    # Verify local-window verify_zero_word_loss catches a dropped "NO" at 00:05:00 even though "NO" existed at 00:01:00!
    from dataclasses import replace

    corrupted_tokens = tuple(t for t in dedup.tokens if not (t.start == "00:05:00.000" and "NO" in t.text))
    corrupted = replace(dedup, tokens=corrupted_tokens)
    zloss_bad, missing_bad = verify_zero_word_loss(cues, corrupted)
    assert zloss_bad is False
    assert "NO" in missing_bad


def test_senate_vtt_p1_2_dated_roster_editions_and_dominant_chair_corroboration():
    catalog = _sample_senate_catalog()
    # Multiple dated editions: 2025-01-10 (Lindsey Graham chair) and 2026-07-15 (Ron Johnson chair).
    rosters = {
        (119, "ssbu00"): [
            CommitteeRosterRow(119, "ssbu00", "G000359", title="Chairman", party="R", edition_date=date(2025, 1, 10)),
            CommitteeRosterRow(119, "ssbu00", "J000293", title=None, party="R", edition_date=date(2025, 1, 10)),
            CommitteeRosterRow(119, "ssbu00", "G000608", title=None, party="R", edition_date=date(2026, 7, 15)),
            CommitteeRosterRow(119, "ssbu00", "J000293", title="Chairman", party="R", edition_date=date(2026, 7, 15)),
        ]
    }
    seg_early = (
        "WEBVTT\n\n"
        "00:00:10.000 --> 00:00:15.000\n"
        "Thank you Mr. Chairman and Senator Johnson.\n"
    )
    res_early = analyze_senate_vtt_video(
        video_key="senate:budget021225",
        segments=[(1, seg_early)],
        committee_key="ssbu00",
        hearing_date=date(2025, 2, 12),
        source_url="https://www-senate-gov-msl3archive.akamaized.net/budget/budget021225_1/text/1.vtt",
        catalog=catalog,
        rosters=rosters,
    )
    # Selects ONLY the 2025-01-10 edition (not mixed with 2026-07-15!) -> Graham is chair!
    assert res_early.chair_ids == ("G000359",)
    assert res_early.roster_member_count == 2

    # All-future edition (2026-07-15 on a 2025-02-12 hearing) + 1 stray ASR "Chairman Johnson" vs 4 "Chair Graham" ->
    # dominant >=2x corroboration switches chair cleanly to G000359!
    future_only = {
        (119, "ssbu00"): [
            CommitteeRosterRow(119, "ssbu00", "G000608", title=None, party="R", edition_date=date(2026, 7, 15)),
            CommitteeRosterRow(119, "ssbu00", "J000293", title="Chairman", party="R", edition_date=date(2026, 7, 15)),
        ]
    }
    seg_dominant = (
        "WEBVTT\n\n"
        "00:00:10.000 --> 00:00:20.000\n"
        "Chair Graham welcomes everyone. Chair Graham calls order. Chair Graham rules. "
        "Chair Graham yields. Once someone misspoke Chairman Johnson. Thank you Mr. Chairman.\n"
    )
    res_dom = analyze_senate_vtt_video(
        video_key="senate:budget021225",
        segments=[(1, seg_dominant)],
        committee_key="ssbu00",
        hearing_date=date(2025, 2, 12),
        source_url="https://www-senate-gov-msl3archive.akamaized.net/budget/budget021225_1/text/1.vtt",
        catalog=catalog,
        rosters=future_only,
    )
    assert res_dom.seat_predecessor_substitutions == (("G000608", "G000359"),)
    assert res_dom.chair_ids == ("G000359",)
    occs = json.loads(res_dom.prose.person_occurrences)
    assert ("Mr. Chairman", "G000359") in {(o["matched_text"], o["person_id"]) for o in occs}


def test_margin_delta_abstention_enforced_in_closed_roster_scan():
    from spicy_docs_persons import PersonMentionIndex, PersonRosterEntry

    catalog = _sample_senate_catalog()
    rosters = {
        (119, "spag00"): [
            CommitteeRosterRow(119, "spag00", "S001217", title="Chairman", party="R"),
            CommitteeRosterRow(119, "spag00", "S001184", title=None, party="R"),
        ]
    }
    day = date(2026, 5, 13)
    text = "Chair Scott opens the hearing today."

    def scan(delta):
        return analyze_senate_vtt_video(
            video_key="senate:aging051326",
            segments=[(1, f"WEBVTT\n\n00:00:05.000 --> 00:00:10.000\n{text}\n")],
            committee_key="spag00",
            hearing_date=day,
            source_url="https://www-senate-gov-msl3archive.akamaized.net/aging/aging051326_1/text/1.vtt",
            catalog=catalog,
            rosters=rosters,
            margin_delta=delta,
        ).prose

    # The video roster selects the committee but passes no committee to the
    # scanner. In persons 0.1.3 an unscoped chair cue contributes only 0.08.
    for delta in (0.15, 0.25):
        prose = scan(delta)
        assert prose.mentioned_person == ()
        assert prose.ambiguous_count == 1
        mention, = prose.abstained_mentions
        assert (mention["status"], mention["reason"], mention["margin"]) == ("AMBIGUOUS", "below_margin", 0.08)
        assert set(mention["candidates"]) == {"S001184", "S001217"}
    assert scan(0.08).mentioned_person == ("S001217",)

    # The same two candidates with explicit committee evidence clear the
    # default margin, but must still abstain at the stricter threshold.
    index = PersonMentionIndex([
        PersonRosterEntry(entity_id="S001217", full_name="Rick Scott", committee="spag00", is_chair=True),
        PersonRosterEntry(entity_id="S001184", full_name="Tim Scott", committee="spag00"),
    ])
    default, = index.scan(text, as_of=day, committee="spag00", margin_delta=0.15)
    assert (default.entity_id, default.margin) == ("S001217", 0.16)
    strict, = index.scan(text, as_of=day, committee="spag00", margin_delta=0.25)
    assert (strict.status.value, strict.reason, strict.entity_id) == ("AMBIGUOUS", "below_margin", None)
    assert set(strict.candidates) == {"S001184", "S001217"}


def test_gpo_round2_interruption_dashes_canonical_presiding_and_contents_conjunction_strip():
    catalog = _sample_house_catalog()
    text = (
        "VETERANS OVERSIGHT\nHEARING\nBEFORE THE\nCOMMITTEE ON VETERANS' AFFAIRS\n"
        "U.S. HOUSE OF REPRESENTATIVES\nONE HUNDRED ELEVENTH CONGRESS\n"
        "MAY 20, 2010\nSERIAL No. 111-79\nU.S. GOVERNMENT PRINTING OFFICE\n"
        "COMMITTEE ON VETERANS' AFFAIRS\nBOB FILNER, California, Chairman\n"
        "JOHN J. HALL, New York\n"
        "C O N T E N T S\nWITNESSES\n"
        "U.S. Department of Veterans Affairs, Alice Smith, Director, and Dr. Jane Doe, Deputy Chief, & Mr. Paul Adams, Analyst\n"
        "Prepared statement of Ms. Smith, Dr. Doe, and Mr. Adams\n"
        "The Committee met, pursuant to notice, at 10:00 a.m., Hon. Bob Filner [Chairman] presiding.\n"
        "Mr. HALL. Well, I was trying to ask about the backlog--\n"
        "The CHAIRMAN. We will come back to that point.\n"
        "Ms. SMITH. If I could just finish saying \"no—\"\n"
        "The CHAIRMAN. Please submit the details for the record.\n"
        "Mr. HALL. And regarding the regional clinic –\n"
        "Dr. Doe. We have already expanded staffing there.\n"
        "Mr. HALL. My last question is for\nMr. Adams. How many claims remain open?\n"
        "Mr. ADAMS. Thank you, Mr. Chairman.\n"
        "Mr. HALL. I also want to thank\nthe Chairman. He has led on this.\n"
        "Mr. HALL. Without punctuation on the previous line\n"
        "The CHAIRMAN. The hearing is adjourned.\n"
    )
    res = analyze_gpo_transcript(text, link_key="r2_repro", committee_keys=["hsvr00"], catalog=catalog)
    from viewer_publication.closed_roster_canaries import build_gpo_closed_roster

    entries, _, _ = build_gpo_closed_roster(text, res.metadata, catalog, doc_id="r2_repro")
    names = [e.full_name for e in entries]
    # R2-P2: Leading "and " and "& " stripped cleanly before _strip_witness_titles!
    assert "Alice Smith" in names
    assert "Jane Doe" in names
    assert "Paul Adams" in names
    assert not any(n.lower().startswith(("and ", "& ")) for n in names)

    # R2-P1: All 3 canonical ALL-CAPS "The CHAIRMAN." turns (after --, —", and unpunctuated line)
    # and mixed-case "Dr. Doe." after en-dash interruption (–) are preserved as speaker turns!
    turn_quotes = [t.matched_text for t in res.speaker_turns]
    chair_turns = [t for t in res.speaker_turns if t.matched_text == "The CHAIRMAN."]
    assert len(chair_turns) == 3
    assert all(t.speaker_person_id == "F000116" for t in chair_turns)
    assert "Dr. Doe." in turn_quotes

    # Genuine mid-sentence wrapped prose ("for\nMr. Adams." and "thank\nthe Chairman.") stay filtered
    # out of speaker_turns and remain in prose mentions!
    assert "Mr. Adams." not in turn_quotes
    assert "the Chairman." not in turn_quotes
    prose_texts = {o["matched_text"] for o in json.loads(res.prose.person_occurrences)}
    assert "Mr. Adams" in prose_texts
    assert "the Chairman" in prose_texts



"""Precision controls for the public speaker adapters and transcript consumers."""

from pathlib import Path

import pytest
from spicy_docs_persons import LinkStatus

from congress_api.matching import speaker_names as names
from congress_api.matching.gpo_speakers import bind_gpo_transcript
from congress_api.models.transcription import Header, Person
from congress_api.parsers.gpo import parse_transcript_html
from congress_api.parsers.gpo_text import parse_gpo_text
from congress_api.parsers.witness_names import person_key, witness
from congress_api.transcripts import context, generate


def test_unrostered_surnames_never_identify_an_outside_witness():
    people = {"lee": Person(name="Robin Lee", role="witness")}
    roster = names.SpeakerRoster(people, as_of="2025-05-20")
    assert roster.resolve("Flores").status == LinkStatus.NIL
    result = roster.resolve("Lee")
    assert (result.status, result.entity_id, result.reason) == (LinkStatus.AMBIGUOUS, None, "below_min_score")
    assert names.match(people, "Lee", prefer={"lee"}) is None
    assert names.match(people, "Casey Lee") is None
    assert names.match(people, "Dr. Lee") == "lee"
    # Even the generated key "lee" collides. Do not overwrite the known person.
    key = generate.place(people, "Lee", "witness", 0.99)
    assert key != "lee" and people[key].bioguide_id == ""
    assert people["lee"].name == "Robin Lee"


def test_compound_surname_nicknames_and_guards_keep_the_printed_fields():
    fields = witness('Dr. Robert A. de la Cruz Jr., Ph.D., Director, Research Center')
    assert (fields["name"], fields["honorific"], fields["credentials"]) == ("Robert A. de la Cruz Jr.", "Dr.", "Ph.D.")
    assert person_key("Dr. Robert A. de la Cruz Jr., Ph.D.") == "de-la-cruz-robert"
    assert names.surname(fields["name"]) == "de la Cruz"
    assert names.tokens("Dr. José D. O’Neill Jr.") == ["jose", "oneill"]
    people = {"w": Person(name=fields["name"], role="witness")}
    roster = names.SpeakerRoster(people, as_of="2024-04-04")
    assert roster.resolve("Bob de la Cruz").rule == "nickname_variant"
    assert names.match(people, "Bobby A. De La Cruz") == "w"
    for label, reason in [("Bob B. de la Cruz", "middle_conflict"), ("Robert de la Cruz Sr.", "suffix_conflict")]:
        result = roster.resolve(label, prefer={"w"})
        assert (result.status, result.reason, result.entity_id) == (LinkStatus.NIL, reason, None)
    printed = {"p": Person(name='Robert "Rocky" O’Neill-Smith', role="witness")}
    assert names.match(printed, "Rocky O'Neill-Smith") == "p"
    assert names.surname(printed["p"].name) == "O’Neill-Smith"


@pytest.mark.parametrize(("day", "expected"), [
    ("1999-01-04", "earlier"), ("2025-01-04", "later"), ("2010-06-12", None), ("", None), ("invalid", None),
])
def test_bound_turns_and_inserts_use_the_hearing_day_or_abstain(day, expected):
    people = {
        "earlier": Person(name="William Reed", role="member", active_start="1997-01-03", active_end="2001-01-03"),
        "later": Person(name="William Reed", role="member", active_start="2023-01-03", active_end="2027-01-03"),
    }
    text = (
        "  The committee met.\n  Mr. Reed. First turn.\n  Mr. Reed. Second turn.\n"
        "  [The prepared statement of Bill Reed appears in the appendix.]\n"
    )
    raw = parse_gpo_text(text, Header(title="Hearing", chamber="house", date=day), people)
    bound = bind_gpo_transcript(raw)
    assert raw.turns[0].speaker == "Mr. Reed"
    assert bound.inserts[0].for_person == (expected or "")
    first, second = bound.turns
    assert first.speaker == second.speaker
    if expected:
        assert first.speaker == expected
    else:
        assert first.speaker not in people and bound.participants[first.speaker].role == "unknown"
    assert names.match(people, "William Reed") is None


def test_gpo_does_not_choose_a_presiding_member_by_surname_or_reuse_an_ambiguous_label():
    people = {
        "jones": Person(name="John Jones", state="Iowa", role="member"),
        "r": Person(name="Robert Jones", state="OH", role="member"),
    }
    text = (
        "  The committee met at 1:00 p.m., Hon. Robert Jones [Chairman] presiding.\n"
        "  The Chairman. Welcome.\n  Mr. Jones. First.\n  Mr. Jones of Ohio. Second.\n"
        "  Mr. Jones of Idaho. Third.\n  [The prepared statement of Mr. Jones appears in the appendix.]\n"
    )
    transcript = parse_gpo_text(text, Header(title="Hearing", chamber="house", date="2024-04-04"), people)
    bound = bind_gpo_transcript(transcript)
    chair, ambiguous, ohio, idaho = bound.turns
    assert bound.header.presiding == chair.speaker == ohio.speaker == "r"
    assert ambiguous.speaker not in people and idaho.speaker not in people
    assert bound.inserts[0].for_person == ""


def test_current_legislator_cannot_backfill_a_historical_or_unnamed_visitor(monkeypatch):
    record = {
        "id": {"bioguide": "R000001"}, "name": {"first": "William", "last": "Reed"},
        "terms": [
            {"type": "rep", "state": "ME", "start": "2001-01-03", "end": "2003-01-03"},
            {"type": "sen", "state": "OH", "start": "2021-01-03", "end": "2027-01-03"},
        ],
    }
    monkeypatch.setattr(context, "_current_records", lambda: [record])
    # Avoid sharing cached fixture data with other tests.
    monkeypatch.setattr(context, "current_member_index", context.current_member_index.__wrapped__)
    monkeypatch.setattr(context, "legislators_current", context.legislators_current.__wrapped__)

    def visitor(day, name, role="member"):
        people = {}
        roster = names.SpeakerRoster(people, as_of=day)
        return people[generate._place(people, roster, name, role, 0.99)].bioguide_id

    assert visitor("2025-03-03", "Bill Reed") == "R000001"
    assert visitor("2002-03-03", "Bill Reed") == ""
    assert visitor("", "Bill Reed") == ""
    assert visitor("2025-03-03", "Reed") == ""
    assert visitor("2025-03-03", "William Reed", "witness") == ""


def test_mods_granules_keep_conflicting_witnesses_and_deduplicate_repeats():
    xml = (
        '<mods xmlns="http://www.loc.gov/mods/v3"><extension>'
        '<witness>William A. Reed Jr.</witness><witness>William B. Reed Jr.</witness></extension>'
        '<relatedItem><extension><witness>William B. Reed Jr.</witness>'
        '<witness>William B. Reed Sr.</witness></extension></relatedItem></mods>'
    )
    people, _ = context.people_in_mods(xml)
    assert [p.name for p in people.values()] == ["William A. Reed Jr.", "William B. Reed Jr.", "William B. Reed Sr."]
    assert names.match(people, "Bill Reed") is None
    key = names.match(people, "Bill B. Reed Sr.")
    assert people[key].name == "William B. Reed Sr."


def test_an_outside_board_chair_cannot_preside_over_the_hearing():
    people = {"guest": Person(name="Bob Dean", role="witness", position="Chairman of the Board")}
    assert names.match(people, "The Chairman") is None
    people["presiding"] = Person(name="Alice King", role="chair")
    assert names.match(people, "The Chairman") == "presiding"


def test_printed_roll_keeps_same_slug_members_for_state_and_attendance_checks():
    header = Header(title="Hearing", chamber="house", date="2024-01-04")
    roll = "WILLIAM A. REED, Maine\nWILLIAM B. REED, Ohio\n"
    turns = "CONTENTS\n  Mr. Reed. First.\n  Mr. Reed of Ohio. Second.\n  Mr. Reed. Third.\n"
    bound = bind_gpo_transcript(parse_gpo_text(roll + turns, header))
    first, ohio, last = bound.turns
    assert first.speaker == last.speaker
    assert bound.participants[first.speaker].role == "unknown"
    assert bound.participants[ohio.speaker].name == "William B. Reed"
    sub = "SUBCOMMITTEE ON EDUCATION\nWILLIAM A. REED, Maine\n"
    bound = bind_gpo_transcript(parse_gpo_text(roll + sub + turns, header))
    assert len(bound.participants) == 2
    assert [bound.participants[t.speaker].state for t in bound.turns] == ["Maine", "Ohio", "Maine"]


def test_present_member_missing_from_wrapped_printed_roll_keeps_one_speaker():
    path = Path(__file__).parent / "fixtures/gpo_metadata/CHRG-115hhrg33061.htm"
    header = Header(title="Markup", chamber="house", date="2018-06-26")
    raw = parse_gpo_text(parse_transcript_html(path.read_bytes()), header)
    assert raw.turns[1].speaker == "Mr. Brady"
    bound = bind_gpo_transcript(raw)
    assert len(bound.participants) == 9
    assert bound.turns[1].speaker == bound.header.present[-1] == "brady"
    assert all(person.role != "unknown" for person in bound.participants.values())


def test_present_additions_are_available_to_turns_and_inserts_but_ties_are_not():
    header = Header(title="Hearing", chamber="house", date="2024-05-01")
    people = {k: Person(name=k + " Davis", role="member") for k in ("Alex", "Sam")}
    text = (
        "  The committee met at 2:00 p.m., Hon. Lee [Chairman] presiding.\n"
        "  Present: Representatives Brady and Davis.\n"
        "  Mr. Brady. First.\n  Dr. Brady. Second.\n  Mr. Davis. Third.\n"
        "  [The prepared statement of Mr. Brady appears in the appendix.]\n"
        "  [The prepared statement of Mr. Davis appears in the appendix.]\n"
    )
    bound = bind_gpo_transcript(parse_gpo_text(text, header, people))
    first, second, tied = bound.turns
    assert first.speaker == second.speaker == bound.header.present[0] == bound.inserts[0].for_person
    assert tied.speaker not in people and bound.inserts[1].for_person == ""


def test_repeat_unlisted_speaker_across_titles_stays_a_single_placeholder():
    header = Header(title="Hearing", chamber="house", date="2024-05-01")
    text = "  Mr. Olsen. First.\n  Dr. Olsen. Second.\n  Mr. Olsen. Third.\n"
    bound = bind_gpo_transcript(parse_gpo_text(text, header))
    assert len(bound.participants) == 1
    assert all(bound.participants[t.speaker].role == "unknown" for t in bound.turns)


@pytest.mark.parametrize(("reference", "person"), [
    ("General Milley", Person(role="witness", **witness("General Mark Milley, Chairman of the Joint Chiefs of Staff"))),
    ("Secretary Yellen", Person(name="Janet Yellen", role="witness", organization="Department of the Treasury")),
    ("Director Wray", Person(name="Christopher Wray", role="witness", organization="FBI")),
    ("Ambassador Burns", Person(name="William Burns", role="witness")),
    ("Judge Poe", Person(name="Ted Poe", role="member")),
], ids=["general", "secretary", "director", "ambassador", "judge"])
def test_printed_office_titles_identify_a_unique_speaker(reference, person):
    header = Header(title="Hearing", chamber="house", date="2024-05-01")
    text = f"  {reference}. First.\n  {reference}. Second.\n"
    bound = bind_gpo_transcript(parse_gpo_text(text, header, {"p": person}))
    assert [t.speaker for t in bound.turns] == ["p", "p"]
    assert bound.participants["p"].role == person.role


def test_rank_and_position_disambiguate_without_conferring_the_hearing_chair():
    people = {
        "one": Person(name="Jane Lane", role="witness", rank="General"),
        "two": Person(name="John Lane", role="witness", position="Director and Board Chair"),
    }
    roster = names.SpeakerRoster(people, as_of="2024-05-01")
    assert roster.resolve("General Lane").entity_id == "one"
    assert roster.resolve("Director Lane").entity_id == "two"
    for ref in ("The Chairman", "Secretary Lane", "Judge Casey Lane", "General Lane of Ohio"):
        assert roster.resolve(ref).entity_id is None


@pytest.mark.parametrize(("tail", "name"), [
    ("Hon. Jim Jordan, Chairman,", "Jim Jordan"),
    ("Hon. Charles E. Grassley, chairman,", "Charles E. Grassley"),
    ("Rayburn House Office Building (RHOB), Hon. Jim Jordan [Chairman]", "Jim Jordan"),
    ("Hon. Frank Pallone, Jr. (Chairman of the committee)", "Frank Pallone Jr."),
])
def test_convening_sentence_identifies_the_presiding_member(tail, name):
    header = Header(title="Hearing", chamber="house", date="2024-05-01")
    text = f"  The committee met at 2:00 p.m., {tail} presiding.\n  The Chairman. First.\n  The Chairman. Second.\n"
    people = {"p": Person(name=name, role="member"), "sr": Person(name="Frank Pallone Sr.", role="member")}
    bound = bind_gpo_transcript(parse_gpo_text(text, header, people))
    assert bound.header.presiding == "p"
    assert [turn.speaker for turn in bound.turns] == ["p", "p"]


def test_member_attendance_has_the_same_weight_before_and_after_a_surname_tie():
    people = {"il": Person(name="Rodney Davis", role="member")}
    for extra in ({}, {"ca": Person(name="Susan Davis", role="member")}):
        roster = names.SpeakerRoster(people | extra, as_of="2018-06-26")
        assert roster.resolve("Davis").reason == "below_min_score"
        assert roster.resolve("Davis", prefer={"il"}).entity_id == "il"
        assert roster.resolve("Davis", prefer={"unlisted"}).entity_id is None
        assert roster.resolve("Casey Davis", prefer={"il"}).entity_id is None
    assert roster.resolve("Davis", prefer={"il", "ca"}).entity_id is None

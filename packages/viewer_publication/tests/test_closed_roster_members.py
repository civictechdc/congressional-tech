"""Historical member and witness controls for GPO closed rosters."""

from datetime import date

from viewer_publication.closed_roster_canaries import (
    MemberCatalog,
    MemberRecord,
    MemberTerm,
    build_gpo_closed_roster,
    extract_gpo_hearing_metadata,
)


def test_historical_seats_cannot_override_name_conflicts_or_fill_missing_dates():
    catalog = MemberCatalog([
        MemberRecord("early", "William A. Reed Jr.", (MemberTerm("house", "ME", date(1997, 1, 3), date(2001, 1, 3)),)),
        MemberRecord("late", "William A. Reed Jr.", (MemberTerm("house", "ME", date(2023, 1, 3), date(2027, 1, 3)),)),
    ])

    def ground(name, day=date(2024, 6, 1)):
        return catalog.ground_member(name, state="Maine", role="rep", as_of=day)

    assert ground("Bill Reed", date(1998, 6, 1)) == "early"
    assert ground("Bill Reed") == "late"
    assert ground("William Reed", None) is None
    assert ground("William Reed", date(2012, 6, 1)) is None
    for conflict in ("Reed", "William B. Reed", "William A. Reed Sr.", "Alice Reed"):
        assert ground(conflict) is None


def test_gpo_witness_key_does_not_merge_conflicting_initials_or_suffixes():
    text = (
        "HEARING\nU.S. HOUSE OF REPRESENTATIVES\nMAY 20, 2010\n"
        "The Committee met at 10:00 a.m.\n"
        "STATEMENT OF ROBERT A. JONES JR.\nMr. JONES. First.\n"
        "STATEMENT OF ROBERT B. JONES JR.\nMr. JONES. Second.\n"
        "STATEMENT OF ROBERT B. JONES SR.\nMr. JONES. Third.\n"
        "STATEMENT OF ROBERT JONES\nMr. JONES. Fourth.\n"
    )
    entries, _, groups = build_gpo_closed_roster(
        text, extract_gpo_hearing_metadata(text), MemberCatalog([]), doc_id="fixture"
    )
    assert len(entries) == len(set(groups["jones"])) == 3


def test_printed_committee_roll_cannot_override_rejected_middle_or_suffix():
    term = MemberTerm("house", "ME", date(2009, 1, 3), date(2011, 1, 3))
    catalog = MemberCatalog([MemberRecord("m", "William A. Reed Jr.", (term,))])

    def members(name):
        text = (
            "HEARING\nU.S. HOUSE OF REPRESENTATIVES\nMAY 20, 2010\nU.S. GOVERNMENT PRINTING OFFICE\n"
            f"COMMITTEE ON EDUCATION\n{name}, Maine\nC O N T E N T S\nThe Committee met at 10:00 a.m.\n"
        )
        entries, _, _ = build_gpo_closed_roster(text, extract_gpo_hearing_metadata(text), catalog, doc_id="fixture")
        return [entry.entity_id for entry in entries]

    assert members("BILL REED") == ["m"]
    assert members("WILLIAM B. REED JR.") == []
    assert members("WILLIAM A. REED SR.") == []
    assert members("ALICE REED") == []

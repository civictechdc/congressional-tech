import importlib.util
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "print_roster_raw_check", Path(__file__).parents[1] / "print_roster_raw_check.py",
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_raw_check_flags_dropped_and_wrong_sitting_links(tmp_path):
    package = "CHRG-118hhrg56740"
    (tmp_path / f"{package}.xml").write_text(
        '<mods xmlns="http://www.loc.gov/mods/v3"><titleInfo>'
        '<title>Examining Fiscal Year 2024 Budget for South and Central Asian Affairs</title>'
        '</titleInfo><extension><heldDate>2023-07-13</heldDate><eventId>12</eventId></extension></mods>'
    )
    cases = [{"package_id": package, "event_id": 11, "other_event_ids": [12, 13]}]
    meetings = {
        11: {"title": '"Examining Fiscal Year 2024 Budget for South and Central Asian Affairs"',
             "meeting_date": "2023-07-13T15:00:00Z"},
        12: {"title": "An unrelated hearing on the same day", "meeting_date": "2023-07-13T15:00:00Z"},
    }
    report = check.check_links(cases, meetings, tmp_path, {(package, 11)})
    assert report["checked"] == 2
    assert report["missing"] == report["wrong"] == []
    assert report["unread"] == [[package, 13, "missing independently identified sitting or competing headline"]]

    # Plant the exact wrong-event value named in the print and drop the actual link.
    planted = check.check_links(cases, meetings, tmp_path, {(package, 12)})
    assert planted["missing"] == [(package, 11)]
    assert planted["wrong"] == [(package, 12)]


def test_raw_check_identifies_joint_sittings_by_reviewed_covers_not_event_id(tmp_path):
    package = "CHRG-119shrg60081"
    title = "Prosperity on Main Street: Keeping Taxes Low for Small Businesses"
    senate_title = "A joint hearing to examine prosperity on Main Street, focusing on keeping taxes low."
    (tmp_path / f"{package}.xml").write_text(
        '<mods xmlns="http://www.loc.gov/mods/v3"><titleInfo>'
        f'<title>{title}</title></titleInfo><extension>'
        '<heldDate>2025-04-08</heldDate><eventId>13</eventId></extension></mods>'
    )
    facts = {"congress": "119", "hearing_jackets": ["060081"], "meeting_date": "2025-04-09T01:00:00Z"}
    meetings = {
        11: dict(facts, title=title),
        12: dict(facts, title=senate_title),
        13: dict(facts, title="An unrelated business hearing with the same jacket"),
        14: dict(facts, title=title, meeting_date="2025-04-09T15:00:00Z"),
        15: dict(facts, title=senate_title, hearing_jackets=["12345"]),
    }
    reviewed = {"package_id": package, "print_headline": title, "meeting_headline": senate_title, "other_event_ids": []}
    cases = [
        {"package_id": package, "event_id": 11, "other_event_ids": [13, 14]},
        dict(reviewed, event_id=12),
    ]
    clean = check.check_links(cases, meetings, tmp_path, {(package, 11), (package, 12)})
    assert clean == {"checked": 4, "missing": [], "wrong": [], "unread": []}

    # Plant an erroneous alternate link even though its jacket and MODS eventId agree.
    # Drop the joint co-host to catch a one-chamber ranker with this same check.
    planted = check.check_links(cases, meetings, tmp_path, {(package, 11), (package, 13), (package, 14)})
    assert planted == {"checked": 4, "missing": [(package, 12)], "wrong": [(package, 13), (package, 14)], "unread": []}

    unread = check.check_links([*cases, dict(reviewed, event_id=15)], meetings, tmp_path, {(package, 11), (package, 12)})
    assert unread["unread"] == [[package, 15, "raw headline and date do not establish the reviewed sitting"]]


def test_unreadable_mods_is_reported_not_passed(tmp_path):
    package = "CHRG-119jhrg901"
    (tmp_path / f"{package}.xml").write_text("<mods>")
    cases = [{"package_id": package, "event_id": 11, "other_event_ids": []}]
    result = check.check_links(cases, {}, tmp_path, set())
    assert result == {"checked": 0, "missing": [], "wrong": [],
                      "unread": [[package, 11, "missing or unreadable MODS, event, or event date"]]}


def test_reviewed_affiliation_distinguishes_two_identical_headlines(tmp_path):
    package = "CHRG-118hhrg901"
    (tmp_path / f"{package}.xml").write_text(
        '<mods xmlns="http://www.loc.gov/mods/v3"><titleInfo><title>Oversight of Benefits</title></titleInfo>'
        '<extension><heldDate>2025-04-08</heldDate><witness>J. Sample, River College</witness></extension></mods>'
    )
    facts = {"title": "Oversight of Benefits", "meeting_date": "2025-04-08T15:00:00Z"}
    congress = {
        11: dict(facts, witnesses=[{"name": "Unaffiliated Name Variant", "organization": "River College"}]),
        12: dict(facts, witnesses=[{"name": "J. Sample", "organization": "Mountain Foundation"}]),
        13: dict(facts, witnesses=[]),
    }
    alternatives = [{"package_id": package, "event_id": 11, "other_event_ids": [12, 13],
                     "roster_affiliation": "River College"}]
    planted = check.check_links(alternatives, congress, tmp_path, {(package, 12)})
    assert planted["missing"] == [(package, 11)]
    assert planted["wrong"] == [(package, 12)]
    assert planted["unread"] == [[package, 13, "competing headline is identical; inspect the underlying sitting"]]

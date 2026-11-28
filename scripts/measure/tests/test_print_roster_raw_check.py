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

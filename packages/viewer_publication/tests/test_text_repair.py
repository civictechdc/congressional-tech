"""Tests for deterministic CT UTF-8 mojibake repair and SpicyEngine title integration."""
from __future__ import annotations

import duckdb

from viewer_publication.text_repair import repair_utf8_mojibake


def test_repair_utf8_mojibake_latin1_and_cp1252() -> None:
    assert repair_utf8_mojibake(None) is None
    assert repair_utf8_mojibake("") == ""
    # Live observed Latin-1 UTF-8 mojibake in CT detail.parquet
    assert repair_utf8_mojibake("Public Law 111â\x80\x93148") == "Public Law 111–148"
    assert (
        repair_utf8_mojibake("ENDING HOMELESSNESS FOR OUR NATIONâ\x80\x99S VETERANS")
        == "ENDING HOMELESSNESS FOR OUR NATION’S VETERANS"
    )
    assert repair_utf8_mojibake("S. HRG. 116â\x80\x93236") == "S. HRG. 116–236"
    # Live observed CP1252 UTF-8 mojibake in CT videos.parquet
    assert (
        repair_utf8_mojibake("Government Accountability Officeâ€™s report")
        == "Government Accountability Office’s report"
    )
    assert repair_utf8_mojibake("Public Law 111â€“148") == "Public Law 111–148"
    assert repair_utf8_mojibake("Sectionâ€”Overview") == "Section—Overview"
    # Live observed broken NBSP artifact in CT detail.description
    assert (
        repair_utf8_mojibake("Washington, D.C.Â â\x80\x93 Subcommittee")
        == "Washington, D.C. – Subcommittee"
    )
    assert repair_utf8_mojibake("Documents:Â Hearing notice") == "Documents: Hearing notice"
    # Stray UTF-8 BOM decoded as Latin-1
    assert repair_utf8_mojibake("ï»¿Hearing Title") == "Hearing Title"


def test_repair_utf8_mojibake_preserves_valid_utf8() -> None:
    for clean in (
        "Public Law 111–148",
        "ENDING HOMELESSNESS FOR OUR NATION’S VETERANS",
        "José García — Café & Naïve § 230",
        "São Paulo, Zürich, Ångström",
        "H.R. 1 — Lower Energy Costs Act",
    ):
        assert repair_utf8_mojibake(clean) == clean


def test_repair_utf8_mojibake_duckdb_udf() -> None:
    db = duckdb.connect()
    db.create_function(
        "repair_mojibake",
        repair_utf8_mojibake,
        ["VARCHAR"],
        "VARCHAR",
        null_handling="special",
        side_effects=False,
    )
    rows = db.execute(
        "SELECT repair_mojibake('Public Law 111â' || chr(128) || chr(147) || '148'), repair_mojibake(NULL)"
    ).fetchone()
    assert rows == ("Public Law 111–148", None)

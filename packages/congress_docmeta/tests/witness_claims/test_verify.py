"""Verifier contract for witness claims (ct-8pbz): quotes ground in the text, offsets are UTF-8 bytes."""

from __future__ import annotations

from congress_docmeta.witness_claims.schema import OUTPUT_SCHEMA, PROMPTS
from congress_docmeta.witness_claims.verify import Doc, degree_level, verify_payload

BIO = ("Howard Shelanski is the Administrator of the Office of Information and Regulatory Affairs. "
       "From 2009 to 2011 he was Deputy Director for Antitrust at the Federal Trade Commission.\n"
       "He holds a J.D. from the University of California, Berkeley. Email: hs@example.org")


def claim(**kw):
    base = {"type": "employment", "subject_index": 0, "evidence_quote": "", "organization": None, "title": None,
            "field": None, "start_year": None, "end_year": None, "year": None, "current": None, "value": None}
    return base | kw


def run(text, claims, subjects=("Howard Shelanski",), kind="bio", ocr_pages=(), page_offsets=(0,)):
    payload = {"document_type": "biography", "subjects": [{"name_quote": s} for s in subjects], "claims": claims}
    return verify_payload(payload, Doc(text, list(page_offsets), list(ocr_pages)), kind=kind)


def test_grounded_current_and_past_roles_with_byte_offsets():
    v = run(BIO, [
        claim(evidence_quote="Howard Shelanski is the Administrator of the Office of Information and Regulatory "
              "Affairs", organization="Office of Information and Regulatory Affairs", title="Administrator",
              current=True),
        claim(evidence_quote="From 2009 to 2011 he was Deputy Director for Antitrust at the Federal Trade "
              "Commission", organization="Federal Trade Commission", title="Deputy Director for Antitrust",
              start_year="2009", end_year="2011", current=False),
    ])
    assert [c["verified"] for c in v["claims"]] == [True, True]
    s = v["subjects"][0]["loc"]
    assert BIO.encode()[s.start:s.end] == b"Howard Shelanski"


def test_value_outside_evidence_or_quote_not_in_text_is_rejected():
    v = run(BIO, [
        claim(evidence_quote="he was Deputy Director for Antitrust", organization="Federal Trade Commission",
              current=False),
        claim(evidence_quote="He was Chief Economist at the FCC", organization="FCC", current=False),
        claim(evidence_quote="Administrator of the Office of Information", organization="OIRA", current=True),
    ])
    assert v["claims"][0]["reasons"] == ["organization_not_in_evidence"]
    assert "evidence_quote_not_in_text" in v["claims"][1]["reasons"]
    assert v["claims"][2]["reasons"] == ["organization_not_in_evidence"]  # no acronym expansion


def test_whitespace_and_nfkc_collapse_but_case_must_match_text():
    text = "Jane Q. Doe\nserved   as Director,\nOffice of Fiscal Affairs (2010–2014)."
    v = run(text, [claim(evidence_quote="served as Director, Office of Fiscal Affairs (2010–2014)",
                         organization="Office of Fiscal Affairs", title="Director", start_year="2010",
                         end_year="2014", current=False)], subjects=("Jane Q. Doe",))
    assert v["claims"][0]["verified"]
    v = run(text, [claim(evidence_quote="SERVED AS DIRECTOR", title="Director", current=False)],
            subjects=("Jane Q. Doe",))
    assert "evidence_quote_not_in_text" in v["claims"][0]["reasons"]


def test_past_role_needs_cue_or_year_in_sentence():
    text = "Jane Doe. Acme Corporation, Vice President. She is a member of the bar."
    v = run(text, [claim(evidence_quote="Acme Corporation, Vice President", organization="Acme Corporation",
                         title="Vice President", current=False)], subjects=("Jane Doe",))
    assert v["claims"][0]["reasons"] == ["past_role_without_cue_or_year"]


def test_ocr_repair_only_on_ocr_pages_and_flagged():
    page1 = "Witness Name: Maria Llorente\n"
    page2 = "Position: Acting Assistant Under secretany for Heatth\n"
    text = page1 + page2
    offsets = [0, len(page1.encode())]
    c = claim(evidence_quote="Acting Assistant Under Secretary for Health", title="Acting Assistant Under Secretary for Health",
              current=True)
    native = run(text, [c], subjects=("Maria Llorente",), kind="ttf", page_offsets=offsets)
    assert "evidence_quote_not_in_text" in native["claims"][0]["reasons"]
    ocr = run(text, [c], subjects=("Maria Llorente",), kind="ttf", page_offsets=offsets, ocr_pages=(2,))
    got = ocr["claims"][0]
    assert got["verified"] and got["loc"].ocr_repaired and got["loc"].on_ocr_page
    assert text.encode()[got["loc"].start:got["loc"].end].startswith(b"Acting Assistant")


def test_ttf_only_types_rejected_on_biography_and_subject_must_ground():
    v = run(BIO, [claim(type="fiduciary", evidence_quote="Federal Trade Commission",
                        organization="Federal Trade Commission", current=True)])
    assert "ttf_only_type_on_biography" in v["claims"][0]["reasons"]
    v = run(BIO, [claim(evidence_quote="Administrator", title="Administrator", current=True)],
            subjects=("Hugh Halpern",))
    assert "subject_not_grounded" in v["claims"][0]["reasons"]


def test_multibyte_offsets_are_bytes():
    text = "José Álvarez is Director at Café Institute."
    v = run(text, [claim(evidence_quote="Director at Café Institute", organization="Café Institute",
                         title="Director", current=True)], subjects=("José Álvarez",))
    loc = v["claims"][0]["loc"]
    assert text.encode()[loc.start:loc.end].decode() == "Director at Café Institute"


def test_degree_levels_and_closed_schema():
    assert [degree_level(x) for x in ("J.D.", "Ph.D.", "B.A.", "M.P.P.", "M.D.", "certificate")] == [
        "law", "doctorate", "bachelor", "master", "medical", "other"]
    types = OUTPUT_SCHEMA["properties"]["claims"]["items"]["properties"]["type"]["enum"]
    assert not {"contact", "birth_date", "family", "health"} & set(types)
    assert all("{" not in p or "DOCUMENT TEXT" in p for p in PROMPTS.values())


def test_attach_job_reuses_shared_name_steps_verbatim_and_cues_find_career_lines():
    from pathlib import Path

    from congress_docmeta.witness_claims.attach import REPO, SHARED_STEPS, ordered_steps
    from congress_docmeta.witness_claims.cues import cue_roles

    steps = {s["name"]: s["sql"] for s in ordered_steps()}
    for name, path in SHARED_STEPS:
        assert steps[name] == (REPO / "model" / "sql" / path).read_text()
    names = [s["name"] for s in ordered_steps()]
    assert names.index("selected_appearance_records") < names.index("appearance_people") < names.index("dispositions")
    assert Path(REPO / "model" / "sql" / "appearance-people.sql").is_file()
    found = cue_roles("She joined the Brookings Institution in 2004.\n2001-2004 Analyst, Acme Corp\nShe likes tea.")
    assert [bool(r["organizations"]) for r in found] == [True, False] and len(found) == 2

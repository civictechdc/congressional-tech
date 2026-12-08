"""Comprehensive Slice-2 hardening tests for `congress_docmeta.witness_claims`.

Covers:
(a) Model policy & `run.py` zero-Opus / Gemini (`agy_cli`) + optional Codex config
(b) `inputs.py` non-`-TTF-` disclosure inclusion + `>=10pp` bounded packet slicing (`packet.py`)
(c) `pypdf` AcroForm text/checkbox/radio extraction + `.pdf.gz` SHA-256 verification + post-widget N/A short-circuit
(d) Rule XI `federal_grant_contract` / `foreign_gov_payment` + `signature_date` + all 3 WIT-R Slice-2 fixes
(e) 4-layer deterministic PII scrubber + domain negative-list allowlist + 0% page-leak assertion gate
(f) AST import-hygiene test proving zero `fitz`/`pymupdf` imports and zero Claude Opus model IDs
"""

from __future__ import annotations

import ast
import gzip
import hashlib
import io
import json
from pathlib import Path
from unittest.mock import patch

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from congress_docmeta.witness_claims import acroform, claims as claims_mod, inputs, packet, pii, run as run_mod, schema, verify


def _make_claim(**kw):
    base = {
        "type": "employment",
        "subject_index": 0,
        "evidence_quote": "",
        "organization": None,
        "parent_body": None,
        "title": None,
        "field": None,
        "start_year": None,
        "end_year": None,
        "year": None,
        "date_scope": None,
        "current": None,
        "value": None,
        "recipient_entity": None,
        "foreign_entity": None,
        "amount_raw": None,
        "fiscal_years": None,
        "grant_or_contract_type": None,
    }
    return base | kw


def _build_acroform_pdf(
    *,
    text_fields: dict[str, str],
    buttons: dict[str, tuple[str, str]] | None = None,
    include_sig: bool = False,
) -> bytes:
    """Create a real in-memory AcroForm PDF using `pypdf` (BSD-3-Clause) with text, button & sig widgets."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    annots = ArrayObject()
    fields = ArrayObject()
    y = 700.0

    for name, val in text_fields.items():
        widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/FT"): NameObject("/Tx"),
                NameObject("/T"): TextStringObject(name),
                NameObject("/V"): TextStringObject(val),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(50), FloatObject(y), FloatObject(500), FloatObject(y + 18)]
                ),
            }
        )
        ref = writer._add_object(widget)
        annots.append(ref)
        fields.append(ref)
        y -= 28.0

    for name, (v_state, as_state) in (buttons or {}).items():
        widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/FT"): NameObject("/Btn"),
                NameObject("/T"): TextStringObject(name),
                NameObject("/V"): NameObject(v_state),
                NameObject("/AS"): NameObject(as_state),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(50), FloatObject(y), FloatObject(64), FloatObject(y + 14)]
                ),
            }
        )
        ref = writer._add_object(widget)
        annots.append(ref)
        fields.append(ref)
        y -= 22.0

    if include_sig:
        sig_val = DictionaryObject({NameObject("/Type"): NameObject("/Sig")})
        sig_widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/FT"): NameObject("/Sig"),
                NameObject("/T"): TextStringObject("ENVELOPEID_TEST123456"),
                NameObject("/V"): sig_val,
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(50), FloatObject(50), FloatObject(200), FloatObject(80)]
                ),
            }
        )
        ref = writer._add_object(sig_widget)
        annots.append(ref)
        fields.append(ref)

    page[NameObject("/Annots")] = annots
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): fields, NameObject("/SigFlags"): NumberObject(0)}
    )
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# --- (a) Model-policy compliance (zero Opus, Gemini agy_cli + optional Codex) ---


def test_run_config_uses_gemini_agy_cli_and_forbids_claude_opus():
    assert "claude" not in run_mod.MODELS
    assert "gemini" in run_mod.MODELS
    assert run_mod.DEFAULT_FAMILIES == "gemini"
    assert run_mod.DEFAULT_GEMINI_MODEL == "gemini-4-neon-high"

    cfg_high = run_mod.config()
    assert cfg_high.provider_for("gemini") == "agy_cli"
    assert cfg_high.model_id_for("gemini") == "gemini-4-neon-high"
    assert cfg_high.claude_model is None
    assert cfg_high.stripped_prefix is True
    assert cfg_high.system_prompt is not None

    cfg_xhigh = run_mod.config(gemini_model="gemini-4-neon-xhigh")
    assert cfg_xhigh.model_id_for("gemini") == "gemini-4-neon-xhigh"
    assert cfg_xhigh.model_id_for("codex") == "gpt-6.2-sol:effort=medium"

    with pytest.raises(ValueError, match="Model policy violation"):
        run_mod.validate_model_policy(["claude"])
    with pytest.raises(ValueError, match="Model policy violation"):
        run_mod.validate_model_policy(["gemini"], gemini_model="claude-opus-5-5")
    with pytest.raises(ValueError, match="Model policy violation"):
        run_mod.validate_model_policy(["opus"])


# --- (b) Non-`-TTF-` filename inclusion & >=10pp bounded packet windowing ---


def test_population_sql_includes_non_ttf_filename_disclosures(tmp_path: Path):
    assert "LIKE '%-TTF-%'" not in inputs.POPULATION_SQL

    detail = pa.table(
        {
            "link_key": [bytes.fromhex("01" * 16), bytes.fromhex("02" * 16), bytes.fromhex("03" * 16)],
            "saved_body": [bytes.fromhex("aa" * 32), bytes.fromhex("bb" * 32), bytes.fromhex("cc" * 32)],
            "filename": [
                "HHRG-118-JU00-TTF-SmithJ-20240110.pdf",
                "witness_disclosure_2024_custom_name.pdf",  # No '-TTF-' tag!
                "HHRG-118-JU00-Bio-SmithJ-20240110.pdf",
            ],
            "congress": [118, 118, 118],
            "document_date": ["2024-01-10", "2024-01-10", "2024-01-10"],
            "witness_keys": [["w1"], ["w2"], ["w1"]],
            "document_kind": [["testimony-disclosure"], ["testimony-disclosure"], ["witness-biography"]],
            "format": ["pdf", "pdf", "pdf"],
            "hidden": [False, False, False],
        }
    )
    witnesses = pa.table(
        {
            "witness_key": ["w1", "w2"],
            "person_key": ["p1", "p2"],
            "name": ["Jane Smith", "John Doe"],
            "bioguide_id": pa.array([None, None], type=pa.string()),
            "matched_bioguide_id": pa.array([None, None], type=pa.string()),
        }
    )
    people = pa.table(
        {
            "person_key": ["p1", "p2"],
            "name": ["Jane Smith", "John Doe"],
            "bioguide_id": pa.array([None, None], type=pa.string()),
        }
    )
    pq.write_table(detail, tmp_path / "detail.parquet")
    pq.write_table(witnesses, tmp_path / "witnesses.parquet")
    pq.write_table(people, tmp_path / "people.parquet")

    rows = inputs.population(tmp_path).to_pylist()
    fnames = {r["filename"]: r["kind"] for r in rows}
    assert fnames == {
        "HHRG-118-JU00-TTF-SmithJ-20240110.pdf": "ttf",
        "witness_disclosure_2024_custom_name.pdf": "ttf",
        "HHRG-118-JU00-Bio-SmithJ-20240110.pdf": "bio",
    }


def test_packet_slicing_isolates_bio_and_ttf_pages_with_exact_offsets():
    # Build a 22-page bundled packet: pages 1-16 testimony, 17-18 biography, 19-20 TTF, 21-22 appendix
    pages = []
    for p in range(1, 17):
        pages.append(
            f"Page {p}. Mr. Chairman and Ranking Member, thank you for the opportunity to testify "
            f"before members of the subcommittee on policy matter {p}.\n"
        )
    pages.append(
        "Curriculum Vitae and Witness Biography of Dr. Elena Vance. Education: Ph.D. Physics, MIT (2012). "
        "Professional Experience: Served as Chief Scientist at National Grid Lab.\n"
    )
    pages.append("Previously served on the Board of Directors of Clean Energy Alliance (2015-2020).\n")
    pages.append(
        "Truth in Testimony Disclosure Form\nRule XI, clause 2(g)(5)\nWitness Name: Elena Vance\n"
        "Position/Title: Chief Scientist\nAre you representing yourself or an organization?\n"
    )
    pages.append(
        "Please list any federal grants or contracts received in the past 36 months.\n"
        "Department of Energy Grant DE-SC0012345 $850,000 FY2024.\n"
    )
    pages.append("Appendix A: Chart of electricity prices.\n")
    pages.append("Appendix B: References.\n")

    offsets = []
    pos = 0
    for pg in pages:
        offsets.append(pos)
        pos += len(pg.encode("utf-8"))
    full_text = "".join(pages)

    bio_win = packet.slice_packet(full_text, offsets, ocr_pages=[17, 20], kind="bio")
    assert bio_win.windowed is True
    assert bio_win.window_reason == "genre_scored"
    assert 17 in bio_win.selected_original_pages
    assert len(bio_win.selected_original_pages) <= 6
    assert "Dr. Elena Vance" in bio_win.text
    # Page 17 was OCR'd -> its new 1-based page index in bio_win must be in bio_win.ocr_pages!
    new_idx_17 = bio_win.selected_original_pages.index(17) + 1
    assert new_idx_17 in bio_win.ocr_pages

    ttf_win = packet.slice_packet(full_text, offsets, ocr_pages=[19, 20], kind="ttf")
    assert ttf_win.windowed is True
    assert 19 in ttf_win.selected_original_pages
    assert 20 in ttf_win.selected_original_pages
    assert "DE-SC0012345" in ttf_win.text
    # Verify byte offsets decode cleanly
    doc = verify.Doc(ttf_win.text, ttf_win.page_offsets, ttf_win.ocr_pages)
    loc, err = doc.locate("Department of Energy Grant DE-SC0012345 $850,000 FY2024.")
    assert err is None and loc is not None and loc.on_ocr_page is True

    # Under-threshold (<10 pages) passes through untouched
    short_win = packet.slice_packet("Short bio text.", [0], [], kind="bio")
    assert short_win.windowed is False
    assert short_win.window_reason == "under_threshold"


# --- (c) pypdf AcroForm widget/checkbox recovery & post-widget N/A short-circuit ---


def test_acroform_recovers_filled_widgets_checkboxes_and_blocks_premature_na():
    pdf_bytes = _build_acroform_pdf(
        text_fields={
            "Witness Name": "Dr. Marcus Sterling",
            "Position/Title": "Principal Investigator",
            "Entity/Entities Representing": "Pacific Climate Lab",
            "Fiduciary": "None",
            "Federal Grants": "National Science Foundation Award DMS-2012345 — $1,250,000 (FY2023-FY2025)",
            "Foreign Payments": "None",
            "Date": "03/14/2025",
        },
        buttons={
            "Written Statement": ("/Yes", "/Yes"),
            "Curriculum Vitae": ("/Off", "/Off"),
        },
        include_sig=True,
    )
    # Simulate flattened body_text that DROPPED the filled widget grant text!
    flattened_bt = (
        "Truth in Testimony Disclosure Form\nRule XI, clause 2(g)(5)\n"
        "Witness Name:\nPosition/Title:\n"
        "Are you a fiduciary of any organization?\n"
        "Please list any federal grants or contracts received in the past 36 months.\n"
        "Please list any contracts, grants, or payments originating with a foreign government.\n"
        "False Statements Act\n"
    )

    # Fail-closed: MUST NEVER short-circuit before inspecting AcroForm!
    pre_check = acroform.is_explicit_na_disclosure(flattened_bt, None)
    assert pre_check.is_explicit_na is False
    assert pre_check.reason == "acroform_not_inspected"

    rep = acroform.extract_acroform(pdf_bytes, body_text=flattened_bt)
    assert rep.has_acroform is True
    assert rep.filled_text_fields == 7
    assert rep.checked_buttons == 1
    assert rep.unchecked_buttons == 1
    # Digital /Sig field ignored (7 text + 2 button = 9 non-sig fields, NOT 10)
    assert rep.non_signature_fields_total == 9
    assert rep.semantic_values["witness_name"] == "Dr. Marcus Sterling"
    assert rep.semantic_values["federal_grants"].startswith("National Science Foundation")
    assert rep.semantic_values["signature_date"] == "03/14/2025"
    assert any("federal_grants=" in m for m in rep.missing_from_body_text)
    assert "written_statement:Yes" in rep.checkbox_states_recovered

    # Post-widget N/A decision preserves the grant disclosure!
    na_filled = acroform.is_explicit_na_disclosure(flattened_bt, rep)
    assert na_filled.is_explicit_na is False
    assert na_filled.has_substantive_grant is True
    assert na_filled.reason == "acroform_has_substantive_disclosure"

    # Augmented text allows verbatim quote grounding of the recovered widget value
    aug_text, aug_offsets, augmented = acroform.augment_text_with_acroform(flattened_bt, [0], rep)
    assert augmented is True
    assert "[ACROFORM FIELDS]" in aug_text
    assert "$1,250,000" in aug_text


def test_acroform_explicit_na_short_circuits_cleanly_after_widget_check():
    na_pdf = _build_acroform_pdf(
        text_fields={
            "Witness Name": "Nancy L Rose",
            "Position/Title": "Professor of Economics",
            "Fiduciary": "No",
            "Federal Grants": "None",
            "Foreign Payments": "N/A",
            "Date": "June 23, 2026",
        },
        buttons={"Written Statement": ("/Yes", "/Yes")},
    )
    rep = acroform.extract_acroform(na_pdf)
    na = acroform.is_explicit_na_disclosure("Truth in Testimony Disclosure Form", rep)
    assert na.is_explicit_na is True
    assert na.acroform_checked is True
    assert na.reason == "acroform_explicit_na"


def test_fetch_pdf_bytes_verifies_sha256_and_refuses_git_repo_cache(tmp_path: Path):
    raw_pdf = b"%PDF-1.4\n%fake-pdf-body\n%%EOF\n"
    good_sha = hashlib.sha256(raw_pdf).hexdigest()
    gz_payload = gzip.compress(raw_pdf)

    class _FakeResp:
        def __init__(self, data: bytes):
            self._data = data

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen_headers: dict[str, str] = {}

    def fake_urlopen(req, timeout=30.0):
        seen_headers.update(dict(req.header_items()))
        return _FakeResp(gz_payload)

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        out = acroform.fetch_pdf_bytes(good_sha, cache_dir=tmp_path / "pdf_cache")
    assert out.is_file() and out.read_bytes() == raw_pdf
    assert "User-agent" in seen_headers or "User-Agent" in seen_headers

    # Mismatched SHA-256 raises ValueError
    bad_sha = "0" * 64
    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            acroform.fetch_pdf_bytes(bad_sha, cache_dir=tmp_path / "pdf_cache")

    # Caching inside a git repo (including git worktrees under /private/tmp) is ALWAYS refused
    import inspect
    assert "allow_cache_inside_tmp" not in inspect.signature(acroform.fetch_pdf_bytes).parameters
    repo_root = Path(__file__).resolve().parents[4]
    with pytest.raises(ValueError, match="Refusing to cache downloaded PDFs inside a git repository"):
        acroform.fetch_pdf_bytes(good_sha, cache_dir=repo_root / "tmp_bad_cache")


# --- (d) Rule XI grants/foreign payments, signature_date & all 3 WIT-R Slice-2 fixes ---


def test_rule_xi_federal_grant_foreign_payment_and_signature_date():
    ttf_text = (
        "Truth in Testimony Disclosure Form\n"
        "Witness Name: Dr. Priya Nair\n"
        "Federal Grants: National Institutes of Health grant R01-HL123456 to Meridian Bio Lab, $1,250,000, FY2022-FY2024.\n"
        "Foreign Payments: Ministry of Health of Singapore paid Meridian Bio Lab $75,000 in FY2023 under a research contract.\n"
        "Signature Date: 06/02/2025\n"
    )
    payload = {
        "document_type": "disclosure_form",
        "signature_date": "06/02/2025",
        "subjects": [{"name_quote": "Dr. Priya Nair"}],
        "claims": [
            _make_claim(
                type="federal_grant_contract",
                evidence_quote="National Institutes of Health grant R01-HL123456 to Meridian Bio Lab, $1,250,000, FY2022-FY2024.",
                organization="National Institutes of Health",
                recipient_entity="Meridian Bio Lab",
                value="R01-HL123456",
                amount_raw="$1,250,000",
                fiscal_years="FY2022-FY2024",
                grant_or_contract_type="grant",
            ),
            _make_claim(
                type="foreign_gov_payment",
                evidence_quote="Ministry of Health of Singapore paid Meridian Bio Lab $75,000 in FY2023 under a research contract.",
                foreign_entity="Ministry of Health of Singapore",
                recipient_entity="Meridian Bio Lab",
                amount_raw="$75,000",
                fiscal_years="FY2023",
                grant_or_contract_type="contract",
            ),
            # Negative placeholder "None" must be rejected!
            _make_claim(
                type="federal_grant_contract",
                evidence_quote="National Institutes of Health grant R01-HL123456 to Meridian Bio Lab, $1,250,000, FY2022-FY2024.",
                organization="None",
            ),
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(ttf_text, [0], []), kind="ttf")
    assert res["signature_date"]["grounded"] is True
    assert res["signature_date"]["iso"] == "2025-06-02"
    assert res["claims"][0]["verified"] is True
    assert res["claims"][0]["amount_usd"] == 1_250_000.0
    assert res["claims"][1]["verified"] is True
    assert res["claims"][1]["amount_usd"] == 75_000.0
    assert res["claims"][2]["verified"] is False
    assert "negative_placeholder_value" in res["claims"][2]["reasons"]

    # Reject Rule XI types on biographies
    bio_res = verify.verify_payload(payload, verify.Doc(ttf_text, [0], []), kind="bio")
    assert "ttf_only_type_on_biography" in bio_res["claims"][0]["reasons"]
    assert "ttf_only_type_on_biography" in bio_res["claims"][1]["reasons"]


def test_witr_fix1_subbody_fragments_require_parent_body():
    text = (
        "Jane Q. Doe served on the Executive Board of the National Association of State Secretaries. "
        "She chaired the Section on Securities Regulation of the Association of American Law Schools (2012-2013). "
        "He testified for Trustees and worked on Intelligence."
    )
    payload = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Jane Q. Doe"}],
        "claims": [
            # Standalone fragments without parent_body MUST fail
            _make_claim(
                evidence_quote="served on the Executive Board of the National Association of State Secretaries",
                organization="Executive Board",
                current=False,
            ),
            _make_claim(
                evidence_quote="He testified for Trustees and worked on Intelligence.",
                organization="Trustees",
                current=False,
            ),
            _make_claim(
                evidence_quote="He testified for Trustees and worked on Intelligence.",
                organization="Intelligence",
                current=False,
            ),
            _make_claim(
                evidence_quote="chaired the Section on Securities Regulation of the Association of American Law Schools (2012-2013)",
                organization="Section on Securities Regulation",
                title="chaired",
                start_year="2012",
                end_year="2013",
                current=False,
            ),
            # WITH grounded parent_body -> ACCEPTED!
            _make_claim(
                evidence_quote="served on the Executive Board of the National Association of State Secretaries",
                organization="Executive Board",
                parent_body="National Association of State Secretaries",
                current=False,
            ),
            _make_claim(
                evidence_quote="chaired the Section on Securities Regulation of the Association of American Law Schools (2012-2013)",
                organization="Section on Securities Regulation",
                parent_body="Association of American Law Schools",
                start_year="2012",
                end_year="2013",
                current=False,
            ),
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(text, [0], []), kind="bio")
    assert ["organization_subbody_fragment" in c["reasons"] for c in res["claims"][:4]] == [True, True, True, True]
    assert [c["verified"] for c in res["claims"][4:]] == [True, True]
    assert res["claims"][4]["normalized_parent_body"] == "National Association of State Secretaries"
    assert res["claims"][4]["normalized_value"] == "National Association of State Secretaries — Executive Board"
    assert verify.is_standalone_subbody_fragment("Program Committee", None) is True
    assert verify.is_standalone_subbody_fragment("Program Committee", "American Society of Virology") is False


def test_witr_fix2_dehyphenation_and_line_breaks_preserve_verbatim_span():
    text = (
        "Dr. Hannah Park holds a M.Ed. in Special Edu-\ncation from State University. "
        "She serves as Advisor at U.S.\nTreasury Department and on the U.S.-\nChina Economic Panel."
    )
    payload = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Dr. Hannah Park"}],
        "claims": [
            _make_claim(
                type="education",
                evidence_quote="holds a M.Ed. in Special Edu-\ncation from State University",
                organization="State University",
                title="M.Ed.",
                field="Special Edu-\ncation",
            ),
            _make_claim(
                type="employment",
                evidence_quote="serves as Advisor at U.S.\nTreasury Department",
                organization="U.S.\nTreasury Department",
                title="Advisor",
                current=True,
            ),
            _make_claim(
                type="employment",
                evidence_quote="serves as Advisor at U.S.\nTreasury Department and on the U.S.-\nChina Economic Panel",
                organization="U.S.-\nChina Economic Panel",
                current=True,
            ),
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(text, [0], []), kind="bio")
    assert all(c["verified"] for c in res["claims"])
    # Verbatim evidence span still matches raw text bytes!
    c0, c1, c2 = res["claims"]
    assert text.encode()[c0["loc"].start : c0["loc"].end].decode() == "holds a M.Ed. in Special Edu-\ncation from State University"
    assert c0["normalized_field"] == "Special Education"
    assert c1["normalized_organization"] == "U.S. Treasury Department"
    assert c1["normalized_value"] == "U.S. Treasury Department"
    assert c2["normalized_organization"] == "U.S.-China Economic Panel"


def test_witr_fix3_combined_multi_role_entry_span_vs_role_exact():
    text = (
        "Carla Silvas\n"
        "2007 - 2009 Chief of Staff; Deputy Director, Office of Energy Policy\n"
        "Council Member, Vice Chairwoman, and Chairwoman 2021 to present, Shivwits Band Council\n"
        "2014 - 2018 Senior Policy Analyst, Western Water Institute\n"
    )
    payload = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Carla Silvas"}],
        "claims": [
            # Even if model labels it role_exact, deterministic verifier downgrades combined multi-role entry!
            _make_claim(
                evidence_quote="2007 - 2009 Chief of Staff; Deputy Director, Office of Energy Policy",
                organization="Office of Energy Policy",
                title="Deputy Director",
                start_year="2007",
                end_year="2009",
                date_scope="role_exact",
                current=False,
            ),
            _make_claim(
                evidence_quote="Council Member, Vice Chairwoman, and Chairwoman 2021 to present, Shivwits Band Council",
                organization="Shivwits Band Council",
                title="Chairwoman",
                start_year="2021",
                date_scope=None,
                current=True,
            ),
            _make_claim(
                evidence_quote="2014 - 2018 Senior Policy Analyst, Western Water Institute",
                organization="Western Water Institute",
                title="Senior Policy Analyst",
                start_year="2014",
                end_year="2018",
                date_scope="role_exact",
                current=False,
            ),
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(text, [0], []), kind="bio")
    assert all(c["verified"] for c in res["claims"])
    assert res["claims"][0]["date_scope"] == "entry_span"
    assert res["claims"][1]["date_scope"] == "entry_span"
    assert res["claims"][2]["date_scope"] == "role_exact"


# --- (e) 4-layer deterministic PII scrubber, domain negative-list & 0% page-leak gate ---


def test_pii_scrubber_achieves_zero_page_leak_and_preserves_domain_allowlist():
    adversarial_page_1 = (
        "BIOGRAPHY OF JORDAN RIVERA\n"
        "Email: jrivera.personal@gmail.com | Work: jordan.rivera@meridian.org\n"
        "Phone: (202) 555-0194 (c) | Home: 703-555-0148 | Intl: +44 20 7946 0958\n"
        "Home Address: 1428 Maple Crest Drive, Apt 4B, Bethesda, MD 20814-1234\n"
        "Mailing: P.O. Box 4821, Arlington, VA 22204\n"
        "DOB: March 14, 1978 | SSN: 123-45-6789\n"
    )
    adversarial_page_2 = (
        "CAREER & GRANTS\n"
        "Served as Principal Investigator (2008-2014) in CA-12 under NIH Grant R01-HL123456 "
        "and DOE Award DE-SC0012345 totaling $2,450,000. Testified on H.R. 1234 and S. 567 "
        "(Pub. L. 117-58, 52 U.S.C. 30111, 112 S. Ct. 1234). Organization EIN 12-3456789. ORCID: 0000-0002-1825-0097.\n"
        "Address:\nAlaska Department of Fish and Game\n"
    )
    full = adversarial_page_1 + adversarial_page_2
    offsets = [0, len(adversarial_page_1.encode("utf-8"))]

    scrub_res, new_offsets = pii.scrub_document(full, offsets)
    assert scrub_res.redacted is True
    audit = pii.assert_zero_page_pii_leak(scrub_res.scrubbed_text, new_offsets)
    assert audit["passed"] is True
    assert audit["pages_with_leak"] == []

    # Zero sensitive PII tokens survive
    for secret in (
        "jrivera.personal@gmail.com",
        "jordan.rivera@meridian.org",
        "555-0194",
        "555-0148",
        "7946 0958",
        "1428 Maple Crest Drive",
        "20814-1234",
        "P.O. Box 4821",
        "22204",
        "March 14, 1978",
        "123-45-6789",
    ):
        assert secret not in scrub_res.scrubbed_text

    # Domain negative-list tokens are 100% preserved (MathEd-PII protection)
    for keep in (
        "2008-2014",
        "CA-12",
        "R01-HL123456",
        "DE-SC0012345",
        "$2,450,000",
        "H.R. 1234",
        "S. 567",
        "Pub. L. 117-58",
        "52 U.S.C. 30111",
        "112 S. Ct. 1234",
        "Alaska Department of Fish and Game",
        "12-3456789",
        "0000-0002-1825-0097",
    ):
        assert keep in scrub_res.scrubbed_text


def test_verify_and_claims_enforce_public_pii_gate_while_preserving_internal_dedupe(tmp_path: Path):
    text = (
        "Jordan Rivera is Director at Acme Lab in Bethesda, MD.\n"
        "Work email: jrivera@brookings.edu | Personal: jordan.personal@gmail.com | Cell: (202) 555-0199\n"
        "Home: 1428 Maple Crest Drive, Bethesda, MD 20814 | ORCID: 0000-0002-1825-0097\n"
        "Admitted to the Maryland State Bar in 2011."
    )
    # 1. Input text is NOT pre-scrubbed before extraction/verification!
    prep = run_mod.prepare_document(text, [0], [], kind="bio")
    assert prep.text == text
    assert "jrivera@brookings.edu" in prep.text
    assert "jordan.personal@gmail.com" in prep.text

    # 2. Internal-only dedupe signals capture institutional email domains, keyed HMACs, city/state, ORCID, bar & years
    hmac_key = pii.load_or_create_internal_hmac_key(tmp_path / "enclave_keys")
    sig = pii.extract_internal_dedupe_signals(
        text, body_sha="a" * 64, hmac_key=hmac_key, witness_key="wk-1", kind="bio"
    )
    assert sig["audience"] == "internal_evidence_only"
    # Work domain kept; consumer gmail.com NEVER stored as raw email or work domain!
    assert sig["work_email_domains"] == ["brookings.edu"]
    assert sig["has_consumer_email"] is True
    assert len(sig["email_hmacs"]) == 2
    assert len(sig["phone_hmacs"]) == 1
    assert len(sig["address_hmacs"]) >= 1
    assert "Bethesda, MD" in sig["work_city_states"]
    assert sig["orcids"] == ["0000-0002-1825-0097"]
    assert any("Maryland State Bar" in b for b in sig["bar_admissions"])
    assert 2011 in sig["career_years"]
    # Zero plaintext personal phone/email/street inside the internal signal dict!
    sig_json = json.dumps(sig)
    for raw_secret in ("jordan.personal@gmail.com", "jrivera@brookings.edu", "555-0199", "1428 Maple Crest Drive"):
        assert raw_secret not in sig_json

    # 3. Verify rejects any claim that quotes raw PII (`pii_leak_detected`)
    payload = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Jordan Rivera"}],
        "claims": [
            _make_claim(
                evidence_quote="Work email: jrivera@brookings.edu | Personal: jordan.personal@gmail.com",
                organization="Acme Lab",
                title="Director",
                current=True,
            )
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(text, [0], []), kind="bio")
    assert res["claims"][0]["verified"] is False
    assert "pii_leak_detected" in res["claims"][0]["reasons"]
    assert res["pii_leaks_detected"] == 1

    # 4. Public export boundary scrubs & enforces 0% document-level PII leakage
    dirty_public_candidate = [
        {
            "body_sha": "a" * 64,
            "evidence_quote": "Jordan Rivera is Director at Acme Lab. Contact jordan.personal@gmail.com or (202) 555-0199.",
            "value": "Acme Lab",
            "normalized_value": "Acme Lab",
        }
    ]
    cleaned, pub_audit = pii.export_public_records(dirty_public_candidate)
    assert pub_audit["passed"] is True
    assert pub_audit["total_leaks"] == 0
    assert "jordan.personal@gmail.com" not in cleaned[0]["evidence_quote"]
    assert "555-0199" not in cleaned[0]["evidence_quote"]
    assert "Acme Lab" in cleaned[0]["evidence_quote"]

    # 5. Layer 4 audience marking on claims.build() + build_public_export()
    sha = "a" * 64
    (tmp_path / "inputs").mkdir()
    (tmp_path / "runs").mkdir()
    (tmp_path / "inputs" / "selection.json").write_text(
        json.dumps([{"body_sha": sha, "link_key": "lk1", "kind": "bio", "split": "canary"}])
    )
    pq.write_table(
        pa.table(
            {
                "body_sha": [sha],
                "text": [text],
                "page_offsets": [[0]],
                "ocr_pages": [[]],
                "text_sha256": [hashlib.sha256(text.encode()).hexdigest()],
            }
        ),
        tmp_path / "inputs" / "texts.parquet",
    )
    completion = {
        "body_sha": sha,
        "family": "gemini",
        "model_id": "gemini-4-neon-high",
        "ok": True,
        "error": None,
        "input_prescrubbed": False,
        "prepared_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "parsed": {
            "document_type": "biography",
            "signature_date": None,
            "subjects": [{"name_quote": "Jordan Rivera"}],
            "claims": [
                _make_claim(
                    evidence_quote="Jordan Rivera is Director at Acme Lab in Bethesda, MD.",
                    organization="Acme Lab",
                    title="Director",
                    current=True,
                )
            ],
        },
    }
    (tmp_path / "runs" / "completions-v3.jsonl").write_text(json.dumps(completion) + "\n")
    claims_tbl, subj_tbl = claims_mod.build("v3", tmp_path)
    c_rows = claims_tbl.to_pylist()
    assert len(c_rows) == 1
    assert c_rows[0]["verified"] is True
    assert c_rows[0]["audience"] == "internal_evidence_only"
    assert c_rows[0]["normalized_value"] == "Acme Lab"
    assert subj_tbl.num_rows == 1

    pub_c, pub_s, gate = claims_mod.build_public_export(claims_tbl, subj_tbl)
    assert gate["passed"] is True
    assert pub_c.num_rows == 1 and pub_c.to_pylist()[0]["audience"] == "public"
    assert pub_s.num_rows == 1 and pub_s.to_pylist()[0]["audience"] == "public"


# --- (f) AST import & model hygiene guard (ZERO fitz/pymupdf AGPL, ZERO Claude Opus) ---


def test_witness_claims_zero_agpl_fitz_imports_and_zero_opus_models():
    pkg_dir = Path(verify.__file__).resolve().parent
    py_files = sorted(pkg_dir.glob("*.py"))
    assert len(py_files) >= 10

    forbidden_modules = {"fitz", "pymupdf"}
    for path in py_files:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0].lower()
                    assert top not in forbidden_modules, f"AGPL import {alias.name!r} in {path.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    top = node.module.split(".")[0].lower()
                    assert top not in forbidden_modules, f"AGPL from-import {node.module!r} in {path.name}"
            elif isinstance(node, ast.Call):
                # Catch dynamic importlib.import_module("fitz") or __import__("pymupdf")
                if isinstance(node.func, ast.Name) and node.func.id == "__import__":
                    if node.args and isinstance(node.args[0], ast.Constant):
                        assert str(node.args[0].value).lower() not in forbidden_modules
                if isinstance(node.func, ast.Attribute) and node.func.attr == "import_module":
                    if node.args and isinstance(node.args[0], ast.Constant):
                        assert str(node.args[0].value).lower() not in forbidden_modules

        # Ensure zero Claude Opus model strings in non-docstring code
        assert "claude-opus-5-5" not in src or path.name == "run.py"
        if path.name == "run.py":
            # In run.py, "claude-opus-5-5" may appear only in module docstring warning, never as a value in MODELS
            for fam, (model_id, _) in run_mod.MODELS.items():
                assert "claude" not in fam.lower()
                assert "opus" not in model_id.lower()
                assert "claude" not in model_id.lower()


# --- Round-1 Blind Review Regression Tests (P0-1..P0-3, P1-1..P1-7, P2) ---


def test_p0_1_allowlist_partial_overlap_cannot_shield_real_pii():
    attack = (
        "Grant: john.doe@gmail.com\n"
        "Contact S. 202-555-0194\n"
        "M.S. 202-555-0194\n"
        "Project 123-45-6789\n"
        "1428 S. Oak Street, Apt S 4\n"
        "Legitimate: NIH Grant R01-HL123456, S. 567, H.R. 1234, EIN 12-3456789, 112 S. Ct. 1234, $2,450,000, 2008-2014."
    )
    res = pii.scrub_text(attack)
    for leaked in (
        "john.doe@gmail.com",
        "202-555-0194",
        "123-45-6789",
        "1428 S. Oak Street",
    ):
        assert leaked not in res.scrubbed_text, f"P0-1 allowlist bypass leaked {leaked!r}: {res.scrubbed_text}"
    for preserved in ("R01-HL123456", "S. 567", "H.R. 1234", "12-3456789", "112 S. Ct. 1234", "$2,450,000", "2008-2014"):
        assert preserved in res.scrubbed_text
    assert pii.assert_zero_page_pii_leak(res.scrubbed_text)["passed"] is True


def test_p0_2_extended_address_pob_full_state_phone_and_dob_coverage():
    adversarial = (
        "400 5th Ave\n"
        "100 1st Parkway\n"
        "250 3rd Avenue South\n"
        "400 5th Street, 8th Floor\n"
        "1428 Silver Oak Court\n"
        "123-45 Queens Boulevard\n"
        "Portland, Oregon 97204-1234\n"
        "Sacramento, California 95814\n"
        "Post Office Box 1234\n"
        "POB 4821\n"
        "Home Address:\n1428 4th Street\n"
        "Tel: 202/555-0194 | Mobile: +1(202)555-0194 | Intl: +442079460958\n"
        "DOB: 14 March 1978 | DOB: 03.14.1978 | Date of Birth: 1978/03/14\n"
        "Safe: 4th U.S. Circuit Court | Address:\nAlaska Department of Fish and Game\n"
    )
    res = pii.scrub_text(adversarial)
    for secret in (
        "400 5th Ave",
        "100 1st Parkway",
        "250 3rd Avenue South",
        "8th Floor",
        "1428 Silver Oak Court",
        "123-45 Queens Boulevard",
        "97204-1234",
        "95814",
        "Post Office Box 1234",
        "POB 4821",
        "1428 4th Street",
        "202/555-0194",
        "555-0194",
        "+442079460958",
        "14 March 1978",
        "03.14.1978",
        "1978/03/14",
    ):
        assert secret not in res.scrubbed_text, f"P0-2 leaked {secret!r}: {res.scrubbed_text}"
    assert "4th U.S. Circuit Court" in res.scrubbed_text
    assert "Alaska Department of Fish and Game" in res.scrubbed_text
    assert pii.assert_zero_page_pii_leak(res.scrubbed_text)["passed"] is True


def test_p0_3_fill_and_sign_empty_widgets_never_false_short_circuit():
    # Mirrors real canary b6fcede719: Adobe Fill-&-Sign leaves template disclosure widgets empty!
    pdf_bytes = _build_acroform_pdf(
        text_fields={
            "Hearing": "Title",
            "Witness Name": "",
            "Fiduciary": "",
            "Federal Grants": "",
            "Foreign Payments": "",
        }
    )
    body_text = (
        "Truth in Testimony Disclosure Form\n"
        "Are you a fiduciary—including, but not limited to, a director, officer, advisor, or resident agent—of any "
        "organization or entity that has an interest in the subject matter of the hearing? If so, please list the name of "
        "the organization(s) or entities.\n"
        "I am a senior advisor to Broadspan Capital, which is an investment bank.\n"
        "*Rule XI, clause 2(g)(5)\n"
    )
    rep = acroform.extract_acroform(pdf_bytes, body_text=body_text)
    assert rep.has_acroform is True and rep.filled_text_fields <= 1
    na = acroform.is_explicit_na_disclosure(body_text, rep)
    assert na.is_explicit_na is False
    assert na.has_substantive_fiduciary is True

    # Even with filled header widgets, blank (non-explicit) grant/foreign boxes must fail closed!
    blank_disclosure_pdf = _build_acroform_pdf(
        text_fields={
            "Witness Name": "Jane Doe",
            "Position/Title": "Director",
            "Fiduciary": "",
            "Federal Grants": "",
            "Foreign Payments": "",
        }
    )
    rep2 = acroform.extract_acroform(blank_disclosure_pdf)
    na2 = acroform.is_explicit_na_disclosure("Truth in Testimony Disclosure Form", rep2)
    assert na2.is_explicit_na is False

    # Filled explicit-N/A AcroForm whose pdftotext emits header widget values after the fiduciary prompt
    # STILL short-circuits cleanly, whereas extra unlisted content-stream text blocks short-circuiting!
    explicit_na_pdf = _build_acroform_pdf(
        text_fields={
            "Committee": "Judiciary",
            "Witness Name": "Nancy L Rose",
            "Position/Title": "Professor of Economics",
            "Fiduciary": "No",
            "Federal Grants": "None",
            "Foreign Payments": "None",
        }
    )
    rep3 = acroform.extract_acroform(explicit_na_pdf)
    reordered_bt = (
        "Truth in Testimony Disclosure Form\n"
        "Are you a fiduciary—including a director or advisor—of any organization(s) or entities.\n"
        "Judiciary\nNancy L Rose\nProfessor of Economics\nNo\n"
        "Please list any federal grants or contracts received in the past 36 months. Include the source and amount of each grant or contract.\nNone\n"
        "Please list any contracts, grants, or payments originating with a foreign government. Include the source and amount of each payment.\nNone\n"
        "False Statements Act\n"
    )
    assert acroform.is_explicit_na_disclosure(reordered_bt, rep3).is_explicit_na is True
    hybrid_bt = reordered_bt.replace("No\n", "No\nSenior Advisor to Broadspan Capital\n", 1)
    assert acroform.is_explicit_na_disclosure(hybrid_bt, rep3).is_explicit_na is False


def test_p1_1_multirow_acroform_tables_and_repeatable_disclosures_preserved():
    # Mirrors real canary 1f4eb64d8c (Lockheed Martin multi-row federal grants + foreign payments)
    pdf_bytes = _build_acroform_pdf(
        text_fields={
            "Witness name": "Gregory M. Ulmer",
            "PositionTitle": "Executive Vice President, Lockheed Martin Aeronautics",
            "Federal agencyRow1": "U.S. Navy",
            "Federal grant contractRow1": "N00019-19-G-0008",
            "Dollar valueRow1": "3,716,538",
            "Federal agencyRow2": "U.S. Air Force",
            "Federal grant contractRow2": "FA8615-20-C-6001",
            "Dollar valueRow2": "1,989,843",
            "Foreign governmentRow1": "AUSTRALIAN GOV DEPT OF DEFENCE",
            "Dollar valueRow1_2": "530,212,325",
        }
    )
    rep = acroform.extract_acroform(pdf_bytes)
    assert len(rep.table_rows) == 3
    block = acroform.render_acroform_block(rep)
    for expected in ("U.S. Navy", "3,716,538", "U.S. Air Force", "1,989,843", "AUSTRALIAN GOV DEPT OF DEFENCE", "530,212,325"):
        assert expected in block
    na = acroform.is_explicit_na_disclosure("", rep)
    assert na.is_explicit_na is False
    assert na.has_substantive_grant is True
    assert na.has_substantive_foreign is True


def test_p1_2_document_type_other_and_non_disclosure_ttf_only_rejected():
    text = "Jane Doe is Director at Acme Institute. Federal Grants: NSF Award $500,000 FY2024."
    payload_other = {
        "document_type": "other",
        "signature_date": None,
        "subjects": [{"name_quote": "Jane Doe"}],
        "claims": [
            _make_claim(
                evidence_quote="Jane Doe is Director at Acme Institute.",
                organization="Acme Institute",
                title="Director",
                current=True,
            )
        ],
    }
    res_other = verify.verify_payload(payload_other, verify.Doc(text, [0], []), kind="bio")
    assert res_other["claims"][0]["verified"] is False
    assert "document_type_other" in res_other["claims"][0]["reasons"]

    payload_bio_grant = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Jane Doe"}],
        "claims": [
            _make_claim(
                type="federal_grant_contract",
                evidence_quote="Federal Grants: NSF Award $500,000 FY2024.",
                organization="NSF",
                amount_raw="$500,000",
                fiscal_years="FY2024",
            )
        ],
    }
    res_bio_grant = verify.verify_payload(payload_bio_grant, verify.Doc(text, [0], []), kind="ttf")
    assert res_bio_grant["claims"][0]["verified"] is False
    assert "ttf_only_type_non_disclosure_doc" in res_bio_grant["claims"][0]["reasons"]


def test_p1_3_dehyphenation_fixes_routine_wrapped_words_and_keeps_explicit_compounds():
    cases = {
        "Pre-\nsident": "President",
        "Pro-\ngram": "Program",
        "Re-\nsearch": "Research",
        "Ex-\necutive": "Executive",
        "Inter-\nnational": "International",
        "Trans-\nportation": "Transportation",
        "Co-\nmmittee": "Committee",
        "Sub-\ncommittee": "Subcommittee",
        "Special Edu-\ncation": "Special Education",
        "co-\nchair": "co-chair",
        "non-\nprofit": "non-profit",
        "vice-\npresident": "vice-president",
        "U.S.-\nChina": "U.S.-China",
    }
    for raw, want in cases.items():
        assert verify.normalize_join_value(raw) == want


def test_p1_4_claims_sha_mismatch_raises_and_qualify_handles_gemini_only(tmp_path: Path):
    sha = "b" * 64
    (tmp_path / "inputs").mkdir()
    (tmp_path / "runs").mkdir()
    (tmp_path / "inputs" / "selection.json").write_text(
        json.dumps([{"body_sha": sha, "link_key": "lk1", "kind": "bio", "split": "canary"}])
    )
    pq.write_table(
        pa.table(
            {
                "body_sha": [sha],
                "text": ["Jane Doe is Director at Acme Lab."],
                "page_offsets": [[0]],
                "ocr_pages": [[]],
                "text_sha256": [hashlib.sha256(b"Jane Doe is Director at Acme Lab.").hexdigest()],
            }
        ),
        tmp_path / "inputs" / "texts.parquet",
    )
    (tmp_path / "runs" / "completions-v3.jsonl").write_text(
        json.dumps(
            {
                "body_sha": sha,
                "family": "gemini",
                "model_id": "gemini-4-neon-high",
                "ok": True,
                "error": None,
                "prepared_text_sha256": "deadbeef" * 8,  # Wrong SHA!
                "parsed": {"document_type": "biography", "signature_date": None, "subjects": [], "claims": []},
            }
        )
        + "\n"
    )
    with pytest.raises(ValueError, match="Prepared text SHA mismatch"):
        claims_mod.build("v3", tmp_path)

    # Confirm attach.sql wires normalized_parent_body & normalized_organization (P1-5)
    attach_sql_text = (Path(verify.__file__).resolve().parent / "attach.sql").read_text()
    assert "normalized_parent_body" in attach_sql_text
    assert "normalized_organization" in attach_sql_text


def test_p1_6_radio_precedence_and_non_ocr_synthetic_acroform_page():
    # Explicit state `/Choice2` or `/Non-governmental` MUST win even when widget_index_in_group == 0!
    chk, val = acroform._resolve_button_semantic(
        "entity_type", "Entity Type", "/Non-governmental", "/Non-governmental", (), 0, 2, None
    )
    assert chk is True and val == "Non-governmental"
    chk2, val2 = acroform._resolve_button_semantic(
        "representation", "Representation", "/Choice2", "/Choice2", (), 0, 2, None
    )
    assert chk2 is True and val2 == "Organization"

    # Synthetic non-OCR page prevents digital AcroForm quotes from inheriting on_ocr_page=True
    pdf_bytes = _build_acroform_pdf(
        text_fields={"Witness Name": "Ada Lovelace", "Federal Grants": "DOE Award $250,000 FY2024"}
    )
    rep = acroform.extract_acroform(pdf_bytes)
    p1 = "OCR Page 1 text\n"
    p2 = "OCR Page 2 text\n"
    aug_text, aug_offsets, augmented = acroform.augment_text_with_acroform(p1 + p2, [0, len(p1.encode())], rep)
    assert augmented is True
    assert len(aug_offsets) == 3  # Synthetic page 3 for [ACROFORM FIELDS]
    doc = verify.Doc(aug_text, aug_offsets, ocr_pages=[1, 2])
    loc, err = doc.locate("DOE Award $250,000 FY2024")
    assert err is None and loc is not None
    assert loc.on_ocr_page is False


def test_p1_7_abbreviated_end_years_non_usd_currency_sig_dates_and_ceo_role_exact():
    text = (
        "Dr. Richard Painter\n"
        "2007-10 Chair, Midwest Energy Lab\n"
        "1994–97 Co-Director, Law and Entrepreneurship Center\n"
        "2015-2020 Chief Executive Officer, Acme Bio Corp\n"
    )
    payload = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Dr. Richard Painter"}],
        "claims": [
            _make_claim(
                evidence_quote="2007-10 Chair, Midwest Energy Lab",
                organization="Midwest Energy Lab",
                title="Chair",
                start_year="2007",
                end_year="2010",
                current=False,
            ),
            _make_claim(
                evidence_quote="1994–97 Co-Director, Law and Entrepreneurship Center",
                organization="Law and Entrepreneurship Center",
                title="Co-Director",
                start_year="1994",
                end_year="1997",
                current=False,
            ),
            _make_claim(
                evidence_quote="2015-2020 Chief Executive Officer, Acme Bio Corp",
                organization="Acme Bio Corp",
                title="Chief Executive Officer",
                start_year="2015",
                end_year="2020",
                current=False,
            ),
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(text, [0], []), kind="bio")
    assert [c["verified"] for c in res["claims"]] == [True, True, True]
    assert res["claims"][2]["date_scope"] == "role_exact"

    # Non-USD currencies rejected in parse_amount_usd
    assert verify.parse_amount_usd("CAD $500,000") is None
    assert verify.parse_amount_usd("AUD $100,000") is None
    assert verify.parse_amount_usd("NZD $75,000") is None
    assert verify.parse_amount_usd("HK$50,000") is None
    assert verify.parse_amount_usd("SGD $10,000") is None
    assert verify.parse_amount_usd("$1,250,000") == 1_250_000.0

    # $0-only Rule XI grant rejected
    ttf_zero = "Truth in Testimony\nWitness Name: Jane Doe\nFederal Grants: NIH $0\n"
    res_zero = verify.verify_payload(
        {
            "document_type": "disclosure_form",
            "signature_date": None,
            "subjects": [{"name_quote": "Jane Doe"}],
            "claims": [
                _make_claim(
                    type="federal_grant_contract",
                    evidence_quote="Federal Grants: NIH $0",
                    organization="NIH",
                    amount_raw="$0",
                )
            ],
        },
        verify.Doc(ttf_zero, [0], []),
        kind="ttf",
    )
    assert res_zero["claims"][0]["verified"] is False
    assert "negative_placeholder_value" in res_zero["claims"][0]["reasons"]

    # Signature date parsing: abbreviated months, OCR comma spaces, YYYY/MM/DD
    assert verify.parse_signature_date_iso("Feb. 14, 2025") == "2025-02-14"
    assert verify.parse_signature_date_iso("May 25 , 2023") == "2023-05-25"
    assert verify.parse_signature_date_iso("2025/06/02") == "2025-06-02"


def test_p2_packet_descending_score_budget_schema_and_hmac_permissions(tmp_path: Path):
    # P2-1: High-scoring later page MUST NOT be truncated by a verbose lower-scoring earlier page!
    pages = ["Mr. Chairman testimony page.\n"] * 12
    pages[1] = "Biography summary. " + ("x" * 1500) + "\n"  # lower-scoring early bio page (score ~1.2..5)
    pages[10] = (
        "Truth in Testimony Disclosure Form\nRule XI, clause 2(g)(5)\n"
        "Federal grants or contracts: DOE Award DE-SC0012345 $950,000\n"
    )
    offs = []
    pos = 0
    for pg in pages:
        offs.append(pos)
        pos += len(pg.encode("utf-8"))
    win = packet.slice_packet("".join(pages), offs, ocr_pages=[], kind="ttf", max_chars=400)
    assert "DE-SC0012345 $950,000" in win.text
    assert 11 in win.selected_original_pages

    # P2-2: Explicit Arrow schema for internal_dedupe_signals (empty orcids stays list<string>, never list<null>)
    key = pii.load_or_create_internal_hmac_key(tmp_path / "enclave")
    assert (tmp_path / "enclave" / ".internal_hmac_key").stat().st_mode & 0o777 == 0o600
    sig = pii.extract_internal_dedupe_signals("Jane Doe is Director in Austin, TX (2019).", body_sha="c" * 64, hmac_key=key)
    tbl = pii.internal_dedupe_signals_table([sig])
    assert tbl.schema.field("orcids").type == pa.list_(pa.string())
    assert tbl.schema.field("career_years").type == pa.list_(pa.int32())

    # P2-3: Cross-page PII scrub shifts page offsets accurately
    p1 = "Contact: 1428 Maple Street\n"
    p2 = "Bethesda, MD 20814\nCareer: Director at Acme Lab."
    scrub_res, new_offs = pii.scrub_document(p1 + p2, [0, len(p1.encode("utf-8"))])
    assert pii.assert_zero_page_pii_leak(scrub_res.scrubbed_text, new_offs)["passed"] is True
    assert "Director at Acme Lab." in scrub_res.scrubbed_text
    assert len(new_offs) == 2 and new_offs[0] == 0 and new_offs[1] <= len(scrub_res.scrubbed_text.encode("utf-8"))

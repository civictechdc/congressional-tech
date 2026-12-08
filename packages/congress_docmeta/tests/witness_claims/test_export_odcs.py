"""Unit tests for public witness profiles ODCS v3.2.0 contracts and fail-closed Parquet export."""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_docmeta.witness_claims import export_odcs, pii
from viewer_publication import archive_odcs
from viewer_publication.archive_model_profile import _definition_hashes

ROOT = Path(__file__).resolve().parents[4]

VALID_WK_A = "089eb0277fa2f1bc"
VALID_WK_B = "26ad247d657d9083"
VALID_SHA_A = "a" * 64
VALID_SHA_B = "b" * 64


def _career_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "witness_key": VALID_WK_A,
        "body_sha": VALID_SHA_A,
        "claim_index": 0,
        "type": "employment",
        "document_type": "biography",
        "organization": "Department of Energy",
        "normalized_organization": "Department of Energy",
        "parent_body": None,
        "normalized_parent_body": None,
        "title": "Deputy Under Secretary",
        "normalized_title": "Deputy Under Secretary",
        "field": None,
        "normalized_field": None,
        "degree_level": None,
        "start_year": "2021",
        "end_year": "2024",
        "year": None,
        "date_scope": "role_exact",
        "as_of_date": "2025-03-10",
        "evidence_quote": "Served as Deputy Under Secretary at the Department of Energy (2021-2024).",
        "verbatim": "Served as Deputy Under Secretary at the Department of Energy (2021-2024).",
        "start_byte": 10,
        "end_byte": 82,
        "on_ocr_page": False,
        "ocr_repaired": False,
        "verified": True,
        "attachment_status": "accepted_at_appearance",
    }
    base.update(overrides)
    return base


def _grant_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "witness_key": VALID_WK_B,
        "body_sha": VALID_SHA_B,
        "claim_index": 1,
        "type": "federal_grant_contract",
        "document_type": "disclosure_form",
        "organization": "National Science Foundation",
        "normalized_organization": "National Science Foundation",
        "recipient_entity": "State University Research Center",
        "foreign_entity": None,
        "grant_or_contract_type": "grant",
        "amount_raw": "$1,250,000",
        "amount_usd": 1250000.0,
        "fiscal_years": "FY2023-FY2025",
        "signature_date_iso": "2025-04-25",
        "evidence_quote": "National Science Foundation grant ($1,250,000, FY2023-FY2025) to State University Research Center.",
        "verbatim": "National Science Foundation grant ($1,250,000, FY2023-FY2025) to State University Research Center.",
        "start_byte": 200,
        "end_byte": 298,
        "on_ocr_page": False,
        "ocr_repaired": False,
        "verified": True,
        "attachment_status": "accepted_at_appearance",
    }
    base.update(overrides)
    return base


# --- 1. ODCS contract conformance, drift gates & zero archive model hash churn ---


def test_committed_witness_profile_contracts_pass_drift_and_archive_odcs_gates():
    assert export_odcs.check_witness_profile_contract_drift() == []
    assert export_odcs.main(["contracts", "--check"]) == 0
    assert archive_odcs.check_drift() == []
    assert archive_odcs.main(["--check"]) == 0

    exported = export_odcs.export_witness_profile_odcs_contracts()
    bundle = exported["bundle_contract"]
    assert bundle["apiVersion"] == "v3.2.0"
    assert bundle["kind"] == "DataContract"
    assert bundle["id"] == "urn:congressional-tech:witness-profiles:release"
    assert [o["name"] for o in bundle["schema"]] == [
        "witness_career_claims",
        "witness_grant_disclosures",
    ]
    assert archive_odcs.validate_odcs_contract(
        bundle, expected_tables={"witness_career_claims", "witness_grant_disclosures"}
    ) == []

    # Verify zero model hash churn on archive releases (model/contracts/ excluded from _definition_hashes).
    hashes = _definition_hashes(ROOT)
    assert not any(k.startswith("model/contracts/") for k in hashes)

    # Verify pinned Arrow schemas match ODCS SchemaObjects strictly with zero null/list<null> fields.
    for tname, pa_schema in (
        ("witness_career_claims", export_odcs.WITNESS_CAREER_CLAIMS_SCHEMA),
        ("witness_grant_disclosures", export_odcs.WITNESS_GRANT_DISCLOSURES_SCHEMA),
    ):
        obj = exported["table_contracts"][tname]["schema"][0]
        assert archive_odcs.compare_parquet_schema_parity(
            obj, pa_schema, check_order=True, check_nullability=True
        ) == []
        export_odcs.validate_public_arrow_schema(tname, pa_schema)
        assert "person_key" not in pa_schema.names
        assert not any("hmac" in name.lower() for name in pa_schema.names)


def test_companion_contract_drift_and_forbidden_field_mutations_are_rejected(tmp_path):
    contracts_dir = tmp_path / "contracts"
    archive_odcs.write_contracts(contracts_dir)
    wp_dir = contracts_dir / "witness-profiles"
    export_odcs.write_witness_profile_contracts(wp_dir)
    assert archive_odcs.check_drift(contracts_dir) == []
    assert export_odcs.check_witness_profile_contract_drift(wp_dir) == []

    # Inject forbidden person_key into witness_career_claims.odcs.json -> caught by BOTH gates!
    career_path = wp_dir / "witness_career_claims.odcs.json"
    mutated = json.loads(career_path.read_text(encoding="utf-8"))
    mutated["schema"][0]["properties"].append(
        {"name": "person_key", "logicalType": "string", "physicalType": "Utf8", "required": False, "description": "bad"}
    )
    career_path.write_text(json.dumps(mutated, indent=2), encoding="utf-8")
    assert any("forbidden internal/REF-085 column" in e for e in archive_odcs.check_drift(contracts_dir))
    assert any("drift detected" in e for e in export_odcs.check_witness_profile_contract_drift(wp_dir))

    # Restore and inject an internal HMAC column -> caught!
    export_odcs.write_witness_profile_contracts(wp_dir)
    mutated = json.loads(career_path.read_text(encoding="utf-8"))
    mutated["schema"][0]["properties"].append(
        {"name": "email_hmac", "logicalType": "string", "physicalType": "Utf8", "required": False, "description": "bad"}
    )
    career_path.write_text(json.dumps(mutated, indent=2), encoding="utf-8")
    assert any("forbidden internal/REF-085 column" in e for e in archive_odcs.check_drift(contracts_dir))

    # Restore and plant a stale rogue ODCS file -> caught!
    export_odcs.write_witness_profile_contracts(wp_dir)
    shutil.copyfile(career_path, wp_dir / "rogue_witness.odcs.json")
    assert any("Unexpected stale witness-profiles contract" in e for e in archive_odcs.check_drift(contracts_dir))
    assert any("Unexpected stale witness-profiles contract" in e for e in export_odcs.check_witness_profile_contract_drift(wp_dir))


# --- 2. All 9 claim types split cleanly + Parquet ZSTD/metadata/stats + empty export ---


def test_export_splits_all_nine_claim_types_with_zstd_headers_and_zero_pii_leaks(tmp_path):
    rows = [
        _career_row(claim_index=0, type="employment"),
        _career_row(
            claim_index=1,
            type="education",
            organization="Stanford University",
            normalized_organization="Stanford University",
            title="Ph.D.",
            normalized_title="Ph.D.",
            field="Economics",
            normalized_field="Economics",
            degree_level="doctorate",
            start_year=None,
            end_year=None,
            year="2015",
            date_scope=None,
            evidence_quote="Ph.D. in Economics, Stanford University, 2015.",
            verbatim="Ph.D. in Economics, Stanford University, 2015.",
            start_byte=90,
            end_byte=136,
        ),
        _career_row(
            claim_index=2,
            type="fiduciary",
            document_type="disclosure_form",
            organization="Policy Institute Board",
            normalized_organization="Policy Institute Board",
            parent_body="Policy Institute",
            normalized_parent_body="Policy Institute",
            title="Director",
            normalized_title="Director",
            start_year=None,
            end_year=None,
            date_scope=None,
            evidence_quote="Director, Policy Institute Board of the Policy Institute.",
            verbatim="Director, Policy Institute Board of the Policy Institute.",
            start_byte=140,
            end_byte=197,
        ),
        _career_row(
            claim_index=3,
            type="represented_entity",
            document_type="disclosure_form",
            organization="Clean Grid Coalition",
            normalized_organization="Clean Grid Coalition",
            title=None,
            normalized_title=None,
            start_year=None,
            end_year=None,
            date_scope=None,
            evidence_quote="Entity Representing: Clean Grid Coalition",
            verbatim="Entity Representing: Clean Grid Coalition",
            start_byte=200,
            end_byte=241,
        ),
        _career_row(
            claim_index=4,
            type="military_rank",
            organization="U.S. Navy",
            normalized_organization="U.S. Navy",
            title="Rear Admiral",
            normalized_title="Rear Admiral",
            start_year=None,
            end_year=None,
            date_scope=None,
            evidence_quote="Rear Admiral, U.S. Navy (Retired)",
            verbatim="Rear Admiral, U.S. Navy (Retired)",
            start_byte=250,
            end_byte=283,
        ),
        _career_row(
            claim_index=5,
            type="bar_admission",
            organization="District of Columbia Bar",
            normalized_organization="District of Columbia Bar",
            title=None,
            normalized_title=None,
            start_year=None,
            end_year=None,
            year="2012",
            date_scope=None,
            evidence_quote="Admitted to the District of Columbia Bar, 2012.",
            verbatim="Admitted to the District of Columbia Bar, 2012.",
            start_byte=290,
            end_byte=337,
        ),
        _career_row(
            claim_index=6,
            type="orcid",
            organization=None,
            normalized_organization=None,
            title=None,
            normalized_title=None,
            value="0000-0002-1825-0097",
            normalized_value="0000-0002-1825-0097",
            start_year=None,
            end_year=None,
            date_scope=None,
            evidence_quote="ORCID: 0000-0002-1825-0097",
            verbatim="ORCID: 0000-0002-1825-0097",
            start_byte=340,
            end_byte=366,
        ),
        _grant_row(claim_index=10, type="federal_grant_contract"),
        _grant_row(
            claim_index=11,
            type="foreign_gov_payment",
            organization=None,
            normalized_organization=None,
            foreign_entity="Ministry of Science of Norway",
            recipient_entity="Arctic Policy Consortium",
            grant_or_contract_type="payment",
            amount_raw="$75,000",
            amount_usd=75000.0,
            fiscal_years="2024",
            evidence_quote="Received $75,000 payment from Ministry of Science of Norway in 2024 for Arctic Policy Consortium.",
            verbatim="Received $75,000 payment from Ministry of Science of Norway in 2024 for Arctic Policy Consortium.",
            start_byte=310,
            end_byte=407,
        ),
    ]

    out_dir = tmp_path / "public_export"
    receipt = export_odcs.export_public_witness_profiles(rows, out_dir)
    assert receipt["career_claims_rows"] == 7
    assert receipt["grant_disclosures_rows"] == 2
    assert receipt["pii_audit"]["passed"] is True
    assert receipt["pii_audit"]["career_claims"]["total_leaks"] == 0
    assert receipt["pii_audit"]["grant_disclosures"]["total_leaks"] == 0

    career_path = out_dir / "witness_career_claims.parquet"
    grant_path = out_dir / "witness_grant_disclosures.parquet"
    career_pf = pq.ParquetFile(career_path)
    grant_pf = pq.ParquetFile(grant_path)

    for pf, tname in ((career_pf, "witness_career_claims"), (grant_pf, "witness_grant_disclosures")):
        rg = pf.metadata.row_group(0)
        assert {rg.column(i).compression for i in range(rg.num_columns)} == {"ZSTD"}
        assert all(rg.column(i).is_stats_set for i in range(rg.num_columns))
        meta = pf.schema_arrow.metadata or {}
        assert meta[b"audience"] == b"public"
        assert meta[b"schema_version"] == export_odcs.WITNESS_PROFILES_SCHEMA_VERSION.encode("utf-8")
        assert meta[b"refspec_join_key"] == b"ct_witness_appearance"
        assert meta[b"person_key_cross_system_join_forbidden"] == b"REF-085"
        assert meta[b"table_name"] == tname.encode("utf-8")

    career_by_type = {r["claim_type"]: r for r in career_pf.read().to_pylist()}
    assert career_by_type["education"]["end_year"] == 2015
    assert career_by_type["education"]["degree_level"] == "doctorate"
    assert career_by_type["education"]["field_of_study"] == "Economics"
    assert career_by_type["bar_admission"]["start_year"] == 2012
    assert career_by_type["orcid"]["role"] == "0000-0002-1825-0097"

    grant_by_type = {r["disclosure_type"]: r for r in grant_pf.read().to_pylist()}
    assert grant_by_type["federal_grant_contract"]["funding_source"] == "National Science Foundation"
    assert grant_by_type["federal_grant_contract"]["amount_usd"] == 1250000.0
    assert grant_by_type["foreign_gov_payment"]["funding_source"] == "Ministry of Science of Norway"
    assert grant_by_type["foreign_gov_payment"]["normalized_funding_source"] == "Ministry of Science of Norway"


def test_empty_export_preserves_pinned_schemas_and_zero_null_types(tmp_path):
    out_dir = tmp_path / "empty_export"
    receipt = export_odcs.export_public_witness_profiles([], out_dir)
    assert receipt["career_claims_rows"] == 0
    assert receipt["grant_disclosures_rows"] == 0
    for tname in export_odcs.PUBLIC_TABLE_NAMES:
        pf = pq.ParquetFile(out_dir / f"{tname}.parquet")
        assert pf.metadata.num_rows == 0
        export_odcs.validate_public_arrow_schema(tname, pf.schema_arrow)


# --- 3. Deterministic ordering & byte-identical reruns ---


def test_deterministic_sort_order_and_byte_identical_parquet_across_shuffles(tmp_path):
    rows = [
        _career_row(witness_key=VALID_WK_B, body_sha=VALID_SHA_B, claim_index=2, start_byte=100, end_byte=160),
        _career_row(witness_key=VALID_WK_A, body_sha=VALID_SHA_A, claim_index=1, start_byte=50, end_byte=90),
        _career_row(witness_key=VALID_WK_A, body_sha=VALID_SHA_A, claim_index=0, start_byte=10, end_byte=45),
        _grant_row(witness_key=VALID_WK_B, body_sha=VALID_SHA_B, claim_index=5, start_byte=400, end_byte=490),
        _grant_row(witness_key=VALID_WK_A, body_sha=VALID_SHA_A, claim_index=4, start_byte=200, end_byte=290),
    ]
    shuffled = list(rows)
    rng = random.Random(42)
    rng.shuffle(shuffled)
    if shuffled == rows:
        shuffled.reverse()

    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"
    rec_a = export_odcs.export_public_witness_profiles(rows, dir_a)
    rec_b = export_odcs.export_public_witness_profiles(shuffled, dir_b)

    for tname in export_odcs.PUBLIC_TABLE_NAMES:
        bytes_a = (dir_a / f"{tname}.parquet").read_bytes()
        bytes_b = (dir_b / f"{tname}.parquet").read_bytes()
        assert bytes_a == bytes_b, f"{tname}.parquet not byte-identical across shuffled input order"
        assert rec_a["files"][tname]["sha256"] == rec_b["files"][tname]["sha256"]

    career_out = pq.read_table(dir_a / "witness_career_claims.parquet").to_pylist()
    assert [(r["witness_key"], r["byte_start"]) for r in career_out] == [
        (VALID_WK_A, 10),
        (VALID_WK_A, 50),
        (VALID_WK_B, 100),
    ]


# --- 4. Fail-closed rejections: unverified, document_type=other, non-accepted, PII, HMAC, REF-085 ---


@pytest.mark.parametrize("bad_verified", [False, None, "true", 1])
def test_fail_closed_rejects_unverified_rows(tmp_path, bad_verified):
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="unverified"):
        export_odcs.export_public_witness_profiles([_career_row(verified=bad_verified)], out_dir)
    assert not (out_dir / "witness_career_claims.parquet").exists()


@pytest.mark.parametrize("bad_doc_type", ["other", "press_release", ""])
def test_fail_closed_rejects_document_type_other(tmp_path, bad_doc_type):
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="disallowed document_type"):
        export_odcs.export_public_witness_profiles([_career_row(document_type=bad_doc_type)], out_dir)
    assert not (out_dir / "witness_career_claims.parquet").exists()


def test_fail_closed_rejects_ttf_only_claims_on_biography():
    with pytest.raises(ValueError, match="Rule XI disclosure_type"):
        export_odcs.build_public_tables([_grant_row(document_type="biography")])
    with pytest.raises(ValueError, match="TTF-only claim_type"):
        export_odcs.build_public_tables([_career_row(type="fiduciary", document_type="biography")])


@pytest.mark.parametrize(
    "bad_status",
    ["unresolved_subject", "unresolved_multiple_subjects", "rejected_ungrounded", None, ""],
)
def test_fail_closed_rejects_non_accepted_attachment_status(tmp_path, bad_status):
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="attachment_status"):
        export_odcs.export_public_witness_profiles([_career_row(attachment_status=bad_status)], out_dir)
    assert not (out_dir / "witness_career_claims.parquet").exists()


def test_fail_closed_rejects_internal_audience_in_public_exporter():
    with pytest.raises(ValueError, match="non-public audience"):
        export_odcs.build_public_tables([_career_row(audience="internal_evidence_only")])


@pytest.mark.parametrize(
    "pii_field,pii_value",
    [
        ("evidence_quote", "Served at MIT; email alice.smith@gmail.com for details."),
        ("verbatim", "Served at MIT; call (202) 555-0194."),
        ("organization", "Acme Corp, 1428 Silver Oak Street, Arlington, VA 22201"),
        ("evidence_quote", "Witness SSN 123-45-6789 served as Director."),
        ("evidence_quote", "Born on May 14, 1972; Director at Energy Lab."),
        ("evidence_quote", "Mail to P.O. Box 4821, Austin, TX 78701."),
    ],
)
def test_fail_closed_rejects_pii_leaking_rows_and_writes_zero_files(tmp_path, pii_field, pii_value):
    out_dir = tmp_path / "out"
    row = _career_row(**{pii_field: pii_value})
    if pii_field == "evidence_quote":
        row["verbatim"] = pii_value
    with pytest.raises(ValueError, match="0% PII leak gate FAILED"):
        export_odcs.export_public_witness_profiles([row], out_dir)
    assert not (out_dir / "witness_career_claims.parquet").exists()
    assert not (out_dir / "witness_grant_disclosures.parquet").exists()


def test_auto_scrub_pii_mode_scrubs_and_passes_zero_leak_audit():
    leaking = _career_row(
        evidence_quote="Director at Energy Lab; reach me at director@gmail.com or (202) 555-0194.",
        verbatim="Director at Energy Lab; reach me at director@gmail.com or (202) 555-0194.",
    )
    career_tbl, _, summary = export_odcs.build_public_tables([leaking], auto_scrub_pii=True)
    assert summary["pii_audit"]["passed"] is True
    assert summary["pii_audit"]["career_claims"]["total_leaks"] == 0
    quote = career_tbl.to_pylist()[0]["evidence_quote"]
    assert "director@gmail.com" not in quote
    assert "555-0194" not in quote
    assert "[REDACTED_EMAIL]" in quote and "[REDACTED_PHONE]" in quote


@pytest.mark.parametrize(
    "forbidden_col",
    [
        "email_hmac",
        "email_hmacs",
        "phone_hmac",
        "phone_hmacs",
        "address_hmac",
        "address_hmacs",
        "custom_hmac_token",
        "work_email_domains",
        "work_city_states",
        "has_ssn",
        "has_dob",
        "person_key",
    ],
)
def test_fail_closed_rejects_internal_hmac_and_ref085_person_key_columns(tmp_path, forbidden_col):
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="Forbidden internal/PII/REF-085 column"):
        export_odcs.export_public_witness_profiles([_career_row(**{forbidden_col: "x"})], out_dir)
    assert not (out_dir / "witness_career_claims.parquet").exists()

    # Also verify schema-level validator rejects forbidden columns directly.
    bad_schema = export_odcs.WITNESS_CAREER_CLAIMS_SCHEMA.append(pa.field(forbidden_col, pa.string()))
    with pytest.raises(ValueError, match="Forbidden internal/PII/REF-085 column"):
        export_odcs.validate_public_arrow_schema("witness_career_claims", bad_schema)


# --- 5. witness_key 16-hex, span, enum, amount_usd >= 0, and schema-parity validation ---


@pytest.mark.parametrize(
    "bad_wk",
    [
        None,
        "",
        "ABCDEF0123456789",  # uppercase hex rejected
        "089eb0277fa2f1b",   # 15 chars
        "089eb0277fa2f1bc0", # 17 chars
        "089eb0277fa2f1zz",  # non-hex
        "P000197",           # Bioguide ID is not a witness_key
        " 089eb0277fa2f1bc", # leading whitespace
        1234567890123456,    # non-string
    ],
)
def test_witness_key_16_hex_validation(bad_wk):
    with pytest.raises(ValueError, match="invalid witness_key"):
        export_odcs.build_public_tables([_career_row(witness_key=bad_wk)])


@pytest.mark.parametrize(
    "mut,pattern",
    [
        ({"body_sha": "short"}, "invalid body_sha"),
        ({"body_sha": "A" * 64}, "invalid body_sha"),
        ({"start_byte": -1, "end_byte": 10}, "byte_start"),
        ({"start_byte": 50, "end_byte": 50}, "byte_end"),
        ({"start_byte": 50, "end_byte": 40}, "byte_end"),
        ({"start_byte": True, "end_byte": 50}, "byte_start"),
        ({"start_byte": 10, "end_byte": False}, "byte_end"),
        ({"type": "made_up_claim"}, "unknown or unsupported claim type"),
        ({"degree_level": "phd"}, "invalid degree_level"),
        ({"degree_level": "doctorate", "type": "employment"}, "only valid on education"),
        ({"date_scope": "approx"}, "invalid date_scope"),
        ({"start_year": "2024", "end_year": "2020"}, "end_year .* < start_year"),
        ({"start_year": "1850"}, "out of valid range"),
        ({"as_of_date": "2025-02-31"}, "valid calendar date"),
        ({"as_of_date": "03/10/2025"}, "YYYY-MM-DD"),
        ({"evidence_quote": "   ", "verbatim": "   "}, "evidence_quote"),
    ],
)
def test_career_contract_invariants_fail_closed(mut, pattern):
    with pytest.raises(ValueError, match=pattern):
        export_odcs.build_public_tables([_career_row(**mut)])


@pytest.mark.parametrize(
    "mut,pattern",
    [
        ({"amount_usd": -0.01}, "amount_usd"),
        ({"amount_usd": -500}, "amount_usd"),
        ({"amount_usd": float("nan")}, "amount_usd"),
        ({"amount_usd": float("inf")}, "amount_usd"),
        ({"amount_usd": True}, "amount_usd"),
        ({"grant_or_contract_type": "bribe"}, "invalid grant_or_contract_type"),
        ({"signature_date_iso": "2025-13-01"}, "valid calendar date"),
        ({"signature_date_iso": "April 25, 2025"}, "YYYY-MM-DD"),
    ],
)
def test_grant_contract_invariants_fail_closed(mut, pattern):
    with pytest.raises(ValueError, match=pattern):
        export_odcs.build_public_tables([_grant_row(**mut)])


def test_duplicate_claim_id_and_arrow_list_null_schema_rejected():
    row = _career_row()
    with pytest.raises(ValueError, match="duplicate primary key"):
        export_odcs.build_public_tables([row, dict(row)])

    # list<null> schema must fail validation
    bad_fields = list(export_odcs.WITNESS_CAREER_CLAIMS_SCHEMA)
    bad_fields[4] = pa.field("organization", pa.list_(pa.null()), nullable=True)
    bad_schema = pa.schema(bad_fields, metadata=export_odcs.WITNESS_CAREER_CLAIMS_SCHEMA.metadata)
    with pytest.raises(ValueError, match="disallowed Arrow null type"):
        export_odcs.validate_public_arrow_schema("witness_career_claims", bad_schema)

    # Missing required metadata header fails validation
    no_meta = export_odcs.WITNESS_CAREER_CLAIMS_SCHEMA.remove_metadata()
    with pytest.raises(ValueError, match="Parquet metadata mismatch"):
        export_odcs.validate_public_arrow_schema("witness_career_claims", no_meta)


# --- 6. Internal dedupe separation & pipeline join_and_filter_attached_claims ---


def test_internal_dedupe_separation_and_pipeline_join_filter(tmp_path):
    enclave_dir = tmp_path / "enclave"
    public_dir = tmp_path / "public"
    enclave_dir.mkdir()
    public_dir.mkdir()

    # Valid internal_dedupe_signals.parquet in separate directory passes
    hmac_key = b"k" * 32
    sig = pii.extract_internal_dedupe_signals(
        "Contact jane@agency.gov or (202) 555-0194.",
        body_sha=VALID_SHA_A,
        hmac_key=hmac_key,
        witness_key=VALID_WK_A,
        kind="bio",
    )
    internal_path = enclave_dir / "internal_dedupe_signals.parquet"
    pq.write_table(pii.internal_dedupe_signals_table([sig]), internal_path)

    sep = export_odcs.verify_internal_dedupe_separation(public_dir, internal_dedupe_path=internal_path)
    assert sep["public_dir_clean"] is True
    assert sep["internal_dedupe_checked"] is True
    assert set(sep["internal_hmac_columns_isolated"]) == {"address_hmacs", "email_hmacs", "phone_hmacs"}

    # Placing internal_dedupe_signals.parquet inside public_dir MUST fail closed
    leaked_path = public_dir / "internal_dedupe_signals.parquet"
    shutil.copyfile(internal_path, leaked_path)
    with pytest.raises(ValueError, match="Refusing internal dedupe/HMAC artifact"):
        export_odcs.verify_internal_dedupe_separation(public_dir)
    leaked_path.unlink()

    # Pipeline join_and_filter_attached_claims keeps ONLY verified + non-other + accepted_at_appearance,
    # excludes planted controls & unresolved docs, and strips person_key (REF-085) from dispositions.
    raw_claims = [
        {**_career_row(claim_index=0, body_sha=VALID_SHA_A), "audience": "internal_evidence_only", "family": "gemini"},
        {**_career_row(claim_index=1, body_sha=VALID_SHA_A, verified=False), "audience": "internal_evidence_only", "family": "gemini"},
        {**_grant_row(claim_index=2, body_sha=VALID_SHA_B), "audience": "internal_evidence_only", "family": "gemini"},
    ]
    # Remove pre-attached fields from raw pipeline claims (as stored in claims.parquet)
    for rc in raw_claims:
        rc.pop("witness_key", None)
        rc.pop("attachment_status", None)
        rc.pop("document_type", None)

    raw_subjects = [
        {"body_sha": VALID_SHA_A, "family": "gemini", "document_type": "biography", "grounded": True},
        {"body_sha": VALID_SHA_B, "family": "gemini", "document_type": "other", "grounded": True},
    ]
    raw_dispositions = [
        {
            "link_id": "natural:1",
            "control_id": None,
            "body_sha": VALID_SHA_A,
            "witness_key": VALID_WK_A,
            "person_key": "deadbeef12345678",  # present in attach.sql output; MUST be stripped!
            "as_of": "2025-03-10",
            "disposition": "accepted_at_appearance",
            "reason": None,
        },
        {
            "link_id": "control:swap_0",
            "control_id": "swap_0",
            "body_sha": VALID_SHA_A,
            "witness_key": VALID_WK_B,
            "person_key": "0000111122223333",
            "as_of": "2025-03-10",
            "disposition": "accepted_at_appearance",
            "reason": None,
        },
        {
            "link_id": "natural:2",
            "control_id": None,
            "body_sha": VALID_SHA_B,
            "witness_key": VALID_WK_B,
            "person_key": "9999888877776666",
            "as_of": "2025-04-25",
            "disposition": "accepted_at_appearance",
            "reason": None,
        },
    ]
    attached, stats = export_odcs.join_and_filter_attached_claims(
        raw_claims, raw_subjects, raw_dispositions, family="gemini"
    )
    assert len(attached) == 1
    assert attached[0]["witness_key"] == VALID_WK_A
    assert "person_key" not in attached[0]
    assert stats["excluded_dispositions"]["planted_control"] == 1
    assert stats["excluded_claims"]["unverified"] == 1
    assert stats["excluded_claims"]["document_type:other"] == 1

    receipt = export_odcs.export_public_witness_profiles(
        attached, public_dir, internal_dedupe_path=internal_path
    )
    assert receipt["career_claims_rows"] == 1
    assert receipt["grant_disclosures_rows"] == 0
    assert receipt["pii_audit"]["passed"] is True

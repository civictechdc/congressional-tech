"""Unit tests for public witness profiles ODCS v3.2.0 contracts and fail-closed Parquet export."""

from __future__ import annotations

import json
import math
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
    assert any("forbidden internal/PII/REF-085 column" in e for e in archive_odcs.check_drift(contracts_dir))
    assert any("drift detected" in e for e in export_odcs.check_witness_profile_contract_drift(wp_dir))

    # Restore and inject an internal HMAC column -> caught!
    export_odcs.write_witness_profile_contracts(wp_dir)
    mutated = json.loads(career_path.read_text(encoding="utf-8"))
    mutated["schema"][0]["properties"].append(
        {"name": "email_hmac", "logicalType": "string", "physicalType": "Utf8", "required": False, "description": "bad"}
    )
    career_path.write_text(json.dumps(mutated, indent=2), encoding="utf-8")
    assert any("forbidden internal/PII/REF-085 column" in e for e in archive_odcs.check_drift(contracts_dir))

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


# --- 7. Round-1 Blind Review Regression Tests (P0-1, P1-1..P1-3, P2-1..P2-6) ---


def test_p0_1_internal_dedupe_separation_recursive_hidden_symlink_and_audience(tmp_path):
    enclave_dir = tmp_path / "enclave"
    public_dir = tmp_path / "public"
    enclave_dir.mkdir()
    public_dir.mkdir()

    hmac_key = b"k" * 32
    sig = pii.extract_internal_dedupe_signals(
        "Contact jane@agency.gov",
        body_sha=VALID_SHA_A,
        hmac_key=hmac_key,
        witness_key=VALID_WK_A,
        kind="bio",
    )
    valid_internal = enclave_dir / "internal_dedupe_signals.parquet"
    pq.write_table(pii.internal_dedupe_signals_table([sig]), valid_internal)

    # Hidden key file in nested subdirectory inside public_dir must fail closed.
    nested = public_dir / "a" / "b"
    nested.mkdir(parents=True)
    hidden_key = nested / ".internal_hmac_key"
    hidden_key.write_bytes(hmac_key)
    with pytest.raises(ValueError, match="Refusing internal dedupe/HMAC artifact"):
        export_odcs.verify_internal_dedupe_separation(public_dir)
    hidden_key.unlink()

    # Nested internal_dedupe file inside public_dir must fail closed.
    nested_dedupe = nested / "internal_dedupe_signals.parquet"
    shutil.copyfile(valid_internal, nested_dedupe)
    with pytest.raises(ValueError, match="Refusing internal dedupe/HMAC artifact"):
        export_odcs.verify_internal_dedupe_separation(public_dir)
    nested_dedupe.unlink()

    # Symlink with benign filename pointing to internal_dedupe_signals.parquet must fail closed.
    benign_link = nested / "signals.parquet"
    benign_link.symlink_to(valid_internal)
    with pytest.raises(ValueError, match="Refusing internal dedupe/HMAC artifact"):
        export_odcs.verify_internal_dedupe_separation(public_dir)
    benign_link.unlink()

    # Passing internal_dedupe_path inside a nested subdir of public_dir (is_relative_to) must fail closed.
    nested_benign = nested / "benign.parquet"
    shutil.copyfile(valid_internal, nested_benign)
    with pytest.raises(ValueError, match="must not live inside public export directory"):
        export_odcs.verify_internal_dedupe_separation(public_dir, internal_dedupe_path=nested_benign)
    nested_benign.unlink()

    # Missing `audience` column on internal_dedupe_signals.parquet must fail closed.
    no_aud_path = enclave_dir / "no_audience.parquet"
    pq.write_table(pa.table({"body_sha": [VALID_SHA_A], "email_hmacs": [["abc"]]}), no_aud_path)
    with pytest.raises(ValueError, match="missing required 'audience' column"):
        export_odcs.verify_internal_dedupe_separation(public_dir, internal_dedupe_path=no_aud_path)

    # Wrong `audience` value (public or None) on internal_dedupe_signals.parquet must fail closed.
    bad_aud_path = enclave_dir / "bad_audience.parquet"
    pq.write_table(
        pa.table({"audience": ["public"], "body_sha": [VALID_SHA_A], "email_hmacs": [["abc"]]}),
        bad_aud_path,
    )
    with pytest.raises(ValueError, match="must carry strictly audience='internal_evidence_only'"):
        export_odcs.verify_internal_dedupe_separation(public_dir, internal_dedupe_path=bad_aud_path)


def test_p1_1_multi_subject_no_cartesian_leakage_and_p2_2_as_of_dedup_priority():
    raw_claims = [
        {**_career_row(claim_index=0, body_sha=VALID_SHA_A, start_byte=10, end_byte=50), "subject_index": 0, "family": "gemini"},
        {**_career_row(claim_index=1, body_sha=VALID_SHA_A, start_byte=60, end_byte=100), "subject_index": 1, "family": "gemini"},
        {**_career_row(claim_index=2, body_sha=VALID_SHA_A, start_byte=110, end_byte=150), "subject_index": None, "family": "gemini"},
    ]
    for rc in raw_claims:
        rc.pop("witness_key", None)
        rc.pop("attachment_status", None)
        rc.pop("document_type", None)

    two_subjects = [
        {"body_sha": VALID_SHA_A, "family": "gemini", "subject_index": 0, "document_type": "biography", "grounded": True},
        {"body_sha": VALID_SHA_A, "family": "gemini", "subject_index": 1, "document_type": "biography", "grounded": True},
    ]

    # Case 1: Both subjects have explicit subject_index on accepted dispositions -> strict 1:1 subject routing, zero Cartesian cross-talk!
    # Also include duplicate disposition for (VALID_WK_A, subject_index=0) with None vs populated as_of (P2-2).
    disps = [
        {"link_id": "l1", "control_id": None, "body_sha": VALID_SHA_A, "witness_key": VALID_WK_A, "subject_index": 0, "as_of": None, "disposition": "accepted_at_appearance"},
        {"link_id": "l2", "control_id": None, "body_sha": VALID_SHA_A, "witness_key": VALID_WK_A, "subject_index": 0, "as_of": "2025-03-10", "disposition": "accepted_at_appearance"},
        {"link_id": "l3", "control_id": None, "body_sha": VALID_SHA_A, "witness_key": VALID_WK_B, "subject_index": 1, "as_of": "2025-03-11", "disposition": "accepted_at_appearance"},
    ]
    attached, stats = export_odcs.join_and_filter_attached_claims(raw_claims, two_subjects, disps, family="gemini")
    assert [(r["claim_index"], r["witness_key"], r["as_of_date"]) for r in attached] == [
        (0, VALID_WK_A, "2025-03-10"),
        (1, VALID_WK_B, "2025-03-11"),
    ]
    assert stats["excluded_claims"]["subject_index_mismatch"] == 1

    # Case 2: 2-subject doc whose disposition lacks subject_index -> excluded fail-closed!
    missing_si_disps = [
        {"link_id": "l4", "control_id": None, "body_sha": VALID_SHA_A, "witness_key": VALID_WK_A, "as_of": "2025-03-10", "disposition": "accepted_at_appearance"},
    ]
    attached2, stats2 = export_odcs.join_and_filter_attached_claims(raw_claims, two_subjects, missing_si_disps, family="gemini")
    assert attached2 == []
    assert stats2["excluded_dispositions"]["multi_subject_missing_subject_index"] == 1

    # Case 3: 0 grounded subjects -> excluded fail-closed even with accepted disposition!
    ungrounded = [
        {"body_sha": VALID_SHA_A, "family": "gemini", "subject_index": -1, "document_type": "biography", "grounded": False},
    ]
    attached3, stats3 = export_odcs.join_and_filter_attached_claims(raw_claims, ungrounded, disps, family="gemini")
    assert attached3 == []
    assert stats3["excluded_dispositions"]["no_grounded_subject"] == 3


def test_p1_2_missing_or_none_document_type_fails_closed():
    row_none_career = _career_row(document_type=None)
    row_missing_career = _career_row()
    row_missing_career.pop("document_type")

    row_none_grant = _grant_row(document_type=None)
    row_missing_grant = _grant_row()
    row_missing_grant.pop("document_type")

    row_missing_fid = _career_row(type="fiduciary")
    row_missing_fid.pop("document_type")

    for bad_row in (row_none_career, row_missing_career, row_none_grant, row_missing_grant, row_missing_fid):
        with pytest.raises(ValueError, match="missing or disallowed document_type"):
            export_odcs.build_public_tables([bad_row])


def test_p1_3_archive_odcs_companion_validation_nested_bindings_invariants_and_p2_6_missing_dir(tmp_path, monkeypatch):
    contracts_dir = tmp_path / "contracts"
    archive_odcs.write_contracts(contracts_dir)
    wp_dir = contracts_dir / "witness-profiles"
    export_odcs.write_witness_profile_contracts(wp_dir)
    assert archive_odcs.check_drift(contracts_dir) == []

    def _sync_bundle_and_table(mutate_fn):
        export_odcs.write_witness_profile_contracts(wp_dir)
        bpath = wp_dir / "witness-profiles.odcs.json"
        tpath = wp_dir / "witness_career_claims.odcs.json"
        bdoc = json.loads(bpath.read_text(encoding="utf-8"))
        tdoc = json.loads(tpath.read_text(encoding="utf-8"))
        mutate_fn(bdoc, tdoc)
        bpath.write_text(json.dumps(bdoc, indent=2), encoding="utf-8")
        tpath.write_text(json.dumps(tdoc, indent=2), encoding="utf-8")

    # (a) Nested forbidden PII field inside an object property must be caught recursively.
    def _add_nested_pii(bdoc, tdoc):
        nested_prop = {
            "name": "contact_meta",
            "logicalType": "object",
            "required": False,
            "properties": [
                {"name": "email", "logicalType": "string", "physicalType": "Utf8", "required": False},
                {
                    "name": "addresses",
                    "logicalType": "array",
                    "required": False,
                    "items": {
                        "logicalType": "object",
                        "properties": [
                            {"name": "street_address", "logicalType": "string", "physicalType": "Utf8", "required": False},
                        ],
                    },
                },
            ],
        }
        bdoc["schema"][0]["properties"].append(nested_prop)
        tdoc["schema"][0]["properties"].append(nested_prop)

    _sync_bundle_and_table(_add_nested_pii)
    errs = archive_odcs.check_drift(contracts_dir)
    assert any("contact_meta.email" in e for e in errs), errs
    assert any("contact_meta.addresses[].street_address" in e for e in errs), errs

    # (b) Tampered contract-level audience / forbidsPersonKeyCrossSystemJoin / claim_id PK must be caught.
    def _mutate_invariants(bdoc, tdoc):
        for cp in tdoc["customProperties"]:
            if cp["property"] == "audience":
                cp["value"] = "internal_evidence_only"
            if cp["property"] == "forbidsPersonKeyCrossSystemJoin":
                cp["value"] = False
        bdoc["schema"][0]["properties"][0]["primaryKey"] = False
        tdoc["schema"][0]["properties"][0]["primaryKey"] = False

    _sync_bundle_and_table(_mutate_invariants)
    errs = archive_odcs.check_drift(contracts_dir)
    assert any("audience='public'" in e for e in errs), errs
    assert any("forbidsPersonKeyCrossSystemJoin=true" in e for e in errs), errs
    assert any("claim_id must be the sole required primaryKey" in e for e in errs), errs

    # (c) Tampered refspec-urn-bindings.json (empty concepts or URN pointed at person_key) must be caught.
    export_odcs.write_witness_profile_contracts(wp_dir)
    bindings_path = wp_dir / "refspec-urn-bindings.json"
    bad_bindings = json.loads(bindings_path.read_text(encoding="utf-8"))
    bad_bindings["concepts"] = {}
    bindings_path.write_text(json.dumps(bad_bindings, indent=2), encoding="utf-8")
    assert any("concepts drift" in e for e in archive_odcs.check_drift(contracts_dir))

    bad_bindings = json.loads((wp_dir / "refspec-urn-bindings.json").read_text(encoding="utf-8"))
    bad_bindings["concepts"] = {
        "urn:congressional-tech:concept:person-key": {"bindings": [{"table": "witness_career_claims", "path": "person_key"}]}
    }
    bindings_path.write_text(json.dumps(bad_bindings, indent=2), encoding="utf-8")
    assert any("concepts drift" in e for e in archive_odcs.check_drift(contracts_dir))

    # (d) P2-6: Missing witness-profiles/ dir fails closed when output_dir == CONTRACTS_DIR.
    shutil.rmtree(wp_dir)
    monkeypatch.setattr(archive_odcs, "CONTRACTS_DIR", contracts_dir)
    assert any("Missing companion witness-profiles contracts directory" in e for e in archive_odcs.check_drift(contracts_dir))


@pytest.mark.parametrize(
    "variant_col",
    [
        "email_address",
        "witness_email_address",
        "phone_number",
        "home_phone_number",
        "birth_date",
        "social_security_number",
        "dedupe_signals",
        "internal_dedupe_signal_id",
        "witness_person_key",
        "contact_hmac_sha256",
    ],
)
def test_p2_1_forbidden_column_variants_rejected(variant_col):
    with pytest.raises(ValueError, match="Forbidden internal/PII/REF-085 column"):
        export_odcs.build_public_tables([_career_row(**{variant_col: "val"})])


def test_p2_3_run_attach_dispositions_empty_texts_pinned_schema(tmp_path, monkeypatch):
    base = tmp_path / "run_base"
    (base / "inputs").mkdir(parents=True)
    (base / "runs" / "v3").mkdir(parents=True)
    (base / "inputs" / "selection.json").write_text("[]", encoding="utf-8")
    pq.write_table(
        pa.table({"body_sha": [], "text": []}, schema=pa.schema([("body_sha", pa.string()), ("text", pa.string())])),
        base / "inputs" / "texts.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [],
            schema=pa.schema([
                ("body_sha", pa.string()), ("family", pa.string()), ("claim_index", pa.int64()),
                ("type", pa.string()), ("organization", pa.string()), ("normalized_organization", pa.string()),
                ("normalized_parent_body", pa.string()), ("parent_body", pa.string()),
                ("verified", pa.bool_()), ("reasons", pa.list_(pa.string())),
            ]),
        ),
        base / "runs" / "v3" / "claims.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [],
            schema=pa.schema([
                ("body_sha", pa.string()), ("family", pa.string()), ("subject_index", pa.int64()),
                ("verbatim", pa.string()), ("grounded", pa.bool_()), ("document_type", pa.string()),
            ]),
        ),
        base / "runs" / "v3" / "subjects.parquet",
    )
    rel_dir = tmp_path / "release"
    rel_dir.mkdir()
    rt_path = tmp_path / "runtime.json"
    rt_path.write_text(json.dumps({"version": 1, "workspace": str(tmp_path / "orig_ws")}), encoding="utf-8")

    observed_texts_schema: list[pa.Schema] = []

    class _FakeEngine:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def run_job(self, job_path, log=None):
            job = json.loads(Path(job_path).read_text(encoding="utf-8"))
            texts_inp = next(i for i in job["inputs"] if i["name"] == "texts")
            observed_texts_schema.append(pq.read_schema(texts_inp["path"]))
            return {"queries": [{"name": "dispositions", "data": []}]}

    import docspec_client.client as ds_client

    monkeypatch.setattr(ds_client.NativeDatasets, "from_config", classmethod(lambda cls, cfg: _FakeEngine()))
    out = export_odcs.run_attach_dispositions(
        base, prompt="v3", release_dir=rel_dir, runtime_config=rt_path, family="gemini", splits=["live48"]
    )
    assert out == []
    assert len(observed_texts_schema) == 1
    assert observed_texts_schema[0] == pa.schema([("body_sha", pa.string()), ("text", pa.string())])


def test_p2_4_auto_scrub_pii_hashes_scrubbed_quote_into_fallback_claim_id():
    raw_row = _career_row(
        claim_index=None,
        evidence_quote="Director at Energy Lab; contact alice.smith@gmail.com.",
        verbatim="Director at Energy Lab; contact alice.smith@gmail.com.",
    )
    prescrubbed_row = _career_row(
        claim_index=None,
        evidence_quote="Director at Energy Lab; contact [REDACTED_EMAIL].",
        verbatim="Director at Energy Lab; contact [REDACTED_EMAIL].",
    )
    tbl_raw, _, _ = export_odcs.build_public_tables([raw_row], auto_scrub_pii=True)
    tbl_clean, _, _ = export_odcs.build_public_tables([prescrubbed_row], auto_scrub_pii=False)
    assert tbl_raw.to_pylist()[0]["claim_id"] == tbl_clean.to_pylist()[0]["claim_id"]


def test_p2_5_negative_zero_amount_usd_normalized_and_rejected_by_row_validator():
    _, grant_tbl, _ = export_odcs.build_public_tables([_grant_row(amount_usd=-0.0)])
    val = grant_tbl.to_pylist()[0]["amount_usd"]
    assert val == 0.0 and math.copysign(1.0, val) > 0.0

    bad_emitted = dict(grant_tbl.to_pylist()[0], amount_usd=-0.0)
    with pytest.raises(ValueError, match="invalid amount_usd"):
        export_odcs.validate_grant_disclosure_row(bad_emitted)

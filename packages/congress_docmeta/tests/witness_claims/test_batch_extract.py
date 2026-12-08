"""Offline unit tests for prepass-aware resumable batch extraction CLI (`witness_claims.batch_extract`).

Covers:
1. Cohort filtering across both prepass schemas (`acroform_prepass_c118_plus.parquet` and `prepass.py`
   `ACROFORM_PREPASS_SCHEMA`): `substantive-acroform`, `substantive-all`, `non-na`, `all-eligible`,
   `--congress-min`, `--limit`, and deterministic `body_sha` vs `--seed` ordering.
2. AcroForm augmentation via `augment_text_with_acroform(rendered_block=...)` on a synthetic non-OCR
   page (preserving Stream 1A's invariant: quotes from `[ACROFORM FIELDS]` on OCR docs get `on_ocr_page=False`).
3. Input text stays UN-prescrubbed during LLM extraction & exact-byte verification while raw PII in
   claims is rejected at verify time and 0% PII leaks pass into public ODCS exports.
4. Resumable SQLite `SixTupleCache` hit skip (second run executes `0` LLM calls), single automatic
   transient retry recovery, fail-fast on hard quota/auth errors, and `--stop-after-failures`.
5. `0o700` `internal/` enclave dir, `0o600` internal files (`cache.sqlite`, `completions`, `claims`,
   `subjects`, `dispositions`, `cohort.json`), git-repo refusal, `audience="internal_evidence_only"`
   isolation, and fail-closed Claude/Opus model-policy rejection.
6. End-to-end offline pipeline: synthetic release + body_text + prepass + AcroForm blocks + mock LLM ->
   verify -> attach -> fail-closed `export_odcs` (`witness_career_claims.parquet`,
   `witness_grant_disclosures.parquet`, `export_receipt.json`, `0` PII leaks) + optional read-only
   `spicyentities-cat` (`ct_witness_appearance`) join audit + CLI `--skip-llm` replay.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_docmeta.v7.factory.runners import AdapterOutput
from congress_docmeta.witness_claims import (
    PDF_TEXT_VERSION,
    acroform,
    batch_extract,
    export_odcs,
    pii,
    prepass,
    run as run_mod,
    verify,
)


def _sha_hex(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _make_claim(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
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
    return base | overrides


def _build_synthetic_corpus(tmp_path: Path, *, legacy_prepass_schema: bool = True) -> dict[str, Any]:
    """Create a minimal synthetic CT archive release, body_text, prepass, AcroForm blocks, and spicyentities."""
    release_dir = tmp_path / "release"
    body_dir = tmp_path / "body_text"
    prepass_dir = tmp_path / "prepass"
    se_dir = tmp_path / "spicyentities-cat-v35"
    release_dir.mkdir(parents=True)
    body_dir.mkdir(parents=True)
    prepass_dir.mkdir(parents=True)
    (se_dir / "spicyentities-cat-data" / "tables" / "linked").mkdir(parents=True)
    (se_dir / "spicyentities-cat-data" / "tables" / "answers").mkdir(parents=True)

    # 5 synthetic witness docs:
    # d1: C118 eligible AcroForm substantive grant + foreign payment (OCR page 1 + native [ACROFORM FIELDS] block!)
    #     Includes raw PII email/phone in text to verify un-prescrubbed input + 0% public leak gate.
    # d2: C119 eligible AcroForm substantive fiduciary + employment
    # d3: C118 eligible flattened (has_acroform=False) substantive grant
    # d4: C118 eligible explicit N/A (is_explicit_na=True)
    # d5: C118 Member of Congress (ineligible -> must be excluded!)
    docs = [
        {
            "id": "d1",
            "body_sha": _sha_hex("doc-1-acroform-grant"),
            "link_key": "1111111111111111",
            "witness_key": "0000000000000001",
            "person_key": "pk_0001",
            "name": "Elena Vance",
            "org": "Coastal Climate Lab",
            "congress": 118,
            "document_date": "2024-05-10",
            "member": False,
            "has_acroform": True,
            "is_explicit_na": False,
            "na_reason": "acroform_has_substantive_disclosure",
            "has_grant": True,
            "has_foreign": True,
            "has_fiduciary": False,
            "text": (
                "Truth in Testimony Disclosure Form\n"
                "Witness Name: Elena Vance\n"
                "Contact: elena.vance@gmail.com (202) 555-0142\n"
                "Representing: Coastal Climate Lab\n"
            ),
            "ocr_pages": [1],
            "acro_block": (
                "\n\n[ACROFORM FIELDS]\n"
                "Witness Name: Elena Vance\n"
                "Position/Title: Research Director\n"
                "Represented Entity: Coastal Climate Lab\n"
                "Federal Grants: National Science Foundation grant $850,000 FY2023-FY2024 to Coastal Climate Lab\n"
                "Foreign Payments: Government of Norway climate research payment $120,000 FY2024\n"
                "Signature Date: 05/08/2024\n"
            ),
        },
        {
            "id": "d2",
            "body_sha": _sha_hex("doc-2-acroform-fiduciary"),
            "link_key": "2222222222222222",
            "witness_key": "0000000000000002",
            "person_key": "pk_0002",
            "name": "Marcus Chen",
            "org": "Midwest Grid Alliance",
            "congress": 119,
            "document_date": "2025-03-15",
            "member": False,
            "has_acroform": True,
            "is_explicit_na": False,
            "na_reason": "acroform_has_substantive_disclosure",
            "has_grant": False,
            "has_foreign": False,
            "has_fiduciary": True,
            "text": (
                "Truth in Testimony Disclosure Form\n"
                "Witness Name: Marcus Chen\n"
                "Position: Chief Executive Officer, Midwest Grid Alliance\n"
            ),
            "ocr_pages": [],
            "acro_block": (
                "\n\n[ACROFORM FIELDS]\n"
                "Witness Name: Marcus Chen\n"
                "Fiduciary: Board Member, Energy Transition Council\n"
                "Signature Date: 03/14/2025\n"
            ),
        },
        {
            "id": "d3",
            "body_sha": _sha_hex("doc-3-flattened-grant"),
            "link_key": "3333333333333333",
            "witness_key": "0000000000000003",
            "person_key": "pk_0003",
            "name": "Priya Patel",
            "org": "Civic Health Network",
            "congress": 118,
            "document_date": "2024-06-01",
            "member": False,
            "has_acroform": False,
            "is_explicit_na": False,
            "na_reason": "body_text_has_dollar_amount",
            "has_grant": True,
            "has_foreign": False,
            "has_fiduciary": False,
            "text": (
                "Truth in Testimony Disclosure Form\n"
                "Witness Name: Priya Patel\n"
                "Federal Grants: HHS grant $400,000 FY2023\n"
            ),
            "ocr_pages": [],
            "acro_block": "",
        },
        {
            "id": "d4",
            "body_sha": _sha_hex("doc-4-explicit-na"),
            "link_key": "4444444444444444",
            "witness_key": "0000000000000004",
            "person_key": "pk_0004",
            "name": "Daniel Brooks",
            "org": "River Basin Institute",
            "congress": 118,
            "document_date": "2024-07-12",
            "member": False,
            "has_acroform": True,
            "is_explicit_na": True,
            "na_reason": "acroform_explicit_na",
            "has_grant": False,
            "has_foreign": False,
            "has_fiduciary": False,
            "text": "Truth in Testimony Disclosure Form\nWitness Name: Daniel Brooks\nFederal Grants: N/A\n",
            "ocr_pages": [],
            "acro_block": "\n\n[ACROFORM FIELDS]\nWitness Name: Daniel Brooks\nFederal Grants: N/A\n",
        },
        {
            "id": "d5",
            "body_sha": _sha_hex("doc-5-member-ineligible"),
            "link_key": "5555555555555555",
            "witness_key": "0000000000000005",
            "person_key": "pk_0005",
            "name": "Rep. Alex Morgan",
            "org": "U.S. House of Representatives",
            "congress": 118,
            "document_date": "2024-08-01",
            "member": True,
            "has_acroform": True,
            "is_explicit_na": False,
            "na_reason": "acroform_has_substantive_disclosure",
            "has_grant": True,
            "has_foreign": False,
            "has_fiduciary": False,
            "text": "Truth in Testimony\nWitness Name: Rep. Alex Morgan\nFederal Grants: DOD $10,000\n",
            "ocr_pages": [],
            "acro_block": "\n\n[ACROFORM FIELDS]\nWitness Name: Rep. Alex Morgan\nFederal Grants: DOD $10,000\n",
        },
    ]

    # Write CT release Parquet tables (detail, witnesses, people, meetings)
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "link_key": bytes.fromhex(d["link_key"]),
                    "saved_body": bytes.fromhex(d["body_sha"]),
                    "filename": f"{d['id']}_TTF.pdf",
                    "congress": d["congress"],
                    "document_date": d["document_date"],
                    "witness_keys": [d["witness_key"]],
                    "document_kind": ["testimony-disclosure"],
                    "format": "pdf",
                    "hidden": False,
                }
                for d in docs
            ]
        ),
        release_dir / "detail.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "witness_key": d["witness_key"],
                    "person_key": d["person_key"],
                    "name": d["name"],
                    "organization": d["org"],
                    "bioguide_id": "M000001" if d["member"] else None,
                    "matched_bioguide_id": None,
                }
                for d in docs
            ]
        ),
        release_dir / "witnesses.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "person_key": d["person_key"],
                    "name": d["name"],
                    "bioguide_id": "M000001" if d["member"] else None,
                }
                for d in docs
            ]
        ),
        release_dir / "people.parquet",
    )

    # Write pinned body_text Parquet
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "body_sha": bytes.fromhex(d["body_sha"]),
                    "parser": "pdf_text",
                    "parser_version": PDF_TEXT_VERSION,
                    "text": d["text"],
                    "page_offsets": [0],
                    "ocr_pages": d["ocr_pages"],
                    "text_sha256": hashlib.sha256(d["text"].encode("utf-8")).digest(),
                }
                for d in docs
            ],
            schema=pa.schema(
                [
                    ("body_sha", pa.binary()),
                    ("parser", pa.string()),
                    ("parser_version", pa.string()),
                    ("text", pa.string()),
                    ("page_offsets", pa.list_(pa.int64())),
                    ("ocr_pages", pa.list_(pa.int32())),
                    ("text_sha256", pa.binary()),
                ]
            ),
        ),
        body_dir / "part-000.parquet",
    )

    # Write prepass Parquet (supports both legacy `acroform_prepass_c118_plus.parquet` and `prepass.py` schema!)
    if legacy_prepass_schema:
        prepass_path = prepass_dir / "acroform_prepass_c118_plus.parquet"
        pq.write_table(
            pa.Table.from_pylist(
                [
                    {
                        "body_sha": d["body_sha"],
                        "congress": d["congress"],
                        "witness_keys": [d["witness_key"]],
                        "fetch_status": "ok",
                        "has_acroform": d["has_acroform"],
                        "non_sig_fields_total": 8 if d["has_acroform"] else 0,
                        "recovered_non_empty_fields": 4 if d["has_acroform"] else 0,
                        "filled_text_fields": 4 if d["has_acroform"] else 0,
                        "is_explicit_na": d["is_explicit_na"],
                        "na_reason": d["na_reason"],
                        "has_substantive_grants": d["has_grant"],
                        "has_substantive_foreign": d["has_foreign"],
                        "has_substantive_fiduciary": d["has_fiduciary"],
                        "grant_table_rows": 1 if d["has_grant"] else 0,
                        "foreign_table_rows": 1 if d["has_foreign"] else 0,
                        "fiduciary_table_rows": 1 if d["has_fiduciary"] else 0,
                        "signature_date": "05/08/2024" if d["has_acroform"] else None,
                        "rendered_acroform_chars": len(d["acro_block"]),
                    }
                    for d in docs
                ]
            ),
            prepass_path,
        )
    else:
        prepass_path = prepass_dir / prepass.ACROFORM_PREPASS_FILENAME
        pq.write_table(
            pa.Table.from_pylist(
                [
                    {
                        "body_sha": d["body_sha"],
                        "parser_version": prepass.ACROFORM_PARSER_VERSION,
                        "pdf_text_version": PDF_TEXT_VERSION,
                        "congress": d["congress"],
                        "eligible": not d["member"],
                        "has_body_text": True,
                        "filename": f"{d['id']}_TTF.pdf",
                        "document_date": d["document_date"],
                        "body_text_pages": 1,
                        "ocr_pages_count": len(d["ocr_pages"]),
                        "fetch_status": "ok",
                        "fetch_error": None,
                        "pdf_bytes": 1024,
                        "parse_error": None,
                        "has_acroform": d["has_acroform"],
                        "pdf_page_count": 1,
                        "non_signature_fields_total": 8 if d["has_acroform"] else 0,
                        "filled_text_fields": 4 if d["has_acroform"] else 0,
                        "checked_buttons": 0,
                        "unchecked_buttons": 0,
                        "recovered_non_empty_fields": 4 if d["has_acroform"] else 0,
                        "gt_non_empty_fields": 4 if d["has_acroform"] else 0,
                        "checkbox_states_recovered_count": 0,
                        "checkbox_states_recovered": [],
                        "missing_from_body_text_count": 1 if d["has_acroform"] else 0,
                        "has_signature_date": d["has_acroform"],
                        "entity_type": "Non-Governmental",
                        "representation": "Organization",
                        "grant_table_rows": 1 if d["has_grant"] else 0,
                        "foreign_table_rows": 1 if d["has_foreign"] else 0,
                        "fiduciary_table_rows": 1 if d["has_fiduciary"] else 0,
                        "other_disclosure_table_rows": 0,
                        "has_rendered_acroform_block": bool(d["acro_block"]),
                        "rendered_acroform_chars": len(d["acro_block"]),
                        "rendered_acroform_sha256": (
                            hashlib.sha256(d["acro_block"].encode()).hexdigest() if d["acro_block"] else None
                        ),
                        "is_explicit_na": d["is_explicit_na"],
                        "na_reason": d["na_reason"],
                        "acroform_checked": True,
                        "has_substantive_grant": d["has_grant"],
                        "has_substantive_foreign": d["has_foreign"],
                        "has_substantive_fiduciary": d["has_fiduciary"],
                        "has_substantive_any": d["has_grant"] or d["has_foreign"] or d["has_fiduciary"],
                        "has_substantive_or_other": d["has_grant"] or d["has_foreign"] or d["has_fiduciary"],
                    }
                    for d in docs
                ],
                schema=prepass.ACROFORM_PREPASS_SCHEMA,
            ),
            prepass_path,
        )

    # Write internal rendered AcroForm blocks Parquet
    blocks_path = prepass_dir / prepass.ACROFORM_RENDERED_BLOCKS_FILENAME
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "audience": pii.CACHE_AUDIENCE,
                    "body_sha": d["body_sha"],
                    "rendered_acroform_block": d["acro_block"],
                }
                for d in docs
                if d["acro_block"]
            ]
        ),
        blocks_path,
    )

    # Write internal_dedupe_signals.parquet for separation audit
    hmac_key = pii.load_or_create_internal_hmac_key(prepass_dir)
    dedupe_rows = [
        pii.extract_internal_dedupe_signals(
            d["text"], body_sha=d["body_sha"], hmac_key=hmac_key, witness_key=d["witness_key"], kind="ttf"
        )
        for d in docs
        if not d["member"]
    ]
    dedupe_path = prepass_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME
    pq.write_table(pii.internal_dedupe_signals_table(dedupe_rows), dedupe_path)

    # Write synthetic spicyentities-cat-v35 tables (d1 matches publishable person; d2 unmatched)
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "entity_kind": "person",
                    "source_system": "ct_witness_appearance",
                    "source_identifier": "0000000000000001",
                    "person_id": "se_person_001",
                    "org_id": None,
                    "is_primary": True,
                }
            ]
        ),
        se_dir / "spicyentities-cat-data" / "tables" / "linked" / "entity-identifiers.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "person_id": "se_person_001",
                    "audience": "publishable",
                }
            ]
        ),
        se_dir / "spicyentities-cat-data" / "tables" / "answers" / "person-crosswalk.parquet",
    )

    return {
        "release_dir": release_dir,
        "body_dir": body_dir,
        "prepass_dir": prepass_dir,
        "prepass_path": prepass_path,
        "blocks_path": blocks_path,
        "dedupe_path": dedupe_path,
        "se_dir": se_dir,
        "docs": {d["id"]: d for d in docs},
    }


def _mock_attach_accept_all(
    cohort_docs,
    prepared_by_sha,
    claims_rows,
    subjects_rows,
    *,
    release_dir,
    runtime_config,
    family="gemini",
):
    del prepared_by_sha, claims_rows, release_dir, runtime_config
    subj_by_sha = {
        s["body_sha"]: s for s in subjects_rows if s.get("family") == family and s.get("grounded") is True
    }
    disps = []
    for d in cohort_docs:
        s = subj_by_sha.get(d.body_sha)
        for lk in d.links:
            disps.append(
                {
                    "link_id": f"{lk['link_key']}:{lk['witness_key']}",
                    "control_id": None,
                    "body_sha": d.body_sha,
                    "link_key": lk["link_key"],
                    "linked_key": lk["witness_key"],
                    "witness_key": lk["witness_key"],
                    "as_of": lk["document_date"],
                    "document_date": lk["document_date"],
                    "subject_index": s["subject_index"] if s else None,
                    "agreeing_claims": [0] if s else [],
                    "org_ok_by_claim": bool(s),
                    "org_ok_by_text": bool(s),
                    "disposition": "accepted_at_appearance" if s else "unresolved_subject",
                    "reason": None if s else "no_grounded_subject",
                }
            )
    return disps


def _mock_gemini_adapter(prompt: str, schema: dict[str, Any], **kwargs: Any) -> AdapterOutput:
    del schema, kwargs
    # Assert input text is NOT pre-scrubbed (raw email still visible to extraction on d1!)
    if "Elena Vance" in prompt:
        assert "elena.vance@gmail.com" in prompt
        assert "[ACROFORM FIELDS]" in prompt
        payload = {
            "document_type": "disclosure_form",
            "signature_date": "05/08/2024",
            "subjects": [{"name_quote": "Elena Vance"}],
            "claims": [
                _make_claim(
                    type="employment",
                    evidence_quote="Position/Title: Research Director\nRepresented Entity: Coastal Climate Lab",
                    organization="Coastal Climate Lab",
                    title="Research Director",
                    current=True,
                ),
                _make_claim(
                    type="federal_grant_contract",
                    evidence_quote="Federal Grants: National Science Foundation grant $850,000 FY2023-FY2024 to Coastal Climate Lab",
                    organization="National Science Foundation",
                    recipient_entity="Coastal Climate Lab",
                    amount_raw="$850,000",
                    fiscal_years="FY2023-FY2024",
                    grant_or_contract_type="grant",
                ),
                _make_claim(
                    type="foreign_gov_payment",
                    evidence_quote="Foreign Payments: Government of Norway climate research payment $120,000 FY2024",
                    foreign_entity="Government of Norway",
                    amount_raw="$120,000",
                    fiscal_years="FY2024",
                    grant_or_contract_type="payment",
                ),
                # Adversarial claim containing raw email -> MUST be rejected at verify.py (`pii_leak_detected`)
                # and NEVER reach public ODCS export!
                _make_claim(
                    type="represented_entity",
                    evidence_quote="Contact: elena.vance@gmail.com (202) 555-0142\nRepresenting: Coastal Climate Lab",
                    organization="Coastal Climate Lab",
                ),
            ],
        }
    elif "Marcus Chen" in prompt:
        assert "[ACROFORM FIELDS]" in prompt
        payload = {
            "document_type": "disclosure_form",
            "signature_date": "03/14/2025",
            "subjects": [{"name_quote": "Marcus Chen"}],
            "claims": [
                _make_claim(
                    type="employment",
                    evidence_quote="Position: Chief Executive Officer, Midwest Grid Alliance",
                    organization="Midwest Grid Alliance",
                    title="Chief Executive Officer",
                    current=True,
                ),
                _make_claim(
                    type="fiduciary",
                    evidence_quote="Fiduciary: Board Member, Energy Transition Council",
                    organization="Energy Transition Council",
                    title="Board Member",
                ),
            ],
        }
    else:
        payload = {
            "document_type": "disclosure_form",
            "signature_date": None,
            "subjects": [{"name_quote": "Priya Patel"}],
            "claims": [
                _make_claim(
                    type="federal_grant_contract",
                    evidence_quote="Federal Grants: HHS grant $400,000 FY2023",
                    organization="HHS",
                    amount_raw="$400,000",
                    fiscal_years="FY2023",
                    grant_or_contract_type="grant",
                )
            ],
        }
    raw = json.dumps(
        {
            "conversation_id": "conv-mock-001",
            "status": "OK",
            "num_turns": 1,
            "duration_seconds": 1.25,
            "usage": {"input_tokens": 500, "output_tokens": 220},
            "response": json.dumps(payload),
        }
    )
    return AdapterOutput(raw_text=raw, extracted_json_str=json.dumps(payload), returncode=0, latency_ms=125.0)


# --- 1. Cohort filtering & deterministic ordering across both prepass schemas ---


@pytest.mark.parametrize("legacy_schema", [True, False])
def test_select_cohort_filtering_and_deterministic_ordering(tmp_path: Path, legacy_schema: bool):
    fx = _build_synthetic_corpus(tmp_path, legacy_prepass_schema=legacy_schema)
    docs = fx["docs"]

    sub_acro, meta = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-acroform",
        congress_min=118,
    )
    # Excludes d3 (no acroform), d4 (explicit N/A), d5 (Member of Congress)
    assert [d.body_sha for d in sub_acro] == sorted([docs["d1"]["body_sha"], docs["d2"]["body_sha"]])
    assert meta["eligible_in_congress_window"] == 4
    assert meta["cohort_matched_before_limit"] == 2

    # Congress filter (--congress-min 119 -> only d2)
    c119_only, _ = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-acroform",
        congress_min=119,
    )
    assert [d.body_sha for d in c119_only] == [docs["d2"]["body_sha"]]

    # substantive-all includes d1, d2, d3 (excludes d4 explicit N/A & d5 Member)
    sub_all, _ = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-all",
        congress_min=118,
    )
    assert {d.body_sha for d in sub_all} == {docs["d1"]["body_sha"], docs["d2"]["body_sha"], docs["d3"]["body_sha"]}

    # non-na includes d1, d2, d3 (excludes d4 explicit N/A & d5 Member)
    non_na, _ = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="non-na",
        congress_min=118,
    )
    assert {d.body_sha for d in non_na} == {docs["d1"]["body_sha"], docs["d2"]["body_sha"], docs["d3"]["body_sha"]}

    # all-eligible includes d1..d4 (still excludes Member d5!)
    all_elig, _ = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="all-eligible",
        congress_min=118,
    )
    assert len(all_elig) == 4
    assert docs["d5"]["body_sha"] not in {d.body_sha for d in all_elig}

    # Deterministic --seed + --limit repeatability
    s1, _ = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-all",
        congress_min=118,
        seed="wave3b-seed",
        limit=2,
    )
    s2, _ = batch_extract.select_cohort(
        prepass_parquet=fx["prepass_path"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-all",
        congress_min=118,
        seed="wave3b-seed",
        limit=2,
    )
    assert [d.body_sha for d in s1] == [d.body_sha for d in s2]
    assert len(s1) == 2


# --- 2. AcroForm rendered block augmentation preserves synthetic non-OCR page invariant ---


def test_augment_text_with_rendered_acroform_block_non_ocr_page_invariant():
    body = "OCR Page 1: Truth in Testimony\nWitness Name: Elena Vance\n"
    block = "\n\n[ACROFORM FIELDS]\nFederal Grants: NSF $850,000 FY2024\n"
    aug_text, aug_offsets, augmented = acroform.augment_text_with_acroform(
        body, [0], None, rendered_block=block
    )
    assert augmented is True
    assert aug_offsets == [0, len(body.encode("utf-8"))]

    # Page 1 is OCR, synthetic Page 2 ([ACROFORM FIELDS]) is NOT OCR!
    doc = verify.Doc(aug_text, aug_offsets, ocr_pages=[1])
    loc_p1, err1 = doc.locate("Elena Vance")
    loc_p2, err2 = doc.locate("Federal Grants: NSF $850,000 FY2024")
    assert err1 is None and loc_p1 is not None and loc_p1.on_ocr_page is True
    assert err2 is None and loc_p2 is not None and loc_p2.on_ocr_page is False


# --- 3. Fail-closed Claude/Opus model policy rejection & git-repo enclave guard ---


def test_fail_closed_model_policy_and_git_repo_refusal(tmp_path: Path):
    fx = _build_synthetic_corpus(tmp_path)
    out_dir = tmp_path / "out_policy"

    with pytest.raises(ValueError, match="Model policy violation|Unsupported"):
        batch_extract.run_batch_extract(
            out_dir=out_dir,
            prepass_dir=fx["prepass_dir"],
            release_dir=fx["release_dir"],
            body_text_glob=fx["body_dir"],
            family="claude",
        )

    with pytest.raises(ValueError, match="Model policy violation|Unsupported"):
        batch_extract.run_batch_extract(
            out_dir=out_dir,
            prepass_dir=fx["prepass_dir"],
            release_dir=fx["release_dir"],
            body_text_glob=fx["body_dir"],
            family="gemini",
            gemini_model="claude-opus-forbidden",
        )

    # Refuse output dir inside a git repository
    fake_git_repo = tmp_path / "fake_repo"
    (fake_git_repo / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="inside a git repository"):
        batch_extract.run_batch_extract(
            out_dir=fake_git_repo / "batch_out",
            prepass_dir=fx["prepass_dir"],
            release_dir=fx["release_dir"],
            body_text_glob=fx["body_dir"],
        )


# --- 4. End-to-end mock-LLM -> verify -> attach -> public ODCS export + 0o700/0o600 + cache hit skip ---


def test_end_to_end_extract_verify_attach_export_and_resumable_cache_skip(tmp_path: Path):
    fx = _build_synthetic_corpus(tmp_path)
    out_dir = tmp_path / "batch_3b_out"

    llm_calls = 0

    def counting_adapter(prompt: str, schema: dict[str, Any], **kwargs: Any) -> AdapterOutput:
        nonlocal llm_calls
        llm_calls += 1
        return _mock_gemini_adapter(prompt, schema, **kwargs)

    # Run 1: cold cache -> invokes mock LLM for d1 and d2 (2 calls)
    receipt1 = batch_extract.run_batch_extract(
        out_dir=out_dir,
        prepass_dir=fx["prepass_dir"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        spicyentities_cat=fx["se_dir"] / "spicyentities-cat-data",
        cohort="substantive-acroform",
        workers=2,
        adapters={"gemini": counting_adapter},
        attach_fn=_mock_attach_accept_all,
        retry_backoff_s=0.0,
    )
    assert llm_calls == 2
    assert receipt1["cohort_stats"]["selected_docs"] == 2
    assert receipt1["cohort_stats"]["acroform_augmented_docs"] == 2
    assert receipt1["extraction_stats"]["completed_ok"] == 2
    assert receipt1["extraction_stats"]["cache_hits"] == 0
    assert receipt1["extraction_stats"]["cache_misses"] == 2
    assert receipt1["input_prescrubbed"] is False

    # Verify PII leak in d1's adversarial claim was rejected at verify time and 0 leaks reached public export!
    assert receipt1["verification_stats"]["pii_leaks_rejected_at_verify"] == 1
    assert receipt1["verification_stats"]["rejection_reasons"].get("pii_leak_detected") == 1
    assert receipt1["verification_stats"]["verified_on_ocr_page"] == 0  # all AcroForm quotes on synthetic non-OCR page!
    assert receipt1["verification_stats"]["verified_on_non_ocr_page"] == 5

    # Verify public ODCS Parquet tables (career: 2 employment + 1 fiduciary = 3; grant: 1 federal + 1 foreign = 2)
    pub = receipt1["public_export"]
    assert pub["pii_gate_passed"] is True
    assert pub["pii_leaks_total"] == 0
    assert pub["career_claims_rows"] == 3
    assert pub["grant_disclosures_rows"] == 2
    assert pub["career_claims_by_type"] == {"employment": 2, "fiduciary": 1}
    assert pub["grant_disclosures_by_type"] == {"federal_grant_contract": 1, "foreign_gov_payment": 1}
    assert pub["federal_grant_contract_total_usd"] == 850000.0
    assert pub["foreign_gov_payment_total_usd"] == 120000.0
    assert pub["distinct_witnesses_public_combined"] == 2

    # Check exported files & zero PII / zero person_key / zero HMAC columns
    career_tbl = pq.read_table(out_dir / "public" / "witness_career_claims.parquet")
    grant_tbl = pq.read_table(out_dir / "public" / "witness_grant_disclosures.parquet")
    assert "person_key" not in career_tbl.column_names
    assert "person_key" not in grant_tbl.column_names
    assert (out_dir / "public" / "export_receipt.json").is_file()
    assert (out_dir / "batch_extract_receipt.json").is_file()
    assert all(r["on_ocr_page"] is False for r in grant_tbl.to_pylist())

    # Check internal enclave permissions (0o700 dir, 0o600 every file, audience="internal_evidence_only")
    internal_dir = out_dir / "internal"
    assert stat.S_IMODE(internal_dir.stat().st_mode) == 0o700
    for f in internal_dir.iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, f"{f.name} had mode {oct(stat.S_IMODE(f.stat().st_mode))}"
    comp_lines = (internal_dir / "completions-v3.jsonl").read_text().splitlines()
    assert len(comp_lines) == 2
    assert all(json.loads(line)["audience"] == "internal_evidence_only" for line in comp_lines)
    assert set(pq.read_table(internal_dir / "claims.parquet").column("audience").to_pylist()) == {
        "internal_evidence_only"
    }

    # Check SpicyEntities ct_witness_appearance join coverage (1 of 2 matched -> 50.0%)
    se = receipt1["spicyentities_join_coverage"]
    assert se["join_key"] == "ct_witness_appearance"
    assert se["forbids_person_key_join"] is True
    assert se["buckets"]["public_exported_combined"]["matched_ct_witness_appearance"] == 1
    assert se["buckets"]["public_exported_combined"]["join_rate_pct"] == 50.0
    assert se["buckets"]["public_exported_combined"]["publishable_person_ids"] == 1

    # Run 2: resumable cache hit skip -> 0 new LLM calls!
    receipt2 = batch_extract.run_batch_extract(
        out_dir=out_dir,
        prepass_dir=fx["prepass_dir"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-acroform",
        workers=2,
        adapters={"gemini": counting_adapter},
        attach_fn=_mock_attach_accept_all,
        retry_backoff_s=0.0,
    )
    assert llm_calls == 2  # ZERO additional calls!
    assert receipt2["extraction_stats"]["cache_hits"] == 2
    assert receipt2["extraction_stats"]["cache_misses"] == 0
    assert receipt2["extraction_stats"]["completed_ok"] == 2
    assert receipt2["public_export"]["career_claims_rows"] == 3
    assert receipt2["public_export"]["grant_disclosures_rows"] == 2

    # Run 3: --skip-llm replay -> still 0 new LLM calls and identical export counts
    receipt3 = batch_extract.run_batch_extract(
        out_dir=out_dir,
        prepass_dir=fx["prepass_dir"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-acroform",
        skip_llm=True,
        attach_fn=_mock_attach_accept_all,
    )
    assert llm_calls == 2
    assert receipt3["public_export"]["career_claims_rows"] == 3
    assert receipt3["public_export"]["grant_disclosures_rows"] == 2


# --- 5. Automatic single transient retry recovery & fail-fast quota/auth abort ---


def test_transient_retry_recovery_and_quota_fail_fast(tmp_path: Path):
    fx = _build_synthetic_corpus(tmp_path)
    out_retry = tmp_path / "out_retry"

    attempts: dict[str, int] = {}

    def flaky_adapter(prompt: str, schema: dict[str, Any], **kwargs: Any) -> AdapterOutput:
        key = "d1" if "Elena Vance" in prompt else "d2"
        attempts[key] = attempts.get(key, 0) + 1
        if key == "d1" and attempts[key] == 1:
            return AdapterOutput(raw_text="", returncode=-1, error="timeout after 300.0s", latency_ms=50.0)
        return _mock_gemini_adapter(prompt, schema, **kwargs)

    receipt = batch_extract.run_batch_extract(
        out_dir=out_retry,
        prepass_dir=fx["prepass_dir"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-acroform",
        workers=1,
        transient_retries=1,
        retry_backoff_s=0.0,
        adapters={"gemini": flaky_adapter},
        attach_fn=_mock_attach_accept_all,
    )
    assert attempts["d1"] == 2
    assert attempts["d2"] == 1
    assert receipt["extraction_stats"]["completed_ok"] == 2
    assert receipt["extraction_stats"]["transient_retries_attempted"] == 1
    assert receipt["extraction_stats"]["transient_retries_recovered"] == 1

    # Hard quota error must NOT be retried and must trip stop_after_quota_errors immediately
    out_quota = tmp_path / "out_quota"
    quota_calls = 0

    def quota_adapter(prompt: str, schema: dict[str, Any], **kwargs: Any) -> AdapterOutput:
        nonlocal quota_calls
        del prompt, schema, kwargs
        quota_calls += 1
        return AdapterOutput(raw_text="", returncode=1, error="RESOURCE_EXHAUSTED: 429 quota exceeded", latency_ms=10.0)

    q_receipt = batch_extract.run_batch_extract(
        out_dir=out_quota,
        prepass_dir=fx["prepass_dir"],
        release_dir=fx["release_dir"],
        body_text_glob=fx["body_dir"],
        cohort="substantive-acroform",
        workers=1,
        transient_retries=1,
        stop_after_quota_errors=1,
        retry_backoff_s=0.0,
        adapters={"gemini": quota_adapter},
        attach_fn=_mock_attach_accept_all,
    )
    assert quota_calls == 1  # Zero retry on quota error, aborted after 1st doc!
    assert q_receipt["extraction_stats"]["quota_or_auth_failures"] == 1
    assert q_receipt["extraction_stats"]["aborted_early"] is True
    assert q_receipt["extraction_stats"]["transient_retries_attempted"] == 0


# --- 6. Verify year range & inverted year guard aligned with export_odcs ---


def test_verify_rejects_inverted_and_out_of_range_years():
    text = "Witness Name: Jane Doe\nServed as Director at Acme Corp 2024-2022 and Fellow at Beta Lab 2088.\n"
    payload = {
        "document_type": "biography",
        "signature_date": None,
        "subjects": [{"name_quote": "Jane Doe"}],
        "claims": [
            _make_claim(
                evidence_quote="Served as Director at Acme Corp 2024-2022",
                organization="Acme Corp",
                title="Director",
                start_year="2024",
                end_year="2022",
                current=False,
            ),
            _make_claim(
                evidence_quote="Fellow at Beta Lab 2088",
                organization="Beta Lab",
                title="Fellow",
                start_year="2088",
                current=False,
            ),
        ],
    }
    res = verify.verify_payload(payload, verify.Doc(text, [0], []), kind="bio")
    assert res["claims"][0]["verified"] is False
    assert "end_year_before_start_year" in res["claims"][0]["reasons"]
    assert res["claims"][1]["verified"] is False
    assert "start_year_out_of_range" in res["claims"][1]["reasons"]


def test_no_hardcoded_developer_home_paths_and_trailing_empty_ocr_page():
    src = Path(batch_extract.__file__).read_text(encoding="utf-8")
    assert "/Users/" not in src
    assert "/home/" not in src

    # Trailing 0-byte OCR page must still advance to a synthetic non-OCR page for appended AcroForm text.
    body = "OCR page one txt"
    aug_t, aug_offsets, augmented = acroform.augment_text_with_acroform(
        body,
        [0, len(body.encode("utf-8"))],
        rendered_block="\n\n[ACROFORM FIELDS]\nGrant: NSF $500,000\n",
    )
    assert augmented is True
    assert len(aug_offsets) == 3
    doc = verify.Doc(aug_t, aug_offsets, ocr_pages=[1, 2])
    quote_pos = aug_t.encode("utf-8").index(b"Grant: NSF $500,000")
    assert doc.page_of_byte(quote_pos) == 3
    assert doc.page_of_byte(quote_pos) not in doc.ocr_pages


"""Unit tests and planted negative controls for deterministic J0-3 SpicyEntities org cross-linking."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_docmeta.witness_claims import batch_extract, export_odcs
from congress_docmeta.witness_claims.spicyentities_org_link import (
    SPICYENTITIES_ORG_MATCH_TIERS,
    SpicyEntitiesOrgLinker,
    normalize_org_label,
    strip_trailing_location,
)

VALID_WK_A = "089eb0277fa2f1bc"
VALID_WK_B = "26ad247d657d9083"
VALID_SHA_A = "a" * 64
VALID_SHA_B = "b" * 64


def _build_synthetic_spicyentities_cat(root: Path, *, layout: str = "ddk") -> Path:
    """Create a rich synthetic SpicyEntities catalog with active/inactive, publishable/internal,
    federal agencies, multi-SAM collisions, unique IPEDS/SEC/FDIC/ROR orgs, state agencies, and FEC PACs."""
    orgs = [
        # Federal agencies (active + publishable)
        ("org:0000000000000001", "Energy Department", "federal_agency", "active", "publishable"),
        ("org:0000000000000002", "Agriculture Department", "federal_agency", "active", "publishable"),
        ("org:0000000000000003", "Defense Department", "federal_agency", "active", "publishable"),
        ("org:0000000000000004", "Transportation Department", "federal_agency", "active", "publishable"),
        ("org:0000000000000005", "Federal Emergency Management Agency", "federal_agency", "active", "publishable"),
        ("org:0000000000000006", "Forest Service", "federal_agency", "active", "publishable"),
        ("org:0000000000000007", "Federal Reserve System", "federal_agency", "active", "publishable"),
        # Congressional committee (tests house_committee false-positive guard for "Foreign Affairs")
        ("org:0000000000000008", "Foreign Affairs Committee", "congressional_committee", "active", "publishable"),
        # Multi-SAM collision BROKEN by unique IPEDS university (Georgetown University)
        ("org:0000000000000010", "Georgetown University", "postsecondary_institution", "active", "publishable"),
        ("org:0000000000000011", "GEORGETOWN UNIVERSITY", "sam_registrant", "active", "publishable"),
        ("org:0000000000000012", "GEORGETOWN UNIVERSITY THE", "sam_registrant", "active", "publishable"),
        # Multi-SAM collision BROKEN by unique SEC issuer (General Motors)
        ("org:0000000000000020", "General Motors Co", "sec_registrant", "active", "publishable"),
        ("org:0000000000000021", "General Motors LLC", "sam_registrant", "active", "publishable"),
        ("org:0000000000000022", "GENERAL MOTORS COMPANY", "sam_registrant", "active", "publishable"),
        # Multi-SAM collision BROKEN by unique FDIC bank
        ("org:0000000000000025", "First National Community Bank", "fdic_insured_institution", "active", "publishable"),
        ("org:0000000000000026", "FIRST NATIONAL COMMUNITY BANK INC", "sam_registrant", "active", "publishable"),
        # Multi-SAM collision BROKEN by unique ROR research institute
        ("org:0000000000000027", "Woods Hole Oceanographic Institution", "research_org", "active", "publishable"),
        ("org:0000000000000028", "WOODS HOLE OCEANOGRAPHIC INSTITUTION INC", "sam_registrant", "active", "publishable"),
        # Planted negative control: AMBIGUOUS multi-SAM collision with NO authoritative org (must return None!)
        ("org:0000000000000030", "THE RAND CORPORATION", "sam_registrant", "active", "publishable"),
        ("org:0000000000000031", "RAND CORPORATION", "sam_registrant", "active", "publishable"),
        # Unique active publishable SAM org (also has an FEC PAC with same normalized name -> non-FEC wins!)
        ("org:0000000000000040", "THE BROOKINGS INSTITUTION", "sam_registrant", "active", "publishable"),
        ("org:0000000000000041", "BROOKINGS INSTITUTION", "political_committee", "active", "publishable"),
        # Planted negative control: ONLY an FEC committee (must NOT match ordinary org string)
        ("org:0000000000000042", "ACME WIDGETS COMMITTEE", "political_committee", "active", "publishable"),
        # Planted negative control: INACTIVE org & INTERNAL_EVIDENCE_ONLY org (must NEVER match!)
        ("org:0000000000000050", "Defunct Aerospace Labs", "sam_registrant", "inactive", "publishable"),
        ("org:0000000000000051", "Internal Quarantine Think Tank", "sam_registrant", "active", "internal_evidence_only"),
        # Planted negative control: short single-word SAM org & county SAM org
        ("org:0000000000000060", "WING LLC", "sam_registrant", "active", "publishable"),
        ("org:0000000000000061", "CLINTON COUNTY", "sam_registrant", "active", "publishable"),
        ("org:0000000000000062", "STATE OF FLORIDA", "sam_registrant", "active", "publishable"),
        # Multi-campus university (must NOT strip ", Berkeley" into "University of California")
        ("org:0000000000000070", "University of California-Berkeley", "postsecondary_institution", "active", "publishable"),
        ("org:0000000000000071", "University of California", "postsecondary_system", "active", "publishable"),
        # Explicit state agency registered in SAM (matches ONLY its own state name, never federal!)
        ("org:0000000000000080", "TEXAS DEPARTMENT OF TRANSPORTATION", "sam_registrant", "active", "publishable"),
        # Planted negative controls ported from seed-v41 blind audit:
        # SAM franchisee with DBA label ("Sylvan Learning Center"), IPEDS vocational trade-school homonym,
        # IPEDS bare state system ("State of New Jersey"), and federal CMS for corporate-suffix collision check.
        ("org:0000000000000090", "H E MOINI LLC", "sam_registrant", "active", "publishable"),
        ("org:0000000000000091", "Manhattan Institute", "postsecondary_institution", "active", "publishable"),
        ("org:0000000000000092", "State of New Jersey", "postsecondary_system", "active", "publishable"),
        ("org:0000000000000093", "Centers for Medicare & Medicaid Services", "federal_agency", "active", "publishable"),
    ]

    ids = [
        ("organization", "federal_agencies", "energy-department", None, "org:0000000000000001", True, None),
        ("organization", "federal_agencies", "agriculture-department", None, "org:0000000000000002", True, None),
        ("organization", "federal_agencies", "defense-department", None, "org:0000000000000003", True, None),
        ("organization", "federal_agencies", "transportation-department", None, "org:0000000000000004", True, None),
        ("organization", "federal_agencies", "federal-emergency-management-agency", None, "org:0000000000000005", True, None),
        ("organization", "federal_agencies", "forest-service", None, "org:0000000000000006", True, None),
        ("organization", "federal_agencies", "federal-reserve-system", None, "org:0000000000000007", True, None),
        ("organization", "house_committee", "hsfa00", None, "org:0000000000000008", True, None),
        ("organization", "ipeds_unitid", "131496", None, "org:0000000000000010", True, None),
        ("organization", "sam", "UEIGEO000001", None, "org:0000000000000011", True, None),
        ("organization", "sam", "UEIGEO000002", None, "org:0000000000000012", True, None),
        ("organization", "sec", "0001467858", None, "org:0000000000000020", True, None),
        ("organization", "sam", "UEIGM0000001", None, "org:0000000000000021", True, None),
        ("organization", "sam", "UEIGM0000002", None, "org:0000000000000022", True, None),
        ("organization", "fdic_cert", "12345", None, "org:0000000000000025", True, None),
        ("organization", "sam", "UEIBANK00001", None, "org:0000000000000026", True, None),
        ("organization", "ror", "03zbnzt98", None, "org:0000000000000027", True, None),
        ("organization", "sam", "UEIWHOI00001", None, "org:0000000000000028", True, None),
        ("organization", "sam", "UEIRAND00001", None, "org:0000000000000030", True, None),
        ("organization", "sam", "UEIRAND00002", None, "org:0000000000000031", True, None),
        ("organization", "sam", "UEIBROOK0001", None, "org:0000000000000040", True, None),
        ("organization", "fec_committee", "C00999001", None, "org:0000000000000041", True, None),
        ("organization", "fec_committee", "C00999002", None, "org:0000000000000042", True, None),
        ("organization", "sam", "UEIDEFUNCT01", None, "org:0000000000000050", True, None),
        ("organization", "sam", "UEIINTERN001", None, "org:0000000000000051", True, None),
        ("organization", "sam", "UEIWING00001", None, "org:0000000000000060", True, None),
        ("organization", "sam", "UEICLINT0001", None, "org:0000000000000061", True, None),
        ("organization", "sam", "UEIFL0000001", None, "org:0000000000000062", True, None),
        ("organization", "ipeds_unitid", "110635", None, "org:0000000000000070", True, None),
        ("organization", "ipeds_system", "UC-SYS", None, "org:0000000000000071", True, None),
        ("organization", "sam", "UEITXDOT0001", None, "org:0000000000000080", True, None),
        ("organization", "sam", "UEIMOINI0001", None, "org:0000000000000090", True, None),
        ("organization", "ipeds_unitid", "461351", None, "org:0000000000000091", True, None),
        ("organization", "ipeds_system", "NJ-SYS", None, "org:0000000000000092", True, None),
        ("organization", "federal_agencies", "centers-for-medicare-medicaid-services", None, "org:0000000000000093", True, None),
    ]

    labels = [
        ("org:0000000000000008", "alias", "Foreign Affairs", "organization"),
        ("org:0000000000000008", "alias", "House Committee on Foreign Affairs", "organization"),
        ("org:0000000000000040", "short", "BROOK", "organization"),
        ("org:0000000000000060", "short", "TRM", "organization"),
        ("org:0000000000000090", "dba", "Sylvan Learning Center", "organization"),
        ("org:0000000000000010", "alias", "Georgetown", "organization"),
    ]

    orgs_tbl = pa.Table.from_pylist(
        [
            {
                "org_id": oid,
                "canonical_name": name,
                "org_kind": kind,
                "parent_org_id": None,
                "state": None,
                "country": "US",
                "status": status,
                "audience": audience,
            }
            for oid, name, kind, status, audience in orgs
        ]
    )
    ids_tbl = pa.Table.from_pylist(
        [
            {
                "entity_kind": ek,
                "source_system": sys_name,
                "source_identifier": sid,
                "person_id": pid,
                "org_id": oid,
                "is_primary": is_p,
                "valid_through": vt,
            }
            for ek, sys_name, sid, pid, oid, is_p, vt in ids
        ],
        schema=pa.schema(
            [
                ("entity_kind", pa.string()),
                ("source_system", pa.string()),
                ("source_identifier", pa.string()),
                ("person_id", pa.string()),
                ("org_id", pa.string()),
                ("is_primary", pa.bool_()),
                ("valid_through", pa.date32()),
            ]
        ),
    )
    lbls_tbl = pa.Table.from_pylist(
        [
            {
                "entity_id": eid,
                "label_kind": lkind,
                "label": lbl,
                "entity_kind": ekind,
            }
            for eid, lkind, lbl, ekind in labels
        ]
    )

    if layout == "ddk":
        linked_dir = root / "spicyentities-cat-data" / "tables" / "linked"
        linked_dir.mkdir(parents=True, exist_ok=True)
        pq.write_table(orgs_tbl, linked_dir / "organizations.parquet")
        pq.write_table(ids_tbl, linked_dir / "entity-identifiers.parquet")
        pq.write_table(lbls_tbl, linked_dir / "entity-labels.parquet")
        return root / "spicyentities-cat-data"

    # Flat published release layout
    root.mkdir(parents=True, exist_ok=True)
    pq.write_table(orgs_tbl, root / "organizations.parquet")
    pq.write_table(ids_tbl, root / "entity_identifiers.parquet")
    pq.write_table(lbls_tbl, root / "entity_labels.parquet")
    return root


def test_normalize_and_strip_trailing_location_guards():
    assert normalize_org_label("The Brookings Institution, Inc.") == "brookings institution"
    assert normalize_org_label("Federal Emergency Management Agency (FEMA)") == "federal emergency management agency"

    # Recovers ", City, ST" and ", Washington, D.C."
    assert strip_trailing_location("Brookings Institution, Washington, D.C.") == "Brookings Institution"
    assert strip_trailing_location("Georgetown University, Washington, DC") == "Georgetown University"
    assert strip_trailing_location("Department of Defense, Arlington, VA") == "Department of Defense"
    assert strip_trailing_location("Woods Hole Oceanographic Institution, Woods Hole, Massachusetts") == (
        "Woods Hole Oceanographic Institution"
    )

    # Protects multi-campus universities, counties/cities, bare states, hometowns, and short/generic heads
    assert strip_trailing_location("University of California, Berkeley") is None
    assert strip_trailing_location("Columbia, South Carolina") is None
    assert strip_trailing_location("Philadelphia, Pennsylvania") is None
    assert strip_trailing_location("Clinton County, New York") is None
    assert strip_trailing_location("Fruit Heights City, Utah") is None
    assert strip_trailing_location("State of Florida, Tallahassee, FL") is None
    assert strip_trailing_location("Wing, Palo Alto, CA") is None
    assert strip_trailing_location("Department, Washington, DC") is None


def test_org_linker_positive_and_planted_negative_controls(tmp_path):
    cat_dir = _build_synthetic_spicyentities_cat(tmp_path / "cat", layout="ddk")
    linker = SpicyEntitiesOrgLinker.from_catalog(cat_dir)
    assert linker is not None

    # --- Positive controls ---
    # 1. Standard & inverted federal agency names + parenthetical acronym + sub-agency
    m = linker.resolve_organization("Department of Energy")
    assert m is not None and m.org_id == "org:0000000000000001" and m.match_tier == "federal_agency_exact"

    m = linker.resolve_organization("Energy Department")
    assert m is not None and m.org_id == "org:0000000000000001" and m.match_tier == "federal_agency_exact"

    m = linker.resolve_organization("U.S. Department of Agriculture")
    assert m is not None and m.org_id == "org:0000000000000002" and m.match_tier == "federal_agency_exact"

    m = linker.resolve_organization("Federal Emergency Management Agency (FEMA)")
    assert m is not None and m.org_id == "org:0000000000000005" and m.match_tier == "federal_agency_exact"

    m = linker.resolve_organization("USDA Forest Service")
    assert m is not None and m.org_id == "org:0000000000000006" and m.match_tier == "federal_agency_exact"

    m = linker.resolve_organization("Board of Governors of the Federal Reserve System")
    assert m is not None and m.org_id == "org:0000000000000007" and m.match_tier == "federal_agency_exact"

    # 2. Trailing ", City, ST" recovery (federal + authoritative + unique publishable)
    m = linker.resolve_organization("Department of Defense, Arlington, VA")
    assert m is not None and m.org_id == "org:0000000000000003" and m.match_tier == "federal_agency_loc_stripped"

    m = linker.resolve_organization("Federal Reserve Board, Washington, D.C.")
    assert m is not None and m.org_id == "org:0000000000000007" and m.match_tier == "federal_agency_loc_stripped"

    m = linker.resolve_organization("Brookings Institution, Washington, DC")
    assert m is not None and m.org_id == "org:0000000000000040" and m.match_tier == "publishable_unique_loc_stripped"

    m = linker.resolve_organization("Georgetown University, Washington, DC")
    assert m is not None and m.org_id == "org:0000000000000010" and m.match_tier == "authoritative_unique_loc_stripped"

    # 3. Multi-SAM-UEI tie-breaking via unique IPEDS / SEC / FDIC / ROR
    m = linker.resolve_organization("Georgetown University")
    assert m is not None and m.org_id == "org:0000000000000010" and m.match_tier == "authoritative_unique_exact"

    m = linker.resolve_organization("General Motors")
    assert m is not None and m.org_id == "org:0000000000000020" and m.match_tier == "authoritative_unique_exact"

    m = linker.resolve_organization("First National Community Bank")
    assert m is not None and m.org_id == "org:0000000000000025" and m.match_tier == "authoritative_unique_exact"

    m = linker.resolve_organization("Woods Hole Oceanographic Institution")
    assert m is not None and m.org_id == "org:0000000000000027" and m.match_tier == "authoritative_unique_exact"

    # 4. Unique non-FEC publishable org beats co-named FEC committee
    m = linker.resolve_organization("The Brookings Institution")
    assert m is not None and m.org_id == "org:0000000000000040" and m.match_tier == "publishable_unique_exact"

    # 5. Multi-campus university matches its specific campus (never collapsed to system)
    m = linker.resolve_organization("University of California, Berkeley")
    assert m is not None and m.org_id == "org:0000000000000070" and m.match_tier == "authoritative_unique_exact"

    # 6. Explicit congressional committee name resolves; bare magazine title "Foreign Affairs" does NOT!
    m = linker.resolve_organization("House Committee on Foreign Affairs")
    assert m is not None and m.org_id == "org:0000000000000008" and m.match_tier == "gov_unique_exact"
    assert linker.resolve_organization("Foreign Affairs") is None

    # 7. State agency resolves to its own state org (if uniquely present), NEVER to federal agency
    m = linker.resolve_organization("Texas Department of Transportation")
    assert m is not None and m.org_id == "org:0000000000000080" and m.match_tier == "publishable_unique_exact"

    # --- Planted Negative Controls (ALL MUST return None!) ---
    # N1: State agencies must NEVER conflate with federal agencies
    assert linker.resolve_organization("Virginia Department of Agriculture") is None
    assert linker.resolve_organization("California Department of Energy") is None
    assert linker.resolve_organization("Department of Transportation, Austin, Texas") is None
    assert linker.resolve_organization("Department of Defense, State of Florida") is None

    # N2: Generic / placeholder / bare-state / short tokens must NEVER resolve
    for blocked in (
        "",
        "   ",
        "None",
        "N/A",
        "Self",
        "Self-Employed",
        "Department",
        "University",
        "U.S. Congress",
        "White House",
        "State of Florida",
        "Florida",
        "Wing",
        "TRM",
        "BROOK",
        "CSIS",
        "Georgetown University; Brookings Institution",
    ):
        assert linker.resolve_organization(blocked) is None, f"Negative control unexpectedly matched: {blocked!r}"

    # N3: Ambiguous multi-SAM collision without unique authoritative org must return None
    assert linker.resolve_organization("RAND Corporation") is None
    assert linker.resolve_organization("The RAND Corporation") is None

    # N4: Inactive, internal_evidence_only, and standalone FEC-only orgs must NEVER match
    assert linker.resolve_organization("Defunct Aerospace Labs") is None
    assert linker.resolve_organization("Internal Quarantine Think Tank") is None
    assert linker.resolve_organization("Acme Widgets Committee") is None

    # N5: Local county/city + state must NEVER strip state and collide with another state's county
    assert linker.resolve_organization("Clinton County, New York") is None

    # N6: Seed-v41 blind-audit negative controls (SAM DBA franchisee, IPEDS trade-school homonym,
    # IPEDS bare state system, corporate-suffixed commercial firm vs federal acronym, bare city IPEDS alias)
    assert linker.resolve_organization("Sylvan Learning Center") is None
    assert linker.resolve_organization("Manhattan Institute, New York, NY") is None
    assert linker.resolve_organization("State of New Jersey") is None
    assert linker.resolve_organization("CMS Corporation") is None
    assert linker.resolve_organization("Georgetown") is None

    # Also verify published flat release layout works identically
    flat_dir = _build_synthetic_spicyentities_cat(tmp_path / "flat", layout="flat")
    flat_linker = SpicyEntitiesOrgLinker.from_catalog(flat_dir)
    assert flat_linker is not None
    assert flat_linker.resolve_organization("Department of Energy").org_id == "org:0000000000000001"
    assert flat_linker.resolve_recipient("Georgetown University").org_id == "org:0000000000000010"


def _sample_career_row(org: str, *, claim_index: int = 0) -> dict[str, Any]:
    return {
        "witness_key": VALID_WK_A,
        "body_sha": VALID_SHA_A,
        "claim_index": claim_index,
        "type": "employment",
        "document_type": "biography",
        "organization": org,
        "normalized_organization": org,
        "parent_body": None,
        "normalized_parent_body": None,
        "title": "Senior Fellow",
        "normalized_title": "Senior Fellow",
        "field": None,
        "normalized_field": None,
        "degree_level": None,
        "start_year": "2021",
        "end_year": "2024",
        "year": None,
        "date_scope": "role_exact",
        "as_of_date": "2025-03-10",
        "evidence_quote": f"Served as Senior Fellow at {org} (2021-2024).",
        "verbatim": f"Served as Senior Fellow at {org} (2021-2024).",
        "start_byte": 10 + claim_index * 100,
        "end_byte": 60 + claim_index * 100,
        "on_ocr_page": False,
        "ocr_repaired": False,
        "verified": True,
        "attachment_status": "accepted_at_appearance",
    }


def _sample_grant_row(recipient: str | None, *, claim_index: int = 0) -> dict[str, Any]:
    return {
        "witness_key": VALID_WK_B,
        "body_sha": VALID_SHA_B,
        "claim_index": claim_index,
        "type": "federal_grant_contract",
        "document_type": "disclosure_form",
        "organization": "National Science Foundation",
        "normalized_organization": "National Science Foundation",
        "recipient_entity": recipient,
        "foreign_entity": None,
        "grant_or_contract_type": "grant",
        "amount_raw": "$500,000",
        "amount_usd": 500000.0,
        "fiscal_years": "FY2024",
        "signature_date_iso": "2025-04-25",
        "evidence_quote": f"NSF grant ($500,000, FY2024) to {recipient or 'witness'}.",
        "verbatim": f"NSF grant ($500,000, FY2024) to {recipient or 'witness'}.",
        "start_byte": 10 + claim_index * 100,
        "end_byte": 70 + claim_index * 100,
        "on_ocr_page": False,
        "ocr_repaired": False,
        "verified": True,
        "attachment_status": "accepted_at_appearance",
    }


def test_export_odcs_with_and_without_spicyentities_cat(tmp_path):
    cat_dir = _build_synthetic_spicyentities_cat(tmp_path / "cat", layout="ddk")
    claims = [
        _sample_career_row("Department of Energy", claim_index=0),
        _sample_career_row("Georgetown University, Washington, DC", claim_index=1),
        _sample_career_row("Virginia Department of Agriculture", claim_index=2),
        _sample_career_row("RAND Corporation", claim_index=3),
        _sample_grant_row("General Motors", claim_index=4),
        _sample_grant_row("Wing", claim_index=5),
    ]

    # 1. Without --spicyentities-cat: both columns exist, strictly nullable (all None), zero PII leaks
    out_unlinked = tmp_path / "public_unlinked"
    receipt_unlinked = export_odcs.export_public_witness_profiles(claims, out_unlinked)
    assert receipt_unlinked["spicyentities_org_links"]["enabled"] is False
    assert receipt_unlinked["spicyentities_org_links"]["career_claims_linked"] == 0
    assert receipt_unlinked["spicyentities_org_links"]["grant_disclosures_linked"] == 0
    assert receipt_unlinked["pii_audit"]["passed"] is True

    c_unlinked = pq.read_table(out_unlinked / "witness_career_claims.parquet").to_pylist()
    g_unlinked = pq.read_table(out_unlinked / "witness_grant_disclosures.parquet").to_pylist()
    assert all(r["spicyentities_org_id"] is None and r["spicyentities_org_match_tier"] is None for r in c_unlinked)
    assert all(r["spicyentities_org_id"] is None and r["spicyentities_org_match_tier"] is None for r in g_unlinked)

    # 2. With --spicyentities-cat: deterministic org links populated on matched rows, null on negative controls!
    out_linked = tmp_path / "public_linked"
    receipt_linked = export_odcs.export_public_witness_profiles(
        claims,
        out_linked,
        spicyentities_cat=cat_dir,
    )
    assert receipt_linked["spicyentities_org_links"]["enabled"] is True
    assert receipt_linked["spicyentities_org_links"]["career_claims_linked"] == 2
    assert receipt_linked["spicyentities_org_links"]["grant_disclosures_linked"] == 1
    assert receipt_linked["pii_audit"]["passed"] is True

    c_by_org = {r["organization"]: r for r in pq.read_table(out_linked / "witness_career_claims.parquet").to_pylist()}
    assert c_by_org["Department of Energy"]["spicyentities_org_id"] == "org:0000000000000001"
    assert c_by_org["Department of Energy"]["spicyentities_org_match_tier"] == "federal_agency_exact"
    assert c_by_org["Georgetown University, Washington, DC"]["spicyentities_org_id"] == "org:0000000000000010"
    assert c_by_org["Georgetown University, Washington, DC"]["spicyentities_org_match_tier"] == "authoritative_unique_loc_stripped"
    assert c_by_org["Virginia Department of Agriculture"]["spicyentities_org_id"] is None
    assert c_by_org["RAND Corporation"]["spicyentities_org_id"] is None

    g_by_rec = {r["recipient_entity"]: r for r in pq.read_table(out_linked / "witness_grant_disclosures.parquet").to_pylist()}
    assert g_by_rec["General Motors"]["spicyentities_org_id"] == "org:0000000000000020"
    assert g_by_rec["General Motors"]["spicyentities_org_match_tier"] == "authoritative_unique_exact"
    assert g_by_rec["Wing"]["spicyentities_org_id"] is None
    assert g_by_rec["Wing"]["spicyentities_org_match_tier"] is None


def test_export_odcs_rejects_half_populated_or_malformed_org_link():
    bad_half = _sample_career_row("Department of Energy")
    bad_half["spicyentities_org_id"] = "org:0000000000000001"
    bad_half["spicyentities_org_match_tier"] = None
    with pytest.raises(ValueError, match="both be null or both be populated"):
        export_odcs.build_public_tables([bad_half])

    bad_id = _sample_career_row("Department of Energy")
    bad_id["spicyentities_org_id"] = "person:0000000000000001"
    bad_id["spicyentities_org_match_tier"] = SPICYENTITIES_ORG_MATCH_TIERS[0]
    with pytest.raises(ValueError, match="invalid spicyentities_org_id"):
        export_odcs.build_public_tables([bad_id])

    bad_tier = _sample_grant_row("General Motors")
    bad_tier["spicyentities_org_id"] = "org:0000000000000020"
    bad_tier["spicyentities_org_match_tier"] = "fuzzy_guess"
    with pytest.raises(ValueError, match="invalid spicyentities_org_match_tier"):
        export_odcs.build_public_tables([bad_tier])


def test_export_odcs_fails_closed_on_missing_spicyentities_cat(tmp_path):
    with pytest.raises(FileNotFoundError):
        export_odcs.build_public_tables(
            [_sample_career_row("Department of Energy")],
            spicyentities_cat=tmp_path / "does-not-exist",
        )


def test_export_odcs_cli_passes_spicyentities_cat(tmp_path):
    cat_dir = _build_synthetic_spicyentities_cat(tmp_path / "cat", layout="ddk")
    run_dir = tmp_path / "run"
    prompt_dir = run_dir / "runs" / "v3"
    prompt_dir.mkdir(parents=True)

    claims = [
        {
            "family": "gemini",
            "body_sha": VALID_SHA_A,
            "claim_index": 0,
            "subject_index": 0,
            "type": "employment",
            "organization": "Department of Energy",
            "normalized_organization": "Department of Energy",
            "recipient_entity": None,
            "foreign_entity": None,
            "grant_or_contract_type": None,
            "amount_raw": None,
            "amount_usd": None,
            "fiscal_years": None,
            "signature_date_iso": None,
            "parent_body": None,
            "normalized_parent_body": None,
            "title": "Senior Advisor",
            "normalized_title": "Senior Advisor",
            "field": None,
            "normalized_field": None,
            "degree_level": None,
            "start_year": "2022",
            "end_year": "2024",
            "year": None,
            "date_scope": "role_exact",
            "verbatim": "Senior Advisor at Department of Energy (2022-2024).",
            "start_byte": 10,
            "end_byte": 60,
            "on_ocr_page": False,
            "ocr_repaired": False,
            "verified": True,
        },
        {
            "family": "gemini",
            "body_sha": VALID_SHA_B,
            "claim_index": 0,
            "subject_index": 0,
            "type": "federal_grant_contract",
            "organization": "National Science Foundation",
            "normalized_organization": "National Science Foundation",
            "recipient_entity": "Georgetown University",
            "foreign_entity": None,
            "grant_or_contract_type": "grant",
            "amount_raw": "$250,000",
            "amount_usd": 250000.0,
            "fiscal_years": "FY2024",
            "signature_date_iso": "2025-04-25",
            "verbatim": "NSF grant $250,000 to Georgetown University.",
            "start_byte": 5,
            "end_byte": 49,
            "on_ocr_page": False,
            "ocr_repaired": False,
            "verified": True,
        },
    ]
    subjects = [
        {"family": "gemini", "body_sha": VALID_SHA_A, "subject_index": 0, "grounded": True, "document_type": "biography"},
        {"family": "gemini", "body_sha": VALID_SHA_B, "subject_index": 0, "grounded": True, "document_type": "disclosure_form"},
    ]
    dispositions = [
        {
            "body_sha": VALID_SHA_A,
            "witness_key": VALID_WK_A,
            "subject_index": 0,
            "disposition": "accepted_at_appearance",
            "as_of": "2025-03-10",
            "control_id": None,
        },
        {
            "body_sha": VALID_SHA_B,
            "witness_key": VALID_WK_B,
            "subject_index": 0,
            "disposition": "accepted_at_appearance",
            "as_of": "2025-04-25",
            "control_id": None,
        },
    ]
    pq.write_table(pa.Table.from_pylist(claims), prompt_dir / "claims.parquet")
    pq.write_table(pa.Table.from_pylist(subjects), prompt_dir / "subjects.parquet")
    disp_path = tmp_path / "dispositions.parquet"
    pq.write_table(pa.Table.from_pylist(dispositions), disp_path)

    out_dir = tmp_path / "public_cli"
    rc = export_odcs.main(
        [
            "export",
            "--base",
            str(run_dir),
            "--dispositions",
            str(disp_path),
            "--output-dir",
            str(out_dir),
            "--spicyentities-cat",
            str(cat_dir),
        ]
    )
    assert rc == 0
    c_rows = pq.read_table(out_dir / "witness_career_claims.parquet").to_pylist()
    g_rows = pq.read_table(out_dir / "witness_grant_disclosures.parquet").to_pylist()
    assert c_rows[0]["spicyentities_org_id"] == "org:0000000000000001"
    assert c_rows[0]["spicyentities_org_match_tier"] == "federal_agency_exact"
    assert g_rows[0]["spicyentities_org_id"] == "org:0000000000000010"
    assert g_rows[0]["spicyentities_org_match_tier"] == "authoritative_unique_exact"


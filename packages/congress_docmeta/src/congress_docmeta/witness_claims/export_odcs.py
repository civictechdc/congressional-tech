"""Versioned public ODCS v3.2.0 contracts and fail-closed Parquet exporter for witness profiles.

Produces two strictly public, PII-scrubbed Parquet datasets from verified and
appearance-attached witness claims:

- ``witness_career_claims.parquet`` (``employment``, ``education``, ``fiduciary``,
  ``represented_entity``, ``military_rank``, ``bar_admission``, ``orcid``)
- ``witness_grant_disclosures.parquet`` (House Rule XI ``federal_grant_contract``,
  ``foreign_gov_payment``)

Boundary & REF-085 invariants (all fail-closed):
1. Cross-system joins use ``witness_key`` (16-hex CT witness appearance key,
   ``urn:ddk:legislative:concept:witness-key`` -> ``spicyentities``
   ``ct_witness_appearance``). ``person_key`` is NEVER used as a cross-system
   join key and is omitted from both public tables.
2. Only rows with ``verified == True``, ``document_type != "other"``, and
   ``attachment_status == "accepted_at_appearance"`` may be exported.
3. Layer 3 0% PII leak gate (``pii.audit_emitted_records``) runs across every
   emitted string column before any bytes are written.
4. ``internal_dedupe_signals.parquet`` remains strictly separate
   (``audience="internal_evidence_only"``); any internal dedupe/HMAC column
   (``email_hmac``, ``phone_hmac``, ``address_hmac``, etc.) is refused fail-closed.
5. Both Arrow schemas are derived directly from the ODCS v3.2.0 SchemaObjects via
   ``viewer_publication.archive_odcs.odcs_object_to_arrow_schema`` (single owner,
   zero ``list<null>``, exact Parquet schema parity).
"""

from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Iterable, Mapping, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from viewer_publication import archive_odcs

from . import pii
from .schema import CLAIM_TYPES, DATE_SCOPES, GRANT_CONTRACT_TYPES, SCHEMA_VERSION, TTF_ONLY
from .spicyentities_org_link import (
    SPICYENTITIES_ORG_ID_RE,
    SPICYENTITIES_ORG_MATCH_TIERS,
    SpicyEntitiesOrgLinker,
)
from .verify import normalize_join_value, parse_amount_usd

ROOT = Path(__file__).resolve().parents[5]
WITNESS_PROFILES_CONTRACTS_DIR = ROOT / "model/contracts/witness-profiles"

ODCS_API_VERSION = archive_odcs.ODCS_API_VERSION
WITNESS_PROFILES_CONTRACT_VERSION = "1.0.0"
WITNESS_PROFILES_SCHEMA_VERSION = "witness-profiles-odcs@1"
PUBLIC_AUDIENCE = "public"
INTERNAL_AUDIENCE = pii.CACHE_AUDIENCE
REFSPEC_JOIN_KEY = "ct_witness_appearance"
WITNESS_KEY_CONCEPT_URN = "urn:ddk:legislative:concept:witness-key"
ACCEPTED_ATTACHMENT_STATUS = "accepted_at_appearance"

WITNESS_CAREER_CLAIMS_TABLE = "witness_career_claims"
WITNESS_GRANT_DISCLOSURES_TABLE = "witness_grant_disclosures"
PUBLIC_TABLE_NAMES = (WITNESS_CAREER_CLAIMS_TABLE, WITNESS_GRANT_DISCLOSURES_TABLE)

CAREER_CLAIM_TYPES: tuple[str, ...] = (
    "employment",
    "education",
    "fiduciary",
    "represented_entity",
    "military_rank",
    "bar_admission",
    "orcid",
)
GRANT_DISCLOSURE_TYPES: tuple[str, ...] = (
    "federal_grant_contract",
    "foreign_gov_payment",
)
DEGREE_LEVEL_VALUES: tuple[str, ...] = (
    "associate",
    "bachelor",
    "master",
    "doctorate",
    "law",
    "medical",
    "other",
)
DATE_SCOPE_VALUES: tuple[str, ...] = DATE_SCOPES
GRANT_OR_CONTRACT_TYPE_VALUES: tuple[str, ...] = GRANT_CONTRACT_TYPES
ALLOWED_PUBLIC_DOCUMENT_TYPES: frozenset[str] = frozenset({"biography", "disclosure_form"})

# Ensure exact partition of schema.CLAIM_TYPES with zero overlap or omissions.
assert set(CAREER_CLAIM_TYPES).isdisjoint(GRANT_DISCLOSURE_TYPES)
assert set(CAREER_CLAIM_TYPES) | set(GRANT_DISCLOSURE_TYPES) == set(CLAIM_TYPES)

WITNESS_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
BODY_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CAREER_CLAIM_ID_RE = re.compile(r"^wcc_[0-9a-f]{24}$")
GRANT_CLAIM_ID_RE = re.compile(r"^wgd_[0-9a-f]{24}$")

MIN_YEAR = 1900
MAX_YEAR = 2035

# Columns strictly prohibited in either public table (internal dedupe HMACs, raw contact PII, REF-085 person_key).
FORBIDDEN_INTERNAL_COLUMNS: frozenset[str] = frozenset(
    {
        # Internal dedupe signal schema columns and singular aliases
        "email_hmac",
        "email_hmacs",
        "phone_hmac",
        "phone_hmacs",
        "address_hmac",
        "address_hmacs",
        "work_email_domain",
        "work_email_domains",
        "work_city_state",
        "work_city_states",
        "orcids",
        "bar_admissions",
        "career_years",
        "has_consumer_email",
        "has_phone",
        "has_street_address",
        "has_dob",
        "has_ssn",
        "dedupe_signals",
        # Raw PII / contact columns
        "email",
        "email_address",
        "phone",
        "phone_number",
        "ssn",
        "social_security_number",
        "dob",
        "date_of_birth",
        "birth_date",
        "street_address",
        "home_address",
        "mailing_address",
        "contributor_street1",
        "contributor_street2",
        # Forbidden cross-system join key per REF-085
        "person_key",
        "person_keys",
    }
)

# Substring patterns checked against normalized snake_case column names (P2-1).
_FORBIDDEN_COLUMN_SUBSTRINGS: tuple[str, ...] = (
    "hmac",
    "person_key",
    "dedupe_signal",
    "email_address",
    "phone_number",
    "birth_date",
    "date_of_birth",
    "social_security",
    "street_address",
    "home_address",
    "mailing_address",
    "contributor_street",
)

_CAREER_COLUMN_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "claim_id",
        "type": "string",
        "required": True,
        "primaryKey": True,
        "primaryKeyPosition": 1,
        "description": "Deterministic public primary key (wcc_<24-hex>) derived from witness_key, body_sha, claim_index, claim_type, and byte span.",
    },
    {
        "name": "witness_key",
        "type": "string",
        "required": True,
        "concept": WITNESS_KEY_CONCEPT_URN,
        "description": "Stable 16-hex CT witness appearance key (REF-085); joins witnesses.witness_key and spicyentities ct_witness_appearance. NEVER join cross-system on person_key.",
    },
    {
        "name": "body_sha",
        "type": "string",
        "required": True,
        "description": "Lowercase 64-hex SHA-256 digest of the archived witness document PDF body.",
    },
    {
        "name": "claim_type",
        "type": "string",
        "required": True,
        "allowedValues": list(CAREER_CLAIM_TYPES),
        "description": "Structured witness career/credential claim category.",
    },
    {
        "name": "organization",
        "type": "string",
        "required": False,
        "description": "Verbatim PII-scrubbed employer, institution, bar, service branch, or fiduciary/represented entity as stated in the source text.",
    },
    {
        "name": "normalized_organization",
        "type": "string",
        "required": False,
        "description": "De-hyphenated, NFKC- and whitespace-normalized organization string for downstream matching.",
    },
    {
        "name": "parent_body",
        "type": "string",
        "required": False,
        "description": "Verbatim parent institution when organization names a sub-body (e.g., board, section, or committee).",
    },
    {
        "name": "normalized_parent_body",
        "type": "string",
        "required": False,
        "description": "De-hyphenated, NFKC- and whitespace-normalized parent institution string.",
    },
    {
        "name": "role",
        "type": "string",
        "required": False,
        "description": "Normalized position title, academic degree title, military rank, or ORCID identifier (for claim_type='orcid').",
    },
    {
        "name": "degree_level",
        "type": "string",
        "required": False,
        "allowedValues": list(DEGREE_LEVEL_VALUES),
        "description": "Controlled degree tier for education claims (null for non-education claims).",
    },
    {
        "name": "field_of_study",
        "type": "string",
        "required": False,
        "description": "Normalized academic field, major, or discipline for education claims.",
    },
    {
        "name": "start_year",
        "type": "int32",
        "required": False,
        "description": "Four-digit start year (or bar admission year) explicitly stated in the grounded evidence span.",
    },
    {
        "name": "end_year",
        "type": "int32",
        "required": False,
        "description": "Four-digit end year (or education graduation year) explicitly stated in the grounded evidence span.",
    },
    {
        "name": "date_scope",
        "type": "string",
        "required": False,
        "allowedValues": list(DATE_SCOPE_VALUES),
        "description": "Whether start_year/end_year govern this single role ('role_exact') or a shared multi-role entry span ('entry_span').",
    },
    {
        "name": "as_of_date",
        "type": "string",
        "required": False,
        "description": "ISO-8601 (YYYY-MM-DD) appearance or document as-of date anchoring temporal claims.",
    },
    {
        "name": "evidence_quote",
        "type": "string",
        "required": True,
        "description": "PII-scrubbed verbatim source excerpt grounded at [byte_start, byte_end) in the source document text.",
    },
    {
        "name": "byte_start",
        "type": "int64",
        "required": True,
        "description": "Inclusive UTF-8 start byte offset of evidence_quote in the verified document text (>= 0).",
    },
    {
        "name": "byte_end",
        "type": "int64",
        "required": True,
        "description": "Exclusive UTF-8 end byte offset of evidence_quote in the verified document text (> byte_start).",
    },
    {
        "name": "on_ocr_page",
        "type": "boolean",
        "required": True,
        "description": "True when the grounded evidence span overlaps an OCR-derived page.",
    },
    {
        "name": "ocr_repaired",
        "type": "boolean",
        "required": True,
        "description": "True when grounding required OCR-page fuzzy token matching.",
    },
    {
        "name": "attachment_status",
        "type": "string",
        "required": True,
        "allowedValues": [ACCEPTED_ATTACHMENT_STATUS],
        "description": "Appearance attachment disposition from attach.sql; strictly 'accepted_at_appearance' for public rows.",
    },
    {
        "name": "spicyentities_org_id",
        "type": "string",
        "required": False,
        "description": "Nullable canonical active publishable SpicyEntities organization ID (org:<16-hex>) deterministically resolved from organization/normalized_organization when exported with --spicyentities-cat; null when unmatched or unlinked.",
    },
    {
        "name": "spicyentities_org_match_tier",
        "type": "string",
        "required": False,
        "allowedValues": list(SPICYENTITIES_ORG_MATCH_TIERS),
        "description": "Deterministic SpicyEntities organization match tier; null if and only if spicyentities_org_id is null.",
    },
    {
        "name": "schema_version",
        "type": "string",
        "required": True,
        "description": "Version identifier of the public witness profiles ODCS contract (e.g., 'witness-profiles-odcs@1').",
    },
    {
        "name": "audience",
        "type": "string",
        "required": True,
        "allowedValues": [PUBLIC_AUDIENCE],
        "description": "Publication audience boundary; strictly 'public' (internal dedupe signals stay 'internal_evidence_only').",
    },
)

_GRANT_COLUMN_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "claim_id",
        "type": "string",
        "required": True,
        "primaryKey": True,
        "primaryKeyPosition": 1,
        "description": "Deterministic public primary key (wgd_<24-hex>) derived from witness_key, body_sha, claim_index, disclosure_type, and byte span.",
    },
    {
        "name": "witness_key",
        "type": "string",
        "required": True,
        "concept": WITNESS_KEY_CONCEPT_URN,
        "description": "Stable 16-hex CT witness appearance key (REF-085); joins witnesses.witness_key and spicyentities ct_witness_appearance. NEVER join cross-system on person_key.",
    },
    {
        "name": "body_sha",
        "type": "string",
        "required": True,
        "description": "Lowercase 64-hex SHA-256 digest of the archived Truth-in-Testimony disclosure PDF body.",
    },
    {
        "name": "disclosure_type",
        "type": "string",
        "required": True,
        "allowedValues": list(GRANT_DISCLOSURE_TYPES),
        "description": "House Rule XI clause 2(g)(5) disclosure category ('federal_grant_contract' or 'foreign_gov_payment').",
    },
    {
        "name": "funding_source",
        "type": "string",
        "required": False,
        "description": "Verbatim PII-scrubbed federal agency, grantmaker, or foreign government funding source.",
    },
    {
        "name": "normalized_funding_source",
        "type": "string",
        "required": False,
        "description": "De-hyphenated, NFKC- and whitespace-normalized funding source string for downstream aggregation.",
    },
    {
        "name": "recipient_entity",
        "type": "string",
        "required": False,
        "description": "Verbatim PII-scrubbed witness or organization receiving the disclosed grant, contract, or payment.",
    },
    {
        "name": "foreign_entity",
        "type": "string",
        "required": False,
        "description": "Verbatim foreign government, ministry, or sovereign entity for foreign_gov_payment disclosures.",
    },
    {
        "name": "grant_or_contract_type",
        "type": "string",
        "required": False,
        "allowedValues": list(GRANT_OR_CONTRACT_TYPE_VALUES),
        "description": "Controlled funding instrument kind (grant, subgrant, contract, subcontract, cooperative_agreement, payment, other).",
    },
    {
        "name": "amount_raw",
        "type": "string",
        "required": False,
        "description": "Verbatim disclosed monetary figure as written on the Truth-in-Testimony form.",
    },
    {
        "name": "amount_usd",
        "type": "float64",
        "required": False,
        "description": "Parsed non-negative USD amount (>= 0.0, finite; null when unstated or non-USD currency).",
    },
    {
        "name": "fiscal_years",
        "type": "string",
        "required": False,
        "description": "Verbatim fiscal year(s) or reporting window stated for the disclosure.",
    },
    {
        "name": "signature_date_iso",
        "type": "string",
        "required": False,
        "description": "ISO-8601 (YYYY-MM-DD) signature date grounded on the Truth-in-Testimony disclosure form.",
    },
    {
        "name": "evidence_quote",
        "type": "string",
        "required": True,
        "description": "PII-scrubbed verbatim source excerpt grounded at [byte_start, byte_end) in the disclosure form text.",
    },
    {
        "name": "byte_start",
        "type": "int64",
        "required": True,
        "description": "Inclusive UTF-8 start byte offset of evidence_quote in the verified document text (>= 0).",
    },
    {
        "name": "byte_end",
        "type": "int64",
        "required": True,
        "description": "Exclusive UTF-8 end byte offset of evidence_quote in the verified document text (> byte_start).",
    },
    {
        "name": "on_ocr_page",
        "type": "boolean",
        "required": True,
        "description": "True when the grounded evidence span overlaps an OCR-derived page (never true for native AcroForm widgets).",
    },
    {
        "name": "ocr_repaired",
        "type": "boolean",
        "required": True,
        "description": "True when grounding required OCR-page fuzzy token matching.",
    },
    {
        "name": "attachment_status",
        "type": "string",
        "required": True,
        "allowedValues": [ACCEPTED_ATTACHMENT_STATUS],
        "description": "Appearance attachment disposition from attach.sql; strictly 'accepted_at_appearance' for public rows.",
    },
    {
        "name": "spicyentities_org_id",
        "type": "string",
        "required": False,
        "description": "Nullable canonical active publishable SpicyEntities organization ID (org:<16-hex>) deterministically resolved from recipient_entity when exported with --spicyentities-cat; null when unmatched or unlinked.",
    },
    {
        "name": "spicyentities_org_match_tier",
        "type": "string",
        "required": False,
        "allowedValues": list(SPICYENTITIES_ORG_MATCH_TIERS),
        "description": "Deterministic SpicyEntities organization match tier; null if and only if spicyentities_org_id is null.",
    },
    {
        "name": "schema_version",
        "type": "string",
        "required": True,
        "description": "Version identifier of the public witness profiles ODCS contract (e.g., 'witness-profiles-odcs@1').",
    },
    {
        "name": "audience",
        "type": "string",
        "required": True,
        "allowedValues": [PUBLIC_AUDIENCE],
        "description": "Publication audience boundary; strictly 'public' (internal dedupe signals stay 'internal_evidence_only').",
    },
)

CAREER_COLUMN_NAMES: tuple[str, ...] = tuple(c["name"] for c in _CAREER_COLUMN_SPECS)
GRANT_COLUMN_NAMES: tuple[str, ...] = tuple(c["name"] for c in _GRANT_COLUMN_SPECS)

CAREER_STRING_COLUMNS: tuple[str, ...] = tuple(c["name"] for c in _CAREER_COLUMN_SPECS if c["type"] == "string")
GRANT_STRING_COLUMNS: tuple[str, ...] = tuple(c["name"] for c in _GRANT_COLUMN_SPECS if c["type"] == "string")

# String columns checked by the 0% PII leak gate on emitted rows (every human-text string column).
PUBLIC_CAREER_PII_FIELDS: tuple[str, ...] = tuple(
    c["name"]
    for c in _CAREER_COLUMN_SPECS
    if c["type"] == "string"
    and c["name"]
    not in {
        "claim_id",
        "witness_key",
        "body_sha",
        "claim_type",
        "degree_level",
        "date_scope",
        "attachment_status",
        "spicyentities_org_id",
        "spicyentities_org_match_tier",
        "schema_version",
        "audience",
    }
)
PUBLIC_GRANT_PII_FIELDS: tuple[str, ...] = tuple(
    c["name"]
    for c in _GRANT_COLUMN_SPECS
    if c["type"] == "string"
    and c["name"]
    not in {
        "claim_id",
        "witness_key",
        "body_sha",
        "disclosure_type",
        "grant_or_contract_type",
        "attachment_status",
        "spicyentities_org_id",
        "spicyentities_org_match_tier",
        "schema_version",
        "audience",
    }
)

# Pre-projection input fields checked for PII so unredacted leaks can never hide behind verbatim/alias fields.
_RAW_INPUT_PII_FIELDS: tuple[str, ...] = tuple(
    dict.fromkeys(
        (
            *pii.EMITTED_PII_CHECK_FIELDS,
            *PUBLIC_CAREER_PII_FIELDS,
            *PUBLIC_GRANT_PII_FIELDS,
        )
    )
)


def _spec_to_odcs_property(spec: Mapping[str, Any]) -> dict[str, Any]:
    kind = spec["type"]
    if kind == "string":
        prop: dict[str, Any] = {"name": spec["name"], "logicalType": "string", "physicalType": "Utf8"}
    elif kind == "boolean":
        prop = {"name": spec["name"], "logicalType": "boolean", "physicalType": "Boolean"}
    elif kind == "int32":
        prop = {
            "name": spec["name"],
            "logicalType": "integer",
            "logicalTypeOptions": {"format": "i32"},
            "physicalType": "Int32",
        }
    elif kind == "int64":
        prop = {
            "name": spec["name"],
            "logicalType": "integer",
            "logicalTypeOptions": {"format": "i64"},
            "physicalType": "Int64",
        }
    elif kind == "float64":
        prop = {
            "name": spec["name"],
            "logicalType": "number",
            "logicalTypeOptions": {"format": "f64"},
            "physicalType": "Float64",
        }
    else:
        raise ValueError(f"Unsupported column type {kind!r} on {spec['name']!r}")

    custom_props: list[dict[str, Any]] = []
    auth_defs: list[dict[str, Any]] = []

    if concept_urn := spec.get("concept"):
        meta = archive_odcs.CANONICAL_CONCEPTS[concept_urn]
        custom_props.extend(
            [
                {"vendor": "ddk", "property": "concept", "value": concept_urn},
                {"vendor": "ddk", "property": "conceptKind", "value": meta["conceptKind"]},
                {"vendor": "congressional-tech", "property": "refspecJoinKey", "value": REFSPEC_JOIN_KEY},
                {
                    "vendor": "congressional-tech",
                    "property": "representationNote",
                    "value": (
                        "Stable 16-hex CT witness appearance key (REF-085); joins congressional-tech "
                        "witnesses.witness_key and spicyentities ct_witness_appearance. NEVER join "
                        "cross-system on person_key."
                    ),
                },
            ]
        )
        auth_defs.append({"type": "definition", "url": concept_urn})

    if "allowedValues" in spec:
        custom_props.append(
            {
                "vendor": "congressional-tech",
                "property": "allowedValues",
                "value": list(spec["allowedValues"]),
            }
        )
    if spec["name"] == "amount_usd":
        custom_props.append(
            {"vendor": "congressional-tech", "property": "minimum", "value": 0.0}
        )
    if spec["name"] == "byte_start":
        custom_props.append(
            {"vendor": "congressional-tech", "property": "minimum", "value": 0}
        )
    if spec["name"] == "byte_end":
        custom_props.append(
            {"vendor": "congressional-tech", "property": "constraint", "value": "byte_end > byte_start"}
        )

    if custom_props:
        prop["customProperties"] = custom_props
    if auth_defs:
        prop["authoritativeDefinitions"] = auth_defs

    prop["required"] = bool(spec["required"])
    prop["description"] = spec["description"]
    if spec.get("primaryKey"):
        prop["primaryKey"] = True
        prop["primaryKeyPosition"] = int(spec["primaryKeyPosition"])
    return prop


def _build_table_schema_object(
    *,
    table_name: str,
    business_name: str,
    granularity: str,
    description: str,
    column_specs: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    properties = [_spec_to_odcs_property(spec) for spec in column_specs]
    external_relationships = [
        {
            "id": f"{table_name}_witness_appearance",
            "source": {"table": table_name, "fields": ["witness_key"]},
            "target": {
                "external": "urn:congressional-tech:archive:table:witnesses#witness_key",
                "table": "witnesses",
                "fields": ["witness_key"],
            },
            "meaning": "Congressional Tech witness appearance row corroborated by attach.sql (accepted_at_appearance).",
            "cardinality": "many-to-one",
            "nullable": False,
            "resolution": "required",
            "match": "equal",
            "scope": "pinned archive release",
        },
        {
            "id": f"{table_name}_spicyentities_appearance",
            "source": {"table": table_name, "fields": ["witness_key"]},
            "target": {
                "external": "urn:spicyentities:catalog#ct_witness_appearance",
                "source_system": REFSPEC_JOIN_KEY,
                "field": "source_identifier",
            },
            "meaning": (
                "Cross-stack REF-085 join to SpicyEntities via ct_witness_appearance "
                "(16-hex witness_key). NEVER join cross-system on person_key."
            ),
            "cardinality": "many-to-one",
            "nullable": False,
            "resolution": "unresolved_allowed",
            "match": "equal",
            "scope": "cross-catalog",
        },
        {
            "id": f"{table_name}_spicyentities_org",
            "source": {"table": table_name, "fields": ["spicyentities_org_id"]},
            "target": {
                "external": "urn:spicyentities:catalog#organizations",
                "table": "organizations",
                "fields": ["org_id"],
            },
            "meaning": (
                "Optional deterministic cross-link to an active publishable SpicyEntities organization "
                "(org:<16-hex>) when exported with --spicyentities-cat."
            ),
            "cardinality": "many-to-one",
            "nullable": True,
            "resolution": "unresolved_allowed",
            "match": "equal",
            "scope": "cross-catalog",
        },
    ]
    return {
        "id": table_name,
        "name": table_name,
        "logicalType": "object",
        "physicalType": "table",
        "physicalName": f"{table_name}.parquet",
        "businessName": business_name,
        "dataGranularityDescription": granularity,
        "description": description,
        "properties": properties,
        "customProperties": [
            {"vendor": "congressional-tech", "property": "producer", "value": "witness_claims"},
            {"vendor": "congressional-tech", "property": "audience", "value": PUBLIC_AUDIENCE},
            {"vendor": "congressional-tech", "property": "schemaVersion", "value": WITNESS_PROFILES_SCHEMA_VERSION},
            {"vendor": "congressional-tech", "property": "sourceClaimsSchemaVersion", "value": SCHEMA_VERSION},
            {"vendor": "congressional-tech", "property": "refspecJoinKey", "value": REFSPEC_JOIN_KEY},
            {"vendor": "congressional-tech", "property": "forbidsPersonKeyCrossSystemJoin", "value": True},
            {"vendor": "congressional-tech", "property": "piiZeroLeakGate", "value": True},
            {"vendor": "congressional-tech", "property": "internalDedupeSignalsExcluded", "value": True},
            {
                "vendor": "congressional-tech",
                "property": "identity",
                "value": {
                    "fields": ["claim_id"],
                    "kind": "primary_key",
                    "scope": "public witness profiles release",
                    "validation": "export_odcs fail-closed contract & 0% PII leak gate",
                },
            },
            {
                "vendor": "congressional-tech",
                "property": "nullabilityBasis",
                "value": "Pinned Arrow schema enforces exact nullable=False on every required property at Parquet write time.",
            },
            {
                "vendor": "congressional-tech",
                "property": "externalRelationships",
                "value": external_relationships,
            },
        ],
    }


def export_witness_profile_odcs_contracts() -> dict[str, Any]:
    """Build deterministic ODCS v3.2.0 DataContracts and RefSpec URN bindings for witness profiles."""
    career_obj = _build_table_schema_object(
        table_name=WITNESS_CAREER_CLAIMS_TABLE,
        business_name="Public witness career claims",
        granularity="One verified, appearance-attached, PII-scrubbed career or credential claim per (witness_key, body_sha, claim).",
        description=(
            "PII-scrubbed witness employment, education, fiduciary, represented-entity, military-rank, "
            "bar-admission, and ORCID claims grounded in archived witness biographies and disclosure forms. "
            "Keyed on claim_id and joined cross-system strictly via 16-hex witness_key (ct_witness_appearance, REF-085)."
        ),
        column_specs=_CAREER_COLUMN_SPECS,
    )
    grant_obj = _build_table_schema_object(
        table_name=WITNESS_GRANT_DISCLOSURES_TABLE,
        business_name="Public witness Rule XI grant disclosures",
        granularity="One verified, appearance-attached, PII-scrubbed House Rule XI grant, contract, or foreign-government payment disclosure per (witness_key, body_sha, claim).",
        description=(
            "PII-scrubbed House Rule XI clause 2(g)(5) federal grant/contract and foreign-government payment "
            "disclosures grounded in archived Truth-in-Testimony forms (including recovered AcroForm widgets). "
            "Keyed on claim_id and joined cross-system strictly via 16-hex witness_key (ct_witness_appearance, REF-085)."
        ),
        column_specs=_GRANT_COLUMN_SPECS,
    )
    schema_objects = [career_obj, grant_obj]

    common_custom_props: list[dict[str, Any]] = [
        {"vendor": "congressional-tech", "property": "schemaVersion", "value": WITNESS_PROFILES_SCHEMA_VERSION},
        {"vendor": "congressional-tech", "property": "sourceClaimsSchemaVersion", "value": SCHEMA_VERSION},
        {"vendor": "congressional-tech", "property": "audience", "value": PUBLIC_AUDIENCE},
        {"vendor": "congressional-tech", "property": "refspecJoinKey", "value": REFSPEC_JOIN_KEY},
        {"vendor": "congressional-tech", "property": "forbidsPersonKeyCrossSystemJoin", "value": True},
        {"vendor": "congressional-tech", "property": "piiZeroLeakGate", "value": True},
        {"vendor": "congressional-tech", "property": "internalDedupeSignalsExcluded", "value": True},
    ]

    bundle_contract: dict[str, Any] = {
        "apiVersion": ODCS_API_VERSION,
        "kind": "DataContract",
        "id": "urn:congressional-tech:witness-profiles:release",
        "version": WITNESS_PROFILES_CONTRACT_VERSION,
        "name": "Congressional Tech Public Witness Profiles",
        "status": "active",
        "domain": "congressional-archive",
        "description": {
            "purpose": (
                "Canonical ODCS v3.2.0 DataContract for PII-scrubbed, verified, and appearance-attached "
                "public Congressional Tech witness career claims and Rule XI grant disclosures."
            ),
            "usage": (
                "Companion dataset to the 35-table archive release. Join to congressional-tech "
                "witnesses.parquet on witness_key and to spicyentities strictly via ct_witness_appearance (REF-085)."
            ),
            "limitations": (
                "Contains strictly audience='public' rows with verified=true, document_type!='other', "
                "attachment_status='accepted_at_appearance', and 0% PII leakage. NEVER join cross-system on "
                "person_key. Internal entity-resolution signals (internal_dedupe_signals.parquet) remain "
                "strictly separate under audience='internal_evidence_only'."
            ),
        },
        "authoritativeDefinitions": [
            {
                "type": "definition",
                "url": "urn:congressional-tech:archive:release",
                "description": "Congressional Tech Published Archive Release contract (witnesses.parquet)",
            },
            {
                "type": "definition",
                "url": WITNESS_KEY_CONCEPT_URN,
                "description": "Stable 16-hex CT witness appearance key (REF-085 / ct_witness_appearance)",
            },
            {
                "type": "definition",
                "url": "urn:spicyentities:catalog",
                "description": "SpicyEntities cross-stack identity spine joined via ct_witness_appearance",
            },
        ],
        "customProperties": deepcopy(common_custom_props),
        "schema": schema_objects,
    }

    table_contracts: dict[str, dict[str, Any]] = {}
    all_bindings: list[dict[str, Any]] = []
    for obj in schema_objects:
        tname = obj["name"]
        all_bindings.extend(archive_odcs._collect_urn_bindings(obj, table_name=tname))
        table_contracts[tname] = {
            "apiVersion": ODCS_API_VERSION,
            "kind": "DataContract",
            "id": f"urn:congressional-tech:witness-profiles:table:{tname}",
            "version": WITNESS_PROFILES_CONTRACT_VERSION,
            "name": f"Congressional Tech Witness Profiles Table: {tname}",
            "status": "active",
            "domain": "congressional-archive",
            "description": {
                "purpose": obj["businessName"],
                "usage": obj["description"],
            },
            "authoritativeDefinitions": [
                {"type": "definition", "url": "urn:congressional-tech:witness-profiles:release"},
                {"type": "definition", "url": "urn:congressional-tech:archive:release"},
            ],
            "customProperties": deepcopy(common_custom_props),
            "schema": [deepcopy(obj)],
        }

    concepts_summary: dict[str, dict[str, Any]] = {}
    for b in all_bindings:
        urn = b["concept"]
        entry = concepts_summary.setdefault(
            urn,
            {
                **archive_odcs.CANONICAL_CONCEPTS[urn],
                "bindings": [],
            },
        )
        entry["bindings"].append(
            {
                "table": b["table"],
                "path": b["path"],
                "logicalType": b["logicalType"],
                "physicalType": b["physicalType"],
                "required": b["required"],
                "primaryKey": b["primaryKey"],
                **({k: b[k] for k in ("relatedConcepts", "representationNote") if k in b}),
            }
        )

    urn_bindings: dict[str, Any] = {
        "version": 1,
        "apiVersion": ODCS_API_VERSION,
        "schemaVersion": WITNESS_PROFILES_SCHEMA_VERSION,
        "sourceClaimsSchemaVersion": SCHEMA_VERSION,
        "audience": PUBLIC_AUDIENCE,
        "refspecJoinKey": REFSPEC_JOIN_KEY,
        "forbidsPersonKeyCrossSystemJoin": True,
        "internalDedupeSignalsExcluded": True,
        "concepts": dict(sorted(concepts_summary.items())),
    }

    return {
        "bundle_contract": bundle_contract,
        "table_contracts": table_contracts,
        "urn_bindings": urn_bindings,
    }


def _parquet_schema_metadata(table_name: str) -> dict[bytes, bytes]:
    return {
        b"audience": PUBLIC_AUDIENCE.encode("utf-8"),
        b"schema_version": WITNESS_PROFILES_SCHEMA_VERSION.encode("utf-8"),
        b"source_claims_schema_version": SCHEMA_VERSION.encode("utf-8"),
        b"refspec_join_key": REFSPEC_JOIN_KEY.encode("utf-8"),
        b"join_key_column": b"witness_key",
        b"witness_key_concept_urn": WITNESS_KEY_CONCEPT_URN.encode("utf-8"),
        b"person_key_cross_system_join_forbidden": b"REF-085",
        b"contract_id": f"urn:congressional-tech:witness-profiles:table:{table_name}".encode("utf-8"),
        b"odcs_api_version": ODCS_API_VERSION.encode("utf-8"),
        b"table_name": table_name.encode("utf-8"),
    }


_CONTRACTS_CACHE = export_witness_profile_odcs_contracts()
_SCHEMA_OBJECTS_BY_NAME: dict[str, dict[str, Any]] = {
    obj["name"]: obj for obj in _CONTRACTS_CACHE["bundle_contract"]["schema"]
}


def arrow_schema_for_table(table_name: str) -> pa.Schema:
    """Return the pinned PyArrow schema (with Parquet metadata headers) derived from the ODCS contract."""
    if table_name not in _SCHEMA_OBJECTS_BY_NAME:
        raise ValueError(f"Unknown witness profiles public table: {table_name!r}")
    base = archive_odcs.odcs_object_to_arrow_schema(_SCHEMA_OBJECTS_BY_NAME[table_name], pa)
    return base.with_metadata(_parquet_schema_metadata(table_name))


WITNESS_CAREER_CLAIMS_SCHEMA: pa.Schema = arrow_schema_for_table(WITNESS_CAREER_CLAIMS_TABLE)
WITNESS_GRANT_DISCLOSURES_SCHEMA: pa.Schema = arrow_schema_for_table(WITNESS_GRANT_DISCLOSURES_TABLE)


def expected_witness_profile_contract_files() -> dict[Path, str]:
    """Return deterministic relative file map under model/contracts/witness-profiles/."""
    exported = export_witness_profile_odcs_contracts()
    files: dict[Path, str] = {
        Path("witness-profiles.odcs.json"): archive_odcs._render_json(exported["bundle_contract"]),
        Path("refspec-urn-bindings.json"): archive_odcs._render_json(exported["urn_bindings"]),
    }
    for name, contract in sorted(exported["table_contracts"].items()):
        files[Path(f"{name}.odcs.json")] = archive_odcs._render_json(contract)
    return files


def write_witness_profile_contracts(output_dir: Path = WITNESS_PROFILES_CONTRACTS_DIR) -> list[Path]:
    """Write deterministic witness profile ODCS v3.2.0 contracts and URN bindings to disk."""
    expected = expected_witness_profile_contract_files()
    output_dir.mkdir(parents=True, exist_ok=True)
    expected_odcs = {p.name for p in expected if p.name.endswith(".odcs.json")}
    for existing in output_dir.glob("*.odcs.json"):
        if existing.name not in expected_odcs:
            existing.unlink()
    written: list[Path] = []
    for rel, content in sorted(expected.items()):
        target = output_dir / rel
        target.write_text(content, encoding="utf-8")
        written.append(target)
    return written


def check_witness_profile_contract_drift(output_dir: Path = WITNESS_PROFILES_CONTRACTS_DIR) -> list[str]:
    """Validate structural ODCS conformance and detect drift under model/contracts/witness-profiles/."""
    errors: list[str] = []
    exported = export_witness_profile_odcs_contracts()
    expected_tables = set(PUBLIC_TABLE_NAMES)

    errors.extend(
        f"bundle_contract: {e}"
        for e in archive_odcs.validate_odcs_contract(exported["bundle_contract"], expected_tables=expected_tables)
    )
    for name, contract in sorted(exported["table_contracts"].items()):
        errors.extend(
            f"table_contract[{name}]: {e}"
            for e in archive_odcs.validate_odcs_contract(contract, expected_tables={name})
        )

    expected = expected_witness_profile_contract_files()
    for rel, expected_text in sorted(expected.items()):
        target = output_dir / rel
        if not target.is_file():
            errors.append(f"Missing witness-profiles contract artifact: {target}")
        elif target.read_text(encoding="utf-8") != expected_text:
            errors.append(
                f"Witness-profiles contract drift detected in {target}; "
                "regenerate with python -m congress_docmeta.witness_claims.export_odcs contracts --write"
            )

    if output_dir.is_dir():
        expected_odcs = {p.name for p in expected if p.name.endswith(".odcs.json")}
        for existing in sorted(output_dir.glob("*.odcs.json")):
            if existing.name not in expected_odcs:
                errors.append(f"Unexpected stale witness-profiles contract: {existing}")
    return errors


# --- Fail-closed row validation, mapping, and deterministic Parquet export ---


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _assert_no_forbidden_columns(keys: Iterable[str], *, context: str) -> None:
    bad: list[str] = []
    for k in keys:
        norm = re.sub(r"[^a-z0-9]+", "_", str(k).casefold()).strip("_")
        if norm in FORBIDDEN_INTERNAL_COLUMNS or any(sub in norm for sub in _FORBIDDEN_COLUMN_SUBSTRINGS):
            bad.append(str(k))
    if bad:
        raise ValueError(f"Forbidden internal/PII/REF-085 column(s) in {context}: {sorted(set(bad))}")


def _validate_iso_date(value: Any, *, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be an ISO YYYY-MM-DD string or None, got {type(value).__name__}")
    s = value.strip()
    if not s:
        return None
    if not ISO_DATE_RE.fullmatch(s):
        raise ValueError(f"{field_name} must match YYYY-MM-DD, got {value!r}")
    try:
        date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"{field_name} is not a valid calendar date: {value!r}") from exc
    return s


def _parse_optional_year(value: Any, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a 4-digit year integer, got bool {value!r}")
    if isinstance(value, int):
        year = value
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if not re.fullmatch(r"\d{4}", s):
            raise ValueError(f"{field_name} must be a 4-digit year, got {value!r}")
        year = int(s)
    else:
        raise ValueError(f"{field_name} must be a 4-digit year int or string, got {type(value).__name__}")
    if not (MIN_YEAR <= year <= MAX_YEAR):
        raise ValueError(f"{field_name} out of valid range [{MIN_YEAR}, {MAX_YEAR}]: {year}")
    return year


def _clean_optional_str(value: Any, *, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or None, got {type(value).__name__}")
    s = value.strip()
    return s if s else None


def _compute_claim_id(
    *,
    table_name: str,
    witness_key: str,
    body_sha: str,
    claim_index: int | None,
    kind_value: str,
    byte_start: int,
    byte_end: int,
    disambiguator: str,
) -> str:
    prefix = "wcc" if table_name == WITNESS_CAREER_CLAIMS_TABLE else "wgd"
    parts = [
        table_name,
        WITNESS_PROFILES_SCHEMA_VERSION,
        witness_key,
        body_sha,
        str(claim_index) if claim_index is not None else f"noidx:{disambiguator}",
        kind_value,
        str(byte_start),
        str(byte_end),
    ]
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]
    return f"{prefix}_{digest}"


def _extract_common_validated_fields(
    row: Mapping[str, Any],
    *,
    idx: int,
    require_verified_flag: bool = True,
) -> dict[str, Any]:
    """Validate mandatory gate predicates and shared provenance fields on one candidate row."""
    _assert_no_forbidden_columns(row.keys(), context=f"input row {idx}")

    # Audience boundary check: never silently promote explicit internal_evidence_only rows.
    raw_audience = row.get("audience")
    if raw_audience is not None and raw_audience != PUBLIC_AUDIENCE:
        raise ValueError(
            f"Row {idx}: refusing non-public audience={raw_audience!r} in public exporter "
            "(use join_and_filter_attached_claims for internal pipeline outputs)"
        )

    # Gate 1: strictly verified == True
    if require_verified_flag:
        if row.get("verified") is not True:
            raise ValueError(f"Row {idx}: refusing unverified claim (verified={row.get('verified')!r})")
    elif "verified" in row and row.get("verified") is not True:
        raise ValueError(f"Row {idx}: refusing unverified claim (verified={row.get('verified')!r})")

    # Gate 2: strictly require valid public document_type ("biography" or "disclosure_form"); never fail open on None.
    doc_type = row.get("document_type")
    if not isinstance(doc_type, str) or doc_type not in ALLOWED_PUBLIC_DOCUMENT_TYPES:
        raise ValueError(
            f"Row {idx}: refusing missing or disallowed document_type={doc_type!r} "
            f"(required one of {sorted(ALLOWED_PUBLIC_DOCUMENT_TYPES)})"
        )

    # Gate 3: attachment_status == "accepted_at_appearance"
    att_status = row.get("attachment_status")
    if att_status is None and "disposition" in row:
        att_status = row.get("disposition")
    if att_status != ACCEPTED_ATTACHMENT_STATUS:
        raise ValueError(
            f"Row {idx}: refusing claim with attachment_status={att_status!r} "
            f"(required {ACCEPTED_ATTACHMENT_STATUS!r})"
        )

    # Gate 4: witness_key 16-hex format & body_sha 64-hex format
    witness_key = row.get("witness_key")
    if not isinstance(witness_key, str) or not WITNESS_KEY_RE.fullmatch(witness_key):
        raise ValueError(
            f"Row {idx}: invalid witness_key={witness_key!r} (expected 16 lowercase hex characters per REF-085)"
        )
    body_sha = row.get("body_sha")
    if not isinstance(body_sha, str) or not BODY_SHA_RE.fullmatch(body_sha):
        raise ValueError(f"Row {idx}: invalid body_sha={body_sha!r} (expected 64 lowercase hex characters)")

    # Gate 5: verbatim / evidence_quote & UTF-8 byte offsets
    raw_verbatim = row.get("verbatim")
    raw_quote = row.get("evidence_quote")
    evidence_quote: str | None = None
    if isinstance(raw_verbatim, str) and raw_verbatim.strip():
        evidence_quote = raw_verbatim
    elif isinstance(raw_quote, str) and raw_quote.strip():
        evidence_quote = raw_quote
    if not evidence_quote:
        raise ValueError(f"Row {idx}: evidence_quote must be a non-empty string")

    byte_start = row["byte_start"] if "byte_start" in row else row.get("start_byte")
    byte_end = row["byte_end"] if "byte_end" in row else row.get("end_byte")
    if not _is_strict_int(byte_start) or byte_start < 0:
        raise ValueError(f"Row {idx}: byte_start must be an integer >= 0, got {byte_start!r}")
    if not _is_strict_int(byte_end) or byte_end <= byte_start:
        raise ValueError(f"Row {idx}: byte_end must be an integer > byte_start ({byte_start}), got {byte_end!r}")

    on_ocr_page = row.get("on_ocr_page")
    ocr_repaired = row.get("ocr_repaired")
    if not isinstance(on_ocr_page, bool):
        raise ValueError(f"Row {idx}: on_ocr_page must be bool, got {on_ocr_page!r}")
    if not isinstance(ocr_repaired, bool):
        raise ValueError(f"Row {idx}: ocr_repaired must be bool, got {ocr_repaired!r}")

    claim_index = row.get("claim_index")
    if claim_index is not None and (not _is_strict_int(claim_index) or claim_index < 0):
        raise ValueError(f"Row {idx}: claim_index must be a non-negative int or None, got {claim_index!r}")

    return {
        "witness_key": witness_key,
        "body_sha": body_sha,
        "document_type": doc_type,
        "evidence_quote": evidence_quote,
        "byte_start": byte_start,
        "byte_end": byte_end,
        "on_ocr_page": on_ocr_page,
        "ocr_repaired": ocr_repaired,
        "attachment_status": ACCEPTED_ATTACHMENT_STATUS,
        "claim_index": claim_index,
    }


def _scrub_opt(value: str | None) -> str | None:
    return pii.scrub_text(value).scrubbed_text if isinstance(value, str) and value else value


def _validate_spicyentities_org_link(
    org_id: Any,
    match_tier: Any,
    *,
    context: str,
) -> tuple[str | None, str | None]:
    clean_id = _clean_optional_str(org_id, field_name="spicyentities_org_id")
    clean_tier = _clean_optional_str(match_tier, field_name="spicyentities_org_match_tier")
    if (clean_id is None) != (clean_tier is None):
        raise ValueError(
            f"{context}: spicyentities_org_id ({clean_id!r}) and spicyentities_org_match_tier ({clean_tier!r}) "
            "must either both be null or both be populated"
        )
    if clean_id is not None:
        if not SPICYENTITIES_ORG_ID_RE.fullmatch(clean_id):
            raise ValueError(
                f"{context}: invalid spicyentities_org_id={clean_id!r} (expected org:<16-hex>)"
            )
        if clean_tier not in SPICYENTITIES_ORG_MATCH_TIERS:
            raise ValueError(
                f"{context}: invalid spicyentities_org_match_tier={clean_tier!r}"
            )
    return clean_id, clean_tier


def _project_career_row(
    row: Mapping[str, Any],
    common: Mapping[str, Any],
    *,
    idx: int,
    scrub_before_id: bool = False,
    org_linker: SpicyEntitiesOrgLinker | None = None,
) -> dict[str, Any]:
    claim_type = row.get("claim_type") or row.get("type")
    if claim_type not in CAREER_CLAIM_TYPES:
        raise ValueError(f"Row {idx}: invalid career claim_type={claim_type!r}")
    if claim_type in TTF_ONLY and common["document_type"] != "disclosure_form":
        raise ValueError(
            f"Row {idx}: TTF-only claim_type={claim_type!r} refused for document_type={common['document_type']!r}"
        )

    organization = _clean_optional_str(row.get("organization"), field_name="organization")
    normalized_org = _clean_optional_str(row.get("normalized_organization"), field_name="normalized_organization")
    if normalized_org is None and organization is not None:
        normalized_org = normalize_join_value(organization)

    parent_body = _clean_optional_str(row.get("parent_body"), field_name="parent_body")
    normalized_parent = _clean_optional_str(
        row.get("normalized_parent_body"), field_name="normalized_parent_body"
    )
    if normalized_parent is None and parent_body is not None:
        normalized_parent = normalize_join_value(parent_body)

    if "role" in row and row.get("role") is not None:
        role = _clean_optional_str(row.get("role"), field_name="role")
    elif claim_type == "orcid":
        raw_orcid = row.get("normalized_value") or row.get("value")
        role = normalize_join_value(_clean_optional_str(raw_orcid, field_name="value"))
    else:
        raw_title = row.get("normalized_title") or row.get("title")
        role = normalize_join_value(_clean_optional_str(raw_title, field_name="title"))

    degree_level = _clean_optional_str(row.get("degree_level"), field_name="degree_level")
    if degree_level is not None:
        if degree_level not in DEGREE_LEVEL_VALUES:
            raise ValueError(f"Row {idx}: invalid degree_level={degree_level!r}")
        if claim_type != "education":
            raise ValueError(f"Row {idx}: degree_level={degree_level!r} is only valid on education claims")

    raw_field = row.get("field_of_study") if "field_of_study" in row else (row.get("normalized_field") or row.get("field"))
    field_of_study = normalize_join_value(_clean_optional_str(raw_field, field_name="field_of_study"))

    start_year = _parse_optional_year(row.get("start_year"), field_name="start_year")
    end_year = _parse_optional_year(row.get("end_year"), field_name="end_year")
    single_year = _parse_optional_year(row.get("year"), field_name="year")
    if claim_type == "education" and end_year is None and single_year is not None:
        end_year = single_year
    elif claim_type == "bar_admission" and start_year is None and single_year is not None:
        start_year = single_year
    if start_year is not None and end_year is not None and end_year < start_year:
        raise ValueError(f"Row {idx}: end_year ({end_year}) < start_year ({start_year})")

    date_scope = _clean_optional_str(row.get("date_scope"), field_name="date_scope")
    if date_scope is not None and date_scope not in DATE_SCOPE_VALUES:
        raise ValueError(f"Row {idx}: invalid date_scope={date_scope!r}")

    raw_as_of = (
        row.get("as_of_date")
        or row.get("as_of")
        or row.get("appearance_date")
        or row.get("signature_date_iso")
        or row.get("document_date")
    )
    as_of_date = _validate_iso_date(raw_as_of, field_name="as_of_date")

    evidence_quote = common["evidence_quote"]
    if scrub_before_id:
        organization = _scrub_opt(organization)
        normalized_org = _scrub_opt(normalized_org)
        parent_body = _scrub_opt(parent_body)
        normalized_parent = _scrub_opt(normalized_parent)
        role = _scrub_opt(role)
        field_of_study = _scrub_opt(field_of_study)
        evidence_quote = pii.scrub_text(evidence_quote).scrubbed_text

    existing_id = _clean_optional_str(row.get("claim_id"), field_name="claim_id")
    if existing_id is not None:
        if not CAREER_CLAIM_ID_RE.fullmatch(existing_id):
            raise ValueError(f"Row {idx}: invalid career claim_id={existing_id!r}")
        claim_id = existing_id
    else:
        disambig = "|".join(
            [
                str(organization or ""),
                str(parent_body or ""),
                str(role or ""),
                str(field_of_study or ""),
                str(start_year or ""),
                str(end_year or ""),
                evidence_quote,
            ]
        )
        claim_id = _compute_claim_id(
            table_name=WITNESS_CAREER_CLAIMS_TABLE,
            witness_key=common["witness_key"],
            body_sha=common["body_sha"],
            claim_index=common["claim_index"],
            kind_value=claim_type,
            byte_start=common["byte_start"],
            byte_end=common["byte_end"],
            disambiguator=disambig,
        )

    if org_linker is not None:
        match = org_linker.resolve_organization(organization, normalized_org)
        se_org_id = match.org_id if match is not None else None
        se_org_tier = match.match_tier if match is not None else None
    else:
        se_org_id, se_org_tier = _validate_spicyentities_org_link(
            row.get("spicyentities_org_id"),
            row.get("spicyentities_org_match_tier"),
            context=f"Row {idx}",
        )

    return {
        "claim_id": claim_id,
        "witness_key": common["witness_key"],
        "body_sha": common["body_sha"],
        "claim_type": claim_type,
        "organization": organization,
        "normalized_organization": normalized_org,
        "parent_body": parent_body,
        "normalized_parent_body": normalized_parent,
        "role": role,
        "degree_level": degree_level,
        "field_of_study": field_of_study,
        "start_year": start_year,
        "end_year": end_year,
        "date_scope": date_scope,
        "as_of_date": as_of_date,
        "evidence_quote": evidence_quote,
        "byte_start": common["byte_start"],
        "byte_end": common["byte_end"],
        "on_ocr_page": common["on_ocr_page"],
        "ocr_repaired": common["ocr_repaired"],
        "attachment_status": ACCEPTED_ATTACHMENT_STATUS,
        "spicyentities_org_id": se_org_id,
        "spicyentities_org_match_tier": se_org_tier,
        "schema_version": WITNESS_PROFILES_SCHEMA_VERSION,
        "audience": PUBLIC_AUDIENCE,
    }


def _project_grant_row(
    row: Mapping[str, Any],
    common: Mapping[str, Any],
    *,
    idx: int,
    scrub_before_id: bool = False,
    org_linker: SpicyEntitiesOrgLinker | None = None,
) -> dict[str, Any]:
    disclosure_type = row.get("disclosure_type") or row.get("type")
    if disclosure_type not in GRANT_DISCLOSURE_TYPES:
        raise ValueError(f"Row {idx}: invalid disclosure_type={disclosure_type!r}")
    if common["document_type"] != "disclosure_form":
        raise ValueError(
            f"Row {idx}: Rule XI disclosure_type={disclosure_type!r} refused for document_type={common['document_type']!r}"
        )

    foreign_entity = _clean_optional_str(row.get("foreign_entity"), field_name="foreign_entity")
    recipient_entity = _clean_optional_str(row.get("recipient_entity"), field_name="recipient_entity")

    if "funding_source" in row:
        funding_source = _clean_optional_str(row.get("funding_source"), field_name="funding_source")
    else:
        org = _clean_optional_str(row.get("organization"), field_name="organization")
        funding_source = org if org is not None else (foreign_entity if disclosure_type == "foreign_gov_payment" else None)

    if "normalized_funding_source" in row:
        norm_funding_source = _clean_optional_str(
            row.get("normalized_funding_source"), field_name="normalized_funding_source"
        )
    else:
        raw_norm_org = _clean_optional_str(row.get("normalized_organization"), field_name="normalized_organization")
        norm_funding_source = raw_norm_org if raw_norm_org is not None else normalize_join_value(funding_source)

    grant_type = _clean_optional_str(row.get("grant_or_contract_type"), field_name="grant_or_contract_type")
    if grant_type is not None and grant_type not in GRANT_OR_CONTRACT_TYPE_VALUES:
        raise ValueError(f"Row {idx}: invalid grant_or_contract_type={grant_type!r}")

    amount_raw = _clean_optional_str(row.get("amount_raw"), field_name="amount_raw")
    if "amount_usd" in row:
        raw_amt = row.get("amount_usd")
        if raw_amt is None:
            amount_usd: float | None = None
        else:
            if not _is_strict_number(raw_amt):
                raise ValueError(f"Row {idx}: amount_usd must be numeric or None, got {raw_amt!r}")
            amount_usd = float(raw_amt)
            if not math.isfinite(amount_usd) or amount_usd < 0.0:
                raise ValueError(f"Row {idx}: amount_usd must be finite and >= 0.0, got {raw_amt!r}")
            if amount_usd == 0.0:
                amount_usd = 0.0
    else:
        amount_usd = parse_amount_usd(amount_raw) if amount_raw is not None else None
        if amount_usd is not None:
            if not math.isfinite(amount_usd) or amount_usd < 0.0:
                raise ValueError(f"Row {idx}: parsed amount_usd must be finite and >= 0.0, got {amount_usd!r}")
            if amount_usd == 0.0:
                amount_usd = 0.0

    fiscal_years = _clean_optional_str(row.get("fiscal_years"), field_name="fiscal_years")
    signature_date_iso = _validate_iso_date(row.get("signature_date_iso"), field_name="signature_date_iso")

    evidence_quote = common["evidence_quote"]
    if scrub_before_id:
        funding_source = _scrub_opt(funding_source)
        norm_funding_source = _scrub_opt(norm_funding_source)
        recipient_entity = _scrub_opt(recipient_entity)
        foreign_entity = _scrub_opt(foreign_entity)
        amount_raw = _scrub_opt(amount_raw)
        fiscal_years = _scrub_opt(fiscal_years)
        evidence_quote = pii.scrub_text(evidence_quote).scrubbed_text

    existing_id = _clean_optional_str(row.get("claim_id"), field_name="claim_id")
    if existing_id is not None:
        if not GRANT_CLAIM_ID_RE.fullmatch(existing_id):
            raise ValueError(f"Row {idx}: invalid grant claim_id={existing_id!r}")
        claim_id = existing_id
    else:
        disambig = "|".join(
            [
                str(funding_source or ""),
                str(recipient_entity or ""),
                str(foreign_entity or ""),
                str(amount_raw or ""),
                str(fiscal_years or ""),
                evidence_quote,
            ]
        )
        claim_id = _compute_claim_id(
            table_name=WITNESS_GRANT_DISCLOSURES_TABLE,
            witness_key=common["witness_key"],
            body_sha=common["body_sha"],
            claim_index=common["claim_index"],
            kind_value=disclosure_type,
            byte_start=common["byte_start"],
            byte_end=common["byte_end"],
            disambiguator=disambig,
        )

    if org_linker is not None:
        match = org_linker.resolve_recipient(recipient_entity)
        se_org_id = match.org_id if match is not None else None
        se_org_tier = match.match_tier if match is not None else None
    else:
        se_org_id, se_org_tier = _validate_spicyentities_org_link(
            row.get("spicyentities_org_id"),
            row.get("spicyentities_org_match_tier"),
            context=f"Row {idx}",
        )

    return {
        "claim_id": claim_id,
        "witness_key": common["witness_key"],
        "body_sha": common["body_sha"],
        "disclosure_type": disclosure_type,
        "funding_source": funding_source,
        "normalized_funding_source": norm_funding_source,
        "recipient_entity": recipient_entity,
        "foreign_entity": foreign_entity,
        "grant_or_contract_type": grant_type,
        "amount_raw": amount_raw,
        "amount_usd": amount_usd,
        "fiscal_years": fiscal_years,
        "signature_date_iso": signature_date_iso,
        "evidence_quote": evidence_quote,
        "byte_start": common["byte_start"],
        "byte_end": common["byte_end"],
        "on_ocr_page": common["on_ocr_page"],
        "ocr_repaired": common["ocr_repaired"],
        "attachment_status": ACCEPTED_ATTACHMENT_STATUS,
        "spicyentities_org_id": se_org_id,
        "spicyentities_org_match_tier": se_org_tier,
        "schema_version": WITNESS_PROFILES_SCHEMA_VERSION,
        "audience": PUBLIC_AUDIENCE,
    }


def validate_career_claim_row(row: Mapping[str, Any], *, idx: int = 0) -> None:
    """Validate one emitted witness_career_claims row against the ODCS schema contract."""
    _assert_no_forbidden_columns(row.keys(), context=f"witness_career_claims[{idx}]")
    if set(row.keys()) != set(CAREER_COLUMN_NAMES):
        missing = sorted(set(CAREER_COLUMN_NAMES) - set(row.keys()))
        extra = sorted(set(row.keys()) - set(CAREER_COLUMN_NAMES))
        raise ValueError(f"witness_career_claims[{idx}] columns mismatch: missing={missing}, extra={extra}")

    if not isinstance(row["claim_id"], str) or not CAREER_CLAIM_ID_RE.fullmatch(row["claim_id"]):
        raise ValueError(f"witness_career_claims[{idx}]: invalid claim_id={row['claim_id']!r}")
    if not isinstance(row["witness_key"], str) or not WITNESS_KEY_RE.fullmatch(row["witness_key"]):
        raise ValueError(f"witness_career_claims[{idx}]: invalid witness_key={row['witness_key']!r}")
    if not isinstance(row["body_sha"], str) or not BODY_SHA_RE.fullmatch(row["body_sha"]):
        raise ValueError(f"witness_career_claims[{idx}]: invalid body_sha={row['body_sha']!r}")
    if row["claim_type"] not in CAREER_CLAIM_TYPES:
        raise ValueError(f"witness_career_claims[{idx}]: invalid claim_type={row['claim_type']!r}")
    if row["degree_level"] is not None:
        if row["degree_level"] not in DEGREE_LEVEL_VALUES or row["claim_type"] != "education":
            raise ValueError(f"witness_career_claims[{idx}]: invalid degree_level={row['degree_level']!r}")
    if row["date_scope"] is not None and row["date_scope"] not in DATE_SCOPE_VALUES:
        raise ValueError(f"witness_career_claims[{idx}]: invalid date_scope={row['date_scope']!r}")
    for year_col in ("start_year", "end_year"):
        yv = row[year_col]
        if yv is not None and (not _is_strict_int(yv) or not (MIN_YEAR <= yv <= MAX_YEAR)):
            raise ValueError(f"witness_career_claims[{idx}]: invalid {year_col}={yv!r}")
    if row["start_year"] is not None and row["end_year"] is not None and row["end_year"] < row["start_year"]:
        raise ValueError(
            f"witness_career_claims[{idx}]: end_year ({row['end_year']}) < start_year ({row['start_year']})"
        )
    _validate_iso_date(row["as_of_date"], field_name="as_of_date")
    if not isinstance(row["evidence_quote"], str) or not row["evidence_quote"].strip():
        raise ValueError(f"witness_career_claims[{idx}]: empty evidence_quote")
    if not _is_strict_int(row["byte_start"]) or row["byte_start"] < 0:
        raise ValueError(f"witness_career_claims[{idx}]: invalid byte_start={row['byte_start']!r}")
    if not _is_strict_int(row["byte_end"]) or row["byte_end"] <= row["byte_start"]:
        raise ValueError(
            f"witness_career_claims[{idx}]: byte_end ({row['byte_end']!r}) <= byte_start ({row['byte_start']!r})"
        )
    if not isinstance(row["on_ocr_page"], bool) or not isinstance(row["ocr_repaired"], bool):
        raise ValueError(f"witness_career_claims[{idx}]: on_ocr_page/ocr_repaired must be bool")
    if row["attachment_status"] != ACCEPTED_ATTACHMENT_STATUS:
        raise ValueError(f"witness_career_claims[{idx}]: invalid attachment_status={row['attachment_status']!r}")
    _validate_spicyentities_org_link(
        row["spicyentities_org_id"],
        row["spicyentities_org_match_tier"],
        context=f"witness_career_claims[{idx}]",
    )
    if row["schema_version"] != WITNESS_PROFILES_SCHEMA_VERSION:
        raise ValueError(f"witness_career_claims[{idx}]: invalid schema_version={row['schema_version']!r}")
    if row["audience"] != PUBLIC_AUDIENCE:
        raise ValueError(f"witness_career_claims[{idx}]: invalid audience={row['audience']!r}")


def validate_grant_disclosure_row(row: Mapping[str, Any], *, idx: int = 0) -> None:
    """Validate one emitted witness_grant_disclosures row against the ODCS schema contract."""
    _assert_no_forbidden_columns(row.keys(), context=f"witness_grant_disclosures[{idx}]")
    if set(row.keys()) != set(GRANT_COLUMN_NAMES):
        missing = sorted(set(GRANT_COLUMN_NAMES) - set(row.keys()))
        extra = sorted(set(row.keys()) - set(GRANT_COLUMN_NAMES))
        raise ValueError(f"witness_grant_disclosures[{idx}] columns mismatch: missing={missing}, extra={extra}")

    if not isinstance(row["claim_id"], str) or not GRANT_CLAIM_ID_RE.fullmatch(row["claim_id"]):
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid claim_id={row['claim_id']!r}")
    if not isinstance(row["witness_key"], str) or not WITNESS_KEY_RE.fullmatch(row["witness_key"]):
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid witness_key={row['witness_key']!r}")
    if not isinstance(row["body_sha"], str) or not BODY_SHA_RE.fullmatch(row["body_sha"]):
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid body_sha={row['body_sha']!r}")
    if row["disclosure_type"] not in GRANT_DISCLOSURE_TYPES:
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid disclosure_type={row['disclosure_type']!r}")
    if row["grant_or_contract_type"] is not None and row["grant_or_contract_type"] not in GRANT_OR_CONTRACT_TYPE_VALUES:
        raise ValueError(
            f"witness_grant_disclosures[{idx}]: invalid grant_or_contract_type={row['grant_or_contract_type']!r}"
        )
    if row["amount_usd"] is not None:
        if (
            not _is_strict_number(row["amount_usd"])
            or not math.isfinite(float(row["amount_usd"]))
            or float(row["amount_usd"]) < 0.0
            or (float(row["amount_usd"]) == 0.0 and math.copysign(1.0, float(row["amount_usd"])) < 0.0)
        ):
            raise ValueError(f"witness_grant_disclosures[{idx}]: invalid amount_usd={row['amount_usd']!r}")
    _validate_iso_date(row["signature_date_iso"], field_name="signature_date_iso")
    if not isinstance(row["evidence_quote"], str) or not row["evidence_quote"].strip():
        raise ValueError(f"witness_grant_disclosures[{idx}]: empty evidence_quote")
    if not _is_strict_int(row["byte_start"]) or row["byte_start"] < 0:
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid byte_start={row['byte_start']!r}")
    if not _is_strict_int(row["byte_end"]) or row["byte_end"] <= row["byte_start"]:
        raise ValueError(
            f"witness_grant_disclosures[{idx}]: byte_end ({row['byte_end']!r}) <= byte_start ({row['byte_start']!r})"
        )
    if not isinstance(row["on_ocr_page"], bool) or not isinstance(row["ocr_repaired"], bool):
        raise ValueError(f"witness_grant_disclosures[{idx}]: on_ocr_page/ocr_repaired must be bool")
    if row["attachment_status"] != ACCEPTED_ATTACHMENT_STATUS:
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid attachment_status={row['attachment_status']!r}")
    _validate_spicyentities_org_link(
        row["spicyentities_org_id"],
        row["spicyentities_org_match_tier"],
        context=f"witness_grant_disclosures[{idx}]",
    )
    if row["schema_version"] != WITNESS_PROFILES_SCHEMA_VERSION:
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid schema_version={row['schema_version']!r}")
    if row["audience"] != PUBLIC_AUDIENCE:
        raise ValueError(f"witness_grant_disclosures[{idx}]: invalid audience={row['audience']!r}")


def _assert_no_null_arrow_types(schema: pa.Schema, *, table_name: str) -> None:
    def _check(dtype: pa.DataType, path: str) -> None:
        if pa.types.is_null(dtype):
            raise ValueError(f"{table_name}.{path} uses disallowed Arrow null type ({dtype})")
        if pa.types.is_list(dtype) or pa.types.is_large_list(dtype):
            _check(dtype.value_type, f"{path}[]")
        elif pa.types.is_struct(dtype):
            for child in dtype:
                _check(child.type, f"{path}.{child.name}")

    for field in schema:
        _check(field.type, field.name)


def validate_public_arrow_schema(table_name: str, schema: pa.Schema) -> None:
    """Validate an Arrow schema against the ODCS SchemaObject, REF-085, and Parquet metadata headers."""
    if table_name not in _SCHEMA_OBJECTS_BY_NAME:
        raise ValueError(f"Unknown witness profiles public table: {table_name!r}")
    _assert_no_forbidden_columns(schema.names, context=f"{table_name} Arrow schema")
    _assert_no_null_arrow_types(schema, table_name=table_name)

    parity_issues = archive_odcs.compare_parquet_schema_parity(
        _SCHEMA_OBJECTS_BY_NAME[table_name],
        schema,
        check_order=True,
        check_nullability=True,
    )
    if parity_issues:
        raise ValueError(f"{table_name} Arrow schema parity failure: {'; '.join(parity_issues)}")

    meta = schema.metadata or {}
    expected_meta = _parquet_schema_metadata(table_name)
    for key, expected_val in expected_meta.items():
        actual_val = meta.get(key)
        if actual_val != expected_val:
            raise ValueError(
                f"{table_name} Parquet metadata mismatch for {key.decode()!r}: "
                f"expected {expected_val.decode()!r}, got {actual_val!r}"
            )


def validate_public_table(table_name: str, table: pa.Table) -> dict[str, Any]:
    """Validate a public PyArrow Table end-to-end (schema, metadata, rows, PK uniqueness, 0% PII leak)."""
    validate_public_arrow_schema(table_name, table.schema)
    rows = table.to_pylist()
    seen_ids: set[str] = set()
    validator = validate_career_claim_row if table_name == WITNESS_CAREER_CLAIMS_TABLE else validate_grant_disclosure_row
    pii_fields = CAREER_STRING_COLUMNS if table_name == WITNESS_CAREER_CLAIMS_TABLE else GRANT_STRING_COLUMNS

    for idx, row in enumerate(rows):
        validator(row, idx=idx)
        cid = row["claim_id"]
        if cid in seen_ids:
            raise ValueError(f"{table_name}: duplicate primary key claim_id={cid!r}")
        seen_ids.add(cid)

    audit = pii.audit_emitted_records(rows, fields=pii_fields, doc_id_field="body_sha")
    if not audit["passed"]:
        raise ValueError(
            f"{table_name} 0% PII leak gate FAILED: leaks_by_kind={audit['leaks_by_kind']}, "
            f"leaking_docs={audit['leaking_docs']}"
        )
    return audit


def build_public_tables(
    attached_claims: Sequence[Mapping[str, Any]],
    *,
    auto_scrub_pii: bool = False,
    spicyentities_cat: Path | None = None,
    org_linker: SpicyEntitiesOrgLinker | None = None,
    require_spicyentities_organizations: bool = True,
) -> tuple[pa.Table, pa.Table, dict[str, Any]]:
    """Fail-closed transform of verified + attached claims into pinned public Arrow tables.

    Refuses any unverified claim, ``document_type == "other"`` row, non-``accepted_at_appearance``
    row, forbidden internal/HMAC/``person_key`` column, ODCS contract violation, duplicate primary
    key, or PII leak (0% leak gate via ``pii.audit_emitted_records``).

    When ``spicyentities_cat`` (or ``org_linker``) is supplied, deterministically resolves
    ``organization``/``normalized_organization`` on career claims and ``recipient_entity`` on
    grant disclosures onto nullable ``spicyentities_org_id`` + ``spicyentities_org_match_tier``.
    """
    resolved_linker = org_linker
    if resolved_linker is None and spicyentities_cat is not None:
        resolved_linker = SpicyEntitiesOrgLinker.from_catalog(
            spicyentities_cat,
            require_organizations=require_spicyentities_organizations,
        )

    career_rows: list[dict[str, Any]] = []
    grant_rows: list[dict[str, Any]] = []
    raw_pii_check_rows: list[dict[str, Any]] = []

    for idx, row in enumerate(attached_claims):
        common = _extract_common_validated_fields(row, idx=idx, require_verified_flag=True)
        raw_type = row.get("claim_type") or row.get("disclosure_type") or row.get("type")
        if raw_type in CAREER_CLAIM_TYPES:
            projected = _project_career_row(
                row,
                common,
                idx=idx,
                scrub_before_id=auto_scrub_pii,
                org_linker=resolved_linker,
            )
            career_rows.append(projected)
        elif raw_type in GRANT_DISCLOSURE_TYPES:
            projected = _project_grant_row(
                row,
                common,
                idx=idx,
                scrub_before_id=auto_scrub_pii,
                org_linker=resolved_linker,
            )
            grant_rows.append(projected)
        else:
            raise ValueError(f"Row {idx}: unknown or unsupported claim type {raw_type!r}")

        if not auto_scrub_pii:
            raw_pii_check_rows.append(
                {k: row.get(k) for k in ("body_sha", *_RAW_INPUT_PII_FIELDS) if k in row}
            )

    if auto_scrub_pii:
        career_rows, _ = pii.export_public_records(
            career_rows, fields=PUBLIC_CAREER_PII_FIELDS, doc_id_field="body_sha"
        )
        grant_rows, _ = pii.export_public_records(
            grant_rows, fields=PUBLIC_GRANT_PII_FIELDS, doc_id_field="body_sha"
        )
    else:
        raw_audit = pii.audit_emitted_records(
            raw_pii_check_rows, fields=_RAW_INPUT_PII_FIELDS, doc_id_field="body_sha"
        )
        if not raw_audit["passed"]:
            raise ValueError(
                f"Public witness profile 0% PII leak gate FAILED on input claims: "
                f"leaks_by_kind={raw_audit['leaks_by_kind']}, leaking_docs={raw_audit['leaking_docs']}"
            )

    # Deterministic sort order independent of input row order.
    career_rows.sort(
        key=lambda r: (
            r["witness_key"],
            r["body_sha"],
            r["byte_start"],
            r["byte_end"],
            r["claim_type"],
            r["claim_id"],
        )
    )
    grant_rows.sort(
        key=lambda r: (
            r["witness_key"],
            r["body_sha"],
            r["byte_start"],
            r["byte_end"],
            r["disclosure_type"],
            r["claim_id"],
        )
    )

    career_table = pa.Table.from_pylist(career_rows, schema=WITNESS_CAREER_CLAIMS_SCHEMA)
    grant_table = pa.Table.from_pylist(grant_rows, schema=WITNESS_GRANT_DISCLOSURES_SCHEMA)

    career_audit = validate_public_table(WITNESS_CAREER_CLAIMS_TABLE, career_table)
    grant_audit = validate_public_table(WITNESS_GRANT_DISCLOSURES_TABLE, grant_table)

    summary = {
        "schema_version": WITNESS_PROFILES_SCHEMA_VERSION,
        "source_claims_schema_version": SCHEMA_VERSION,
        "audience": PUBLIC_AUDIENCE,
        "refspec_join_key": REFSPEC_JOIN_KEY,
        "career_claims_rows": career_table.num_rows,
        "grant_disclosures_rows": grant_table.num_rows,
        "career_claims_by_type": dict(sorted(Counter(r["claim_type"] for r in career_rows).items())),
        "grant_disclosures_by_type": dict(sorted(Counter(r["disclosure_type"] for r in grant_rows).items())),
        "spicyentities_org_links": {
            "enabled": resolved_linker is not None,
            "career_claims_linked": sum(1 for r in career_rows if r["spicyentities_org_id"] is not None),
            "career_claims_by_tier": dict(
                sorted(
                    Counter(
                        r["spicyentities_org_match_tier"]
                        for r in career_rows
                        if r["spicyentities_org_match_tier"] is not None
                    ).items()
                )
            ),
            "grant_disclosures_linked": sum(1 for r in grant_rows if r["spicyentities_org_id"] is not None),
            "grant_disclosures_by_tier": dict(
                sorted(
                    Counter(
                        r["spicyentities_org_match_tier"]
                        for r in grant_rows
                        if r["spicyentities_org_match_tier"] is not None
                    ).items()
                )
            ),
        },
        "pii_audit": {
            "career_claims": {
                "total_records": career_audit["total_records"],
                "total_leaks": career_audit["total_leaks"],
                "passed": career_audit["passed"],
            },
            "grant_disclosures": {
                "total_records": grant_audit["total_records"],
                "total_leaks": grant_audit["total_leaks"],
                "passed": grant_audit["passed"],
            },
            "passed": career_audit["passed"] and grant_audit["passed"],
        },
    }
    return career_table, grant_table, summary


def _is_internal_dedupe_name(name: str) -> bool:
    low = name.casefold()
    return "internal_dedupe" in low or "hmac" in low or "dedupe_signals" in low


def verify_internal_dedupe_separation(
    output_dir: Path,
    *,
    internal_dedupe_path: Path | None = None,
) -> dict[str, Any]:
    """Verify internal_dedupe_signals.parquet is strictly separated from public exports."""
    resolved_out = output_dir.resolve()
    if resolved_out.exists():
        for dirpath, dirnames, filenames in os.walk(resolved_out, followlinks=False):
            dp = Path(dirpath)
            for name in (*dirnames, *filenames):
                full_path = dp / name
                rel_str = str(full_path.relative_to(resolved_out))
                link_target = os.readlink(full_path) if full_path.is_symlink() else ""
                resolved_target = ""
                if full_path.is_symlink():
                    try:
                        resolved_target = str(full_path.resolve())
                    except OSError:
                        resolved_target = ""
                if (
                    _is_internal_dedupe_name(name)
                    or _is_internal_dedupe_name(rel_str)
                    or (link_target and _is_internal_dedupe_name(link_target))
                    or (resolved_target and _is_internal_dedupe_name(resolved_target))
                ):
                    raise ValueError(
                        f"Refusing internal dedupe/HMAC artifact inside public export directory: {full_path}"
                    )

    result: dict[str, Any] = {
        "public_dir_clean": True,
        "internal_dedupe_checked": False,
    }
    if internal_dedupe_path is not None:
        raw_abs = internal_dedupe_path.expanduser().absolute()
        resolved_internal = internal_dedupe_path.resolve()
        if (
            resolved_internal == resolved_out
            or resolved_internal.is_relative_to(resolved_out)
            or raw_abs == resolved_out
            or raw_abs.is_relative_to(resolved_out)
        ):
            raise ValueError(
                f"internal_dedupe_signals.parquet must not live inside public export directory: {resolved_internal}"
            )
        if not resolved_internal.is_file():
            raise FileNotFoundError(f"internal_dedupe_signals.parquet not found: {resolved_internal}")
        tbl = pq.read_table(resolved_internal)
        if "audience" not in tbl.column_names:
            raise ValueError(
                f"internal_dedupe_signals.parquet missing required 'audience' column: {resolved_internal}"
            )
        if tbl.num_rows > 0:
            audiences = set(tbl.column("audience").to_pylist())
            if audiences != {INTERNAL_AUDIENCE}:
                raise ValueError(
                    f"internal_dedupe_signals.parquet must carry strictly audience={INTERNAL_AUDIENCE!r}, got {sorted(audiences, key=str)!r}"
                )
        hmac_cols = sorted(c for c in tbl.column_names if "hmac" in c.casefold())
        public_cols = set(CAREER_COLUMN_NAMES) | set(GRANT_COLUMN_NAMES)
        leaked_cols = sorted(set(hmac_cols) & public_cols)
        if leaked_cols:
            raise ValueError(f"Internal HMAC columns overlap public schema: {leaked_cols}")
        result.update(
            {
                "internal_dedupe_checked": True,
                "internal_dedupe_rows": tbl.num_rows,
                "internal_dedupe_audience": INTERNAL_AUDIENCE,
                "internal_hmac_columns_isolated": hmac_cols,
            }
        )
    return result


def _write_parquet_atomic(table: pa.Table, path: Path) -> str:
    """Write a deterministic ZSTD-compressed Parquet file atomically and return its SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        pq.write_table(
            table,
            tmp_path,
            compression="zstd",
            compression_level=3,
            use_dictionary=True,
            write_statistics=True,
            write_page_index=True,
            store_schema=True,
        )
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_exported_parquet_file(table_name: str, path: Path) -> dict[str, Any]:
    """Re-read an exported Parquet file from disk and validate schema, metadata, rows, and 0% PII."""
    pf = pq.ParquetFile(path)
    validate_public_arrow_schema(table_name, pf.schema_arrow)
    tbl = pf.read()
    audit = validate_public_table(table_name, tbl)
    return {
        "path": str(path),
        "rows": tbl.num_rows,
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "pii_leaks": audit["total_leaks"],
        "passed": audit["passed"],
    }


def export_public_witness_profiles(
    attached_claims: Sequence[Mapping[str, Any]],
    output_dir: Path,
    *,
    auto_scrub_pii: bool = False,
    internal_dedupe_path: Path | None = None,
    spicyentities_cat: Path | None = None,
    org_linker: SpicyEntitiesOrgLinker | None = None,
    require_spicyentities_organizations: bool = True,
) -> dict[str, Any]:
    """Build, validate, and atomically write both public witness profile Parquet tables."""
    sep = verify_internal_dedupe_separation(output_dir, internal_dedupe_path=internal_dedupe_path)
    career_table, grant_table, summary = build_public_tables(
        attached_claims,
        auto_scrub_pii=auto_scrub_pii,
        spicyentities_cat=spicyentities_cat,
        org_linker=org_linker,
        require_spicyentities_organizations=require_spicyentities_organizations,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    career_path = output_dir / f"{WITNESS_CAREER_CLAIMS_TABLE}.parquet"
    grant_path = output_dir / f"{WITNESS_GRANT_DISCLOSURES_TABLE}.parquet"

    _write_parquet_atomic(career_table, career_path)
    _write_parquet_atomic(grant_table, grant_path)

    career_verified = validate_exported_parquet_file(WITNESS_CAREER_CLAIMS_TABLE, career_path)
    grant_verified = validate_exported_parquet_file(WITNESS_GRANT_DISCLOSURES_TABLE, grant_path)

    return {
        **summary,
        "internal_dedupe_separation": sep,
        "files": {
            WITNESS_CAREER_CLAIMS_TABLE: career_verified,
            WITNESS_GRANT_DISCLOSURES_TABLE: grant_verified,
        },
    }


# --- Pipeline joining & attach.sql runner for raw witness_claims outputs ---


def join_and_filter_attached_claims(
    claims_rows: Sequence[Mapping[str, Any]],
    subjects_rows: Sequence[Mapping[str, Any]],
    dispositions_rows: Sequence[Mapping[str, Any]],
    *,
    family: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Join raw pipeline claims, subjects, and attach.sql dispositions; keep only eligible public rows.

    Explicitly refuses any forbidden internal/HMAC column in ``claims_rows``.
    Drops ``person_key`` from ``dispositions_rows`` so it never enters public records (REF-085).
    """
    for idx, c in enumerate(claims_rows):
        _assert_no_forbidden_columns(c.keys(), context=f"pipeline claims[{idx}]")

    doc_type_by_body: dict[str, str | None] = {}
    grounded_indices_by_body: dict[str, set[int]] = {}
    unnamed_grounded_by_body: Counter[str] = Counter()
    for s in subjects_rows:
        if family is not None and s.get("family") is not None and s.get("family") != family:
            continue
        body = s.get("body_sha")
        dt = s.get("document_type")
        if not isinstance(body, str):
            continue
        if body in doc_type_by_body and doc_type_by_body[body] != dt:
            # Conservative fail-closed: if any subject row marks the doc "other", treat as "other".
            if dt == "other":
                doc_type_by_body[body] = "other"
        else:
            doc_type_by_body[body] = dt
        if s.get("grounded") is True:
            si = s.get("subject_index")
            if _is_strict_int(si) and si >= 0:
                grounded_indices_by_body.setdefault(body, set()).add(si)
            elif si is None:
                unnamed_grounded_by_body[body] += 1

    def _grounded_count(body_sha: str) -> int:
        return len(grounded_indices_by_body.get(body_sha, set())) + unnamed_grounded_by_body.get(body_sha, 0)

    accepted_dispositions_by_body: dict[str, list[dict[str, Any]]] = {}
    excluded_dispositions: Counter[str] = Counter()
    for idx, d in enumerate(dispositions_rows):
        _assert_no_forbidden_columns(
            [k for k in d.keys() if str(k).casefold() != "person_key"],
            context=f"dispositions[{idx}]",
        )
        if d.get("control_id") is not None:
            excluded_dispositions["planted_control"] += 1
            continue
        disp = d.get("disposition")
        if disp != ACCEPTED_ATTACHMENT_STATUS:
            excluded_dispositions[f"{disp}:{d.get('reason')}"] += 1
            continue
        body = d.get("body_sha")
        wk = d.get("witness_key")
        if not isinstance(body, str) or not isinstance(wk, str):
            excluded_dispositions["missing_keys"] += 1
            continue
        g_count = _grounded_count(body)
        if g_count == 0:
            excluded_dispositions["no_grounded_subject"] += 1
            continue
        raw_si = d.get("subject_index")
        if raw_si is not None:
            if not _is_strict_int(raw_si) or raw_si < 0:
                excluded_dispositions["invalid_subject_index"] += 1
                continue
            known_indices = grounded_indices_by_body.get(body)
            if known_indices and raw_si not in known_indices:
                excluded_dispositions["ungrounded_subject_index"] += 1
                continue
        elif g_count > 1:
            # Fail closed: multi-subject document cannot attach when disposition omits subject_index.
            excluded_dispositions["multi_subject_missing_subject_index"] += 1
            continue
        # Explicitly drop person_key here (REF-085).
        accepted_dispositions_by_body.setdefault(body, []).append(
            {
                "witness_key": wk,
                "subject_index": raw_si,
                "attachment_status": ACCEPTED_ATTACHMENT_STATUS,
                "as_of_date": d.get("as_of") or d.get("as_of_date") or d.get("document_date"),
            }
        )

    # Deduplicate (body_sha, witness_key, subject_index) deterministically, preferring non-null as_of_date (P2-2).
    for body, entries in accepted_dispositions_by_body.items():
        dedup: dict[tuple[str, int | None], dict[str, Any]] = {}
        for e in sorted(
            entries,
            key=lambda x: (
                x["witness_key"],
                -1 if x["subject_index"] is None else x["subject_index"],
                0 if x.get("as_of_date") else 1,
                str(x.get("as_of_date") or ""),
            ),
        ):
            dedup.setdefault((e["witness_key"], e["subject_index"]), e)
        accepted_dispositions_by_body[body] = list(dedup.values())

    attached: list[dict[str, Any]] = []
    excluded_claims: Counter[str] = Counter()

    for c in claims_rows:
        if family is not None and c.get("family") is not None and c.get("family") != family:
            excluded_claims["other_family"] += 1
            continue
        if c.get("verified") is not True:
            excluded_claims["unverified"] += 1
            continue
        body = c.get("body_sha")
        doc_type = doc_type_by_body.get(body) if isinstance(body, str) else None
        if doc_type == "other" or doc_type not in ALLOWED_PUBLIC_DOCUMENT_TYPES:
            excluded_claims[f"document_type:{doc_type}"] += 1
            continue
        if not isinstance(body, str) or _grounded_count(body) == 0:
            excluded_claims["no_grounded_subject"] += 1
            continue
        disps = accepted_dispositions_by_body.get(body, [])
        if not disps:
            excluded_claims["not_accepted_at_appearance"] += 1
            continue

        claim_si = c.get("subject_index")
        if claim_si is not None and (not _is_strict_int(claim_si) or claim_si < 0):
            excluded_claims["invalid_subject_index"] += 1
            continue
        g_count = _grounded_count(body)
        known_indices = grounded_indices_by_body.get(body)

        matched_any = False
        for disp in disps:
            disp_si = disp["subject_index"]
            if disp_si is not None:
                if claim_si is not None:
                    if claim_si != disp_si:
                        continue
                elif g_count > 1:
                    continue
            else:
                if g_count > 1:
                    continue
                if claim_si is not None and known_indices and claim_si not in known_indices:
                    continue

            matched_any = True
            row = {k: v for k, v in c.items() if k != "audience"}
            row["audience"] = PUBLIC_AUDIENCE
            row["document_type"] = doc_type
            row["witness_key"] = disp["witness_key"]
            row["attachment_status"] = ACCEPTED_ATTACHMENT_STATUS
            if disp.get("as_of_date"):
                row["as_of_date"] = disp["as_of_date"]
            attached.append(row)

        if not matched_any:
            excluded_claims["subject_index_mismatch"] += 1

    stats = {
        "input_claims_rows": len(claims_rows),
        "input_subjects_rows": len(subjects_rows),
        "input_dispositions_rows": len(dispositions_rows),
        "accepted_bodies": len(accepted_dispositions_by_body),
        "attached_verified_claims": len(attached),
        "excluded_dispositions": dict(sorted(excluded_dispositions.items())),
        "excluded_claims": dict(sorted(excluded_claims.items())),
    }
    return attached, stats


def run_attach_dispositions(
    base_dir: Path,
    *,
    prompt: str,
    release_dir: Path,
    runtime_config: Path,
    family: str = "gemini",
    splits: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Run CT's pinned attach.sql against a run directory using an isolated temporary workspace.

    Never writes into ``release_dir`` or the original runtime workspace.
    """
    from docspec_client.client import NativeDatasets

    from .attach import natural_links, ordered_steps
    from .run import load_inputs

    selection, texts = load_inputs(base_dir)
    chosen = [s for s in selection if splits is None or s.get("split") in set(splits)]
    bodies = {s["body_sha"] for s in chosen}

    claims_all = pq.read_table(base_dir / "runs" / prompt / "claims.parquet").to_pylist()
    subjects_all = pq.read_table(base_dir / "runs" / prompt / "subjects.parquet").to_pylist()

    claims = [
        {
            "body_sha": c["body_sha"],
            "claim_index": c["claim_index"],
            "type": c["type"],
            "organization": c["organization"],
            "normalized_organization": c.get("normalized_organization") or c["organization"],
            "normalized_parent_body": c.get("normalized_parent_body") or c.get("parent_body"),
            "verified": c["verified"],
            "reasons": c["reasons"],
        }
        for c in claims_all
        if c["family"] == family and c["body_sha"] in bodies
    ]
    subjects = [
        {
            "body_sha": s["body_sha"],
            "subject_index": s["subject_index"],
            "verbatim": s.get("verbatim"),
            "grounded": s["grounded"],
            "document_type": s["document_type"],
        }
        for s in subjects_all
        if s["family"] == family and s["body_sha"] in bodies
    ]
    links = natural_links(chosen)

    orig_rt = json.loads(runtime_config.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="ct-witness-attach-") as td:
        work = Path(td)
        isolated_rt = dict(orig_rt, workspace=str(work / "workspace"))
        isolated_rt_path = work / "runtime.json"
        isolated_rt_path.write_text(json.dumps(isolated_rt, indent=1) + "\n", encoding="utf-8")

        tables = {
            "links": pa.Table.from_pylist(
                links,
                schema=pa.schema(
                    [
                        ("link_id", pa.string()),
                        ("control_id", pa.string()),
                        ("body_sha", pa.string()),
                        ("link_key", pa.string()),
                        ("witness_key", pa.string()),
                        ("document_date", pa.string()),
                        ("control_reason", pa.string()),
                        ("control_expect", pa.string()),
                    ]
                ),
            ),
            "subjects": pa.Table.from_pylist(
                subjects,
                schema=pa.schema(
                    [
                        ("body_sha", pa.string()),
                        ("subject_index", pa.int64()),
                        ("verbatim", pa.string()),
                        ("grounded", pa.bool_()),
                        ("document_type", pa.string()),
                    ]
                ),
            ),
            "claims": pa.Table.from_pylist(
                claims,
                schema=pa.schema(
                    [
                        ("body_sha", pa.string()),
                        ("claim_index", pa.int64()),
                        ("type", pa.string()),
                        ("organization", pa.string()),
                        ("normalized_organization", pa.string()),
                        ("normalized_parent_body", pa.string()),
                        ("verified", pa.bool_()),
                        ("reasons", pa.list_(pa.string())),
                    ]
                ),
            ),
            "texts": pa.table(
                {
                    "body_sha": sorted(bodies),
                    "text": [texts[b]["text"] for b in sorted(bodies)],
                },
                schema=pa.schema([("body_sha", pa.string()), ("text", pa.string())]),
            ),
        }
        inputs = []
        for name, table in tables.items():
            pq_path = work / f"{name}.parquet"
            pq.write_table(table, pq_path)
            inputs.append({"name": name, "kind": "parquet", "path": str(pq_path)})
        for t in ("witnesses", "meetings", "detail"):
            inputs.append({"name": f"release_{t}", "kind": "parquet", "path": str(release_dir / f"{t}.parquet")})

        job = {
            "scratch": str(work / "scratch"),
            "inputs": inputs,
            "steps": ordered_steps(),
            "outputs": [],
            "queries": [
                {"name": "dispositions", "sql": "SELECT * FROM dispositions ORDER BY link_id"},
            ],
        }
        job_path = work / "job.json"
        job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")

        with NativeDatasets.from_config(isolated_rt_path) as engine:
            result = engine.run_job(job_path, log=work / "engine.log")
        return list(result["queries"][0]["data"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    contracts_p = sub.add_parser("contracts", help="Write or drift-check witness-profiles ODCS v3.2.0 contracts.")
    contracts_p.add_argument("--check", action="store_true", help="Fail if committed contracts drift.")
    contracts_p.add_argument("--write", action="store_true", help="Write deterministic contracts to --output-dir.")
    contracts_p.add_argument("--output-dir", type=Path, default=WITNESS_PROFILES_CONTRACTS_DIR)

    export_p = sub.add_parser("export", help="Export verified + attached witness claims into public ODCS Parquet tables.")
    export_p.add_argument("--base", type=Path, required=True, help="Witness claims run directory (with runs/<prompt>/).")
    export_p.add_argument("--prompt", default="v3")
    export_p.add_argument("--family", default="gemini")
    export_p.add_argument("--split", action="append", default=None, help="Restrict attach.sql to specific split(s).")
    export_p.add_argument("--dispositions", type=Path, default=None, help="Existing attach.sql dispositions JSON/Parquet.")
    export_p.add_argument("--release-dir", type=Path, default=None, help="Pinned CT archive release dir for attach.sql.")
    export_p.add_argument("--runtime-config", type=Path, default=None, help="Local DocSpec runtime.json for attach.sql.")
    export_p.add_argument("--output-dir", type=Path, required=True, help="Public export output directory (outside git).")
    export_p.add_argument("--internal-dedupe", type=Path, default=None, help="Optional internal_dedupe_signals.parquet to audit separation.")
    export_p.add_argument(
        "--spicyentities-cat",
        type=Path,
        default=None,
        help="Optional read-only spicyentities-cat dir to deterministically cross-link spicyentities_org_id.",
    )

    args = parser.parse_args(argv)
    if args.command == "contracts":
        if args.check:
            errors = check_witness_profile_contract_drift(args.output_dir)
            if errors:
                for err in errors:
                    print(err, file=sys.stderr)
                return 1
            print(f"Witness-profiles ODCS contracts OK: {args.output_dir}")
            return 0
        written = write_witness_profile_contracts(args.output_dir)
        print(f"Wrote {len(written)} witness-profiles ODCS contract files to {args.output_dir}")
        return 0

    claims_rows = pq.read_table(args.base / "runs" / args.prompt / "claims.parquet").to_pylist()
    subjects_rows = pq.read_table(args.base / "runs" / args.prompt / "subjects.parquet").to_pylist()

    if args.dispositions is not None:
        if args.dispositions.suffix == ".parquet":
            dispositions_rows = pq.read_table(args.dispositions).to_pylist()
        else:
            dispositions_rows = json.loads(args.dispositions.read_text(encoding="utf-8"))
    else:
        if args.release_dir is None or args.runtime_config is None:
            raise ValueError("Provide either --dispositions or both --release-dir and --runtime-config")
        dispositions_rows = run_attach_dispositions(
            args.base,
            prompt=args.prompt,
            release_dir=args.release_dir,
            runtime_config=args.runtime_config,
            family=args.family,
            splits=args.split,
        )

    attached, join_stats = join_and_filter_attached_claims(
        claims_rows, subjects_rows, dispositions_rows, family=args.family
    )
    receipt = export_public_witness_profiles(
        attached,
        args.output_dir,
        internal_dedupe_path=args.internal_dedupe,
        spicyentities_cat=args.spicyentities_cat,
    )
    receipt["join_stats"] = join_stats
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

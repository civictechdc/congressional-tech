"""Tests for Congress Explorer MCP SpicyEntities bridge (`resolve_entity` and `get_entity_relationships`)."""
import asyncio
from datetime import date
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
import urllib.request

from fastmcp import Client
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congressional_explorer_mcp.server import create_server
from congressional_explorer_mcp.spicyentities_bridge import (
    _build_cross_links,
    _discover_local_catalog,
    _discover_local_pack,
    _extract_selected_release,
    _resolve_catalog_uri,
    _resolve_version_file,
    clear_spicyentities_cache,
    external_url,
    get_spicy_entity_relationships,
    normalize_scheme,
    resolve_spicy_entity,
)

LOCAL_PACK = Path.home() / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack' / 'manifest.json'
LOCAL_CAT = Path.home() / 'Work' / 'artifacts' / 'spicyentities-cat-20261204' / 'spicyentities-cat' / 'catalog.lock.json'


def _forbid_network(*args, **kwargs):
    raise AssertionError(f'Unexpected network call in offline test: args={args!r}, kwargs={kwargs!r}')


def _block_network(monkeypatch) -> None:
    monkeypatch.setattr(urllib.request, 'urlopen', _forbid_network)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', _forbid_network)


def _write_catalog_tables(
    tables_dir: Path,
    *,
    include_identifier_audience: bool = True,
    include_witness_decisions: bool = True,
    include_projected_relationships: bool = False,
    person_canonical_name: str = 'Jane Public',
) -> dict[str, Path]:
    tables_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    def write(alias: str, schema: pa.Schema, rows: list[dict]) -> None:
        out = tables_dir / f'{alias}.parquet'
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), out)
        paths[alias] = out

    write(
        'answers/entity-resolution',
        pa.schema([
            ('entity_id', pa.string()),
            ('entity_kind', pa.string()),
            ('status', pa.string()),
            ('resolution_status', pa.string()),
            ('current_entity_id', pa.string()),
            ('successor_entity_ids', pa.string()),
            ('current_successor_entity_ids', pa.string()),
            ('audience', pa.string()),
            ('as_of', pa.date32()),
        ]),
        [
            {
                'entity_id': 'person:pub001',
                'entity_kind': 'person',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'person:pub001',
                'successor_entity_ids': None,
                'current_successor_entity_ids': None,
                'audience': 'publishable',
                'as_of': date(2026, 11, 22),
            },
            {
                'entity_id': 'person:int001',
                'entity_kind': 'person',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'person:int001',
                'successor_entity_ids': None,
                'current_successor_entity_ids': None,
                'audience': 'internal_evidence_only',
                'as_of': date(2026, 11, 22),
            },
            {
                'entity_id': 'org:pub001',
                'entity_kind': 'organization',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'org:pub001',
                'successor_entity_ids': None,
                'current_successor_entity_ids': None,
                'audience': 'publishable',
                'as_of': date(2026, 11, 22),
            },
        ],
    )

    write(
        'linked/people',
        pa.schema([
            ('person_id', pa.string()),
            ('canonical_name', pa.string()),
            ('normalized_name', pa.string()),
            ('birth_year', pa.int64()),
            ('primary_role', pa.string()),
            ('status', pa.string()),
            ('audience', pa.string()),
        ]),
        [
            {
                'person_id': 'person:pub001',
                'canonical_name': person_canonical_name,
                'normalized_name': person_canonical_name.lower(),
                'birth_year': 1970,
                'primary_role': 'legislator',
                'status': 'active',
                'audience': 'publishable',
            },
            {
                'person_id': 'person:int001',
                'canonical_name': 'Hidden Person',
                'normalized_name': 'hidden person',
                'birth_year': 1975,
                'primary_role': 'witness',
                'status': 'active',
                'audience': 'internal_evidence_only',
            },
        ],
    )

    write(
        'linked/organizations',
        pa.schema([
            ('org_id', pa.string()),
            ('canonical_name', pa.string()),
            ('org_kind', pa.string()),
            ('parent_org_id', pa.string()),
            ('state', pa.string()),
            ('country', pa.string()),
            ('status', pa.string()),
            ('audience', pa.string()),
        ]),
        [
            {
                'org_id': 'org:pub001',
                'canonical_name': 'Civic Data Office',
                'org_kind': 'agency',
                'parent_org_id': None,
                'state': 'DC',
                'country': 'US',
                'status': 'active',
                'audience': 'publishable',
            },
        ],
    )

    id_fields = [
        ('entity_kind', pa.string()),
        ('source_system', pa.string()),
        ('source_identifier', pa.string()),
        ('person_id', pa.string()),
        ('org_id', pa.string()),
        ('is_primary', pa.bool_()),
        ('valid_from', pa.date32()),
        ('valid_through', pa.date32()),
    ]
    id_rows = [
        {
            'entity_kind': 'person',
            'source_system': 'bioguide',
            'source_identifier': 'P000001',
            'person_id': 'person:pub001',
            'org_id': None,
            'is_primary': True,
            'valid_from': None,
            'valid_through': None,
            'audience': 'publishable',
        },
        {
            'entity_kind': 'person',
            'source_system': 'ct_witness_appearance',
            'source_identifier': 'aaaa1111bbbb2222',
            'person_id': 'person:pub001',
            'org_id': None,
            'is_primary': False,
            'valid_from': None,
            'valid_through': None,
            'audience': 'publishable',
        },
        {
            'entity_kind': 'person',
            'source_system': 'fec_candidate',
            'source_identifier': 'H0XX99999',
            'person_id': 'person:pub001',
            'org_id': None,
            'is_primary': False,
            'valid_from': None,
            'valid_through': None,
            'audience': 'internal_evidence_only',
        },
        {
            'entity_kind': 'person',
            'source_system': 'ct_witness_appearance',
            'source_identifier': 'deadbeef00001111',
            'person_id': 'person:pub001',
            'org_id': None,
            'is_primary': False,
            'valid_from': None,
            'valid_through': None,
            'audience': 'internal_evidence_only',
        },
        {
            'entity_kind': 'person',
            'source_system': 'sec',
            'source_identifier': '0000999999',
            'person_id': 'person:pub001',
            'org_id': None,
            'is_primary': False,
            'valid_from': None,
            'valid_through': None,
            'audience': None,
        },
        {
            'entity_kind': 'person',
            'source_system': 'bioguide',
            'source_identifier': 'X000999',
            'person_id': 'person:int001',
            'org_id': None,
            'is_primary': True,
            'valid_from': None,
            'valid_through': None,
            'audience': 'internal_evidence_only',
        },
        {
            'entity_kind': 'organization',
            'source_system': 'sam',
            'source_identifier': 'UEI000000001',
            'person_id': None,
            'org_id': 'org:pub001',
            'is_primary': True,
            'valid_from': None,
            'valid_through': None,
            'audience': 'publishable',
        },
        {
            'entity_kind': 'organization',
            'source_system': 'wikidata_org',
            'source_identifier': 'Q777001',
            'person_id': None,
            'org_id': 'org:pub001',
            'is_primary': False,
            'valid_from': None,
            'valid_through': None,
            'audience': 'publishable',
        },
        {
            'entity_kind': 'organization',
            'source_system': 'wikidata_org',
            'source_identifier': 'Q777999',
            'person_id': None,
            'org_id': 'org:pub001',
            'is_primary': False,
            'valid_from': None,
            'valid_through': None,
            'audience': 'internal_evidence_only',
        },
    ]
    if include_identifier_audience:
        id_fields.append(('audience', pa.string()))
    else:
        id_rows = [{k: v for k, v in row.items() if k != 'audience'} for row in id_rows]
    write('linked/entity-identifiers', pa.schema(id_fields), id_rows)

    if include_witness_decisions:
        write(
            'answers/witness-appearance-decisions',
            pa.schema([
                ('witness_key', pa.string()),
                ('lda_lobbyist_id', pa.string()),
                ('decision', pa.string()),
                ('rule', pa.string()),
                ('chamber', pa.string()),
                ('disposition', pa.string()),
                ('ruling', pa.string()),
                ('audience', pa.string()),
            ]),
            [
                {
                    'witness_key': 'aaaa1111bbbb2222',
                    'lda_lobbyist_id': '100001',
                    'decision': 'accepted',
                    'rule': 'owner-witness-publication',
                    'chamber': 'house',
                    'disposition': 'admitted',
                    'ruling': 'approved',
                    'audience': 'publishable',
                },
                {
                    'witness_key': 'deadbeef00001111',
                    'lda_lobbyist_id': '999999',
                    'decision': 'held',
                    'rule': 'pending-review',
                    'chamber': 'senate',
                    'disposition': 'held',
                    'ruling': 'pending',
                    'audience': 'internal_evidence_only',
                },
            ],
        )

    if include_projected_relationships:
        write(
            'answers/projected-relationships',
            pa.schema([
                ('relationship_key', pa.string()),
                ('as_of', pa.date32()),
                ('relationship_type', pa.string()),
                ('subject_kind', pa.string()),
                ('subject_system', pa.string()),
                ('subject_identifier', pa.string()),
                ('subject_entity_id', pa.string()),
                ('object_kind', pa.string()),
                ('object_system', pa.string()),
                ('object_identifier', pa.string()),
                ('object_entity_id', pa.string()),
                ('role_detail', pa.string()),
                ('valid_from', pa.date32()),
                ('valid_through', pa.date32()),
                ('is_current', pa.bool_()),
                ('assumed_open', pa.bool_()),
                ('asserted_by', pa.string()),
                ('episode_count', pa.int64()),
                ('conflict', pa.bool_()),
                ('audience', pa.string()),
            ]),
            [
                {
                    'relationship_key': 'ct_witness_appearance:aaaa1111bbbb2222|testified_representing|sam:UEI000000001',
                    'as_of': date(2026, 11, 22),
                    'relationship_type': 'testified_representing',
                    'subject_kind': 'person',
                    'subject_system': 'ct_witness_appearance',
                    'subject_identifier': 'aaaa1111bbbb2222',
                    'subject_entity_id': 'person:pub001',
                    'object_kind': 'organization',
                    'object_system': 'sam',
                    'object_identifier': 'UEI000000001',
                    'object_entity_id': 'org:pub001',
                    'role_detail': 'Director',
                    'valid_from': date(2025, 4, 1),
                    'valid_through': date(2025, 4, 1),
                    'is_current': False,
                    'assumed_open': False,
                    'asserted_by': 'congressional-tech:witness-appearances',
                    'episode_count': 1,
                    'conflict': False,
                    'audience': 'publishable',
                },
                {
                    'relationship_key': 'internal:hidden|former_official_of|sam:UEI000000001',
                    'as_of': date(2026, 11, 22),
                    'relationship_type': 'former_official_of',
                    'subject_kind': 'person',
                    'subject_system': 'internal',
                    'subject_identifier': 'hidden',
                    'subject_entity_id': 'person:pub001',
                    'object_kind': 'organization',
                    'object_system': 'sam',
                    'object_identifier': 'UEI000000001',
                    'object_entity_id': 'org:pub001',
                    'role_detail': 'INTERNAL SECRET',
                    'valid_from': date(2020, 1, 1),
                    'valid_through': None,
                    'is_current': True,
                    'assumed_open': False,
                    'asserted_by': 'internal:test',
                    'episode_count': 1,
                    'conflict': False,
                    'audience': 'internal_evidence_only',
                },
            ],
        )

    return paths


def _write_lookup_pack(pack_dir: Path, *, person_name: str = 'Decoy Pack Person') -> Path:
    """Create a minimal valid spicyentities-public-lookup-pack/1 directory."""
    pack_dir.mkdir(parents=True, exist_ok=True)
    entities = pa.Table.from_pylist(
        [
            {
                'entity_id': 'person:pack001',
                'entity_kind': 'person',
                'canonical_name': person_name,
                'kind_detail': 'legislator',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'person:pack001',
                'current_successor_entity_ids': None,
                'identifier_count': 1,
                'identifiers_tsv': 'bioguide\tP000001\t1',
            },
        ],
        schema=pa.schema([
            ('entity_id', pa.string()),
            ('entity_kind', pa.string()),
            ('canonical_name', pa.string()),
            ('kind_detail', pa.string()),
            ('status', pa.string()),
            ('resolution_status', pa.string()),
            ('current_entity_id', pa.string()),
            ('current_successor_entity_ids', pa.string()),
            ('identifier_count', pa.int64()),
            ('identifiers_tsv', pa.string()),
        ]),
    )
    identifiers = pa.Table.from_pylist(
        [
            {
                'entity_id': 'person:pack001',
                'entity_kind': 'person',
                'source_system': 'bioguide',
                'source_identifier': 'P000001',
                'is_primary': True,
            },
        ],
        schema=pa.schema([
            ('entity_id', pa.string()),
            ('entity_kind', pa.string()),
            ('source_system', pa.string()),
            ('source_identifier', pa.string()),
            ('is_primary', pa.bool_()),
        ]),
    )
    pq.write_table(entities, pack_dir / 'entities.parquet')
    pq.write_table(identifiers, pack_dir / 'identifiers.parquet')
    manifest = {
        'format': 'spicyentities-public-lookup-pack/1',
        'audience': 'publishable',
        'asOf': '2026-10-01',
        'sourceLockSha256': '0' * 64,
        'files': {
            'entities': {'path': 'entities.parquet'},
            'identifiers': {'path': 'identifiers.parquet'},
        },
    }
    (pack_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return pack_dir


def _build_v68_catalog(
    tmp_path: Path,
    *,
    include_identifier_audience: bool = True,
    include_projected_relationships: bool = False,
    use_relative_uris: bool = False,
    person_canonical_name: str = 'Jane Public',
    cat_name: str = 'spicyentities-cat',
) -> tuple[Path, str]:
    """Build a seed-v68-shaped DDK catalog with top-level versions & representations.

    Places a real, existing stale Parquet version *after* the selected version in
    ``versions`` so naive last-entry selection without release filtering would load
    stale data instead of the active release.
    """
    cat_dir = tmp_path / cat_name
    cat_dir.mkdir(parents=True, exist_ok=True)
    tables_dir = (cat_dir / 'tables') if use_relative_uris else (tmp_path / f'{cat_name}-data' / 'tables')
    stale_tables_dir = (cat_dir / 'stale-tables') if use_relative_uris else (tmp_path / f'{cat_name}-stale' / 'tables')
    table_paths = _write_catalog_tables(
        tables_dir,
        include_identifier_audience=include_identifier_audience,
        include_projected_relationships=include_projected_relationships,
        person_canonical_name=person_canonical_name,
    )
    stale_table_paths = _write_catalog_tables(
        stale_tables_dir,
        include_identifier_audience=include_identifier_audience,
        include_projected_relationships=include_projected_relationships,
        person_canonical_name='Stale Unselected Person',
    )

    datasets = []
    versions = []
    representations = []
    release_members = []
    for alias, path in sorted(table_paths.items()):
        slug = alias.split('/', 1)[-1]
        ds_id = f'urn:spicyentities:dataset:{slug}'
        ver_id = f'urn:spicyentities:version:{alias.replace("/", ":")}:v68'
        old_ver_id = f'urn:spicyentities:version:{alias.replace("/", ":")}:v67'
        stale_path = stale_table_paths[alias]
        loc = str(path.relative_to(cat_dir)) if use_relative_uris else path.resolve().as_uri()
        stale_loc = str(stale_path.relative_to(cat_dir)) if use_relative_uris else stale_path.resolve().as_uri()
        datasets.append({'alias': alias, 'id': ds_id, 'status': 'active'})
        # Put the selected v68 version BEFORE a real, valid, existing stale version
        # so release selection is genuinely discriminating against naive last-version order.
        versions.append({
            'dataset': alias,
            'id': ver_id,
            'retention': 'present',
            'reference': {
                'authority': 'urn:ddk:local-file',
                'scheme': 'urn:ddk:version:local-file-sha256',
                'value': {'location': loc},
            },
        })
        versions.append({
            'dataset': alias,
            'id': old_ver_id,
            'retention': 'present',
            'reference': {
                'authority': 'urn:ddk:local-file',
                'scheme': 'urn:ddk:version:local-file-sha256',
                'value': {'location': stale_loc},
            },
        })
        representations.append({
            'availability': 'available',
            'id': f'urn:spicyentities:representation:{alias.replace("/", ":")}:v68',
            'kind': 'file',
            'location': loc,
            'mediaType': 'application/vnd.apache.parquet',
            'version': ver_id,
        })
        representations.append({
            'availability': 'available',
            'id': f'urn:spicyentities:representation:{alias.replace("/", ":")}:v67',
            'kind': 'file',
            'location': stale_loc,
            'mediaType': 'application/vnd.apache.parquet',
            'version': old_ver_id,
        })
        release_members.append(ver_id)

    lock_bytes = json.dumps({'id': 'urn:ddk:lock:test', 'kind': 'lock', 'version': '0.2.0'}).encode('utf-8')
    (cat_dir / 'catalog.lock.json').write_bytes(lock_bytes)
    cat_doc = {
        'id': 'urn:spicyentities:catalog',
        'kind': 'catalog',
        'specVersion': '0.1',
        'version': '0.2.0',
        'currentSelection': {'authority': 'urn:spicyentities', 'purpose': 'illustrative'},
        'selections': [
            {
                'authority': 'urn:spicyentities',
                'purpose': 'illustrative',
                'observedAt': '2026-11-22T00:00:00Z',
                'release': 'urn:spicyentities:release:seed-v68:test',
            },
        ],
        'releases': [
            {
                'id': 'urn:spicyentities:release:seed-v68:test',
                'members': release_members,
            },
        ],
        'datasets': datasets,
        'versions': versions,
        'representations': representations,
    }
    (cat_dir / 'catalog.ddk.json').write_text(json.dumps(cat_doc), encoding='utf-8')
    return cat_dir, sha256(lock_bytes).hexdigest()


def _write_synthetic_publication(root: Path) -> dict[str, object]:
    """Build a verified offline publication.v1.json + projected_relationships + people + organizations + lookup-pack."""
    rel_dir = root / 'releases' / 'seed-v41-test'
    rel_dir.mkdir(parents=True, exist_ok=True)

    rel_rows = [
        {
            'relationship_key': 'ct_witness_appearance:appearance-1|testified_representing|federal_agencies:energy-department',
            'as_of': date(2026, 12, 1),
            'relationship_type': 'testified_representing',
            'subject_kind': 'person',
            'subject_system': 'ct_witness_appearance',
            'subject_identifier': 'appearance-1',
            'subject_entity_id': 'person:1111111111111111',
            'object_kind': 'organization',
            'object_system': 'federal_agencies',
            'object_identifier': 'energy-department',
            'object_entity_id': 'org:2222222222222222',
            'role_detail': 'Deputy Secretary',
            'valid_from': date(2024, 3, 10),
            'valid_through': date(2024, 3, 10),
            'is_current': False,
            'assumed_open': False,
            'asserted_by': 'congressional-tech:witness-appearances',
            'episode_count': 2,
            'conflict': False,
            'audience': 'publishable',
        },
        {
            'relationship_key': 'lda_lobbyist:999|former_official_of|federal_agencies:energy-department',
            'as_of': date(2026, 12, 1),
            'relationship_type': 'former_official_of',
            'subject_kind': 'person',
            'subject_system': 'lda_lobbyist',
            'subject_identifier': '999',
            'subject_entity_id': 'person:1111111111111111',
            'object_kind': 'organization',
            'object_system': 'federal_agencies',
            'object_identifier': 'energy-department',
            'object_entity_id': 'org:2222222222222222',
            'role_detail': 'Assistant Secretary for Electricity',
            'valid_from': date(2019, 1, 1),
            'valid_through': date(2023, 12, 31),
            'is_current': False,
            'assumed_open': False,
            'asserted_by': 'lda:covered-positions',
            'episode_count': 1,
            'conflict': False,
            'audience': 'publishable',
        },
        {
            'relationship_key': 'senate_nomination:119-pn-42|appointed_to|federal_agencies:defense-department',
            'as_of': date(2026, 12, 1),
            'relationship_type': 'appointed_to',
            'subject_kind': 'person',
            'subject_system': 'senate_nomination',
            'subject_identifier': '119-pn-42',
            'subject_entity_id': 'person:1111111111111111',
            'object_kind': 'organization',
            'object_system': 'federal_agencies',
            'object_identifier': 'defense-department',
            'object_entity_id': 'org:3333333333333333',
            'role_detail': 'Under Secretary for Acquisition',
            'valid_from': date(2025, 2, 1),
            'valid_through': None,
            'is_current': True,
            'assumed_open': False,
            'asserted_by': 'congress:nominations',
            'episode_count': 1,
            'conflict': False,
            'audience': 'publishable',
        },
        {
            'relationship_key': 'sam:SUB001|ultimate_parent|sam:PAR001',
            'as_of': date(2026, 12, 1),
            'relationship_type': 'ultimate_parent',
            'subject_kind': 'organization',
            'subject_system': 'sam',
            'subject_identifier': 'SUB001',
            'subject_entity_id': 'org:4444444444444444',
            'object_kind': 'organization',
            'object_system': 'sam',
            'object_identifier': 'PAR001',
            'object_entity_id': 'org:2222222222222222',
            'role_detail': None,
            'valid_from': date(2022, 1, 1),
            'valid_through': None,
            'is_current': True,
            'assumed_open': True,
            'asserted_by': 'usaspending:prime-transaction-parent',
            'episode_count': 1,
            'conflict': False,
            'audience': 'publishable',
        },
        {
            # Internal-only edge MUST NEVER be returned even if present in parquet
            'relationship_key': 'internal:hidden|former_official_of|federal_agencies:energy-department',
            'as_of': date(2026, 12, 1),
            'relationship_type': 'former_official_of',
            'subject_kind': 'person',
            'subject_system': 'internal',
            'subject_identifier': 'hidden',
            'subject_entity_id': 'person:1111111111111111',
            'object_kind': 'organization',
            'object_system': 'federal_agencies',
            'object_identifier': 'energy-department',
            'object_entity_id': 'org:2222222222222222',
            'role_detail': 'INTERNAL SECRET',
            'valid_from': date(2020, 1, 1),
            'valid_through': None,
            'is_current': True,
            'assumed_open': False,
            'asserted_by': 'internal:test',
            'episode_count': 1,
            'conflict': False,
            'audience': 'internal_evidence_only',
        },
    ]
    rel_path = rel_dir / 'projected_relationships.parquet'
    pq.write_table(pa.Table.from_pylist(rel_rows), rel_path)
    rel_bytes = rel_path.read_bytes()
    rel_sha = sha256(rel_bytes).hexdigest()

    people_rows = [
        {'person_id': 'person:1111111111111111', 'canonical_name': 'Morgan Reed', 'primary_role': 'hearing_witness', 'status': 'active', 'audience': 'publishable'},
    ]
    org_rows = [
        {'org_id': 'org:2222222222222222', 'canonical_name': 'Energy Department', 'org_kind': 'federal_agency', 'status': 'active', 'audience': 'publishable'},
        {'org_id': 'org:3333333333333333', 'canonical_name': 'Defense Department', 'org_kind': 'federal_agency', 'status': 'active', 'audience': 'publishable'},
        {'org_id': 'org:4444444444444444', 'canonical_name': 'Grid Modernization Lab', 'org_kind': 'sam_registrant', 'status': 'active', 'audience': 'publishable'},
    ]
    pq.write_table(pa.Table.from_pylist(people_rows), rel_dir / 'people.parquet')
    pq.write_table(pa.Table.from_pylist(org_rows), rel_dir / 'organizations.parquet')

    manifest = {
        'schemaVersion': 'spicyentities.publication.v1',
        'releaseId': 'urn:spicyentities:release:seed-v41:test',
        'publishedAt': '2026-12-09T14:00:00Z',
        'lockSha256': 'a' * 64,
        'privacyAudit': {'passed': True, 'publishableRelationships': 4},
        'tables': {
            'projected_relationships': {
                'audience': 'publishable',
                'path': 'releases/seed-v41-test/projected_relationships.parquet',
                'bytes': len(rel_bytes),
                'rows': len(rel_rows),
                'sha256': rel_sha,
            },
            'people': {
                'audience': 'publishable',
                'path': 'releases/seed-v41-test/people.parquet',
            },
            'organizations': {
                'audience': 'publishable',
                'path': 'releases/seed-v41-test/organizations.parquet',
            },
        },
    }
    (root / 'publication.v1.json').write_text(json.dumps(manifest), encoding='utf-8')

    # Also build a matching lookup pack for system+identifier resolution (including wikidata_org!)
    pack_dir = root / 'lookup-pack'
    pack_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.Table.from_pylist([
            {
                'entity_id': 'person:1111111111111111',
                'entity_kind': 'person',
                'canonical_name': 'Morgan Reed',
                'kind_detail': 'hearing_witness',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'person:1111111111111111',
                'current_successor_entity_ids': '',
                'identifier_count': 1,
                'identifiers_tsv': 'ct_witness_appearance\tappearance-1\t1',
            },
            {
                'entity_id': 'org:2222222222222222',
                'entity_kind': 'organization',
                'canonical_name': 'Energy Department',
                'kind_detail': 'federal_agency',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'org:2222222222222222',
                'current_successor_entity_ids': '',
                'identifier_count': 2,
                'identifiers_tsv': 'federal_agencies\tenergy-department\t1\nwikidata_org\tQ999001\t0',
            },
            {
                'entity_id': 'org:3333333333333333',
                'entity_kind': 'organization',
                'canonical_name': 'Defense Department',
                'kind_detail': 'federal_agency',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'org:3333333333333333',
                'current_successor_entity_ids': '',
                'identifier_count': 1,
                'identifiers_tsv': 'federal_agencies\tdefense-department\t1',
            },
            {
                'entity_id': 'org:4444444444444444',
                'entity_kind': 'organization',
                'canonical_name': 'Grid Modernization Lab',
                'kind_detail': 'sam_registrant',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'org:4444444444444444',
                'current_successor_entity_ids': '',
                'identifier_count': 1,
                'identifiers_tsv': 'sam\tSUB001\t1',
            },
        ]),
        pack_dir / 'entities.parquet',
    )
    pq.write_table(
        pa.Table.from_pylist([
            {'source_system': 'ct_witness_appearance', 'source_identifier': 'appearance-1', 'entity_kind': 'person', 'entity_id': 'person:1111111111111111', 'is_primary': True},
            {'source_system': 'federal_agencies', 'source_identifier': 'energy-department', 'entity_kind': 'organization', 'entity_id': 'org:2222222222222222', 'is_primary': True},
            {'source_system': 'wikidata_org', 'source_identifier': 'Q999001', 'entity_kind': 'organization', 'entity_id': 'org:2222222222222222', 'is_primary': False},
        ]),
        pack_dir / 'identifiers.parquet',
    )
    (pack_dir / 'manifest.json').write_text(
        json.dumps({
            'format': 'spicyentities-public-lookup-pack/1',
            'audience': 'publishable',
            'asOf': '2026-12-09',
            'sourceLockSha256': 'a' * 64,
            'files': {
                'entities': {'path': 'entities.parquet'},
                'identifiers': {'path': 'identifiers.parquet'},
            },
        }),
        encoding='utf-8',
    )

    return {'pub_dir': root, 'pack_dir': pack_dir, 'rel_path': rel_path, 'rel_sha': rel_sha, 'rel_bytes': rel_bytes, 'manifest': manifest}


def test_scheme_normalization_and_external_urls():
    assert normalize_scheme('UEI') == 'sam'
    assert normalize_scheme('sec-cik') == 'sec'
    assert normalize_scheme('witness_key') == 'ct_witness_appearance'
    assert external_url('bioguide', 'S000148') == 'https://bioguide.congress.gov/search/bio/S000148'
    assert external_url('ror', '042nb2s44') == 'https://ror.org/042nb2s44'
    assert external_url('ipeds_unitid', '131496') == 'https://nces.ed.gov/collegenavigator/?id=131496'


def test_spicygov_pack_links_use_profile_keys_once(tmp_path):
    pack = _write_lookup_pack(tmp_path / 'pack')
    result = resolve_spicy_entity(system='bioguide', identifier='P000001', pack_dir=pack)
    links = result['entities'][0]['cross_stack_links']
    assert links['spicygov'] == [{
        'table': 'members', 'column': 'bioguide_id', 'value': 'P000001',
        'url': 'https://spicygov.ai/#/entity/member-of-congress/P000001',
    }]
    assert links['congressional_tech'] == [{'path': '/archive/members/P000001', 'bioguide_id': 'P000001'}]


def test_spicygov_normalizes_keys_and_omits_malformed_identifiers():
    links = _build_cross_links([
        {'source_system': system, 'source_identifier': value}
        for system, value in [
            ('sec-cik', '1234'), ('sec', '0000001234'), ('ein', '12-3456789'),
            ('committee_id', 'C00000001'), ('agency_code', 'EPA'), ('fr_agency', '145'),
            ('sec', '0'), ('ein', '00-0000000'), ('sam', 'bad/key'), ('agency_code', 'EPA?x'),
            ('bioguide', 'P000001#other'), ('bioguide', ''), ('lda_client', 'unresolved'),
        ]
    ])
    assert [link['url'] for link in links['spicygov']] == [
        'https://spicygov.ai/#/entity/corporate-family/0000001234',
        'https://spicygov.ai/#/entity/corporate-family/123456789',
        'https://spicygov.ai/#/entity/pac-committee/C00000001',
        'https://spicygov.ai/#/entity/federal-agency/EPA',
        'https://spicygov.ai/#/entity/federal-agency/urn%3Aref%3Afederal-register-agency%3A145',
    ]
    assert links['congressional_tech'] == []


def test_spicygov_routes_by_resolved_kind_and_uses_only_public_directory_ids():
    def urls(system, value, entity_id, kind):
        links = _build_cross_links([{'source_system': system, 'source_identifier': value}],
                                   entity_id=entity_id, kind_detail=kind)
        return [link['url'] for link in links['spicygov']]

    assert urls('uei', 'AB12CD34EF56', 'org:example', 'healthcare_organization') == [
        'https://spicygov.ai/#/entity/hospital-research/AB12CD34EF56']
    assert urls('ein', '12-3456789', 'org:example', 'irs_exempt_organization') == [
        'https://spicygov.ai/#/entity/nonprofit-527/123456789']
    assert urls('sam', 'AB12CD34EF56', 'gov_unit:example', 'federal_agency_unit') == [
        'https://spicygov.ai/#/entities/gov_unit%3Aexample']
    assert urls('lda_lobbyist', '123', 'person:example', 'lobbyist') == [
        'https://spicygov.ai/#/entity/lobbyist-witness/person%3Aexample']
    assert urls('fec_candidate', 'H0XX00001', 'person:example', None) == [
        'https://spicygov.ai/#/entities/person%3Aexample']
    assert urls('lda_registrant', '123', 'org:bad/id', None) == []
    assert urls('lda_client', '123', None, None) == []


def test_relationships_offline_local_publication_and_publishable_gate(tmp_path):
    clear_spicyentities_cache()
    fx = _write_synthetic_publication(tmp_path / 'pub')

    # 1. Witness outgoing relationships with resolved canonical org names (internal_evidence_only dropped!)
    res = get_spicy_entity_relationships(
        system='witness_key',
        identifier='appearance-1',
        pack_dir=fx['pack_dir'],
        publication_dir=fx['pub_dir'],
    )
    assert res['status'] == 'ok' and res['available'] is True
    assert res['entity_ids'] == ['person:1111111111111111']
    assert res['summary']['total'] == 3
    assert res['summary']['outgoing_count'] == 3
    assert res['summary']['incoming_count'] == 0
    assert res['summary']['by_relationship_type'] == {
        'appointed_to': 1,
        'former_official_of': 1,
        'testified_representing': 1,
    }
    assert all(r['role_detail'] != 'INTERNAL SECRET' for r in res['relationships'])
    by_type = {r['relationship_type']: r for r in res['relationships']}
    assert by_type['testified_representing']['counterparty_entity_id'] == 'org:2222222222222222'
    assert by_type['testified_representing']['counterparty_name'] == 'Energy Department'
    assert by_type['appointed_to']['counterparty_name'] == 'Defense Department'
    assert by_type['appointed_to']['is_current'] is True

    # 2. Organization incoming relationships (witnesses + former officials + subsidiaries)
    org_res = get_spicy_entity_relationships(
        entity_id='org:2222222222222222',
        direction='incoming',
        pack_dir=fx['pack_dir'],
        publication_dir=fx['pub_dir'],
    )
    assert org_res['status'] == 'ok'
    assert org_res['summary']['total'] == 3
    assert org_res['summary']['incoming_count'] == 3
    assert {r['relationship_type'] for r in org_res['relationships']} == {
        'testified_representing',
        'former_official_of',
        'ultimate_parent',
    }
    witness_edge = next(r for r in org_res['relationships'] if r['relationship_type'] == 'testified_representing')
    assert witness_edge['counterparty_name'] == 'Morgan Reed'
    assert witness_edge['subject_identifier'] == 'appearance-1'
    sub_edge = next(r for r in org_res['relationships'] if r['relationship_type'] == 'ultimate_parent')
    assert sub_edge['counterparty_name'] == 'Grid Modernization Lab'

    # 3. Filter by relationship_type & current_only
    cur = get_spicy_entity_relationships(
        entity_id='person:1111111111111111',
        current_only=True,
        publication_dir=fx['pub_dir'],
    )
    assert [r['relationship_type'] for r in cur['relationships']] == ['appointed_to']

    # 4. wikidata -> wikidata_org resolution for organizations + include_relationships=True
    org_resolved = resolve_spicy_entity(
        system='wikidata',
        identifier='Q999001',
        entity_kind='organization',
        include_relationships=True,
        pack_dir=fx['pack_dir'],
        publication_dir=fx['pub_dir'],
    )
    assert org_resolved['resolved'] is True
    assert org_resolved['entities'][0]['entity_id'] == 'org:2222222222222222'
    assert org_resolved['entities'][0]['relationships']['summary']['total'] == 3


def test_relationships_remote_http_sha256_redirect_and_cache_hardening(tmp_path):
    clear_spicyentities_cache()
    fx = _write_synthetic_publication(tmp_path / 'pub')
    rel_bytes: bytes = fx['rel_bytes']  # type: ignore[assignment]
    good_manifest = dict(fx['manifest'])  # type: ignore[arg-type]

    state = {'mode': 'good', 'manifest_hits': 0, 'parquet_hits': 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            if self.path == '/spicyentities/publication.v1.json':
                state['manifest_hits'] += 1
                if state['mode'] == '503':
                    self.send_response(503)
                    self.end_headers()
                    return
                if state['mode'] == 'bad_redirect':
                    self.send_response(302)
                    self.send_header('Location', 'https://evil.example.test/publication.v1.json')
                    self.end_headers()
                    return
                payload = dict(good_manifest)
                if state['mode'] == 'bad_privacy':
                    payload['privacyAudit'] = {'passed': False}
                elif state['mode'] == 'bad_sha':
                    payload = json.loads(json.dumps(good_manifest))
                    payload['tables']['projected_relationships']['sha256'] = '0' * 64
                elif state['mode'] == 'bad_audience':
                    payload = json.loads(json.dumps(good_manifest))
                    payload['tables']['projected_relationships']['audience'] = 'internal_evidence_only'
                elif state['mode'] == 'traversal':
                    payload = json.loads(json.dumps(good_manifest))
                    payload['tables']['projected_relationships']['path'] = '../../etc/passwd'
                body = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == '/spicyentities/releases/seed-v41-test/projected_relationships.parquet':
                state['parquet_hits'] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(rel_bytes)
                return
            self.send_response(404)
            self.end_headers()

    httpd = HTTPServer(('127.0.0.1', 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        pub_url = f'http://127.0.0.1:{port}/spicyentities/publication.v1.json'
        cache_dir = tmp_path / 'cache'

        # 1. Valid fetch succeeds, verifies SHA-256, caches on disk
        ok = get_spicy_entity_relationships(
            entity_id='person:1111111111111111',
            publication_manifest_url=pub_url,
            pack_dir=fx['pack_dir'],
            cache_dir=cache_dir,
        )
        assert ok['status'] == 'ok' and ok['available'] is True
        assert ok['summary']['total'] == 3
        assert ok['relationships'][0]['counterparty_name'] == 'Energy Department'
        assert state['parquet_hits'] == 1

        # 2. Transient 503 after memory cache clear falls back cleanly to SHA-verified stale cache
        clear_spicyentities_cache()
        state['mode'] = '503'
        stale = get_spicy_entity_relationships(
            entity_id='person:1111111111111111',
            publication_manifest_url=pub_url,
            pack_dir=fx['pack_dir'],
            cache_dir=cache_dir,
        )
        assert stale['status'] == 'ok' and stale['stale_cache'] is True
        assert stale['summary']['total'] == 3

        # 3. Security/integrity failures NEVER fall back to stale cache — fail closed!
        for bad_mode in ('bad_redirect', 'bad_privacy', 'bad_sha', 'bad_audience', 'traversal'):
            clear_spicyentities_cache()
            state['mode'] = bad_mode
            failed = get_spicy_entity_relationships(
                entity_id='person:1111111111111111',
                publication_manifest_url=pub_url,
                pack_dir=fx['pack_dir'],
                cache_dir=cache_dir,
            )
            assert failed['status'] == 'unavailable' and failed['available'] is False, bad_mode
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_get_entity_relationships_mcp_tool_offline_end_to_end(selection, tmp_path, monkeypatch):
    clear_spicyentities_cache()
    fx = _write_synthetic_publication(tmp_path / 'pub')
    monkeypatch.setenv('SPICYENTITIES_PUBLICATION_DIR', str(fx['pub_dir']))
    monkeypatch.setenv('SPICYENTITIES_PACK_DIR', str(fx['pack_dir']))

    server = create_server(selection)

    async def run():
        async with Client(server) as client:
            # 1. Direct SpicyEntities person ID
            by_person = (await client.call_tool('get_entity_relationships', {
                'query': {'entity_id': 'person:1111111111111111'}
            })).data
            assert by_person['status'] == 'ok' and by_person['summary']['total'] == 3

            # 2. CT witness_key resolved automatically via archive:witnesses -> ct_witness_appearance
            by_ct_wk = (await client.call_tool('get_entity_relationships', {
                'query': {'entity_id': 'appearance-1', 'relationship_type': 'testified_representing'}
            })).data
            assert by_ct_wk['status'] == 'ok'
            assert by_ct_wk['archive_resolution']['source'] == 'archive:witnesses'
            assert len(by_ct_wk['relationships']) == 1
            assert by_ct_wk['relationships'][0]['counterparty_name'] == 'Energy Department'

            # 3. CT org_id resolved automatically via archive:organizations external wikidata -> wikidata_org
            by_ct_org = (await client.call_tool('get_entity_relationships', {
                'query': {'entity_id': 'e5b88f10d3d5a5ea', 'direction': 'incoming'}
            })).data
            assert by_ct_org['status'] == 'ok'
            assert by_ct_org['archive_resolution']['source'] == 'archive:organizations'
            assert by_ct_org['summary']['incoming_count'] == 3

            # 4. resolve_entity with include_relationships=True
            resolved = (await client.call_tool('resolve_entity', {
                'query': {'system': 'witness_key', 'identifier': 'appearance-1', 'include_relationships': True}
            })).data
            assert resolved['resolved'] is True
            assert resolved['entities'][0]['relationships']['summary']['total'] == 3

    asyncio.run(run())


def test_local_catalog_top_level_versions_offline(tmp_path, monkeypatch):
    """seed-v68 top-level versions/representations resolve offline with zero HTTPS fallback."""
    _block_network(monkeypatch)
    monkeypatch.delenv('SPICYENTITIES_PACK_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_URL', raising=False)
    monkeypatch.delenv('SPICYENTITIES_LOCK_SHA256', raising=False)

    # Place a valid decoy lookup pack in a fake Path.home() to prove SPICYENTITIES_CATALOG_DIR
    # is not shadowed by the default home-directory pack even on clean CI machines.
    fake_home = tmp_path / 'fake_home'
    _write_lookup_pack(fake_home / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack', person_name='Decoy Pack Person')
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    cat_dir, expected_digest = _build_v68_catalog(tmp_path, include_projected_relationships=True)
    monkeypatch.setenv('SPICYENTITIES_CATALOG_DIR', str(cat_dir))

    discovered = _discover_local_catalog()
    assert discovered is not None
    root, digest, table_paths, as_of = discovered
    assert root == cat_dir.resolve()
    assert digest == expected_digest
    assert as_of == '2026-11-22'
    assert {
        'answers/entity-resolution',
        'answers/projected-relationships',
        'linked/entity-identifiers',
        'linked/people',
        'linked/organizations',
        'answers/witness-appearance-decisions',
    } <= set(table_paths)

    # Resolve via SPICYENTITIES_CATALOG_DIR (must beat both the home decoy pack AND trailing stale v67 version)
    via_env = resolve_spicy_entity(system='bioguide', identifier='P000001', include_relationships=True)
    assert via_env['status'] == 'ok'
    assert via_env['resolved'] is True
    assert via_env['source'] == 'spicyentities-catalog'
    assert via_env['as_of'] == '2026-11-22'
    assert via_env['source_lock_sha256'] == expected_digest
    assert via_env['entities'][0]['entity_id'] == 'person:pub001'
    assert via_env['entities'][0]['canonical_name'] == 'Jane Public'
    assert via_env['entities'][0]['relationships']['summary']['total'] == 1
    assert via_env['entities'][0]['relationships']['items'][0]['counterparty_name'] == 'Civic Data Office'

    # Resolve via explicit catalog_dir (also test org + wikidata->wikidata_org + witness + name search + relationships)
    via_arg = resolve_spicy_entity(system='uei', identifier='UEI000000001', catalog_dir=cat_dir)
    assert via_arg['status'] == 'ok' and via_arg['resolved'] is True
    assert via_arg['source'] == 'spicyentities-catalog'
    assert via_arg['entities'][0]['entity_id'] == 'org:pub001'
    assert via_arg['entities'][0]['canonical_name'] == 'Civic Data Office'

    for wd_kwargs in (
        {'system': 'wikidata', 'identifier': 'Q777001', 'entity_kind': 'organization'},
        {'system': 'wikidata', 'identifier': 'Q777001'},
    ):
        wd_res = resolve_spicy_entity(catalog_dir=cat_dir, **wd_kwargs)
        assert wd_res['status'] == 'ok' and wd_res['resolved'] is True
        assert wd_res['source'] == 'spicyentities-catalog'
        assert wd_res['entities'][0]['entity_id'] == 'org:pub001'
        assert wd_res['entities'][0]['canonical_name'] == 'Civic Data Office'

    witness = resolve_spicy_entity(system='witness_key', identifier='aaaa1111bbbb2222', catalog_dir=cat_dir)
    assert witness['status'] == 'ok' and witness['resolved'] is True
    assert witness['witness_decisions'][0]['decision'] == 'accepted'
    assert witness['entities'][0]['entity_id'] == 'person:pub001'

    name_res = resolve_spicy_entity(system='name', identifier='Jane Public', catalog_dir=cat_dir)
    assert name_res['status'] == 'ok' and name_res['resolved'] is True
    assert [r['entity_id'] for r in name_res['results']] == ['person:pub001']

    # Direct relationships query via local catalog filters internal_evidence_only edges and resolves names
    rel_res = get_spicy_entity_relationships(system='witness_key', identifier='aaaa1111bbbb2222', catalog_dir=cat_dir)
    assert rel_res['status'] == 'ok' and rel_res['available'] is True
    assert rel_res['source'] == 'spicyentities-catalog'
    assert rel_res['as_of'] == '2026-11-22'
    assert rel_res['summary']['total'] == 1
    assert rel_res['relationships'][0]['counterparty_name'] == 'Civic Data Office'
    assert all(r['role_detail'] != 'INTERNAL SECRET' for r in rel_res['relationships'])


def test_local_catalog_filters_internal_and_null_audience_identifiers(tmp_path, monkeypatch):
    """internal_evidence_only and NULL-audience identifiers on a publishable person never resolve or leak."""
    _block_network(monkeypatch)
    monkeypatch.delenv('SPICYENTITIES_PACK_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_URL', raising=False)
    monkeypatch.delenv('SPICYENTITIES_LOCK_SHA256', raising=False)

    cat_dir, _ = _build_v68_catalog(tmp_path, include_identifier_audience=True, include_projected_relationships=True)

    # 1. Lookup by held FEC candidate ID on publishable person must NOT resolve
    held_fec = resolve_spicy_entity(system='fec_candidate', identifier='H0XX99999', catalog_dir=cat_dir)
    assert held_fec['status'] == 'ok'
    assert held_fec['source'] == 'spicyentities-catalog'
    assert held_fec['resolved'] is False
    assert held_fec['entities'] == []

    # 2. Lookup by held witness_key on publishable person must NOT resolve (entity OR relationships)
    held_wit = resolve_spicy_entity(system='witness_key', identifier='deadbeef00001111', catalog_dir=cat_dir)
    assert held_wit['status'] == 'ok'
    assert held_wit['resolved'] is False
    assert held_wit['entities'] == []
    assert 'witness_decisions' not in held_wit

    held_wit_rel = get_spicy_entity_relationships(system='witness_key', identifier='deadbeef00001111', catalog_dir=cat_dir)
    assert held_wit_rel['status'] == 'ok' and held_wit_rel['available'] is True
    assert held_wit_rel['entity_ids'] == []
    assert held_wit_rel['relationships'] == []

    # 3. Lookup by NULL-audience SEC CIK or held wikidata_org ID must NOT resolve
    null_aud = resolve_spicy_entity(system='sec', identifier='0000999999', catalog_dir=cat_dir)
    assert null_aud['status'] == 'ok'
    assert null_aud['resolved'] is False
    assert null_aud['entities'] == []

    held_wd = resolve_spicy_entity(system='wikidata', identifier='Q777999', entity_kind='organization', catalog_dir=cat_dir)
    assert held_wd['status'] == 'ok'
    assert held_wd['source'] == 'spicyentities-catalog'
    assert held_wd['resolved'] is False
    assert held_wd['entities'] == []

    org_res = resolve_spicy_entity(system='entity_id', identifier='org:pub001', catalog_dir=cat_dir)
    assert org_res['status'] == 'ok' and org_res['resolved'] is True
    org_id_pairs = {(item['source_system'], item['source_identifier']) for item in org_res['entities'][0]['identifiers']}
    assert ('wikidata_org', 'Q777001') in org_id_pairs
    assert ('wikidata_org', 'Q777999') not in org_id_pairs

    # 4. Lookup by publishable bioguide or entity_id must omit held and NULL-audience identifiers & cross-links
    for query in (
        {'system': 'bioguide', 'identifier': 'P000001'},
        {'system': 'entity_id', 'identifier': 'person:pub001'},
    ):
        res = resolve_spicy_entity(catalog_dir=cat_dir, **query)
        assert res['status'] == 'ok' and res['resolved'] is True
        ent = res['entities'][0]
        id_pairs = {(item['source_system'], item['source_identifier']) for item in ent['identifiers']}
        assert ('bioguide', 'P000001') in id_pairs
        assert ('ct_witness_appearance', 'aaaa1111bbbb2222') in id_pairs
        assert ('fec_candidate', 'H0XX99999') not in id_pairs
        assert ('ct_witness_appearance', 'deadbeef00001111') not in id_pairs
        assert ('sec', '0000999999') not in id_pairs
        sg_links = ent['cross_stack_links']['spicygov']
        assert [link['url'] for link in sg_links] == ['https://spicygov.ai/#/entity/member-of-congress/P000001']
        assert all(link['value'] not in ('H0XX99999', '0000999999') for link in sg_links)
        assert all(link['table'] not in ('fec_candidate_history', 'sec_companies', 'sec_filings') for link in sg_links)


def test_local_catalog_release_selection_utc_ordering_and_explicit_pin():
    """UTC observedAt sorting handles Z vs fractional-Z vs offsets; currentSelection release pin is exclusive."""
    # 1. Fractional seconds (.500Z) beat whole-second Z (would fail lexicographic sort since '.' < 'Z')
    doc_frac = {
        'currentSelection': {'authority': 'urn:spicyentities', 'purpose': 'illustrative'},
        'selections': [
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-22T10:00:00.500Z', 'release': 'rel:frac'},
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-22T10:00:00Z', 'release': 'rel:whole'},
        ],
        'releases': [
            {'id': 'rel:whole', 'members': ['ver:whole']},
            {'id': 'rel:frac', 'members': ['ver:frac']},
        ],
    }
    assert _extract_selected_release(doc_frac) == ({'ver:frac'}, '2026-11-22')

    # 2. Timezone offset (-05:00 -> 11:00Z) beats earlier UTC instant (10:00.500Z) despite smaller wall hour
    doc_tz = {
        'currentSelection': {'authority': 'urn:spicyentities', 'purpose': 'illustrative'},
        'selections': [
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-22T06:00:00-05:00', 'release': 'rel:offset'},
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-22T10:00:00.500Z', 'release': 'rel:frac'},
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': 'not-a-timestamp', 'release': 'rel:bad'},
        ],
        'releases': [
            {'id': 'rel:offset', 'members': ['ver:offset']},
            {'id': 'rel:frac', 'members': ['ver:frac']},
            {'id': 'rel:bad', 'members': ['ver:bad']},
        ],
    }
    assert _extract_selected_release(doc_tz) == ({'ver:offset'}, '2026-11-22')

    # 3. Explicit currentSelection.release is exclusive (never unioned with newer matched selections)
    doc_pin = {
        'currentSelection': {
            'authority': 'urn:spicyentities',
            'purpose': 'illustrative',
            'release': 'rel:pinned',
        },
        'selections': [
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-20T00:00:00Z', 'release': 'rel:pinned'},
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-25T00:00:00Z', 'release': 'rel:newer'},
        ],
        'releases': [
            {'id': 'rel:pinned', 'members': ['ver:pinned']},
            {'id': 'rel:newer', 'members': ['ver:newer']},
        ],
    }
    assert _extract_selected_release(doc_pin) == ({'ver:pinned'}, '2026-11-20')

    # 4. Unmatched explicit currentSelection does NOT fall back to unrelated selections or sole release
    doc_unmatched = {
        'currentSelection': {'authority': 'urn:other', 'purpose': 'prod'},
        'selections': [
            {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'observedAt': '2026-11-22T00:00:00Z', 'release': 'rel:only'},
        ],
        'releases': [
            {'id': 'rel:only', 'members': ['ver:only']},
        ],
    }
    assert _extract_selected_release(doc_unmatched) == (set(), None)


def test_local_catalog_retention_availability_and_parquet_filtering(tmp_path):
    """Non-present retention, non-available reps, and non-Parquet reps are rejected; .parquet ref fallback works."""
    root = (tmp_path / 'cat').resolve()
    root.mkdir()
    pq_file = (root / 'tables' / 'people.parquet').resolve()
    pq_file.parent.mkdir()
    pq_file.write_bytes(b'PAR1')
    json_file = (root / 'tables' / 'people.json').resolve()
    json_file.write_text('{}', encoding='utf-8')

    # 1. retention='missing' and retention='unknown' must be rejected even with a valid parquet rep
    reps = {
        'ver:1': [{
            'version': 'ver:1',
            'availability': 'available',
            'mediaType': 'application/vnd.apache.parquet',
            'location': pq_file.as_uri(),
        }],
    }
    assert _resolve_version_file(root, {'id': 'ver:1', 'retention': 'missing'}, reps) is None
    assert _resolve_version_file(root, {'id': 'ver:1', 'retention': 'unknown'}, reps) is None
    assert _resolve_version_file(root, {'id': 'ver:1', 'retention': 'present'}, reps) == pq_file

    # 2. availability='unknown' / 'unavailable' representation is skipped (no fallback if no reference)
    reps_unknown = {
        'ver:2': [{
            'version': 'ver:2',
            'availability': 'unknown',
            'mediaType': 'application/vnd.apache.parquet',
            'location': pq_file.as_uri(),
        }],
    }
    assert _resolve_version_file(root, {'id': 'ver:2', 'retention': 'present'}, reps_unknown) is None

    # 3. Non-Parquet rep (.json) is NOT returned to DuckDB; falls back to .parquet reference
    reps_json_only = {
        'ver:3': [{
            'version': 'ver:3',
            'availability': 'available',
            'mediaType': 'application/json',
            'location': json_file.as_uri(),
        }],
    }
    ver_with_ref = {
        'id': 'ver:3',
        'retention': 'present',
        'reference': {'value': {'location': pq_file.as_uri()}},
    }
    assert _resolve_version_file(root, ver_with_ref, reps_json_only) == pq_file
    # Without a .parquet reference, non-Parquet rep alone returns None
    assert _resolve_version_file(root, {'id': 'ver:3', 'retention': 'present'}, reps_json_only) is None


def test_local_catalog_does_not_fallback_on_torn_release_or_failed_top_versions(tmp_path, monkeypatch):
    """Failed selected release members never mix unselected versions, and failed top_cands never fall back to legacy ds['versions']."""
    _block_network(monkeypatch)

    # 1. Torn release: selected v68 version of linked/people is missing on disk, while unselected v67 exists
    cat_dir_torn, _ = _build_v68_catalog(tmp_path / 'torn')
    doc_path = cat_dir_torn / 'catalog.ddk.json'
    cat_doc = json.loads(doc_path.read_text(encoding='utf-8'))
    for ver in cat_doc['versions']:
        if ver['id'] == 'urn:spicyentities:version:linked:people:v68':
            ver['retention'] = 'missing'
    doc_path.write_text(json.dumps(cat_doc), encoding='utf-8')
    assert _discover_local_catalog(cat_dir_torn) is None

    # 2. Failed top-level version must NOT silently fall back to stale legacy ds['versions']
    cat_dir_legacy, _ = _build_v68_catalog(tmp_path / 'no-legacy-fallback', use_relative_uris=True)
    doc_path2 = cat_dir_legacy / 'catalog.ddk.json'
    cat_doc2 = json.loads(doc_path2.read_text(encoding='utf-8'))
    for ver in cat_doc2['versions']:
        if ver['dataset'] == 'linked/people':
            ver['retention'] = 'missing'
    for ds in cat_doc2['datasets']:
        if ds['alias'] == 'linked/people':
            ds['versions'] = [{'representations': [{'uri': 'tables/linked/people.parquet'}]}]
    doc_path2.write_text(json.dumps(cat_doc2), encoding='utf-8')
    assert _discover_local_catalog(cat_dir_legacy) is None

    # 3. Unmatched currentSelection or dangling currentSelection.release fails closed (never falls back to trailing versions)
    cat_dir_unmatched, _ = _build_v68_catalog(tmp_path / 'unmatched-selection')
    doc_path3 = cat_dir_unmatched / 'catalog.ddk.json'
    cat_doc3 = json.loads(doc_path3.read_text(encoding='utf-8'))
    cat_doc3['currentSelection'] = {'authority': 'urn:other', 'purpose': 'prod'}
    doc_path3.write_text(json.dumps(cat_doc3), encoding='utf-8')
    assert _discover_local_catalog(cat_dir_unmatched) is None

    cat_doc3['currentSelection'] = {'authority': 'urn:spicyentities', 'purpose': 'illustrative', 'release': 'urn:spicyentities:release:missing'}
    doc_path3.write_text(json.dumps(cat_doc3), encoding='utf-8')
    assert _discover_local_catalog(cat_dir_unmatched) is None

    # 4. Selected release member missing from versions[] must NOT fall back to unselected v67 version
    cat_dir_missing_ver, _ = _build_v68_catalog(tmp_path / 'missing-required-ver')
    doc_path4 = cat_dir_missing_ver / 'catalog.ddk.json'
    cat_doc4 = json.loads(doc_path4.read_text(encoding='utf-8'))
    cat_doc4['versions'] = [v for v in cat_doc4['versions'] if v['id'] != 'urn:spicyentities:version:linked:people:v68']
    doc_path4.write_text(json.dumps(cat_doc4), encoding='utf-8')
    assert _discover_local_catalog(cat_dir_missing_ver) is None

    # 5. Optional dataset omitted from rel['members'] is excluded from table_paths instead of loading trailing v67
    cat_dir_opt, _ = _build_v68_catalog(tmp_path / 'omitted-optional', include_projected_relationships=True)
    doc_path5 = cat_dir_opt / 'catalog.ddk.json'
    cat_doc5 = json.loads(doc_path5.read_text(encoding='utf-8'))
    rel_ver_id = 'urn:spicyentities:version:answers:projected-relationships:v68'
    cat_doc5['releases'][0]['members'] = [m for m in cat_doc5['releases'][0]['members'] if m != rel_ver_id]
    doc_path5.write_text(json.dumps(cat_doc5), encoding='utf-8')
    discovered_opt = _discover_local_catalog(cat_dir_opt)
    assert discovered_opt is not None
    _, _, opt_paths, _ = discovered_opt
    assert 'answers/projected-relationships' not in opt_paths
    assert {'answers/entity-resolution', 'linked/entity-identifiers', 'linked/people', 'linked/organizations'} <= set(opt_paths)

    # 6. Null datasets field fails closed cleanly without raising TypeError
    cat_doc5['datasets'] = None
    doc_path5.write_text(json.dumps(cat_doc5), encoding='utf-8')
    assert _discover_local_catalog(cat_dir_opt) is None


def test_local_catalog_legacy_nested_versions_and_pre_v68_identifiers(tmp_path, monkeypatch):
    """Legacy ds['versions'] shape and pre-v68 entity-identifiers without audience remain supported."""
    _block_network(monkeypatch)
    monkeypatch.delenv('SPICYENTITIES_PACK_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_LOCK_SHA256', raising=False)

    cat_dir = tmp_path / 'legacy-cat'
    table_paths = _write_catalog_tables(
        cat_dir / 'tables',
        include_identifier_audience=False,
        include_witness_decisions=False,
    )
    lock_bytes = json.dumps({'legacy': True}).encode('utf-8')
    (cat_dir / 'catalog.lock.json').write_bytes(lock_bytes)
    cat_doc = {
        'id': 'urn:spicyentities:catalog',
        'datasets': [
            {
                'alias': alias,
                'versions': [
                    {
                        'representations': [
                            {'uri': str(path.relative_to(cat_dir))},
                        ],
                    },
                ],
            }
            for alias, path in sorted(table_paths.items())
        ],
    }
    (cat_dir / 'catalog.ddk.json').write_text(json.dumps(cat_doc), encoding='utf-8')

    discovered = _discover_local_catalog(cat_dir)
    assert discovered is not None
    _root, digest, paths, as_of = discovered
    assert digest == sha256(lock_bytes).hexdigest()
    assert as_of is None
    assert {'answers/entity-resolution', 'linked/entity-identifiers', 'linked/people', 'linked/organizations'} == set(paths)

    # Pre-v68 entity-identifiers without audience column still queries cleanly
    res = resolve_spicy_entity(system='bioguide', identifier='P000001', catalog_dir=cat_dir)
    assert res['status'] == 'ok' and res['resolved'] is True
    assert res['source'] == 'spicyentities-catalog'
    assert res['entities'][0]['entity_id'] == 'person:pub001'
    # Entity-level audience on answers/entity-resolution still blocks internal_evidence_only person
    internal_person = resolve_spicy_entity(system='bioguide', identifier='X000999', catalog_dir=cat_dir)
    assert internal_person['status'] == 'ok'
    assert internal_person['resolved'] is False
    assert internal_person['entities'] == []


def test_local_catalog_prefers_top_level_versions_over_legacy_nested(tmp_path, monkeypatch):
    """Top-level cat_doc['versions'] takes precedence over legacy ds['versions']."""
    _block_network(monkeypatch)
    cat_dir, _ = _build_v68_catalog(tmp_path, use_relative_uris=True)
    doc_path = cat_dir / 'catalog.ddk.json'
    cat_doc = json.loads(doc_path.read_text(encoding='utf-8'))
    # Attach a bogus legacy nested version pointing to a decoy file inside catalog dir
    decoy = cat_dir / 'tables' / 'decoy.parquet'
    decoy.write_bytes(b'not-a-parquet')
    for ds in cat_doc['datasets']:
        ds['versions'] = [{'representations': [{'uri': 'tables/decoy.parquet'}]}]
    doc_path.write_text(json.dumps(cat_doc), encoding='utf-8')

    discovered = _discover_local_catalog(cat_dir)
    assert discovered is not None
    _, _, paths, _ = discovered
    for p in paths.values():
        assert p.name != 'decoy.parquet'


def test_local_catalog_rejects_unsafe_uris(tmp_path, monkeypatch):
    """Traversal, symlinks escaping root, symlink loops, relative file:, null bytes, query/fragment, and remote schemes are rejected."""
    _block_network(monkeypatch)
    root = (tmp_path / 'cat').resolve()
    root.mkdir()
    outside = (tmp_path / 'outside.parquet').resolve()
    outside.write_bytes(b'secret')
    inside = (root / 'tables' / 'ok.parquet').resolve()
    inside.parent.mkdir()
    inside.write_bytes(b'ok')

    # Relative symlink pointing outside root
    escape_link = root / 'tables' / 'escape.parquet'
    escape_link.symlink_to(outside)

    # Self-referential symlink loop
    loop_link = root / 'tables' / 'loop.parquet'
    loop_link.symlink_to(loop_link)

    # Valid URIs
    assert _resolve_catalog_uri(root, 'tables/ok.parquet') == inside
    assert _resolve_catalog_uri(root, outside.as_uri()) == outside
    assert _resolve_catalog_uri(root, f'file://LOCALHOST{outside}') == outside

    # Rejected URIs
    assert _resolve_catalog_uri(root, '../outside.parquet') is None
    assert _resolve_catalog_uri(root, 'tables/escape.parquet') is None
    assert _resolve_catalog_uri(root, 'tables/loop.parquet') is None
    assert _resolve_catalog_uri(root, f'file://{loop_link}') is None
    assert _resolve_catalog_uri(root, 'file:relative.parquet') is None
    assert _resolve_catalog_uri(root, 'tables/ok%00.parquet') is None
    assert _resolve_catalog_uri(root, f'file://{outside}%00') is None
    assert _resolve_catalog_uri(root, 'tables/ok.parquet?q=1') is None
    assert _resolve_catalog_uri(root, 'tables/ok.parquet#frag') is None
    assert _resolve_catalog_uri(root, f'{outside.as_uri()}?q=1') is None
    assert _resolve_catalog_uri(root, f'{outside.as_uri()}#frag') is None
    assert _resolve_catalog_uri(root, str(outside)) is None
    assert _resolve_catalog_uri(root, 'https://data.spicygov.ai/tables/ok.parquet') is None
    assert _resolve_catalog_uri(root, f'file://evil.example{outside}') is None


def test_local_pack_vs_catalog_precedence_and_env_isolation(tmp_path, monkeypatch):
    """Explicit env vars override defaults without falling back to Path.home(), and kwarg/env precedence is symmetric."""
    _block_network(monkeypatch)
    monkeypatch.delenv('SPICYENTITIES_LOCK_SHA256', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_URL', raising=False)

    fake_home = tmp_path / 'fake_home'
    _write_lookup_pack(fake_home / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack', person_name='Home Pack Person')
    _build_v68_catalog(fake_home / 'Work' / 'artifacts' / 'spicyentities-cat-20261204', person_canonical_name='Home Catalog Person')
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    pack_dir = _write_lookup_pack(tmp_path / 'explicit-pack', person_name='Env Pack Person')
    cat_dir, _ = _build_v68_catalog(
        tmp_path,
        person_canonical_name='Env Catalog Person',
        cat_name='explicit-cat',
        include_projected_relationships=True,
    )
    pub_fx = _write_synthetic_publication(tmp_path / 'env-pub')

    # 1. Both SPICYENTITIES_PACK_DIR and SPICYENTITIES_CATALOG_DIR set -> SPICYENTITIES_PACK_DIR wins
    monkeypatch.setenv('SPICYENTITIES_PACK_DIR', str(pack_dir))
    monkeypatch.setenv('SPICYENTITIES_CATALOG_DIR', str(cat_dir))
    both_env = resolve_spicy_entity(system='bioguide', identifier='P000001')
    assert both_env['source'] == 'spicyentities-public-lookup-pack'
    assert both_env['entities'][0]['canonical_name'] == 'Env Pack Person'

    # 2. Whitespace-only catalog_dir kwarg is treated as unset (does not override SPICYENTITIES_PACK_DIR or SPICYENTITIES_PUBLICATION_DIR)
    ws_kwarg = resolve_spicy_entity(system='bioguide', identifier='P000001', catalog_dir='   ')
    assert ws_kwarg['source'] == 'spicyentities-public-lookup-pack'

    monkeypatch.setenv('SPICYENTITIES_PUBLICATION_DIR', str(pub_fx['pub_dir']))
    ws_rel = get_spicy_entity_relationships(entity_id='person:1111111111111111', catalog_dir='   ', pack_dir='   ')
    assert ws_rel['status'] == 'ok' and ws_rel['source'] == 'spicyentities-publication'

    # 3. Explicit catalog_dir kwarg beats SPICYENTITIES_PACK_DIR, SPICYENTITIES_PUBLICATION_DIR, and SPICYENTITIES_PUBLICATION_URL
    explicit_cat_res = resolve_spicy_entity(system='bioguide', identifier='P000001', catalog_dir=cat_dir)
    assert explicit_cat_res['source'] == 'spicyentities-catalog'
    assert explicit_cat_res['entities'][0]['canonical_name'] == 'Env Catalog Person'

    monkeypatch.setenv('SPICYENTITIES_PUBLICATION_URL', 'https://data.spicygov.ai/spicyentities/publication.v1.json')
    explicit_cat_rel = get_spicy_entity_relationships(entity_id='person:pub001', catalog_dir=cat_dir)
    assert explicit_cat_rel['status'] == 'ok' and explicit_cat_rel['source'] == 'spicyentities-catalog'
    assert explicit_cat_rel['summary']['total'] == 1
    assert explicit_cat_rel['relationships'][0]['counterparty_name'] == 'Civic Data Office'

    # 4. Explicit env var pointing to missing dir does NOT fall back to hardcoded Path.home() defaults
    monkeypatch.setenv('SPICYENTITIES_CATALOG_DIR', str(tmp_path / 'nonexistent-cat'))
    assert _discover_local_catalog() is None
    monkeypatch.setenv('SPICYENTITIES_PACK_DIR', str(tmp_path / 'nonexistent-pack'))
    assert _discover_local_pack() is None


def test_relationships_brief_resolution_respects_catalog_precedence_and_audience(tmp_path, monkeypatch):
    """Counterparty brief resolution honors catalog precedence over home pack and never leaks internal names."""
    _block_network(monkeypatch)
    clear_spicyentities_cache()
    monkeypatch.delenv('SPICYENTITIES_PACK_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_CATALOG_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_DIR', raising=False)
    monkeypatch.delenv('SPICYENTITIES_PUBLICATION_URL', raising=False)
    monkeypatch.delenv('SPICYENTITIES_LOCK_SHA256', raising=False)

    # Plant a decoy lookup pack in Path.home() containing stale/leaked names for pub001, org:pub001, and person:int001
    fake_home = tmp_path / 'fake_home'
    decoy_pack = fake_home / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack'
    decoy_pack.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.Table.from_pylist([
            {
                'entity_id': 'person:pub001',
                'entity_kind': 'person',
                'canonical_name': 'Decoy Pack Jane',
                'kind_detail': 'legislator',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'person:pub001',
                'current_successor_entity_ids': '',
                'identifier_count': 0,
                'identifiers_tsv': '',
            },
            {
                'entity_id': 'person:int001',
                'entity_kind': 'person',
                'canonical_name': 'Leaked Hidden Person',
                'kind_detail': 'witness',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'person:int001',
                'current_successor_entity_ids': '',
                'identifier_count': 0,
                'identifiers_tsv': '',
            },
            {
                'entity_id': 'org:pub001',
                'entity_kind': 'organization',
                'canonical_name': 'Decoy Pack Org',
                'kind_detail': 'agency',
                'status': 'active',
                'resolution_status': 'current',
                'current_entity_id': 'org:pub001',
                'current_successor_entity_ids': '',
                'identifier_count': 0,
                'identifiers_tsv': '',
            },
        ]),
        decoy_pack / 'entities.parquet',
    )
    pq.write_table(
        pa.Table.from_pylist([
            {'entity_id': 'person:pub001', 'entity_kind': 'person', 'source_system': 'bioguide', 'source_identifier': 'P000001', 'is_primary': True},
        ]),
        decoy_pack / 'identifiers.parquet',
    )
    (decoy_pack / 'manifest.json').write_text(
        json.dumps({
            'format': 'spicyentities-public-lookup-pack/1',
            'audience': 'publishable',
            'asOf': '2026-10-01',
            'sourceLockSha256': '0' * 64,
            'files': {'entities': {'path': 'entities.parquet'}, 'identifiers': {'path': 'identifiers.parquet'}},
        }),
        encoding='utf-8',
    )
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    cat_dir, _ = _build_v68_catalog(
        tmp_path,
        person_canonical_name='Catalog Jane',
        cat_name='brief-cat',
        include_projected_relationships=True,
    )

    # Build a minimal local publication WITHOUT people/organizations tables
    pub_dir = tmp_path / 'minimal-pub'
    rel_dir = pub_dir / 'releases' / 'r1'
    rel_dir.mkdir(parents=True, exist_ok=True)
    rel_path = rel_dir / 'projected_relationships.parquet'
    pq.write_table(
        pa.Table.from_pylist([
            {
                'relationship_key': 'pub:edge1',
                'as_of': date(2026, 11, 22),
                'relationship_type': 'testified_representing',
                'subject_kind': 'person',
                'subject_system': 'bioguide',
                'subject_identifier': 'P000001',
                'subject_entity_id': 'person:pub001',
                'object_kind': 'organization',
                'object_system': 'sam',
                'object_identifier': 'UEI000000001',
                'object_entity_id': 'org:pub001',
                'role_detail': 'Chair',
                'valid_from': date(2025, 1, 1),
                'valid_through': None,
                'is_current': True,
                'assumed_open': False,
                'asserted_by': 'test',
                'episode_count': 1,
                'conflict': False,
                'audience': 'publishable',
            },
            {
                'relationship_key': 'pub:edge2',
                'as_of': date(2026, 11, 22),
                'relationship_type': 'former_official_of',
                'subject_kind': 'person',
                'subject_system': 'bioguide',
                'subject_identifier': 'X000999',
                'subject_entity_id': 'person:int001',
                'object_kind': 'organization',
                'object_system': 'sam',
                'object_identifier': 'UEI000000001',
                'object_entity_id': 'org:pub001',
                'role_detail': 'Advisor',
                'valid_from': date(2024, 1, 1),
                'valid_through': None,
                'is_current': False,
                'assumed_open': False,
                'asserted_by': 'test',
                'episode_count': 1,
                'conflict': False,
                'audience': 'publishable',
            },
        ]),
        rel_path,
    )
    rel_bytes = rel_path.read_bytes()
    (pub_dir / 'publication.v1.json').write_text(
        json.dumps({
            'schemaVersion': 'spicyentities.publication.v1',
            'releaseId': 'urn:spicyentities:release:test',
            'publishedAt': '2026-11-22T00:00:00Z',
            'lockSha256': 'a' * 64,
            'privacyAudit': {'passed': True},
            'tables': {
                'projected_relationships': {
                    'audience': 'publishable',
                    'path': 'releases/r1/projected_relationships.parquet',
                    'bytes': len(rel_bytes),
                    'sha256': sha256(rel_bytes).hexdigest(),
                },
            },
        }),
        encoding='utf-8',
    )

    # 1. Publication without people/orgs + explicit catalog_dir -> briefs resolve from catalog (not home decoy pack)
    #    and internal_evidence_only person:int001 stays unnamed.
    res = get_spicy_entity_relationships(
        entity_id='org:pub001',
        direction='incoming',
        publication_dir=pub_dir,
        catalog_dir=cat_dir,
    )
    assert res['status'] == 'ok' and res['source'] == 'spicyentities-publication'
    by_subj = {r['subject_entity_id']: r for r in res['relationships']}
    assert by_subj['person:pub001']['subject_name'] == 'Catalog Jane'
    assert by_subj['person:pub001']['object_name'] == 'Civic Data Office'
    assert by_subj['person:int001']['subject_name'] is None

    # 2. Same when SPICYENTITIES_CATALOG_DIR is set (and SPICYENTITIES_PACK_DIR is unset)
    monkeypatch.setenv('SPICYENTITIES_CATALOG_DIR', str(cat_dir))
    res_env = get_spicy_entity_relationships(
        entity_id='org:pub001',
        direction='incoming',
        publication_dir=pub_dir,
    )
    by_subj_env = {r['subject_entity_id']: r for r in res_env['relationships']}
    assert by_subj_env['person:pub001']['subject_name'] == 'Catalog Jane'
    assert by_subj_env['person:int001']['subject_name'] is None

    # 3. When rel_source already includes people.parquet (people_covered=True), an internal_evidence_only
    #    person MUST NOT fall back to SPICYENTITIES_PACK_DIR (decoy_pack) even when the pack is active
    #    for uncovered kinds (organizations).
    pub_with_people = tmp_path / 'pub-with-people'
    p_rel_dir = pub_with_people / 'releases' / 'r1'
    p_rel_dir.mkdir(parents=True, exist_ok=True)
    (p_rel_dir / 'projected_relationships.parquet').write_bytes(rel_bytes)
    pq.write_table(
        pa.Table.from_pylist([
            {'person_id': 'person:pub001', 'canonical_name': 'Publication Jane', 'primary_role': 'legislator', 'status': 'active', 'audience': 'publishable'},
            {'person_id': 'person:int001', 'canonical_name': 'Hidden Person', 'primary_role': 'witness', 'status': 'active', 'audience': 'internal_evidence_only'},
        ]),
        p_rel_dir / 'people.parquet',
    )
    (pub_with_people / 'publication.v1.json').write_text(
        json.dumps({
            'schemaVersion': 'spicyentities.publication.v1',
            'releaseId': 'urn:spicyentities:release:test-people',
            'publishedAt': '2026-11-22T00:00:00Z',
            'lockSha256': 'a' * 64,
            'privacyAudit': {'passed': True},
            'tables': {
                'projected_relationships': {
                    'audience': 'publishable',
                    'path': 'releases/r1/projected_relationships.parquet',
                    'bytes': len(rel_bytes),
                    'sha256': sha256(rel_bytes).hexdigest(),
                },
                'people': {
                    'audience': 'publishable',
                    'path': 'releases/r1/people.parquet',
                },
            },
        }),
        encoding='utf-8',
    )
    monkeypatch.delenv('SPICYENTITIES_CATALOG_DIR', raising=False)
    monkeypatch.setenv('SPICYENTITIES_PACK_DIR', str(decoy_pack))
    res_cov = get_spicy_entity_relationships(
        entity_id='org:pub001',
        direction='incoming',
        publication_dir=pub_with_people,
    )
    assert res_cov['status'] == 'ok' and res_cov['source'] == 'spicyentities-publication'
    by_subj_cov = {r['subject_entity_id']: r for r in res_cov['relationships']}
    assert by_subj_cov['person:pub001']['subject_name'] == 'Publication Jane'
    assert by_subj_cov['person:pub001']['object_name'] == 'Decoy Pack Org'
    assert by_subj_cov['person:int001']['subject_name'] is None


@pytest.mark.skipif(not (LOCAL_PACK.is_file() or LOCAL_CAT.is_file()), reason='Local SpicyEntities pack/catalog not present')
def test_resolve_entity_mcp_tool_end_to_end(selection):
    server = create_server(selection)

    async def run():
        async with Client(server) as client:
            member = await client.call_tool('resolve_entity', {'query': {'system': 'bioguide', 'identifier': 'S000148'}})
            agency = await client.call_tool('resolve_entity', {'query': {'system': 'fr_agency', 'identifier': '575'}})
            witness = await client.call_tool('resolve_entity', {'query': {'system': 'witness_key', 'identifier': '00052c97c022afb8'}})
            search = await client.call_tool('resolve_entity', {'query': {'system': 'name', 'identifier': 'Environmental Protection Agency', 'entity_kind': 'organization', 'limit': 3}})
            return member.data, agency.data, witness.data, search.data

    m_data, a_data, w_data, s_data = asyncio.run(run())
    assert m_data['status'] == 'ok' and m_data['resolved'] is True
    assert m_data['entities'][0]['entity_id'] == 'person:2d5a62b3d50d73fa'
    assert len(m_data['entities'][0]['identifiers']) >= 10
    assert m_data['entities'][0]['cross_stack_links']['spicygov']

    assert a_data['status'] == 'ok' and a_data['resolved'] is True
    assert a_data['entities'][0]['current_successor_entity_ids'] == ['org:32071ce596771c24']

    assert w_data['status'] == 'ok' and w_data['resolved'] is True
    assert w_data['witness_decisions'][0]['decision'] == 'accepted'

    assert s_data['status'] == 'ok' and s_data['resolved'] is True
    assert s_data['count'] >= 1

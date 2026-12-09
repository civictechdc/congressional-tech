"""Tests for Congress Explorer MCP SpicyEntities bridge (`resolve_entity` and `get_entity_relationships`)."""
import asyncio
from datetime import date
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading

from fastmcp import Client
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congressional_explorer_mcp.server import create_server
from congressional_explorer_mcp.spicyentities_bridge import (
    clear_spicyentities_cache,
    external_url,
    get_spicy_entity_relationships,
    normalize_scheme,
    resolve_spicy_entity,
)

LOCAL_PACK = Path.home() / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack' / 'manifest.json'
LOCAL_CAT = Path.home() / 'Work' / 'artifacts' / 'spicyentities-cat-20261204' / 'spicyentities-cat' / 'catalog.lock.json'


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

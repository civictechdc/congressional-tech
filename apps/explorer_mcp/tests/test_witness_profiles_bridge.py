"""Offline unit and end-to-end MCP tests for witness_profiles_bridge and get_witness_disclosures."""
import asyncio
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
from congressional_explorer_mcp.witness_profiles_bridge import (
    clear_witness_profiles_cache,
    query_witness_disclosures,
    summarize_witness_profiles,
)


def _write_fixture_release(
    root: Path,
    *,
    base_url: str | None = None,
    pointer_overrides: dict | None = None,
    include_internal_file: bool = True,
) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    grants_table = pa.table({
        'claim_id': pa.array(['wgd_fed_1', 'wgd_foreign_1', 'wgd_other_1', 'wgd_internal_1'], type=pa.string()),
        'witness_key': pa.array(['appearance-1', 'appearance-1', 'appearance-2', 'appearance-1'], type=pa.string()),
        'body_sha': pa.array(['88' * 32, '88' * 32, 'aa' * 32, '88' * 32], type=pa.string()),
        'disclosure_type': pa.array(
            ['federal_grant_contract', 'foreign_gov_payment', 'federal_grant_contract', 'federal_grant_contract'],
            type=pa.string(),
        ),
        'funding_source': pa.array(
            ['Department of Commerce', 'European Space Agency', 'Indian Health Service', 'Secret Agency'],
            type=pa.string(),
        ),
        'normalized_funding_source': pa.array(
            ['Department of Commerce', 'European Space Agency', 'Indian Health Service', 'Secret Agency'],
            type=pa.string(),
        ),
        'recipient_entity': pa.array(['Transit Lab', 'Transit Lab', 'Rural Health Org', 'Transit Lab'], type=pa.string()),
        'foreign_entity': pa.array([None, 'European Space Agency', None, None], type=pa.string()),
        'grant_or_contract_type': pa.array(['contract', 'contract', 'grant', 'grant'], type=pa.string()),
        'amount_raw': pa.array(['$11,242,139', '$1.59M', '$837,000/year', '$999'], type=pa.string()),
        'amount_usd': pa.array([11242139.0, 1590000.0, 837000.0, 999.0], type=pa.float64()),
        'fiscal_years': pa.array(['FY2023-FY2025', 'awarded in 2022', None, None], type=pa.string()),
        'signature_date_iso': pa.array(['2025-01-22', '2025-01-22', '2023-03-03', None], type=pa.string()),
        'evidence_quote': pa.array([
            'Department of Commerce $11,242,139',
            'Payload delivery contract with European Space Agency: $1.59M',
            'Awarding Agency: Indian Health Service $837,000/year',
            'Should never be surfaced',
        ], type=pa.string()),
        'byte_start': pa.array([4210, 5494, 4892, 1], type=pa.int64()),
        'byte_end': pa.array([4244, 5729, 5133, 25], type=pa.int64()),
        'on_ocr_page': pa.array([False, True, False, False], type=pa.bool_()),
        'ocr_repaired': pa.array([False, False, False, False], type=pa.bool_()),
        'attachment_status': pa.array(['accepted_at_appearance'] * 4, type=pa.string()),
        'schema_version': pa.array(['witness-profiles-odcs@1'] * 4, type=pa.string()),
        'audience': pa.array(['public', 'public', 'public', 'internal'], type=pa.string()),
    })
    career_table = pa.table({
        'claim_id': pa.array(['wcc_emp_1', 'wcc_fid_1', 'wcc_edu_2'], type=pa.string()),
        'witness_key': pa.array(['appearance-1', 'appearance-1', 'appearance-2'], type=pa.string()),
        'body_sha': pa.array(['88' * 32, '88' * 32, 'aa' * 32], type=pa.string()),
        'claim_type': pa.array(['employment', 'fiduciary', 'education'], type=pa.string()),
        'organization': pa.array(['Transit Lab', 'Scientific Advisory Committee', 'State University'], type=pa.string()),
        'normalized_organization': pa.array(['Transit Lab', 'Scientific Advisory Committee', 'State University'], type=pa.string()),
        'parent_body': pa.array([None, 'Face the Fight', None], type=pa.string()),
        'normalized_parent_body': pa.array([None, 'Face the Fight', None], type=pa.string()),
        'role': pa.array(['Director', 'Co-Chair', None], type=pa.string()),
        'degree_level': pa.array([None, None, 'doctorate'], type=pa.string()),
        'field_of_study': pa.array([None, None, 'Public Policy'], type=pa.string()),
        'start_year': pa.array([2020, 2023, None], type=pa.int32()),
        'end_year': pa.array([2025, None, 2012], type=pa.int32()),
        'date_scope': pa.array(['role_exact', 'role_exact', None], type=pa.string()),
        'as_of_date': pa.array(['2025-01-22', '2025-01-22', '2023-03-03'], type=pa.string()),
        'evidence_quote': pa.array([
            'Position/Title: Director, Transit Lab',
            '2023-Pres. Face the Fight, Scientific Advisory Committee Co-Chair',
            'Ph.D. in Public Policy, State University',
        ], type=pa.string()),
        'byte_start': pa.array([5047, 1319, 100], type=pa.int64()),
        'byte_end': pa.array([5117, 1384, 145], type=pa.int64()),
        'on_ocr_page': pa.array([False, False, False], type=pa.bool_()),
        'ocr_repaired': pa.array([False, False, False], type=pa.bool_()),
        'attachment_status': pa.array(['accepted_at_appearance'] * 3, type=pa.string()),
        'schema_version': pa.array(['witness-profiles-odcs@1'] * 3, type=pa.string()),
        'audience': pa.array(['public', 'public', 'public'], type=pa.string()),
    })

    grants_path = root / 'witness_grant_disclosures.parquet'
    career_path = root / 'witness_career_claims.parquet'
    pq.write_table(grants_table, grants_path, compression='zstd')
    pq.write_table(career_table, career_path, compression='zstd')

    grants_bytes = grants_path.read_bytes()
    career_bytes = career_path.read_bytes()
    files = {
        'witness_grant_disclosures.parquet': {
            'bytes': len(grants_bytes),
            'rows': grants_table.num_rows,
            'sha256': sha256(grants_bytes).hexdigest(),
        },
        'witness_career_claims.parquet': {
            'bytes': len(career_bytes),
            'rows': career_table.num_rows,
            'sha256': sha256(career_bytes).hexdigest(),
        },
    }
    if include_internal_file:
        internal_path = root / 'internal_dedupe_signals.parquet'
        internal_path.write_bytes(b'internal-do-not-read')
        files['internal_dedupe_signals.parquet'] = {
            'bytes': 20,
            'rows': 1,
            'sha256': sha256(b'internal-do-not-read').hexdigest(),
        }

    pointer = {
        'schema_version': 'witness-profiles-release@1',
        'dataset': 'congressional-tech-witness-profiles',
        'release_id': 'fixture-wp-1',
        'published_at_utc': '2026-12-08T22:52:15Z',
        'audience': 'public',
        'pii_audit': {'passed': True, 'pii_leaks_total': 0},
        'files': files,
    }
    if base_url is not None:
        pointer['base_url'] = base_url
    if pointer_overrides:
        pointer.update(pointer_overrides)
    (root / 'current.json').write_text(json.dumps(pointer), encoding='utf-8')
    return pointer


def _start_static_server(directory: Path):
    requests_seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests_seen.append(self.path)
            rel = self.path.lstrip('/')
            target = (directory / rel).resolve()
            if not target.is_relative_to(directory.resolve()) or not target.is_file():
                self.send_response(404)
                self.end_headers()
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, requests_seen


def test_local_bridge_filters_public_rows_and_aggregates_summaries(tmp_path):
    clear_witness_profiles_cache()
    rel_dir = tmp_path / 'profiles'
    _write_fixture_release(rel_dir)

    res = query_witness_disclosures(witness_key='appearance-1', local_dir=rel_dir)
    assert res['status'] == 'ok' and res['available'] is True
    assert res['audience'] == 'public'
    assert res['release_id'] == 'fixture-wp-1'
    # Internal row ('wgd_internal_1') must be filtered out even inside local Parquet.
    assert [g['claim_id'] for g in res['grant_disclosures']] == ['wgd_fed_1', 'wgd_foreign_1']
    assert res['summary']['grant_disclosures_total'] == 2
    assert res['summary']['federal_grant_contract_count'] == 1
    assert res['summary']['foreign_gov_payment_count'] == 1
    assert res['summary']['total_disclosed_usd'] == 12832139.0
    assert [c['claim_id'] for c in res['career_claims']] == ['wcc_emp_1', 'wcc_fid_1']
    assert res['summary']['career_claim_types'] == {'employment': 1, 'fiduciary': 1}

    # Filter by disclosure_type, funder, claim_type, pagination.
    foreign = query_witness_disclosures(disclosure_type='foreign_gov_payment', local_dir=rel_dir)
    assert [g['claim_id'] for g in foreign['grant_disclosures']] == ['wgd_foreign_1']
    assert foreign['career_claims'] == []

    by_funder = query_witness_disclosures(funder='Indian Health', local_dir=rel_dir)
    assert [g['claim_id'] for g in by_funder['grant_disclosures']] == ['wgd_other_1']

    by_claim = query_witness_disclosures(claim_type='education', local_dir=rel_dir)
    assert [c['claim_id'] for c in by_claim['career_claims']] == ['wcc_edu_2']
    assert by_claim['grant_disclosures'] == []

    paged = query_witness_disclosures(witness_key='appearance-1', include='grants', limit=1, offset=0, local_dir=rel_dir)
    assert len(paged['grant_disclosures']) == 1
    assert paged['grant_disclosures_has_more'] is True

    summaries = summarize_witness_profiles(['appearance-1', 'missing-key'], local_dir=rel_dir)
    assert summaries is not None
    assert set(summaries) == {'appearance-1'}
    assert summaries['appearance-1']['grant_disclosures']['count'] == 2
    assert summaries['appearance-1']['career_claims']['count'] == 2


def test_http_bridge_verifies_sha256_caches_to_disk_and_falls_back_on_outage(tmp_path):
    clear_witness_profiles_cache()
    serve_dir = tmp_path / 'serve'
    cache_dir = tmp_path / 'cache'
    _write_fixture_release(serve_dir, include_internal_file=True)

    server, seen = _start_static_server(serve_dir)
    url = f'http://127.0.0.1:{server.server_port}/current.json'
    try:
        first = query_witness_disclosures(witness_key='appearance-1', pointer_url=url, cache_dir=cache_dir)
        assert first['status'] == 'ok' and first['available'] is True
        assert first['summary']['grant_disclosures_total'] == 2
        assert all('internal_dedupe_signals' not in path for path in seen)
        initial_requests = len(seen)
        assert initial_requests == 3

        # Cached in memory: zero extra HTTP requests.
        second = query_witness_disclosures(witness_key='appearance-2', pointer_url=url, cache_dir=cache_dir)
        assert second['status'] == 'ok'
        assert second['summary']['grant_disclosures_total'] == 1
        assert len(seen) == initial_requests
    finally:
        server.shutdown()
        server.server_close()

    # After server stops and memory cache clears, verified on-disk cache still serves stale_cache=True.
    clear_witness_profiles_cache()
    stale = query_witness_disclosures(witness_key='appearance-1', pointer_url=url, cache_dir=cache_dir)
    assert stale['status'] == 'ok' and stale['available'] is True
    assert stale.get('stale_cache') is True
    assert stale['summary']['grant_disclosures_total'] == 2


def test_bridge_rejects_bad_audience_pii_sha_host_and_degrades_gracefully(tmp_path, monkeypatch):
    import urllib.request
    clear_witness_profiles_cache()

    # 1. Non-public audience
    d1 = tmp_path / 'bad_audience'
    _write_fixture_release(d1, pointer_overrides={'audience': 'internal'})
    r1 = query_witness_disclosures(witness_key='appearance-1', local_dir=d1)
    assert r1['status'] == 'unavailable' and r1['available'] is False
    assert r1['grant_disclosures'] == []

    # 2. Failed pii_audit
    d2 = tmp_path / 'bad_pii'
    _write_fixture_release(d2, pointer_overrides={'pii_audit': {'passed': False, 'pii_leaks_total': 1}})
    r2 = query_witness_disclosures(witness_key='appearance-1', local_dir=d2)
    assert r2['status'] == 'unavailable' and r2['available'] is False

    # 3. SHA-256 tamper
    d3 = tmp_path / 'tampered'
    _write_fixture_release(d3)
    (d3 / 'witness_grant_disclosures.parquet').write_bytes(b'corrupted-bytes')
    r3 = query_witness_disclosures(witness_key='appearance-1', local_dir=d3)
    assert r3['status'] == 'unavailable' and r3['available'] is False

    # 4. Disallowed non-HTTPS remote URL
    r4 = query_witness_disclosures(
        witness_key='appearance-1',
        pointer_url='http://data.spicygov.ai/congressional-tech/witness-profiles/current.json',
        cache_dir=tmp_path / 'c4',
    )
    assert r4['status'] == 'unavailable' and r4['available'] is False

    # 5. Cross-host base_url over loopback HTTP
    d5 = tmp_path / 'cross_host'
    _write_fixture_release(d5, base_url='https://evil.example/releases/bad/')
    server, _seen = _start_static_server(d5)
    try:
        r5 = query_witness_disclosures(
            witness_key='appearance-1',
            pointer_url=f'http://127.0.0.1:{server.server_port}/current.json',
            cache_dir=tmp_path / 'c5',
        )
        assert r5['status'] == 'unavailable' and r5['available'] is False
    finally:
        server.shutdown()
        server.server_close()

    # 6. HTTP 503 error degrades cleanly without throwing
    class ErrorHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    err_server = HTTPServer(('127.0.0.1', 0), ErrorHandler)
    err_thread = threading.Thread(target=err_server.serve_forever, daemon=True)
    err_thread.start()
    try:
        r6 = query_witness_disclosures(
            witness_key='appearance-1',
            pointer_url=f'http://127.0.0.1:{err_server.server_port}/current.json',
            cache_dir=tmp_path / 'c6',
        )
        assert r6['status'] == 'unavailable' and r6['available'] is False
    finally:
        err_server.shutdown()
        err_server.server_close()

    # 7. Network disabled / unreachable remote degrades cleanly without throwing
    def _fail_network(*args, **kwargs):
        raise RuntimeError('Network access is disabled')

    monkeypatch.setattr(urllib.request, 'urlopen', _fail_network)
    r7 = query_witness_disclosures(
        witness_key='appearance-1',
        pointer_url='https://data.spicygov.ai/congressional-tech/witness-profiles/current.json',
        cache_dir=tmp_path / 'c7',
    )
    assert r7['status'] == 'unavailable' and r7['available'] is False
    assert r7['grant_disclosures'] == []
    assert r7['career_claims'] == []


def test_mcp_tool_and_entity_enrichment_end_to_end(selection, tmp_path, monkeypatch):
    clear_witness_profiles_cache()
    rel_dir = tmp_path / 'profiles'
    _write_fixture_release(rel_dir)
    monkeypatch.setenv('CONGRESSIONAL_WITNESS_PROFILES_DIR', str(rel_dir))

    # Mock SpicyEntities lookup so entity_id='person:...' resolves offline.
    import congressional_explorer_mcp.server as server_mod

    def fake_resolve_spicy_entity(*, system, identifier, entity_kind=None, limit=5):
        if system == 'entity_id' and identifier == 'person:deadbeef12345678':
            return {
                'status': 'ok',
                'resolved': True,
                'entities': [{
                    'entity_id': identifier,
                    'identifiers': [{'source_system': 'ct_witness_appearance', 'source_identifier': 'appearance-1'}],
                }],
            }
        return {'status': 'ok', 'resolved': False, 'entities': []}

    monkeypatch.setattr(server_mod, 'resolve_spicy_entity', fake_resolve_spicy_entity)

    server = create_server(selection)

    async def run():
        async with Client(server) as client:
            # 1. Focused tool by witness_key (and superseded witness_key -> canonical appearance-1)
            by_wk = (await client.call_tool('get_witness_disclosures', {'query': {'witness_key': 'mods-appearance-1'}})).data
            assert by_wk['status'] == 'ok' and by_wk['available'] is True
            assert by_wk['summary']['grant_disclosures_total'] == 2
            assert by_wk['summary']['foreign_gov_payment_count'] == 1

            # 2. Focused tool by CT org_id (resolves all appearances for the organization)
            by_org = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'e5b88f10d3d5a5ea'}})).data
            assert by_org['status'] == 'ok'
            assert by_org['entity_resolution']['source'] == 'archive:organizations'
            assert {'appearance-1', 'appearance-2'} <= set(by_org['entity_resolution']['witness_keys'])
            assert by_org['summary']['grant_disclosures_total'] == 3
            assert by_org['summary']['career_claims_total'] == 3

            # 2b. Focused tool by CT person_key
            by_person = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'aa11bb22cc33dd44'}})).data
            assert by_person['status'] == 'ok'
            assert by_person['entity_resolution']['source'] == 'archive:people'
            assert by_person['summary']['grant_disclosures_total'] >= 2

            # 3. Focused tool by SpicyEntities entity_id
            by_se = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'person:deadbeef12345678'}})).data
            assert by_se['status'] == 'ok'
            assert by_se['entity_resolution']['source'] == 'spicyentities'
            assert by_se['summary']['career_claims_total'] == 2

            # 4. Unknown entity_id must return 0 matches, NEVER unfiltered rows
            unknown = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'nonexistent-entity'}})).data
            assert unknown['status'] == 'ok'
            assert unknown['grant_disclosures'] == []
            assert unknown['career_claims'] == []

            # 5. Free-text query + disclosure_type filter
            foreign = (await client.call_tool('get_witness_disclosures', {
                'query': {'query': 'European Space', 'disclosure_type': 'foreign_gov_payment'}
            })).data
            assert [g['claim_id'] for g in foreign['grant_disclosures']] == ['wgd_foreign_1']

            # 6. get_entity(table='witnesses') and get_entity(table='people') enriched with summaries
            w_ent = (await client.call_tool('get_entity', {'query': {'table': 'witnesses', 'id': 'appearance-1'}})).data
            w_row = w_ent['rows'][0]
            assert w_row['grant_disclosures']['count'] == 2
            assert w_row['grant_disclosures']['foreign_gov_payment_count'] == 1
            assert len(w_row['grant_disclosures']['items']) == 2
            assert w_row['career_claims']['count'] == 2
            assert w_row['career_claims']['organizations'] == ['Transit Lab', 'Scientific Advisory Committee']

            p_ent = (await client.call_tool('get_entity', {'query': {'table': 'people', 'id': 'aa11bb22cc33dd44'}})).data
            p_row = p_ent['rows'][0]
            assert p_row['grant_disclosures']['count'] >= 2
            assert p_row['career_claims']['count'] >= 2

            # 7. get_hearing_bundle enriched with compact summaries (no items bloat)
            bundle = (await client.call_tool('get_hearing_bundle', {'event_id': 335321, 'include': ['witnesses']})).data
            by_key = {r['witness_key']: r for r in bundle['sections']['witnesses']['rows']}
            assert by_key['appearance-1']['grant_disclosures']['count'] == 2
            assert 'items' not in by_key['appearance-1']['grant_disclosures']
            assert by_key['appearance-1']['career_claims']['count'] == 2

            # 8. When profiles source is unavailable, get_entity and get_hearing_bundle work untouched
            monkeypatch.setenv('CONGRESSIONAL_WITNESS_PROFILES_DIR', str(tmp_path / 'does-not-exist'))
            clear_witness_profiles_cache()
            w_offline = (await client.call_tool('get_entity', {'query': {'table': 'witnesses', 'id': 'appearance-1'}})).data
            assert 'grant_disclosures' not in w_offline['rows'][0]
            assert 'career_claims' not in w_offline['rows'][0]

    asyncio.run(run())

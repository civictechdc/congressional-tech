"""Offline unit and end-to-end MCP tests for witness_profiles_bridge and get_witness_disclosures."""
import asyncio
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import threading

from fastmcp import Client
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congressional_explorer_mcp.release import encoded
from congressional_explorer_mcp.server import create_server
from congressional_explorer_mcp.witness_profiles_bridge import (
    _resolve_cache_dir,
    _validate_http_url,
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
    include_nonfinite_usd: bool = False,
) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    grant_amounts = [11242139.0, 1590000.0, 837000.0, 999.0]
    grant_ids = ['wgd_fed_1', 'wgd_foreign_1', 'wgd_other_1', 'wgd_internal_1']
    grant_wks = ['appearance-1', 'appearance-1', 'appearance-2', 'appearance-1']
    grant_shas = ['88' * 32, '88' * 32, 'aa' * 32, '88' * 32]
    grant_types = ['federal_grant_contract', 'foreign_gov_payment', 'federal_grant_contract', 'federal_grant_contract']
    grant_sources = ['Department of Commerce', 'European Space Agency', 'Indian Health Service', 'Secret Agency']
    grant_recips = ['Transit Lab', 'Transit Lab', 'Rural Health Org', 'Transit Lab']
    grant_foreign = [None, 'European Space Agency', None, None]
    grant_subtypes = ['contract', 'contract', 'grant', 'grant']
    grant_raws = ['$11,242,139', '$1.59M', '$837,000/year', '$999']
    grant_fy = ['FY2023-FY2025', 'awarded in 2022', None, None]
    grant_sigs = ['2025-01-22', '2025-01-22', '2023-03-03', None]
    grant_quotes = [
        'Department of Commerce $11,242,139',
        'Payload delivery contract with European Space Agency: $1.59M',
        'Awarding Agency: Indian Health Service $837,000/year',
        'Should never be surfaced',
    ]
    grant_starts = [4210, 5494, 4892, 1]
    grant_ends = [4244, 5729, 5133, 25]
    grant_ocr = [False, True, False, False]
    grant_repaired = [False, False, False, False]
    grant_aud = ['public', 'public', 'public', 'internal']

    if include_nonfinite_usd:
        for cid, bad_val in (('wgd_nan_1', float('nan')), ('wgd_inf_1', float('inf'))):
            grant_ids.append(cid)
            grant_wks.append('appearance-1')
            grant_shas.append('88' * 32)
            grant_types.append('federal_grant_contract')
            grant_sources.append('National Science Foundation')
            grant_recips.append('Transit Lab')
            grant_foreign.append(None)
            grant_subtypes.append('grant')
            grant_raws.append('TBD')
            grant_amounts.append(bad_val)
            grant_fy.append(None)
            grant_sigs.append(None)
            grant_quotes.append(f'NSF non-finite {cid}')
            grant_starts.append(10)
            grant_ends.append(30)
            grant_ocr.append(False)
            grant_repaired.append(False)
            grant_aud.append('public')

    n_grants = len(grant_ids)
    grants_table = pa.table({
        'claim_id': pa.array(grant_ids, type=pa.string()),
        'witness_key': pa.array(grant_wks, type=pa.string()),
        'body_sha': pa.array(grant_shas, type=pa.string()),
        'disclosure_type': pa.array(grant_types, type=pa.string()),
        'funding_source': pa.array(grant_sources, type=pa.string()),
        'normalized_funding_source': pa.array(grant_sources, type=pa.string()),
        'recipient_entity': pa.array(grant_recips, type=pa.string()),
        'foreign_entity': pa.array(grant_foreign, type=pa.string()),
        'grant_or_contract_type': pa.array(grant_subtypes, type=pa.string()),
        'amount_raw': pa.array(grant_raws, type=pa.string()),
        'amount_usd': pa.array(grant_amounts, type=pa.float64()),
        'fiscal_years': pa.array(grant_fy, type=pa.string()),
        'signature_date_iso': pa.array(grant_sigs, type=pa.string()),
        'evidence_quote': pa.array(grant_quotes, type=pa.string()),
        'byte_start': pa.array(grant_starts, type=pa.int64()),
        'byte_end': pa.array(grant_ends, type=pa.int64()),
        'on_ocr_page': pa.array(grant_ocr, type=pa.bool_()),
        'ocr_repaired': pa.array(grant_repaired, type=pa.bool_()),
        'attachment_status': pa.array(['accepted_at_appearance'] * n_grants, type=pa.string()),
        'schema_version': pa.array(['witness-profiles-odcs@1'] * n_grants, type=pa.string()),
        'audience': pa.array(grant_aud, type=pa.string()),
    })
    career_table = pa.table({
        'claim_id': pa.array(['wcc_emp_1', 'wcc_fid_1', 'wcc_orcid_1', 'wcc_edu_2'], type=pa.string()),
        'witness_key': pa.array(['appearance-1', 'appearance-1', 'appearance-1', 'appearance-2'], type=pa.string()),
        'body_sha': pa.array(['88' * 32, '88' * 32, '88' * 32, 'aa' * 32], type=pa.string()),
        'claim_type': pa.array(['employment', 'fiduciary', 'orcid', 'education'], type=pa.string()),
        'organization': pa.array(['Transit Lab', 'Scientific Advisory Committee', 'ORCID', 'State University'], type=pa.string()),
        'normalized_organization': pa.array(['Transit Lab', 'Scientific Advisory Committee', 'ORCID', 'State University'], type=pa.string()),
        'parent_body': pa.array([None, 'Face the Fight', None, None], type=pa.string()),
        'normalized_parent_body': pa.array([None, 'Face the Fight', None, None], type=pa.string()),
        'role': pa.array(['Director', 'Co-Chair', '0000-0001-2345-6789', None], type=pa.string()),
        'degree_level': pa.array([None, None, None, 'doctorate'], type=pa.string()),
        'field_of_study': pa.array([None, None, None, 'Public Policy'], type=pa.string()),
        'start_year': pa.array([2020, 2023, None, None], type=pa.int32()),
        'end_year': pa.array([2025, None, None, 2012], type=pa.int32()),
        'date_scope': pa.array(['role_exact', 'role_exact', None, None], type=pa.string()),
        'as_of_date': pa.array(['2025-01-22', '2025-01-22', '2025-01-22', '2023-03-03'], type=pa.string()),
        'evidence_quote': pa.array([
            'Position/Title: Director, Transit Lab',
            '2023-Pres. Face the Fight, Scientific Advisory Committee Co-Chair',
            'ORCID: 0000-0001-2345-6789',
            'Ph.D. in Public Policy, State University',
        ], type=pa.string()),
        'byte_start': pa.array([5047, 1319, 600, 100], type=pa.int64()),
        'byte_end': pa.array([5117, 1384, 626, 145], type=pa.int64()),
        'on_ocr_page': pa.array([False, False, False, False], type=pa.bool_()),
        'ocr_repaired': pa.array([False, False, False, False], type=pa.bool_()),
        'attachment_status': pa.array(['accepted_at_appearance'] * 4, type=pa.string()),
        'schema_version': pa.array(['witness-profiles-odcs@1'] * 4, type=pa.string()),
        'audience': pa.array(['public', 'public', 'public', 'public'], type=pa.string()),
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


def test_local_bridge_filters_public_rows_supports_orcid_and_guards_nonfinite_usd(tmp_path):
    clear_witness_profiles_cache()
    rel_dir = tmp_path / 'profiles'
    _write_fixture_release(rel_dir, include_nonfinite_usd=True)

    res = query_witness_disclosures(witness_key='appearance-1', local_dir=rel_dir)
    assert res['status'] == 'ok' and res['available'] is True
    assert res['audience'] == 'public'
    assert res['release_id'] == 'fixture-wp-1'
    # Strict JSON encoding with allow_nan=False must succeed even when Parquet contains NaN/Inf.
    assert encoded(res)
    # Internal row ('wgd_internal_1') must be filtered out even inside local Parquet.
    by_id = {g['claim_id']: g for g in res['grant_disclosures']}
    assert 'wgd_internal_1' not in by_id
    assert by_id['wgd_nan_1']['amount_usd'] is None
    assert by_id['wgd_inf_1']['amount_usd'] is None
    assert res['summary']['grant_disclosures_total'] == 4
    assert res['summary']['total_disclosed_usd'] == 12832139.0
    assert [c['claim_id'] for c in res['career_claims']] == ['wcc_emp_1', 'wcc_fid_1', 'wcc_orcid_1']

    # Filter by orcid claim_type (P2-3), disclosure_type, funder, pagination.
    orcid = query_witness_disclosures(claim_type='orcid', local_dir=rel_dir)
    assert [c['claim_id'] for c in orcid['career_claims']] == ['wcc_orcid_1']
    assert orcid['grant_disclosures'] == []

    foreign = query_witness_disclosures(disclosure_type='foreign_gov_payment', local_dir=rel_dir)
    assert [g['claim_id'] for g in foreign['grant_disclosures']] == ['wgd_foreign_1']
    assert foreign['career_claims'] == []

    by_funder = query_witness_disclosures(funder='Indian Health', local_dir=rel_dir)
    assert [g['claim_id'] for g in by_funder['grant_disclosures']] == ['wgd_other_1']

    paged = query_witness_disclosures(witness_key='appearance-1', include='grants', limit=1, offset=0, local_dir=rel_dir)
    assert len(paged['grant_disclosures']) == 1
    assert paged['grant_disclosures_has_more'] is True

    summaries = summarize_witness_profiles(['appearance-1', 'missing-key'], local_dir=rel_dir)
    assert summaries is not None
    assert encoded(summaries)
    assert set(summaries) == {'appearance-1'}
    assert summaries['appearance-1']['grant_disclosures']['total_disclosed_usd'] == 12832139.0
    assert summaries['appearance-1']['career_claims']['count'] == 3


def test_http_bridge_preflight_blocks_redirects_traversal_and_enforces_cache_isolation(tmp_path):
    clear_witness_profiles_cache()
    serve_root = tmp_path / 'serve'
    _write_fixture_release(serve_root / 'v1', include_internal_file=True)
    cache_dir = tmp_path / 'cache'

    # Trap server: if a cross-host redirect ever fires a network request, trap_hits becomes non-empty.
    trap_hits: list[str] = []

    class TrapHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            trap_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'trapped')

        def log_message(self, format, *args):
            pass

    trap_server = HTTPServer(('127.0.0.1', 0), TrapHandler)
    threading.Thread(target=trap_server.serve_forever, daemon=True).start()

    # Dynamic main server supporting valid serving, HTTP 503 outage, poisoned pointer, and redirects.
    mode = {'kind': 'valid', 'redirect_target': ''}
    seen: list[str] = []

    class MainHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if mode['kind'] == '503':
                self.send_response(503)
                self.end_headers()
                return
            if mode['kind'] == 'redirect':
                self.send_response(302)
                self.send_header('Location', mode['redirect_target'])
                self.end_headers()
                return
            if mode['kind'] == 'poisoned_pii' and self.path.endswith('current.json'):
                bad = json.loads((serve_root / 'v1' / 'current.json').read_text(encoding='utf-8'))
                bad['pii_audit'] = {'passed': False, 'pii_leaks_total': 3}
                body = json.dumps(bad).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            rel = self.path.lstrip('/')
            target = (serve_root / rel).resolve()
            if not target.is_relative_to(serve_root.resolve()) or not target.is_file():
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

    server = HTTPServer(('127.0.0.1', 0), MainHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url_v1 = f'http://127.0.0.1:{server.server_port}/v1/current.json'
    url_v2 = f'http://127.0.0.1:{server.server_port}/v2/current.json'

    try:
        # 1. Valid fetch populates disk cache bound strictly to url_v1.
        first = query_witness_disclosures(witness_key='appearance-1', pointer_url=url_v1, cache_dir=cache_dir)
        assert first['status'] == 'ok' and first['available'] is True
        assert first['summary']['grant_disclosures_total'] == 2
        assert all('internal_dedupe_signals' not in path for path in seen)
        assert len(seen) == 3

        # 2. Memory cache hit -> zero extra HTTP requests.
        second = query_witness_disclosures(witness_key='appearance-2', pointer_url=url_v1, cache_dir=cache_dir)
        assert second['status'] == 'ok' and len(seen) == 3

        # 3. P1-2: Security/PII failure on live server MUST NOT fall back to stale cache!
        clear_witness_profiles_cache()
        mode['kind'] = 'poisoned_pii'
        poisoned = query_witness_disclosures(witness_key='appearance-1', pointer_url=url_v1, cache_dir=cache_dir)
        assert poisoned['status'] == 'unavailable' and poisoned['available'] is False

        # 4. P1-1: Pre-flight redirect SSRF, scheme change, traversal, and prefix escape are blocked
        #    WITHOUT contacting the trap server and WITHOUT falling back to stale cache!
        for bad_loc in (
            f'http://127.0.0.1:{trap_server.server_port}/trap',
            f'https://127.0.0.1:{server.server_port}/v1/current.json',
            '../outside/current.json',
            '/outside/current.json',
            f'http://127.0.0.1:{server.server_port}/v1/current.json?leak=1',
        ):
            clear_witness_profiles_cache()
            mode['kind'] = 'redirect'
            mode['redirect_target'] = bad_loc
            blocked = query_witness_disclosures(witness_key='appearance-1', pointer_url=url_v1, cache_dir=cache_dir)
            assert blocked['status'] == 'unavailable' and blocked['available'] is False, bad_loc
        assert trap_hits == [], f'Pre-flight redirect handler failed; trap server was hit: {trap_hits}'

        # 5. P1-2: Transient HTTP 503 outage on url_v1 DOES fall back cleanly to url_v1's verified disk cache.
        clear_witness_profiles_cache()
        mode['kind'] = '503'
        stale_v1 = query_witness_disclosures(witness_key='appearance-1', pointer_url=url_v1, cache_dir=cache_dir)
        assert stale_v1['status'] == 'ok' and stale_v1['available'] is True
        assert stale_v1.get('stale_cache') is True

        # 6. P1-2: Different pointer URL (url_v2) sharing the same cache_dir MUST NOT receive url_v1's cached data!
        clear_witness_profiles_cache()
        stale_v2 = query_witness_disclosures(witness_key='appearance-1', pointer_url=url_v2, cache_dir=cache_dir)
        assert stale_v2['status'] == 'unavailable' and stale_v2['available'] is False
    finally:
        server.shutdown()
        server.server_close()
        trap_server.shutdown()
        trap_server.server_close()


def test_bridge_rejects_bad_urls_pii_bytes_symlinks_and_degrades_gracefully(tmp_path, monkeypatch):
    import congressional_explorer_mcp.witness_profiles_bridge as bridge_mod

    clear_witness_profiles_cache()

    # P1-1: URL validator rejects traversal, percent-encoded traversal, backslashes, query/fragment, creds, HTTP remote.
    for bad_url in (
        'http://data.spicygov.ai/congressional-tech/witness-profiles/current.json',
        'https://user:pass@data.spicygov.ai/congressional-tech/witness-profiles/current.json',
        'https://data.spicygov.ai/congressional-tech/witness-profiles/../secret/current.json',
        'https://data.spicygov.ai/congressional-tech/witness-profiles/%2e%2e/secret/current.json',
        'https://data.spicygov.ai/congressional-tech\\secret/current.json',
        'https://data.spicygov.ai/congressional-tech/%5csecret/current.json',
        'https://data.spicygov.ai/congressional-tech/witness-profiles/current.json?a=1',
        'https://data.spicygov.ai/congressional-tech/witness-profiles/current.json#frag',
    ):
        with pytest.raises(ValueError):
            _validate_http_url(bad_url)

    # Non-public audience
    d1 = tmp_path / 'bad_audience'
    _write_fixture_release(d1, pointer_overrides={'audience': 'internal'})
    assert query_witness_disclosures(witness_key='appearance-1', local_dir=d1)['status'] == 'unavailable'

    # P2-2: Failed pii_audit OR omitted pii_leaks_total rejected
    for bad_pii in (
        {'passed': False, 'pii_leaks_total': 1},
        {'passed': True},
        {'passed': True, 'pii_leaks_total': None},
    ):
        dp = tmp_path / f'bad_pii_{abs(hash(json.dumps(bad_pii, sort_keys=True)))}'
        _write_fixture_release(dp, pointer_overrides={'pii_audit': bad_pii})
        assert query_witness_disclosures(witness_key='appearance-1', local_dir=dp)['status'] == 'unavailable'

    # P2-1: bytes <= 0 rejected unconditionally
    d_zero = tmp_path / 'zero_bytes'
    ptr_zero = _write_fixture_release(d_zero)
    ptr_zero['files']['witness_grant_disclosures.parquet']['bytes'] = 0
    (d_zero / 'current.json').write_text(json.dumps(ptr_zero), encoding='utf-8')
    assert query_witness_disclosures(witness_key='appearance-1', local_dir=d_zero)['status'] == 'unavailable'

    # SHA-256 tamper
    d3 = tmp_path / 'tampered'
    _write_fixture_release(d3)
    (d3 / 'witness_grant_disclosures.parquet').write_bytes(b'corrupted-bytes')
    assert query_witness_disclosures(witness_key='appearance-1', local_dir=d3)['status'] == 'unavailable'

    # P1-1: base_url escaping pointer parent prefix or downgrading scheme rejected
    d_sub = tmp_path / 'prefix_serve'
    for idx, bad_base in enumerate((
        'https://evil.example/releases/bad/',
        'http://127.0.0.1:{port}/other-prefix/',
        'http://127.0.0.1:{port}/sub/../other/',
        'http://127.0.0.1:{port}/sub/%2e%2e/other/',
        'https://127.0.0.1:{port}/sub/releases/',
    )):
        sub = d_sub / f'case{idx}' / 'sub'
        _write_fixture_release(sub)
        server, _seen = _start_static_server(d_sub / f'case{idx}')
        try:
            ptr = json.loads((sub / 'current.json').read_text(encoding='utf-8'))
            ptr['base_url'] = bad_base.format(port=server.server_port)
            (sub / 'current.json').write_text(json.dumps(ptr), encoding='utf-8')
            res = query_witness_disclosures(
                witness_key='appearance-1',
                pointer_url=f'http://127.0.0.1:{server.server_port}/sub/current.json',
                cache_dir=tmp_path / f'c_base_{idx}',
            )
            assert res['status'] == 'unavailable' and res['available'] is False, bad_base
        finally:
            server.shutdown()
            server.server_close()

    # P1-2: Symlink cache_dir and symlink objects dir are rejected
    real_cache = tmp_path / 'real_cache'
    real_cache.mkdir()
    sym_cache = tmp_path / 'sym_cache'
    sym_cache.symlink_to(real_cache)
    with pytest.raises(ValueError, match='symlink'):
        _resolve_cache_dir(sym_cache)

    # P1-2: Default temp cache dir is user-scoped with 0o700 permissions
    monkeypatch.delenv('CONGRESSIONAL_WITNESS_PROFILES_CACHE_DIR', raising=False)
    default_dir, is_default = _resolve_cache_dir(None)
    assert is_default is True
    if hasattr(os, 'getuid'):
        assert default_dir.name.endswith(f'-{os.getuid()}')

    # Network disabled / unreachable remote degrades cleanly without throwing
    def _fail_network(*args, **kwargs):
        raise RuntimeError('Network access is disabled')

    monkeypatch.setattr(bridge_mod, '_open_http_request', _fail_network)
    r_net = query_witness_disclosures(
        witness_key='appearance-1',
        pointer_url='https://data.spicygov.ai/congressional-tech/witness-profiles/current.json',
        cache_dir=tmp_path / 'c_net',
    )
    assert r_net['status'] == 'unavailable' and r_net['available'] is False
    assert r_net['grant_disclosures'] == []
    assert r_net['career_claims'] == []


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

            # 1b. P2-3: claim_type='orcid' accepted through MCP Pydantic schema
            by_orcid = (await client.call_tool('get_witness_disclosures', {'query': {'claim_type': 'orcid'}})).data
            assert by_orcid['status'] == 'ok'
            assert [c['claim_id'] for c in by_orcid['career_claims']] == ['wcc_orcid_1']

            # 2. Focused tool by CT org_id (resolves all appearances for the organization)
            by_org = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'e5b88f10d3d5a5ea'}})).data
            assert by_org['status'] == 'ok'
            assert by_org['entity_resolution']['source'] == 'archive:organizations'
            assert {'appearance-1', 'appearance-2'} <= set(by_org['entity_resolution']['witness_keys'])
            assert by_org['summary']['grant_disclosures_total'] == 3
            assert by_org['summary']['career_claims_total'] == 4

            # 2b. Focused tool by CT person_key
            by_person = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'aa11bb22cc33dd44'}})).data
            assert by_person['status'] == 'ok'
            assert by_person['entity_resolution']['source'] == 'archive:people'
            assert by_person['summary']['grant_disclosures_total'] >= 2

            # 3. Focused tool by SpicyEntities entity_id
            by_se = (await client.call_tool('get_witness_disclosures', {'query': {'entity_id': 'person:deadbeef12345678'}})).data
            assert by_se['status'] == 'ok'
            assert by_se['entity_resolution']['source'] == 'spicyentities'
            assert by_se['summary']['career_claims_total'] == 3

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
            assert w_row['career_claims']['count'] == 3
            assert w_row['career_claims']['organizations'] == ['Transit Lab', 'Scientific Advisory Committee', 'ORCID']

            p_ent = (await client.call_tool('get_entity', {'query': {'table': 'people', 'id': 'aa11bb22cc33dd44'}})).data
            p_row = p_ent['rows'][0]
            assert p_row['grant_disclosures']['count'] >= 2
            assert p_row['career_claims']['count'] >= 3

            # 7. get_hearing_bundle enriched with compact summaries (no items bloat)
            bundle = (await client.call_tool('get_hearing_bundle', {'event_id': 335321, 'include': ['witnesses']})).data
            by_key = {r['witness_key']: r for r in bundle['sections']['witnesses']['rows']}
            assert by_key['appearance-1']['grant_disclosures']['count'] == 2
            assert 'items' not in by_key['appearance-1']['grant_disclosures']
            assert by_key['appearance-1']['career_claims']['count'] == 3

            # 8. When profiles source is unavailable, get_entity and get_hearing_bundle work untouched
            monkeypatch.setenv('CONGRESSIONAL_WITNESS_PROFILES_DIR', str(tmp_path / 'does-not-exist'))
            clear_witness_profiles_cache()
            w_offline = (await client.call_tool('get_entity', {'query': {'table': 'witnesses', 'id': 'appearance-1'}})).data
            assert 'grant_disclosures' not in w_offline['rows'][0]
            assert 'career_claims' not in w_offline['rows'][0]

    asyncio.run(run())


def test_witness_profiles_bridge_returns_and_filters_spicyentities_org_links(selection, tmp_path, monkeypatch):
    clear_witness_profiles_cache()

    # 1. Legacy release without spicyentities_org_id columns decodes cleanly with None and safely returns empty on org: filter
    legacy_dir = tmp_path / 'legacy'
    _write_fixture_release(legacy_dir)
    legacy = query_witness_disclosures(witness_key='appearance-1', local_dir=legacy_dir)
    assert legacy['status'] == 'ok'
    assert legacy['grant_disclosures'][0]['spicyentities_org_id'] is None
    assert legacy['grant_disclosures'][0]['spicyentities_org_match_tier'] is None
    assert legacy['career_claims'][0]['spicyentities_org_id'] is None
    assert legacy['career_claims'][0]['spicyentities_org_match_tier'] is None

    legacy_org = query_witness_disclosures(spicyentities_org_id='org:0000000000000010', local_dir=legacy_dir)
    assert legacy_org['status'] == 'ok'
    assert legacy_org['grant_disclosures'] == []
    assert legacy_org['career_claims'] == []

    # 2. Release WITH J0-3 spicyentities_org_id + spicyentities_org_match_tier returns them and filters via MCP entity_id='org:...'
    linked_dir = tmp_path / 'linked'
    _write_fixture_release(linked_dir)
    grants_path = linked_dir / 'witness_grant_disclosures.parquet'
    career_path = linked_dir / 'witness_career_claims.parquet'
    g_tbl = pq.read_table(grants_path)
    c_tbl = pq.read_table(career_path)

    g_org_ids = ['org:2222222222222222', None, None, None][: g_tbl.num_rows]
    g_tiers = ['authoritative_unique_exact', None, None, None][: g_tbl.num_rows]
    g_tbl = g_tbl.append_column('spicyentities_org_id', pa.array(g_org_ids, type=pa.string()))
    g_tbl = g_tbl.append_column('spicyentities_org_match_tier', pa.array(g_tiers, type=pa.string()))
    pq.write_table(g_tbl, grants_path)

    c_org_ids = ['org:2222222222222222', None, None, None, None][: c_tbl.num_rows]
    c_tiers = ['federal_agency_exact', None, None, None, None][: c_tbl.num_rows]
    c_tbl = c_tbl.append_column('spicyentities_org_id', pa.array(c_org_ids, type=pa.string()))
    c_tbl = c_tbl.append_column('spicyentities_org_match_tier', pa.array(c_tiers, type=pa.string()))
    pq.write_table(c_tbl, career_path)

    # Update current.json SHA-256 and byte sizes after appending J0-3 columns
    pointer_path = linked_dir / 'current.json'
    pointer = json.loads(pointer_path.read_text(encoding='utf-8'))
    for fname, p in (('witness_grant_disclosures.parquet', grants_path), ('witness_career_claims.parquet', career_path)):
        raw = p.read_bytes()
        pointer['files'][fname]['bytes'] = len(raw)
        pointer['files'][fname]['sha256'] = sha256(raw).hexdigest()
    pointer_path.write_text(json.dumps(pointer), encoding='utf-8')

    monkeypatch.setenv('CONGRESSIONAL_WITNESS_PROFILES_DIR', str(linked_dir))
    clear_witness_profiles_cache()

    summaries = summarize_witness_profiles(['appearance-1'], local_dir=linked_dir)
    assert summaries is not None
    assert summaries['appearance-1']['grant_disclosures']['items'][0]['spicyentities_org_id'] == 'org:2222222222222222'
    assert summaries['appearance-1']['grant_disclosures']['items'][0]['spicyentities_org_match_tier'] == 'authoritative_unique_exact'
    assert any(
        c['spicyentities_org_id'] == 'org:2222222222222222' and c['spicyentities_org_match_tier'] == 'federal_agency_exact'
        for c in summaries['appearance-1']['career_claims']['items']
    )

    server = create_server(selection)

    async def run_org_query():
        async with Client(server) as client:
            return (await client.call_tool('get_witness_disclosures', {
                'query': {'entity_id': 'org:2222222222222222'}
            })).data

    by_se_org = asyncio.run(run_org_query())
    assert by_se_org['status'] == 'ok' and by_se_org['available'] is True
    assert by_se_org['entity_resolution'] == {
        'entity_id': 'org:2222222222222222',
        'source': 'spicyentities',
        'spicyentities_org_id': 'org:2222222222222222',
    }
    assert by_se_org['summary']['grant_disclosures_total'] == 1
    assert by_se_org['summary']['career_claims_total'] == 1
    assert by_se_org['grant_disclosures'][0]['spicyentities_org_id'] == 'org:2222222222222222'
    assert by_se_org['career_claims'][0]['spicyentities_org_id'] == 'org:2222222222222222'


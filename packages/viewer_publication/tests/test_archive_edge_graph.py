"""Tests for deterministic CT edge-graph pack builder (`csr-v2` + `FSGX0001` + `FSMA0001` + binary `FSEK0002`)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication.archive_ddk_sidecar import _LOOKUP_KEYS
from viewer_publication.archive_edge_graph import (
    ATTR_ASSERTED,
    ATTR_INVERSE,
    CONDUIT_CHAMBER,
    CONDUIT_STATE,
    CSR_DIR_V2_STRUCT,
    CSR_RECORD_STRUCT,
    EDGE_FLAG_REPRINT_LINK,
    EDGE_GRAPH_TABLES,
    Predicate,
    assert_lookup_key_tables,
    build_edge_graph,
    build_exact_key_shard_manifest,
    compact_exact_key,
    crc32c,
    encode_csr_v2_bytes,
    encode_fsma_bytes,
    exact_key_shard_id,
    export_edge_graph,
    export_edge_graph_from_release,
    find_paths,
    main as edge_graph_main,
    parse_fsgx_header,
    parse_fsma_bytes,
    traverse_neighbors,
)

_FAST_SEARCH_ROOT = Path.home() / 'Work' / 'fast-silicon' / 'packages' / 'fast-search'
_FAST_SEARCH_SRC = _FAST_SEARCH_ROOT / 'src'
_MACRO_ROUTES_MJS = _FAST_SEARCH_ROOT / 'examples' / 'cloudflare-worker' / 'macro_routes.mjs'


def _sample_tables() -> dict[str, list[dict]]:
    return {
        'members': [
            {'bioguide_id': 'M000001', 'terms': [{'state': 'CA', 'start': '2023-01-03', 'end': '2025-01-03'}]},
            {'bioguide_id': 'M000002', 'terms': [{'state': 'CA', 'start': '2023-01-03', 'end': '2025-01-03'}]},
        ],
        'people': [
            {'person_key': 'p1', 'bioguide_id': 'M000001'},
        ],
        'witnesses': [
            {'witness_key': 'w1', 'event_id': '118001', 'person_key': 'p1', 'matched_bioguide_id': 'M000002', 'last_listed_on': '2024-03-01'},
        ],
        'organizations': [
            {'org_id': 'orgA', 'parent_org_id': 'orgB', 'has_conflict': False},
            {'org_id': 'orgB', 'parent_org_id': 'orgA', 'has_conflict': True},  # planted cycle
        ],
        'organization_ids': [
            {'org_id': 'orgA', 'scheme': 'EIN', 'value': '12-3456789'},
        ],
        'witness_organizations': [
            {'witness_key': 'w1', 'org_id': 'orgA'},
        ],
        'meetings': [
            {'event_id': '118001', 'meeting_date': '2024-03-01', 'chamber': 'House', 'committees': [{'system_code': 'hsag00'}], 'subject_keys': ['118-hr-1', '118-pn-42']},
        ],
        'bills': [
            {
                'bill_id': '118-hr-1',
                'sponsor_bioguide_id': 'M000001',
                'introduced': '2023-02-01',
                'committees': ['hsag00'],
                'related_bills': [{'bill_id': '118-s-1', 'relationship_types': [{'type': 'Identical bill'}]}],
            },
            {'bill_id': '118-s-1', 'sponsor_bioguide_id': 'M000002', 'introduced': '2023-02-02', 'committees': []},
        ],
        'nominations': [
            {'nomination_id': '118-pn-42', 'received': '2024-01-10', 'committees': ['ssfr00']},
        ],
        'committees': [
            {'system_code': 'hsag00', 'chamber': 'House', 'parent_system_code': None},
            {'system_code': 'ssfr00', 'chamber': 'Senate', 'parent_system_code': None},
        ],
        'rosters': [
            {'congress': 118, 'system_code': 'hsag00', 'bioguide_id': 'M000001'},
        ],
        'roll_call_votes': [
            {'vote_id': '118-h-10', 'chamber': 'House', 'vote_day': '2024-04-01', 'bill_id': '118-hr-1'},
        ],
        'member_votes': [
            {'vote_id': '118-h-10', 'member_key': 'M000001', 'bioguide_id': 'M000001', 'state': 'CA'},
        ],
        'detail': [
            {
                'link_key': 'd1',
                'document_date': '2024-03-01',
                'package_id': 'CHRG-118hhrg99999',
                'version_keys': ['v-shared'],
                'meeting_keys': ['118001'],
                'measure_keys': ['118-hr-1'],
                'committee_keys': ['hsag00'],
                'bioguide_ids': ['M000001'],
                'witness_keys': ['w1'],
                'cited_reference': ['public_law:117-58', 'bill_number:118-s-1'],
            },
            {
                'link_key': 'd2',
                'document_date': '2024-03-02',
                'package_id': 'CHRG-118hhrg99999',
                'version_keys': ['v-shared'],
                'meeting_keys': ['118001'],
                'measure_keys': [],
                'committee_keys': [],
                'bioguide_ids': [],
                'witness_keys': [],
            },
        ],
    }


def test_crc32c_and_compact_key_parity():
    assert crc32c(b'123456789') == 0xE3069283
    assert compact_exact_key('H.R. 1 — 118th!') == 'hr1118th'
    assert compact_exact_key('Straße') == 'strasse'
    assert exact_key_shard_id(compact_exact_key('members:M000001'), 4) in range(4)
    with pytest.raises(ValueError, match='power of 2'):
        exact_key_shard_id('abc', 3)


def test_reuses_all_13_canonical_lookup_keys_tables():
    tables = assert_lookup_key_tables(_LOOKUP_KEYS)
    assert len(tables) == 13
    assert tables == EDGE_GRAPH_TABLES
    with pytest.raises(ValueError, match='missing required edge-graph tables'):
        assert_lookup_key_tables([entry for entry in _LOOKUP_KEYS if entry['dataset'] != 'rosters'])


def test_build_and_export_round_trip_with_wire_invariants(tmp_path):
    release_id = 'a' * 64
    graph = build_edge_graph(
        _sample_tables(),
        release_id=release_id,
        cited_authorities=[{'link_key': 'd2', 'cited_reference': 'cfr:40-50'}],
    )
    # Real CT `related_bills.relationship_types: [{'type': 'Identical bill'}]` flags reprint edge!
    assert graph.reprint_edge_count >= 2
    assert graph.cited_authority_edge_count == 3
    assert graph.conduit_node_count == 3
    assert len(graph.quarantined_edge_indices) == 2
    hr1 = graph.node_keys.index('bills:118-hr-1')
    s1 = graph.node_keys.index('bills:118-s-1')
    assert any(
        e.source == hr1 and e.target == s1 and (e.edge_flags & EDGE_FLAG_REPRINT_LINK)
        for e in graph.edges
    )

    # Verify csr-v2 wire layout and strict inverse polarity (`ATTR_ASSERTED == 0` on inverse half)
    csr_bytes, csr_meta = encode_csr_v2_bytes(graph)
    nodes, edges = csr_meta['nodes'], csr_meta['edges']
    dir_bytes = (nodes + 1) * CSR_DIR_V2_STRUCT.size
    stride = dir_bytes + edges * CSR_RECORD_STRUCT.size
    assert len(csr_bytes) == 2 * stride
    for inv_idx in (0, 1):
        base = inv_idx * stride
        last_off, _, _ = CSR_DIR_V2_STRUCT.unpack_from(csr_bytes, base + nodes * CSR_DIR_V2_STRUCT.size)
        assert last_off == edges
        for rec_i in range(edges):
            target, attrs, _, _, _, quarantined = CSR_RECORD_STRUCT.unpack_from(csr_bytes, base + dir_bytes + rec_i * 33)
            assert 0 <= target < nodes
            assert quarantined in (0, 1)
            assert bool(attrs & ATTR_INVERSE) == bool(inv_idx)
            if inv_idx == 1:
                assert not (attrs & ATTR_ASSERTED)

    # Export twice and assert byte-identical determinism across all artifacts
    out1 = tmp_path / 'run1'
    out2 = tmp_path / 'run2'
    m1 = export_edge_graph(graph, out1, shard_count=4)
    m2 = export_edge_graph(graph, out2, shard_count=4)
    assert m1 == m2
    for name in ('graph.bin', 'graph.meta.json', 'graph.fsgx', 'graph.fsma', 'exact_keys_manifest.json', 'edges.jsonl', 'nodes.jsonl'):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()

    # Validate FSGX0001 header, CRC32C, conduit hub classes, and EDGE_FLAG_REPRINT_LINK
    fsgx = (out1 / 'graph.fsgx').read_bytes()
    hdr = parse_fsgx_header(fsgx)
    assert hdr['audienceScope'] == 'public'
    assert hdr['halfEdges'] == 2 * edges
    hub_sec = hdr['sections']['node_hub_class_u8']
    hub_bytes = fsgx[hub_sec['offset']:hub_sec['offset'] + hub_sec['byteLength']]
    assert hub_bytes[graph.node_keys.index('state:CA')] == CONDUIT_STATE
    assert hub_bytes[graph.node_keys.index('chamber:house')] == CONDUIT_CHAMBER
    flags_sec = hdr['sections']['edge_flags_u8']
    flags_bytes = fsgx[flags_sec['offset']:flags_sec['offset'] + flags_sec['byteLength']]
    assert sum(1 for b in flags_bytes if b & EDGE_FLAG_REPRINT_LINK) == 2 * graph.reprint_edge_count

    # Negative controls: tampered CRC32C and enclave_private FSGX/FSMA refusal
    tampered = bytearray(fsgx)
    tampered[-1] ^= 0xFF
    with pytest.raises(ValueError, match='CRC32C mismatch'):
        parse_fsgx_header(tampered)
    private_dir = tmp_path / 'priv'
    export_edge_graph(graph, private_dir, audience_scope='enclave_private', compress_fsma=True)
    with pytest.raises(PermissionError, match='enclave_private'):
        parse_fsgx_header((private_dir / 'graph.fsgx').read_bytes())
    with pytest.raises(PermissionError, match='enclave_private'):
        parse_fsma_bytes((private_dir / 'graph.fsma').read_bytes())

    # FSMA0001 exact STPGC beta_1 invariance + zlib round-trip
    fsma_plain = parse_fsma_bytes((out1 / 'graph.fsma').read_bytes())
    stpgc = fsma_plain['meta']['stpgc']
    assert stpgc['beta1_full'] == stpgc['beta1_2core'] == stpgc['beta1_quotient']
    assert stpgc['beta1_full'] >= 0
    assert not fsma_plain['compressed']
    fsma_zlib = parse_fsma_bytes(encode_fsma_bytes(graph, compress=True))
    assert fsma_zlib['compressed']
    assert fsma_zlib['supernodes'] == fsma_plain['supernodes']

    # True binary FSEK0002 shard manifest checks (4096 B FSP2 slotted pages)
    ek_manifest, shard_blobs = build_exact_key_shard_manifest(graph, shard_count=4)
    assert ek_manifest['hashAlgorithm'] == 'sha256_compact_be_u32_mod'
    assert ek_manifest['shardCount'] == 4
    for shard in ek_manifest['shards']:
        meta_url = shard['assets']['exactKeysV2Meta']['url']
        pages_url = shard['assets']['exactKeysV2Pages']['url']
        meta_b = shard_blobs[shard['shardId']][meta_url]
        pages_b = shard_blobs[shard['shardId']][pages_url]
        assert meta_b[:8] == b'FSEK0002'
        assert pages_b[:4] == b'FSP2'
        assert len(pages_b) % 4096 == 0


@pytest.mark.skipif(not _MACRO_ROUTES_MJS.is_file() or shutil.which('node') is None, reason='fast-search or node unavailable')
def test_fsma_and_fsek2_cross_engine_parity_with_fast_search(tmp_path):
    graph = build_edge_graph(_sample_tables(), release_id='d' * 64)
    export_edge_graph(graph, tmp_path, shard_count=4)

    # 1. Parse exported graph.fsma directly via fast-search macro_routes.mjs::parseFsmaBytesJs()
    script = (
        f"import fs from 'node:fs';"
        f"import {{ parseFsmaBytesJs }} from {_MACRO_ROUTES_MJS.as_uri()!r};"
        f"const bytes = new Uint8Array(fs.readFileSync({str(tmp_path / 'graph.fsma')!r}));"
        f"const parsed = await parseFsmaBytesJs(bytes);"
        f"console.log(JSON.stringify({{ nodes: parsed.nodes, stpgc: parsed.stpgc }}));"
    )
    res = subprocess.run(['node', '--input-type=module', '-e', script], check=True, capture_output=True, text=True)
    out = json.loads(res.stdout.strip())
    assert out['nodes'] == len(graph.node_keys)
    assert out['stpgc']['beta1_full'] == out['stpgc']['beta1_2core'] == out['stpgc']['beta1_quotient']

    # 2. Open exported binary FSEK0002 shard directly via fast_search.exact_fsek2.MmapExactKeyV2Index
    ek_manifest = json.loads((tmp_path / 'exact_keys_manifest.json').read_text())
    target_shard = ek_manifest['shards'][0]
    meta_path = tmp_path / target_shard['assets']['exactKeysV2Meta']['url']
    pages_path = tmp_path / target_shard['assets']['exactKeysV2Pages']['url']
    env = {**os.environ, 'PYTHONPATH': str(_FAST_SEARCH_SRC)}
    py_code = (
        'import json, sys; from pathlib import Path; '
        'from fast_search.exact_fsek2 import MmapExactKeyV2Index; '
        'idx = MmapExactKeyV2Index.open(Path(sys.argv[1]), verify_sha256=True, verify_page_crc=True); '
        'print(json.dumps({"num_docs": idx.num_docs, "num_pages": idx.num_pages})); idx.close()'
    )
    py_res = subprocess.run([sys.executable, '-c', py_code, str(meta_path)], env=env, check=True, capture_output=True, text=True)
    fsek_info = json.loads(py_res.stdout.strip())
    assert fsek_info['num_docs'] == len(graph.node_keys)
    assert fsek_info['num_pages'] >= 1


def test_dedup_edges_preserves_conflict_regardless_of_arrival_order():
    base_org = {'org_id': 'orgX', 'parent_org_id': 'orgY'}
    t1 = {**{k: [] for k in EDGE_GRAPH_TABLES}, 'organizations': [{**base_org, 'has_conflict': False}, {**base_org, 'has_conflict': True}]}
    t2 = {**{k: [] for k in EDGE_GRAPH_TABLES}, 'organizations': [{**base_org, 'has_conflict': True}, {**base_org, 'has_conflict': False}]}
    g1 = build_edge_graph(t1, release_id='e' * 64)
    g2 = build_edge_graph(t2, release_id='e' * 64)
    assert g1.edges == g2.edges
    assert len(g1.edges) == 1
    assert g1.edges[0].conflict is True
    assert g1.edges[0].provenance == 'ASSERTED'


def test_planted_negative_controls_cycle_hub_cap_conduit_and_inverse():
    graph = build_edge_graph(_sample_tables(), release_id='b' * 64)
    idx_of = graph.node_keys.index

    org_a = idx_of('organizations:orgA')
    org_nbrs = traverse_neighbors(graph, org_a, include_quarantined=False)
    assert all(n['predicate'] != Predicate.ORG_PARENT.name for n in org_nbrs['neighbors'])
    org_all = traverse_neighbors(graph, org_a, include_quarantined=True)
    assert any(n['predicate'] == Predicate.ORG_PARENT.name and n['quarantined'] for n in org_all['neighbors'])
    assert any(n['direction'] == 'inverse' and not n['asserted'] for n in org_all['neighbors'])

    hub = idx_of('members:M000001')
    capped = traverse_neighbors(graph, hub, max_hub_degree=2)
    assert capped['truncated'] is True
    assert capped['total_degree'] > 2
    assert capped['returned_count'] == 2

    cited_target = idx_of('authority:public_law:117-58')
    inv = traverse_neighbors(graph, cited_target, direction='inverse')
    assert len(inv['neighbors']) == 1
    assert inv['neighbors'][0]['direction'] == 'inverse'
    assert inv['neighbors'][0]['asserted'] is False
    assert inv['neighbors'][0]['provenance'] == 'DERIVED'

    m2 = idx_of('members:M000002')
    blocked = find_paths(graph, hub, m2, max_hops=2, block_conduit_transit=True)
    assert blocked['paths'] == []
    assert blocked['conduit_blocked'] >= 1
    allowed = find_paths(graph, hub, m2, max_hops=2, block_conduit_transit=False)
    assert any(idx_of('state:CA') in p for p in allowed['paths'])

    d1, d2 = idx_of('detail:d1'), idx_of('detail:d2')
    assert [d1, d2] in find_paths(graph, d1, d2, max_hops=1, exclude_reprints=False)['paths']
    assert find_paths(graph, d1, d2, max_hops=1, exclude_reprints=True)['paths'] == []


def test_export_edge_graph_from_parquet_release_and_cli_cited_authorities(tmp_path, monkeypatch):
    release_dir = tmp_path / 'release'
    release_dir.mkdir()
    for name, rows in _sample_tables().items():
        if name == 'detail':
            pq.write_table(pa.Table.from_pylist([{k: v for k, v in r.items() if k != 'cited_reference'} for r in rows]), release_dir / f'{name}.parquet')
        else:
            pq.write_table(pa.Table.from_pylist(rows), release_dir / f'{name}.parquet')
    out_dir = tmp_path / 'edge_out'
    manifest = export_edge_graph_from_release(release_dir, release_id='c' * 64, out_dir=out_dir, shard_count=2)
    assert manifest['format'] == 'ct-edge-graph/v1'
    assert json.loads((out_dir / 'edge_graph_manifest.json').read_text())['nodes'] == manifest['nodes']

    cited_path = tmp_path / 'cited.jsonl'
    cited_path.write_text(json.dumps({'link_key': 'd2', 'cited_reference': 'cfr:40-50'}) + '\n', encoding='utf-8')
    cli_out = tmp_path / 'cli_out'
    monkeypatch.setattr(sys, 'argv', [
        'archive_edge_graph', '--release-dir', str(release_dir), '--release-id', 'c' * 64,
        '--out-dir', str(cli_out), '--shards', '2', '--cited-authorities', str(cited_path),
    ])
    edge_graph_main()
    assert json.loads((cli_out / 'edge_graph_manifest.json').read_text())['citedAuthorityEdges'] == 1

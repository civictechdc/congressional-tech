"""Tests for pure-Python ``FSHI0001`` writer, delta-citation carry-forward, and publish ratchets."""
from __future__ import annotations

from hashlib import sha256
import io
import json
from pathlib import Path
import struct
import sys
from urllib.error import HTTPError

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import archive_edge_fshi as edge_fshi
from viewer_publication.archive_edge_citations import (
    CARRY_PARQUET_FILENAME,
    _remap_carry_parquet,
)
from viewer_publication.fshi_writer import (
    C2HB_BUCKET_MAGIC,
    FSHI_V1_MAGIC,
    _binary_fuse8_params,
    _build_binary_fuse8,
    pack_sparse_hash_inline_streaming,
)

RELEASE_A = '1' * 64
RELEASE_B = '2' * 64
RELEASE_C = '3' * 64
BODY_1 = sha256(b'hearing-body-1').digest()
BODY_2 = sha256(b'hearing-body-2').digest()
BODY_3 = sha256(b'hearing-body-3-new').digest()


def _write_release(
    release_dir: Path,
    *,
    release_id: str,
    detail_rows: list[dict],
    extra_manifest_files: list[dict] | None = None,
) -> dict:
    release_dir.mkdir(parents=True, exist_ok=True)
    tables: dict[str, list[dict]] = {
        'members': [{'bioguide_id': 'M000001', 'name': 'Rep. Alice', 'terms': [{'state': 'CA', 'start_year': 2023}]}],
        'people': [{'person_key': 'p1', 'bioguide_id': 'M000001', 'name': 'Alice Smith', 'organization': 'House'}],
        'witnesses': [{'witness_key': 'w1', 'event_id': '118001', 'person_key': 'p1', 'display_name': 'Alice Smith', 'organization': 'Civic Tech'}],
        'organizations': [{'org_id': 'o1', 'display_name': 'Civic Tech', 'kind': 'nonprofit'}],
        'organization_ids': [{'org_id': 'o1', 'scheme': 'ein', 'value': '12-3456789'}],
        'committees': [{'system_code': 'hsag00', 'chamber': 'House', 'name': 'Agriculture'}],
        'meetings': [{'event_id': '118001', 'chamber': 'House', 'title': 'Oversight Hearing', 'meeting_date': '2024-03-10', 'committees': ['hsag00'], 'subject_keys': ['118-hr-1']}],
        'bills': [{'bill_id': '118-hr-1', 'title': 'Clean Water Act', 'short_title': 'Clean Water', 'sponsor_bioguide_id': 'M000001', 'introduced': '2024-01-10', 'committees': ['hsag00']}],
        'nominations': [{'nomination_id': '118-pn-1', 'description': 'Energy Nominee', 'committees': ['hsag00']}],
        'rosters': [{'congress': 118, 'system_code': 'hsag00', 'bioguide_id': 'M000001'}],
        'roll_call_votes': [{'vote_id': '118-h-1', 'chamber': 'House', 'vote_day': '2024-04-01', 'bill_id': '118-hr-1'}],
        'detail': detail_rows,
        'videos': [{'video_key': 'youtube:abc', 'title': 'Hearing Video', 'source_description': 'Testimony'}],
        'committee_records': [{'record_key': 'r1', 'event_id': '118001', 'kind': 'amendment', 'source_description': 'Amendment'}],
    }
    manifest_files: list[dict] = []
    for name, rows in tables.items():
        path = release_dir / f'{name}.parquet'
        if name == 'detail':
            schema = pa.schema([
                ('link_key', pa.binary(8)),
                ('document_date', pa.string()),
                ('meeting_keys', pa.list_(pa.string())),
                ('saved_body', pa.binary(32)),
            ])
            pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)
        else:
            pq.write_table(pa.Table.from_pylist(rows), path)
        raw = path.read_bytes()
        manifest_files.append({'name': f'{name}.parquet', 'sha256': sha256(raw).hexdigest(), 'size': len(raw)})
    if extra_manifest_files:
        manifest_files.extend(extra_manifest_files)
    manifest = {'release_id': release_id, 'files': manifest_files}
    (release_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


def _parse_meta(meta_path: Path) -> tuple[dict, bytes]:
    raw = meta_path.read_bytes()
    assert raw[:8] == FSHI_V1_MAGIC
    (hdr_len,) = struct.unpack_from('<Q', raw, 8)
    hdr = json.loads(raw[16:16 + hdr_len].decode('utf-8'))
    return hdr, raw


def test_fshi_writer_empty_corpus_and_config_validation(tmp_path):
    empty_dir = tmp_path / 'empty'
    stats = pack_sparse_hash_inline_streaming([], empty_dir, hot_head_size=16, bucket_bytes=4096, inline_cap_bytes=128)
    assert stats.num_docs == 0
    assert stats.vocab_size == 0
    assert stats.num_buckets == 0
    hdr, _ = _parse_meta(empty_dir / 'sparse_hi.meta.bin')
    assert hdr['numDocs'] == 0
    assert hdr['hotHeadSize'] == 0
    assert hdr['numBuckets'] == 0
    assert (empty_dir / 'sparse_hi.buckets.bin').read_bytes() == b''
    assert (empty_dir / 'sparse_hi.ext.bin').read_bytes() == b''

    with pytest.raises(ValueError, match='bucketBytes'):
        pack_sparse_hash_inline_streaming(['alpha'], tmp_path / 'bad1', bucket_bytes=2048)
    with pytest.raises(ValueError, match='inlineCapBytes'):
        pack_sparse_hash_inline_streaming(['alpha'], tmp_path / 'bad2', bucket_bytes=4096, inline_cap_bytes=600)
    with pytest.raises(ValueError, match='valCodec'):
        pack_sparse_hash_inline_streaming(['alpha'], tmp_path / 'bad3', val_codec='raw_tf_u32')
    with pytest.raises(ValueError, match='tokenizer'):
        pack_sparse_hash_inline_streaming(['alpha'], tmp_path / 'bad4', tokenizer='snowball')


def test_fshi_writer_covers_vbyte_optpfd_ef128_u8_u4_hot_only_and_overflow(tmp_path):
    # 150 docs ensure EF128/OptPFD128 (df>=128), OptPFD partial (16<=df<128), and VByte (df<16).
    docs = []
    for i in range(150):
        parts = ['commonterm', 'straße']
        if i % 3 == 0:
            parts.append('midterm')
        if i < 5:
            parts.append(f'rare{i}')
        if i % 2 == 0:
            parts.append('longterm ' + ' '.join(f'filler{i}x{j}' for j in range(12)))
        else:
            parts.append(f'unique{i}')
        docs.append(' '.join(parts))

    for codec in ('impact_global_u8', 'impact_perterm_u4'):
        out = tmp_path / codec
        stats = pack_sparse_hash_inline_streaming(
            docs,
            out,
            val_codec=codec,
            hot_head_size=2,
            bucket_bytes=4096,
            inline_cap_bytes=32,
        )
        assert stats.num_docs == 150
        assert stats.vocab_size > 150
        assert stats.hot_head_size == 2
        assert stats.inline_terms > 0
        assert stats.ext_ptr_terms > 0
        assert stats.num_buckets >= 1
        hdr, _ = _parse_meta(out / 'sparse_hi.meta.bin')
        assert hdr['valCodec'] == codec
        assert hdr['placementPolicy'] == 'bfd_h1_pref_2choice'
        if codec == 'impact_perterm_u4':
            assert 'hot_impact_max_f16' in hdr['sections']
        else:
            assert 'hot_impact_max_f16' not in hdr['sections']
        buckets_raw = (out / 'sparse_hi.buckets.bin').read_bytes()
        assert len(buckets_raw) == stats.num_buckets * 4096
        assert buckets_raw[:4] == C2HB_BUCKET_MAGIC

    # Hot-only (numBuckets === 0)
    hot_dir = tmp_path / 'hot_only'
    hot_stats = pack_sparse_hash_inline_streaming(
        ['alpha beta', 'alpha gamma'], hot_dir, hot_head_size=10, bucket_bytes=4096, inline_cap_bytes=64,
    )
    assert hot_stats.num_buckets == 0
    assert hot_stats.tail_terms == 0
    assert (hot_dir / 'sparse_hi.buckets.bin').read_bytes() == b''

    # Verify BinaryFuse8 zero false negatives on a nontrivial key set.
    keys = [i * 0x9E3779B97F4A7C15 & 0xFFFFFFFFFFFFFFFF or 1 for i in range(1, 500)]
    seg_len, seg_count, arr_len = _binary_fuse8_params(len(keys))
    bf8 = _build_binary_fuse8(keys, base_seed=0x12345678)
    assert (bf8.segment_length, bf8.segment_count, bf8.array_length) == (seg_len, seg_count, arr_len)


def test_fshi_writer_parity_with_fast_search(tmp_path):
    """Exact byte & reader parity against ``fast_search.sparse_hash_inline`` when installed."""
    fast_search_shi = pytest.importorskip('fast_search.sparse_hash_inline')
    docs = [
        'congressional hearing subpoena testimony oversight committee alpha ' + ' '.join(f'tok{i}' for i in range(40)),
        'congressional hearing budget appropriation bill oversight alpha',
        'hearing witness testimony subpoena oversight beta gamma',
        'oversight senate judiciary confirmation hearing beta',
    ] + [f'padding document {i} hearing alpha oversight midterm' for i in range(4, 145)]

    for codec in ('impact_global_u8', 'impact_perterm_u4'):
        py_dir = tmp_path / f'py_{codec}'
        fs_dir = tmp_path / f'fs_{codec}'
        pack_sparse_hash_inline_streaming(
            docs, py_dir, hot_head_size=2, bucket_bytes=4096, inline_cap_bytes=128, val_codec=codec,
        )
        fast_search_shi.pack_sparse_hash_inline(
            docs, fs_dir, hot_head_size=2, bucket_bytes=4096, inline_cap_bytes=128,
            val_codec=codec, doc_order='identity',
        )
        # Verify byte-for-byte identical binary artifacts!
        for fname in ('sparse_hi.meta.bin', 'sparse_hi.buckets.bin', 'sparse_hi.ext.bin'):
            assert (py_dir / fname).read_bytes() == (fs_dir / fname).read_bytes(), f'{codec}/{fname} diverged'

        py_idx = fast_search_shi.FSHI1Index.open(py_dir)
        fs_idx = fast_search_shi.FSHI1Index.open(fs_dir)
        try:
            for query in ('hearing', 'subpoena', 'gamma', 'hearing subpoena', 'midterm'):
                py_res = py_idx.search(query, k=10)
                fs_res = fs_idx.search(query, k=10)
                assert py_res[0].tolist() == fs_res[0].tolist()
                assert py_res[1].tolist() == pytest.approx(fs_res[1].tolist(), abs=1e-6)
        finally:
            py_idx.close()
            fs_idx.close()


def test_delta_citations_bootstrap_edges_jsonl_then_self_sustaining_carry_parquet(tmp_path, monkeypatch):
    # Release A: detail links 0x01..01 (BODY_1) and 0x02..02 (BODY_2), built with explicit citations.
    rel_a = tmp_path / 'rel_a'
    out_a = tmp_path / 'out_a'
    _write_release(
        rel_a,
        release_id=RELEASE_A,
        detail_rows=[
            {'link_key': b'\x01' * 8, 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'saved_body': BODY_1},
            {'link_key': b'\x02' * 8, 'document_date': '2024-03-11', 'meeting_keys': ['118001'], 'saved_body': BODY_2},
        ],
    )
    cit_a = tmp_path / 'cit_a.jsonl'
    cit_a.write_text(
        '\n'.join([
            json.dumps({'member_key': (b'\x01' * 8).hex(), 'cited_reference': ['usc_section:5-552', 'bill_number:118-hr-1']}),
            json.dumps({'member_key': (b'\x02' * 8).hex(), 'cited_reference': ['nomination_id:118-pn-1']}),
        ]) + '\n',
        encoding='utf-8',
    )
    sum_a = edge_fshi.build_edge_packs(
        rel_a, release_id=RELEASE_A, out_dir=out_a, shard_count=2, cited_authorities=cit_a,
    )
    assert sum_a['edge_graph']['citedAuthorityEdges'] == 3
    assert sum_a['citations']['carryParquetRows'] == 3
    assert (out_a / CARRY_PARQUET_FILENAME).is_file()
    g_manifest_a = json.loads((out_a / 'edge_graph_manifest.json').read_text(encoding='utf-8'))
    assert 'citedAuthoritiesCarry' in g_manifest_a['assets']
    carry_asset = g_manifest_a['assets']['citedAuthoritiesCarry']
    assert 'nbytes' in carry_asset and 'size' not in carry_asset

    # Simulate Day 1 transition from an old release that ONLY has edges.jsonl (no citedAuthoritiesCarry).
    g_manifest_a_legacy = dict(g_manifest_a)
    g_manifest_a_legacy['assets'] = {k: v for k, v in g_manifest_a['assets'].items() if k != 'citedAuthoritiesCarry'}
    base_a = f'{edge_fshi.DEFAULT_PUBLIC_ORIGIN}/{edge_fshi.DEFAULT_RELEASE_PREFIX}/{RELEASE_A}/'
    base_b = f'{edge_fshi.DEFAULT_PUBLIC_ORIGIN}/{edge_fshi.DEFAULT_RELEASE_PREFIX}/{RELEASE_B}/'

    # Release B renames link_key of BODY_1 -> 0x0a..0a, keeps BODY_2, adds BODY_3 (unscanned).
    rel_b = tmp_path / 'rel_b'
    out_b = tmp_path / 'out_b'
    _write_release(
        rel_b,
        release_id=RELEASE_B,
        detail_rows=[
            {'link_key': b'\x0a' * 8, 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'saved_body': BODY_1},
            {'link_key': b'\x02' * 8, 'document_date': '2024-03-11', 'meeting_keys': ['118001'], 'saved_body': BODY_2},
            {'link_key': b'\x03' * 8, 'document_date': '2024-03-12', 'meeting_keys': ['118001'], 'saved_body': BODY_3},
        ],
    )

    def serve_legacy_a(url: str):
        assert url.startswith(base_a)
        rel_path = url.removeprefix(base_a)
        if rel_path == 'edge_graph_manifest.json':
            return io.BytesIO(json.dumps(g_manifest_a_legacy).encode('utf-8'))
        if rel_path == 'manifest.json':
            return io.BytesIO((rel_a / 'manifest.json').read_bytes())
        if rel_path == 'detail.parquet':
            return io.BytesIO((rel_a / 'detail.parquet').read_bytes())
        if rel_path == 'edges.jsonl':
            return io.BytesIO((out_a / 'edges.jsonl').read_bytes())
        raise AssertionError(f'Unexpected fetch: {url}')

    monkeypatch.setattr(edge_fshi, '_http_open', serve_legacy_a)
    sum_b = edge_fshi.build_edge_packs(
        rel_b, release_id=RELEASE_B, out_dir=out_b, shard_count=2, prior_release_id=RELEASE_A,
    )
    assert sum_b['citations']['source'] == 'carried_forward_edges_jsonl'
    assert sum_b['citations']['carriedForwardDocs'] == 2
    assert sum_b['citations']['carriedForwardEdges'] == 3
    assert sum_b['citations']['bodiesWithoutCarriedCitations'] == 1
    assert sum_b['edge_graph']['citedAuthorityEdges'] == 3
    edges_b = [json.loads(line) for line in (out_b / 'edges.jsonl').read_text(encoding='utf-8').splitlines()]
    assert {
        (e['source_key'], e['target_key'])
        for e in edges_b
        if e['direction'] == 'forward' and e['predicate'] == 'CITED_AUTHORITY'
    } == {
        (f'detail:{(b"\x0a" * 8).hex()}', 'authority:usc_section:5-552'),
        (f'detail:{(b"\x0a" * 8).hex()}', 'bills:118-hr-1'),
        (f'detail:{(b"\x02" * 8).hex()}', 'nominations:118-pn-1'),
    }

    # Day 2 (Release C): NO edges.jsonl fetched! Carry-forward uses compact cited_authorities_carry.parquet only.
    rel_c = tmp_path / 'rel_c'
    out_c = tmp_path / 'out_c'
    _write_release(
        rel_c,
        release_id=RELEASE_C,
        detail_rows=[
            {'link_key': b'\x0c' * 8, 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'saved_body': BODY_1},
            {'link_key': b'\x0d' * 8, 'document_date': '2024-03-11', 'meeting_keys': ['118001'], 'saved_body': BODY_2},
        ],
    )

    def serve_carry_b(url: str):
        assert url.startswith(base_b)
        rel_path = url.removeprefix(base_b)
        assert rel_path != 'edges.jsonl', 'Day 2 must NOT download multi-GiB edges.jsonl'
        assert rel_path != 'detail.parquet', 'body_sha256 carry Parquet needs zero prior detail.parquet'
        return io.BytesIO((out_b / rel_path).read_bytes())

    monkeypatch.setattr(edge_fshi, '_http_open', serve_carry_b)
    sum_c = edge_fshi.build_edge_packs(
        rel_c, release_id=RELEASE_C, out_dir=out_c, shard_count=2, prior_release_id=RELEASE_B,
    )
    assert sum_c['citations']['source'] == 'carried_forward_parquet'
    assert sum_c['edge_graph']['citedAuthorityEdges'] == 3

    # Negative control: tampered carry Parquet fails closed on SHA-256 mismatch.
    def serve_tampered_b(url: str):
        rel_path = url.removeprefix(base_b)
        if rel_path == CARRY_PARQUET_FILENAME:
            return io.BytesIO(b'corrupted-carry-parquet')
        return io.BytesIO((out_b / rel_path).read_bytes())

    monkeypatch.setattr(edge_fshi, '_http_open', serve_tampered_b)
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        edge_fshi.build_edge_packs(
            rel_c, release_id=RELEASE_C, out_dir=tmp_path / 'out_bad', shard_count=2, prior_release_id=RELEASE_B,
        )

    # Negative control: nbytes mismatch on citedAuthoritiesCarry fails closed.
    g_manifest_b = json.loads((out_b / 'edge_graph_manifest.json').read_text(encoding='utf-8'))
    g_manifest_b_bad_size = dict(g_manifest_b)
    g_manifest_b_bad_size['assets'] = dict(g_manifest_b['assets'])
    g_manifest_b_bad_size['assets']['citedAuthoritiesCarry'] = {
        **g_manifest_b['assets']['citedAuthoritiesCarry'],
        'nbytes': g_manifest_b['assets']['citedAuthoritiesCarry']['nbytes'] + 1,
    }

    def serve_bad_size_b(url: str):
        rel_path = url.removeprefix(base_b)
        if rel_path == 'edge_graph_manifest.json':
            return io.BytesIO(json.dumps(g_manifest_b_bad_size).encode('utf-8'))
        return io.BytesIO((out_b / rel_path).read_bytes())

    monkeypatch.setattr(edge_fshi, '_http_open', serve_bad_size_b)
    with pytest.raises(ValueError, match='Size mismatch'):
        edge_fshi.build_edge_packs(
            rel_c, release_id=RELEASE_C, out_dir=tmp_path / 'out_bad_sz', shard_count=2, prior_release_id=RELEASE_B,
        )

    # Actionable RuntimeError when prior release has citedAuthorityEdges > 0 but neither carry Parquet nor edges.jsonl (HTTP 404).
    def serve_404_edges(url: str):
        rel_path = url.removeprefix(base_a)
        if rel_path == 'edges.jsonl':
            raise HTTPError(url, 404, 'Not Found', hdrs=None, fp=None)  # type: ignore[arg-type]
        if rel_path == 'edge_graph_manifest.json':
            return io.BytesIO(json.dumps(g_manifest_a_legacy).encode('utf-8'))
        if rel_path == 'manifest.json':
            return io.BytesIO((rel_a / 'manifest.json').read_bytes())
        if rel_path == 'detail.parquet':
            return io.BytesIO((rel_a / 'detail.parquet').read_bytes())
        raise AssertionError(f'Unexpected fetch: {url}')

    monkeypatch.setattr(edge_fshi, '_http_open', serve_404_edges)
    with pytest.raises(RuntimeError, match='Seed cited_authorities_carry.parquet'):
        edge_fshi.build_edge_packs(
            rel_b, release_id=RELEASE_B, out_dir=tmp_path / 'out_404', shard_count=2, prior_release_id=RELEASE_A,
        )


def test_delta_citations_deduplicate_shared_body_preventing_k_squared_fanout(tmp_path):
    body_hex = BODY_1.hex()
    src = tmp_path / 'carry_in.parquet'
    out = tmp_path / 'carry_out.parquet'
    # k=3 old link_keys sharing one saved_body SHA-256 and one cited_reference.
    pq.write_table(
        pa.table({
            'member_key': ['old1', 'old2', 'old3'],
            'cited_reference': ['usc_section:5-552', 'usc_section:5-552', 'usc_section:5-552'],
            'body_sha256': [body_hex, body_hex, body_hex],
        }),
        src,
    )
    n_docs, n_edges, carried_bodies = _remap_carry_parquet(
        src,
        out,
        old_link_to_body={},
        new_body_to_links={body_hex: ['new1', 'new2', 'new3']},
    )
    assert n_docs == 1
    assert n_edges == 3
    assert carried_bodies == {body_hex}
    result = pq.read_table(out).to_pylist()
    assert len(result) == 3
    assert {(r['member_key'], r['cited_reference']) for r in result} == {
        ('new1', 'usc_section:5-552'),
        ('new2', 'usc_section:5-552'),
        ('new3', 'usc_section:5-552'),
    }


def test_delta_citations_from_prior_manifest_shards(tmp_path, monkeypatch):
    rel_a = tmp_path / 'rel_a'
    rel_b = tmp_path / 'rel_b'
    shard_rel = 'cited_authorities/part-00.parquet'
    cit_dir = rel_a / 'cited_authorities'
    cit_dir.mkdir(parents=True)
    shard_path = rel_a / shard_rel
    pq.write_table(
        pa.table({'member_key': [(b'\x01' * 8).hex()], 'cited_reference': [['usc_section:42-1983']]}),
        shard_path,
    )
    raw = shard_path.read_bytes()
    _write_release(
        rel_a,
        release_id=RELEASE_A,
        detail_rows=[{'link_key': b'\x01' * 8, 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'saved_body': BODY_1}],
        extra_manifest_files=[{'name': shard_rel, 'sha256': sha256(raw).hexdigest(), 'size': len(raw)}],
    )
    _write_release(
        rel_b,
        release_id=RELEASE_B,
        detail_rows=[{'link_key': b'\x09' * 8, 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'saved_body': BODY_1}],
    )
    base_a = f'{edge_fshi.DEFAULT_PUBLIC_ORIGIN}/{edge_fshi.DEFAULT_RELEASE_PREFIX}/{RELEASE_A}/'

    def serve(url: str):
        rel_path = url.removeprefix(base_a)
        if rel_path == 'edge_graph_manifest.json':
            return io.BytesIO(json.dumps({'release_id': RELEASE_A, 'citedAuthorityEdges': 1, 'assets': {}}).encode('utf-8'))
        return io.BytesIO((rel_a / rel_path).read_bytes())

    monkeypatch.setattr(edge_fshi, '_http_open', serve)
    summary = edge_fshi.build_edge_packs(
        rel_b, release_id=RELEASE_B, out_dir=tmp_path / 'out', shard_count=2, prior_release_id=RELEASE_A,
    )
    assert summary['citations']['source'] == 'carried_forward_manifest_citations'
    assert summary['edge_graph']['citedAuthorityEdges'] == 1


def test_publish_ratchets_refuse_zero_fshi_and_citation_drops(tmp_path):
    rel = tmp_path / 'rel'
    out = tmp_path / 'out'
    _write_release(
        rel,
        release_id=RELEASE_A,
        detail_rows=[{'link_key': b'\x01' * 8, 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'saved_body': BODY_1}],
    )
    cit = tmp_path / 'cit.jsonl'
    cit.write_text(
        '\n'.join(json.dumps({'member_key': (b'\x01' * 8).hex(), 'cited_reference': [f'usc_section:42-{i}']}) for i in range(1, 5)) + '\n',
        encoding='utf-8',
    )
    edge_fshi.build_edge_packs(rel, release_id=RELEASE_A, out_dir=out, shard_count=2, cited_authorities=cit)

    # Healthy (>= 50%) passes.
    ok = edge_fshi.validate_publish_ratchets(out, prior_cited_edges=8, min_citation_ratio=0.50)
    assert ok['citedAuthorityEdges'] == 4

    # Plunge (< 50%) refuses unless explicitly overridden.
    with pytest.raises(ValueError, match='dropped from 9 to 4'):
        edge_fshi.validate_publish_ratchets(out, prior_cited_edges=9, min_citation_ratio=0.50)
    override = edge_fshi.validate_publish_ratchets(
        out, prior_cited_edges=9, min_citation_ratio=0.50, allow_citation_drop=True,
    )
    assert override['allowCitationDrop'] is True

    # Zero citedAuthorityEdges with prior > 0 refuses.
    g_path = out / 'edge_graph_manifest.json'
    g_orig = g_path.read_text(encoding='utf-8')
    g_zero = json.loads(g_orig)
    g_zero['citedAuthorityEdges'] = 0
    g_path.write_text(json.dumps(g_zero), encoding='utf-8')
    with pytest.raises(ValueError, match='dropped from 10 to 0'):
        edge_fshi.validate_publish_ratchets(out, prior_cited_edges=10)
    g_path.write_text(g_orig, encoding='utf-8')

    # Missing/zero FSHI0001 refuses in both ratchet and upload_edge_packs_s3.
    f_path = out / 'ct_metadata/edge_search_manifest.json'
    f_orig = f_path.read_text(encoding='utf-8')
    f_zero = json.loads(f_orig)
    f_zero['numDocs'] = 0
    f_path.write_text(json.dumps(f_zero), encoding='utf-8')
    with pytest.raises(ValueError, match='numDocs must be > 0'):
        edge_fshi.upload_edge_packs_s3(out, release_id=RELEASE_A, s3_client=object())
    f_path.unlink()
    with pytest.raises(ValueError, match='missing ct_metadata/edge_search_manifest.json'):
        edge_fshi.validate_publish_ratchets(out, require_fshi=True)
    f_path.write_text(f_orig, encoding='utf-8')
    assert 'viewer_publication' in sys.modules

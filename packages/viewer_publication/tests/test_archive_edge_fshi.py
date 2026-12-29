"""Tests for CT R2-Range edge pack builder and manifest-last publisher."""
from __future__ import annotations

from hashlib import sha256
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import archive_edge_fshi as edge_fshi
from viewer_publication.archive_edge_graph import load_tables_from_release

RELEASE_ID = 'a' * 64
OTHER_RELEASE_ID = 'b' * 64


def _write_minimal_release(
    release_dir: Path,
    *,
    release_id: str = RELEASE_ID,
    include_member_votes: bool = True,
) -> None:
    release_dir.mkdir(parents=True, exist_ok=True)
    tables: dict[str, list[dict]] = {
        'members': [
            {'bioguide_id': 'M000001', 'name': 'Rep. Alice', 'terms': [{'state': 'CA', 'start_year': 2023}], 'extra_col': 'ignored'},
        ],
        'people': [
            {'person_key': 'p1', 'bioguide_id': 'M000001', 'name': 'Alice Smith', 'organization': 'House'},
        ],
        'witnesses': [
            {'witness_key': 'w1', 'event_id': '118001', 'person_key': 'p1', 'display_name': 'Alice Smith', 'organization': 'Civic Tech'},
        ],
        'organizations': [
            {'org_id': 'o1', 'display_name': 'Civic Tech', 'kind': 'nonprofit'},
        ],
        'organization_ids': [
            {'org_id': 'o1', 'scheme': 'ein', 'value': '12-3456789'},
        ],
        'committees': [
            {'system_code': 'hsag00', 'chamber': 'House', 'name': 'Agriculture'},
        ],
        'meetings': [
            {'event_id': '118001', 'chamber': 'House', 'title': 'Oversight Hearing on Subpoenas', 'meeting_date': '2024-03-10', 'committees': ['hsag00'], 'subject_keys': ['118-hr-1']},
        ],
        'bills': [
            {'bill_id': '118-hr-1', 'title': 'Clean Air Oversight Act', 'short_title': 'Clean Air Act', 'sponsor_bioguide_id': 'M000001', 'introduced': '2024-01-10', 'committees': ['hsag00']},
        ],
        'nominations': [
            {'nomination_id': '118-pn-1', 'description': 'Nominee for Energy', 'committees': ['hsag00']},
        ],
        'rosters': [
            {'congress': 118, 'system_code': 'hsag00', 'bioguide_id': 'M000001'},
        ],
        'roll_call_votes': [
            {'vote_id': '118-h-1', 'chamber': 'House', 'vote_day': '2024-04-01', 'bill_id': '118-hr-1'},
        ],
        'detail': [
            {'link_key': 'd1', 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'selected_text': 'HUGE_TEXT_NOT_LOADED'},
        ],
        'videos': [
            {'video_key': 'youtube:abc123', 'title': 'Hearing Livestream', 'source_description': 'Oversight testimony'},
        ],
        'committee_records': [
            {'record_key': 'r1', 'event_id': '118001', 'kind': 'amendment', 'source_description': 'Amendment 1'},
        ],
    }
    if include_member_votes:
        tables['member_votes'] = [
            {'vote_id': '118-h-1', 'member_key': 'M000001', 'bioguide_id': 'M000001', 'state': 'CA'},
        ]
    manifest_files = []
    for name, rows in tables.items():
        p = release_dir / f'{name}.parquet'
        pq.write_table(pa.Table.from_pylist(rows), p)
        raw = p.read_bytes()
        manifest_files.append({'name': f'{name}.parquet', 'sha256': sha256(raw).hexdigest(), 'size': len(raw)})
    (release_dir / 'manifest.json').write_text(
        json.dumps({'release_id': release_id, 'files': manifest_files}),
        encoding='utf-8',
    )


def _fake_fshi_pack(documents, out_dir, **kwargs):
    docs = list(documents)
    assert kwargs['tokenizer'] == 'plain'
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    (out_path / 'sparse_hi.meta.bin').write_bytes(b'FSHI0001' + b'\x00' * 32)
    (out_path / 'sparse_hi.buckets.bin').write_bytes(b'\x00' * 4096)
    (out_path / 'sparse_hi.ext.bin').write_bytes(b'\x01' * 64)
    return SimpleNamespace(num_docs=len(docs), vocab_size=42, hot_head_size=10, num_buckets=1)


def test_load_tables_from_release_projects_columns_and_skips_member_votes_by_default(tmp_path):
    rel = tmp_path / 'release'
    _write_minimal_release(rel)
    pq.write_table(pa.table({'unrelated': ['skip this file']}), rel / 'witness_organizations.parquet')
    loaded = load_tables_from_release(rel)
    assert 'member_votes' not in loaded
    assert loaded['witness_organizations'] == []
    assert 'extra_col' not in loaded['members'][0]
    assert 'selected_text' not in loaded['detail'][0]
    assert loaded['detail'][0]['link_key'] == 'd1'

    loaded_all = load_tables_from_release(rel, include_member_votes=True)
    assert len(loaded_all['member_votes']) == 1


@pytest.mark.parametrize('sidecar', [None, 'parquet', 'shards', 'jsonl', 'json'])
def test_edge_pack_cli_discovers_only_published_citations(tmp_path, capsys, sidecar):
    rel, out = tmp_path / 'release', tmp_path / 'out'
    _write_minimal_release(rel)
    (rel / 'cited-search-pin.json').write_text(json.dumps({'release_id': RELEASE_ID}))
    rows = [
        {'member_key': 'd1', 'cited_reference': ['usc_section:5-552']},
        {'member_key': 'd1', 'cited_reference': ['bill_number:118-hr-1']},
    ]
    if sidecar == 'parquet':
        pq.write_table(pa.Table.from_pylist(rows), rel / 'cited_authorities.parquet')
    elif sidecar == 'shards':
        shards = rel / 'cited_authorities'
        shards.mkdir()
        for i, row in enumerate(rows):
            pq.write_table(pa.Table.from_pylist([row]), shards / f'archive-{i:02}.parquet')
    elif sidecar == 'jsonl':
        (rel / 'cited_authorities.jsonl').write_text('\n'.join(map(json.dumps, rows)))
    elif sidecar == 'json':
        (rel / 'cited_authorities.json').write_text(json.dumps(rows))

    assert edge_fshi.main([
        '--release-dir', str(rel), '--release-id', RELEASE_ID, '--out-dir', str(out),
        '--shards', '2', '--skip-fshi',
    ]) == 0
    summary = json.loads(capsys.readouterr().out)
    manifest = json.loads((out / 'edge_graph_manifest.json').read_text())
    expected = {'authority:usc_section:5-552', 'bills:118-hr-1'} if sidecar else set()
    assert summary['edge_graph']['citedAuthorityEdges'] == manifest['citedAuthorityEdges'] == len(expected)
    edges = [json.loads(line) for line in (out / 'edges.jsonl').read_text().splitlines()]
    assert {(e['source_key'], e['target_key']) for e in edges if e['predicate'] == 'CITED_AUTHORITY'} == {
        ('detail:d1', target) for target in expected
    }


def test_explicit_citations_replace_discovery_and_fail_before_upload(tmp_path, monkeypatch, capsys):
    rel, out = tmp_path / 'release', tmp_path / 'out'
    _write_minimal_release(rel)
    (rel / 'cited_authorities.jsonl').write_text('{"link_key":"d1","target":"usc_section:5-552"}')
    explicit = tmp_path / 'custom.jsonl'
    args = [
        '--release-dir', str(rel), '--release-id', RELEASE_ID, '--out-dir', str(out),
        '--shards', '2', '--skip-fshi', '--cited-authorities', str(explicit),
    ]
    monkeypatch.setattr(edge_fshi, '_create_r2_client', lambda: pytest.fail('Unexpected upload'))
    with pytest.raises(FileNotFoundError):
        edge_fshi.main([*args, '--publish'])
    valid = '{"link_key":"d1","target":"executive_order:13747"}\n'
    explicit.write_text(valid + '{"truncated":')
    with pytest.raises(json.JSONDecodeError):
        edge_fshi.main([*args, '--publish'])
    assert not (out / 'edge_graph_manifest.json').exists()

    explicit.write_text(valid)
    assert edge_fshi.main(args) == 0
    assert json.loads(capsys.readouterr().out)['edge_graph']['citedAuthorityEdges'] == 1
    edges = [json.loads(line) for line in (out / 'edges.jsonl').read_text().splitlines()]
    assert {e['target_key'] for e in edges if e['predicate'] == 'CITED_AUTHORITY'} == {
        'authority:executive_order:13747',
    }


def test_citation_sidecars_distinguish_invalid_evidence_from_valid_empty_input(tmp_path):
    rel, out = tmp_path / 'release', tmp_path / 'out'
    _write_minimal_release(rel)
    path = tmp_path / 'citations.parquet'

    def build():
        return edge_fshi.build_edge_packs(
            rel, release_id=RELEASE_ID, out_dir=out, shard_count=2, skip_fshi=True, cited_authorities=path,
        )

    path.write_bytes(b'corrupt')
    with pytest.raises(pa.ArrowInvalid):
        build()
    pq.write_table(pa.table({'link_key': ['d1'], 'body': ['no citation fields']}), path)
    with pytest.raises(ValueError, match='document and citation fields'):
        build()
    pq.write_table(pa.table({
        'link_key': ['d1'], 'cited_reference': [['usc_section:5-552']], 'citation_occurrences': ['[false]'],
    }), path)
    with pytest.raises(ValueError, match='citation_occurrences'):
        build()
    assert not (out / 'edge_graph_manifest.json').exists()

    pq.write_table(pa.table({'link_key': ['d1'], 'cited_reference': [[]], 'citation_occurrences': ['[]']}), path)
    assert build()['edge_graph']['citedAuthorityEdges'] == 0


def test_live_edge_packs_verify_citation_shards_before_use(tmp_path, monkeypatch, capsys):
    rel = tmp_path / 'release'
    _write_minimal_release(rel)
    manifest = json.loads((rel / 'manifest.json').read_text())
    name = 'cited_authorities/archive-00.parquet'
    shard = rel / name
    shard.parent.mkdir()
    pq.write_table(pa.table({'member_key': ['d1'], 'cited_reference': [['usc_section:5-552']]}), shard)
    base = f'{edge_fshi.DEFAULT_PUBLIC_ORIGIN}/{edge_fshi.DEFAULT_RELEASE_PREFIX}/{RELEASE_ID}/'

    read_sizes: list[int] = []

    class ChunkedStream(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            read_sizes.append(size)
            return super().read(size)

    def open_url(url):
        assert url.startswith(base)
        path = url.removeprefix(base)
        payload = json.dumps(manifest).encode() if path == 'manifest.json' else (rel / path).read_bytes()
        return ChunkedStream(payload)

    monkeypatch.setattr(edge_fshi, '_http_open', open_url)
    args = ['--release-id', RELEASE_ID, '--skip-fshi', '--shards', '2']
    # A file on the origin is not part of the release until the manifest lists it.
    assert edge_fshi.main(args) == 0
    assert json.loads(capsys.readouterr().out)['edge_graph']['citedAuthorityEdges'] == 0
    assert edge_fshi._HTTP_DOWNLOAD_CHUNK_BYTES in read_sizes
    manifest['files'].append({'name': name, 'sha256': sha256(shard.read_bytes()).hexdigest()})
    assert edge_fshi.main(args) == 0
    assert json.loads(capsys.readouterr().out)['edge_graph']['citedAuthorityEdges'] == 1
    shard.write_bytes(b'tampered')
    with pytest.raises(ValueError, match='SHA-256 mismatch downloading cited_authorities/'):
        edge_fshi.main(args)
    manifest['files'][-1]['name'] = 'cited_authorities/../unlisted.parquet'
    with pytest.raises(ValueError, match='Invalid cited authority shard name'):
        edge_fshi.main(args)


def test_discover_and_explicit_citations_reject_symlinks_in_release_dir(tmp_path):
    outside = tmp_path / 'outside.jsonl'
    outside.write_text('{"link_key":"d1","target":"usc_section:5-552"}\n')

    # 1. Symlinked cited_authorities.jsonl in release_dir fails closed.
    rel1 = tmp_path / 'rel_file_link'
    _write_minimal_release(rel1)
    (rel1 / 'cited_authorities.jsonl').symlink_to(outside)
    with pytest.raises(ValueError, match='symlink'):
        edge_fshi.build_edge_packs(rel1, release_id=RELEASE_ID, out_dir=tmp_path / 'out1', shard_count=2, skip_fshi=True)

    # 2. Symlinked cited_authorities directory in release_dir fails closed.
    rel2 = tmp_path / 'rel_dir_link'
    _write_minimal_release(rel2)
    real_shards = tmp_path / 'real_shards'
    real_shards.mkdir()
    pq.write_table(pa.table({'member_key': ['d1'], 'cited_reference': [['usc_section:5-552']]}), real_shards / 'part-00.parquet')
    (rel2 / 'cited_authorities').symlink_to(real_shards)
    with pytest.raises(ValueError, match='symlink'):
        edge_fshi.build_edge_packs(rel2, release_id=RELEASE_ID, out_dir=tmp_path / 'out2', shard_count=2, skip_fshi=True)

    # 3. Symlinked shard inside cited_authorities/ fails closed.
    rel3 = tmp_path / 'rel_shard_link'
    _write_minimal_release(rel3)
    (rel3 / 'cited_authorities').mkdir()
    (rel3 / 'cited_authorities/part-00.parquet').symlink_to(real_shards / 'part-00.parquet')
    with pytest.raises(ValueError, match='symlink'):
        edge_fshi.build_edge_packs(rel3, release_id=RELEASE_ID, out_dir=tmp_path / 'out3', shard_count=2, skip_fshi=True)

    # 4. Explicit --cited-authorities symlink fails closed before writing manifest.
    rel4 = tmp_path / 'rel_explicit'
    _write_minimal_release(rel4)
    explicit_link = tmp_path / 'explicit.jsonl'
    explicit_link.symlink_to(outside)
    out4 = tmp_path / 'out4'
    with pytest.raises(ValueError, match='symlink'):
        edge_fshi.build_edge_packs(
            rel4, release_id=RELEASE_ID, out_dir=out4, shard_count=2, skip_fshi=True, cited_authorities=explicit_link,
        )
    assert not (out4 / 'edge_graph_manifest.json').exists()


def test_iter_ct_metadata_documents_formats_all_eight_tables(tmp_path):
    rel = tmp_path / 'release'
    _write_minimal_release(rel)
    counts: dict[str, int] = {}
    docs = list(edge_fshi.iter_ct_metadata_documents(rel, table_counts=counts))
    assert len(docs) == 8
    assert set(counts) == set(edge_fshi.CT_METADATA_TABLES)
    assert all(v == 1 for v in counts.values())
    assert any('Oversight Hearing on Subpoenas' in d for d in docs)
    assert any('Clean Air Oversight Act' in d for d in docs)


def test_build_and_upload_edge_packs_puts_manifests_last_and_ignores_stale_files(tmp_path, monkeypatch):
    rel = tmp_path / 'release'
    _write_minimal_release(rel)
    out = tmp_path / 'out'
    out.mkdir()
    # Plant a stale unrelated file in reused out_dir — must NEVER be uploaded.
    (out / 'stale-leftover.bin').write_bytes(b'stale')

    monkeypatch.setattr(
        edge_fshi,
        '_import_fast_search_fshi',
        lambda: SimpleNamespace(pack_sparse_hash_inline_streaming=_fake_fshi_pack),
    )

    summary = edge_fshi.build_edge_packs(rel, release_id=RELEASE_ID, out_dir=out, shard_count=4)
    assert summary['edge_graph']['nodes'] > 0
    assert summary['ct_metadata_fshi']['numDocs'] == 8
    fshi_manifest = json.loads((out / 'ct_metadata/edge_search_manifest.json').read_text(encoding='utf-8'))
    assert fshi_manifest['release_id'] == RELEASE_ID
    assert fshi_manifest['audienceScope'] == 'public'
    assert fshi_manifest['format'] == 'FSHI0001'
    assert fshi_manifest['metaUrl'] == 'sparse_hi.meta.bin'
    assert fshi_manifest['bucketsUrl'] == 'sparse_hi.buckets.bin'
    assert fshi_manifest['extUrl'] == 'sparse_hi.ext.bin'

    puts: list[dict] = []

    class FakeS3:
        def put_object(self, **kwargs):
            kwargs['Body'].read()
            puts.append(kwargs)

    uploaded = edge_fshi.upload_edge_packs_s3(out, release_id=RELEASE_ID, s3_client=FakeS3())
    rel_paths = [u['relative_path'] for u in uploaded]
    assert 'nodes.jsonl' not in rel_paths and 'edges.jsonl' not in rel_paths
    assert 'stale-leftover.bin' not in rel_paths
    assert any(p.startswith('exact_keys/shard-') and p.endswith('.meta.bin') for p in rel_paths)
    assert any(p.startswith('exact_keys/shard-') and p.endswith('.pages.bin') for p in rel_paths)
    assert set(rel_paths[-2:]) == {'edge_graph_manifest.json', 'ct_metadata/edge_search_manifest.json'}
    assert all('ContentEncoding' not in call for call in puts)
    assert all(call['Key'].startswith(f'viewer-publications/releases/{RELEASE_ID}/') for call in puts)


def test_validate_edge_pack_limits_refuses_oversized_meta_exact_shard_meta_and_symlinks(tmp_path, monkeypatch):
    rel = tmp_path / 'release'
    _write_minimal_release(rel)
    out = tmp_path / 'out'
    monkeypatch.setattr(
        edge_fshi,
        '_import_fast_search_fshi',
        lambda: SimpleNamespace(pack_sparse_hash_inline_streaming=_fake_fshi_pack),
    )
    edge_fshi.build_edge_packs(rel, release_id=RELEASE_ID, out_dir=out, shard_count=2)

    # 1. exact_keys/shard-00000.meta.bin > 16 MiB must fail closed.
    shard_meta = out / 'exact_keys/shard-00000.meta.bin'
    orig_bytes = shard_meta.read_bytes()
    with shard_meta.open('wb') as f:
        f.truncate(edge_fshi.MAX_WORKER_WHOLE_GET_BYTES + 1)
    with pytest.raises(ValueError, match='exceeds Worker cap'):
        edge_fshi.validate_edge_pack_limits(out, release_id=RELEASE_ID)
    shard_meta.write_bytes(orig_bytes)

    # 2. sparse_hi.meta.bin > 16 MiB must fail closed.
    fshi_meta = out / 'ct_metadata/sparse_hi.meta.bin'
    orig_fshi = fshi_meta.read_bytes()
    with fshi_meta.open('wb') as f:
        f.truncate(edge_fshi.MAX_WORKER_WHOLE_GET_BYTES + 1)
    with pytest.raises(ValueError, match='exceeds Worker cap'):
        edge_fshi.validate_edge_pack_limits(out, release_id=RELEASE_ID)
    fshi_meta.write_bytes(orig_fshi)

    # 3. Any symlink inside out_dir must fail closed.
    secret = tmp_path / 'secret.txt'
    secret.write_text('secret', encoding='utf-8')
    (out / 'leak.bin').symlink_to(secret)
    with pytest.raises(ValueError, match='symlink'):
        edge_fshi.validate_edge_pack_limits(out, release_id=RELEASE_ID)


def test_build_edge_packs_allow_missing_fshi_degrades_and_clears_stale_manifest(tmp_path, monkeypatch):
    rel = tmp_path / 'release'
    _write_minimal_release(rel)

    def missing_fs():
        raise edge_fshi.FastSearchUnavailableError("requires 'fast_search'")

    monkeypatch.setattr(edge_fshi, '_import_fast_search_fshi', missing_fs)

    with pytest.raises(edge_fshi.FastSearchUnavailableError):
        edge_fshi.build_edge_packs(rel, release_id=RELEASE_ID, out_dir=tmp_path / 'fail', shard_count=2)

    ok_dir = tmp_path / 'ok'
    (ok_dir / 'ct_metadata').mkdir(parents=True)
    stale = ok_dir / 'ct_metadata/edge_search_manifest.json'
    stale.write_text(json.dumps({'release_id': OTHER_RELEASE_ID}), encoding='utf-8')

    ok = edge_fshi.build_edge_packs(
        rel,
        release_id=RELEASE_ID,
        out_dir=ok_dir,
        shard_count=2,
        allow_missing_fshi=True,
    )
    assert ok['edge_graph']['nodes'] > 0
    assert ok['ct_metadata_fshi']['status'] == 'skipped_fast_search_unavailable'
    assert not stale.exists()
    assert (ok_dir / 'edge_graph_manifest.json').is_file()


def test_download_release_parquets_enforces_https_manifest_release_id_core_tables_and_sha256(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match='https://'):
        edge_fshi.download_release_parquets(RELEASE_ID, tmp_path / 'bad_scheme', public_origin='file:///etc')

    # Mismatched manifest release_id fails closed.
    monkeypatch.setattr(
        edge_fshi,
        '_http_open',
        lambda url: io.BytesIO(json.dumps({'release_id': OTHER_RELEASE_ID, 'files': [{'name': 'members.parquet'}]}).encode()),
    )
    with pytest.raises(ValueError, match='does not match expected'):
        edge_fshi.download_release_parquets(RELEASE_ID, tmp_path / 'bad_rel')

    # Missing core tables fails closed.
    monkeypatch.setattr(
        edge_fshi,
        '_http_open',
        lambda url: io.BytesIO(json.dumps({'release_id': RELEASE_ID, 'files': [{'name': 'videos.parquet', 'sha256': '0' * 64}]}).encode()),
    )
    with pytest.raises(ValueError, match='missing required core tables'):
        edge_fshi.download_release_parquets(RELEASE_ID, tmp_path / 'missing_core')

    # Bad file digest fails closed.
    src_rel = tmp_path / 'src_rel'
    _write_minimal_release(src_rel, release_id=RELEASE_ID)
    manifest_raw = (src_rel / 'manifest.json').read_bytes()

    def tampered_open(url: str) -> io.BytesIO:
        if url.endswith('/manifest.json'):
            return io.BytesIO(manifest_raw)
        return io.BytesIO(b'corrupted-bytes')

    monkeypatch.setattr(edge_fshi, '_http_open', tampered_open)
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        edge_fshi.download_release_parquets(RELEASE_ID, tmp_path / 'bad_sha')


def test_main_publish_and_stale_release_dir_and_live_pointer_mismatch(tmp_path, monkeypatch):
    live_rel = tmp_path / 'live_release'
    stale_rel = tmp_path / 'stale_release'
    _write_minimal_release(live_rel, release_id=RELEASE_ID)
    _write_minimal_release(stale_rel, release_id=OTHER_RELEASE_ID)

    puts: list[dict] = []

    class FakeS3:
        def put_object(self, **kwargs):
            kwargs['Body'].read()
            puts.append(kwargs)

    monkeypatch.setattr(edge_fshi, '_create_r2_client', lambda: FakeS3())
    monkeypatch.setattr(
        edge_fshi,
        '_import_fast_search_fshi',
        lambda: SimpleNamespace(pack_sparse_hash_inline_streaming=_fake_fshi_pack),
    )
    monkeypatch.setattr(edge_fshi, 'resolve_live_release_id', lambda **kw: RELEASE_ID)

    # 1. Explicit --release-id + --from-live-pointer mismatch must fail closed.
    with pytest.raises(ValueError, match='does not match live pointer'):
        edge_fshi.main(['--release-id', OTHER_RELEASE_ID, '--from-live-pointer'])

    # 2. --release-dir + --release-id without --from-live-pointer must fail closed on stale local manifest.
    with pytest.raises(ValueError, match='does not match --release-id'):
        edge_fshi.main(['--release-dir', str(stale_rel), '--release-id', RELEASE_ID])

    # 3. Stale --release-dir + --from-live-pointer falls back to download_release_parquets and --publish uploads via _create_r2_client.
    downloaded_calls: list[str] = []

    def fake_download(release_id, dest_dir, **kwargs):
        downloaded_calls.append(release_id)
        return live_rel

    monkeypatch.setattr(edge_fshi, 'download_release_parquets', fake_download)
    receipt = tmp_path / 'receipt.json'
    rc = edge_fshi.main([
        '--release-dir', str(stale_rel),
        '--from-live-pointer',
        '--shards', '2',
        '--publish',
        '--out', str(receipt),
    ])
    assert rc == 0
    assert downloaded_calls == [RELEASE_ID]
    summary = json.loads(receipt.read_text(encoding='utf-8'))
    assert summary['published'] is True
    assert summary['release_id'] == RELEASE_ID
    assert set(summary['manifest_keys']) == {
        f'viewer-publications/releases/{RELEASE_ID}/edge_graph_manifest.json',
        f'viewer-publications/releases/{RELEASE_ID}/ct_metadata/edge_search_manifest.json',
    }
    assert puts[-1]['Key'] in summary['manifest_keys']
    assert puts[-2]['Key'] in summary['manifest_keys']


def test_build_edge_packs_auto_splits_csr_halves_when_over_shard_cap(tmp_path, monkeypatch):
    rel = tmp_path / 'release'
    out = tmp_path / 'out'
    _write_minimal_release(rel, release_id=RELEASE_ID)
    # Dense citation edges make graph.bin larger than any exact_keys shard while keeping the test fast.
    auths = [f'usc_section:42-{i}' for i in range(1, 201)]
    detail_rows = [
        {'link_key': f'd{i}', 'document_date': '2024-03-10', 'meeting_keys': ['118001'], 'cited_reference': auths}
        for i in range(1, 41)
    ]
    pq.write_table(pa.Table.from_pylist(detail_rows), rel / 'detail.parquet')
    edge_fshi.build_edge_packs(rel, release_id=RELEASE_ID, out_dir=out, shard_count=2, skip_fshi=True)
    full_csr_size = (out / 'graph.bin').stat().st_size
    max_other = max(
        size for r, _, size in edge_fshi.validate_edge_pack_limits(out, release_id=RELEASE_ID) if r != 'graph.bin'
    )
    cap = max((full_csr_size // 2) + 4096, max_other + 4096)
    assert cap < full_csr_size
    monkeypatch.setattr(edge_fshi, 'MAX_R2_SHARD_BYTES', cap)

    summary = edge_fshi.build_edge_packs(rel, release_id=RELEASE_ID, out_dir=out, shard_count=2, skip_fshi=True)
    assert summary['edge_graph']['nodes'] > 0
    assert not (out / 'graph.bin').exists()
    assert (out / 'graph.fwd.bin').is_file()
    assert (out / 'graph.inv.bin').is_file()
    plan = edge_fshi.validate_edge_pack_limits(out, release_id=RELEASE_ID)
    rels = [r for r, _, _ in plan]
    assert 'graph.fwd.bin' in rels and 'graph.inv.bin' in rels and 'graph.bin' not in rels
    assert rels[-1] == 'edge_graph_manifest.json'

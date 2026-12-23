"""Selective dictionary encoding, page indexes, and round-trip invariants for browser Parquet tables."""
from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import committee_explorer.parquet as parquet_mod
from committee_explorer.parquet import (
    DICTIONARY_PAGE_SIZE_LIMIT,
    SOURCE_SCHEMA,
    TABLE_SCHEMAS,
    TABLES,
    _dictionary_columns,
    _schema_leaf_paths,
    _write_sources,
    _write_table,
    write_tables,
)

HIGH_CARDINALITY_LEAVES = frozenset({
    'id',
    'title',
    'search_text',
    'url',
    'retained_sha256',
    'retained_uri',
    'meeting_id',
    'position',
    'organization',
    'recording_url',
    'parent_committee_id',
    'subject_id',
    'scheduled_at',
    'identifier_value',
    'retrieved_at',
    'source_ids.list.element',
    'meeting_ids.list.element',
    'facts.list.element.value',
    'files.list.element.url',
    'files.list.element.sha256',
    'files.list.element.saved_copy_sha256',
    'files.list.element.saved_filename',
    'files.list.element.published_at',
    'links.list.element.href',
    'links.list.element.label',
})


def _dict_page_span(col_meta) -> int:
    if not col_meta.has_dictionary_page:
        return 0
    if col_meta.dictionary_page_offset is None or col_meta.data_page_offset is None:
        return 0
    return col_meta.data_page_offset - col_meta.dictionary_page_offset


def _audit_non_empty_parquet(
    path: Path,
    *,
    allowlisted: set[str],
    max_dict_bytes: int = DICTIONARY_PAGE_SIZE_LIMIT,
) -> dict[str, list]:
    """Verify page indexes, selective dictionary bounds, and return per-leaf ColumnChunkMetaData."""
    pf = pq.ParquetFile(path)
    meta = pf.metadata
    assert meta.num_rows > 0
    assert meta.num_row_groups > 0
    by_leaf: dict[str, list] = {}
    for rg_idx in range(meta.num_row_groups):
        rg = meta.row_group(rg_idx)
        for col_idx in range(rg.num_columns):
            cc = rg.column(col_idx)
            by_leaf.setdefault(cc.path_in_schema, []).append(cc)
            assert cc.has_offset_index is True, f'{path.name} rg={rg_idx} {cc.path_in_schema} missing OffsetIndex'
            if cc.statistics is not None and cc.statistics.has_min_max:
                assert cc.has_column_index is True, (
                    f'{path.name} rg={rg_idx} {cc.path_in_schema} has min/max stats without ColumnIndex'
                )
            if cc.path_in_schema in HIGH_CARDINALITY_LEAVES:
                assert cc.has_dictionary_page is False, (
                    f'{path.name} rg={rg_idx} high-card leaf {cc.path_in_schema} should not write a dictionary page'
                )
            if cc.has_dictionary_page:
                assert cc.path_in_schema in allowlisted, (
                    f'{path.name} rg={rg_idx} unexpected dictionary page on {cc.path_in_schema}'
                )
                span = _dict_page_span(cc)
                assert span <= max_dict_bytes, (
                    f'{path.name} rg={rg_idx} {cc.path_in_schema} dict span {span} > {max_dict_bytes}'
                )
    return by_leaf


def _sample_rows_by_kind(count: int = 24) -> dict[str, list[dict]]:
    meetings = [
        {
            'id': f'meeting-{i:04d}',
            'title': f'Hearing on Oversight Topic {i}',
            'chamber': 'house' if i % 2 == 0 else 'senate',
            'congress': 118 + (i % 2),
            'committee_ids': [f'comm-{i % 3}'],
            'committee_level': 'full' if i % 2 == 0 else 'subcommittee',
            'committee_types': ['standing'],
            'source_ids': [f'src-meeting-{i:04d}'],
            'facts': [{'label': 'Location', 'value': f'Room {100 + i}'}],
            'date': f'2025-05-{(i % 28) + 1:02d}',
            'type': 'hearing',
            'status': 'held',
            'search_text': f'Hearing on Oversight Topic {i} full text body {i}',
            'scheduled_at': f'2025-05-{(i % 28) + 1:02d}T10:{i % 60:02d}:00Z',
            'access': 'public',
            'evidence_states': {
                'recording': 'reported',
                'transcript': 'observed',
                'documents': 'reported',
                'witnesses': 'reported',
                'captions': 'unknown',
            },
        }
        for i in range(count)
    ]
    committees = [
        {
            'id': f'comm-{i:04d}',
            'title': f'Committee on Topic {i}',
            'chamber': 'house' if i % 2 == 0 else 'senate',
            'congress': 118 + (i % 2),
            'committee_level': 'subcommittee' if i % 3 else 'full',
            'committee_types': ['standing'],
            'source_ids': [f'src-comm-{i:04d}'],
            'facts': [{'label': 'Active from', 'value': f'2023-01-{(i % 28) + 1:02d}'}],
            'committee_type': 'standing',
            'source_committee_type': 'Standing',
            'committee_code': f'hsif{i % 5:02d}',
            'parent_committee_id': f'parent-{i:04d}',
        }
        for i in range(count)
    ]
    materials = [
        {
            'id': f'mat-{i:04d}',
            'title': f'Witness Statement Document {i}',
            'chamber': 'house' if i % 2 == 0 else 'senate',
            'congress': 118 + (i % 2),
            'committee_ids': [f'comm-{i % 3}'],
            'committee_level': 'full',
            'committee_types': ['standing'],
            'source_ids': [f'src-mat-{i:04d}'],
            'facts': [{'label': 'medium', 'value': f'digital-copy-{i}'}],
            'date': f'2025-06-{(i % 28) + 1:02d}',
            'type': 'document' if i % 2 == 0 else 'recording',
            'provider': 'congress.gov' if i % 2 == 0 else 'youtube',
            'category': 'statement',
            'scheduled_at': f'2025-06-{(i % 28) + 1:02d}T14:{i % 60:02d}:00Z',
            'meeting_status': 'held',
            'recording_url': f'https://www.youtube.com/watch?v=vid{i:08d}',
            'document_type': 'Witness Statement',
            'meeting_ids': [f'meeting-{i:04d}'],
            'source_document_groups': ['witness_documents'],
            'files': [
                {
                    'url': f'https://docs.house.gov/meetings/doc-{i:04d}.pdf',
                    'label': 'PDF',
                    'role': 'document',
                    'media_type': 'application/pdf',
                    'version': 'v1',
                    'published_at': f'2025-06-{(i % 28) + 1:02d}',
                    'sha256': f'{i:064x}',
                    'saved_copy_sha256': f'{i + 1000:064x}',
                    'saved_filename': f'HHRG-119-DOC-{i:04d}.pdf',
                }
            ],
        }
        for i in range(count)
    ]
    appearances = [
        {
            'id': f'app-{i:04d}',
            'title': f'Witness Name {i}',
            'chamber': 'house' if i % 2 == 0 else 'senate',
            'congress': 118 + (i % 2),
            'committee_ids': [f'comm-{i % 3}'],
            'committee_level': 'full',
            'committee_types': ['standing'],
            'source_ids': [f'src-app-{i:04d}'],
            'facts': [{'label': 'location', 'value': f'City {i}, DC'}],
            'date': f'2025-05-{(i % 28) + 1:02d}',
            'meeting_id': f'meeting-{i:04d}',
            'position': f'Director of Division {i}',
            'organization': f'Institute {i}',
            'participation': 'witness',
            'roles': ['witness'],
        }
        for i in range(count)
    ]
    issues = [
        {
            'id': f'issue-{i:04d}',
            'title': f'Missing statement link {i}',
            'chamber': 'house' if i % 2 == 0 else 'senate',
            'congress': 118 + (i % 2),
            'committee_ids': [f'comm-{i % 3}'],
            'committee_level': 'full',
            'committee_types': ['standing'],
            'source_ids': [f'src-issue-{i:04d}'],
            'facts': [{'label': 'field path', 'value': f'/documents/{i}'}],
            'date': f'2025-05-{(i % 28) + 1:02d}',
            'status': 'open',
            'meeting_id': f'meeting-{i:04d}',
            'category': 'missing',
            'selection': 'current',
            'severity': 'warning',
            'subject_kind': 'meeting',
            'subject_id': f'meeting-{i:04d}',
        }
        for i in range(count)
    ]
    sources = [
        {
            'id': f'src-{i:04d}',
            'kind': 'source_record',
            'provider': 'congress.gov' if i % 2 == 0 else 'govinfo',
            'url': f'https://api.congress.gov/v3/committee-meeting/119/house/{100000 + i}',
            'title': f'Source Record Title {i}',
            'retrieved_at': f'2025-05-01T12:00:{i % 60:02d}Z',
            'source_modified_at': '2025-05-01',
            'imported_at': '2025-05-02T00:00:00Z',
            'input_snapshot_id': f'snap-{i % 2}',
            'identifier_scheme': 'congress.gov:meeting',
            'identifier_value': f'119/house/{100000 + i}',
            'identifier_scope': 'meeting',
            'facts': [{'label': 'Type at the source', 'value': f'Hearing payload value {i}'}],
            'links': [
                {
                    'group': 'source',
                    'label': f'doc-{i:04d}.pdf',
                    'href': f'https://docs.house.gov/meetings/src-{i:04d}.pdf',
                }
            ],
            'retained_uri': f'bodies/sha256/{i % 256:02x}/{i:064x}.gz',
            'retained_sha256': f'{i:064x}',
        }
        for i in range(count)
    ]
    return {
        'meeting': meetings,
        'committee_term': committees,
        'material': materials,
        'appearance': appearances,
        'data_issue': issues,
        'source_record': sources,
    }


def test_dictionary_columns_match_actual_parquet_leaf_paths(tmp_path: Path):
    """Every schema leaf path computed by _schema_leaf_paths matches PyArrow's path_in_schema."""
    sample_rows = _sample_rows_by_kind(count=2)
    schemas = {**TABLE_SCHEMAS, 'source_record': SOURCE_SCHEMA}

    for kind, schema in schemas.items():
        if kind == 'source_record':
            stage = tmp_path / 'sources_stage'
            stage.mkdir()
            files = _write_sources(sample_rows[kind], stage)
            out_path = stage / files[0][0]
        else:
            out_path = tmp_path / f'{TABLES[kind]}.parquet'
            _write_table(sample_rows[kind], schema, out_path, row_group_size=16)

        rg = pq.ParquetFile(out_path).metadata.row_group(0)
        actual_leaves = [rg.column(i).path_in_schema for i in range(rg.num_columns)]
        assert list(_schema_leaf_paths(schema)) == actual_leaves

        dict_cols = _dictionary_columns(schema)
        assert dict_cols, f'{kind} should allowlist at least one low-cardinality leaf'
        assert set(dict_cols).issubset(actual_leaves)
        assert set(dict_cols).isdisjoint(HIGH_CARDINALITY_LEAVES)


def test_all_six_browser_tables_selective_dict_and_page_indexes(tmp_path: Path):
    """All 6 browser tables write 100% OffsetIndex, ColumnIndex on min/max, and selective dicts."""
    sample_rows = _sample_rows_by_kind(count=24)

    expected_dict_leaves = {
        'meeting': {
            'chamber', 'congress', 'committee_ids.list.element', 'committee_level',
            'committee_types.list.element', 'facts.list.element.label', 'type', 'status',
            'access', 'evidence_states.recording', 'evidence_states.transcript',
        },
        'committee_term': {
            'chamber', 'congress', 'committee_level', 'committee_types.list.element',
            'facts.list.element.label', 'committee_type', 'source_committee_type', 'committee_code',
        },
        'material': {
            'chamber', 'congress', 'committee_ids.list.element', 'type', 'provider',
            'category', 'meeting_status', 'document_type', 'source_document_groups.list.element',
            'facts.list.element.label', 'files.list.element.label', 'files.list.element.role',
            'files.list.element.media_type', 'files.list.element.version',
        },
        'appearance': {
            'chamber', 'congress', 'committee_ids.list.element', 'committee_level',
            'committee_types.list.element', 'facts.list.element.label', 'participation',
            'roles.list.element',
        },
        'data_issue': {
            'chamber', 'congress', 'committee_ids.list.element', 'status', 'category',
            'selection', 'severity', 'subject_kind', 'facts.list.element.label',
        },
        'source_record': {
            'kind', 'provider', 'source_modified_at', 'imported_at', 'input_snapshot_id',
            'identifier_scheme', 'identifier_scope', 'facts.list.element.label',
            'links.list.element.group',
        },
    }

    for kind, rows in sample_rows.items():
        if kind == 'source_record':
            schema = SOURCE_SCHEMA
            stage = tmp_path / 'sources_stage'
            stage.mkdir()
            written = _write_sources(rows, stage)
            assert written == [('sources.parquet', len(rows))]
            out_path = stage / 'sources.parquet'
        else:
            schema = TABLE_SCHEMAS[kind]
            out_path = tmp_path / f'{TABLES[kind]}.parquet'
            _write_table(rows, schema, out_path, row_group_size=12)

        allowlisted = set(_dictionary_columns(schema))
        by_leaf = _audit_non_empty_parquet(out_path, allowlisted=allowlisted, max_dict_bytes=4096)

        for leaf in expected_dict_leaves[kind]:
            assert any(cc.has_dictionary_page for cc in by_leaf[leaf]), (
                f'{kind}: allowlisted low-card leaf {leaf} expected dictionary encoding'
            )

        expected_table = pa.Table.from_pylist(rows, schema=schema)
        actual_table = pq.read_table(out_path)
        assert actual_table.equals(expected_table)


def test_long_strings_over_4096_bytes_keep_offset_index_when_column_index_omitted(tmp_path: Path):
    """Strings > 4,096 B may omit ColumnIndex/min_max in PyArrow, but OffsetIndex stays 100%."""
    long_title = 'Long hearing title ' + ('T' * 5_003)
    long_search = 'Long search text ' + ('S' * 5_114)
    long_fact_val = 'Long fact payload ' + ('F' * 5_114)

    meetings = _sample_rows_by_kind(count=6)['meeting']
    meetings[0]['title'] = long_title
    meetings[1]['search_text'] = long_search
    meetings_path = tmp_path / 'meetings.parquet'
    _write_table(meetings, TABLE_SCHEMAS['meeting'], meetings_path, row_group_size=16)

    meeting_leaves = _audit_non_empty_parquet(
        meetings_path,
        allowlisted=set(_dictionary_columns(TABLE_SCHEMAS['meeting'])),
    )
    for col in ('title', 'search_text'):
        cc = meeting_leaves[col][0]
        assert cc.has_offset_index is True
        assert cc.has_dictionary_page is False
        # PyArrow kDefaultMaxStatisticsSize = 4096 drops min/max and ColumnIndex for >4 KiB strings.
        assert cc.statistics is None or cc.statistics.has_min_max is False
        assert cc.has_column_index is False
    # Sort-key and short columns in the same row group keep both OffsetIndex and ColumnIndex.
    assert meeting_leaves['id'][0].has_column_index is True
    assert meeting_leaves['chamber'][0].has_column_index is True
    assert pq.read_table(meetings_path).equals(pa.Table.from_pylist(meetings, schema=TABLE_SCHEMAS['meeting']))

    sources = _sample_rows_by_kind(count=6)['source_record']
    sources[0]['title'] = long_title
    sources[1]['facts'] = [{'label': 'Explanation', 'value': long_fact_val}]
    stage = tmp_path / 'sources_long'
    stage.mkdir()
    _write_sources(sources, stage)
    sources_path = stage / 'sources.parquet'

    source_leaves = _audit_non_empty_parquet(
        sources_path,
        allowlisted=set(_dictionary_columns(SOURCE_SCHEMA)),
    )
    for col in ('title', 'facts.list.element.value'):
        cc = source_leaves[col][0]
        assert cc.has_offset_index is True
        assert cc.has_dictionary_page is False
        assert cc.statistics is None or cc.statistics.has_min_max is False
        assert cc.has_column_index is False
    assert source_leaves['id'][0].has_column_index is True
    assert pq.read_table(sources_path).equals(pa.Table.from_pylist(sources, schema=SOURCE_SCHEMA))


def test_empty_tables_preserve_empty_row_group_and_exact_schema(tmp_path: Path):
    """Empty 0-row tables still write cleanly with 1 empty row group and exact round-trip schema."""
    for kind, schema in TABLE_SCHEMAS.items():
        out_path = tmp_path / f'{TABLES[kind]}.parquet'
        _write_table([], schema, out_path, row_group_size=2048)
        pf = pq.ParquetFile(out_path)
        assert pf.metadata.num_rows == 0
        assert pf.metadata.num_row_groups == 1
        assert pq.read_table(out_path).equals(pa.Table.from_pylist([], schema=schema))

    src_stage = tmp_path / 'empty_sources'
    src_stage.mkdir()
    written = _write_sources([], src_stage)
    assert written == [('sources.parquet', 0)]
    pf_src = pq.ParquetFile(src_stage / 'sources.parquet')
    assert pf_src.metadata.num_rows == 0
    assert pf_src.metadata.num_row_groups == 1
    assert pq.read_table(src_stage / 'sources.parquet').equals(pa.Table.from_pylist([], schema=SOURCE_SCHEMA))

    e2e_stage = tmp_path / 'empty_e2e'
    e2e_stage.mkdir()
    descriptors = []
    write_tables([], [], [], e2e_stage, lambda *args, **kwargs: descriptors.append((args, kwargs)))
    assert len(descriptors) == 6
    for kind, table_name in TABLES.items():
        path = e2e_stage / f'{table_name}.parquet'
        expected_schema = SOURCE_SCHEMA if kind == 'source_record' else TABLE_SCHEMAS[kind]
        assert pq.ParquetFile(path).metadata.num_rows == 0
        assert pq.read_table(path).equals(pa.Table.from_pylist([], schema=expected_schema))


def test_dictionary_pagesize_limit_caps_allowlisted_column_fallback(tmp_path: Path):
    """An allowlisted column exceeding DICTIONARY_PAGE_SIZE_LIMIT falls back rather than writing huge dicts."""
    # 700 distinct 120-byte snapshot IDs (~84 KiB uncompressed > 48 KiB limit) in one row group.
    rows = _sample_rows_by_kind(count=700)['source_record']
    for i, row in enumerate(rows):
        row['input_snapshot_id'] = f'snap-{i:04d}-' + ('x' * 110)

    out_path = tmp_path / 'capped_sources.parquet'
    _write_table(rows, SOURCE_SCHEMA, out_path, row_group_size=1024)

    by_leaf = _audit_non_empty_parquet(
        out_path,
        allowlisted=set(_dictionary_columns(SOURCE_SCHEMA)),
        max_dict_bytes=DICTIONARY_PAGE_SIZE_LIMIT,
    )
    cc = by_leaf['input_snapshot_id'][0]
    assert 'PLAIN' in cc.encodings
    assert _dict_page_span(cc) <= DICTIONARY_PAGE_SIZE_LIMIT
    assert pq.read_table(out_path).equals(pa.Table.from_pylist(rows, schema=SOURCE_SCHEMA))


def test_write_tables_and_sharded_sources_emit_page_indexes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """End-to-end write_tables and multi-shard _write_sources both apply selective dicts and page indexes."""
    src_records = [
        {'id': f's{i:03d}', 'provider': 'congress.gov', 'url': f'https://example.org/{i}', 'payload': {'title': f'Src {i}'}}
        for i in range(1, 5)
    ]
    records = [
        {'kind': 'committee_term', 'id': 'c1', 'committee_type': 'standing', 'committee_code': 'hsif00',
         'provenance': {'citations': [{'source': {'id': 's001'}}]}},
        {'kind': 'meeting', 'id': 'm1', 'meeting_type': 'hearing', 'access': 'public',
         'provenance': {'citations': [{'source': {'id': 's001'}}]}},
        {'kind': 'appearance', 'id': 'a1', 'meeting': {'kind': 'meeting', 'id': 'm1'},
         'affiliation': {'position': 'Chair', 'organization_name': 'Agency'},
         'participation': 'witness', 'provenance': {'citations': [{'source': {'id': 's002'}}]}},
        {'kind': 'material', 'id': 'mat1', 'document_type': 'Statement',
         'files': [{'url': 'https://example.org/mat1.pdf', 'role': 'document', 'media_type': 'application/pdf'}],
         'provenance': {'citations': [{'source': {'id': 's003'}}]}},
        {'kind': 'data_issue', 'id': 'i1', 'subject': {'kind': 'meeting', 'id': 'm1'},
         'impact': 'warning', 'explanation': 'Missing link',
         'provenance': {'citations': [{'source': {'id': 's004'}}]}},
    ]
    query_rows = [
        {'kind': 'committee_term', 'id': 'c1', 'title': 'Energy and Commerce', 'chamber': 'house', 'congress': 119},
        {'kind': 'meeting', 'id': 'm1', 'title': 'Hearing 1', 'chamber': 'house', 'congress': 119, 'date': '2025-05-01',
         'status': 'held', 'committee_ids': ['c1'], 'search_text': 'Hearing 1 text'},
        {'kind': 'appearance', 'id': 'a1', 'title': 'Alex Smith', 'chamber': 'house', 'congress': 119, 'date': '2025-05-01',
         'meeting_id': 'm1', 'committee_ids': ['c1'], 'roles': ['witness']},
        {'kind': 'material', 'id': 'mat1', 'title': 'Statement 1', 'chamber': 'house', 'congress': 119, 'date': '2025-05-01',
         'type': 'document', 'category': 'statement', 'committee_ids': ['c1']},
        {'kind': 'data_issue', 'id': 'i1', 'title': 'Missing link', 'chamber': 'house', 'congress': 119, 'date': '2025-05-01',
         'status': 'open', 'category': 'missing', 'meeting_id': 'm1', 'committee_ids': ['c1'],
         'subject_kind': 'meeting', 'subject_id': 'm1'},
    ]

    e2e_stage = tmp_path / 'e2e'
    e2e_stage.mkdir()
    write_tables(records, src_records, query_rows, e2e_stage, lambda *args, **kwargs: None)
    for kind, table_name in TABLES.items():
        schema = SOURCE_SCHEMA if kind == 'source_record' else TABLE_SCHEMAS[kind]
        _audit_non_empty_parquet(
            e2e_stage / f'{table_name}.parquet',
            allowlisted=set(_dictionary_columns(schema)),
        )

    # Verify multi-shard _write_sources keeps selective dicts + OffsetIndex across every shard.
    monkeypatch.setattr(parquet_mod, 'SOURCE_ROW_GROUP', 4)
    monkeypatch.setattr(parquet_mod, 'SOURCE_FILE_TARGET', 1)
    shard_stage = tmp_path / 'shards'
    shard_stage.mkdir()
    sharded_rows = _sample_rows_by_kind(count=12)['source_record']
    written = _write_sources(sharded_rows, shard_stage)
    assert len(written) == 3
    all_read = []
    for name, count in written:
        assert count == 4
        shard_path = shard_stage / name
        _audit_non_empty_parquet(shard_path, allowlisted=set(_dictionary_columns(SOURCE_SCHEMA)))
        all_read.extend(pq.read_table(shard_path).to_pylist())
    assert all_read == sharded_rows

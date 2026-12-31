"""Inspect the footers produced by the same native export path as a release."""
from hashlib import file_digest
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from docspec_client.client import NativeDatasets
from viewer_publication.archive_fixture import build_fixture_release
from viewer_publication.archive_schema import MAX_RELEASE_ROW_GROUP_BYTES, build_schema, validate_parquet_fields


def test_public_export_indexes_and_meeting_groups(tmp_path):
    root = Path(__file__).parents[3]
    fixture = json.loads((root / 'model/fixtures/hand-release.json').read_text())
    template = fixture['meetings'][0]
    fixture['meetings'] = [
        dict(template, event_id=template['event_id'] + i, title='Long hearing title ' * 100 + str(i))
        for i in range(2049)
    ]
    input_path = tmp_path / 'fixture.json'
    input_path.write_text(json.dumps(fixture))
    release = tmp_path / 'release'
    build_fixture_release(input_path, output=release, scratch=tmp_path / 'job',
                          engine=NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']))

    for path in release.glob('*.parquet'):
        metadata = pq.read_metadata(path)
        assert metadata.serialized_size < 512 << 10
        for index in range(metadata.num_row_groups):
            group = metadata.row_group(index)
            assert group.total_byte_size <= MAX_RELEASE_ROW_GROUP_BYTES
            for leaf in range(group.num_columns):
                chunk = group.column(leaf)
                assert chunk.has_offset_index, (path.name, chunk.path_in_schema)
                assert chunk.has_column_index, (path.name, chunk.path_in_schema)

    meetings = pq.ParquetFile(release / 'meetings.parquet')
    assert meetings.metadata.num_row_groups == 2
    assert meetings.metadata.created_by == f'parquet-cpp-arrow version {pa.__version__}'
    for index in range(2):
        group = meetings.metadata.row_group(index)
        assert group.num_rows <= 2048
        leaves = {group.column(i).path_in_schema: group.column(i) for i in range(group.num_columns)}
        assert leaves['transcripts.list.item.formats.list.item'].has_offset_index
        assert leaves['title'].statistics.has_min_max
    assert meetings.read(columns=['title']).column(0).to_pylist() == [m['title'] for m in fixture['meetings']]


def test_oversized_single_row_refuses_release(tmp_path):
    path = tmp_path / 'channels.parquet'
    pq.write_table(pa.table({'handle': ['X'], 'system_code': ['X'], 'name': ['x' * MAX_RELEASE_ROW_GROUP_BYTES]}),
                   path, compression='zstd', write_page_index=True)
    with pytest.raises(ValueError, match=r'channels\.parquet row group 0 uses .* uncompressed bytes'):
        validate_parquet_fields(build_schema(), [path])


def test_repeated_nulls_keep_the_leaf_index_and_values(tmp_path):
    """A repeated leaf can have more nulls than its page has rows."""
    from viewer_publication.archive_parquet import write_release_parquet

    source = tmp_path / 'ordered.parquet'
    target = tmp_path / 'meetings.parquet'
    references = pa.array([[None, None]] * 2048 + [['listed', None]], type=pa.list_(pa.string()))
    original = pa.table({'document_references': references})
    pq.write_table(original, source)
    settings = dict(profile='whole', delta_columns=[], dictionary_columns=[])
    with pytest.raises(ValueError, match='Native export digest differs'):
        write_release_parquet(source, target, settings, dict(rows=original.num_rows, sha256='0' * 64))
    assert not target.exists()
    with source.open('rb') as raw:
        native = dict(rows=original.num_rows, sha256=file_digest(raw, 'sha256').hexdigest())
    entry = write_release_parquet(source, target, settings, native)
    assert entry['size'] == target.stat().st_size
    assert pq.read_table(target).equals(original)
    metadata = pq.read_metadata(target)
    assert metadata.num_row_groups == 2
    for i in range(2):
        chunk = metadata.row_group(i).column(0)
        assert chunk.has_offset_index and chunk.has_column_index


def test_compact_repeated_values_cannot_bypass_the_group_limit(tmp_path):
    from viewer_publication.archive_schema import MAX_REPEATED_VALUES_PER_GROUP

    path = tmp_path / 'channels.parquet'
    count = MAX_REPEATED_VALUES_PER_GROUP + 1
    repeated = pa.ListArray.from_arrays([0, count], pa.repeat(False, count))
    pq.write_table(pa.table({'handle': ['X'], 'system_code': ['X'], 'values': repeated}), path,
                   compression='zstd', write_page_index=True)
    assert pq.read_metadata(path).row_group(0).total_byte_size < MAX_RELEASE_ROW_GROUP_BYTES
    with pytest.raises(ValueError, match='repeated leaf positions'):
        validate_parquet_fields(build_schema(), [path])

def test_wide_batch_splits_before_row_limit(tmp_path):
    from viewer_publication.archive_parquet import TARGET_GROUP_BYTES, write_release_parquet

    source = tmp_path / 'ordered.parquet'
    target = tmp_path / 'detail.parquet'
    table = pa.table({'selected_text': ['x' * (TARGET_GROUP_BYTES // 8)] * 17})
    pq.write_table(table, source)
    with source.open('rb') as raw:
        native = dict(rows=table.num_rows, sha256=file_digest(raw, 'sha256').hexdigest())
    write_release_parquet(source, target, dict(profile='whole', dictionary_columns=[], delta_columns=[]), native)
    result = pq.ParquetFile(target)
    assert result.metadata.num_row_groups > 1
    assert all(result.metadata.row_group(i).total_byte_size < MAX_RELEASE_ROW_GROUP_BYTES
               for i in range(result.metadata.num_row_groups))
    assert result.read().equals(table)


def test_write_release_parquet_caps_dictionary_page_and_emits_footer_sha256(tmp_path):
    """High-cardinality witness_keys stays within the 48 KiB dictionary cap and emits footer_sha256."""
    import hashlib
    from viewer_publication.archive_parquet import (
        DICTIONARY_PAGE_SIZE_LIMIT,
        parquet_metadata_sha256,
        verify_release_export,
        write_release_parquet,
    )

    rows = [
        [
            hashlib.sha256(f'a-{i}'.encode()).hexdigest()
            + hashlib.sha256(f'b-{i}'.encode()).hexdigest()
            + hashlib.sha256(f'c-{i}'.encode()).hexdigest()
        ]
        for i in range(700)
    ]
    table = pa.table({'witness_keys': pa.array(rows, type=pa.list_(pa.string()))})
    source = tmp_path / 'ordered.parquet'
    # Match native DocSpec output where list child fields stay named `item`.
    pq.write_table(table, source, use_compliant_nested_type=False)
    with source.open('rb') as raw:
        native = dict(name='detail.parquet', rows=table.num_rows, sha256=file_digest(raw, 'sha256').hexdigest())

    settings = dict(profile='ranged', dictionary_columns=['witness_keys.list.item'], delta_columns=[])
    capped = tmp_path / 'detail.parquet'
    entry = write_release_parquet(source, capped, settings, native)

    # Planted negative control: uncapped PyArrow writer (1 MiB default) emits >48 KiB dictionary page.
    uncapped = tmp_path / 'uncapped.parquet'
    with pq.ParquetWriter(
        uncapped, pq.ParquetFile(source).schema_arrow, compression='zstd', compression_level=3,
        data_page_version='1.0', data_page_size=256 * 1024, write_page_index=True, write_batch_size=128,
        use_compliant_nested_type=False, use_dictionary=['witness_keys.list.item'],
        dictionary_pagesize_limit=1024 * 1024,
    ) as writer:
        writer.write_table(table, row_group_size=table.num_rows)

    def dict_span(path):
        col = pq.ParquetFile(path).metadata.row_group(0).column(0)
        if not col.has_dictionary_page or col.dictionary_page_offset is None:
            return 0
        return col.data_page_offset - col.dictionary_page_offset

    assert DICTIONARY_PAGE_SIZE_LIMIT == 48 * 1024
    assert dict_span(uncapped) > DICTIONARY_PAGE_SIZE_LIMIT
    assert dict_span(capped) <= DICTIONARY_PAGE_SIZE_LIMIT
    assert dict_span(capped) < dict_span(uncapped)

    col = pq.ParquetFile(capped).metadata.row_group(0).column(0)
    assert col.has_offset_index and col.has_column_index
    assert pq.read_table(capped).equals(table)

    data = capped.read_bytes()
    footer_len = int.from_bytes(data[-8:-4], 'little')
    assert data[:4] == b'PAR1' and data[-4:] == b'PAR1'
    expected_metadata_sha = hashlib.sha256(data[len(data) - 8 - footer_len : len(data) - 8]).hexdigest()
    trailer_inclusive_sha = hashlib.sha256(data[len(data) - 8 - footer_len :]).hexdigest()
    assert entry['footer_sha256'] == expected_metadata_sha
    assert entry['footer_sha256'] != trailer_inclusive_sha

    for label, payload in [
        ('too-short', b'PAR1'),
        ('bad-leading-magic', b'XXXX' + b'\x00' * 8 + b'PAR1'),
        ('bad-trailing-magic', b'PAR1' + b'\x00' * 8 + b'XXXX'),
        ('zero-length', b'PAR1' + (0).to_bytes(4, 'little') + b'PAR1'),
        ('oversized-length', b'PAR1' + (100).to_bytes(4, 'little') + b'PAR1'),
    ]:
        bad = tmp_path / f'bad-{label}.parquet'
        bad.write_bytes(payload)
        with pytest.raises(ValueError, match='Parquet'):
            parquet_metadata_sha256(bad)

    recorded = dict(native, release_encoding=dict(entry, source_sha256=native['sha256']))
    verify_release_export(entry, [recorded])
    legacy_item = {k: v for k, v in entry.items() if k != 'footer_sha256'}
    verify_release_export(legacy_item, [recorded])
    for bad_footer in ('0' * 64, None, 'not-hex', 'A' * 64):
        tampered = dict(entry, footer_sha256=bad_footer)
        with pytest.raises(ValueError, match='footer_sha256'):
            verify_release_export(tampered, [recorded])

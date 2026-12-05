import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from docspec_client.client import NativeDatasets
from viewer_publication.archive_receipt_backfill import _combine


def test_combine_refuses_overlapping_capture_key(tmp_path):
    def capture_file(name, line, value):
        path = tmp_path / f'{name}.parquet'
        pq.write_table(pa.table(dict(receipt_key=['receipts/a'], receipt_line=[line],
                                     capture_index=[0], original_url=[value])), path)
        return path

    base = capture_file('base', 1, 'https://example.test/held')
    overlap = capture_file('overlap', 1, 'https://example.test/conflict')
    delta = capture_file('delta', 2, 'https://example.test/new')
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        with pytest.raises(ValueError, match=r'delta does not add exactly 1 new keys.*key_overlap.*1'):
            _combine('captures', base, overlap, 1, engine=engine, work=tmp_path / 'refused')
        assert not (tmp_path / 'refused/captures.parquet').exists()
        selector, counts = _combine('captures', base, delta, 1, engine=engine, work=tmp_path / 'accepted')

    assert counts['combined_rows'] == 2
    assert pq.read_table(selector['path'])['original_url'].to_pylist() == [
        'https://example.test/held', 'https://example.test/new']

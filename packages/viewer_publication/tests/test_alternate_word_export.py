from hashlib import sha256
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import alternate_word_export


@pytest.fixture
def inputs(tmp_path):
    originals = tmp_path / 'originals'
    originals.mkdir()
    content = b'retained Word bytes'
    digest = sha256(content).hexdigest()
    text = 'The opening statement is from a different hearing.'
    text_sha = sha256(text.encode()).digest()
    (originals / digest).write_bytes(content)
    row = {
        'body_sha256': digest, 'text_sha256': text_sha.hex(), 'parser_version': 'b' * 64,
        'format': 'docx', 'suffix': '.gz', 'title': 'Opening remarks', 'contributor': 'A witness',
        'issuing_body': 'Senate Committee on Indian Affairs', 'document_date': '2012-01-01',
        'publisher_url': 'https://example.gov/remarks.docx', 'event_source_url': 'https://example.gov/hearing',
        'observed_archive_key': 'e' * 16, 'relationship': 'different_document',
        'receipt_key': 'receipts/example.jsonl.gz', 'receipt_line': 10, 'capture_index': 2,
    }
    keys = {'body_sha': bytes.fromhex(digest), 'parser': 'docx_text', 'parser_version': 'b' * 64}
    body = dict(keys, text=text, text_sha256=text_sha, page_offsets=[])
    reading = dict(keys, status='completed', error_type=None, fields=[{'field': 'word_format', 'value': 'docx'}])
    return (row, body, reading, dict(review_path=tmp_path / 'review.json', body_text=tmp_path / 'body.parquet',
                                    readings=tmp_path / 'readings.parquet', originals=originals,
                                    output=tmp_path / 'output'))


def seal(inputs):
    row, body, reading, paths = inputs
    paths['review_path'].write_text(json.dumps({'version': 1, 'archive_release': 'c' * 64, 'rows': [row]}))
    pq.write_table(pa.Table.from_pylist([body]), paths['body_text'])
    pq.write_table(pa.Table.from_pylist([reading]), paths['readings'])
    return alternate_word_export.build(**paths)


@pytest.mark.parametrize(('relationship', 'equivalent'), [
    ('different_document', None), ('same_document', 'e' * 16), ('unlinked', None),
])
def test_citations_point_to_independent_original(inputs, relationship, equivalent):
    row, body, _reading, paths = inputs
    row['relationship'] = relationship
    if relationship == 'unlinked':
        row['observed_archive_key'] = None
    manifest_path = seal(inputs)
    assert alternate_word_export.build(**paths) == manifest_path
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest_path.stem == sha256(manifest_path.read_bytes()).hexdigest()
    export_path = manifest_path.parent / manifest['parquet']['file']
    assert export_path.stem == sha256(export_path.read_bytes()).hexdigest()
    records = pq.read_table(export_path).to_pylist()
    assert len(records) == 1
    record = records[0]
    digest = row['body_sha256']
    assert (record['source_id'], record['member_key']) == ('archive-word-originals', digest)
    assert record['source_url'].endswith(f'/bodies/sha256/{digest[:2]}/{digest}.gz')
    assert record['saved_body_sha256'] == digest and record['text_sha256'] == body['text_sha256'].hex()
    assert record['equivalent_archive_key'] == equivalent
    assert record['observed_archive_key'] == row['observed_archive_key']
    assert record['page_offsets'] == []


@pytest.mark.parametrize(('target', 'field', 'value', 'error'), [
    (1, 'text', 'text from another source', 'Native readings differ'),
    (1, 'page_offsets', [0], 'Native readings differ'),
    (1, 'body_sha', b'b' * 32, 'exact reviewed Word bodies'),
    (2, 'status', 'error', 'Native readings differ'),
    (0, 'relationship', 'unlinked', 'relationship must agree'),
])
def test_rejects_unreviewed_text_scope_and_relationship(inputs, target, field, value, error):
    inputs[target][field] = value
    with pytest.raises(ValueError, match=error):
        seal(inputs)
    assert not inputs[3]['output'].exists()


def test_rejects_mismatched_original_bytes(inputs):
    row, _body, _reading, paths = inputs
    (paths['originals'] / row['body_sha256']).write_bytes(b'wrong source')
    with pytest.raises(ValueError, match='Retained source bytes differ'):
        seal(inputs)
    assert not paths['output'].exists()

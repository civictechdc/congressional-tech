"""Build the private corpus of independently reviewed archived Word originals."""

import argparse
from datetime import date
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.parquet as pq

from congress_api.retention.r2_edge_rules import PUBLIC_HOSTNAME

FORMAT_PARSER = {'doc': 'doc_text', 'docx': 'docx_text', 'rtf': 'doc_text'}
DIGEST = re.compile(r'[a-f0-9]{64}')
LINK = re.compile(r'[a-f0-9]{16}')
RELATIONSHIPS = {'same_document', 'different_document', 'unlinked'}
REVIEW_COLUMNS = {
    'body_sha256', 'text_sha256', 'parser_version', 'format', 'suffix', 'title',
    'contributor', 'issuing_body', 'document_date', 'publisher_url', 'event_source_url',
    'observed_archive_key', 'relationship', 'receipt_key', 'receipt_line', 'capture_index',
}
SCHEMA = pa.schema([
    ('source_id', pa.string()), ('member_key', pa.string()), ('title', pa.string()), ('body', pa.string()),
    ('source_url', pa.string()), ('page_offsets', pa.list_(pa.int64())),
    ('saved_body_sha256', pa.string()), ('text_sha256', pa.string()),
    ('parser', pa.string()), ('parser_version', pa.string()), ('format', pa.string()),
    ('contributor', pa.string()), ('issuing_body', pa.string()), ('document_date', pa.date32()),
    ('publisher_url', pa.string()), ('event_source_url', pa.string()),
    ('equivalent_archive_key', pa.string()), ('observed_archive_key', pa.string()), ('relationship', pa.string()),
    ('receipt_key', pa.string()), ('receipt_line', pa.int64()), ('capture_index', pa.int64()),
])


def _file_sha(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _load_review(path):
    review = json.loads(Path(path).read_bytes())
    if (set(review) != {'version', 'archive_release', 'rows'} or review['version'] != 1
            or not DIGEST.fullmatch(review['archive_release']) or not review['rows']):
        raise ValueError('A nonempty review pinned to an exact archive release is required')
    for row in review['rows']:
        if (set(row) != REVIEW_COLUMNS
                or any(not DIGEST.fullmatch(row[field]) for field in ('body_sha256', 'text_sha256', 'parser_version'))
                or row['format'] not in FORMAT_PARSER or row['suffix'] not in ('', '.gz')
                or row['relationship'] not in RELATIONSHIPS):
            raise ValueError('Invalid Word review row')
        key = row['observed_archive_key']
        if (key is not None and not LINK.fullmatch(key)) or (key is None) != (row['relationship'] == 'unlinked'):
            raise ValueError('The reviewed relationship must agree with the observed archive key')
        for field in ('publisher_url', 'event_source_url'):
            url = urlsplit(row[field])
            if url.scheme not in ('https', 'http') or not url.hostname:
                raise ValueError(f'Invalid {field}')
        for name in ('title', 'contributor', 'issuing_body', 'receipt_key'):
            if not row[name].strip():
                raise ValueError(f'Missing {name}')
        if (type(row['receipt_line']) is not int or row['receipt_line'] < 1
                or type(row['capture_index']) is not int or row['capture_index'] < 0):
            raise ValueError('An exact capture receipt locator is required')
        date.fromisoformat(row['document_date'])
    return review


def _unique_rows(rows, key, description):
    result = {row[key]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f'Duplicate {description}')
    return result


def _bind_reading(review, text, reading, originals):
    digest = review['body_sha256']
    original = Path(originals) / digest
    if _file_sha(original) != digest:
        raise ValueError(f'Retained source bytes differ from the reviewed hash for {digest}')
    parser = FORMAT_PARSER[review['format']]
    parser_version = review['parser_version']
    content = text['text']
    if (text['parser'] != parser or reading['parser'] != parser
            or text['parser_version'] != parser_version or reading['parser_version'] != parser_version
            or reading['status'] != 'completed' or reading['error_type'] is not None
            or not content.strip() or text['page_offsets'] != []
            or text['text_sha256'].hex() != review['text_sha256']
            or sha256(content.encode()).hexdigest() != review['text_sha256']
            or dict((field['field'], field['value']) for field in reading['fields']).get('word_format')
            != review['format']):
        raise ValueError(f'Native readings differ from the qualified source for {digest}')
    # The raw archive object is stable even when the publisher reuses the same URL for a different document.
    source = f'https://{PUBLIC_HOSTNAME}/bodies/sha256/{digest[:2]}/{digest}{review["suffix"]}'
    return {
        **{name: value for name, value in review.items() if name in SCHEMA.names},
        'source_id': 'archive-word-originals', 'member_key': digest, 'body': content, 'source_url': source,
        'saved_body_sha256': digest, 'parser': parser, 'page_offsets': [],
        'document_date': date.fromisoformat(review['document_date']),
        'equivalent_archive_key': (review['observed_archive_key'] if review['relationship'] == 'same_document' else None),
    }


def _install_immutable(path, output):
    digest = _file_sha(path)
    target = output / (digest + path.suffix)
    try:
        target.hardlink_to(path)
    except FileExistsError:
        if _file_sha(target) != digest:
            raise ValueError(f'Immutable output path is corrupt: {target}') from None
    return target


def build(*, review_path, body_text, readings, originals, output):
    """Bind reviewed identities and retained bytes to the exact scoped native stages."""
    review = _load_review(review_path)
    approved = _unique_rows(review['rows'], 'body_sha256', 'reviewed body')
    text = _unique_rows(pq.read_table(body_text, columns=[
        'body_sha', 'parser', 'parser_version', 'text', 'page_offsets', 'text_sha256',
    ]).to_pylist(), 'body_sha', 'text body')
    settled = _unique_rows(pq.read_table(readings, columns=[
        'body_sha', 'parser', 'parser_version', 'status', 'error_type', 'fields',
    ]).to_pylist(), 'body_sha', 'settled body')
    if {bytes.fromhex(body) for body in approved} != set(text) or set(text) != set(settled):
        raise ValueError('Native stage rows must match the exact reviewed Word bodies')
    rows = [_bind_reading(approved[key.hex()], text[key], settled[key], originals) for key in sorted(text)]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temporary:
        stage = Path(temporary) / 'alternate-word.parquet'
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), stage, compression='zstd')
        export = _install_immutable(stage, output)
        manifest = {
            'version': 1, 'archive_release': review['archive_release'], 'rows': len(rows),
            'review_sha256': _file_sha(review_path), 'native_text_sha256': _file_sha(body_text),
            'native_readings_sha256': _file_sha(readings),
            'parquet': {'file': export.name, 'sha256': export.stem, 'size': export.stat().st_size},
        }
        staged_manifest = Path(temporary) / 'manifest.json'
        staged_manifest.write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n')
        return _install_immutable(staged_manifest, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('review-path', 'body-text', 'readings', 'originals', 'output'):
        parser.add_argument(f'--{argument}', required=True, type=Path)
    print(build(**vars(parser.parse_args())))


if __name__ == '__main__':
    main()

from hashlib import file_digest, sha256
from itertools import chain
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication.archive_vpack import Release, Table, catalog_entries, record_entries, reusable_tables


def test_catalog_includes_empty_tables_and_rows_keep_published_composite_keys(tmp_path):
    definitions = [
        ('bill_actions', ['bill_id', 'action_index'], dict(bill_id=['117-s-475', '117-s-475'], action_index=[0, 1],
                                                          action_text=['Sent to the President', 'Signed'])),
        ('url_variants', ['canonical_url', 'variant_url'], dict(canonical_url=[], variant_url=[])),
    ]
    tables = []
    for table, keys, rows in definitions:
        name = f'{table}.parquet'
        pq.write_table(pa.table(rows), tmp_path / name)
        tables.append(dict(name=name, available=True, columns=[dict(name=key) for key in keys], purpose=table,
                           description='Description', row_meaning='Row', identity=dict(kind='primary_key', fields=keys)))
    schema_path = tmp_path / 'schema.json'
    schema_path.write_text(json.dumps(dict(files=tables, recipes=[], relationships=[
        dict(id='external_bill', available=True, source=dict(table='bill_actions'), target=dict(upstream='bills')),
    ])))
    files = []
    for n, name in chain(((len(values[next(iter(values))]), f'{table}.parquet') for table, _, values in definitions),
                         [(0, 'schema.json')]):
        path = tmp_path / name
        with path.open('rb') as stream:
            files.append(dict(name=name, rows=n, size=path.stat().st_size, sha256=file_digest(stream, 'sha256').hexdigest(),
                              row_range=None, shard=None))
    identity = [1, [[file[key] for key in ('name', 'sha256', 'size', 'rows')] for file in files]]
    release_id = sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    (tmp_path / 'manifest.json').write_text(json.dumps(dict(schema_version=1, release_id=release_id, files=files)))

    release = Release.open(tmp_path, release_id)
    indexed, empty = [entry.payload for entry in catalog_entries(release)]
    assert indexed['record_search'] and indexed['relationships'] == ['external_bill']
    assert empty['table'] == 'url_variants' and empty['rows'] == 0 and not empty['record_search']
    records = list(record_entries(release, release.tables[0], {}))
    assert records[0].payload['key'] == {'bill_id': '117-s-475', 'action_index': 0}
    assert records[0].record_id != records[1].record_id
    assert all(not entry.payload['record_search'] for entry in catalog_entries(release, include_records=False))

    schema_path.write_text('{}')
    with pytest.raises(ValueError, match='checksum mismatch for schema.json'):
        Release.open(tmp_path, release_id)


def test_release_refresh_checks_table_and_context_bytes(tmp_path):
    names = ('bills', 'bill_actions', 'people')
    current = [dict(name=f'{name}.parquet', sha256=name, rows=1) for name in names]
    schema = dict(name='schema.json', sha256='schema')
    tables = tuple(Table(name, {}, (file,)) for name, file in zip(names, current))
    release = Release(tmp_path, {'files': [*current, schema]}, 'unused', {}, tables)
    assert reusable_tables(release, {'source_files': [*current, schema]}) == set(names)

    old_bills = dict(current[0], sha256='old bills')
    assert reusable_tables(release, {'source_files': [old_bills, *current[1:], schema]}) == {'people'}
    assert reusable_tables(release, {'source_files': [*current, dict(schema, sha256='old schema')]}) == set()

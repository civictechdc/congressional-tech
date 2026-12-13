"""Check VPack catalog and record keys against the exact published Parquet release."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import file_digest
from itertools import zip_longest
import json
from pathlib import Path
import sqlite3

import pyarrow.parquet as pq


def verify(source, index):
    archive = json.loads((source / 'manifest.json').read_bytes())
    schema = json.loads((source / 'schema.json').read_bytes())
    pack = json.loads((index / 'manifest.json').read_bytes())
    with (source / 'manifest.json').open('rb') as manifest:
        source_sha = file_digest(manifest, 'sha256').hexdigest()
    if (archive['release_id'] != pack['release_id'] or source_sha != pack['source_manifest_sha256']
        or archive['files'] != pack['source_files']):
        raise ValueError('The archive and VPack manifests refer to different published files')

    sources = defaultdict(list)
    for file in archive['files']:
        if file['name'].endswith('.parquet'):
            sources[file['shard'] or Path(file['name']).stem].append(file)
    identities = {item['name'].removesuffix('.parquet'): item['identity']['fields'] for item in schema['files']}
    catalog = {item['table']: item for item in pack['tables']}
    if set(catalog) != set(sources) or len(catalog) != len(pack['tables']):
        raise ValueError('VPack catalog coverage differs from the published release')

    records = defaultdict(list)
    for shard in pack['packs'].values():
        if shard['table'] is not None:
            records[shard['table']].append(shard)
    sentinel = object()
    counts = {}
    uri = (index / 'search.sqlite').resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for table, item in catalog.items():
            files = sorted(sources[table], key=lambda file: file['row_range'] or [0])
            count = sum(file['rows'] for file in files)
            if count != item['rows'] or item['key_fields'] != identities[table]:
                raise ValueError(f'Published row coverage or key declaration differs for {table}')
            counts[table] = {'parquet_rows': count, 'verified_record_keys': 0}
            if not item['record_search']:
                if table in records:
                    raise ValueError(f'Unexpected record packs for {table}')
                continue
            shards = sorted(records[table], key=lambda shard: shard['first'])
            sql = "SELECT json_extract(payload, '$.key') FROM entries WHERE id >= ? AND id < ? AND table_name = ? ORDER BY id"
            actual = (json.loads(row[0]) for shard in shards for row in
                      db.execute(sql, (shard['first'], shard['first'] + shard['rows'], table)))

            def expected():
                for file in files:
                    Parquet = pq.ParquetFile(source / file['name'])
                    for batch in Parquet.iter_batches(columns=identities[table], batch_size=4096, use_threads=False):
                        for record in batch.to_pylist():
                            yield {key: value.hex() if isinstance(value, bytes) else value for key, value in record.items()}

            verified = 0
            for number, (written, published) in enumerate(zip_longest(actual, expected(), fillvalue=sentinel)):
                if written != published:
                    raise ValueError(f'Locator differs from Parquet in {table} at row {number}')
                verified += 1
            if verified != count:
                raise ValueError(f'Locator count differs from Parquet for {table}')
            counts[table]['verified_record_keys'] = verified

    return dict(release_id=pack['release_id'], tables=counts,
                parquet_rows=sum(item['parquet_rows'] for item in counts.values()),
                verified_record_keys=sum(item['verified_record_keys'] for item in counts.values()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--index', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.source, args.index), indent=2))

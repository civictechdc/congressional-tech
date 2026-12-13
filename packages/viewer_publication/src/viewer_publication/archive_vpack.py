"""Build a BGE Small VPack index from a verified, local Congressional Tech release."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import fcntl
from hashlib import file_digest, sha256
from itertools import islice
import json
from errno import EXDEV
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic
from typing import NamedTuple

from .archive_search_fields import METADATA_SEARCH

MODEL = 'BAAI/bge-small-en-v1.5'
DIMENSIONS = 384
FORMAT_VERSION = 1
SHARD_ROWS = 65_536
ENCODE_BATCH = 2048
RECORD_CONTEXT = {'bill_actions': 'bills', 'roll_call_votes': 'bills', 'recordings': 'videos'}

# Additional descriptive rows. Each group's fields are in display order.
EXTRA_FIELDS = {
    'bill_actions': (('action_text', 'action_type'), ('action_type', 'stage', 'action_code')),
    'channels': (('title', 'committee_label', 'handle'), ('committee_label', 'role')),
    'committees': (('name',), ('chamber', 'committee_type', 'names')),
    'corrections': (('identity_note', 'original_url'), ('identity_note', 'decision_id')),
    'members': (('name',), ('terms', 'cross_ids')),
    'recordings': ((), ('recording_scope',)),
    'roll_call_votes': (('vote_title', 'question', 'vote_question_text'),
                        ('vote_desc', 'vote_question_text', 'result', 'chamber')),
}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY,
    table_name TEXT NOT NULL,
    record_id TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS keyword USING fts5(
    title, text, identifiers, tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS packs (name TEXT PRIMARY KEY, metadata TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS build (release_id TEXT PRIMARY KEY, config TEXT NOT NULL);
'''


def encode_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def components(value):
    if value is None or isinstance(value, (bool, bytes, bytearray)):
        return []
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [item for element in islice(value, 8) for item in components(element)]
    text = ' '.join(str(value).split())
    return [text[:420]] if text else []


def field_text(row, fields):
    return list(dict.fromkeys(text for key in fields for text in components(row.get(key))))


def published_key(value):
    return bytes(value).hex() if isinstance(value, (bytes, bytearray)) else value


class Entry(NamedTuple):
    record_id: str
    text: str
    identifiers: str
    payload: dict


@dataclass(frozen=True)
class Table:
    name: str
    schema: dict
    files: tuple[dict, ...]

    @property
    def count(self):
        return sum(file['rows'] for file in self.files)

    @property
    def searchable(self):
        return self.name in METADATA_SEARCH or self.name in EXTRA_FIELDS


@dataclass(frozen=True)
class Release:
    root: Path
    manifest: dict
    manifest_sha256: str
    schema: dict
    tables: tuple[Table, ...]

    @property
    def id(self):
        return self.manifest['release_id']

    @classmethod
    def open(cls, root, expected):
        import pyarrow.parquet as pq

        manifest_path = root / 'manifest.json'
        manifest = json.loads(manifest_path.read_bytes())
        files = manifest['files']
        identity = [1, [[file[key] for key in ('name', 'sha256', 'size', 'rows')] for file in files]]
        if manifest['schema_version'] != 1 or sha256(encode_json(identity).encode()).hexdigest() != expected or manifest['release_id'] != expected:
            raise ValueError('Archive manifest does not identify the requested release')
        groups = {}
        for file in files:
            name = file['name']
            if not re.fullmatch(r'[a-z0-9_]+(?:-\d{5})?\.(?:parquet|json)', name):
                raise ValueError(f'Unexpected release file {name!r}')
            path = root / name
            if path.stat().st_size != file['size'] or digest(path) != file['sha256']:
                raise ValueError(f'Release checksum mismatch for {name}')
            if path.suffix == '.parquet':
                if pq.ParquetFile(path).metadata.num_rows != file['rows']:
                    raise ValueError(f'Release row count mismatch for {name}')
                groups.setdefault(file.get('shard') or path.stem, []).append(file)
        if len({file['name'] for file in files}) != len(files) or 'schema.json' not in {file['name'] for file in files}:
            raise ValueError('Archive manifest has missing or repeated source files')
        schema = json.loads((root / 'schema.json').read_bytes())
        schemas = {file['name'].removesuffix('.parquet'): file for file in schema['files'] if file.get('available', True)}
        if groups.keys() != schemas.keys():
            raise ValueError('Published table schema and manifest differ')
        tables = []
        for name, members in sorted(groups.items()):
            members.sort(key=lambda member: member['row_range'] or [0, member['rows']])
            offset = 0
            for file in members:
                if file['row_range'] != (None if len(members) == 1 and not file.get('shard') else [offset, offset + file['rows']]):
                    raise ValueError(f'Overlapping or missing source rows in {name}')
                offset += file['rows']
            tables.append(Table(name, schemas[name], tuple(members)))
        return cls(root, manifest, digest(manifest_path), schema, tuple(tables))

    def rows(self, table, fields):
        import pyarrow.parquet as pq

        for file in table.files:
            reader = pq.ParquetFile(self.root / file['name'])
            columns = sorted(set(fields) & set(reader.schema_arrow.names))
            if table.searchable:
                expected = table.schema['identity']['fields']
                if table.schema['identity']['kind'] != 'primary_key' or not set(expected) <= set(columns):
                    raise ValueError(f'{table.name} is missing its physical key columns')
            for batch in reader.iter_batches(batch_size=4096, columns=columns, use_threads=False):
                yield from batch.to_pylist()


def catalog_entries(release, *, include_records=True):
    for table in release.tables:
        schema = table.schema
        relationships = [item for item in release.schema['relationships'] if item['available'] and
                         any(item[side].get('table') == table.name for side in ('source', 'target'))]
        recipes = [item for item in release.schema['recipes'] if item['available'] and table.name in item['requires']]
        title = schema['purpose']
        description = schema['description']
        terms = ' '.join([table.name.replace('_', ' '), title, description, schema['row_meaning']])
        columns = ', '.join(field['name'].replace('_', ' ') for field in schema['columns'][:20])
        sql_preview = ', '.join(item['title'] for item in recipes[:4])
        text = f'{terms} Fields: {columns}. Related queries: {sql_preview}'
        payload = dict(id=f'table:{table.name}', table=table.name, title=title, summary=description,
                       rows=table.count, key_fields=schema['identity']['fields'],
                       record_search=include_records and table.searchable and table.count > 0,
                       relationships=[item['id'] for item in relationships],
                       recipes=[item['id'] for item in recipes], files=[f['name'] for f in table.files])
        yield Entry(payload['id'], text, table.name.replace('_', ' '), payload)


def projection(table):
    if table in METADATA_SEARCH:
        spec = METADATA_SEARCH[table]['snippetSourceFields']
        return tuple(spec['title']), tuple(dict.fromkeys((*spec['body'], *spec['summary'])))
    return EXTRA_FIELDS[table]


def context_labels(release):
    lookups = {}
    for table in release.tables:
        if table.name == 'bills':
            lookups['bills'] = {row['bill_id']: field_text(row, ('short_title', 'title', 'policy_area'))
                                for row in release.rows(table, ('bill_id', 'short_title', 'title', 'policy_area'))}
        elif table.name == 'videos':
            lookups['videos'] = {row['video_key']: field_text(row, ('title', 'source_description'))
                                 for row in release.rows(table, ('video_key', 'title', 'source_description'))}
    return lookups


def record_entries(release, table, lookups):
    titles, bodies = projection(table.name)
    keys = table.schema['identity']['fields']
    fields = set((*titles, *bodies, *keys))
    if table.name == 'roll_call_votes':
        fields.add('bill_id')
    for row in release.rows(table, fields):
        values = [published_key(row[key]) for key in keys]
        if any(value is None for value in values):
            raise ValueError(f'Absent published key in {table.name}')
        identifiers = ' '.join(str(value) for value in values)
        record_id = f'{table.name}:' + (str(values[0]) if len(values) == 1 else encode_json(values))
        title_values = field_text(row, titles)
        body_values = field_text(row, bodies)
        if table.name in ('bill_actions', 'roll_call_votes'):
            body_values += lookups.get('bills', {}).get(row.get('bill_id'), [])[:2]
        if table.name == 'recordings':
            title_values = lookups.get('videos', {}).get(row['video_key'], [])[:1]
        title = title_values[0] if title_values else f"{table.name.replace('_', ' ').capitalize()} {identifiers}"
        body_values = [part for part in dict.fromkeys((*title_values[1:], *body_values)) if part != title]
        summary = ' · '.join(body_values)[:640]
        text = f"{table.name.replace('_', ' ')}. {title}. {summary}".strip()
        payload = dict(id=record_id, table=table.name, title=title, summary=summary, key=dict(zip(keys, values)))
        yield Entry(record_id, text, identifiers, payload)


def reusable_tables(release, previous):
    """A carried pack needs the same schema, table files and context files."""
    old = {entry['name']: entry for entry in previous['source_files']}
    new = {entry['name']: entry for entry in release.manifest['files']}
    if new['schema.json'] != old.get('schema.json'):
        return set()
    tables = {table.name: table for table in release.tables}
    return {
        name for name, table in tables.items()
        if table.searchable and all(
            old.get(file['name']) == file
            for dependency in (name, RECORD_CONTEXT.get(name)) if dependency in tables
            for file in tables[dependency].files
        )
    }


def build(release, out, mode, browser_only=False, *, reuse_index=None):
    import numpy as np
    from fast_bge_small import FastBgeSmall
    from fast_bge_small.tokenizer import BGE_QUERY_PREFIX
    from fast_shared.vpack_compressed import open_vpack_v3, write_vpack_v3

    started = monotonic()
    out.mkdir(parents=True, exist_ok=True)
    engine = FastBgeSmall(default_mode=mode, enable_ane=mode in ('ane', 'hetero'), warmup=False,
                          local_files_only=True, cpu_threads=2)
    try:
        if mode == 'ane' and not engine.ane_available:
            raise RuntimeError(f'BGE ANE initialization failed: {engine.ane_fallback_reason}')
        weights = digest(engine.paths.weights_npz)
        config = dict(version=FORMAT_VERSION, mode=mode, model=MODEL, weights_sha256=weights,
                      tokenizer_sha256=digest(engine.paths.tokenizer_json), query_prefix=BGE_QUERY_PREFIX,
                      catalog_only=browser_only)
        with closing(sqlite3.connect(out / 'search.sqlite', uri=True)) as db:
            db.executescript(SCHEMA)
            existing, = db.execute('SELECT count(*) FROM build').fetchone()
            if existing and db.execute('SELECT release_id,config FROM build').fetchall() != [(release.id, encode_json(config))]:
                raise ValueError('Index directory already belongs to another release or build configuration')
            db.execute('INSERT OR IGNORE INTO build VALUES (?,?)', (release.id, encode_json(config)))
            db.commit()
            packs = {name: json.loads(metadata) for name, metadata in db.execute('SELECT name,metadata FROM packs')}
            reusable, prior = set(), None
            if reuse_index and not browser_only:
                if reuse_index.resolve() == out.resolve():
                    raise ValueError('The previous index and the output directory must differ')
                candidate = json.loads((reuse_index / 'manifest.json').read_bytes())
                if all(candidate.get(key) == value for key, value in config.items()):
                    prior = candidate
                    reusable = reusable_tables(release, prior)
                    uri = (reuse_index / 'search.sqlite').resolve().as_uri() + '?mode=ro&immutable=1'
                    db.execute('ATTACH DATABASE ? AS previous', (uri,))
                    previous_build = db.execute('SELECT release_id,config FROM previous.build').fetchall()
                    previous_packs = {name: json.loads(data) for name, data in db.execute('SELECT name,metadata FROM previous.packs')}
                    if previous_build != [(prior['release_id'], encode_json(config))] or previous_packs != prior['packs']:
                        raise ValueError('Previous pack inventory differs from its row map')

            def reuse(name, table, rows, entries=None):
                if prior is None or name not in prior['packs']:
                    return False
                old = prior['packs'][name]
                if table not in reusable:
                    if entries is None or old['rows'] != rows:
                        return False
                    retained = db.execute('''SELECT e.record_id,e.payload,k.text,k.identifiers
                        FROM previous.entries e JOIN previous.keyword k ON k.rowid=e.id
                        WHERE e.id>=? AND e.id<? AND e.table_name=? ORDER BY e.id''',
                        (old['first'], old['first'] + rows, table))
                    if not all(original == (entry.record_id, encode_json(entry.payload), entry.text, entry.identifiers)
                               for original, entry in zip(retained, entries, strict=True)):
                        return False
                if (old['table'], old['rows'], old['file'], old['rerank']) != (
                    table, rows, f'{name}.vpack', f'{name}.rerank.f16'
                ):
                    raise ValueError(f'Unexpected retained pack mapping for {name}')
                if name in packs:
                    if packs[name]['rows'] != rows or not all((out / packs[name][key]).is_file() for key in ('file', 'rerank')):
                        raise ValueError(f'Incomplete retained pack {name}')
                    return True
                with TemporaryDirectory(prefix='.pack-', dir=out) as stage:
                    staging = Path(stage)
                    with open_vpack_v3(reuse_index / old['file'], trusted_sidecar_digest=old['sha256']) as source:
                        if (source.header['packId'], source.header['sourceManifestDigest'],
                            source.header['modelId'], source.index.num_vectors, source.index.dim, source.index.codec) != (
                            f"{prior['release_id']}:{name}", f"sha256:{prior['source_manifest_sha256']}", MODEL,
                            rows, DIMENSIONS, 'gw1b_fwht'
                        ) or source.index.rerank_fp16 is None:
                            raise ValueError(f'Unexpected retained embedding data for {name}')
                        prior_rerank_digest = source.header.get('rerankSidecarSha256')
                        pack_digest = write_vpack_v3(staging / old['file'], source.index, model_id=MODEL,
                                                     pack_id=f'{release.id}:{name}', rerank_sidecar=True,
                                                     source_manifest_digest=f'sha256:{release.manifest_sha256}')
                    sidecar = staging / old['rerank']
                    if prior_rerank_digest == 'sha256:' + digest(sidecar):
                        # Completed sidecars are immutable and replaced atomically by builders.
                        linked = staging / '.retained-rerank'
                        try:
                            linked.hardlink_to(reuse_index / old['rerank'])
                        except OSError as exc:
                            if exc.errno != EXDEV:
                                raise
                        else:
                            sidecar = linked
                    sidecar.replace(out / old['rerank'])
                    (staging / old['file']).replace(out / old['file'])
                with db:
                    first, = db.execute('SELECT coalesce(max(id),0)+1 FROM entries').fetchone()
                    bounds = (first - old['first'], old['first'], old['first'] + rows)
                    entries = db.execute('''INSERT INTO entries
                        SELECT id+?, table_name, record_id, payload FROM previous.entries
                        WHERE id>=? AND id<? AND table_name=? ORDER BY id''', (*bounds, table))
                    keyword = db.execute('''INSERT INTO keyword(rowid,title,text,identifiers)
                        SELECT rowid+?,title,text,identifiers FROM previous.keyword
                        WHERE rowid>=? AND rowid<? ORDER BY rowid''', bounds)
                    if entries.rowcount != rows or keyword.rowcount != rows:
                        raise ValueError(f'Incomplete retained row map for {name}')
                    pack = dict(old, first=first, sha256=pack_digest, reused_from=prior['release_id'])
                    db.execute('INSERT INTO packs VALUES (?,?)', (name, encode_json(pack)))
                packs[name] = pack
                print(f'{name}: reused {rows:,} embeddings', flush=True)
                return True

            def write(name, entries):
                if name in packs:
                    pack = packs[name]
                    if len(entries) != pack['rows'] or not (out / pack['file']).is_file():
                        raise ValueError(f'Incomplete retained pack {name}')
                    if pack['rerank'] and not (out / pack['rerank']).is_file():
                        raise ValueError(f'Incomplete rerank file for {name}')
                    return
                tick = monotonic()
                # Repeated action and status text shares one embedding inside each shard.
                texts = list(dict.fromkeys(entry.text for entry in entries))
                positions = {text: idx for idx, text in enumerate(texts)}
                vectors = np.empty((len(texts), DIMENSIONS), dtype=np.float32)
                for start in range(0, len(texts), ENCODE_BATCH):
                    chunk = texts[start:start + ENCODE_BATCH]
                    vectors[start:start + len(chunk)] = engine.encode_texts(chunk, mode=mode)
                if not np.isfinite(vectors).all() or (np.linalg.norm(vectors, axis=1) < .99).any():
                    raise ValueError(f'BGE produced invalid embeddings for {name}')
                filename = f'{name}.vpack'
                rerank = f'{name}.rerank.f16'
                model_rows = vectors[[positions[entry.text] for entry in entries]]
                with TemporaryDirectory(prefix='.pack-', dir=out) as stage:
                    staging = Path(stage)
                    pack_digest = write_vpack_v3(staging / filename, model_rows, codec='gw1b_fwht', model_id=MODEL,
                                                 pack_id=f'{release.id}:{name}', use_metal=False,
                                                 source_manifest_digest=f'sha256:{release.manifest_sha256}',
                                                 include_rerank_fp16=name != 'catalog', rerank_sidecar=name != 'catalog')
                    if name != 'catalog':
                        (staging / rerank).replace(out / rerank)
                    (staging / filename).replace(out / filename)
                with db:
                    first, = db.execute('SELECT coalesce(max(id),0)+1 FROM entries').fetchone()
                    db.executemany('INSERT INTO entries VALUES (?,?,?,?)',
                          ((first + i, entry.payload['table'], entry.record_id, encode_json(entry.payload))
                           for i, entry in enumerate(entries)))
                    db.executemany('INSERT INTO keyword(rowid,title,text,identifiers) VALUES (?,?,?,?)',
                          ((first + i, entry.payload['title'], entry.text, entry.identifiers)
                           for i, entry in enumerate(entries)))
                    pack = dict(file=filename, sha256=pack_digest, rerank=rerank if name != 'catalog' else None,
                                rows=len(entries), first=first, table=None if name == 'catalog' else entries[0].payload['table'],
                                unique_texts=len(texts))
                    db.execute('INSERT INTO packs VALUES (?,?)', (name, encode_json(pack)))
                packs[name] = pack
                print(f'{name}: {len(entries):,} rows from {len(texts):,} texts in {monotonic() - tick:.2f} s', flush=True)

            catalog = list(catalog_entries(release, include_records=not browser_only))
            write('catalog', catalog)
            if not browser_only:
                lookups = context_labels(release)
                for table in release.tables:
                    if not table.searchable:
                        continue
                    observed = 0
                    entries = None
                    for shard in range((table.count + SHARD_ROWS - 1) // SHARD_ROWS):
                        rows = min(SHARD_ROWS, table.count - observed)
                        name = f'{table.name}-{shard:04d}'
                        if entries is None and reuse(name, table.name, rows):
                            observed += rows
                            continue
                        if entries is None:
                            entries = islice(record_entries(release, table, lookups), observed, None)
                        items = list(islice(entries, SHARD_ROWS))
                        if len(items) != rows:
                            raise ValueError(f'Incomplete record projection for {table.name}')
                        if not reuse(name, table.name, rows, items):
                            write(name, items)
                        observed += len(items)
                    if observed != table.count or (entries is not None and next(entries, None) is not None):
                        raise ValueError(f'Record projection row count differs for {table.name}')

            for table in release.tables:
                if not browser_only and table.searchable and sum(p['rows'] for p in packs.values() if p['table'] == table.name) != table.count:
                    raise ValueError(f'Index row coverage differs for {table.name}')
            if packs['catalog']['rows'] != len(release.tables):
                raise ValueError('Catalog index does not cover every source table')
            manifest = dict(**config, release_id=release.id, source_manifest_sha256=release.manifest_sha256,
                            dimensions=DIMENSIONS, source_files=release.manifest['files'],
                            tables=[entry.payload for entry in catalog], packs=dict(sorted(packs.items())))
            labels = [f"{entry.payload['table']} · {entry.payload['title']}" for entry in catalog]
            (out / '.catalog-labels.json').write_text(encode_json(labels) + '\n')
            (out / '.catalog-labels.json').replace(out / 'catalog-labels.json')
            temporary = out / '.manifest.json'
            temporary.write_text(encode_json(manifest) + '\n')
            temporary.replace(out / 'manifest.json')
            print(f'Built {len(catalog)} table entries and {sum(p["rows"] for p in packs.values()) - len(catalog):,} records in {monotonic() - started:.2f} s', flush=True)
    finally:
        engine.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='Local directory containing the published archive release')
    parser.add_argument('--release', required=True, help='Expected public archive release ID')
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--mode', choices=('cpu', 'ane', 'gpu', 'hetero'), default='hetero')
    parser.add_argument('--catalog-only', action='store_true')
    parser.add_argument('--reuse-index', type=Path, help='Reuse embeddings for unchanged tables from a completed previous index')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / '.build.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, 'Another VPack build owns this output directory.\n')
        build(Release.open(args.source, args.release), args.out, args.mode, args.catalog_only, reuse_index=args.reuse_index)


if __name__ == '__main__':
    main()

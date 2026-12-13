"""Serve a verified Congressional Tech data-search index over a small read-only HTTP API."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
from urllib.parse import urlsplit

from .archive_vpack import DIMENSIONS, FORMAT_VERSION, MODEL, digest, encode_json

MODES = ('semantic', 'keyword', 'hybrid')
MAX_QUERY = 1000
MAX_LIMIT = 25
STOP = frozenset('a about an and are can did do does for from how i in is me of on or show that the to was were what when where which who with'.split())


class ReleaseMismatch(ValueError):
    """The search index and reader are serving different archive releases."""


class ArchiveVPack:
    def __init__(self, root: Path):
        from fast_shared.vpack_compressed import open_vpack_v3
        from fast_bge_small import FastBgeSmall
        from fast_bge_small.tokenizer import BGE_QUERY_PREFIX

        self.root = root
        self.manifest = json.loads((root / 'manifest.json').read_bytes())
        if (self.manifest['version'], self.manifest['model'], self.manifest['dimensions'],
            self.manifest['query_prefix']) != (FORMAT_VERSION, MODEL, DIMENSIONS, BGE_QUERY_PREFIX):
            raise ValueError('This VPack requires a different search runtime')
        self.query_prefix = BGE_QUERY_PREFIX
        self.release = self.manifest['release_id']
        self.tables = {table['table']: table for table in self.manifest['tables']}
        self.packs = self.manifest['packs']
        self.reader = (root / 'search.sqlite').resolve().as_uri() + '?mode=ro&immutable=1'
        self.lock = Lock()
        self.stack = ExitStack()
        try:
            with closing(sqlite3.connect(self.reader, uri=True)) as db:
                if db.execute('SELECT release_id FROM build').fetchall() != [(self.release,)]:
                    raise ValueError('The row map belongs to another archive release')
                if {name: json.loads(value) for name, value in db.execute('SELECT name,metadata FROM packs')} != self.packs:
                    raise ValueError('The row map and the pack manifest disagree')
            self.index = {}
            for name, pack in self.packs.items():
                index = self.stack.enter_context(open_vpack_v3(root / pack['file'], trusted_sidecar_digest=pack['sha256']))
                if (index.header['packId'], index.header['sourceManifestDigest'], index.header['modelId']) != (
                    f'{self.release}:{name}', 'sha256:' + self.manifest['source_manifest_sha256'], MODEL
                ):
                    raise ValueError(f'Unexpected pack provenance for {name}')
                vectors = index.index
                if vectors.num_vectors != pack['rows'] or vectors.dim != DIMENSIONS or vectors.codec != 'gw1b_fwht':
                    raise ValueError(f'Unexpected pack shape for {name}')
                if name != 'catalog' and vectors.rerank_fp16 is None:
                    raise ValueError(f'Missing rerank vectors for {name}')
                self.index[name] = index
            self.engine = FastBgeSmall(default_mode='cpu', enable_ane=False, cpu_threads=2,
                                       warmup=False, local_files_only=True)
            self.stack.callback(self.engine.close)
            if (digest(self.engine.paths.weights_npz) != self.manifest['weights_sha256'] or
                digest(self.engine.paths.tokenizer_json) != self.manifest['tokenizer_sha256']):
                raise ValueError('Query BGE weights and tokenizer differ from the build')
            self.embed('congressional archive')
        except BaseException:
            self.stack.close()
            raise

    def close(self):
        self.stack.close()

    def embed(self, query):
        with self.lock:
            return self.engine.encode_texts(query, is_query=True, add_query_prefix=True, mode='cpu')

    def semantic(self, vector, names, limit):
        scored = []
        for name in names:
            pack = self.packs[name]
            # Small catalogs have no rerank file. For records, rerank the packed
            # shortlist in the original BGE space, so scores compare across packs.
            ids, scores = self.index[name].search_dense(vector, k=limit, rerank_top_r=160,
                                                        use_metal=False, query_bits=4)
            scored.extend((pack['first'] + int(i), float(score)) for i, score in zip(ids, scores) if i >= 0)
        return sorted(scored, key=lambda item: (-item[1], item[0]))[:limit]

    def keyword(self, db, query, *, first, last, limit, tables=None):
        terms = [token for token in re.findall(r'[^\W_]+', query.casefold()) if token not in STOP]
        if not terms:
            return []
        expression = ' OR '.join(f'"{term}"' for term in tuple(dict.fromkeys(terms))[:16])
        sql = 'SELECT keyword.rowid, -bm25(keyword, 3.0, 1.0, 4.0) AS relevance FROM keyword'
        if tables is not None:
            sql += ' JOIN entries ON entries.id = keyword.rowid'
        sql += ' WHERE keyword MATCH ? AND keyword.rowid BETWEEN ? AND ?'
        params = [expression, first, last]
        if tables is not None:
            sql += ' AND entries.table_name IN (' + ','.join('?' for _ in tables) + ')'
            params.extend(tables)
        sql += ' ORDER BY relevance DESC, keyword.rowid LIMIT ?'
        return db.execute(sql, (*params, limit)).fetchall()

    def exact(self, db, query, tables, limit):
        if re.search(r'\s', query):
            return []
        keys = [query, *(f'{table}:{query}' for table in tables)]
        placeholders = ','.join('?' for _ in keys)
        return [(row, 1.0) for row, table in db.execute(
            f'SELECT id, table_name FROM entries WHERE record_id IN ({placeholders}) ORDER BY id', keys
        ) if table in tables][:limit]

    def search(self, query, *, mode='hybrid', limit=10, tables=None, include_records=True):
        if not isinstance(query, str) or not (1 <= len(query.strip()) <= MAX_QUERY):
            raise ValueError('Enter a search query of 1 to 1000 characters')
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            raise ValueError('Limit must be from 1 to 25')
        if mode not in MODES or (tables is not None and (not tables or not set(tables) <= self.tables.keys())):
            raise ValueError('Choose a supported mode and published table')
        scope = set(tables) if tables is not None else set(self.tables)
        record_packs = [name for name, pack in self.packs.items() if pack['table'] in scope] if include_records else []
        catalog = self.packs['catalog']
        first, last = catalog['first'], catalog['first'] + catalog['rows'] - 1
        depth = max(limit, 20) if mode == 'hybrid' else limit
        query = query.strip()
        with closing(sqlite3.connect(self.reader, uri=True)) as db:
            semantic_catalog, semantic_rows, keyword_catalog, keyword_rows, exact = [], [], [], [], []
            if mode != 'keyword':
                vector = self.embed(query)
                semantic_catalog = self.semantic(vector, ('catalog',), depth)
                semantic_rows = self.semantic(vector, record_packs, depth)
            if mode != 'semantic':
                keyword_catalog = self.keyword(db, query, first=first, last=last, limit=depth)
                if record_packs:
                    last_record = max(self.packs[name]['first'] + self.packs[name]['rows'] - 1 for name in record_packs)
                    keyword_rows = self.keyword(db, query, first=last + 1, last=last_record, limit=depth, tables=tables)
                    exact = self.exact(db, query, scope, limit)
            if mode == 'hybrid':
                datasets = combine(semantic_catalog, keyword_catalog)
                records = combine(semantic_rows, keyword_rows, exact=exact)
            elif mode == 'semantic':
                datasets, records = semantic_catalog, semantic_rows
            else:
                datasets, records = keyword_catalog, exact + [(row, score) for row, score in keyword_rows if row not in dict(exact)]
            return dict(release_id=self.release, model=MODEL, mode=mode,
                        datasets=read_hits(db, datasets[:limit]), records=read_hits(db, records[:limit]))


def combine(*ranks, exact=()):
    scores = {}
    for rank in ranks:
        for place, (row, _) in enumerate(rank, 1):
            scores[row] = scores.get(row, 0.0) + 1.0 / (60 + place)
    exact_rows = dict(exact)
    return list(exact) + sorted(((row, score) for row, score in scores.items() if row not in exact_rows),
                               key=lambda item: (-item[1], item[0]))


def read_hits(db, hits):
    if not hits:
        return []
    placeholders = ','.join('?' for _ in hits)
    payloads = dict(db.execute(f'SELECT id,payload FROM entries WHERE id IN ({placeholders})',
                               tuple(row for row, _ in hits)))
    return [dict(json.loads(payloads[row]), score=round(score, 7)) for row, score in hits]


def handler_for(index, allow_origin):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def send_json(self, status, value):
            data = encode_json(value).encode()
            self.send_response(status)
            if allow_origin and self.headers.get('Origin') == allow_origin:
                self.send_header('Access-Control-Allow-Origin', allow_origin)
                self.send_header('Vary', 'Origin')
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_OPTIONS(self):
            if self.path != '/v1/search-data' or not allow_origin or self.headers.get('Origin') != allow_origin:
                self.send_json(404, {'error': 'Route unavailable'})
                return
            self.send_response(204)
            self.send_header('Access-Control-Allow-Origin', allow_origin)
            self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
            self.send_header('Vary', 'Origin')
            self.end_headers()

        def do_GET(self):
            if self.path == '/v1/catalog':
                self.send_json(200, dict(release_id=index.release, model=MODEL, tables=list(index.tables.values())))
            else:
                self.send_json(404, {'error': 'Route unavailable'})

        def do_POST(self):
            if self.path != '/v1/search-data':
                self.send_json(404, {'error': 'Route unavailable'})
                return
            try:
                if self.headers.get_content_type() != 'application/json':
                    raise ValueError('Search requests require JSON')
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8192:
                    raise ValueError('Search request size is out of bounds')
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError('Expected a JSON object')
                if data.get('release_id') != index.release:
                    raise ReleaseMismatch('The data search index is serving a different archive release')
                table = data.get('table')
                if table is not None and not isinstance(table, str):
                    raise ValueError('Choose a published table name')
                response = index.search(data.get('query'), limit=data.get('limit', 10),
                                        tables=[table] if table is not None else None,
                                        mode=data.get('mode', 'hybrid'))
                self.send_json(200, response)
            except (ValueError, UnicodeError) as exc:
                self.send_json(409 if isinstance(exc, ReleaseMismatch) else 400, {'error': str(exc)})

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--allow-origin', help='Exact origin of the Congress Explorer site')
    args = parser.parse_args()
    if args.allow_origin:
        origin = urlsplit(args.allow_origin)
        if (origin.scheme not in ('http', 'https') or not origin.hostname or origin.username or
            origin.path or origin.query or origin.fragment):
            parser.error('--allow-origin must be an HTTP origin')
    with closing(ArchiveVPack(args.index)) as index:
        with ThreadingHTTPServer((args.host, args.port), handler_for(index, args.allow_origin)) as server:
            print(f'Archive {index.release[:12]} · http://{args.host}:{args.port}/v1/catalog', flush=True)
            server.serve_forever()


if __name__ == '__main__':
    main()

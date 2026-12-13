"""Compare release-bound VPack retrieval with live CT metadata keyword search."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
from random import Random
import sqlite3
from statistics import mean, median
from time import perf_counter
from urllib.parse import urlencode
from urllib.request import Request, urlopen

FIXTURE = Path(__file__).with_name('fixtures') / 'archive_vpack_queries.json'
LIVE = 'https://spicyengine.45.55.61.191.sslip.io'
MODES = ('keyword', 'semantic', 'hybrid')
K = 10


def http_json(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'User-Agent': 'curl/8.7.1', 'Content-Type': 'application/json'}
    with urlopen(Request(url, data=data, headers=headers), timeout=25) as response:
        return json.load(response)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.' + path.name)
    temp.write_text(json.dumps(value, indent=2) + '\n')
    temp.replace(path)


def live_keyword(queries, origin):
    health_url = origin + '/v1/health?' + urlencode({'collection': 'ct_metadata'})
    health = http_json(health_url)
    if health['collection'] != 'ct_metadata' or health['searchType'] != 'fulltext':
        raise ValueError('The selected public collection is not the keyword baseline')
    result = {}
    for _, query, _ in queries:
        started = perf_counter()
        response = http_json(origin + '/v1/search',
                             dict(collection='ct_metadata', query=query, hybrid=False, limit=K))
        elapsed = (perf_counter() - started) * 1000
        if response['release_id'] != health['release_id'] or response['configVersion'] != health['configVersion']:
            raise ValueError('The live keyword collection changed during the benchmark')
        result[query] = dict(milliseconds=[elapsed], hits=[
            dict(id=hit['id'], title=hit['title']) for hit in response['results']
        ])
    return dict(health=health, measurements=result)


def quality(cases, measurements):
    ranks = []
    for group, text, expected in cases:
        ids = [hit['id'] for hit in measurements[text]['hits']]
        rank = next((i for i, key in enumerate(ids[:K], 1) if key in expected), None)
        ranks.append((group, rank))
    metrics = {}
    for name in ['all', *sorted({group for group, _ in ranks})]:
        subset = [rank for group, rank in ranks if name in ('all', group)]
        metrics[name] = dict(queries=len(subset), hit_at_1=sum(rank == 1 for rank in subset),
                             hit_at_3=sum(rank is not None and rank <= 3 for rank in subset),
                             hit_at_10=sum(rank is not None for rank in subset),
                             mrr_at_10=round(mean(1 / rank if rank is not None else 0 for rank in subset), 4))
    timings = sorted(v for measurement in measurements.values() for v in measurement['milliseconds'])
    return dict(quality=metrics, trials=len(timings), median_ms=round(median(timings), 3),
                p95_ms=round(timings[math.ceil(.95 * len(timings)) - 1], 3))


def measure(index, queries, repeats, *, datasets=False, tables=None):
    output = {mode: {} for mode in MODES}
    schedule = [(mode, query) for mode in MODES for _, query, _ in queries]
    rng = Random(20261212)
    for mode in MODES:
        index.search('congressional archive hearing testimony', mode=mode, tables=tables, include_records=not datasets)
    for _ in range(repeats):
        rng.shuffle(schedule)
        for mode, query in schedule:
            started = perf_counter()
            result = index.search(query, mode=mode, limit=K, tables=tables, include_records=not datasets)
            elapsed = (perf_counter() - started) * 1000
            entry = output[mode].setdefault(query, dict(milliseconds=[], hits=[
                dict(id=hit['id'], title=hit['title']) for hit in result['datasets' if datasets else 'records']
            ]))
            entry['milliseconds'].append(elapsed)
    return output


def check_labels(index, cases):
    with closing(sqlite3.connect(index.reader, uri=True)) as db:
        for _, query, expected in cases:
            for key in expected:
                if db.execute('SELECT 1 FROM entries WHERE record_id=?', (key,)).fetchone() is None:
                    raise ValueError(f'Missing preselected benchmark key {key} for {query}')


def comparison(index, queries, baseline, repeats):
    from viewer_publication.archive_search_fields import METADATA_SEARCH

    catalog = [('table', query, [f'table:{table}']) for table, query in queries['catalog'].items()]
    if set(queries['catalog']) != index.tables.keys():
        raise ValueError('The catalog suite must cover exactly the published tables')
    check_labels(index, [*catalog, *queries['metadata'], *queries['additional_records']])
    groups = [
        ('metadata', queries['metadata'], dict(tables=sorted(METADATA_SEARCH))),
        ('all_records', queries['metadata'] + queries['additional_records'], {}),
        ('catalog', catalog, dict(datasets=True)),
    ]
    report = {}
    for name, cases, options in groups:
        samples = measure(index, cases, repeats, **options)
        if name == 'metadata':
            samples['live_keyword'] = baseline['measurements']
        report[name] = dict(metrics={mode: quality(cases, measurements) for mode, measurements in samples.items()},
                            measurements=samples)
        print(name, json.dumps(report[name]['metrics']), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--baseline', required=True, type=Path, help='Retained live keyword measurements')
    parser.add_argument('--keyword-origin', default=LIVE)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    fixture_sha = sha256(FIXTURE.read_bytes()).hexdigest()
    queries = json.loads(FIXTURE.read_text())
    if not args.baseline.exists():
        baseline = live_keyword(queries['metadata'], args.keyword_origin)
        baseline['fixture_sha256'] = fixture_sha
        write_json(args.baseline, baseline)
        print('live_keyword', json.dumps(quality(queries['metadata'], baseline['measurements'])), flush=True)
    else:
        baseline = json.loads(args.baseline.read_bytes())
        if baseline['fixture_sha256'] != fixture_sha:
            raise ValueError('The retained baseline used a different query set')
    if args.index:
        from viewer_publication.archive_vpack_service import ArchiveVPack

        with closing(ArchiveVPack(args.index)) as index:
            results = comparison(index, queries, baseline, args.repeats)
            write_json(args.out, dict(release_id=index.release, model=index.manifest['model'], fixture_sha256=fixture_sha,
                                      baseline=baseline['health'], repeats=args.repeats, results=results))


if __name__ == '__main__':
    main()

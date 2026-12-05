"""Explicit accepted body-text keys; never infer acceptance from version recency.

A manifest pins baseline versions and exceptions qualified by a retained report. The
same predicate selects text, reading outcomes and active unreadable decisions. It does
not change historical rows or authorize execution with a historical parser version.
Version 2 can also exclude reviewed source bodies from document-text publication,
without changing the reading keys used by the planner or their completion status.
"""
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

import pyarrow as pa
import pyarrow.parquet as pq

from congress_api.lake.reading_versions import WORD_TEXT_PARSERS


def at_versions(versions, prefix=''):
    if not versions:
        return 'FALSE'
    def quote(value):
        return "'" + value.replace("'", "''") + "'"
    return '(' + ' OR '.join(f'({prefix}parser={quote(p)} AND {prefix}parser_version={quote(v)})'
                             for p, v in sorted(versions.items())) + ')'


def load(path, versions):
    """Read a frozen manifest and verify its qualification report before using any key."""
    if path is None:
        return dict(versions=dict(versions), overrides=[], excluded_bodies=[], identity=None)
    path = Path(path).resolve()
    raw_bytes = path.read_bytes()
    raw = gzip.decompress(raw_bytes) if path.suffix == '.gz' else raw_bytes
    value = json.loads(raw)
    fields = {'version', 'baseline_versions', 'qualification', 'overrides'}
    if (not isinstance(value, dict) or not isinstance(value.get('version'), int)
            or isinstance(value['version'], bool) or value['version'] not in (1, 2)):
        raise ValueError('Invalid body-text selection manifest')
    if value['version'] == 2:
        fields.add('excluded_bodies')
    if set(value) != fields:
        raise ValueError('Invalid body-text selection manifest')
    baseline = value['baseline_versions']
    supported = set(versions)
    # Older selections predate Word extraction. A Word version in the baseline selects
    # that version for the corpus. Individual overrides can qualify just the named bodies.
    optional_parsers = {'warc', *WORD_TEXT_PARSERS}
    if (not isinstance(baseline, dict)
            or not (set(baseline) - optional_parsers == supported - optional_parsers
                    and set(baseline) <= supported | optional_parsers)):
        raise ValueError('Selection baseline must name exactly the supported parsers')
    def digest(value):
        return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None
    if not all(digest(v) for v in baseline.values()):
        raise ValueError('Selection baseline versions must be SHA-256 identities')
    proof = value['qualification']
    if not isinstance(proof, dict) or set(proof) != {'path', 'sha256'} or not digest(proof['sha256']):
        raise ValueError('Selection requires a pinned qualification report')
    if sha256((path.parent / proof['path']).read_bytes()).hexdigest() != proof['sha256']:
        raise ValueError('Selection qualification digest mismatch')
    selectable_parsers = set(baseline) | WORD_TEXT_PARSERS
    seen = set()
    for row in value['overrides']:
        if set(row) != {'body_sha256', 'parser', 'parser_version', 'status', 'text_sha256'}:
            raise ValueError('Invalid selected reading key')
        key = (row['body_sha256'], row['parser'])
        if (not digest(key[0]) or key[1] not in selectable_parsers or not digest(row['parser_version'])
                or row['status'] not in {'completed', 'error', 'size_limit', 'unreadable'}):
            raise ValueError('Invalid selected reading identity or status')
        if (row['status'] == 'completed' and not digest(row['text_sha256'])) or (
                row['status'] != 'completed' and row['text_sha256'] is not None):
            raise ValueError('Only completed selections must pin a text digest')
        if key in seen:
            raise ValueError('Duplicate body/parser selection')
        seen.add(key)
    excluded = value.get('excluded_bodies', [])
    if not isinstance(excluded, list):
        raise ValueError('Excluded bodies must be a list of reviewed source roles')
    excluded_keys = set()
    for row in excluded:
        if (not isinstance(row, dict) or set(row) != {'body_sha256', 'source_role', 'reason'}
                or not digest(row['body_sha256'])
                or row['source_role'] not in {'error_response', 'wait_response', 'feed', 'wrapper'}
                or not isinstance(row['reason'], str) or not row['reason'].strip()):
            raise ValueError('Invalid reviewed body publication exclusion')
        if row['body_sha256'] in excluded_keys:
            raise ValueError('Duplicate body publication exclusion')
        excluded_keys.add(row['body_sha256'])
    identity = dict(sha256=sha256(raw).hexdigest(), qualification=proof, overrides=len(seen))
    if value['version'] == 2:
        identity['excluded_bodies'] = len(excluded)
    active_versions = {k: v for k, v in baseline.items() if k in supported}
    active_overrides = [r for r in value['overrides'] if r['parser'] in supported]
    return dict(versions=active_versions, overrides=active_overrides, excluded_bodies=excluded, identity=identity)


def _parquet_input(directory, table_name, records, **fields):
    path = Path(directory) / f'{table_name}.parquet'
    columns = {name: [row.get(name) for row in records] for name in fields}
    schema = pa.schema([pa.field(name, dtype, nullable=True) for name, dtype in fields.items()])
    pq.write_table(pa.table(columns, schema=schema), path)
    return dict(name=table_name, kind='parquet', path=str(path))


def selection_input(work, selection):
    return _parquet_input(work, 'body_text_choices', selection['overrides'],
                          body_sha256=pa.string(), parser=pa.string(), parser_version=pa.string(),
                          status=pa.string(), text_sha256=pa.string())


def publication_exclusions_input(work, selection):
    """Only the publication consumer uses these reviewed body roles; readers stay settled."""
    return _parquet_input(work, 'body_text_exclusions', selection['excluded_bodies'],
                          body_sha256=pa.string(), source_role=pa.string(), reason=pa.string())


def exception_versions(selection):
    return '(' + ' OR '.join(at_versions({p: v}) for p, v in sorted({
        (r['parser'], r['parser_version']) for r in selection['overrides']})) + ')'


def selected_sql(table, selection, *, body='r.body_sha', columns=None, incremental_versions=None,
                 settled_table=None, settled_body=None):
    """Partition pruning for baseline rows; exception keys build the narrow join.

    When ``incremental_versions`` is supplied, newly extracted rows at those active versions are
    admitted only for ``(body_sha, parser)`` keys absent from both ``baseline_versions`` and
    ``overrides``, so historical accepted outcomes and refusals are never displaced without review.
    """
    versions = selection['versions']
    projection = 'r.*' if columns is None else ','.join('r.' + c for c in columns)
    baseline = f'SELECT {projection} FROM {table} r WHERE {at_versions(versions, "r.")}'
    if selection['overrides']:
        match = f"decode(s.body_sha256,'hex')={body} AND s.parser=r.parser"
        accepted = f'''SELECT {projection} FROM body_text_choices s RIGHT ANTI JOIN ({baseline}) r ON {match}
            UNION ALL SELECT {projection} FROM body_text_choices s JOIN
                (SELECT * FROM {table} WHERE {exception_versions(selection)}) r
            ON {match} AND s.parser_version=r.parser_version'''
    else:
        accepted = baseline
    extra = {p: v for p, v in (incremental_versions or {}).items() if p in versions and versions[p] != v}
    if not extra:
        return accepted
    key_table = settled_table or table
    key_body = settled_body or body
    accepted_keys = f'SELECT {key_body} AS body_sha,r.parser FROM {key_table} r WHERE {at_versions(versions, "r.")}'
    if selection['overrides']:
        accepted_keys += " UNION ALL SELECT decode(s.body_sha256,'hex') AS body_sha,s.parser FROM body_text_choices s"
    return f'''{accepted}
        UNION ALL SELECT {projection} FROM ({accepted_keys}) k RIGHT ANTI JOIN
            (SELECT * FROM {table} WHERE {at_versions(extra)}) r
        ON k.body_sha={body} AND k.parser=r.parser'''


def validation_queries(selection, *, text_table=None):
    """Check only the explicit exceptions, against actual rows and active refusals."""
    if not selection['overrides']:
        return []
    queries = [dict(name='invalid_selected_outcomes', sql='''SELECT count(*) AS n FROM (
        SELECT s.body_sha256,s.parser FROM body_text_choices s LEFT JOIN (
            SELECT body_sha,parser,parser_version,status FROM selected_body_readings
            UNION ALL SELECT decode(body_sha256,'hex') AS body_sha,parser,parser_version,'unreadable' AS status
                FROM selected_body_unreadable) r
        ON decode(s.body_sha256,'hex')=r.body_sha AND s.parser=r.parser
            AND s.parser_version=r.parser_version
        GROUP BY s.body_sha256,s.parser,s.status
        HAVING count(r.parser)<>1 OR min(r.status)<>s.status)''')]
    if text_table:
        queries.append(dict(name='invalid_selected_text', sql=f'''SELECT count(*) AS n FROM (
            SELECT s.body_sha256,s.parser FROM body_text_choices s LEFT JOIN
                (SELECT * FROM {text_table} WHERE {exception_versions(selection)}) t
            ON decode(s.body_sha256,'hex')=t.body_sha AND s.parser=t.parser AND s.parser_version=t.parser_version
            GROUP BY s.body_sha256,s.parser,s.status,s.text_sha256
            HAVING (s.status='completed' AND (count(t.parser)<>1 OR min(encode(t.text_sha256,'hex'))<>s.text_sha256
                OR min(encode(sha256(t.text),'hex'))<>s.text_sha256))
                OR (s.status<>'completed' AND count(t.parser)<>0))'''))
    return queries


def validate_counts(counts):
    for name in ('invalid_selected_outcomes', 'invalid_selected_text'):
        if counts.get(name, [{'n': 0}])[0]['n']:
            raise ValueError(f'Body-text selection does not match retained rows: {name}')

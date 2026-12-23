"""Explicit accepted body-text keys; never infer acceptance from version recency.

A manifest pins baseline versions and exceptions qualified by a retained report. The
same predicate selects text, reading outcomes and active unreadable decisions. It does
not change historical rows or authorize execution with a historical parser version.
Version 2 can also exclude reviewed source bodies from document-text publication,
without changing the reading keys used by the planner or their completion status.
"""
from collections import Counter
from contextlib import closing
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import struct
from urllib.parse import urlsplit
from urllib.request import url2pathname
import zlib

import pyarrow as pa
import pyarrow.parquet as pq

from congress_api.lake.reading_versions import WORD_TEXT_PARSERS

_PIN_KEYS = frozenset({'metadata_location', 'table_uuid', 'snapshot', 'schema_id'})
_ICEBERG_METADATA_BYTES = 64 << 20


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


def validation_queries(selection, *, text_table=None, text_partitions=None):
    """Check only the explicit exceptions, against actual rows and active refusals.

    When ``text_partitions`` is supplied, ``invalid_selected_text`` is scoped to those
    ``(parser, parser_version)`` partitions while ``invalid_selected_outcomes`` still checks
    every override against narrow readings and active refusals.
    """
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
        if text_partitions is None:
            part_filter = exception_versions(selection)
            choice_source = 'body_text_choices s'
        else:
            if not isinstance(text_partitions, (list, tuple, set, frozenset)):
                raise ValueError('Invalid text_partitions for body_text validation')
            if not text_partitions:
                return queries
            subset = _normalize_partitions(text_partitions)
            if subset is None:
                raise ValueError('Invalid text_partitions for body_text validation')
            part_filter = '(' + ' OR '.join(at_versions({p: v}) for p, v in subset) + ')'
            choice_where = ' OR '.join(at_versions({p: v}, 's.') for p, v in subset)
            choice_source = f'(SELECT * FROM body_text_choices s WHERE {choice_where}) s'
        queries.append(dict(name='invalid_selected_text', sql=f'''SELECT count(*) AS n FROM (
            SELECT s.body_sha256,s.parser FROM {choice_source} LEFT JOIN
                (SELECT * FROM {text_table} WHERE {part_filter}) t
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


def is_native_table_pin(pin):
    """True when ``pin`` is an exact immutable native table pin with a concrete snapshot."""
    return (isinstance(pin, dict)
            and set(pin) == _PIN_KEYS
            and all(isinstance(pin[k], str) and bool(pin[k]) for k in ('metadata_location', 'table_uuid'))
            and type(pin['schema_id']) is int and pin['schema_id'] >= 0
            and type(pin['snapshot']) is int and pin['snapshot'] >= 0)


def override_partitions(selection):
    """Distinct ``(parser, parser_version)`` Iceberg partitions covered by ``selection['overrides']``."""
    return frozenset((row['parser'], row['parser_version']) for row in selection['overrides'])


def _normalize_partitions(partitions):
    if not isinstance(partitions, (list, tuple, set, frozenset)):
        return None
    normalized = set()
    for item in partitions:
        if (not isinstance(item, (tuple, list)) or len(item) != 2
                or not all(isinstance(part, str) and bool(part) for part in item)):
            return None
        normalized.add((item[0], item[1]))
    return sorted(normalized) if normalized else None


def validation_evidence(selection, body_text_pin, *, validated_partitions, source, skipped_text_scan=False):
    """Build a JSON-safe validation proof bound strictly to `(selection_sha256, body_text_pin, validated_partitions)`."""
    identity = selection.get('identity') if isinstance(selection, dict) else None
    if not isinstance(identity, dict) or not isinstance(identity.get('sha256'), str) or not identity['sha256']:
        return None
    if not is_native_table_pin(body_text_pin):
        return None
    normalized = _normalize_partitions(validated_partitions)
    if normalized is None:
        return None
    return dict(
        selection_sha256=identity['sha256'],
        body_text=dict(body_text_pin),
        validated_partitions=[list(pair) for pair in normalized],
        source=source,
        skipped_text_scan=bool(skipped_text_scan),
    )


def _read_bounded(stream, max_bytes, *, chunk_size=1 << 20):
    """Read ``stream`` completely to EOF while enforcing a strict ``max_bytes`` ceiling.

    Draining until ``b''`` ensures `botocore.response.StreamingBody` runs its
    Content-Length and checksum verifiers and handles short reads cleanly.
    """
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('Iceberg metadata size bound must be a nonnegative int')
    buf = bytearray()
    limit = max_bytes + 1
    while True:
        remaining = limit - len(buf)
        chunk = stream.read(min(chunk_size, remaining))
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ValueError('Iceberg metadata exceeds size bound')
    return bytes(buf)


def _read_iceberg_bytes(uri, *, client=None, expected_bucket=None, max_bytes=_ICEBERG_METADATA_BYTES):
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('Iceberg metadata size bound must be a nonnegative int')
    parsed = urlsplit(uri)
    if parsed.scheme == 's3':
        if (client is None or not parsed.netloc or not parsed.path or parsed.path == '/'
                or parsed.query or parsed.fragment):
            raise ValueError('S3 Iceberg metadata requires a storage client and clean s3:// URI')
        if expected_bucket is not None and parsed.netloc != expected_bucket:
            raise ValueError('S3 Iceberg metadata bucket differs from expected bucket')
        response = client.get_object(Bucket=parsed.netloc, Key=parsed.path.lstrip('/'))
        content_length = response.get('ContentLength')
        with closing(response['Body']) as stream:
            if content_length is not None:
                if type(content_length) is not int or content_length < 0:
                    raise ValueError('S3 Iceberg metadata has invalid ContentLength')
                if content_length > max_bytes:
                    raise ValueError('Iceberg metadata exceeds size bound')
            data = _read_bounded(stream, max_bytes)
        if content_length is not None and len(data) != content_length:
            raise ValueError('S3 Iceberg metadata was truncated before ContentLength')
        return data
    if expected_bucket is not None:
        raise ValueError('Local Iceberg metadata URI is forbidden when expected_bucket is set')
    if parsed.scheme == 'file':
        with Path(url2pathname(parsed.path)).open('rb') as stream:
            return _read_bounded(stream, max_bytes)
    if not parsed.scheme:
        with Path(uri).open('rb') as stream:
            return _read_bounded(stream, max_bytes)
    raise ValueError(f'Unsupported Iceberg metadata URI scheme: {parsed.scheme}')


def _read_iceberg_json(uri, *, client=None, expected_bucket=None, max_bytes=_ICEBERG_METADATA_BYTES):
    """Read an Iceberg table metadata JSON file, transparently decompressing `.gz.metadata.json`."""
    raw = _read_iceberg_bytes(uri, client=client, expected_bucket=expected_bucket, max_bytes=max_bytes)
    if raw[:2] == b'\x1f\x8b':
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
            try:
                raw = _read_bounded(gz, max_bytes)
            except ValueError as exc:
                raise ValueError('Decompressed Iceberg metadata exceeds size bound') from exc
    return json.loads(raw)


def _schema_by_id(meta, schema_id):
    schemas = meta.get('schemas')
    if not isinstance(schemas, list):
        return None
    matches = [
        item for item in schemas
        if isinstance(item, dict) and type(item.get('schema-id')) is int and item.get('schema-id') == schema_id
    ]
    if len(matches) != 1:
        return None
    schema = dict(matches[0])
    # iceberg-rust serializes identifier-field-ids from an unordered HashSet.
    ids = schema.get('identifier-field-ids')
    if isinstance(ids, list) and all(type(v) is int for v in ids):
        schema['identifier-field-ids'] = sorted(ids)
    return schema


def _identity_parser_spec_positions(meta, spec_id):
    """Return ``(parser_pos, parser_version_pos)`` iff ``spec_id`` is identity `(parser, parser_version)`."""
    specs = meta.get('partition-specs')
    schemas = meta.get('schemas')
    if not isinstance(specs, list) or not isinstance(schemas, list):
        return None
    spec = next((
        item for item in specs
        if isinstance(item, dict) and type(item.get('spec-id')) is int and item.get('spec-id') == spec_id
    ), None)
    if spec is None:
        return None
    fields = spec.get('fields')
    if not isinstance(fields, list) or len(fields) != 2:
        return None
    positions = {}
    for pos, pfield in enumerate(fields):
        if not isinstance(pfield, dict) or pfield.get('transform') != 'identity':
            return None
        source_id = pfield.get('source-id')
        if type(source_id) is not int:
            return None
        matches = set()
        for schema in schemas:
            if not isinstance(schema, dict) or not isinstance(schema.get('fields'), list):
                return None
            for sfield in schema['fields']:
                if isinstance(sfield, dict) and type(sfield.get('id')) is int and sfield.get('id') == source_id:
                    matches.add((sfield.get('name'), sfield.get('type')))
        if len(matches) != 1:
            return None
        name, field_type = next(iter(matches))
        if name not in ('parser', 'parser_version') or field_type != 'string':
            return None
        positions[name] = pos
    if set(positions) != {'parser', 'parser_version'}:
        return None
    return positions['parser'], positions['parser_version']


def _snapshot_manifest_list_uri(meta, *, table_uuid, snapshot_id, schema_id):
    if (not isinstance(meta, dict)
            or type(meta.get('format-version')) is not int or meta.get('format-version') != 2
            or meta.get('table-uuid') != table_uuid):
        return None
    snapshots = meta.get('snapshots')
    if not isinstance(snapshots, list):
        return None
    for snap in snapshots:
        if isinstance(snap, dict) and type(snap.get('snapshot-id')) is int and snap.get('snapshot-id') == snapshot_id:
            snap_schema_id = snap.get('schema-id')
            if type(snap_schema_id) is not int or snap_schema_id != schema_id:
                return None
            ml = snap.get('manifest-list')
            return ml if isinstance(ml, str) and ml else None
    return None


def unchanged_partitions_since(prior_pin, current_pin, partitions, *, client=None,
                               expected_bucket=None, max_changed_manifests=64, diagnostics=None):
    """True iff Iceberg proves identical live DATA files for ``partitions`` between two snapshots.

    Compares ``table_uuid``, ``schema_id`` + exact schema definition, and immutable Iceberg
    manifest-list entries, rejecting any delete manifest anywhere in either snapshot and
    inspecting only differing manifests. Fails closed (returns ``False``) on any missing/invalid
    pin, mismatch, non-identity partition spec, delete manifest/file, duplicate manifest key,
    excess manifest churn, missing metadata, or read/parse error.
    """
    def fail(reason):
        if diagnostics is not None:
            diagnostics.append(reason)
        return False

    if not is_native_table_pin(prior_pin) or not is_native_table_pin(current_pin):
        return fail('invalid_pin')
    if prior_pin == current_pin:
        return True
    if prior_pin['table_uuid'] != current_pin['table_uuid']:
        return fail('table_uuid_mismatch')
    if prior_pin['schema_id'] != current_pin['schema_id']:
        return fail('schema_id_mismatch')
    normalized = _normalize_partitions(partitions)
    if normalized is None:
        return fail('invalid_partitions')
    guarded = frozenset(normalized)

    from botocore.exceptions import BotoCoreError, ClientError
    from pyiceberg.exceptions import ResolveError, ValidationError
    from pyiceberg.io import FileIO, InputFile
    from pyiceberg.manifest import DataFileContent, ManifestContent, ManifestEntryStatus, read_manifest_list

    class _BytesInputFile(InputFile):
        def __init__(self, location, data):
            super().__init__(location)
            self._data = data

        def __len__(self):
            return len(self._data)

        def exists(self):
            return True

        def open(self, seekable=True):
            return io.BytesIO(self._data)

    class _ReadOnlyFileIO(FileIO):
        def new_input(self, location):
            return _BytesInputFile(location, _read_iceberg_bytes(
                location, client=client, expected_bucket=expected_bucket,
            ))

        def new_output(self, location):
            raise NotImplementedError('Read-only manifest verification cannot write')

        def delete(self, location):
            raise NotImplementedError('Read-only manifest verification cannot delete')

    def manifest_key(manifest):
        return (
            manifest.manifest_path,
            manifest.manifest_length,
            manifest.partition_spec_id,
            manifest.added_snapshot_id,
            manifest.sequence_number,
            manifest.min_sequence_number,
            manifest.content,
        )

    def collect_guarded_files(manifests, meta, fio):
        files = Counter()
        for manifest in manifests:
            if manifest.content != ManifestContent.DATA:
                return None
            positions = _identity_parser_spec_positions(meta, manifest.partition_spec_id)
            if positions is None:
                return None
            parser_pos, version_pos = positions
            for entry in manifest.fetch_manifest_entry(fio, discard_deleted=False):
                if entry.status == ManifestEntryStatus.DELETED:
                    continue
                if entry.status not in (ManifestEntryStatus.ADDED, ManifestEntryStatus.EXISTING):
                    return None
                data_file = entry.data_file
                if data_file.content != DataFileContent.DATA:
                    return None
                if len(data_file.partition) != 2:
                    return None
                parser = data_file.partition[parser_pos]
                version = data_file.partition[version_pos]
                if not isinstance(parser, str) or not isinstance(version, str):
                    return None
                if (parser, version) in guarded:
                    file_path = data_file.file_path
                    file_size = data_file.file_size_in_bytes
                    record_count = data_file.record_count
                    file_format = data_file.file_format
                    if (not isinstance(file_path, str) or not file_path
                            or type(file_size) is not int or type(record_count) is not int
                            or file_format is None):
                        return None
                    files[(file_path, file_size, record_count, file_format, (parser, version))] += 1
        return files

    try:
        table_uuid = current_pin['table_uuid']
        schema_id = current_pin['schema_id']
        prior_meta = _read_iceberg_json(
            prior_pin['metadata_location'], client=client, expected_bucket=expected_bucket,
        )
        curr_meta = (prior_meta if current_pin['metadata_location'] == prior_pin['metadata_location']
                     else _read_iceberg_json(
                         current_pin['metadata_location'], client=client, expected_bucket=expected_bucket,
                     ))
        if not isinstance(prior_meta, dict) or not isinstance(curr_meta, dict):
            return fail('metadata_not_dict')
        prior_schema = _schema_by_id(prior_meta, schema_id)
        curr_schema = _schema_by_id(curr_meta, schema_id)
        if (prior_schema is None or curr_schema is None
                or json.dumps(prior_schema, sort_keys=True, separators=(',', ':'))
                != json.dumps(curr_schema, sort_keys=True, separators=(',', ':'))):
            return fail('schema_changed')
        prior_ml_uri = _snapshot_manifest_list_uri(
            prior_meta, table_uuid=table_uuid, snapshot_id=prior_pin['snapshot'], schema_id=schema_id,
        )
        curr_ml_uri = _snapshot_manifest_list_uri(
            curr_meta, table_uuid=table_uuid, snapshot_id=current_pin['snapshot'], schema_id=schema_id,
        )
        if prior_ml_uri is None or curr_ml_uri is None:
            return fail('snapshot_missing_in_metadata')
        if prior_ml_uri == curr_ml_uri:
            return True
        fio = _ReadOnlyFileIO()
        prior_ml = list(read_manifest_list(fio.new_input(prior_ml_uri)))
        curr_ml = list(read_manifest_list(fio.new_input(curr_ml_uri)))
        if any(m.content != ManifestContent.DATA for m in prior_ml):
            return fail('prior_delete_manifest')
        if any(m.content != ManifestContent.DATA for m in curr_ml):
            return fail('current_delete_manifest')
        prior_keys = [manifest_key(m) for m in prior_ml]
        curr_keys = [manifest_key(m) for m in curr_ml]
        prior_key_set = set(prior_keys)
        curr_key_set = set(curr_keys)
        if len(prior_key_set) != len(prior_keys) or len(curr_key_set) != len(curr_keys):
            return fail('duplicate_manifest_key')
        prior_only = [m for m, key in zip(prior_ml, prior_keys) if key not in curr_key_set]
        curr_only = [m for m, key in zip(curr_ml, curr_keys) if key not in prior_key_set]
        if not prior_only and not curr_only:
            return True
        if len(prior_only) + len(curr_only) > max_changed_manifests:
            return fail('excess_manifest_churn')
        prior_files = collect_guarded_files(prior_only, prior_meta, fio)
        if prior_files is None:
            return fail('prior_manifest_unverifiable')
        curr_files = collect_guarded_files(curr_only, curr_meta, fio)
        if curr_files is None:
            return fail('current_manifest_unverifiable')
        if prior_files != curr_files:
            return fail('guarded_partition_changed')
        return True
    except (OSError, EOFError, ValueError, KeyError, IndexError, AttributeError, TypeError,
            NotImplementedError, json.JSONDecodeError, struct.error, zlib.error,
            ResolveError, ValidationError, BotoCoreError, ClientError) as exc:
        return fail(f'exception:{type(exc).__name__}')


def uncovered_partitions(selection, body_text_pin, proofs, *,
                         client=None, expected_bucket=None, partitions=None, diagnostics=None):
    """Return ``(parser, parser_version)`` partitions NOT proved unchanged by ``proofs``.

    Accepts a single proof dict, ``None``, or a sequence of proof dicts (checked in order).
    Each proof must match ``selection['identity']['sha256']``, carry a valid non-empty
    ``validated_partitions`` list, and pass ``unchanged_partitions_since`` for the specific
    remaining candidate partitions it claims to cover.
    """
    guarded = override_partitions(selection) if partitions is None else frozenset(partitions)
    if not guarded:
        return frozenset()
    identity = selection.get('identity') if isinstance(selection, dict) else None
    if not isinstance(identity, dict) or not is_native_table_pin(body_text_pin):
        return guarded
    expected_sha = identity.get('sha256')
    if not isinstance(expected_sha, str) or not expected_sha:
        return guarded
    if proofs is None:
        return guarded
    proof_list = [proofs] if isinstance(proofs, dict) else list(proofs) if isinstance(proofs, (list, tuple)) else []
    remaining = set(guarded)
    for proof in proof_list:
        if not remaining:
            break
        if not isinstance(proof, dict) or proof.get('selection_sha256') != expected_sha:
            continue
        covered = _normalize_partitions(proof.get('validated_partitions'))
        if covered is None:
            continue
        candidate = remaining & set(covered)
        if not candidate:
            continue
        if unchanged_partitions_since(
            proof.get('body_text'),
            body_text_pin,
            candidate,
            client=client,
            expected_bucket=expected_bucket,
            diagnostics=diagnostics,
        ):
            remaining -= candidate
    return frozenset(remaining)


def can_skip_text_validation(selection, body_text_pin, validated_text_pin, *,
                             client=None, expected_bucket=None, partitions=None):
    """True iff ``validated_text_pin`` proves ``invalid_selected_text`` still holds for all guarded partitions."""
    return len(uncovered_partitions(
        selection, body_text_pin, validated_text_pin,
        client=client, expected_bucket=expected_bucket, partitions=partitions,
    )) == 0

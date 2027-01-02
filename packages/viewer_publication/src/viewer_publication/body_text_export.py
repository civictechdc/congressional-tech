"""The per-release `body_text` export and its pointer (data model §6.6).

One docspec-rs SQL job reads `body_text` at an exact snapshot, keeps one row per `body_sha` the
release's `detail.saved_body` shows at each parser's declared version, and writes
``saved_body, text, page_offsets, text_sha256`` ordered by ``saved_body`` with the `ranged`
profile and small row groups (``model/jobs/body-text-export.json``). Mask public contacts before bounding
text by JSON-escaped bytes. Hash the bytes actually exported. Page offsets count UTF-8 bytes
in the masked text, including offsets past the cut for truncated pages.

Small exports keep the v1 single-object pointer. For larger exports, the sorted native
file is local scratch. The v2 pointer names every part in saved_body order and its
SHA-256 covers the canonical ordered list of descriptors, including each footer hash.
Each file is written create-only to ``derived/body_text/<sha256>.parquet`` and pinned by its
own pointer, ``derived/body_text/current.json``, never by the release manifest (§8.1, §8.3).
Once the pointer has moved, every other export under the prefix is deleted (plan §2, Lifetimes:
only the parts the current pointer names are kept).

Joins keep text off build sides (§6.6, AGENTS.md): the saved-body set and the narrow chosen
keys build, the text rows probe. Cost: one pass over the selected text, materialized once to
scratch and sorted by the writer with spill; the counts read narrow steps.
"""
from contextlib import ExitStack
from hashlib import md5, sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import pyarrow.parquet as pq

from viewer_publication.public_contacts import POLICY_SHA256, public_text_sql
from viewer_publication.archive_parquet import DICTIONARY_PAGE_SIZE_LIMIT, _ReleaseSink, _row_groups

from congress_api.lake import readings, body_text_selection
from congress_api.lake.tables import table_input
from congress_api.retention.provenance import durable_json, run_job, json_input, parquet_output, active_unreadable_where

ROOT = Path(__file__).resolve().parents[4]
DEFINITION = ROOT / 'model/jobs/body-text-export.json'
CONTENT_TYPE = 'application/vnd.apache.parquet'
DEFAULT_SHARD_BYTES = 180 << 20
HARD_SHARD_BYTES = 280 << 20
COLUMNS = ['saved_body', 'text', 'page_offsets', 'text_sha256']


def _positive_int(n):
    return isinstance(n, int) and not isinstance(n, bool) and n > 0


def load_definition(path=DEFINITION):
    value = json.loads(Path(path).read_text())
    limit = value.setdefault('max_shard_bytes', DEFAULT_SHARD_BYTES)
    settings = value.get('settings', {})
    if (value.get('version') != 1 or settings.get('profile') != 'ranged' or settings.get('columns') != COLUMNS
            or settings.get('order_by') != ['saved_body'] or not 128 <= settings.get('row_group_rows', 0) <= 256
            or not _positive_int(limit) or limit > HARD_SHARD_BYTES
            or not _positive_int(value.get('max_text_json_bytes')) or value['max_text_json_bytes'] < 64
            or not set(value.get('parsers', ())) or not value.get('prefix', '').endswith('/')):
        raise ValueError('Invalid body-text export definition')
    return value


# Regex classes (Rust syntax, in SQL literals that keep backslashes as written).
QUOTED = r'["\\]'
SHORT_ESCAPES = r'[\x08\x09\x0a\x0c\x0d]'
LONG_ESCAPES = r'[\x00-\x07\x0b\x0e-\x1f]'


def json_bytes_sql(x):
    """Bytes of ``x`` as a JSON string: two quotes, UTF-8 kept, `"` and `\\` escaped, the five
    short control escapes one extra byte each and every other C0 control ``\\u00XX`` (5 extra)."""
    def count(pattern):
        return f"(character_length({x})-character_length(regexp_replace({x},'{pattern}','','g')))"
    return f'(octet_length({x})+2+{count(QUOTED)}+{count(SHORT_ESCAPES)}+5*{count(LONG_ESCAPES)})'


def choose_steps(versions, *, selection=None, incremental_versions=None, with_readings=False):
    """Select the single `(body_sha, parser, parser_version)` key per saved body without reading `text`."""
    selected = selection or body_text_selection.load(None, versions)
    return [
        dict(name='selected_body_text', sql=body_text_selection.selected_sql(
            'body_text', selected, columns=('body_sha', 'parser', 'parser_version'),
            incremental_versions=incremental_versions,
            settled_table='readings' if with_readings else None)),
        dict(name='release_saved', materialize=True,
             sql='SELECT DISTINCT saved_body FROM detail WHERE saved_body IS NOT NULL'),
        dict(name='saved', materialize=True, sql='''SELECT s.saved_body FROM body_text_exclusions e
            RIGHT ANTI JOIN release_saved s ON decode(e.body_sha256,'hex')=s.saved_body'''),
        dict(name='excluded_saved', materialize=True, sql='''SELECT s.saved_body,e.source_role
            FROM body_text_exclusions e JOIN release_saved s ON decode(e.body_sha256,'hex')=s.saved_body'''),
        dict(name='text_keys', materialize=True, sql='''SELECT b.body_sha,b.parser,b.parser_version FROM saved s
            RIGHT SEMI JOIN (SELECT body_sha,parser,parser_version FROM selected_body_text) b
            ON s.saved_body=b.body_sha'''),
        # A body has one sniffed format, so one parser; min() keeps the export single-row anyway.
        dict(name='chosen', materialize=True, sql='''SELECT body_sha,min(parser) AS parser,
            min(parser_version) AS parser_version,count(*) AS parsers FROM text_keys GROUP BY body_sha'''),
    ]


def read_steps(*, max_json_bytes):
    """Stream `body_text` against materialized `chosen.parquet`, then apply JSON byte bounds.

    Short-circuits the 3x `regexp_replace` passes in `json_bytes_sql` whenever
    ``octet_length(text) * 6 + 2 <= max_json_bytes`` (strict UTF-8 JSON upper bound),
    recording exact ``json_bytes_lb`` and ``json_bytes_ub`` so `export_queries()` still
    computes exact ``max_json_bytes`` over the materialized local stage.
    """
    bound = int(max_json_bytes)
    # Worst case six bytes per character (a \\u00XX escape), so this prefix always fits.
    floor_chars = (bound - 2) // 6
    proportional = f'cast(floor(character_length(text)*{bound - 2}/json_bytes) AS BIGINT)'
    cut = f'substr(text,1,{proportional})'
    raw_bytes = 'cast(octet_length(t.text) AS BIGINT)'
    lb = f'({raw_bytes}+2)'
    ub = f'({raw_bytes}*6+2)'
    return [
        dict(name='public_bodies', sql=f'''SELECT t.body_sha,t.parser,t.page_offsets,t.ocr_pages,
            t.text AS original,{public_text_sql('t.text')} AS text,t.text_sha256
            FROM chosen c RIGHT SEMI JOIN body_text t
            ON c.body_sha=t.body_sha AND c.parser=t.parser AND c.parser_version=t.parser_version'''),
        dict(name='measured', sql=f'''SELECT t.body_sha,t.parser,t.text,t.page_offsets,t.ocr_pages,
            CASE WHEN t.text=t.original THEN t.text_sha256
                 ELSE arrow_cast(sha256(t.text),'FixedSizeBinary(32)') END AS text_sha256,
            CASE WHEN cardinality(t.page_offsets)>1 AND t.text<>t.original
                 THEN string_to_array(t.original,chr(10)) END AS old_lines,
            {lb} AS json_bytes_lb,{ub} AS json_bytes_ub,
            CASE WHEN {ub}<={bound} THEN cast(NULL AS BIGINT)
                 ELSE {json_bytes_sql('t.text')} END AS json_bytes
            FROM public_bodies t'''),
        dict(name='exported', materialize=True, sql=f'''SELECT body_sha AS saved_body,parser,page_offsets,
            cardinality(ocr_pages) AS ocr_page_count,coalesce(json_bytes>{bound},false) AS truncated,
            json_bytes,json_bytes_lb,json_bytes_ub,old_lines,
            CASE WHEN old_lines IS NOT NULL THEN string_to_array(text,chr(10)) END AS new_lines,
            CASE WHEN json_bytes IS NULL OR json_bytes<={bound} THEN text
                 WHEN {json_bytes_sql(cut)}<={bound} THEN {cut}
                 ELSE substr(text,1,{floor_chars}) END AS text,
            CASE WHEN json_bytes IS NULL OR json_bytes<={bound} THEN text_sha256
                 WHEN {json_bytes_sql(cut)}<={bound} THEN arrow_cast(sha256({cut}),'FixedSizeBinary(32)')
                 ELSE arrow_cast(sha256(substr(text,1,{floor_chars})),'FixedSizeBinary(32)') END AS text_sha256
            FROM measured'''),
        dict(name='public_offsets', materialize=True, sql=PAGE_OFFSETS_SQL),
    ]


# Only changed multi-page bodies need a new page index. Match the original
# page starts against cumulative line lengths before truncation. The narrow
# result builds on the left. Neither scratch array reaches public Parquet.
PAGE_OFFSETS_SQL = """WITH lines AS (
    SELECT saved_body,unnest(old_lines) AS before_text,unnest(new_lines) AS after_text,
        unnest(range(0,cast(array_length(old_lines) AS BIGINT))) AS n
    FROM exported WHERE old_lines IS NOT NULL
), starts AS (
    SELECT saved_body,
        sum(octet_length(before_text)+1) OVER (PARTITION BY saved_body ORDER BY n) AS old_start,
        sum(octet_length(after_text)+1) OVER (PARTITION BY saved_body ORDER BY n) AS new_start
    FROM lines
), pages AS (
    SELECT saved_body,unnest(page_offsets) AS page_start FROM exported WHERE old_lines IS NOT NULL
)
SELECT p.saved_body, array_prepend(cast(0 AS INT),array_agg(cast(s.new_start AS INT) ORDER BY s.old_start)) AS offsets
FROM pages p JOIN starts s ON p.saved_body=s.saved_body AND p.page_start=s.old_start
GROUP BY p.saved_body"""

# Preserve the required int32 elements of the retained page index.
OUTPUT_SQL = """SELECT e.saved_body,e.text,
    coalesce(arrow_cast(p.offsets,'List(non-null Int32)'),e.page_offsets) AS page_offsets,e.text_sha256
    FROM public_offsets p RIGHT JOIN exported e ON p.saved_body=e.saved_body"""


def choose_queries(*, with_readings, with_unreadable):
    queries = [
        dict(name='saved', sql='SELECT count(*) AS n FROM release_saved'),
        dict(name='eligible_saved', sql='SELECT count(*) AS n FROM saved'),
        dict(name='excluded_saved', sql='''SELECT source_role,count(*) AS n FROM excluded_saved
            GROUP BY source_role ORDER BY source_role'''),
        dict(name='parser_conflicts', sql='SELECT count(*) AS n FROM chosen WHERE parsers>1'),
    ]
    if with_readings:
        queries.append(dict(name='readings', sql='''SELECT r.parser,r.status,count(*) AS n FROM release_saved s RIGHT SEMI JOIN
            (SELECT body_sha,parser,status FROM selected_body_readings) r ON s.saved_body=r.body_sha
            GROUP BY r.parser,r.status ORDER BY r.parser,r.status'''))
    if with_unreadable:
        queries.append(dict(name='unreadable', sql='''SELECT u.parser,count(*) AS n FROM release_saved s RIGHT SEMI JOIN
            (SELECT decode(body_sha256,'hex') AS body_sha,parser FROM selected_body_unreadable) u
            ON s.saved_body=u.body_sha GROUP BY u.parser ORDER BY u.parser'''))
    return queries


def export_queries():
    return [
        dict(name='invalid_offsets', sql='''SELECT count(*) AS n
            FROM public_offsets p RIGHT JOIN exported e ON p.saved_body=e.saved_body
            WHERE e.old_lines IS NOT NULL AND (cardinality(e.old_lines)<>cardinality(e.new_lines)
                OR cardinality(p.offsets) IS DISTINCT FROM cardinality(e.page_offsets))'''),
        dict(name='rows', sql='''SELECT parser,count(*) AS rows,coalesce(sum(ocr_page_count),0) AS ocr_pages,
            count(*) FILTER (WHERE ocr_page_count>0) AS ocr_bodies,count(*) FILTER (WHERE truncated) AS truncated
            FROM exported GROUP BY parser ORDER BY parser'''),
        dict(name='max_json_bytes', sql=f'''WITH bounds AS (
            SELECT greatest(coalesce(max(json_bytes),0),coalesce(max(json_bytes_lb),0)) AS lb
            FROM exported)
            SELECT max(CASE WHEN e.json_bytes IS NOT NULL THEN e.json_bytes
                ELSE {json_bytes_sql('e.text')} END) AS max_json_bytes
            FROM bounds b CROSS JOIN exported e
            WHERE e.json_bytes IS NOT NULL OR e.json_bytes_ub>=b.lb'''),
        dict(name='truncated', sql="SELECT lower(encode(saved_body,'hex')) AS sha256 FROM exported "
                                  "WHERE truncated ORDER BY saved_body"),
    ]


def file_facts(path):
    """SHA-256, MD5 and size of one file in a single read, as archive_multipart takes them."""
    whole, checksum, size = sha256(), md5(), 0
    with Path(path).open('rb') as source:
        while block := source.read(8 << 20):
            whole.update(block)
            checksum.update(block)
            size += len(block)
    return {'sha256': whole.hexdigest(), 'md5': checksum.hexdigest(), 'size': size}


def _cached_output_facts(result_path, output_path):
    """Return docspec-rs output facts from ``result.json`` when present and size-matched, else None."""
    output_path = Path(output_path)
    actual_size = output_path.stat().st_size
    result_path = Path(result_path)
    if result_path.is_file():
        try:
            payload = json.loads(result_path.read_text())
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            for entry in payload.get('outputs') or ():
                if (isinstance(entry, dict) and entry.get('name') == output_path.name
                        and entry.get('size') == actual_size
                        and isinstance(entry.get('sha256'), str)
                        and re.fullmatch('[0-9a-f]{64}', entry['sha256'])
                        and isinstance(entry.get('md5'), str)
                        and re.fullmatch('[0-9a-f]{32}', entry['md5'])):
                    return {'sha256': entry['sha256'], 'md5': entry['md5'], 'size': actual_size}
    return None


def _output_facts(result_path, output_path):
    """Reuse SHA-256, MD5 and size emitted by docspec-rs when present, avoiding a full re-read."""
    cached = _cached_output_facts(result_path, output_path)
    return cached if cached is not None else file_facts(output_path)


def footer_sha256(path):
    """SHA-256 of the Parquet footer: its metadata, 4-byte length and closing magic."""
    with Path(path).open('rb') as source:
        source.seek(-8, 2)
        tail = source.read(8)
        if tail[4:] != b'PAR1':
            raise ValueError('Export is not a Parquet file')
        size = int.from_bytes(tail[:4], 'little') + 8
        source.seek(-size, 2)
        return sha256(source.read(size)).hexdigest()


def _shard_digest(shards):
    return sha256(json.dumps(shards, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def export_parts(pointer, *, prefix=None):
    """Validate a v2 manifest before using its paths, uploading, or retiring anything."""
    version = pointer.get('version', 1)
    if type(version) is not int:  # noqa: E721 - JSON booleans and floats compare equal to integers.
        raise ValueError('Invalid body_text pointer version')
    if version == 1 and 'shards' not in pointer:
        return [pointer]
    parts = pointer.get('shards')
    if (version != 2 or 'key' in pointer or not isinstance(parts, list)
            or not parts or pointer.get('sha256') != _shard_digest(parts)):
        raise ValueError('Invalid body_text shard manifest')
    if prefix is None:
        prefix = load_definition()['prefix']
    previous = ''
    for part in parts:
        if (not isinstance(part, dict)
                or not all(isinstance(part.get(k), str) and re.fullmatch('[0-9a-f]{64}', part[k])
                           for k in ('sha256', 'footer_sha256', 'first', 'last'))
                or part.get('key') != prefix + part['sha256'] + '.parquet'
                or not _positive_int(part.get('rows'))
                or not _positive_int(part.get('bytes')) or part['bytes'] > HARD_SHARD_BYTES
                or not previous < part['first'] <= part['last']):
            raise ValueError('Invalid body_text shard metadata or order')
        previous = part['last']
    for field in ('bytes', 'rows'):
        if not _positive_int(pointer.get(field)) or pointer[field] != sum(p[field] for p in parts):
            raise ValueError(f'Invalid body_text shard {field} total')
    return parts


def _write_parts(source, scratch, *, prefix, limit, group_rows, depth=0):
    """Stream sorted groups. Split again if the closed file (including its footer) overshoots."""
    with pq.ParquetFile(source) as parquet:
        # Decode at most a few of the 15 MiB texts at once. On an overshoot,
        # halve the row limit so even a single wide group makes progress.
        row_limit = max(1, parquet.metadata.num_rows // 2) if depth else parquet.metadata.num_rows
        groups = _row_groups(parquet, min(row_limit, group_rows), batch_size=8)
        pending = next(groups, None)
        while pending is not None:
            temp = scratch / f'part-{depth}.partial'
            first = pending.column(0)[0].as_py().hex()
            rows = 0
            with temp.open('wb') as stream:
                sink = _ReleaseSink(stream)
                with pq.ParquetWriter(
                    sink, parquet.schema_arrow, compression='zstd', write_page_index=True,
                    use_dictionary=False, dictionary_pagesize_limit=DICTIONARY_PAGE_SIZE_LIMIT,
                    data_page_size=256 << 10, write_batch_size=8, use_compliant_nested_type=False,
                ) as writer:
                    while pending is not None and rows + pending.num_rows <= row_limit:
                        writer.write_table(pending)
                        rows += pending.num_rows
                        last = pending.column(0)[-1].as_py().hex()
                        pending = next(groups, None)
                        if sink.tell() >= limit * 95 // 100:
                            break
                size = sink.tell()
            if size > limit:
                if rows == 1:
                    raise ValueError('A single body_text row exceeds max_shard_bytes')
                yield from _write_parts(temp, scratch, prefix=prefix, limit=limit,
                                        group_rows=group_rows, depth=depth + 1)
                temp.unlink()
                continue
            digest = sink.sha256.hexdigest()
            name = digest + '.parquet'
            temp.replace(scratch / name)
            yield dict(key=prefix + name, sha256=digest, bytes=size, rows=rows,
                       footer_sha256=footer_sha256(scratch / name), first=first, last=last)


def _shard_export(output, pointer, *, prefix, limit):
    with TemporaryDirectory(dir=output.parent) as staging:
        scratch = Path(staging)
        parts = list(_write_parts(output, scratch, prefix=prefix, limit=limit,
                                  group_rows=pointer['row_group_rows']))
        result = {k: v for k, v in pointer.items() if k not in ('key', 'footer_sha256')}
        result.update(version=2, shards=parts, sha256=_shard_digest(parts), bytes=sum(p['bytes'] for p in parts))
        # Keep the source intact and all parts private until the complete manifest passes.
        with ExitStack() as rollback:
            for part in export_parts(result, prefix=prefix):
                name = Path(part['key']).name
                destination = output.parent / name
                (scratch / name).replace(destination)
                rollback.callback(destination.unlink)
            output.unlink()
            rollback.pop_all()
    return result


def _resume_export_pointer(work, *, definition, limit, release_id, detail_facts, body_text, accepted,
                           incremental_versions, choose_sig):
    """Return a verified completed pointer from ``work/current.json`` when every binding and shard matches."""
    pointer_path = work / 'current.json'
    ckpt_path = work / 'choose-checkpoint.json'
    if not pointer_path.is_file() or not ckpt_path.is_file():
        return None
    try:
        pointer = json.loads(pointer_path.read_text(encoding='utf-8'))
        ckpt = json.loads(ckpt_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(pointer, dict) or not isinstance(ckpt, dict):
        return None
    if ckpt.get('signature') != choose_sig:
        return None
    expected_inc = dict(sorted(incremental_versions.items())) if incremental_versions else None
    expected_versions = dict(sorted(accepted['versions'].items()))
    if (type(pointer.get('version')) is not int or pointer['version'] not in (1, 2)
            or type(pointer.get('rows')) is not int or pointer['rows'] < 0
            or not isinstance(pointer.get('coverage'), dict)
            or pointer.get('contact_policy_sha256') != POLICY_SHA256
            or pointer.get('release_id') != release_id
            or pointer.get('detail') != dict(sha256=detail_facts['sha256'], size=detail_facts['size'])
            or pointer.get('body_text') != (body_text if isinstance(body_text, dict) else None)
            or pointer.get('selection') != accepted['identity']
            or pointer.get('parser_versions') != expected_versions
            or pointer.get('incremental_versions') != expected_inc
            or type(pointer.get('row_group_rows')) is not int
            or pointer['row_group_rows'] != definition['settings']['row_group_rows']
            or type(pointer.get('max_text_json_bytes')) is not int
            or pointer['max_text_json_bytes'] != definition['max_text_json_bytes']):
        return None
    try:
        parts = export_parts(pointer, prefix=definition['prefix'])
        for part in parts:
            if not isinstance(part, dict):
                return None
            sha = part.get('sha256')
            fsha = part.get('footer_sha256')
            pbytes = part.get('bytes')
            pkey = part.get('key')
            if (not isinstance(sha, str) or re.fullmatch('[0-9a-f]{64}', sha) is None
                    or not isinstance(fsha, str) or re.fullmatch('[0-9a-f]{64}', fsha) is None
                    or not _positive_int(pbytes) or pbytes > limit
                    or pkey != definition['prefix'] + sha + '.parquet'):
                return None
            path = work / 'export.parquet' if part is pointer else work / Path(pkey).name
            if not path.is_file() or path.stat().st_size != pbytes:
                return None
            facts = file_facts(path)
            if facts['sha256'] != sha or footer_sha256(path) != fsha:
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pointer


def _input_signature(value):
    if value is None or isinstance(value, dict):
        return value
    resolved = Path(value).resolve()
    return dict(path=str(resolved), **file_facts(resolved))


def _unreadable_signature(entry):
    if isinstance(entry, dict):
        path = Path(entry['path']).resolve()
        return dict(entry, path=str(path), sha256=file_facts(path)['sha256'])
    path = Path(entry).resolve()
    return dict(path=str(path), sha256=file_facts(path)['sha256'])


def _valid_choose_counts(counts, *, with_readings, with_unreadable, with_overrides):
    """Validate cached Job 1 counts strictly before skipping Job 1 on resume=True."""
    if not isinstance(counts, dict):
        return False

    def _single_int(name, *, require_zero=False):
        rows = counts.get(name)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return False
        n = rows[0].get('n')
        if type(n) is not int or n < 0:
            return False
        return (n == 0) if require_zero else True

    def _group_rows(name, str_keys):
        rows = counts.get(name)
        if not isinstance(rows, list):
            return False
        for row in rows:
            if not isinstance(row, dict):
                return False
            if any(not isinstance(row.get(k), str) for k in str_keys):
                return False
            n = row.get('n')
            if type(n) is not int or n < 0:
                return False
        return True

    if not (_single_int('saved') and _single_int('eligible_saved')
            and _single_int('parser_conflicts', require_zero=True)
            and _group_rows('excluded_saved', ('source_role',))):
        return False
    if with_overrides and not _single_int('invalid_selected_outcomes', require_zero=True):
        return False
    if with_readings and not _group_rows('readings', ('parser', 'status')):
        return False
    if with_unreadable and not _group_rows('unreadable', ('parser',)):
        return False
    return True


def _choose_checkpoint_signature(*, body_text, detail_facts, accepted, supported_parsers,
                                 incremental_versions, readings_table, unreadable_files):
    return sha256(json.dumps(dict(
        body_text=_input_signature(body_text),
        detail=detail_facts,
        selection=accepted['identity'],
        supported_parsers=sorted(supported_parsers),
        active_override_parsers=sorted({row['parser'] for row in accepted['overrides']}),
        active_overrides=len(accepted['overrides']),
        parser_versions=dict(sorted(accepted['versions'].items())),
        incremental_versions=dict(sorted(incremental_versions.items())) if incremental_versions else None,
        readings=_input_signature(readings_table),
        unreadable_files=[_unreadable_signature(item) for item in unreadable_files],
    ), sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def export(*, engine, work, body_text, detail, readings_table=None, unreadable_files=(), versions=None,
           definition=None, release_id=None, selection=None, incremental_versions=None,
           validated_text_pin=None, validation_storage_client=None, validation_expected_bucket=None,
           validation_diagnostics=None, max_shard_bytes=None, resume=False):
    """Run the export job into ``work`` and write the pointer it would publish beside it.

    ``body_text`` and ``readings_table`` are exact native pins (or Parquet stages in tests);
    ``detail`` is the release's local `detail.parquet`. Returns the pointer.
    ``validated_text_pin`` is an optional proof dict (or sequence of proof dicts) from
    ``body_text_selection.validation_evidence()``. Any uncovered override partitions
    are verified directly against ``body_text`` before writing the pointer.
    When ``resume`` is true, reuses a verified completed ``current.json`` and its local shards
    (or a verified ``chosen.parquet`` checkpoint from Job 1) when every input pin matches.
    """
    from congress_api.retention.provenance import field
    if type(resume) is not bool:
        raise ValueError('body_text export resume must be boolean')
    unreadable_files = tuple(unreadable_files)
    definition = load_definition() if definition is None else definition
    limit = definition.get('max_shard_bytes', DEFAULT_SHARD_BYTES) if max_shard_bytes is None else max_shard_bytes
    if not _positive_int(limit) or limit > HARD_SHARD_BYTES:
        raise ValueError('Invalid max_shard_bytes for body_text')
    versions = versions or {p: readings.current_version(p) for p in definition['parsers']}
    supported_parsers = sorted(versions)
    accepted = body_text_selection.load(selection, versions)
    if accepted['overrides'] and readings_table is None:
        raise ValueError('Explicit selections require retained readings')
    versions = accepted['versions']
    work = Path(work).resolve()
    detail_facts = file_facts(detail)
    choose_sig = _choose_checkpoint_signature(
        body_text=body_text, detail_facts=detail_facts, accepted=accepted,
        supported_parsers=supported_parsers, incremental_versions=incremental_versions,
        readings_table=readings_table, unreadable_files=unreadable_files,
    )
    if resume:
        work.mkdir(parents=True, exist_ok=True)
        resumed = _resume_export_pointer(
            work, definition=definition, limit=limit, release_id=release_id,
            detail_facts=detail_facts, body_text=body_text, accepted=accepted,
            incremental_versions=incremental_versions, choose_sig=choose_sig,
        )
        if resumed is not None:
            return resumed
        (work / 'current.json').unlink(missing_ok=True)
    else:
        work.mkdir(parents=True, exist_ok=False)
    choices_input = body_text_selection.selection_input(work, accepted)
    exclusions_input = body_text_selection.publication_exclusions_input(work, accepted)
    body_text_input = table_input('body_text', body_text)
    choose_ckpt_path = work / 'choose-checkpoint.json'
    choose_counts = None
    if resume and choose_ckpt_path.is_file() and (work / 'chosen.parquet').is_file():
        try:
            ckpt = json.loads(choose_ckpt_path.read_text(encoding='utf-8'))
            if (isinstance(ckpt, dict) and ckpt.get('signature') == choose_sig
                    and ckpt.get('chosen_sha256') == file_facts(work / 'chosen.parquet')['sha256']
                    and _valid_choose_counts(
                        ckpt.get('counts'),
                        with_readings=readings_table is not None,
                        with_unreadable=bool(unreadable_files),
                        with_overrides=bool(accepted['overrides']),
                    )):
                body_text_selection.validate_counts(ckpt['counts'])
                choose_counts = ckpt['counts']
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            choose_counts = None
    if choose_counts is None:
        choose_inputs = [body_text_input, dict(name='detail', kind='parquet', path=str(Path(detail).resolve())),
                         choices_input, exclusions_input]
        selection_steps = []
        if readings_table is not None:
            choose_inputs.append(table_input('readings', readings_table))
            selection_steps.append(dict(name='selected_body_readings', materialize=True,
                                        sql=body_text_selection.selected_sql('readings', accepted,
                                            columns=('body_sha', 'parser', 'parser_version', 'status'),
                                            incremental_versions=incremental_versions)))
        schema = dict(id='Utf8', body_sha256='Utf8', parser='Utf8', parser_version='Utf8',
                      reason='Utf8', supersedes='Utf8')
        if unreadable_files:
            choose_inputs.append(dict(name='unreadable', kind='json_lines', files=list(unreadable_files),
                                      schema=dict(fields=[field(k, v) for k, v in schema.items()], metadata={})))
        else:
            choose_inputs.append(json_input(work, 'unreadable', [], **schema))
        selection_steps += [
            dict(name='active_body_unreadable', sql=f'SELECT u.* FROM unreadable u WHERE {active_unreadable_where()}'),
            dict(name='selected_body_unreadable', materialize=True, sql=body_text_selection.selected_sql(
                'active_body_unreadable', accepted, body="decode(r.body_sha256,'hex')",
                incremental_versions=incremental_versions))]
        # Job 1 resolves the selected `(body_sha, parser, parser_version)` keys into a small Parquet
        # input so Job 2 builds hash tables only on narrow keys and streams wide `body_text` rows.
        choose_job_dir = work / 'choose-job'
        if resume:
            if choose_job_dir.exists():
                import shutil
                shutil.rmtree(choose_job_dir)
            (work / 'chosen.parquet').unlink(missing_ok=True)
            choose_ckpt_path.unlink(missing_ok=True)
        choose_counts = run_job(choose_job_dir, engine, inputs=choose_inputs,
            steps=selection_steps + choose_steps(versions, selection=accepted,
                                                 incremental_versions=incremental_versions,
                                                 with_readings=readings_table is not None),
            outputs=[parquet_output(work, 'chosen', 'SELECT body_sha,parser,parser_version FROM chosen', ('body_sha',))],
            queries=choose_queries(with_readings=readings_table is not None, with_unreadable=bool(unreadable_files))
                    + body_text_selection.validation_queries(accepted))
        body_text_selection.validate_counts(choose_counts)
        if choose_counts['parser_conflicts'][0]['n']:
            raise ValueError('A saved body has body text under more than one parser')
        durable_json(choose_ckpt_path, dict(
            signature=choose_sig,
            chosen_sha256=file_facts(work / 'chosen.parquet')['sha256'],
            counts=choose_counts,
        ))
    settings = dict(definition['settings'], order_by=[dict(field=k) for k in definition['settings']['order_by']],
                    dictionary_columns=[], delta_columns=[], key_column=None)
    output = work / 'export.parquet'
    export_inputs = [body_text_input, dict(name='chosen', kind='parquet', path=str(work / 'chosen.parquet')),
                     choices_input]
    uncovered = (
        body_text_selection.uncovered_partitions(
            accepted, body_text, validated_text_pin,
            client=validation_storage_client, expected_bucket=validation_expected_bucket,
            diagnostics=validation_diagnostics,
        )
        if accepted['overrides'] else frozenset()
    )
    text_checks = [] if (not accepted['overrides'] or not uncovered) else [
        q for q in body_text_selection.validation_queries(
            accepted, text_table='body_text', text_partitions=uncovered,
        )
        if q['name'] == 'invalid_selected_text'
    ]
    export_job_dir = work / 'job'
    if resume:
        if export_job_dir.exists():
            import shutil
            shutil.rmtree(export_job_dir)
        output.unlink(missing_ok=True)
    export_counts = run_job(export_job_dir, engine, inputs=export_inputs,
        steps=read_steps(max_json_bytes=definition['max_text_json_bytes']),
        outputs=[dict(name='export.parquet', path=str(output), sql=OUTPUT_SQL, settings=settings)],
        queries=export_queries() + text_checks)
    if export_counts['invalid_offsets'][0]['n']:
        raise ValueError('Cannot resolve public body_text page offsets after contact masking')
    body_text_selection.validate_counts(export_counts)
    counts = {**choose_counts, **export_counts}
    facts = _output_facts(export_job_dir / 'result.json', output)
    digest, size = facts['sha256'], facts['size']
    by_parser = {row['parser']: row for row in counts['rows']}
    max_json_bytes = (counts['max_json_bytes'][0]['max_json_bytes'] if counts.get('max_json_bytes') else None)
    pointer = dict(version=1, contact_policy_sha256=POLICY_SHA256, key=definition['prefix'] + digest + '.parquet', sha256=digest, bytes=size,
        rows=sum(row['rows'] for row in by_parser.values()), footer_sha256=footer_sha256(output),
        row_group_rows=definition['settings']['row_group_rows'], max_text_json_bytes=definition['max_text_json_bytes'],
        body_text=body_text if isinstance(body_text, dict) else None, release_id=release_id,
        detail=dict(sha256=detail_facts['sha256'], size=detail_facts['size']),
        parser_versions=dict(sorted(versions.items())),
        **({'truncated_body_sha256': [r['sha256'] for r in counts['truncated']]} if counts['truncated'] else {}),
        selection=accepted['identity'],
        **({'incremental_versions': dict(sorted(incremental_versions.items()))} if incremental_versions else {}),
        coverage=dict(saved_bodies=counts['saved'][0]['n'],
            eligible_saved_bodies=counts['eligible_saved'][0]['n'],
            excluded_by_source_role={r['source_role']: r['n'] for r in counts['excluded_saved']},
            unmatched_exclusions=len(accepted['excluded_bodies']) - sum(r['n'] for r in counts['excluded_saved']),
            bodies_with_text={p: r['rows'] for p, r in by_parser.items()},
            ocr_pages=sum(r['ocr_pages'] for r in by_parser.values()),
            ocr_bodies=sum(r['ocr_bodies'] for r in by_parser.values()),
            truncated=sum(r['truncated'] for r in by_parser.values()),
            max_json_bytes=max_json_bytes,
            readings={f"{r['parser']}:{r['status']}": r['n'] for r in counts.get('readings', [])} or None,
            unreadable={r['parser']: r['n'] for r in counts.get('unreadable', [])} if unreadable_files else None))
    if size > limit:
        pointer = _shard_export(output, pointer, prefix=definition['prefix'], limit=limit)
    durable_json(work / 'current.json', pointer)
    return pointer


def publish(client, *, bucket, export_path, pointer, expected_pointer_etag, journal, pointer_key=None, retire=True,
            facts=None, max_workers=None, definition=None):
    """HEAD content-addressed key first; upload create-only by single-pass concurrent multipart, then CAS pointer.

    Checks ``HEAD`` on ``derived/body_text/<sha256>.parquet`` before reading or uploading so
    retries and pre-existing valid R2 exports never re-hash or re-upload multi-GB Parquets.
    When absent, streams a single-pass concurrent multipart upload (32 MiB parts, ``Content-MD5``,
    ``If-None-Match: *`` on completion, exact composite ETag verification) verifying SHA-256 in
    flight before completing. The pointer is a compare-and-swap: ``If-Match`` its current ETag,
    or ``If-None-Match: *`` when none exists. ``journal`` receives each upload stage. When
    ``retire`` is false (staging ahead of the release pointer flip), older exports under the
    prefix stay intact until promotion.
    """
    from viewer_publication.client import publish_manifest_pointer
    definition = load_definition() if definition is None else definition
    if pointer.get('contact_policy_sha256') != POLICY_SHA256:
        raise ValueError('Missing or stale body_text contact policy')
    parts = export_parts(pointer, prefix=definition['prefix'])
    outcomes = []
    for part in parts:
        single = part is pointer
        path = Path(export_path) if single else Path(export_path).parent / Path(part['key']).name
        outcomes.append(_upload_part(client, bucket, path, part, definition, journal,
                                     facts if single else None, max_workers))
    outcome = 'created' if 'created' in outcomes else 'already_exists'
    pointer_key = pointer_key or definition['pointer']
    published = publish_manifest_pointer(client, bucket=bucket, pointer=pointer,
        key=pointer_key, expected_etag=expected_pointer_etag)
    retired = retire_unnamed(client, bucket=bucket, prefix=definition['prefix'], pointer_key=pointer_key) if retire else []
    return dict(export=outcome, pointer=published, retired=retired)


def _upload_part(client, bucket, export_path, pointer, definition, journal, facts, max_workers):
    from viewer_publication import archive_multipart
    from viewer_publication.archive_publish import IMMUTABLE
    expected_sha = pointer.get('sha256')
    expected_size = pointer.get('bytes')
    if (not isinstance(expected_sha, str) or re.fullmatch('[0-9a-f]{64}', expected_sha) is None
            or not _positive_int(expected_size) or expected_size > HARD_SHARD_BYTES
            or pointer.get('key') != definition['prefix'] + expected_sha + '.parquet'):
        raise ValueError('Export bytes differ from the pointer that names them')
    if not export_path.is_file() or export_path.stat().st_size != expected_size:
        raise ValueError('Export bytes differ from the pointer that names them')
    if facts is not None:
        if facts.get('sha256') != expected_sha or facts.get('size') != expected_size:
            raise ValueError('Export bytes differ from the pointer that names them')
        transfer_facts = dict(facts)
    else:
        cached = _cached_output_facts(export_path.parent / 'job/result.json', export_path)
        if cached is not None and cached['sha256'] == expected_sha and cached['size'] == expected_size:
            transfer_facts = cached
        else:
            transfer_facts = {'sha256': expected_sha, 'size': expected_size}
    try:
        exists, _ = archive_multipart.head_existing(
            client,
            bucket=bucket,
            key=pointer['key'],
            size=expected_size,
            expected_md5=transfer_facts.get('md5'),
        )
    except ValueError as error:
        raise ValueError('An existing export key holds other bytes') from error
    if exists:
        outcome = 'already_exists'
    else:
        computed = {}
        transfer_kwargs = {}
        if max_workers is not None:
            transfer_kwargs['max_workers'] = max_workers
        try:
            outcome = archive_multipart.transfer(
                client,
                bucket=bucket,
                key=pointer['key'],
                source=export_path,
                facts=transfer_facts,
                content_type=CONTENT_TYPE,
                cache_control=IMMUTABLE,
                record=lambda stage: journal(dict(stage, key=pointer['key'])),
                on_transport=computed.update,
                **transfer_kwargs,
            )
        except ValueError as error:
            if 'expected identity' in str(error) or 'size' in str(error):
                raise ValueError('Export bytes differ from the pointer that names them') from error
            raise
        if outcome == 'already_exists':
            try:
                matched, _ = archive_multipart.head_existing(
                    client,
                    bucket=bucket,
                    key=pointer['key'],
                    size=expected_size,
                    expected_md5=transfer_facts.get('md5'),
                    expected_etag=computed.get('etag'),
                )
            except ValueError as error:
                raise ValueError('An existing export key holds other bytes') from error
            if not matched:
                raise ValueError('An existing export key holds other bytes')
    return outcome


def retire_unnamed(client, *, bucket, prefix, pointer_key):
    """Delete each export under ``prefix`` that the current pointer does not name; return their keys.

    The pointer is read afresh, so a pointer another publisher moved since is the one kept. Only
    content-named exports (``<prefix><sha256>.parquet``) are candidates, never the pointer or any
    other key, and one written after the pointer last changed is kept: it may be another
    publisher's upload whose pointer move is still to come. Deletion only; no object is replaced.
    Cost: one pointer read, one listing page per 1,000 keys and one DELETE per retired export.
    """
    response = client.get_object(Bucket=bucket, Key=pointer_key)
    with response['Body'] as body:
        pointer = json.loads(body.read(1 << 20))
    named = {part['key'] for part in export_parts(pointer, prefix=prefix)}
    moved = response['LastModified']
    pattern = re.compile(re.escape(prefix) + '[0-9a-f]{64}[.]parquet')
    if not named or any(pattern.fullmatch(key) is None for key in named):
        raise ValueError('The body-text pointer names no content-named export')
    retired, token = [], None
    while True:
        request = dict(Bucket=bucket, Prefix=prefix, **({} if token is None else dict(ContinuationToken=token)))
        page = client.list_objects_v2(**request)
        for item in page.get('Contents', []):
            if pattern.fullmatch(item['Key']) and item['Key'] not in named and item['LastModified'] <= moved:
                retired.append(item['Key'])
        if not page.get('IsTruncated'):
            break
        following = page.get('NextContinuationToken')
        if not isinstance(following, str) or not following or following == token:
            raise ValueError('Body-text export listing did not advance')
        token = following
    for key in retired:  # after the listing, so no page is read while keys are being removed
        client.delete_object(Bucket=bucket, Key=key)
    return retired


SPEC_REQUIRED = {'body_text', 'detail', 'work'}
SPEC_OPTIONAL = {'readings', 'unreadable_files', 'release_id', 'selection', 'incremental_versions'}


def _pointer_etag(client, *, bucket, key):
    """The pointer's current ETag for the compare-and-swap, or None when there is none yet."""
    try:
        return client.head_object(Bucket=bucket, Key=key)['ETag']
    except Exception as error:
        if (getattr(error, 'response', None) or {}).get('Error', {}).get('Code') in {'404', 'NoSuchKey', 'NotFound'}:
            return None
        raise


def main(argv=None, *, client=None):
    """Plan, build or publish one release's body_text export, as `congress_api.cli.body_text` runs the producer.

    The spec names ``body_text`` (an exact native pin or a Parquet path), the release's local
    ``detail`` Parquet and ``work``; ``readings`` (pin or path), ``unreadable_files`` and
    ``release_id`` add coverage. ``--execute`` writes the Parquet files and ``current.json`` under
    ``work`` on a local-only engine; ``--publish`` then uploads them to the definition's bucket with
    R2 credentials from the environment, journaling each multipart stage beside them.
    """
    import argparse
    import os
    from docspec_client.client import NativeDatasets
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('--spec', required=True, type=Path)
    parser.add_argument('--engine-config', default=os.environ.get('DOCSPEC_JOB_CONFIG'))
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument('--plan', action='store_true', help='Validate the spec and name the work directory')
    actions.add_argument('--execute', action='store_true', help='Build the export and its pointer under work')
    parser.add_argument('--publish', action='store_true', help='With --execute: upload the export, move the pointer')
    args = parser.parse_args(argv)
    if args.publish and not args.execute:
        parser.error('--publish requires --execute')
    spec = json.loads(args.spec.read_text())
    if not isinstance(spec, dict) or not SPEC_REQUIRED <= spec.keys() or spec.keys() - SPEC_REQUIRED - SPEC_OPTIONAL:
        parser.error('Body-text export spec requires body_text, detail and work')
    definition = load_definition()
    work = Path(spec['work']).resolve()
    if args.plan:
        print(json.dumps(dict(status='planned', executed=False, work=str(work), key_prefix=definition['prefix'],
                              pointer=definition['pointer']), sort_keys=True))
        return 0
    if not args.engine_config:
        parser.error('An explicit pinned engine configuration is required')
    with NativeDatasets.from_config(args.engine_config) as engine:
        remote_input = isinstance(spec['body_text'], dict) and str(spec['body_text'].get('metadata_location', '')).startswith('s3://')
        if engine.remote is not None and not remote_input:
            parser.error('Local body-text export inputs require a local-only engine configuration')
        pointer = export(engine=engine, work=work, body_text=spec['body_text'], detail=spec['detail'],
                         readings_table=spec.get('readings'), unreadable_files=spec.get('unreadable_files', ()),
                         definition=definition, release_id=spec.get('release_id'), selection=spec.get('selection'),
                         incremental_versions=spec.get('incremental_versions'))
    result = dict(status='exported', executed=True, work=str(work), pointer=pointer)
    if args.publish:
        from congress_shared.storage import connect_r2
        bucket = definition['bucket']
        client = client or connect_r2(bucket=bucket, connect_timeout=15, read_timeout=180,
                                      retries={'total_max_attempts': 1})
        result.update(status='published', published=publish(client, bucket=bucket, export_path=work / 'export.parquet',
            pointer=pointer, definition=definition, expected_pointer_etag=_pointer_etag(client, bucket=bucket, key=definition['pointer']),
            journal=lambda stage: durable_json(work / 'upload-journal.json', stage)))
    print(json.dumps(result, default=str, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

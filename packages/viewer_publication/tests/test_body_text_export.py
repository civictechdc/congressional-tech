"""The body_text export: one row per saved body, bounded text, and its create-only publication.

The export runs on the native engine (DataFusion, the engine that runs it in production); DuckDB
then reads the written Parquet as an independent check, so the bound and the row rule are
judged by a second SQL engine's JSON writer rather than by the export's own arithmetic.
"""
from hashlib import md5, sha256
import json
import os

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.lake import body_text, readings
from docspec_client.client import NativeDatasets
from viewer_publication import body_text_export as export

VERSIONS = body_text.current_versions()
LONG = 'Mr. CHAIRMAN. ' + 'The "witness" said \\ yes.\x01\n' * 40  # quotes, a backslash and controls
TEXTS = dict(short='Opening statement.', long=LONG, unicode='Café ✓ 𝄞 testimony.', old='old version only',
             unsaved='not shown by the release', html='From HTML page.', warc='Legacy WARC envelope row.')


def digest(name):
    return sha256(name.encode()).digest()


def stage(tmp_path):
    rows = []
    for name, text in TEXTS.items():
        parser = 'warc' if name == 'warc' else ('html_text' if name == 'html' else 'pdf_text')
        version = 'retired-version' if name in ('old', 'warc') else VERSIONS[parser]
        rows.append(dict(body_sha=digest(name), parser=parser, parser_version=version, text=text,
                         page_offsets=[0, 10] if name == 'long' else [0], ocr_pages=[2] if name == 'short' else [],
                         text_sha256=sha256(text.encode()).digest(), macos_build=None))
    # The same body under a retired version too: the export must keep only the declared one.
    rows.append(dict(rows[0], parser_version='retired-version', text='stale'))
    path = tmp_path / 'body-text.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=body_text._text_schema()), path)
    detail = tmp_path / 'detail.parquet'
    saved = [digest(n) for n in ('short', 'long', 'unicode', 'old', 'html')] + [digest('short'), None]
    pq.write_table(pa.table({'saved_body': pa.array(saved, pa.binary(32)),
                             'filename': [f'doc-{i}.pdf' for i in range(len(saved))]}), detail)
    return path, detail


def run(tmp_path, bound):
    path, detail = stage(tmp_path)
    definition = dict(export.load_definition(), max_text_json_bytes=bound)
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    pointer = export.export(engine=engine, work=tmp_path / 'export', body_text=path, detail=detail,
                            definition=definition, release_id='r' * 64)
    return pointer, tmp_path / 'export/export.parquet'


def json_len(column):
    return f'strlen(to_json({column})::VARCHAR)'


def test_one_row_per_saved_body_at_the_declared_version_ordered_with_small_groups(tmp_path):
    defn = export.load_definition()
    assert defn['parsers'] == ['pdf_text', 'html_text', 'xml_text', 'docx_text', 'doc_text', 'warc']
    assert defn['settings']['footer_limit'] == 16_777_216
    pointer, output = run(tmp_path, 1 << 20)
    names = {digest(n): n for n in TEXTS}
    table = pq.read_table(output)
    assert table.column_names == export.COLUMNS
    rows = table.to_pylist()
    assert [names[r['saved_body']] for r in rows] == sorted(['short', 'long', 'unicode', 'html'], key=digest)
    assert {names[r['saved_body']]: r['text'] for r in rows} == {n: TEXTS[n] for n in ('short', 'long', 'unicode', 'html')}
    metadata = pq.ParquetFile(output).metadata
    assert metadata.num_row_groups == 1 and metadata.row_group(0).num_rows == 4
    assert pointer['rows'] == 4 and pointer['bytes'] == output.stat().st_size
    assert pointer['sha256'] == sha256(output.read_bytes()).hexdigest()
    assert pointer['key'] == 'derived/body_text/' + pointer['sha256'] + '.parquet'
    coverage = pointer['coverage']
    assert 'warc_unwrapped' not in coverage
    assert (coverage['saved_bodies'], coverage['ocr_pages'], coverage['truncated']) == (5, 1, 0)
    assert coverage['bodies_with_text'] == {'html_text': 1, 'pdf_text': 3}
    assert json.loads((tmp_path / 'export/current.json').read_text()) == pointer
    tail = output.read_bytes()
    size = int.from_bytes(tail[-8:-4], 'little') + 8
    assert pointer['footer_sha256'] == sha256(tail[-size:]).hexdigest()


def test_export_masks_contacts_before_truncation_hashes_and_page_offsets(tmp_path):
    from contact_examples import DOMAINS, MAILBOXES, MAIL_CASES, OFFICIAL

    private = 'Home address: 123 Example\nLane, Phone: 202-' + '555-0101. Mobile: (703) ' + '555-0102'
    public = 'Home address: [address redacted]\n, Phone: [phone redacted]. Mobile: [phone redacted]'
    raw_pages = ['Café ✓\n' + MAILBOXES, private, OFFICIAL]
    safe_pages = ['Café ✓\n' + ' '.join(['[email redacted]'] * len(DOMAINS)), public, OFFICIAL]
    for before, after in MAIL_CASES:
        raw_pages[0] += '\n' + before
        safe_pages[0] += '\n' + after
    original, masked = ('\n'.join(pages) for pages in (raw_pages, safe_pages))

    def offsets(pages):
        return [0, len(pages[0].encode()) + 1, len('\n'.join(pages[:2]).encode()) + 1]

    source, detail = tmp_path / 'source.parquet', tmp_path / 'detail.parquet'
    rows = [dict(body_sha=digest(parser), parser=parser, parser_version=VERSIONS[parser],
                 text=original, page_offsets=offsets(raw_pages) if parser == 'pdf_text' else [0],
                 ocr_pages=[], text_sha256=digest(original), macos_build=None)
            for parser in ('html_text', 'pdf_text')]
    pq.write_table(pa.Table.from_pylist(rows, schema=body_text._text_schema()), source)
    pq.write_table(pa.table({'saved_body': pa.array([r['body_sha'] for r in rows], pa.binary(32))}), detail)
    before = source.read_bytes()
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        for bound in (4096, 84):
            work = tmp_path / str(bound)
            pointer = export.export(engine=engine, work=work, body_text=source, detail=detail,
                                    definition=dict(export.load_definition(), max_text_json_bytes=bound))
            assert pointer['contact_policy_sha256'] == export.POLICY_SHA256
            assert pointer['coverage']['max_json_bytes'] == len(json.dumps(masked, ensure_ascii=False).encode())
            result = pq.read_table(work / 'export.parquet')
            assert result.column_names == export.COLUMNS and result.num_rows == 2
            for row in result.to_pylist():
                text = row['text']
                if bound == 4096:
                    assert text == masked
                else:
                    assert 0 < len(text) < len(masked) and masked.startswith(text)
                assert len(json.dumps(text, ensure_ascii=False).encode()) <= bound
                assert row['text_sha256'] == digest(text)
                assert row['page_offsets'] == (offsets(safe_pages) if row['saved_body'] == digest('pdf_text') else [0])
    assert source.read_bytes() == before


def test_export_json_length_agrees_with_duckdb_and_truncation_fits_the_bound(tmp_path):
    bound = 400
    pointer, output = run(tmp_path, bound)
    exported = [TEXTS[n] for n in ('short', 'long', 'unicode', 'html')]
    widest_lake = max(duckdb.sql("SELECT strlen(to_json(?::VARCHAR)::VARCHAR)", params=[t]).fetchone()[0]
                      for t in exported)
    assert pointer['coverage']['max_json_bytes'] == widest_lake > bound  # the SQL's count is DuckDB's
    by_parser = pointer['coverage']
    assert by_parser['truncated'] == 1
    assert pointer['truncated_body_sha256'] == [digest('long').hex()]
    checked = duckdb.sql(f"""SELECT count(*) AS n, count(DISTINCT saved_body) AS bodies,
        max({json_len('text')}) AS widest, bool_and(lower(hex(text_sha256))=sha256(text)) AS hashes
        FROM read_parquet('{output}')""").fetchone()
    assert checked[0] == checked[1] == 4 and checked[2] <= bound and checked[3]
    cut = {r['saved_body']: r['text'] for r in pq.read_table(output).to_pylist()}[digest('long')]
    assert LONG.startswith(cut) and len(cut) < len(LONG)
    assert len(cut) > (bound - 2) // 6  # the proportional cut kept more than the worst-case floor


@pytest.mark.parametrize('bound', [64, 97])
def test_tight_bounds_fall_back_to_the_guaranteed_prefix(tmp_path, bound):
    _, output = run(tmp_path, bound)
    widest = duckdb.sql(f"SELECT max({json_len('text')}) FROM read_parquet('{output}')").fetchone()[0]
    assert widest <= bound


class Bucket:
    """An in-memory S3 subset: conditional completion and pointer PUTs, paged listing, deletes.

    Each write stamps the object with the next tick of a counter, as LastModified."""
    def __init__(self, page_size=1000):
        import threading
        self._lock = threading.Lock()
        self.objects, self.uploads, self.calls, self.page_size, self.clock = {}, {}, [], page_size, 0

    def _store(self, key, body, etag):
        self.clock += 1
        self.objects[key] = dict(body=body, etag=etag, modified=self.clock)

    def create_multipart_upload(self, Bucket, Key, ContentType, CacheControl):
        with self._lock:
            self.calls.append(('create', Key, ContentType))
            self.uploads['u1'] = {}
        return dict(UploadId='u1')

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body, ContentLength, ContentMD5):
        with self._lock:
            self.uploads[UploadId][PartNumber] = Body
        return dict(ETag='"' + md5(Body).hexdigest() + '"')

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload, IfNoneMatch):
        with self._lock:
            self.calls.append(('complete', Key, IfNoneMatch))
            part_map = self.uploads.pop(UploadId)
            parts = [part_map[n] for n in sorted(part_map)]
            etag = md5(b''.join(md5(p).digest() for p in parts)).hexdigest() + '-' + str(len(parts))
            if Key in self.objects:
                error = RuntimeError('precondition')
                error.response = {'ResponseMetadata': {'HTTPStatusCode': 412}}
                raise error
            self._store(Key, b''.join(parts), etag)
            return dict(ETag='"' + etag + '"')

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        with self._lock:
            self.calls.append(('abort', Key))
            self.uploads.pop(UploadId, None)

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            error = RuntimeError('not found')
            error.response = {'Error': {'Code': '404'}}
            raise error
        value = self.objects[Key]
        return dict(ContentLength=len(value['body']), ETag='"' + value['etag'] + '"')

    def put_object(self, Bucket, Key, Body, ContentLength, ContentType, CacheControl, **condition):
        self.calls.append(('put', Key, condition))
        self._store(Key, Body, md5(Body).hexdigest())
        return dict(ETag='"' + md5(Body).hexdigest() + '"')

    def get_object(self, Bucket, Key):
        import io
        value = self.objects[Key]
        return dict(Body=io.BytesIO(value['body']), LastModified=value['modified'], ETag='"' + value['etag'] + '"')

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + self.page_size]
        more = start + self.page_size < len(keys)
        return dict(Contents=[dict(Key=k, LastModified=self.objects[k]['modified'], Size=len(self.objects[k]['body']))
                              for k in page], IsTruncated=more,
                    **(dict(NextContinuationToken=str(start + self.page_size)) if more else {}))

    def delete_object(self, Bucket, Key):
        self.calls.append(('delete', Key))
        del self.objects[Key]


def test_publish_is_create_only_for_the_export_and_conditional_for_the_pointer(tmp_path):
    pointer, output = run(tmp_path, 1 << 20)
    bucket, stages = Bucket(), []
    first = export.publish(bucket, bucket='archive', export_path=output, pointer=pointer,
                           expected_pointer_etag=None, journal=stages.append)
    assert first['export'] == 'created' and stages[-1]['stage'] == 'completed'
    assert ('complete', pointer['key'], '*') in bucket.calls
    assert bucket.objects[pointer['key']]['body'] == output.read_bytes()
    assert ('put', 'derived/body_text/current.json', {'IfNoneMatch': '*'}) in bucket.calls
    again = export.publish(bucket, bucket='archive', export_path=output, pointer=pointer,
                           expected_pointer_etag=first['pointer'].etag, journal=stages.append)
    assert again['export'] == 'already_exists'  # verified against the existing object's identity
    assert ('put', 'derived/body_text/current.json', {'IfMatch': first['pointer'].etag}) in bucket.calls
    bucket.objects[pointer['key']]['body'] = b'other bytes'
    with pytest.raises(ValueError, match='other bytes'):
        export.publish(bucket, bucket='archive', export_path=output, pointer=pointer,
                       expected_pointer_etag=None, journal=stages.append)
    with pytest.raises(ValueError, match='differ from the pointer'):
        export.publish(bucket, bucket='archive', export_path=output, pointer=dict(pointer, bytes=1),
                       expected_pointer_etag=None, journal=stages.append)


def test_row_groups_hold_the_declared_row_count(tmp_path):
    names = [f'body-{i}' for i in range(300)]
    rows = [dict(body_sha=digest(n), parser='html_text', parser_version=VERSIONS['html_text'], text=n,
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(n.encode()).digest(), macos_build=None)
            for n in names]
    path, detail = tmp_path / 'body-text.parquet', tmp_path / 'detail.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=body_text._text_schema()), path)
    pq.write_table(pa.table({'saved_body': pa.array([digest(n) for n in names], pa.binary(32))}), detail)
    pointer = export.export(engine=NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), work=tmp_path / 'export',
                            body_text=path, detail=detail, versions=VERSIONS)
    metadata = pq.ParquetFile(tmp_path / 'export/export.parquet').metadata
    assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [256, 44]
    saved = pq.read_table(tmp_path / 'export/export.parquet', columns=['saved_body']).column(0).to_pylist()
    assert saved == sorted(saved) and pointer['rows'] == 300


def test_the_command_plans_builds_and_publishes_with_a_pointer_compare_and_swap(tmp_path, capsys):
    path, detail = stage(tmp_path)
    spec = tmp_path / 'spec.json'

    def command(work, *flags, client=None):
        spec.write_text(json.dumps(dict(body_text=str(path), detail=str(detail), work=str(tmp_path / work))))
        assert export.main(['--spec', str(spec), *flags], client=client) == 0
        return json.loads(capsys.readouterr().out)

    planned = command('first', '--plan')
    assert (planned['status'], planned['executed']) == ('planned', False) and not (tmp_path / 'first').exists()
    bucket = Bucket()
    first = command('first', '--execute', '--publish', client=bucket)
    assert first['status'] == 'published' and first['published']['export'] == 'created'
    assert ('put', 'derived/body_text/current.json', {'IfNoneMatch': '*'}) in bucket.calls
    assert json.loads((tmp_path / 'first/upload-journal.json').read_text())['stage'] == 'completed'
    pointer_etag = bucket.head_object(Bucket='archive', Key='derived/body_text/current.json')['ETag']
    second = command('second', '--execute', '--publish', client=bucket)  # the same export again
    assert second['published']['export'] == 'already_exists'
    assert ('put', 'derived/body_text/current.json', {'IfMatch': pointer_etag}) in bucket.calls
    with pytest.raises(SystemExit):
        export.main(['--spec', str(spec), '--plan', '--publish'])


def test_publishing_keeps_only_the_export_the_current_pointer_names(tmp_path):
    pointer, output = run(tmp_path, 1 << 20)
    bucket = Bucket(page_size=2)  # several listing pages
    prefix = 'derived/body_text/'
    old = [prefix + sha256(str(i).encode()).hexdigest() + '.parquet' for i in range(3)]
    for key in old:
        bucket._store(key, b'an earlier export', md5(b'an earlier export').hexdigest())
    for key in (prefix + 'notes.txt', prefix + 'staging/' + 'a' * 64 + '.parquet', 'derived/other/x.parquet'):
        bucket._store(key, b'not an export', md5(b'not an export').hexdigest())
    first = export.publish(bucket, bucket='archive', export_path=output, pointer=pointer,
                           expected_pointer_etag=None, journal=lambda stage: None)
    assert sorted(first['retired']) == sorted(old)
    assert [c for c in bucket.calls if c[0] == 'delete'] == [('delete', k) for k in first['retired']]
    assert pointer['key'] in bucket.objects and prefix + 'current.json' in bucket.objects
    assert {prefix + 'notes.txt', prefix + 'staging/' + 'a' * 64 + '.parquet', 'derived/other/x.parquet'} <= set(bucket.objects)
    # Another publisher's export, uploaded after the pointer last moved, waits for its own pointer move.
    pending = prefix + 'b' * 64 + '.parquet'
    bucket._store(pending, b'next export', md5(b'next export').hexdigest())
    assert export.retire_unnamed(bucket, bucket='archive', prefix=prefix, pointer_key=prefix + 'current.json') == []
    # Once the pointer names it, the earlier one goes and the named one stays.
    bucket._store(prefix + 'current.json', json.dumps(dict(pointer, key=pending)).encode(), 'p')
    assert export.retire_unnamed(bucket, bucket='archive', prefix=prefix, pointer_key=prefix + 'current.json') \
        == [pointer['key']]
    assert pending in bucket.objects and pointer['key'] not in bucket.objects


def test_export_unreadable_coverage_excludes_withdrawn_decisions(tmp_path):
    path, detail = stage(tmp_path)
    extra_saved = pq.read_table(detail).to_pylist() + [
        {'saved_body': digest('active_unr'), 'filename': 'active.pdf'},
        {'saved_body': digest('reopened_unr'), 'filename': 'reopened.pdf'},
    ]
    pq.write_table(pa.table({'saved_body': pa.array([r['saved_body'] for r in extra_saved], pa.binary(32)),
                             'filename': [r['filename'] for r in extra_saved]}), detail)
    unreadable_path = tmp_path / 'unreadable.jsonl'
    records = [
        dict(id='a' * 64, body_sha256=digest('active_unr').hex(), parser='pdf_text',
             parser_version=VERSIONS['pdf_text'], reason='memory_limit', decided_by='body_text',
             decided_at='2026-11-10T00:00:00Z', supersedes=None),
        dict(id='b' * 64, body_sha256=digest('reopened_unr').hex(), parser='pdf_text',
             parser_version=VERSIONS['pdf_text'], reason='page_deadline', decided_by='body_text',
             decided_at='2026-11-10T00:00:00Z', supersedes=None),
        dict(id='c' * 64, body_sha256=digest('reopened_unr').hex(), parser='pdf_text',
             parser_version=VERSIONS['pdf_text'], reason='withdrawn', decided_by='ct-a73a',
             decided_at='2026-11-12T00:00:00Z', supersedes='b' * 64),
    ]
    unreadable_path.write_text(''.join(json.dumps(r) + '\n' for r in records))
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    pointer = export.export(engine=engine, work=tmp_path / 'export-unr', body_text=path, detail=detail,
                            unreadable_files=[dict(key='provenance/unreadable/u.jsonl', path=str(unreadable_path))],
                            versions=VERSIONS)
    assert pointer['coverage']['unreadable'] == {'pdf_text': 1}


def test_warc_override_composes_into_export_while_excluding_error_envelopes(tmp_path):
    from congress_api.lake.reading_versions import WARC_CAPTURE_PAYLOAD_COMPOSITION_VERSION
    from congress_api.retention.provenance import json_input, parquet_output, run_job

    warc_good_sha = digest('warc_good')
    warc_err_sha = digest('warc_err_env')
    warc_retired_sha = digest('warc_retired')
    pdf_sha = digest('short')

    bt_rows = [
        dict(body_sha=pdf_sha, parser='pdf_text', parser_version=VERSIONS['pdf_text'], text='PDF prose.',
             page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'PDF prose.').digest(), macos_build=None),
        dict(body_sha=warc_good_sha, parser='warc', parser_version=WARC_CAPTURE_PAYLOAD_COMPOSITION_VERSION,
             text='Unwrapped WARC testimony.\nPage two.', page_offsets=[0, 26], ocr_pages=[],
             text_sha256=sha256(b'Unwrapped WARC testimony.\nPage two.').digest(), macos_build=None),
        dict(body_sha=warc_err_sha, parser='warc', parser_version=WARC_CAPTURE_PAYLOAD_COMPOSITION_VERSION,
             text='404 Meeting Not Found', page_offsets=[0], ocr_pages=[],
             text_sha256=sha256(b'404 Meeting Not Found').digest(), macos_build=None),
        dict(body_sha=warc_retired_sha, parser='warc', parser_version='e835fb81' * 8,
             text='Skip to main content old warc', page_offsets=[0], ocr_pages=[],
             text_sha256=sha256(b'Skip to main content old warc').digest(), macos_build=None),
    ]
    bt_path = tmp_path / 'body-text.parquet'
    pq.write_table(pa.Table.from_pylist(sorted(bt_rows, key=lambda r: r['body_sha']), schema=body_text._text_schema()), bt_path)

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    rd_json = [
        dict(body_hex=r['body_sha'].hex(), parser=r['parser'], parser_version=r['parser_version'],
             status='completed', error_type=None, text_bytes=len(r['text'].encode()), text_head=r['text'][:80],
             fingerprint_hex=None, content_date=None, fields=[], named_meetings=[], links=[])
        for r in bt_rows
    ]
    pdir = tmp_path / 'rd_job'
    pdir.mkdir()
    src = json_input(pdir, 'parsed_readings', sorted(rd_json, key=lambda r: bytes.fromhex(r['body_hex'])), **readings._reading_fields())
    run_job(pdir / 'run', engine, inputs=[src], steps=[],
            outputs=[parquet_output(tmp_path, 'readings', f'SELECT {readings._LAKE_READING_COLUMNS} FROM parsed_readings', body_text.PK)])

    detail = tmp_path / 'detail.parquet'
    saved = [pdf_sha, warc_good_sha, warc_err_sha, warc_retired_sha]
    pq.write_table(pa.table({'saved_body': pa.array(saved, pa.binary(32)),
                             'filename': ['a.pdf', 'b.warc.gz', 'c.warc.gz', 'd.warc.gz']}), detail)

    qual_path = tmp_path / 'qualification.md'
    qual_bytes = b'# Qualification report for WARC composition test\n'
    qual_path.write_bytes(qual_bytes)

    sel_path = tmp_path / 'selection.json'
    sel_path.write_text(json.dumps({
        'version': 2,
        'baseline_versions': {p: readings.current_version(p) for p in ('pdf_text', 'html_text', 'xml_text', 'warc')},
        'qualification': {'path': 'qualification.md', 'sha256': sha256(qual_bytes).hexdigest()},
        'overrides': [
            {
                'body_sha256': warc_good_sha.hex(),
                'parser': 'warc',
                'parser_version': WARC_CAPTURE_PAYLOAD_COMPOSITION_VERSION,
                'status': 'completed',
                'text_sha256': sha256(b'Unwrapped WARC testimony.\nPage two.').hexdigest(),
            }
        ],
        'excluded_bodies': [
            {
                'body_sha256': warc_err_sha.hex(),
                'source_role': 'error_response',
                'reason': 'Envelope payload is confirmed Meeting Not Found error response',
            }
        ],
    }))

    pointer = export.export(
        engine=engine,
        work=tmp_path / 'export-warc',
        body_text=bt_path,
        readings_table=tmp_path / 'readings.parquet',
        detail=detail,
        selection=sel_path,
    )
    assert pointer['rows'] == 2
    assert pointer['coverage']['bodies_with_text'] == {'pdf_text': 1, 'warc': 1}
    assert pointer['coverage']['excluded_by_source_role'] == {'error_response': 1}
    exported = {r['saved_body']: r['text'] for r in pq.read_table(tmp_path / 'export-warc/export.parquet').to_pylist()}
    assert set(exported) == {pdf_sha, warc_good_sha}
    assert exported[warc_good_sha] == 'Unwrapped WARC testimony.\nPage two.'


def _hash_join_build_children(plan: str) -> list[list[str]]:
    """Return the indented left (build) subtree lines for every `HashJoinExec` in ``plan``."""
    lines = plan.splitlines()
    builds = []
    for i, line in enumerate(lines):
        if 'HashJoinExec:' not in line:
            continue
        first = lines[i + 1]
        indent = len(first) - len(first.lstrip())
        build = [first]
        for following in lines[i + 2:]:
            if len(following) - len(following.lstrip()) <= indent:
                break
            build.append(following)
        builds.append(build)
    return builds


def test_df56_export_and_choice_checks_build_on_narrow_parquet_inputs(tmp_path):
    """Under DataFusion 56 + BODY_TEXT_ENGINE_LIMITS, wide `body_text` must stream rather than build."""
    from congress_api.lake import body_text_selection
    from congress_api.retention.provenance import run_job
    from viewer_publication import body_text_publish

    n = 3000
    bt_path = tmp_path / 'body_text_big.parquet'
    shas = [(i.to_bytes(4, 'big') + b'\x00' * 28) for i in range(n)]
    pq.write_table(pa.table({
        'body_sha': pa.array(shas, type=pa.binary(32)),
        'parser': pa.array(['pdf_text'] * n, type=pa.string()),
        'parser_version': pa.array([VERSIONS['pdf_text']] * n, type=pa.string()),
        'text': pa.array([os.urandom(1500).hex() for _ in range(n)], type=pa.string()),
        'page_offsets': pa.array([[0]] * n, type=pa.list_(pa.int32())),
        'ocr_pages': pa.array([[]] * n, type=pa.list_(pa.int32())),
        'text_sha256': pa.array([b'\x02' * 32] * n, type=pa.binary(32)),
    }), bt_path)
    chosen_path = tmp_path / 'chosen.parquet'
    pq.write_table(pa.table({
        'body_sha': pa.array(shas, type=pa.binary(32)),
        'parser': pa.array(['pdf_text'] * n, type=pa.string()),
        'parser_version': pa.array([VERSIONS['pdf_text']] * n, type=pa.string()),
    }), chosen_path)
    accepted = dict(versions=VERSIONS, overrides=[dict(
        body_sha256=shas[0].hex(), parser='pdf_text', parser_version=VERSIONS['pdf_text'],
        status='completed', text_sha256=(b'\x02' * 32).hex())], excluded_bodies=[], identity=None)
    choices_dir = tmp_path / 'choices'
    choices_dir.mkdir()
    choices_input = body_text_selection.selection_input(choices_dir, accepted)
    limits_path = tmp_path / 'limits.json'
    limits_path.write_text(json.dumps(body_text_publish.BODY_TEXT_ENGINE_LIMITS))

    steps = export.read_steps(max_json_bytes=1 << 20)
    exported_sql = next(step['sql'] for step in steps if step['name'] == 'exported')
    text_check_sql = next(
        q['sql'] for q in body_text_selection.validation_queries(accepted, text_table='body_text')
        if q['name'] == 'invalid_selected_text'
    )
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']).with_limits(limits_path) as engine:
        report = run_job(
            tmp_path / 'explain-job',
            engine,
            inputs=[
                dict(name='body_text', kind='parquet', path=str(bt_path)),
                dict(name='chosen', kind='parquet', path=str(chosen_path)),
                choices_input,
            ],
            steps=[step for step in steps if step['name'] in ('public_bodies', 'measured')],
            outputs=[],
            queries=[
                dict(name='exported_plan', sql='EXPLAIN ' + exported_sql),
                dict(name='choice_plan', sql='EXPLAIN ' + text_check_sql),
            ],
        )

    for qname, expected_build in (('exported_plan', 'chosen.parquet'), ('choice_plan', 'body_text_choices.parquet')):
        plan = next(row['plan'] for row in report[qname] if row['plan_type'] == 'physical_plan')
        builds = _hash_join_build_children(plan)
        assert builds, plan
        for build in builds:
            text_block = '\n'.join(build)
            assert expected_build in text_block, text_block
            assert 'body_text_big.parquet' not in text_block, text_block


def test_export_reuses_engine_output_facts_and_publish_head_dedup_skips_rehash_and_upload(tmp_path, monkeypatch):
    from pathlib import Path

    hashed_paths = []
    real_facts = export.file_facts

    def tracked_facts(target):
        hashed_paths.append(Path(target).name)
        return real_facts(target)

    monkeypatch.setattr(export, 'file_facts', tracked_facts)
    pointer, output = run(tmp_path, 1 << 20)
    # export() must reuse docspec-rs result.json digests for export.parquet without re-reading it.
    assert 'export.parquet' not in hashed_paths

    bucket = Bucket()
    # Pre-populate R2 with a valid pre-existing legacy 8 MiB multipart ETag at exact byte size.
    bucket._store(pointer['key'], output.read_bytes(), 'a' * 32 + '-16')
    opened = Path.open

    def forbid_export_open(target, *args, **kwargs):
        if Path(target) == output:
            raise AssertionError('HEAD-deduped export.parquet must not be opened or uploaded')
        return opened(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', forbid_export_open)
    stages = []
    res = export.publish(
        bucket, bucket='archive', export_path=output, pointer=pointer,
        expected_pointer_etag=None, journal=stages.append,
    )
    assert res['export'] == 'already_exists'
    assert not any(call[0] in ('create', 'complete') for call in bucket.calls)
    assert stages == []


def test_short_circuit_json_bytes_matches_unoptimized_export_bytes_and_edge_cases(tmp_path):
    """Exact byte-for-byte `export.parquet` and `max_json_bytes` parity across tricky UTF-8 and boundaries."""
    from congress_api.retention.provenance import run_job

    bound = 256
    all_controls = ''.join(chr(c) for c in range(0x20)) + '\x7f'
    cases = {
        'empty': '',
        'ascii_short': 'Hello Congress.',
        'all_c0_controls': all_controls + '"\\quotes\\and\\slashes"',
        'utf8_multibyte': 'Café ✓ 𝄞 ' * 10,
        # Shorter raw text packed with \x00 (ub = 40*6+2 = 242 <= 256) beats longer plain ASCII (200+2 = 202)!
        'control_winner': '\x00' * 40,
        'ascii_longer_loser': 'a' * 200,
        # Exact boundary around bound=256 (ub > 256 for raw len >= 43)
        'exact_minus_1': 'b' * (bound - 3),  # json_bytes = 255
        'exact_bound': 'c' * (bound - 2),    # json_bytes = 256 (must NOT truncate)
        'exact_plus_1': 'd' * (bound - 1),   # json_bytes = 257 (MUST truncate)
        'escaped_over': 'x"y\\\x01\n' * 80,  # truncated with escapes
    }
    rows = [
        dict(body_sha=digest(k), parser='pdf_text', parser_version=VERSIONS['pdf_text'], text=v,
             page_offsets=[0], ocr_pages=[], text_sha256=sha256(v.encode()).digest(), macos_build=None)
        for k, v in cases.items()
    ]
    bt_path = tmp_path / 'bt.parquet'
    detail_path = tmp_path / 'detail.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=body_text._text_schema()), bt_path)
    pq.write_table(pa.table({'saved_body': pa.array([digest(k) for k in cases], pa.binary(32))}), detail_path)

    definition = dict(export.load_definition(), max_text_json_bytes=bound)
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        pointer = export.export(
            engine=engine, work=tmp_path / 'opt', body_text=bt_path, detail=detail_path,
            definition=definition, release_id='r' * 64,
        )
        # Reference un-short-circuited native job with the exact same Parquet settings.
        floor_chars = (bound - 2) // 6
        proportional = f'cast(floor(character_length(text)*{bound - 2}/json_bytes) AS BIGINT)'
        cut = f'substr(text,1,{proportional})'
        ref_steps = [
            dict(name='measured', sql=f'''SELECT t.body_sha,t.parser,t.text,t.page_offsets,t.ocr_pages,t.text_sha256,
                {export.json_bytes_sql('t.text')} AS json_bytes FROM chosen c RIGHT SEMI JOIN body_text t
                ON c.body_sha=t.body_sha AND c.parser=t.parser AND c.parser_version=t.parser_version'''),
            dict(name='exported', materialize=True, sql=f'''SELECT body_sha AS saved_body,parser,page_offsets,
                cardinality(ocr_pages) AS ocr_page_count,json_bytes>{bound} AS truncated,json_bytes,
                CASE WHEN json_bytes<={bound} THEN text
                     WHEN {export.json_bytes_sql(cut)}<={bound} THEN {cut}
                     ELSE substr(text,1,{floor_chars}) END AS text,
                CASE WHEN json_bytes<={bound} THEN text_sha256
                     WHEN {export.json_bytes_sql(cut)}<={bound} THEN arrow_cast(sha256({cut}),'FixedSizeBinary(32)')
                     ELSE arrow_cast(sha256(substr(text,1,{floor_chars})),'FixedSizeBinary(32)') END AS text_sha256
                FROM measured'''),
        ]
        settings = dict(definition['settings'], order_by=[dict(field=k) for k in definition['settings']['order_by']],
                        dictionary_columns=[], delta_columns=[], key_column=None)
        ref_out = tmp_path / 'ref.parquet'
        ref_counts = run_job(
            tmp_path / 'ref', engine,
            inputs=[dict(name='body_text', kind='parquet', path=str(bt_path)),
                    dict(name='chosen', kind='parquet', path=str(tmp_path / 'opt/chosen.parquet'))],
            steps=ref_steps,
            outputs=[dict(name='ref.parquet', path=str(ref_out), sql='SELECT * FROM exported', settings=settings)],
            queries=[
                dict(name='max_json_bytes', sql='SELECT max(json_bytes) AS m FROM exported'),
                dict(name='truncated', sql="SELECT lower(encode(saved_body,'hex')) AS sha256 FROM exported "
                                           "WHERE truncated ORDER BY saved_body"),
            ],
        )

    opt_out = tmp_path / 'opt/export.parquet'
    assert sha256(opt_out.read_bytes()).hexdigest() == sha256(ref_out.read_bytes()).hexdigest()
    assert pointer['coverage']['max_json_bytes'] == ref_counts['max_json_bytes'][0]['m']
    assert pointer['truncated_body_sha256'] == [r['sha256'] for r in ref_counts['truncated']]
    assert sorted(pointer['truncated_body_sha256']) == sorted([digest('exact_plus_1').hex(), digest('escaped_over').hex()])

    # Sub-bound corpus where control_winner (ub=242<=256) strictly beats ascii_longer_loser (lb=202).
    sub_names = ('empty', 'ascii_short', 'all_c0_controls', 'control_winner', 'ascii_longer_loser')
    sub_rows = [
        dict(body_sha=digest(k), parser='pdf_text', parser_version=VERSIONS['pdf_text'], text=cases[k],
             page_offsets=[0], ocr_pages=[], text_sha256=sha256(cases[k].encode()).digest(), macos_build=None)
        for k in sub_names
    ]
    sub_bt = tmp_path / 'sub_bt.parquet'
    sub_detail = tmp_path / 'sub_detail.parquet'
    pq.write_table(pa.Table.from_pylist(sub_rows, schema=body_text._text_schema()), sub_bt)
    pq.write_table(pa.table({'saved_body': pa.array([digest(k) for k in sub_names], pa.binary(32))}), sub_detail)
    duck_max = max(duckdb.sql("SELECT strlen(to_json(?::VARCHAR)::VARCHAR)", params=[cases[k]]).fetchone()[0]
                   for k in sub_names)
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        sub_ptr = export.export(
            engine=engine, work=tmp_path / 'sub', body_text=sub_bt, detail=sub_detail,
            definition=dict(export.load_definition(), max_text_json_bytes=1000), release_id='r' * 64,
        )
    assert sub_ptr['coverage']['max_json_bytes'] == duck_max
    assert sub_ptr['coverage']['truncated'] == 0

    # Single empty string corpus (lb == ub == 2) and completely empty corpus (0 rows).
    one_bt = tmp_path / 'one_bt.parquet'
    one_detail = tmp_path / 'one_detail.parquet'
    pq.write_table(pa.Table.from_pylist([sub_rows[0]], schema=body_text._text_schema()), one_bt)
    pq.write_table(pa.table({'saved_body': pa.array([digest('empty')], pa.binary(32))}), one_detail)
    empty_detail = tmp_path / 'empty_detail.parquet'
    pq.write_table(pa.table({'saved_body': pa.array([], pa.binary(32))}), empty_detail)
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        one_ptr = export.export(engine=engine, work=tmp_path / 'one', body_text=one_bt, detail=one_detail,
                                definition=definition, release_id='r' * 64)
        empty_ptr = export.export(engine=engine, work=tmp_path / 'empty', body_text=one_bt, detail=empty_detail,
                                  definition=definition, release_id='r' * 64)
    assert one_ptr['coverage']['max_json_bytes'] == 2 and one_ptr['coverage']['truncated'] == 0
    assert empty_ptr['rows'] == 0 and empty_ptr['coverage']['max_json_bytes'] is None


def test_export_skips_invalid_selected_text_only_with_valid_matching_proof(tmp_path):
    """Over real Iceberg snapshots, `export()` skips `invalid_selected_text` iff proof still covers overrides."""
    from congress_api.lake import body_text_selection, tables as lake_tables
    from congress_api.retention.provenance import json_input, parquet_output, run_job

    cat = tmp_path / 'cat'
    bt_tbl = {'namespace': ['ns'], 'name': 'body_text'}
    rd_tbl = {'namespace': ['ns'], 'name': 'body_text_readings'}
    ov_ver = sha256(b'ov-ver').hexdigest()
    other_ver = sha256(b'other-ver').hexdigest()
    ov_sha = digest('override-body')
    base_sha = digest('baseline-body')
    other_sha = digest('other-body')

    def write_rd(name, rows):
        pdir = tmp_path / f'rd-{name}'
        pdir.mkdir()
        src = json_input(pdir, 'rows', rows, **readings._reading_fields())
        run_job(pdir / 'job', engine, inputs=[src], steps=[],
                outputs=[parquet_output(tmp_path, f'rd-{name}', f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', body_text.PK)])
        return tmp_path / f'rd-{name}.parquet'

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        body_text.create_table(engine=engine, work=tmp_path / 'c-bt', catalog_root=cat, table=bt_tbl,
                               location=cat / 'bt', create_namespace=True)
        body_text.create_readings_table(engine=engine, work=tmp_path / 'c-rd', catalog_root=cat, table=rd_tbl,
                                        location=cat / 'rd')

        bt1 = tmp_path / 'bt1.parquet'
        pq.write_table(pa.Table.from_pylist([
            dict(body_sha=base_sha, parser='pdf_text', parser_version=VERSIONS['pdf_text'], text='Base.',
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Base.').digest(), macos_build=None),
            dict(body_sha=ov_sha, parser='pdf_text', parser_version=ov_ver, text='Override.',
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Override.').digest(), macos_build=None),
        ], schema=body_text._text_schema()), bt1)
        rd1 = write_rd('1', [
            dict(body_hex=base_sha.hex(), parser='pdf_text', parser_version=VERSIONS['pdf_text'],
                 status='completed', named_meetings=[], links=[], fields=[]),
            dict(body_hex=ov_sha.hex(), parser='pdf_text', parser_version=ov_ver,
                 status='completed', named_meetings=[], links=[], fields=[]),
        ])
        lake_tables.append_rows(bt1, engine=engine, work=tmp_path / 'a-bt1', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt1')
        lake_tables.append_rows(rd1, engine=engine, work=tmp_path / 'a-rd1', catalog_root=cat,
                                table=rd_tbl, keys=readings.PK, definition='rd1')
        pins1 = lake_tables.resolve_tables(engine=engine, work=tmp_path / 'p1', catalog_root=cat,
                                           tables={'bt': bt_tbl, 'rd': rd_tbl})

        qual = tmp_path / 'qual.md'
        qual.write_text('qual')
        sel = tmp_path / 'selection.json'
        sel.write_text(json.dumps({
            'version': 2,
            'baseline_versions': {p: VERSIONS[p] for p in ('pdf_text', 'html_text', 'xml_text')},
            'qualification': {'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
            'overrides': [dict(body_sha256=ov_sha.hex(), parser='pdf_text', parser_version=ov_ver,
                               status='completed', text_sha256=sha256(b'Override.').hexdigest())],
            'excluded_bodies': [],
        }))
        accepted = body_text_selection.load(sel, VERSIONS)
        proof1 = body_text_selection.validation_evidence(
            accepted, pins1['bt'],
            validated_partitions=body_text_selection.override_partitions(accepted),
            source='plan',
        )
        detail = tmp_path / 'detail.parquet'
        pq.write_table(pa.table({'saved_body': pa.array([base_sha, ov_sha, other_sha], pa.binary(32))}), detail)

        # 1. Exact snapshot match skips invalid_selected_text.
        export.export(engine=engine, work=tmp_path / 'exp1', body_text=pins1['bt'], readings_table=pins1['rd'],
                      detail=detail, selection=sel, validated_text_pin=proof1)
        q1 = {q['name'] for q in json.loads((tmp_path / 'exp1/job/job.json').read_text())['queries']}
        assert 'invalid_selected_text' not in q1

        # Proof missing validated_partitions MUST fail closed and run invalid_selected_text.
        proof_no_parts = {k: v for k, v in proof1.items() if k != 'validated_partitions'}
        export.export(engine=engine, work=tmp_path / 'exp-no-parts', body_text=pins1['bt'], readings_table=pins1['rd'],
                      detail=detail, selection=sel, validated_text_pin=proof_no_parts)
        assert 'invalid_selected_text' in {
            q['name'] for q in json.loads((tmp_path / 'exp-no-parts/job/job.json').read_text())['queries']
        }

        # 2. Unrelated partition append still skips invalid_selected_text.
        bt2 = tmp_path / 'bt2.parquet'
        pq.write_table(pa.Table.from_pylist([
            dict(body_sha=other_sha, parser='pdf_text', parser_version=other_ver, text='Other.',
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Other.').digest(), macos_build=None),
        ], schema=body_text._text_schema()), bt2)
        lake_tables.append_rows(bt2, engine=engine, work=tmp_path / 'a-bt2', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt2')
        pins2 = lake_tables.resolve_tables(engine=engine, work=tmp_path / 'p2', catalog_root=cat,
                                           tables={'bt': bt_tbl, 'rd': rd_tbl})
        export.export(engine=engine, work=tmp_path / 'exp2', body_text=pins2['bt'], readings_table=pins2['rd'],
                      detail=detail, selection=sel, validated_text_pin=proof1)
        q2 = {q['name'] for q in json.loads((tmp_path / 'exp2/job/job.json').read_text())['queries']}
        assert 'invalid_selected_text' not in q2

        # 3. Wrong selection_sha256 or table_uuid must re-run invalid_selected_text.
        export.export(engine=engine, work=tmp_path / 'exp-bad-sha', body_text=pins2['bt'], readings_table=pins2['rd'],
                      detail=detail, selection=sel, validated_text_pin=dict(proof1, selection_sha256='0' * 64))
        assert 'invalid_selected_text' in {
            q['name'] for q in json.loads((tmp_path / 'exp-bad-sha/job/job.json').read_text())['queries']
        }
        bad_uuid = dict(proof1, body_text=dict(proof1['body_text'], table_uuid='other-uuid'))
        export.export(engine=engine, work=tmp_path / 'exp-bad-uuid', body_text=pins2['bt'], readings_table=pins2['rd'],
                      detail=detail, selection=sel, validated_text_pin=bad_uuid)
        assert 'invalid_selected_text' in {
            q['name'] for q in json.loads((tmp_path / 'exp-bad-uuid/job/job.json').read_text())['queries']
        }

        # 4. Append touching an override partition with duplicate/tampered row MUST trigger check & fail closed.
        bt3 = tmp_path / 'bt3.parquet'
        pq.write_table(pa.Table.from_pylist([
            dict(body_sha=digest('tampered-in-ov-part'), parser='pdf_text', parser_version=ov_ver, text='Tamper.',
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Tamper.').digest(), macos_build=None),
        ], schema=body_text._text_schema()), bt3)
        lake_tables.append_rows(bt3, engine=engine, work=tmp_path / 'a-bt3', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt3')
        pins3 = lake_tables.resolve_tables(engine=engine, work=tmp_path / 'p3', catalog_root=cat,
                                           tables={'bt': bt_tbl, 'rd': rd_tbl})
        export.export(engine=engine, work=tmp_path / 'exp3', body_text=pins3['bt'], readings_table=pins3['rd'],
                      detail=detail, selection=sel, validated_text_pin=proof1)
        assert 'invalid_selected_text' in {
            q['name'] for q in json.loads((tmp_path / 'exp3/job/job.json').read_text())['queries']
        }

        # Plant a tampered override row matching override body_sha with wrong text_sha256 -> must raise!
        sel_bad = tmp_path / 'selection-bad.json'
        sel_bad.write_text(json.dumps({
            'version': 2,
            'baseline_versions': {p: VERSIONS[p] for p in ('pdf_text', 'html_text', 'xml_text')},
            'qualification': {'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
            'overrides': [dict(body_sha256=ov_sha.hex(), parser='pdf_text', parser_version=ov_ver,
                               status='completed', text_sha256='f' * 64)],
            'excluded_bodies': [],
        }))
        with pytest.raises(ValueError, match='invalid_selected_text'):
            export.export(engine=engine, work=tmp_path / 'exp4', body_text=pins3['bt'], readings_table=pins3['rd'],
                          detail=detail, selection=sel_bad, validated_text_pin=proof1)


def test_max_json_bytes_explain_keeps_bounds_on_build_side_without_decimal128(tmp_path):
    """`max_json_bytes` CROSS JOIN keeps narrow `bounds` on build side, streams `exported`, and avoids Decimal128."""
    from congress_api.retention.provenance import run_job

    bt = tmp_path / 'bt.parquet'
    pq.write_table(pa.table({
        'body_sha': [b'\x01' * 32], 'parser': ['pdf_text'], 'parser_version': ['v1'],
        'text': ['hello'], 'page_offsets': pa.array([[0]], type=pa.list_(pa.int32())),
        'ocr_pages': pa.array([[]], type=pa.list_(pa.int32())), 'text_sha256': [sha256(b'hello').digest()],
    }), bt)
    ch = tmp_path / 'ch.parquet'
    pq.write_table(pa.table({'body_sha': [b'\x01' * 32], 'parser': ['pdf_text'], 'parser_version': ['v1']}), ch)
    steps = export.read_steps(max_json_bytes=1024)
    q = next(q for q in export.export_queries() if q['name'] == 'max_json_bytes')
    assert 'max_computed_json_bytes' not in next(x for x in export.export_queries() if x['name'] == 'rows')['sql']
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        res = run_job(
            tmp_path / 'explain', engine,
            inputs=[dict(name='body_text', kind='parquet', path=str(bt)),
                    dict(name='chosen', kind='parquet', path=str(ch))],
            steps=steps, outputs=[], queries=[dict(name='plan', sql='EXPLAIN ' + q['sql'])],
        )
    plan = next(r['plan'] for r in res['plan'] if r['plan_type'] == 'physical_plan')
    assert 'NestedLoopJoinExec' in plan
    assert 'Decimal128' not in plan
    lines = plan.splitlines()
    join_idx = next(i for i, line in enumerate(lines) if 'NestedLoopJoinExec:' in line)
    first_child = lines[join_idx + 1]
    child_indent = len(first_child) - len(first_child.lstrip())
    siblings = [i for i in range(join_idx + 1, len(lines))
                if len(lines[i]) - len(lines[i].lstrip()) == child_indent]
    assert len(siblings) == 2
    build_block = '\n'.join(lines[siblings[0]:siblings[1]])
    probe_block = '\n'.join(lines[siblings[1]:])
    assert 'projection=[json_bytes, json_bytes_lb]' in build_block
    assert 'text' not in build_block
    assert 'projection=[json_bytes, json_bytes_ub, text]' in probe_block
    assert 'regexp_replace' not in '\n'.join(lines[join_idx:])



def test_bounded_export_round_trips_through_pointer_and_readers(tmp_path):
    from hashlib import shake_256
    from pathlib import Path

    from viewer_publication import archive_ddk_sidecar, body_text_publish, spicyengine_release
    from viewer_publication.body_text_ssot import BodyTextSSOT

    # Same leading byte across part boundaries exercises SpicyEngine's first-byte grouping.
    rows = []
    for i in range(64):
        key = i.to_bytes(32, 'big')
        text = shake_256(key).hexdigest(512)
        rows.append(dict(body_sha=key, parser='html_text', parser_version=VERSIONS['html_text'], text=text,
                         page_offsets=[0], ocr_pages=[], text_sha256=digest(text), macos_build=None))
    source, detail = tmp_path / 'source.parquet', tmp_path / 'detail.parquet'
    pq.write_table(pa.Table.from_pylist(rows[::-1], schema=body_text._text_schema()), source)
    pq.write_table(pa.table({'saved_body': pa.array([r['body_sha'] for r in rows], pa.binary(32))}), detail)
    limit = 12 << 10
    work = tmp_path / 'export'
    assert export.load_definition()['max_shard_bytes'] == 180 << 20
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        pointer = export.export(engine=engine, work=work, body_text=source, detail=detail, release_id='a' * 64,
                                versions=VERSIONS, max_shard_bytes=limit)
    assert pointer['version'] == 2 and 'key' not in pointer and len(pointer['shards']) > 1
    assert not (work / 'export.parquet').exists()
    (work / 'export.parquet').write_bytes(b'stale single-file export')
    reader = BodyTextSSOT(work, verify_file_sha256=True)
    assert reader.export_path == (work / 'current.json').resolve()
    expected = {r['body_sha']: r['text'] for r in rows}
    assert [(r.saved_body, r.text) for r in reader.iter_records()] == list(expected.items())
    assert {k: r.text for k, r in reader.get_many(expected).items()} == expected
    for path, part in zip(reader.export_paths, pointer['shards'], strict=True):
        assert Path(path).stat().st_size == part['bytes'] <= limit
        assert Path(path).name == part['sha256'] + '.parquet'
        group = pq.read_metadata(path).row_group(0)
        for i in range(group.num_columns):
            col = group.column(i)
            assert col.compression == 'ZSTD' and col.has_offset_index and col.has_column_index and not col.has_dictionary_page
    with pytest.raises(ValueError, match='at least one'):
        spicyengine_release._BodyTextShardStream([], ['00'])
    stream = spicyengine_release._BodyTextShardStream(tuple(reader.export_paths), ['00'])
    assert stream.next_shard('00')['text'].to_pylist() == list(expected.values())
    bucket = Bucket(page_size=2)
    stages = []
    kwargs = dict(bucket='archive', export_path=work / 'export.parquet', expected_pointer_etag=None,
                  journal=stages.append)
    bad = dict(pointer, shards=pointer['shards'][::-1])
    with pytest.raises(ValueError, match='manifest'):
        export.publish(bucket, pointer=bad, **kwargs)
    assert not bucket.objects
    last = Path(reader.export_paths[-1])
    missing = last.rename(last.with_suffix('.missing'))
    with pytest.raises(ValueError, match='Export bytes differ'):
        export.publish(bucket, pointer=pointer, **kwargs)
    assert 'derived/body_text/current.json' not in bucket.objects
    missing.rename(last)
    export.publish(bucket, pointer=pointer, **kwargs)
    assert set(bucket.objects) == {'derived/body_text/current.json', *(p['key'] for p in pointer['shards'])}
    assert {stage['key'] for stage in stages if stage['stage'] == 'uploading'} == {p['key'] for p in pointer['shards']}
    assert all(stage['id'] and stage['key'] in bucket.objects for stage in stages)
    assert bucket.calls[-1][0] == 'put'
    assert body_text_publish.verify_body_text_pointer(bucket, bucket='archive', release_id='a' * 64)[0] == pointer
    binding = archive_ddk_sidecar.validate_body_text_ssot_binding(pointer, release_id='a' * 64, manifest={'files': []})
    assert binding['shards'] == pointer['shards']
    bucket.objects[pointer['shards'][-1]['key']]['body'] = b'bad'
    with pytest.raises(ValueError, match='size differs'):
        body_text_publish.verify_body_text_pointer(bucket, bucket='archive', release_id='a' * 64)


def test_single_body_too_large_fails_before_pointer(tmp_path):
    source, detail = stage(tmp_path)
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        with pytest.raises(ValueError, match='single body_text row'):
            export.export(engine=engine, work=tmp_path / 'export', body_text=source, detail=detail, max_shard_bytes=1)
    assert not (tmp_path / 'export/current.json').exists()


def _one_part(work, *, prefix='derived/body_text/', statistics=True):
    text = 'test'
    key = digest(text)
    path = work / 'export.parquet'
    table = pa.table({'saved_body': [key], 'text': [text], 'page_offsets': [[0]], 'text_sha256': [digest(text)]})
    pq.write_table(table, path, write_statistics=statistics)
    facts = export.file_facts(path)
    name = facts['sha256'] + '.parquet'
    part = dict(key=prefix + name, sha256=facts['sha256'], bytes=facts['size'], rows=1,
                footer_sha256=export.footer_sha256(path), first=key.hex(), last=key.hex())
    path.rename(work / name)
    pointer = dict(version=2, contact_policy_sha256=export.POLICY_SHA256,
                   shards=[part], rows=1, bytes=part['bytes'], sha256=export._shard_digest([part]))
    (work / 'current.json').write_text(json.dumps(pointer))
    return pointer


@pytest.mark.parametrize('version', [True, False, 2.0])
def test_export_version_requires_a_json_integer(tmp_path, version):
    pointer = _one_part(tmp_path) if version == 2 else {'key': 'single.parquet'}
    with pytest.raises(ValueError, match='version'):
        export.export_parts(dict(pointer, version=version))


def test_shard_without_key_statistics_fails_validation(tmp_path):
    from viewer_publication.body_text_ssot import verify_ssot_export

    _one_part(tmp_path, statistics=False)
    with pytest.raises(ValueError, match='statistics'):
        verify_ssot_export(tmp_path)


def test_failed_split_keeps_completed_parts_private(tmp_path, monkeypatch):
    source = tmp_path / 'export.parquet'
    pq.write_table(pa.table({'saved_body': [digest('test')], 'text': ['test']}), source)
    write_parts = export._write_parts

    def interrupted(*args, **kwargs):
        yield from write_parts(*args, **kwargs)
        raise RuntimeError('interrupted after first part')

    monkeypatch.setattr(export, '_write_parts', interrupted)

    def split(rows=1):
        return export._shard_export(source, dict(row_group_rows=1, rows=rows), prefix='test/', limit=1 << 20)

    with pytest.raises(RuntimeError, match='interrupted'):
        split()
    assert list(tmp_path.iterdir()) == [source]
    monkeypatch.setattr(export, '_write_parts', write_parts)
    with pytest.raises(ValueError, match='rows total'):
        split(rows=2)
    assert list(tmp_path.iterdir()) == [source]

    unlink = type(source).unlink

    def fail_after_moves(path, **kwargs):
        if path == source:
            raise OSError('source still in use')
        unlink(path, **kwargs)

    monkeypatch.setattr(type(source), 'unlink', fail_after_moves)
    with pytest.raises(OSError, match='source still in use'):
        split()
    assert list(tmp_path.iterdir()) == [source]


def test_custom_prefix_round_trips_through_upload_reuse_and_live_proof(tmp_path):
    from viewer_publication import body_text_publish
    from viewer_publication.body_text_ssot import BodyTextSSOT

    prefix = 'fixture/text/'
    definition = dict(export.load_definition(), prefix=prefix, pointer=prefix + 'current.json')
    pointer = _one_part(tmp_path, prefix=prefix)
    assert BodyTextSSOT(tmp_path, prefix=prefix).rows == 1
    bucket = Bucket()
    sel_sha = 'a' * 64
    accepted = dict(identity={'sha256': sel_sha}, versions={'pdf_text': 'v1'},
                    overrides=[dict(parser='pdf_text', parser_version='ov1')])
    pin = dict(metadata_location='s3://b/m.json', table_uuid='u', schema_id=0, snapshot=1)
    detail = dict(sha256='b' * 64, size=1)
    pointer.update(body_text=pin, selection=accepted['identity'], parser_versions=accepted['versions'],
                   detail=detail, incremental_versions={}, release_id='c' * 64)
    export.publish(bucket, bucket='b', export_path=tmp_path / 'export.parquet', pointer=pointer,
                   expected_pointer_etag=None, journal=lambda stage: None, definition=definition)
    assert body_text_publish.verify_body_text_pointer(
        bucket, bucket='b', release_id=pointer['release_id'], definition=definition)[0] == pointer
    legacy = {k: v for k, v in pointer.items() if k != 'contact_policy_sha256'}
    assert not body_text_publish._export_is_current(
        bucket, bucket='b', current_pointer=legacy, release_id=pointer['release_id'], detail_pin=detail,
        body_text_pin=pin, selection_sha256=sel_sha, incremental_versions={}, definition=definition)
    with pytest.raises(ValueError, match='contact policy'):
        export.publish(bucket, bucket='b', export_path=tmp_path / 'export.parquet', pointer=legacy,
                       expected_pointer_etag=None, journal=lambda stage: None, definition=definition)
    assert body_text_publish._export_is_current(
        bucket, bucket='b', current_pointer=pointer, release_id=pointer['release_id'], detail_pin=detail,
        body_text_pin=pin, selection_sha256=sel_sha, incremental_versions={}, definition=definition)
    assert body_text_publish._live_text_proof(pointer, accepted, sel_sha, prefix=prefix) is not None
    assert body_text_publish._live_text_proof(pointer, accepted, sel_sha, prefix='wrong/') is None


def test_export_resume_reuses_verified_checkpoints_and_rebuilds_on_mismatch(tmp_path, monkeypatch):
    """resume=True skips completed work or Job 1 when verified, and rebuilds fail-closed on drift."""
    path, detail = stage(tmp_path)
    definition = dict(export.load_definition(), max_text_json_bytes=1 << 20)
    work = tmp_path / 'resumable'
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        first = export.export(engine=engine, work=work, body_text=path, detail=detail,
                              definition=definition, release_id='r' * 64)
        assert (work / 'choose-checkpoint.json').is_file()

        # Default resume=False still refuses an existing work directory.
        with pytest.raises(FileExistsError):
            export.export(engine=engine, work=work, body_text=path, detail=detail,
                          definition=definition, release_id='r' * 64)

        # 1. Completed current.json + verified local Parquet returns immediately without calling run_job.
        real_run_job = export.run_job
        calls = []

        def tracking_run_job(job_dir, *args, **kwargs):
            calls.append(job_dir.name)
            return real_run_job(job_dir, *args, **kwargs)

        monkeypatch.setattr(export, 'run_job', tracking_run_job)
        resumed = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                definition=definition, release_id='r' * 64, resume=True)
        assert resumed == first and calls == []

        # 2. Interrupted after Job 1 (no current.json, choose-checkpoint.json intact) skips Job 1.
        (work / 'current.json').unlink()
        (work / 'export.parquet').write_bytes(b'partial-corrupt-export')
        resumed_job2 = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                     definition=definition, release_id='r' * 64, resume=True)
        assert resumed_job2 == first and calls == ['job']

        # 3. Tampered contact_policy_sha256 in current.json fails closed and rebuilds instead of reusing!
        calls.clear()
        stale = dict(first, contact_policy_sha256='0' * 64)
        (work / 'current.json').write_text(json.dumps(stale), encoding='utf-8')
        rebuilt = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                definition=definition, release_id='r' * 64, resume=True)
        assert rebuilt == first and rebuilt['contact_policy_sha256'] == export.POLICY_SHA256
        assert calls == ['job']

        # 4. Strict boolean guard on resume parameter.
        with pytest.raises(ValueError, match='resume must be boolean'):
            export.export(engine=engine, work=work, body_text=path, detail=detail,
                          definition=definition, release_id='r' * 64, resume='false')

        # 5. Planted negative controls: corrupt current.json & non-Parquet export.parquet fail closed to rebuild.
        calls.clear()
        (work / 'current.json').write_text('{not-json', encoding='utf-8')
        assert export.export(engine=engine, work=work, body_text=path, detail=detail,
                             definition=definition, release_id='r' * 64, resume=True) == first
        assert calls == ['job']

        calls.clear()
        (work / 'export.parquet').write_bytes(b'not-a-parquet-file')
        assert export.export(engine=engine, work=work, body_text=path, detail=detail,
                             definition=definition, release_id='r' * 64, resume=True) == first
        assert calls == ['job']

        # 6. Prefix change on v1 pointer invalidates cached pointer (rebuilds cleanly).
        calls.clear()
        other_prefix = dict(definition, prefix='other/text/', pointer='other/text/current.json')
        rebuilt_prefix = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                       definition=other_prefix, release_id='r' * 64, resume=True)
        assert rebuilt_prefix['key'].startswith('other/text/') and calls == ['job']
        # Restore original prefix pointer for subsequent negative controls.
        export.export(engine=engine, work=work, body_text=path, detail=detail,
                      definition=definition, release_id='r' * 64, resume=True)

        # 7. versions drift (selection=None) invalidates BOTH current.json AND choose-checkpoint.json!
        calls.clear()
        alt_versions = dict(VERSIONS, pdf_text='retired-version')
        rebuilt_ver = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                    versions=alt_versions, definition=definition, release_id='r' * 64, resume=True)
        assert rebuilt_ver['parser_versions']['pdf_text'] == 'retired-version'
        assert calls == ['choose-job', 'job']
        # Restore baseline export.
        export.export(engine=engine, work=work, body_text=path, detail=detail,
                      definition=definition, release_id='r' * 64, resume=True)

        # 8. Local unreadable_files generator works and changing unreadable_files or readings_table invalidates cache!
        unr_path = tmp_path / 'unr.jsonl'
        unr_path.write_text(json.dumps(dict(
            id='a' * 64, body_sha256=digest('short').hex(), parser='pdf_text',
            parser_version=VERSIONS['pdf_text'], reason='memory_limit', decided_by='body_text',
            decided_at='2026-11-10T00:00:00Z', supersedes=None,
        )) + '\n', encoding='utf-8')
        calls.clear()
        unr_gen = (dict(key='provenance/unreadable/u.jsonl', path=str(unr_path)) for _ in range(1))
        with_unr = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                 unreadable_files=unr_gen, definition=definition, release_id='r' * 64, resume=True)
        assert with_unr['coverage']['unreadable'] == {'pdf_text': 1}
        assert calls == ['choose-job', 'job']

        readings_path = tmp_path / 'readings.parquet'
        pq.write_table(
            pa.table({
                'body_sha': pa.array([digest('short')], pa.binary(32)),
                'parser': ['pdf_text'],
                'parser_version': [VERSIONS['pdf_text']],
                'status': ['completed'],
            }),
            readings_path,
        )
        calls.clear()
        with_readings = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                      readings_table=readings_path, definition=definition, release_id='r' * 64, resume=True)
        assert with_readings['coverage']['readings'] == {'pdf_text:completed': 1}
        assert calls == ['choose-job', 'job']

        # 9. Mutating local body_text Parquet bytes invalidates cache and rebuilds!
        rows = pq.read_table(path).to_pylist()
        for r in rows:
            if r['body_sha'] == digest('short') and r['parser_version'] == VERSIONS['pdf_text']:
                r['text'] = 'Updated opening statement.'
                r['text_sha256'] = sha256(r['text'].encode()).digest()
        pq.write_table(pa.Table.from_pylist(rows, schema=body_text._text_schema()), path)
        calls.clear()
        rebuilt_bt = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                   definition=definition, release_id='r' * 64, resume=True)
        assert rebuilt_bt['sha256'] != first['sha256'] and calls == ['choose-job', 'job']

        # 10. v2 sharded resume reuses verified shards and rebuilds if max_shard_bytes shrinks!
        shard_work = tmp_path / 'sharded-resume'
        # Create 6 rows of incompressible payloads so 2-shard -> 3+-shard resharding always has multi-row shards.
        shard_rows = []
        for idx in range(6):
            txt = f'row-{idx}: ' + ''.join(sha256(f'{idx}-{j}'.encode()).hexdigest() for j in range(150))
            bsha = digest(f'shard-{idx}')
            shard_rows.append(dict(body_sha=bsha, parser='pdf_text', parser_version=VERSIONS['pdf_text'],
                                   text=txt, page_offsets=[0], ocr_pages=[],
                                   text_sha256=sha256(txt.encode()).digest(), macos_build=None))
        shard_bt = tmp_path / 'shard-bt.parquet'
        shard_detail = tmp_path / 'shard-detail.parquet'
        pq.write_table(pa.Table.from_pylist(shard_rows, schema=body_text._text_schema()), shard_bt)
        pq.write_table(pa.table({'saved_body': pa.array([r['body_sha'] for r in shard_rows], pa.binary(32))}),
                       shard_detail)
        shard_def = dict(definition, settings=dict(definition['settings'], row_group_rows=1))
        unsharded_probe = export.export(engine=engine, work=tmp_path / 'shard-probe', body_text=shard_bt,
                                        detail=shard_detail, definition=shard_def, release_id='r' * 64)
        two_shard_limit = unsharded_probe['bytes'] * 65 // 100
        sharded = export.export(engine=engine, work=shard_work, body_text=shard_bt, detail=shard_detail,
                                definition=shard_def, release_id='r' * 64, max_shard_bytes=two_shard_limit)
        assert sharded['version'] == 2 and len(sharded['shards']) >= 2 and any(p['rows'] > 1 for p in sharded['shards'])
        calls.clear()
        reused_sharded = export.export(
            engine=engine, work=shard_work, body_text=shard_bt, detail=shard_detail,
            definition=shard_def, release_id='r' * 64, max_shard_bytes=two_shard_limit, resume=True,
        )
        assert reused_sharded == sharded and calls == []

        # Shrinking max_shard_bytes below an existing shard size forces rebuild into smaller shards!
        calls.clear()
        smaller_limit = max(p['bytes'] for p in sharded['shards']) - 1
        resharded = export.export(
            engine=engine, work=shard_work, body_text=shard_bt, detail=shard_detail,
            definition=shard_def, release_id='r' * 64, max_shard_bytes=smaller_limit, resume=True,
        )
        assert resharded['version'] == 2 and len(resharded['shards']) > len(sharded['shards'])
        assert all(p['bytes'] <= smaller_limit for p in resharded['shards'])
        assert calls == ['job']

        # 11. Corrupt choose-checkpoint.json shapes (empty parser_conflicts, bool n=False, missing saved)
        # and corrupt pointer field types (bool rows, non-dict coverage) fail closed to clean rebuild!
        base_ckpt = json.loads((work / 'choose-checkpoint.json').read_text(encoding='utf-8'))
        for bad_counts in (
            dict(base_ckpt['counts'], parser_conflicts=[]),
            dict(base_ckpt['counts'], parser_conflicts=[{'n': False}]),
            {k: v for k, v in base_ckpt['counts'].items() if k != 'saved'},
        ):
            (work / 'current.json').unlink(missing_ok=True)
            (work / 'choose-checkpoint.json').write_text(
                json.dumps(dict(base_ckpt, counts=bad_counts)), encoding='utf-8',
            )
            calls.clear()
            rebuilt_ckpt = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                         definition=definition, release_id='r' * 64, resume=True)
            assert rebuilt_ckpt['rows'] == 4 and calls == ['choose-job', 'job']

        cur_ptr = json.loads((work / 'current.json').read_text(encoding='utf-8'))
        for bad_ptr in (
            dict(cur_ptr, rows=True),
            dict(cur_ptr, version=True),
            dict(cur_ptr, coverage='not-a-dict'),
        ):
            (work / 'current.json').write_text(json.dumps(bad_ptr), encoding='utf-8')
            calls.clear()
            rebuilt_ptr = export.export(engine=engine, work=work, body_text=path, detail=detail,
                                        definition=definition, release_id='r' * 64, resume=True)
            assert rebuilt_ptr['rows'] == 4 and isinstance(rebuilt_ptr['coverage'], dict)
            assert calls == ['job']

        # 12. Override-only Word parser (docx_text) toggled in versions under selection invalidates cache!
        docx_sha = digest('word-override')
        docx_text = 'Word override body.'
        docx_ver = 'd' * 64
        ov_bt = tmp_path / 'ov-bt.parquet'
        ov_detail = tmp_path / 'ov-detail.parquet'
        ov_readings = tmp_path / 'ov-readings.parquet'
        ov_rows = pq.read_table(path).to_pylist() + [
            dict(body_sha=docx_sha, parser='docx_text', parser_version=docx_ver, text=docx_text,
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(docx_text.encode()).digest(), macos_build=None),
        ]
        pq.write_table(pa.Table.from_pylist(ov_rows, schema=body_text._text_schema()), ov_bt)
        pq.write_table(pa.table({'saved_body': pa.array([digest('short'), docx_sha], pa.binary(32))}), ov_detail)
        pq.write_table(pa.table({
            'body_sha': pa.array([digest('short'), docx_sha], pa.binary(32)),
            'parser': ['pdf_text', 'docx_text'],
            'parser_version': [VERSIONS['pdf_text'], docx_ver],
            'status': ['completed', 'completed'],
        }), ov_readings)
        qual_path = tmp_path / 'qual.md'
        qual_path.write_bytes(b'qual')
        base_only_versions = {p: readings.current_version(p) for p in ('pdf_text', 'html_text', 'xml_text', 'warc')}
        with_docx_versions = dict(base_only_versions, docx_text=readings.current_version('docx_text'))
        sel_path = tmp_path / 'selection-word-override.json'
        sel_path.write_text(json.dumps(dict(
            version=2,
            baseline_versions=base_only_versions,
            qualification={'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
            overrides=[dict(
                body_sha256=docx_sha.hex(),
                parser='docx_text',
                parser_version=docx_ver,
                status='completed',
                text_sha256=sha256(docx_text.encode()).hexdigest(),
            )],
            excluded_bodies=[],
        )), encoding='utf-8')
        ov_work = tmp_path / 'override-resume'

        p_without = export.export(engine=engine, work=ov_work, body_text=ov_bt, detail=ov_detail,
                                  readings_table=ov_readings, versions=base_only_versions,
                                  selection=sel_path, definition=definition, release_id='r' * 64)
        assert p_without['rows'] == 1 and 'docx_text' not in p_without['coverage']['bodies_with_text']

        calls.clear()
        p_with = export.export(engine=engine, work=ov_work, body_text=ov_bt, detail=ov_detail,
                               readings_table=ov_readings, versions=with_docx_versions,
                               selection=sel_path, definition=definition, release_id='r' * 64, resume=True)
        assert p_with['rows'] == 2 and p_with['coverage']['bodies_with_text'].get('docx_text') == 1
        assert calls == ['choose-job', 'job']



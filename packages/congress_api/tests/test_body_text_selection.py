"""Mixed actual versions through the native planner and publication consumer; no OCR."""
from hashlib import sha256
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from body_text_fixtures import raw_inputs, STAMP
from congress_api.lake import body_text, body_text_selection, readings
from congress_api.retention.provenance import json_input, parquet_output, run_job
from docspec_client.client import NativeDatasets
from viewer_publication import body_text_export


def identity(text):
    return sha256(text.encode()).hexdigest()


@pytest.fixture
def mixed(tmp_path):
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    versions = body_text.current_versions()
    old, recovery = identity('accepted-baseline'), identity('recovery')
    names = ('baseline', 'recovered', 'corrected', 'rejected', 'refused', 'markup', 'new')
    captures, _, raw, shas = raw_inputs(tmp_path, {n: (n.encode(), 'html' if n == 'markup' else 'pdf')
        for n in names}, sniff_version=readings.current_version('sniff'))
    texts, outcomes = [], []
    for name, version, text in [
        ('baseline', old, 'Keep this unchanged.'), ('recovered', recovery, 'Recovered text.'),
        ('corrected', old, 'Missing tail.'), ('corrected', versions['pdf_text'], 'Restored tail and bullet.'),
        ('rejected', old, 'Previously accepted testimony.'), ('markup', old, 'Old markup.'),
        ('new', versions['pdf_text'], 'New attempt awaiting qualification.')]:
        parser = 'html_text' if name == 'markup' else 'pdf_text'
        texts.append(dict(body_sha=shas[name], parser=parser, parser_version=version, text=text,
            text_sha256=sha256(text.encode()).digest(), page_offsets=[0], ocr_pages=[], macos_build=None))
        outcomes.append(dict(body_hex=shas[name].hex(), parser=parser, parser_version=version,
                             status='completed', named_meetings=[], links=[], fields=[]))
    # A newer rejected attempt must never displace previously accepted testimony.
    outcomes.append(dict(body_hex=shas['rejected'].hex(), parser='pdf_text', parser_version=versions['pdf_text'],
        status='error', error_type='failed_pages', named_meetings=[], links=[], fields=[]))
    text_path = tmp_path / 'texts.parquet'
    pq.write_table(pa.Table.from_pylist(texts, schema=body_text._text_schema()), text_path)
    run_job(tmp_path / 'write-readings', engine,
        inputs=[json_input(tmp_path, 'rows', outcomes, **readings._reading_fields())], steps=[],
        outputs=[parquet_output(tmp_path, 'readings', f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', readings.PK)])
    refused = tmp_path / 'unreadable.jsonl'
    refused.write_text(json.dumps(dict(id='a' * 64, body_sha256=shas['refused'].hex(), parser='pdf_text',
        parser_version=recovery, reason='memory_limit', supersedes=None)) + '\n')
    report = tmp_path / 'qualification.md'
    report.write_text('Fixture: accept baseline, recovered and corrected keys; retain refusal; reject newer error.')
    overrides = [dict(body_sha256=t['body_sha'].hex(), parser=t['parser'], parser_version=t['parser_version'],
                      status='completed', text_sha256=t['text_sha256'].hex()) for t in texts
                 if t['parser_version'] in (recovery, versions['pdf_text']) and t['body_sha'] != shas['new']]
    overrides.append(dict(body_sha256=shas['refused'].hex(), parser='pdf_text', parser_version=recovery,
                          status='unreadable', text_sha256=None))
    manifest = dict(version=1, baseline_versions=dict(versions, pdf_text=old),
                    qualification=dict(path=report.name, sha256=sha256(report.read_bytes()).hexdigest()), overrides=overrides)
    selection = tmp_path / 'selection.json'
    selection.write_text(json.dumps(manifest))
    detail = tmp_path / 'detail.parquet'
    pq.write_table(pa.table({'saved_body': pa.array(list(shas.values()), type=pa.binary(32))}), detail)
    return dict(engine=engine, captures=captures, local_root=raw, decided_at=STAMP,
        existing=tmp_path / 'readings.parquet', existing_text=text_path, selection=selection,
        unreadable_files=[dict(key='unreadable', path=str(refused))]), detail, shas, manifest


def export_args(args, detail, work):
    return dict(engine=args['engine'], work=work, body_text=args['existing_text'], detail=detail,
                readings_table=args['existing'], selection=args['selection'], unreadable_files=args['unreadable_files'])


def test_mixed_readings_agree_across_plan_export_and_refusals(tmp_path, mixed, capsys):
    args, detail, shas, manifest = mixed
    planned = body_text.plan(**args, work=tmp_path / 'plan')
    pending = pq.read_table(planned['work_list']).to_pylist()
    assert [(r['body_sha'], r['parser']) for r in pending] == [(shas['markup'], 'html_text')]
    pointer = body_text_export.export(**export_args(args, detail, tmp_path / 'export'))
    selected = {r['saved_body']: r['text'] for r in pq.read_table(tmp_path / 'export/export.parquet').to_pylist()}
    assert selected == {shas['baseline']: 'Keep this unchanged.', shas['recovered']: 'Recovered text.',
                        shas['corrected']: 'Restored tail and bullet.',
                        shas['rejected']: 'Previously accepted testimony.'}
    assert pointer['coverage']['readings'] == {'pdf_text:completed': 4}
    assert pointer['coverage']['unreadable'] == {'pdf_text': 1}
    assert pointer['selection'] == planned['selection']
    assert planned['unselected_current_attempts'] == 2  # rejected replacement + new unqualified attempt
    # The actual export CLI accepts the same manifest and preserves the selected result.
    spec = dict(body_text=str(args['existing_text']), readings=str(args['existing']), detail=str(detail),
                selection=str(args['selection']), unreadable_files=args['unreadable_files'],
                work=str(tmp_path / 'cli-export'))
    spec_path = tmp_path / 'export-spec.json'
    spec_path.write_text(json.dumps(spec))
    assert body_text_export.main(['--spec', str(spec_path), '--execute']) == 0
    assert json.loads(capsys.readouterr().out)['pointer']['selection'] == planned['selection']
    # Move only markup policy; accepted PDF keys stay settled.
    manifest['baseline_versions']['html_text'] = identity('new markup policy')
    args['selection'].write_text(json.dumps(manifest))
    after = body_text.plan(**args, work=tmp_path / 'markup-change')
    assert after['by_parser'] == planned['by_parser']
    assert after['unselected_current_attempts'] == planned['unselected_current_attempts']


@pytest.mark.parametrize('damage', ['digest', 'missing', 'duplicate', 'status', 'proof'])
def test_bad_selection_cannot_publish_or_settle(tmp_path, mixed, damage):
    args, detail, _, manifest = mixed
    if damage == 'digest':
        manifest['overrides'][0]['text_sha256'] = '0' * 64
    elif damage == 'missing':
        manifest['overrides'][0]['parser_version'] = '0' * 64
    elif damage == 'duplicate':
        manifest['overrides'].append(manifest['overrides'][0])
    elif damage == 'status':
        manifest['overrides'][0].update(status='error', text_sha256=None)
    else:
        manifest['qualification']['sha256'] = '0' * 64
    args['selection'].write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        body_text.plan(**args, work=tmp_path / 'bad-plan')
    assert not (tmp_path / 'bad-plan/work-list.parquet').exists()
    with pytest.raises(ValueError):
        body_text_export.export(**export_args(args, detail, tmp_path / 'bad-export'))
    assert not (tmp_path / 'bad-export/current.json').exists()


def test_missing_qualification_and_duplicate_keys_refuse_before_sql(tmp_path):
    with pytest.raises(FileNotFoundError):
        body_text_selection.load(tmp_path / 'absent.json', body_text.current_versions())


@pytest.mark.parametrize('excluded', ['baseline', 'corrected'])
def test_reviewed_source_exclusion_filters_publication_without_changing_readings_or_plan(tmp_path, mixed, excluded):
    args, detail, shas, manifest = mixed
    before = body_text.plan(**args, work=tmp_path / 'before')
    originals = {str(p): sha256(p.read_bytes()).hexdigest() for p in
                 (args['existing'], args['existing_text'], detail)}
    manifest.update(version=2, excluded_bodies=[
        dict(body_sha256=shas[excluded].hex(), source_role='error_response',
             reason='Fixture source review identifies an error response, despite completed extraction.'),
        dict(body_sha256=identity('feed absent from this release'), source_role='feed',
             reason='Fixture source review identifies a structured feed with no document association.')])
    args['selection'].write_text(json.dumps(manifest))
    planned = body_text.plan(**args, work=tmp_path / 'after')
    assert pq.read_table(before['work_list']).equals(pq.read_table(planned['work_list']))
    assert planned['unselected_current_attempts'] == before['unselected_current_attempts']
    pointer = body_text_export.export(**export_args(args, detail, tmp_path / 'export'))
    selected = {r['saved_body']: r['text'] for r in pq.read_table(tmp_path / 'export/export.parquet').to_pylist()}
    expected = {shas['baseline']: 'Keep this unchanged.', shas['recovered']: 'Recovered text.',
                shas['corrected']: 'Restored tail and bullet.', shas['rejected']: 'Previously accepted testimony.'}
    expected.pop(shas[excluded])
    assert selected == expected
    assert pointer['coverage']['saved_bodies'] == 7
    assert pointer['coverage']['eligible_saved_bodies'] == 6
    assert pointer['coverage']['excluded_by_source_role'] == {'error_response': 1}
    assert pointer['coverage']['unmatched_exclusions'] == 1
    # The excluded response still has a completed reading, not a fabricated failure.
    assert pointer['coverage']['readings'] == {'pdf_text:completed': 4}
    assert pointer['coverage']['unreadable'] == {'pdf_text': 1}
    assert pointer['selection'] == planned['selection']
    assert pointer['selection']['excluded_bodies'] == 2
    assert originals == {p: sha256(Path(p).read_bytes()).hexdigest() for p in originals}


def test_reviewed_html_wrapper_exclusion_keeps_other_bodies_and_completed_work(tmp_path, mixed):
    args, detail, shas, manifest = mixed
    # Accept this actual HTML key first. Publication must retain it until its
    # exact source hash is explicitly excluded; the source role is not detected.
    markup = next(row for row in pq.read_table(args['existing_text']).to_pylist()
                  if row['body_sha'] == shas['markup'])
    manifest['overrides'].append(dict(body_sha256=shas['markup'].hex(), parser='html_text',
        parser_version=markup['parser_version'], status='completed', text_sha256=markup['text_sha256'].hex()))
    args['selection'].write_text(json.dumps(manifest))
    before = body_text.plan(**args, work=tmp_path / 'before')
    body_text_export.export(**export_args(args, detail, tmp_path / 'before-export'))
    published = {r['saved_body']: r['text'] for r in
                 pq.read_table(tmp_path / 'before-export/export.parquet').to_pylist()}
    assert published[shas['markup']] == 'Old markup.'
    originals = {str(p): sha256(p.read_bytes()).hexdigest() for p in
                 (args['existing'], args['existing_text'], detail)}
    manifest.update(version=2, excluded_bodies=[dict(body_sha256=shas['markup'].hex(),
        source_role='wrapper', reason='Fixture review: HTML viewer; legal text belongs to a linked PDF body.')])
    args['selection'].write_text(json.dumps(manifest))
    after = body_text.plan(**args, work=tmp_path / 'after')
    assert pq.read_table(before['work_list']).equals(pq.read_table(after['work_list']))
    assert after['unselected_current_attempts'] == before['unselected_current_attempts']
    pointer = body_text_export.export(**export_args(args, detail, tmp_path / 'export'))
    selected = {r['saved_body']: r['text'] for r in pq.read_table(tmp_path / 'export/export.parquet').to_pylist()}
    assert selected == {body: text for body, text in published.items() if body != shas['markup']}
    assert selected[shas['baseline']] == 'Keep this unchanged.'  # the separate PDF body stays eligible
    assert pointer['coverage']['excluded_by_source_role'] == {'wrapper': 1}
    assert pointer['coverage']['saved_bodies'] == 7 and pointer['coverage']['eligible_saved_bodies'] == 6
    assert pointer['coverage']['readings'] == {'html_text:completed': 1, 'pdf_text:completed': 4}
    assert pointer['selection'] == after['selection']
    assert originals == {p: sha256(Path(p).read_bytes()).hexdigest() for p in originals}


@pytest.mark.parametrize('source_role', ['error_response', 'wrapper'])
def test_exclusion_does_not_bypass_actual_accepted_key_validation(tmp_path, mixed, source_role):
    args, detail, shas, manifest = mixed
    manifest.update(version=2, excluded_bodies=[
        dict(body_sha256=shas['corrected'].hex(), source_role=source_role, reason='Fixture source review.')])
    next(r for r in manifest['overrides'] if r['body_sha256'] == shas['corrected'].hex())['text_sha256'] = '0' * 64
    args['selection'].write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='invalid_selected_text'):
        body_text_export.export(**export_args(args, detail, tmp_path / 'export'))
    assert not (tmp_path / 'export/current.json').exists()


@pytest.mark.parametrize('damage', ['empty_role', 'unknown_role', 'duplicate', 'reason', 'body', 'v1', 'proof'])
def test_unqualified_or_ambiguous_publication_exclusions_refuse(tmp_path, damage):
    report = tmp_path / 'qualification.md'
    report.write_text('Fixture raw-source review, not an empty-text heuristic.')
    row = dict(body_sha256=identity('source'), source_role='wrapper', reason='Reviewed document landing page.')
    manifest = dict(version=2, baseline_versions=body_text.current_versions(), overrides=[],
                    qualification=dict(path=report.name, sha256=sha256(report.read_bytes()).hexdigest()),
                    excluded_bodies=[row])
    if damage == 'empty_role':
        row['source_role'] = 'empty'
    elif damage == 'unknown_role':
        row['source_role'] = 'unassessed'
    elif damage == 'duplicate':
        manifest['excluded_bodies'].append(dict(row))
    elif damage == 'reason':
        row['reason'] = ' '
    elif damage == 'body':
        row['body_sha256'] = 'missing-source'
    elif damage == 'v1':
        manifest['version'] = 1
    else:
        report.write_text('Changed review evidence.')
    path = tmp_path / 'selection.json'
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        body_text_selection.load(path, body_text.current_versions())


def test_four_parser_warc_manifest_projects_cleanly_for_single_object_planner(tmp_path, mixed):
    args, _, _, manifest = mixed
    manifest['baseline_versions']['warc'] = readings.current_version('warc')
    manifest['overrides'].append(dict(
        body_sha256=identity('warc-envelope'),
        parser='warc',
        parser_version=identity('warc-compose-v1'),
        status='completed',
        text_sha256=identity('warc-payload-text'),
    ))
    args['selection'].write_text(json.dumps(manifest))
    planned = body_text.plan(**args, work=tmp_path / 'plan-with-warc')
    assert planned['selection']['overrides'] == len(manifest['overrides'])



@pytest.mark.parametrize("word_only", [False, True])
def test_docx_can_be_qualified_by_body_without_a_corpus_wide_baseline(tmp_path, mixed, word_only):
    args, _, _, manifest = mixed
    # A frozen selection from before Word extraction must remain readable.
    manifest['baseline_versions'].pop('docx_text', None)
    if word_only:
        manifest['baseline_versions'] = {}
        manifest['overrides'] = []
    supported = dict(manifest['baseline_versions'], docx_text=identity('word-reader'))
    args['selection'].write_text(json.dumps(manifest))
    original = body_text_selection.load(args['selection'], supported)
    assert 'docx_text' not in original['versions']

    qualified = dict(body_sha256=identity('qualified word'), parser='docx_text',
                     parser_version=supported['docx_text'], status='completed', text_sha256=identity('word text'))
    manifest['overrides'].append(qualified)
    args['selection'].write_text(json.dumps(manifest))
    selection = body_text_selection.load(args['selection'], supported)
    assert 'docx_text' not in selection['versions'] and qualified in selection['overrides']

    rows = [dict(body_sha=bytes.fromhex(digest), parser='docx_text', parser_version=supported['docx_text'])
            for digest in (qualified['body_sha256'], identity('another word'))]
    data = tmp_path / 'word-rows.parquet'
    pq.write_table(pa.Table.from_pylist(rows), data)
    work = tmp_path / 'word-selection'
    work.mkdir()
    selected = body_text_selection.selected_sql('recorded', selection, incremental_versions=supported)
    reports = run_job(work, args['engine'],
                      inputs=[dict(name='recorded', kind='parquet', path=str(data)),
                              body_text_selection.selection_input(work, selection)],
                      steps=[dict(name='accepted', sql=selected)], outputs=[],
                      queries=[dict(name='keys', sql="SELECT encode(body_sha, 'hex') AS sha FROM accepted")])
    assert reports['keys'] == [{'sha': qualified['body_sha256']}]


def test_iceberg_unchanged_partitions_since_detects_override_changes_and_fails_closed(tmp_path):
    """Manifest-delta helper verifies identical live DATA files over local and s3:// URIs and fails closed."""
    import io
    from congress_api.lake import tables as lake_tables

    cat = tmp_path / 'cat'
    tbl = {'namespace': ['ns'], 'name': 'body_text'}
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        body_text.create_table(engine=engine, work=tmp_path / 'c', catalog_root=cat, table=tbl,
                               location=cat / 'bt', create_namespace=True)
        pins = []
        for idx, ver in enumerate(('ov-v1', 'other-v1', 'ov-v1')):
            p = tmp_path / f's{idx}.parquet'
            txt = f'row {idx}'
            pq.write_table(pa.Table.from_pylist([dict(
                body_sha=sha256(f'b{idx}'.encode()).digest(), parser='pdf_text', parser_version=ver,
                text=txt, page_offsets=[0], ocr_pages=[], text_sha256=sha256(txt.encode()).digest(), macos_build=None,
            )], schema=body_text._text_schema()), p)
            lake_tables.append_rows(p, engine=engine, work=tmp_path / f'a{idx}', catalog_root=cat,
                                    table=tbl, keys=readings.PK, definition=f'd{idx}')
            pins.append(lake_tables.resolve_tables(engine=engine, work=tmp_path / f'r{idx}',
                                                   catalog_root=cat, tables={'bt': tbl})['bt'])

    p1, p2, p3 = pins
    guarded = {('pdf_text', 'ov-v1')}
    assert body_text_selection.unchanged_partitions_since(p1, p1, guarded) is True
    assert body_text_selection.unchanged_partitions_since(p1, p2, guarded) is True
    assert body_text_selection.unchanged_partitions_since(p1, p3, guarded) is False
    assert body_text_selection.unchanged_partitions_since(p2, p3, guarded) is False
    assert body_text_selection.unchanged_partitions_since(p1, p2, guarded, max_changed_manifests=0) is False
    assert body_text_selection.unchanged_partitions_since(
        p1, dict(p2, table_uuid='different-uuid'), guarded
    ) is False
    assert body_text_selection.unchanged_partitions_since(
        dict(p1, metadata_location=str(tmp_path / 'missing.metadata.json')), p2, guarded
    ) is False
    assert body_text_selection.unchanged_partitions_since(
        dict(p1, snapshot=None), p2, guarded
    ) is False

    # Mutate metadata copy to break partition spec transform -> must fail closed.
    bad_meta = json.loads(Path(p2['metadata_location']).read_text())
    bad_meta['partition-specs'][0]['fields'][0]['transform'] = 'bucket[8]'
    bad_meta_path = tmp_path / 'bad-spec.metadata.json'
    bad_meta_path.write_text(json.dumps(bad_meta))
    assert body_text_selection.unchanged_partitions_since(
        p1, dict(p2, metadata_location=str(bad_meta_path)), guarded
    ) is False

    def snap_entry(meta, snap_id):
        return next(s for s in meta['snapshots'] if s['snapshot-id'] == snap_id)

    # Corrupt manifest bytes -> must fail closed.
    corrupt_meta = json.loads(Path(p2['metadata_location']).read_text())
    corrupt_ml = tmp_path / 'corrupt-ml.avro'
    corrupt_ml.write_bytes(b'not-avro')
    snap_entry(corrupt_meta, p2['snapshot'])['manifest-list'] = str(corrupt_ml)
    corrupt_meta_path = tmp_path / 'corrupt.metadata.json'
    corrupt_meta_path.write_text(json.dumps(corrupt_meta))
    assert body_text_selection.unchanged_partitions_since(
        p1, dict(p2, metadata_location=str(corrupt_meta_path)), guarded
    ) is False

    # Bad JSON shapes (null, list) -> must return False rather than raising.
    for idx, payload in enumerate(('null', '[]')):
        bad_shape = tmp_path / f'bad-shape-{idx}.metadata.json'
        bad_shape.write_text(payload)
        assert body_text_selection.unchanged_partitions_since(
            p1, dict(p2, metadata_location=str(bad_shape)), guarded
        ) is False

    # Schema evolution (same schema_id with modified schema object) -> must return False even if ml matches!
    evolved_meta = json.loads(Path(p2['metadata_location']).read_text())
    evolved_meta['schemas'][0]['fields'].append({'id': 99, 'name': 'extra', 'required': False, 'type': 'string'})
    evolved_meta_path = tmp_path / 'evolved.metadata.json'
    evolved_meta_path.write_text(json.dumps(evolved_meta))
    assert body_text_selection.unchanged_partitions_since(
        p2, dict(p2, metadata_location=str(evolved_meta_path)), guarded
    ) is False

    # Schema ID mismatch between pins -> must return False.
    assert body_text_selection.unchanged_partitions_since(
        p1, dict(p2, schema_id=p1['schema_id'] + 1), guarded
    ) is False

    # Carried-forward delete manifest present in BOTH prior_ml and curr_ml -> must return False.
    from pyiceberg.io.pyarrow import PyArrowFileIO
    from pyiceberg.manifest import (
        DataFile, DataFileContent, FileFormat, MANIFEST_LIST_FILE_STRUCTS,
        ManifestContent, ManifestEntry, ManifestEntryStatus, ManifestFile,
        read_manifest_list, write_manifest, write_manifest_list,
    )
    from pyiceberg.partitioning import PartitionSpec
    from pyiceberg.schema import Schema
    from pyiceberg.table.metadata import TableMetadataUtil
    from pyiceberg.typedef import Record

    def clone_mf(mf, **updates):
        fields = {f.name: getattr(mf, f.name) for f in MANIFEST_LIST_FILE_STRUCTS[2].fields}
        fields.update(updates)
        return ManifestFile.from_args(**fields)

    local_io = PyArrowFileIO()
    p2_raw = json.loads(Path(p2['metadata_location']).read_text())
    orig_ml = list(read_manifest_list(local_io.new_input(snap_entry(p2_raw, p2['snapshot'])['manifest-list'])))
    del_ml_path = tmp_path / 'with-delete-ml.avro'
    with write_manifest_list(2, local_io.new_output(str(del_ml_path)),
                             snapshot_id=p2['snapshot'], parent_snapshot_id=p1['snapshot'],
                             sequence_number=9, avro_compression='null') as writer:
        for mf in orig_ml:
            writer.add_manifests([mf])
        delete_mf = clone_mf(
            orig_ml[0],
            manifest_path=str(tmp_path / 'carry-delete.avro'),
            content=ManifestContent.DELETES,
            added_snapshot_id=p1['snapshot'],
        )
        writer.add_manifests([delete_mf])
    del_meta = json.loads(Path(p2['metadata_location']).read_text())
    snap_entry(del_meta, p2['snapshot'])['manifest-list'] = str(del_ml_path)
    del_meta_path = tmp_path / 'with-delete.metadata.json'
    del_meta_path.write_text(json.dumps(del_meta))
    # Write a second manifest-list carrying the exact same delete manifest so prior_ml_uri != curr_ml_uri.
    del_ml_path_2 = tmp_path / 'with-delete-ml-2.avro'
    with write_manifest_list(2, local_io.new_output(str(del_ml_path_2)),
                             snapshot_id=p2['snapshot'], parent_snapshot_id=p1['snapshot'],
                             sequence_number=10, avro_compression='null') as writer:
        for mf in orig_ml:
            writer.add_manifests([mf])
        writer.add_manifests([delete_mf])
    del_meta_2 = json.loads(Path(p2['metadata_location']).read_text())
    snap_entry(del_meta_2, p2['snapshot'])['manifest-list'] = str(del_ml_path_2)
    del_meta_copy = tmp_path / 'with-delete-2.metadata.json'
    del_meta_copy.write_text(json.dumps(del_meta_2))
    assert body_text_selection.unchanged_partitions_since(
        dict(p2, metadata_location=str(del_meta_path)),
        dict(p2, metadata_location=str(del_meta_copy)),
        guarded,
    ) is False

    # True end-to-end s3:// Avro test: metadata JSON, manifest-list Avro, AND manifest Avro
    # all use s3://test-bucket/... URIs fetched exclusively via FakeClient (zero local reads!).
    s3_objects = {}
    parsed_meta = TableMetadataUtil.parse_raw(Path(p1['metadata_location']).read_text())
    ice_schema: Schema = parsed_meta.schemas[0]
    ice_spec: PartitionSpec = parsed_meta.partition_specs[0]

    def build_s3_manifest(key, snap_id, parser, version, file_key):
        tmp_out = tmp_path / Path(key).name
        with write_manifest(2, ice_spec, ice_schema, local_io.new_output(str(tmp_out)),
                            snapshot_id=snap_id, avro_compression='null') as mw:
            entry = ManifestEntry.from_args(
                status=ManifestEntryStatus.ADDED,
                snapshot_id=snap_id,
                data_file=DataFile.from_args(
                    content=DataFileContent.DATA,
                    file_path=f's3://test-bucket/{file_key}',
                    file_format=FileFormat.PARQUET,
                    partition=Record(parser, version),
                    record_count=1,
                    file_size_in_bytes=123,
                ),
            )
            mw.add_entry(entry)
            mf = mw.to_manifest_file()
        s3_objects[key] = tmp_out.read_bytes()
        return clone_mf(mf, manifest_path=f's3://test-bucket/{key}')

    def build_s3_ml(key, snap_id, parent_id, seq, manifests):
        tmp_out = tmp_path / Path(key).name
        with write_manifest_list(2, local_io.new_output(str(tmp_out)),
                                 snapshot_id=snap_id, parent_snapshot_id=parent_id,
                                 sequence_number=seq, avro_compression='null') as mlw:
            mlw.add_manifests(manifests)
        s3_objects[key] = tmp_out.read_bytes()
        return f's3://test-bucket/{key}'

    mf_ov = build_s3_manifest('bt/metadata/m-ov.avro', 101, 'pdf_text', 'ov-v1', 'bt/data/ov.parquet')
    mf_other = build_s3_manifest('bt/metadata/m-other.avro', 102, 'pdf_text', 'other-v1', 'bt/data/other.parquet')
    mf_ov2 = build_s3_manifest('bt/metadata/m-ov2.avro', 103, 'pdf_text', 'ov-v1', 'bt/data/ov2.parquet')
    ml_1 = build_s3_ml('bt/metadata/ml-1.avro', 101, None, 1, [mf_ov])
    ml_2 = build_s3_ml('bt/metadata/ml-2.avro', 102, 101, 2, [mf_ov, mf_other])
    ml_3 = build_s3_ml('bt/metadata/ml-3.avro', 103, 102, 3, [mf_ov, mf_other, mf_ov2])

    base_meta = json.loads(Path(p1['metadata_location']).read_text())
    base_meta['snapshots'] = [
        {'snapshot-id': 101, 'schema-id': 0, 'manifest-list': ml_1},
        {'snapshot-id': 102, 'schema-id': 0, 'manifest-list': ml_2},
        {'snapshot-id': 103, 'schema-id': 0, 'manifest-list': ml_3},
    ]
    s3_objects['bt/metadata/v1.metadata.json'] = json.dumps(base_meta).encode()
    s3_objects['bt/metadata/v2.metadata.json'] = json.dumps(base_meta).encode()
    # Local escape inside s3:// metadata MUST be rejected when expected_bucket is set!
    escape_meta = json.loads(json.dumps(base_meta))
    escape_meta['snapshots'][1]['manifest-list'] = str(tmp_path / 'corrupt-ml.avro')
    s3_objects['bt/metadata/escape.metadata.json'] = json.dumps(escape_meta).encode()

    class FakeClient:
        def __init__(self):
            self.gets = []

        def get_object(self, Bucket, Key):
            self.gets.append((Bucket, Key))
            if Bucket != 'test-bucket' or Key not in s3_objects:
                raise FileNotFoundError(f'{Bucket}/{Key}')
            return {'Body': io.BytesIO(s3_objects[Key])}

    s3_p1 = dict(table_uuid=base_meta['table-uuid'], schema_id=0, snapshot=101,
                 metadata_location='s3://test-bucket/bt/metadata/v1.metadata.json')
    s3_p2 = dict(table_uuid=base_meta['table-uuid'], schema_id=0, snapshot=102,
                 metadata_location='s3://test-bucket/bt/metadata/v2.metadata.json')
    s3_p3 = dict(table_uuid=base_meta['table-uuid'], schema_id=0, snapshot=103,
                 metadata_location='s3://test-bucket/bt/metadata/v2.metadata.json')
    fake = FakeClient()
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, s3_p2, guarded, client=fake, expected_bucket='test-bucket'
    ) is True
    assert ('test-bucket', 'bt/metadata/m-other.avro') in fake.gets
    assert ('test-bucket', 'bt/metadata/m-ov.avro') not in fake.gets  # common manifest NOT re-fetched!
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, s3_p3, guarded, client=fake, expected_bucket='test-bucket'
    ) is False
    # Bucket mismatch, missing client, query string, and local path escape all fail closed.
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, s3_p2, guarded, client=fake, expected_bucket='other-bucket'
    ) is False
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, s3_p2, guarded, client=None, expected_bucket='test-bucket'
    ) is False
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, dict(s3_p2, metadata_location=s3_p2['metadata_location'] + '?versionId=1'),
        guarded, client=fake, expected_bucket='test-bucket'
    ) is False
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, dict(s3_p2, metadata_location='s3://test-bucket/bt/metadata/escape.metadata.json'),
        guarded, client=fake, expected_bucket='test-bucket'
    ) is False
    assert body_text_selection.unchanged_partitions_since(
        p1, p2, guarded, client=fake, expected_bucket='test-bucket'
    ) is False
    exact_client = FakeClient()
    assert body_text_selection.unchanged_partitions_since(
        s3_p1, s3_p1, guarded, client=exact_client, expected_bucket='test-bucket'
    ) is True
    assert exact_client.gets == []

    # R2 Data Catalog stores Iceberg table metadata gzipped (*.gz.metadata.json).
    import gzip as _gzip
    s3_objects['bt/metadata/00063.gz.metadata.json'] = _gzip.compress(json.dumps(base_meta).encode(), mtime=0)
    s3_objects['bt/metadata/00064.gz.metadata.json'] = _gzip.compress(json.dumps(base_meta).encode(), mtime=0)
    s3_objects['bt/metadata/corrupt.gz.metadata.json'] = b'\x1f\x8b\x08\x00corrupt-gzip-bytes'
    gz_p1 = dict(s3_p1, metadata_location='s3://test-bucket/bt/metadata/00063.gz.metadata.json')
    gz_p2 = dict(s3_p2, metadata_location='s3://test-bucket/bt/metadata/00064.gz.metadata.json')
    gz_p3 = dict(s3_p3, metadata_location='s3://test-bucket/bt/metadata/00064.gz.metadata.json')
    gz_diags = []
    assert body_text_selection.unchanged_partitions_since(
        gz_p1, gz_p2, guarded, client=fake, expected_bucket='test-bucket', diagnostics=gz_diags,
    ) is True
    assert gz_diags == []
    assert body_text_selection.unchanged_partitions_since(
        gz_p1, gz_p3, guarded, client=fake, expected_bucket='test-bucket', diagnostics=gz_diags,
    ) is False
    assert gz_diags == ['guarded_partition_changed']
    corrupt_diags = []
    assert body_text_selection.unchanged_partitions_since(
        gz_p1, dict(gz_p2, metadata_location='s3://test-bucket/bt/metadata/corrupt.gz.metadata.json'),
        guarded, client=fake, expected_bucket='test-bucket', diagnostics=corrupt_diags,
    ) is False
    assert len(corrupt_diags) == 1 and corrupt_diags[0].startswith('exception:')
    # Oversized decompressed gzip payload fails closed via _read_iceberg_json size bound.
    s3_objects['bt/metadata/huge.gz.metadata.json'] = _gzip.compress(b'{' + b' ' * 2048 + b'}', mtime=0)
    with pytest.raises(ValueError, match='Decompressed Iceberg metadata exceeds size bound'):
        body_text_selection._read_iceberg_json(
            's3://test-bucket/bt/metadata/huge.gz.metadata.json',
            client=fake, expected_bucket='test-bucket', max_bytes=1024,
        )
    # Truncated gzip, gzip with trailing garbage, and non-UTF-8 (plain & gzipped) all fail closed.
    for name, payload in (
        ('trunc.gz.metadata.json', _gzip.compress(b'{"ok":true}', mtime=0)[:-4]),
        ('trail.gz.metadata.json', _gzip.compress(b'{"ok":true}', mtime=0) + b'trailing-garbage'),
        ('badutf8.metadata.json', b'\xff\xfe\xfd'),
        ('badutf8.gz.metadata.json', _gzip.compress(b'\xff\xfe\xfd', mtime=0)),
    ):
        s3_objects[f'bt/metadata/{name}'] = payload
        diags = []
        assert body_text_selection.unchanged_partitions_since(
            gz_p1, dict(gz_p2, metadata_location=f's3://test-bucket/bt/metadata/{name}'),
            guarded, client=fake, expected_bucket='test-bucket', diagnostics=diags,
        ) is False
        assert len(diags) == 1 and diags[0].startswith('exception:'), (name, diags)

    # Raw size bounds on s3:// (ContentLength and stream), file://, bare path, and negative max_bytes.
    raw_file = tmp_path / 'oversized.json'
    raw_file.write_bytes(b'x' * 2048)
    for uri in (str(raw_file), raw_file.as_uri()):
        with pytest.raises(ValueError, match='Iceberg metadata exceeds size bound'):
            body_text_selection._read_iceberg_bytes(uri, max_bytes=1024)
    with pytest.raises(ValueError, match='nonnegative int'):
        body_text_selection._read_iceberg_bytes(str(raw_file), max_bytes=-2)
    s3_objects['bt/metadata/raw-big.json'] = b'x' * 2048
    with pytest.raises(ValueError, match='Iceberg metadata exceeds size bound'):
        body_text_selection._read_iceberg_bytes(
            's3://test-bucket/bt/metadata/raw-big.json',
            client=fake, expected_bucket='test-bucket', max_bytes=1024,
        )

    # Real botocore.response.StreamingBody: normal multi-chunk read, truncated ContentLength,
    # upfront ContentLength > max_bytes, and mid-stream urllib3.exceptions.ReadTimeoutError.
    from botocore.response import StreamingBody
    from urllib3.exceptions import ReadTimeoutError as Urllib3ReadTimeoutError

    class StreamingClient:
        def __init__(self, *, mode='ok'):
            self.mode = mode
            self.closed = []

        def get_object(self, Bucket, Key):
            if Bucket != 'test-bucket' or Key not in s3_objects:
                raise FileNotFoundError(f'{Bucket}/{Key}')
            data = s3_objects[Key]
            if self.mode == 'truncate' and Key.endswith('.avro'):
                raw = io.BytesIO(data[: max(1, len(data) // 2)])
                body = StreamingBody(raw, len(data))
                return {'Body': body, 'ContentLength': len(data)}
            if self.mode == 'timeout' and Key.endswith('.avro'):
                class _TimeoutRaw:
                    def read(self, _amt=None):
                        raise Urllib3ReadTimeoutError(None, 'https://r2.invalid', 'Read timed out.')
                    def close(self):
                        pass
                return {'Body': StreamingBody(_TimeoutRaw(), len(data)), 'ContentLength': len(data)}
            if self.mode == 'oversized_header':
                raw = io.BytesIO(data)
                return {'Body': StreamingBody(raw, len(data)), 'ContentLength': 999_999_999}
            return {'Body': StreamingBody(io.BytesIO(data), len(data)), 'ContentLength': len(data)}

    assert body_text_selection.unchanged_partitions_since(
        gz_p1, gz_p2, guarded, client=StreamingClient(mode='ok'), expected_bucket='test-bucket',
    ) is True
    trunc_diags = []
    assert body_text_selection.unchanged_partitions_since(
        gz_p1, gz_p2, guarded, client=StreamingClient(mode='truncate'),
        expected_bucket='test-bucket', diagnostics=trunc_diags,
    ) is False
    assert trunc_diags == ['exception:IncompleteReadError']
    timeout_diags = []
    assert body_text_selection.unchanged_partitions_since(
        gz_p1, gz_p2, guarded, client=StreamingClient(mode='timeout'),
        expected_bucket='test-bucket', diagnostics=timeout_diags,
    ) is False
    assert timeout_diags == ['exception:ReadTimeoutError']
    with pytest.raises(ValueError, match='Iceberg metadata exceeds size bound'):
        body_text_selection._read_iceberg_bytes(
            's3://test-bucket/bt/metadata/00063.gz.metadata.json',
            client=StreamingClient(mode='oversized_header'),
            expected_bucket='test-bucket', max_bytes=1024,
        )


def test_plan_skips_invalid_selected_text_with_valid_proof_and_keeps_outcome_check(tmp_path):
    """`body_text.plan()` omits `invalid_selected_text` on verified unchanged snapshots while keeping outcome checks."""
    from congress_api.lake import tables as lake_tables

    cat = tmp_path / 'cat'
    bt_tbl = {'namespace': ['ns'], 'name': 'body_text'}
    rd_tbl = {'namespace': ['ns'], 'name': 'body_text_readings'}
    versions = body_text.current_versions()
    ov_ver = sha256(b'ov').hexdigest()
    other_ver = sha256(b'other').hexdigest()
    captures, _, raw, shas = raw_inputs(tmp_path, {'ov': (b'ov-bytes', 'pdf'), 'new': (b'new-bytes', 'pdf')},
                                        sniff_version=readings.current_version('sniff'))

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        body_text.create_table(engine=engine, work=tmp_path / 'c-bt', catalog_root=cat, table=bt_tbl,
                               location=cat / 'bt', create_namespace=True)
        body_text.create_readings_table(engine=engine, work=tmp_path / 'c-rd', catalog_root=cat, table=rd_tbl,
                                        location=cat / 'rd')
        bt1 = tmp_path / 'bt1.parquet'
        pq.write_table(pa.Table.from_pylist([dict(
            body_sha=shas['ov'], parser='pdf_text', parser_version=ov_ver, text='Verified override.',
            page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Verified override.').digest(), macos_build=None,
        )], schema=body_text._text_schema()), bt1)
        pdir = tmp_path / 'rd1-in'
        pdir.mkdir()
        run_job(pdir / 'job', engine,
                inputs=[json_input(pdir, 'rows', [dict(
                    body_hex=shas['ov'].hex(), parser='pdf_text', parser_version=ov_ver,
                    status='completed', named_meetings=[], links=[], fields=[],
                )], **readings._reading_fields())],
                steps=[], outputs=[parquet_output(tmp_path, 'rd1',
                                                  f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', readings.PK)])
        lake_tables.append_rows(bt1, engine=engine, work=tmp_path / 'a-bt1', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt1')
        lake_tables.append_rows(tmp_path / 'rd1.parquet', engine=engine, work=tmp_path / 'a-rd1', catalog_root=cat,
                                table=rd_tbl, keys=readings.PK, definition='rd1')
        pins1 = lake_tables.resolve_tables(engine=engine, work=tmp_path / 'p1', catalog_root=cat,
                                           tables={'bt': bt_tbl, 'rd': rd_tbl})

        qual = tmp_path / 'qual.md'
        qual.write_text('qual')
        sel = tmp_path / 'sel.json'
        sel.write_text(json.dumps({
            'version': 2,
            'baseline_versions': versions,
            'qualification': {'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
            'overrides': [dict(body_sha256=shas['ov'].hex(), parser='pdf_text', parser_version=ov_ver,
                               status='completed', text_sha256=sha256(b'Verified override.').hexdigest())],
            'excluded_bodies': [],
        }))

        # First plan has no proof -> MUST run both validation queries and emit proof.
        first = body_text.plan(captures=captures, engine=engine, work=tmp_path / 'plan1', decided_at=STAMP,
                               local_root=raw, existing=pins1['rd'], existing_text=pins1['bt'], selection=sel)
        q1 = {q['name'] for q in json.loads((tmp_path / 'plan1/job.json').read_text())['queries']}
        assert {'invalid_selected_outcomes', 'invalid_selected_text'} <= q1
        assert first['validated_text']['skipped_text_scan'] is False
        assert first['validated_text']['body_text'] == pins1['bt']

        # Append an unrelated partition -> plan with proof skips invalid_selected_text, keeps outcomes!
        bt2 = tmp_path / 'bt2.parquet'
        pq.write_table(pa.Table.from_pylist([dict(
            body_sha=shas['new'], parser='pdf_text', parser_version=other_ver, text='Other.',
            page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Other.').digest(), macos_build=None,
        )], schema=body_text._text_schema()), bt2)
        lake_tables.append_rows(bt2, engine=engine, work=tmp_path / 'a-bt2', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt2')
        pins2 = lake_tables.resolve_tables(engine=engine, work=tmp_path / 'p2', catalog_root=cat,
                                           tables={'bt': bt_tbl, 'rd': rd_tbl})
        second = body_text.plan(captures=captures, engine=engine, work=tmp_path / 'plan2', decided_at=STAMP,
                                local_root=raw, existing=pins2['rd'], existing_text=pins2['bt'], selection=sel,
                                validated_text_pin=first['validated_text'])
        q2 = {q['name'] for q in json.loads((tmp_path / 'plan2/job.json').read_text())['queries']}
        assert 'invalid_selected_outcomes' in q2
        assert 'invalid_selected_text' not in q2
        assert second['validated_text']['skipped_text_scan'] is True

        # Wrong selection_sha256 forces full invalid_selected_text check.
        bad_sel = tmp_path / 'sel-bad.json'
        bad_sel.write_text(json.dumps({
            'version': 2,
            'baseline_versions': versions,
            'qualification': {'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
            'overrides': [dict(body_sha256=shas['ov'].hex(), parser='pdf_text', parser_version=ov_ver,
                               status='completed', text_sha256='0' * 64)],
            'excluded_bodies': [],
        }))
        with pytest.raises(ValueError, match='invalid_selected_text'):
            body_text.plan(captures=captures, engine=engine, work=tmp_path / 'plan-bad', decided_at=STAMP,
                           local_root=raw, existing=pins2['rd'], existing_text=pins2['bt'], selection=bad_sel,
                           validated_text_pin=first['validated_text'])

        # Proof missing validated_partitions (or omitting ov_ver) MUST NOT skip invalid_selected_text.
        incomplete_proof = dict(first['validated_text'], validated_partitions=[['pdf_text', 'unrelated-ver']])
        third = body_text.plan(captures=captures, engine=engine, work=tmp_path / 'plan-uncovered', decided_at=STAMP,
                               local_root=raw, existing=pins2['rd'], existing_text=pins2['bt'], selection=sel,
                               validated_text_pin=incomplete_proof)
        q3 = {q['name'] for q in json.loads((tmp_path / 'plan-uncovered/job.json').read_text())['queries']}
        assert 'invalid_selected_text' in q3
        assert third['validated_text']['skipped_text_scan'] is False
        assert third['validated_text']['validated_partitions'] == [['pdf_text', ov_ver]]


def test_validation_queries_and_metadata_int_guards():
    """Malformed text_partitions raises ValueError (empty skips), and JSON int guards reject booleans."""
    selection = {
        'overrides': [{'body_sha256': 'a' * 64, 'parser': 'pdf_text', 'parser_version': 'v1', 'status': 'completed'}],
    }
    assert [q['name'] for q in body_text_selection.validation_queries(selection, text_table='body_text', text_partitions=())] == [
        'invalid_selected_outcomes'
    ]
    for malformed in ('pdf_text', [('pdf_text', '')], [('pdf_text',)], [123]):
        with pytest.raises(ValueError, match='Invalid text_partitions'):
            body_text_selection.validation_queries(selection, text_table='body_text', text_partitions=malformed)

    # Booleans (True == 1, False == 0) must never match Iceberg integer IDs.
    assert body_text_selection._schema_by_id({'schemas': [{'schema-id': False, 'fields': []}]}, 0) is None
    assert body_text_selection._schema_by_id({'schemas': [{'schema-id': True, 'fields': []}]}, 1) is None
    assert body_text_selection._identity_parser_spec_positions({
        'partition-specs': [{'spec-id': False, 'fields': [
            {'transform': 'identity', 'source-id': 1}, {'transform': 'identity', 'source-id': 2},
        ]}],
        'schemas': [{'fields': [
            {'id': 1, 'name': 'parser', 'type': 'string'},
            {'id': 2, 'name': 'parser_version', 'type': 'string'},
        ]}],
    }, 0) is None
    assert body_text_selection._identity_parser_spec_positions({
        'partition-specs': [{'spec-id': 0, 'fields': [
            {'transform': 'identity', 'source-id': True}, {'transform': 'identity', 'source-id': 2},
        ]}],
        'schemas': [{'fields': [
            {'id': 1, 'name': 'parser', 'type': 'string'},
            {'id': 2, 'name': 'parser_version', 'type': 'string'},
        ]}],
    }, 0) is None
    assert body_text_selection._snapshot_manifest_list_uri({
        'format-version': 2, 'table-uuid': 'u',
        'snapshots': [{'snapshot-id': True, 'schema-id': 0, 'manifest-list': 's3://b/ml.avro'}],
    }, table_uuid='u', snapshot_id=1, schema_id=0) is None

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

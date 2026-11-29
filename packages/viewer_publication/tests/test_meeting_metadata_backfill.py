"""The CT-275 producer may only insert the reviewed missing-URL references."""
import copy
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import archive_record_backfill as backfill
from viewer_publication.archive_controller import _continuation_digest


def reference(ordinal, url, name):
    return dict(collection='meetingDocuments', ordinal=ordinal, url=url, name=name,
                role=None, format=None, description=None)


def changes():
    old = dict(record_sha=b'x'*32, source='congress_gov', status='completed',
               parser_version=backfill.METADATA_PRIOR['congress_gov'], error_type=None,
               meetings=[dict(event_id='21', title='Meeting', document_urls=['https://example.org'],
                              document_references=[reference(1, 'https://example.org', 'linked')])])
    addition = reference(0, None, ' untrimmed ')
    decision = dict(index=0, event_id='21', **addition)
    new = copy.deepcopy(old)
    new['parser_version'] = backfill.METADATA_CURRENT['congress_gov']
    new['meetings'][0]['document_references'].insert(0, addition)
    return old, new, decision


def test_metadata_compares_complete_row_and_keeps_predecessor():
    old, new, decision = changes()
    before = copy.deepcopy(old)
    backfill._check_metadata_row(old, new, [decision])
    assert old == before


@pytest.mark.parametrize('drift', ['lost link', 'document URLs', 'title', 'event', 'index', 'ordinal',
                                  'collection', 'metadata', 'duplicate addition', 'status', 'ordered links'])
def test_metadata_refuses_unreviewed_changes(drift):
    old, new, decision = changes()
    meeting = new['meetings'][0]
    refs = meeting['document_references']
    if drift == 'lost link':
        refs.pop()
    elif drift == 'document URLs':
        meeting['document_urls'] = []
    elif drift == 'title':
        meeting['title'] = ''
    elif drift == 'event':
        decision['event_id'] = '22'
    elif drift == 'index':
        decision['index'] = -1
    elif drift == 'ordinal':
        decision['ordinal'] = True
    elif drift == 'collection':
        decision['collection'] = 'witnessDocuments'
    elif drift == 'metadata':
        refs[0]['name'] = refs[0]['name'].strip()
    elif drift == 'duplicate addition':
        refs.insert(0, refs[0])
    elif drift == 'ordered links':
        refs.reverse()
    else:
        new['status'] = 'failed'
    with pytest.raises(ValueError):
        backfill._check_metadata_row(old, new, [decision])


def inputs():
    old, _, occurrence = changes()
    decisions = [dict(source='congress_gov', record_sha=old['record_sha'].hex(),
                      status='selected', additions=[occurrence])]
    for sha in sorted(backfill.HOUSE_CONTROLS):
        decisions.append(dict(source='house_xml', record_sha=sha, status='control', additions=[]))
    rows = [dict(record_sha=bytes.fromhex(d['record_sha']), source=d['source'], status='completed',
                 parser_version=backfill.METADATA_PRIOR[d['source']]) for d in decisions]
    return pa.Table.from_pylist(rows), decisions


@pytest.mark.parametrize('error', ['missing', 'duplicate', 'extra', 'House carry', 'Congress carry',
                                  'empty selection', 'changed control', 'failed base', 'older base'])
def test_metadata_requires_exhaustive_source_decisions(error):
    base, decisions = inputs()
    assert len(backfill._metadata_selection(base, backfill.METADATA_PRIOR, decisions)) == 6
    if error == 'missing':
        decisions.pop(0)
    elif error == 'duplicate':
        decisions.append(decisions[0])
    elif error == 'extra':
        decisions.append(dict(decisions[0], record_sha='ee'*32))
    elif error == 'House carry':
        decisions[-1]['status'] = 'carry'
    elif error == 'Congress carry':
        decisions[0].update(status='carry', additions=[])
    elif error == 'empty selection':
        decisions[0]['additions'] = []
    elif error == 'changed control':
        decisions[-1]['record_sha'] = '00'*32
    else:
        rows = base.to_pylist()
        rows[0]['status' if error == 'failed base' else 'parser_version'] = 'other'
        base = pa.Table.from_pylist(rows)
    with pytest.raises(ValueError):
        backfill._metadata_selection(base, backfill.METADATA_PRIOR, decisions)


def test_metadata_house_control_compares_all_values():
    row = dict(record_sha=b'h'*32, source='house_xml', meetings=[], status='completed',
               parser_version=backfill.METADATA_PRIOR['house_xml'])
    new = dict(row, parser_version=backfill.METADATA_CURRENT['house_xml'])
    backfill._check_metadata_row(row, new, [])
    with pytest.raises(ValueError, match='differs'):
        backfill._check_metadata_row(row, dict(new, meetings=[{}]), [])


@pytest.mark.parametrize('field', ['base_model', 'base', 'selection', 'captures', 'base_selector',
                                    'unreadable_set_sha256', 'corrupt review pin'])
def test_metadata_review_binds_verified_inputs(tmp_path, field):
    path = tmp_path/'decisions.json'
    def pin(name):
        return dict(path=str(tmp_path/name), sha256='a'*64, size=1)
    selector = dict(kind='native_table', metadata_location='s3://bucket/metadata.json',
                    table_uuid='01a1adb0-549d-7611-b73c-43123b27949b', snapshot=1, schema_id=0)
    model = dict(captures=dict(selector, snapshot=2), meeting_records=selector, unreadable_files=[])
    job = dict(base_model=pin('model'), bases=dict(meeting_records=pin('base')), meeting_selection=pin('selection'))
    review = dict(transition='CT-275', previous=backfill.METADATA_PRIOR, replacement=backfill.METADATA_CURRENT,
                  scope=backfill.METADATA_SCOPE, decisions=[], base_model=job['base_model'],
                  base=job['bases']['meeting_records'], selection=job['meeting_selection'], base_selector=selector,
                  captures=model['captures'], unreadable_set_sha256=_continuation_digest([]))
    def write():
        path.write_text(json.dumps(review))
        job['meeting_metadata_review'] = dict(path=str(path), **backfill.file_pin(path))
    write()
    assert backfill._metadata_review(job, model) == review
    if field == 'corrupt review pin':
        path.write_text('{}')
    else:
        review[field] = None
        write()
    with pytest.raises(ValueError):
        backfill._metadata_review(job, model)


@pytest.mark.parametrize('error', ['duplicate', 'extra', 'mixed', 'missing', 'previous', 'replacement', 'scope'])
def test_metadata_refuses_bad_selection_before_stage(tmp_path, error):
    base, decisions = inputs()
    rows = [dict(record_sha=d['record_sha'], source=d['source']) for d in decisions]
    review = dict(transition='CT-275', previous=backfill.METADATA_PRIOR, replacement=backfill.METADATA_CURRENT,
                  scope=backfill.METADATA_SCOPE, decisions=decisions)
    if error == 'duplicate':
        rows[-1] = rows[0]
    elif error == 'extra':
        rows[0]['record_sha'] = 'ee'*32
    elif error == 'mixed':
        rows[0].update(receipt_key='receipt',receipt_line=1)
    elif error == 'missing':
        rows.pop()
    else:
        review[error] = {}
    selection = tmp_path/'selection.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=backfill.SELECTION_SCHEMA),selection)
    with pytest.raises(ValueError):
        backfill._metadata_meetings(base, backfill.METADATA_PRIOR, selection, review, limit=6)

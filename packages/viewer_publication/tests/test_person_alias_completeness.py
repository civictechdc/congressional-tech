"""A historical person can redirect only when its original membership has one supported destination."""
import os

import pyarrow as pa
import pyarrow.parquet as pq
from congress_api.retention.provenance import query
from docspec_client.client import NativeDatasets
from viewer_publication.archive_model import ROOT


def test_partial_person_alias_never_redirects(tmp_path):
    def table(name, rows):
        path = tmp_path / f'{name}.parquet'
        pq.write_table(pa.Table.from_pylist(rows), path)
        return path

    previous = {
        'all-accounted': ['current', 'moved'],
        'explicit-loss': ['current', 'retired'],
        'missing-key': ['current', 'absent'],
        'anonymous-now': ['current', 'personless'],
        'two-candidates': ['current', 'other'],
        'partial-split': ['current', 'other', 'absent'],
    }
    inputs = {
        'entity_people': table('live', [{'person_key': key} for key in ('p1', 'p2')]),
        'prior_people': table('prior', [dict(person_key=key, release_id='r1', witness_keys=wks)
                                       for key, wks in previous.items()]),
        'appearance_records_resolved': table('c', [{'witness_key': wk} for wk in ('current', 'other', 'personless')]),
        'witness_people': table('assignments', [
            dict(witness_key=wk, person_key=pk, decision_id='review', decision_kind='merge')
            for wk, pk in [('current', 'p1'), ('other', 'p2')]
        ]),
        'witness_key_map': table('wmap', [
            dict(old_key='moved', witness_key='current', status='unambiguous', candidate_keys=[]),
            dict(old_key='retired', witness_key=None, status='unresolved', candidate_keys=[]),
            dict(old_key='unused', witness_key=None, status='ambiguous', candidate_keys=['current', 'other']),
        ]),
    }
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        fresh = query(engine, (ROOT / 'model/sql/person-aliases-fresh.sql').read_text(), inputs)
        aliases = {r['old_person_key']: r for r in fresh}
        assert (aliases['all-accounted']['status'], aliases['all-accounted']['person_key']) == ('unambiguous', 'p1')
        assert (aliases['two-candidates']['status'], aliases['two-candidates']['candidate_keys']) == ('ambiguous', ['p1', 'p2'])
        for key in ('explicit-loss', 'missing-key', 'anonymous-now', 'partial-split'):
            row = aliases[key]
            assert (row['status'], row['person_key'], row['kind'], row['candidate_keys']) == (
                'unresolved', None, None, []
            ), key

        seeds = [
            dict(old_person_key='historical-partial', person_key=None, status='ambiguous', kind='split',
                 decision_id='earlier', last_release_id='r0', candidate_keys=['p1', 'explicit-loss']),
            dict(old_person_key='historical-complete', person_key=None, status='ambiguous', kind='split',
                 decision_id='earlier', last_release_id='r0', candidate_keys=['p1', 'all-accounted']),
        ]
        carried = query(engine, (ROOT / 'model/sql/person-aliases.sql').read_text(), dict(
            entity_people=inputs['entity_people'], person_aliases_fresh=table('fresh', fresh),
            base_person_aliases=table('prior_aliases', seeds),
        ))
    aliases = {r['old_person_key']: r for r in carried}
    assert aliases['historical-complete']['status'] == 'unambiguous'
    partial = aliases['historical-partial']
    assert (partial['status'], partial['person_key'], partial['kind'], partial['candidate_keys']) == (
        'unresolved', None, None, []
    )


def test_hidden_superseded_witness_cannot_redirect_its_old_person(tmp_path):
    from congress_api.retention.provenance import json_input, list_of, run_job

    keys = ['winner', 'hidden', 'ordinary', 'restored']
    facts = [dict(witness_key=k, name='Ada Jones', name_key='ada jones', org_key='',
                  member_bioguide_id='A000001', superseded_by=None if k == 'winner' else 'winner')
             for k in keys]
    decisions = [
        dict(decision_id='hide-' + k, action='accepted', kind='hide', witness_key=k)
        for k in ('hidden', 'restored')
    ] + [dict(decision_id='revoke', action='revoked', target_key='hide-restored')]
    inputs = [
        json_input(tmp_path, 'person_decisions', decisions, decision_id='Utf8', action='Utf8', kind='Utf8',
                   witness_key='Utf8', target_key='Utf8'),
        json_input(tmp_path, 'spicy_members', [dict(bioguide_id='A000001')], bioguide_id='Utf8'),
        json_input(tmp_path, 'banking_source_statements', [], author_bioguide_id='Utf8', record_sha='Utf8',
                   page_url='Utf8', source_locator='Utf8'),
        json_input(tmp_path, 'witness_person_facts', facts, **dict.fromkeys((
            'witness_key', 'name', 'name_key', 'org_key', 'member_bioguide_id', 'superseded_by',
            'eff_witness_type', 'middle_norm', 'suffix_norm', 'source', 'record_sha_hex', 'source_locator',
            'page_url'), 'Utf8')),
        json_input(tmp_path, 'prior_people', [
            dict(person_key='old-' + k, release_id='previous', witness_keys=[k]) for k in keys[1:]
        ], person_key='Utf8', release_id='Utf8', witness_keys=list_of('Utf8')),
    ]
    steps = [
        dict(name='witness_people', sql=(ROOT / 'model/sql/witness-people.sql').read_text(), materialize=True),
        dict(name='appearance_records_resolved', sql='SELECT witness_key FROM witness_person_facts'),
        dict(name='entity_people', sql='SELECT DISTINCT person_key FROM witness_people'),
        dict(name='witness_key_map', sql="""SELECT witness_key AS old_key, witness_key, '' AS status,
             make_array(witness_key) AS candidate_keys FROM witness_person_facts WHERE false"""),
        dict(name='aliases', sql=(ROOT / 'model/sql/person-aliases-fresh.sql').read_text()),
    ]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        result = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[],
                         queries=[dict(name='redirects', sql='SELECT old_person_key,status,person_key FROM aliases')])
    assert {r['old_person_key']: (r['status'], r['person_key']) for r in result['redirects']} == {
        'old-hidden': ('unresolved', None),
        'old-ordinary': ('unambiguous', 'A000001'),
        'old-restored': ('unambiguous', 'A000001'),
    }

"""Discover native semantics without a second MCP registry or SQL planner."""
from copy import deepcopy

import pytest

from congressional_explorer_mcp.models import ExplorerError, MAX_BYTES
from congressional_explorer_mcp.release import encoded, prepare
from congressional_explorer_mcp.reader import Reader
from conftest import CURRENT


def test_discovery_uses_producer_definitions_and_stays_bounded(reader):
    info = reader.dataset_info({})
    assert info['relationships_version'] == 1
    assert len(encoded(info)) < MAX_BYTES
    table = reader.dataset_info({'table': 'witnesses'})
    assert table['identity']['fields'] == ['witness_key']
    assert 'witness_submitted_documents' in table['incoming']
    assert 'witness_transcript_documents' in table['outgoing']
    assert reader.dataset_info({'table': 'rosters'})['scope'][0] == (
        'Committee seats cover only the Congresses populated in the pinned upstream committee_assignments snapshot; '
        'congress_start and congress_end bound the published Congresses, and any Congress without roster rows, '
        'including every Congress when both are null, is unavailable, not zero seats')
    assert reader.dataset_info({'relationship': 'roster_committee'})['scope'] == \
        'rosters.congress (Congresses populated in the pinned committee_assignments snapshot)'
    relation = reader.dataset_info({'relationship': 'witness_submitted_documents'})
    assert relation['source']['fields'] == ['witness_keys[]']
    assert 'own document URLs' in relation['meaning']
    assert reader.dataset_info({'relationship': 'witness_transcript_documents'})['source']['fields'] == ['package_id']
    assert reader.dataset_info({'recipe': 'committee_roster'})['parameters'][1]['name'] == 'congress'
    with pytest.raises(ExplorerError, match='Choose one'):
        reader.dataset_info({'table': 'list', 'recipe': 'bill_documents'})
    with pytest.raises(ExplorerError, match='Unknown relationship'):
        reader.dataset_info({'relationship': 'made_up'})


def test_future_relationships_are_visible_without_mcp_changes(reader):
    original = reader.selection['controls']['schema']
    schema = deepcopy(original)
    schema['relationships'].append(dict(id='future_relation', source=dict(table='future_data', fields=['future_field']),
        target=dict(external='future publisher'), meaning='Future metadata authored by the producer'))
    reader.selection['controls']['schema'] = schema
    try:
        assert reader.dataset_info({'relationship': 'future_relation'})['available']
        assert 'future_relation' in reader.dataset_info({'table': 'future_data'})['outgoing']
        schema['relationships'][-1]['target'] = dict(table='unpublished_future_table', fields=['id'])
        assert reader.dataset_info({'relationship': 'future_relation'})['missing_tables'] == ['unpublished_future_table']
        schema['padding'] = 'x' * MAX_BYTES
        with pytest.raises(ExplorerError, match='selector'):
            reader.dataset_info({'table': 'schema'})
    finally:
        reader.selection['controls']['schema'] = original


def test_old_release_does_not_reconstruct_relationships(tmp_path):
    selected = prepare(tmp_path, CURRENT/'manifest.json')
    reader = Reader(selected)
    try:
        info = reader.dataset_info({})
        assert info['relationships_version'] is None
        assert info['relationship_metadata'] == 'not published in this release'
        assert info['relationships'] == [] and info['recipes'] == []
        with pytest.raises(ExplorerError, match='no published relationship metadata'):
            reader.dataset_info({'recipe': 'bill_documents'})
    finally:
        reader.close()


def test_a_member_day_row_reaches_its_member_through_the_recipe(reader):
    recipe = reader.dataset_info({'recipe': 'member_appearances'})
    rows = reader.query_sql({'sql': recipe['sql'], 'parameters': ['A000001']})['rows']
    assert [(r['witness_key'], r['member'], r['match_basis'], r['name_matched']) for r in rows] == [
        ('member-appearance-1', 'Sam Example', 'member_day', True)]


def test_every_recipe_executes_and_has_the_declared_result_grain(reader):
    expected = dict(bill_documents=1, bill_hearing_transcripts=1, hearing_documents=1, hearing_dossier=1,
                    witness_documents=1, witness_transcripts=1, witness_by_any_key=1, member_appearances=1,
                    committee_roster=1, nomination_transcripts=1, bill_votes=1, nomination_votes=1,
                    recording_tracks=1, document_editions=1, meeting_recordings=1, channel_unmatched_videos=1, coverage_counts=1, research_recent_bills=0, research_pending_nominations=0, research_hearings_by_committee=0, research_legislation_by_subject=1, organization_appearances=2,
                    witness_organizations_spicyentities_crosswalk=0)
    doc_recipes = {'bill_documents', 'bill_hearing_transcripts', 'hearing_documents',
                   'witness_documents', 'witness_transcripts', 'nomination_transcripts'}
    for item in reader.dataset_info({})['recipes']:
        recipe = reader.dataset_info({'recipe': item['id']})
        params = [p['example'] for p in recipe['parameters']]
        result = reader.query_sql({'sql': recipe['sql'], 'parameters': params})
        assert not result['truncated']
        assert len(result['rows']) == expected[recipe['id']], (recipe['id'], result['rows'])
        if item['id'] == 'witness_by_any_key':
            earlier = reader.query_sql({'sql': recipe['sql'], 'parameters': ['old-appearance-1']})
            assert [(row['witness_key'], row['old_key'], row['status']) for row in earlier['rows']] == [
                ('appearance-1', 'old-appearance-1', 'unambiguous')]
        if item['id'] in doc_recipes:
            assert 'NOT coalesce(l.hidden,false)' in recipe['sql']
            row = result['rows'][0]
            assert 'link_key' in row and 'title' in row
            assert len(row['link_key']) == 16 and row['link_key'] == row['link_key'].lower()
        if item['id'] == 'meeting_recordings':
            match, = result['rows']
            assert match['video_key'] == 'youtube:abc' and match['recording_key'] is None
        if item['id'] == 'channel_unmatched_videos':
            assert [row['video_key'] for row in result['rows']] == ['youtube:free']
        if item['id'] == 'hearing_dossier':
            dossier = result['rows'][0]
            assert [w['witness_key'] for w in dossier['witnesses']] == ['appearance-1']
            assert [d['filename'] for d in dossier['documents']] == ['Agenda.pdf']
            assert len(dossier['documents'][0]['link_key']) == 16
            assert dossier['recordings'] == []


def test_nested_lists_do_not_multiply_votes_or_document_editions(reader):
    # Two unrelated nested lists must not enter a vote query's FROM clause.
    reader.db.execute('CREATE TEMP VIEW vote_fixture AS SELECT * REPLACE(array_concat(amendments,amendments) AS amendments) FROM bills')
    recipe = reader.dataset_info({'recipe': 'bill_votes'})
    sql = recipe['sql'].replace('FROM bills b', 'FROM vote_fixture b')
    assert len(reader.query_sql({'sql': sql, 'parameters': ['119-hr-1']})['rows']) == 1
    # Several shared keys still mean one other edition.
    reader.db.execute('CREATE TEMP VIEW edition_fixture AS SELECT list_row,filename,document_date,[\'a\',\'b\'] AS version_keys FROM "list" WHERE list_row IN (0,1)')
    recipe = reader.dataset_info({'recipe': 'document_editions'})
    sql = recipe['sql'].replace('"list"', 'edition_fixture')
    assert len(reader.query_sql({'sql': sql, 'parameters': [0]})['rows']) == 1


def test_unknown_version_preserves_sql_and_table_access(reader):
    original = reader.selection['controls']['schema']
    schema = deepcopy(original)
    schema.update(relationships_version=2, relationships={'unknown': 'shape'}, recipes={'also': 'unknown'})
    reader.selection['controls']['schema'] = schema
    try:
        info = reader.dataset_info({})
        assert info['relationship_metadata'] == 'unsupported version'
        assert info['relationships'] == []
        assert reader.dataset_info({'table': 'bills'})['available']
        assert reader.query_sql({'sql': 'SELECT 1 AS value'})['rows'] == [{'value': 1}]
        with pytest.raises(ExplorerError, match='unsupported relationship metadata version'):
            reader.dataset_info({'relationship': 'document_meetings'})
    finally:
        reader.selection['controls']['schema'] = original


def test_transcript_participation_does_not_claim_submitted_documents(reader):
    transcript = reader.dataset_info({'recipe': 'witness_transcripts'})
    submitted = reader.dataset_info({'recipe': 'witness_documents'})
    assert reader.query_sql({'sql': transcript['sql'], 'parameters': ['appearance-2']})['rows'][0]['filename'] == 'Hearing excerpt.pdf'
    assert reader.query_sql({'sql': submitted['sql'], 'parameters': ['appearance-2']})['rows'] == []
    assert reader.query_sql({'sql': submitted['sql'], 'parameters': ['appearance-1']})['rows'][0]['filename'] == 'Agenda.pdf'
    # appearance-1 has no package_id; the MODS row it supersedes carries the transcript's package.
    via_superseded = reader.query_sql({'sql': transcript['sql'], 'parameters': ['appearance-1']})['rows']
    assert [(r['witness_key'], r['filename']) for r in via_superseded] == [('appearance-1', 'Hearing excerpt.pdf')]
    assert reader.query_sql({'sql': transcript['sql'], 'parameters': ['mods-appearance-1']})['rows'][0]['filename'] == 'Hearing excerpt.pdf'
    assert reader.query_sql({'sql': transcript['sql'], 'parameters': ['0001497931f99cd1']})['rows'] == []


def test_missing_published_table_is_unavailable_not_empty(tmp_path, phase2):
    import shutil
    from conftest import manifest
    root = tmp_path/'sparse'
    shutil.copytree(phase2.parent, root)
    (root/'witnesses.parquet').unlink()
    selection = prepare(tmp_path/'selected', manifest(root))
    reader = Reader(selection)
    try:
        assert not reader.dataset_info({'table': 'witnesses'})['available']
        assert reader.dataset_info({'relationship': 'witness_submitted_documents'})['missing_tables'] == ['witnesses']
        assert not reader.dataset_info({'recipe': 'witness_documents'})['available']
        assert reader.dataset_info({'recipe': 'bill_documents'})['available']
    finally:
        reader.close()


def test_bill_transcripts_deduplicate_paths_and_keep_supporting_meetings(tmp_path, linked_transcripts):
    reader = Reader(prepare(tmp_path, linked_transcripts))
    try:
        recipe = reader.dataset_info({'recipe': 'bill_hearing_transcripts'})
        assert recipe['available']
        assert 'bill_hearing_transcripts' in reader.dataset_info({'table': 'meetings'})['recipes']
        result = reader.query_sql({'sql': recipe['sql'], 'parameters': ['119-hr-1']})
        assert [(r['list_row'], r['meeting_ids']) for r in result['rows']] == [(1, [118001, 118002]), (2, [118001])]
        assert not result['truncated']
        assert reader.search_documents({'measure_key': '119-hr-1', 'document_kind': 'published-hearing'})['rows'] == []
        assert reader.query_sql({'sql': recipe['sql'], 'parameters': ['119-hr-999']})['rows'] == []
        limited = reader.query_sql({'sql': recipe['sql'], 'parameters': ['119-hr-1'], 'limit': 1})
        assert limited['truncated'] and limited['rows'] == result['rows'][:1]
        reader.db.execute('CREATE TEMP VIEW oversized_titles AS SELECT * REPLACE(repeat(\'x\',140000) AS title) FROM "list"')
        with pytest.raises(ExplorerError, match='128 KiB'):
            reader.query_sql({'sql': recipe['sql'].replace('"list"', 'oversized_titles'), 'parameters': ['119-hr-1']})
    finally:
        reader.close()


def test_bill_transcript_recipe_missing_meetings_is_unavailable(tmp_path, linked_transcripts):
    import shutil
    import duckdb
    from conftest import manifest
    root = tmp_path / 'sparse'
    shutil.copytree(linked_transcripts.parent, root)
    (root / 'meetings.parquet').unlink()
    reader = Reader(prepare(tmp_path / 'selected', manifest(root)))
    try:
        recipe = reader.dataset_info({'recipe': 'bill_hearing_transcripts'})
        assert not recipe['available'] and recipe['missing_tables'] == ['meetings']
        with pytest.raises(duckdb.Error, match='meetings'):
            reader.query_sql({'sql': recipe['sql'], 'parameters': ['119-hr-1']})
        assert reader.dataset_info({'recipe': 'bill_documents'})['available']
    finally:
        reader.close()


def test_dataset_info_returns_descriptions_for_every_published_dataset_and_nested_field(reader):
    """ct-fb29: get_dataset_info returns plain descriptions for every published dataset and nested field."""
    import json
    from pathlib import Path

    def split_parts(text):
        depth, start = 0, 0
        for index, character in enumerate(text):
            if character == '<':
                depth += 1
            elif character == '>':
                depth -= 1
            elif character == ',' and depth == 0:
                yield text[start:index]
                start = index + 1
        yield text[start:]

    def nested_paths(table):
        out = []

        def visit(path, kind):
            if '.' in path or '[]' in path:
                out.append(path)
            if kind.startswith('list<'):
                visit(path + '[]', kind[5:-1])
            elif kind.startswith('struct<'):
                for field in split_parts(kind[7:-1]):
                    name, child = field.strip().split(' ', 1)
                    visit(path + '.' + name, child)

        for column in table['columns'] + table.get('virtual_columns', []):
            visit(column['name'], column['type'])
        return out

    repo = Path(__file__).resolve().parents[3]
    registry = json.loads((repo / 'model/registries/release-schema.json').read_text())
    expected_nested = {t['name'].removesuffix('.parquet'): nested_paths(t) for t in registry['files']}

    summary = reader.dataset_info({})
    assert summary['tables']
    for name, table_entry in summary['tables'].items():
        if name in expected_nested:
            assert isinstance(table_entry.get('description'), str) and table_entry['description'].strip(), name
        else:
            assert table_entry.get('description') is None, name

    for item in registry['files']:
        name = item['name'].removesuffix('.parquet')
        focused = reader.dataset_info({'table': name})
        assert isinstance(focused.get('description'), str) and focused['description'].strip(), name
        assert focused['description'] == item['description']
        assert all(isinstance(col.get('meaning'), str) and col['meaning'].strip() for col in focused['meanings']), name
        for nested_path in expected_nested[name]:
            assert isinstance(focused['notes'].get(nested_path), str) and focused['notes'][nested_path].strip(), f'{name}.{nested_path}'


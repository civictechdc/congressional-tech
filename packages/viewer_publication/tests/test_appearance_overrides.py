"""Tests for declarative appearance overrides and effective-appearance-records.sql."""
import json
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.lake import appearance_records as ar, tables
from congress_api.retention.provenance import parquet_output, run_job
from docspec_client.client import NativeDatasets
from viewer_publication.appearance_overrides import (
    DEFAULT_REGISTRY_PATH,
    appearance_override_inputs,
    effective_appearance_step,
    empty_appearance_override_input,
    load_appearance_overrides,
    validate_appearance_overrides,
)
from viewer_publication.archive_model import (
    APPEARANCE_RECORD_FIELDS,
    ROOT,
    prepare_model_inputs,
    registry_inputs,
)
from viewer_publication.archive_model_profile import _definition_hashes

HELD_UNSAFE_WITNESS_KEYS = frozenset({
    '381f94d48c6b66a3',
    'dddd62258658d749',
    '4551eac432f86f47',
    '5d0839f1a358d9a7',
    '787d274561b52463',
    '6516949ffc1421bc',
    '83d653e82f4fadc4',
    '817d4f8315328fef',
})


def _row(source_locator, *, name=None, name_key=None, position=None, organization=None,
         rank=None, credentials=None, honorific=None, panel=None, panel_order=None,
         display_order=None, witness_type=None, testified=None, document_links=None):
    return dict(
        source_locator=source_locator,
        name_key=name_key,
        name=name,
        honorific=honorific,
        given=None,
        middle=None,
        family=None,
        suffix=None,
        position=position,
        organization=organization,
        on_behalf_of=None,
        location=None,
        panel=panel,
        panel_order=panel_order,
        display_order=display_order,
        witness_type=witness_type,
        testified=testified,
        bioguide_id=None,
        document_links=list(document_links or []),
        rank=rank,
        credentials=credentials,
    )


def _override(override_id='ov-1', *, source='mods', package_id='CHRG-118hhrg1',
              record_sha='a' * 64, base_locator='mods:witness[1]', raw_line_sha256='1' * 64,
              status='active', action='replace_rows', rows=None,
              reason='Fixture reason', evidence_ref='fixture:1'):
    return dict(
        override_id=override_id,
        source=source,
        package_id=package_id,
        record_sha=record_sha,
        base_locator=base_locator,
        raw_line_sha256=raw_line_sha256,
        status=status,
        action=action,
        rows=[_row(base_locator, name='Alice')] if rows is None else rows,
        reason=reason,
        evidence_ref=evidence_ref,
    )


def test_validator_accepts_valid_actions_and_rejects_malformed_entries():
    doc = dict(version=1, overrides=[
        _override('ov-patch', action='patch_fields', base_locator='mods:witness[1]',
                  rows=[_row('mods:witness[1]', position='Director')]),
        _override('ov-split', action='replace_rows', base_locator='mods:witness[2]',
                  rows=[
                      _row('mods:witness[2]', name='First'),
                      _row('mods:witness[2]/part[2]', name='Second'),
                  ]),
        _override('ov-suppress', action='suppress', base_locator='mods:witness[3]', rows=[]),
    ])
    validated = validate_appearance_overrides(doc)
    assert len(validated) == 3

    cases = [
        dict(version=2, overrides=[]),
        dict(version=1, overrides=[], extra=True),
        dict(version=1, overrides=[_override(record_sha='A' * 64)]),
        dict(version=1, overrides=[_override(record_sha='abc')]),
        dict(version=1, overrides=[_override(raw_line_sha256='not-a-sha')]),
        dict(version=1, overrides=[_override(source='unknown')]),
        dict(version=1, overrides=[_override(status='draft')]),
        dict(version=1, overrides=[_override(action='delete')]),
        dict(version=1, overrides=[_override(action='suppress', rows=[_row('mods:witness[1]')])]),
        dict(version=1, overrides=[_override(action='patch_fields', rows=[])]),
        dict(version=1, overrides=[_override(action='patch_fields', rows=[
            _row('mods:witness[1]'), _row('mods:witness[1]/part[2]')])]),
        dict(version=1, overrides=[_override(action='patch_fields', rows=[_row('mods:witness[2]')])]),
        dict(version=1, overrides=[_override(action='replace_rows', rows=[])]),
        dict(version=1, overrides=[_override(action='replace_rows', rows=[
            _row('mods:witness[1]'), _row('mods:witness[99]')])]),
        dict(version=1, overrides=[_override('dup'), _override('dup', base_locator='mods:witness[2]')]),
        dict(version=1, overrides=[_override('id-1'), _override('id-2')]),
        dict(version=1, overrides=[_override(rows=[_row('mods:witness[1]', display_order=True)])]),
    ]
    for bad in cases:
        with pytest.raises(ValueError):
            validate_appearance_overrides(bad)


def test_registry_file_validates_holds_all_unsafe_entries_and_is_hashed(tmp_path):
    raw_doc = json.loads((ROOT / DEFAULT_REGISTRY_PATH).read_text())
    assert raw_doc['version'] == 1
    rows = load_appearance_overrides(root=ROOT)
    assert len(rows) == 80
    held = [row for row in rows if row['status'] == 'held_pending_identity_review']
    active = [row for row in rows if row['status'] == 'active']
    assert len(held) == 8
    assert len(active) == 72
    held_keys = set()
    for row in held:
        for key in HELD_UNSAFE_WITNESS_KEYS:
            if key in row['reason'] and key in row['evidence_ref']:
                held_keys.add(key)
    assert held_keys == HELD_UNSAFE_WITNESS_KEYS

    inputs = registry_inputs(tmp_path / 'registries', root=ROOT)
    assert any(item['name'] == 'appearance_overrides' for item in inputs)
    hashes = _definition_hashes(ROOT)
    assert DEFAULT_REGISTRY_PATH.as_posix() in hashes
    assert 'model/sql/effective-appearance-records.sql' in hashes


def test_effective_appearance_records_on_real_iceberg_table(tmp_path):
    sha_mixed = 'a' * 64
    sha_all_sup = 'b' * 64
    sha_empty = 'c' * 64
    sha_pass = 'd' * 64
    sha_held = 'e' * 64
    sha_split_only = 'f' * 64
    sha_patch_only = '0' * 64

    seed_rows = [
        dict(
            record_sha=sha_mixed, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=100, package_id='CHRG-118hhrg100', declared_base=None,
            collection_state='present',
            appearances=[
                _row('mods:witness[1]', name='Alice Old', name_key='alice old', position='Old Pos',
                     organization='Old Org', panel='Panel 1', panel_order=1, display_order=1,
                     document_links=['https://example.com/alice.pdf']),
                _row('mods:witness[2]', name='Bob; Carol', name_key='bob carol', display_order=2),
                _row('mods:witness[3]', name='Drop Me', name_key='drop me', display_order=3),
                _row('mods:witness[4]', name='Keep Me', name_key='keep me', organization='Keep Org',
                     display_order=4),
            ],
            held_dates=['2024-01-01'], title='Mixed', created=None, committees=[], committee_members=[],
        ),
        dict(
            record_sha=sha_all_sup, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=101, package_id='CHRG-118hhrg101', declared_base=None,
            collection_state='present',
            appearances=[_row('mods:witness[1]', name='Only Row', name_key='only row', display_order=1)],
            held_dates=[], title='All Suppressed', created=None, committees=[], committee_members=[],
        ),
        dict(
            record_sha=sha_empty, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=102, package_id='CHRG-118hhrg102', declared_base=None,
            collection_state='empty', appearances=[],
            held_dates=[], title='Already Empty', created=None, committees=[], committee_members=[],
        ),
        dict(
            record_sha=sha_pass, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=103, package_id='CHRG-118hhrg103', declared_base=None,
            collection_state='present',
            appearances=[_row('mods:witness[1]', name='Untouched Person', name_key='untouched person',
                              organization='Org U', credentials='Ph.D.', display_order=1,
                              document_links=['https://example.com/u.pdf'])],
            held_dates=[], title='Passthrough', created=None, committees=[], committee_members=[],
        ),
        dict(
            record_sha=sha_held, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=104, package_id='CHRG-118hhrg104', declared_base=None,
            collection_state='present',
            appearances=[_row('mods:witness[1]', name='Held Person', name_key='held person',
                              organization='Original Org', display_order=1)],
            held_dates=[], title='Held', created=None, committees=[], committee_members=[],
        ),
        dict(
            record_sha=sha_split_only, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=105, package_id='CHRG-118hhrg105', declared_base=None,
            collection_state='present',
            appearances=[
                _row('mods:witness[1]', name='First Witness', name_key='first witness', display_order=1),
                _row('mods:witness[2]', name='Split A; Split B', name_key='split a split b', display_order=2),
                _row('mods:witness[3]', name='Third Witness', name_key='third witness', display_order=3),
            ],
            held_dates=[], title='Split Only', created=None, committees=[], committee_members=[],
        ),
        dict(
            record_sha=sha_patch_only, parser_version='v1', status='completed', error_type=None,
            source='mods', event_id=106, package_id='CHRG-118hhrg106', declared_base=None,
            collection_state='present',
            appearances=[_row('mods:witness[1]', name='Solo Old', name_key='solo old', display_order=10)],
            held_dates=[], title='Patch Only', created=None, committees=[], committee_members=[],
        ),
    ]
    pq.write_table(ar.table(seed_rows), tmp_path / 'seed.parquet')

    overrides_doc = dict(version=1, overrides=[
        _override('ov-patch', package_id='CHRG-118hhrg100', record_sha=sha_mixed,
                  base_locator='mods:witness[1]', action='patch_fields',
                  rows=[_row('mods:witness[1]', name='Alice New', name_key='alice new', position='New Pos')]),
        _override('ov-split', package_id='CHRG-118hhrg100', record_sha=sha_mixed,
                  base_locator='mods:witness[2]', action='replace_rows',
                  rows=[
                      _row('mods:witness[2]', name='Bob', name_key='bob', organization='Agency B',
                           display_order=2, rank='Gen.'),
                      _row('mods:witness[2]/part[2]', name='Carol', name_key='carol', organization='Agency C',
                           display_order=3, document_links=['https://example.com/carol.pdf']),
                  ]),
        _override('ov-sup-one', package_id='CHRG-118hhrg100', record_sha=sha_mixed,
                  base_locator='mods:witness[3]', action='suppress', rows=[]),
        _override('ov-sup-all', package_id='CHRG-118hhrg101', record_sha=sha_all_sup,
                  base_locator='mods:witness[1]', action='suppress', rows=[]),
        _override('ov-held', package_id='CHRG-118hhrg104', record_sha=sha_held,
                  base_locator='mods:witness[1]', status='held_pending_identity_review',
                  action='replace_rows',
                  rows=[_row('mods:witness[1]', name='Must Not Appear', organization='Wrong Org', display_order=1)]),
        _override('ov-split-only', package_id='CHRG-118hhrg105', record_sha=sha_split_only,
                  base_locator='mods:witness[2]', action='replace_rows',
                  rows=[
                      _row('mods:witness[2]', name='Split A', name_key='split a', display_order=2),
                      _row('mods:witness[2]/part[2]', name='Split B', name_key='split b', display_order=3),
                  ]),
        _override('ov-patch-only', package_id='CHRG-118hhrg106', record_sha=sha_patch_only,
                  base_locator='mods:witness[1]', action='patch_fields',
                  rows=[_row('mods:witness[1]', name='Solo New', name_key='solo new')]),
    ])

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        ref = dict(namespace=['archive'], name='appearance_records')
        tables.create_table(
            engine=engine, work=tmp_path / 'create', catalog_root=tmp_path / 'catalog', table=ref,
            schema=tables.load_schema('appearance_records'), location=tmp_path / 'lake-app',
            create_namespace=True,
        )
        tables.append_rows(
            tmp_path / 'seed.parquet', engine=engine, work=tmp_path / 'append',
            catalog_root=tmp_path / 'catalog', table=ref,
            keys=('record_sha', 'source', 'parser_version'), definition='test-appearance-overrides',
        )
        pins = tables.resolve_tables(
            engine=engine, work=tmp_path / 'resolve', catalog_root=tmp_path / 'catalog',
            tables={'appearance_records': ref},
        )
        app_input = dict(pins['appearance_records'], name='appearance_records', kind='native_table')
        ov_input = appearance_override_inputs(tmp_path / 'ov', overrides_doc)
        eff_step = effective_appearance_step(root=ROOT, has_rank_credentials=True)

        # Verify downstream ordinal and v3_key stability for untouched records and exact values for overridden ones.
        key_sql = """
        SELECT r.record_sha_hex, r.source,
            unnest(range(0, cast(array_length(r.appearances) AS BIGINT))) AS ordinal,
            unnest(r.appearances)['source_locator'] AS source_locator,
            unnest(r.appearances)['name'] AS name,
            unnest(r.appearances)['organization'] AS organization,
            unnest(r.appearances)['position'] AS position,
            substr(encode(sha256(json_array(
                'witness-appearance-v3', coalesce('package:'||r.package_id, ''), r.source, coalesce(r.package_id, ''),
                coalesce(trim(regexp_replace(lower(unnest(r.appearances)['name']), '[^\\p{L}\\p{N}]+', ' ', 'g')), ''),
                coalesce(trim(regexp_replace(lower(unnest(r.appearances)['organization']), '[^\\p{L}\\p{N}]+', ' ', 'g')), ''),
                coalesce(trim(regexp_replace(lower(unnest(r.appearances)['position']), '[^\\p{L}\\p{N}]+', ' ', 'g')), ''),
                1
            )), 'hex'), 1, 16) AS v3_key
        FROM {table} r
        WHERE r.appearances IS NOT NULL AND coalesce(array_length(r.appearances), 0) > 0
        """
        result = run_job(
            tmp_path / 'job', engine,
            inputs=[app_input, ov_input],
            steps=[
                dict(
                    name='selected_appearance_records_raw',
                    sql=(
                        "SELECT lower(encode(record_sha,'hex')) AS record_sha_hex, parser_version, status, "
                        "error_type, source, event_id, package_id, declared_base, collection_state, "
                        "cast(NULL AS VARCHAR) AS context_url, held_dates, title, created, committees, "
                        "committee_members, appearances FROM appearance_records"
                    ),
                    materialize=True,
                ),
                eff_step,
            ],
            outputs=[
                parquet_output(tmp_path / 'job', 'effective', 'SELECT * FROM selected_appearance_records',
                               ['record_sha_hex', 'source']),
                parquet_output(tmp_path / 'job', 'keys_raw', key_sql.replace('{table}', 'selected_appearance_records_raw'),
                               ['record_sha_hex', 'source', 'ordinal']),
                parquet_output(tmp_path / 'job', 'keys_eff', key_sql.replace('{table}', 'selected_appearance_records'),
                               ['record_sha_hex', 'source', 'ordinal']),
            ],
            queries=[dict(name='explain', sql='EXPLAIN SELECT * FROM selected_appearance_records')],
        )
        assert [r['plan'] for r in result['explain'] if r['plan_type'] == 'physical_plan_error'] == []

    by_sha = {r['record_sha_hex']: r for r in pq.read_table(tmp_path / 'job/effective.parquet').to_pylist()}
    assert set(by_sha) == {sha_mixed, sha_all_sup, sha_empty, sha_pass, sha_held, sha_split_only, sha_patch_only}

    mixed_apps = by_sha[sha_mixed]['appearances']
    assert [(a['source_locator'], a['name'], a['position'], a['organization'], a['rank'], a['document_links'])
            for a in mixed_apps] == [
        ('mods:witness[1]', 'Alice New', 'New Pos', 'Old Org', None, ['https://example.com/alice.pdf']),
        ('mods:witness[2]', 'Bob', None, 'Agency B', 'Gen.', []),
        ('mods:witness[2]/part[2]', 'Carol', None, 'Agency C', None, ['https://example.com/carol.pdf']),
        ('mods:witness[4]', 'Keep Me', None, 'Keep Org', None, []),
    ]
    assert mixed_apps[0]['panel'] == 'Panel 1'
    assert mixed_apps[0]['panel_order'] == 1
    assert [a['display_order'] for a in mixed_apps] == [1, 2, 3, 4]
    assert by_sha[sha_mixed]['collection_state'] == 'present'

    # Split override renumbers display_order so witness[2]/part[2] never collides or interleaves with witness[3].
    split_apps = sorted(by_sha[sha_split_only]['appearances'], key=lambda a: (a['panel_order'] or 0, a['display_order']))
    assert [(a['source_locator'], a['name'], a['display_order']) for a in split_apps] == [
        ('mods:witness[1]', 'First Witness', 1),
        ('mods:witness[2]', 'Split A', 2),
        ('mods:witness[2]/part[2]', 'Split B', 3),
        ('mods:witness[3]', 'Third Witness', 4),
    ]

    # Single-row patch without split/suppress keeps its original display_order intact.
    assert [(a['source_locator'], a['name'], a['display_order']) for a in by_sha[sha_patch_only]['appearances']] == [
        ('mods:witness[1]', 'Solo New', 10),
    ]

    # All-suppressed keeps parent row with typed empty list and updates collection_state.
    assert by_sha[sha_all_sup]['appearances'] == []
    assert by_sha[sha_all_sup]['collection_state'] == 'empty'

    # Already empty record stays intact.
    assert by_sha[sha_empty]['appearances'] == []
    assert by_sha[sha_empty]['collection_state'] == 'empty'

    # Held entry never modifies row.
    assert by_sha[sha_held]['appearances'][0]['name'] == 'Held Person'
    assert by_sha[sha_held]['appearances'][0]['organization'] == 'Original Org'

    # Untouched records keep exact (record_sha_hex, source, ordinal, source_locator, v3_key).
    raw_keys = {(r['record_sha_hex'], r['ordinal']): r for r in pq.read_table(tmp_path / 'job/keys_raw.parquet').to_pylist()}
    eff_keys = {(r['record_sha_hex'], r['ordinal']): r for r in pq.read_table(tmp_path / 'job/keys_eff.parquet').to_pylist()}
    for untouched_sha in (sha_pass, sha_held):
        assert eff_keys[(untouched_sha, 0)] == raw_keys[(untouched_sha, 0)]
    assert [eff_keys[(sha_mixed, i)]['source_locator'] for i in range(4)] == [
        'mods:witness[1]', 'mods:witness[2]', 'mods:witness[2]/part[2]', 'mods:witness[4]'
    ]


def test_effective_appearance_records_legacy_schema_without_rank_credentials(tmp_path):
    legacy_struct = pa.struct([
        ('source_locator', pa.string()), ('name_key', pa.string()), ('name', pa.string()),
        ('honorific', pa.string()), ('given', pa.string()), ('middle', pa.string()),
        ('family', pa.string()), ('suffix', pa.string()), ('position', pa.string()),
        ('organization', pa.string()), ('on_behalf_of', pa.string()), ('location', pa.string()),
        ('panel', pa.string()), ('panel_order', pa.int32()), ('display_order', pa.int32()),
        ('witness_type', pa.string()), ('testified', pa.bool_()), ('bioguide_id', pa.string()),
        ('document_links', pa.list_(pa.string())),
    ])
    sha_patch = '1' * 64
    sha_pass = '2' * 64
    sha_sup = '3' * 64

    def leg_row(loc, name, org=None, pos=None):
        return dict(
            source_locator=loc, name_key=name.lower(), name=name, honorific=None, given=None,
            middle=None, family=None, suffix=None, position=pos, organization=org, on_behalf_of=None,
            location=None, panel=None, panel_order=None, display_order=1, witness_type=None,
            testified=None, bioguide_id=None, document_links=[],
        )

    legacy_path = tmp_path / 'legacy.parquet'
    pq.write_table(
        pa.table({
            'record_sha_hex': [sha_patch, sha_pass, sha_sup],
            'parser_version': ['legacy', 'legacy', 'legacy'],
            'status': ['completed', 'completed', 'completed'],
            'error_type': pa.array([None, None, None], type=pa.string()),
            'source': ['mods', 'mods', 'mods'],
            'event_id': pa.array([None, None, None], type=pa.int64()),
            'package_id': ['CHRG-100hhrg1', 'CHRG-100hhrg2', 'CHRG-100hhrg3'],
            'declared_base': pa.array([None, None, None], type=pa.string()),
            'collection_state': ['present', 'present', 'present'],
            'context_url': pa.array([None, None, None], type=pa.string()),
            'appearances': pa.array([
                [leg_row('mods:witness[1]', 'Jane Old', 'Old Org', 'Old Pos')],
                [leg_row('mods:witness[1]', 'Untouched Legacy', 'Org L')],
                [leg_row('mods:witness[1]', 'Remove Me')],
            ], type=pa.list_(legacy_struct)),
        }),
        legacy_path,
    )
    overrides_doc = dict(version=1, overrides=[
        _override('leg-patch', record_sha=sha_patch, action='patch_fields',
                  rows=[_row('mods:witness[1]', name='Jane New', position='New Pos')]),
        _override('leg-sup', record_sha=sha_sup, action='suppress', rows=[]),
    ])

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        ov_input = appearance_override_inputs(tmp_path / 'ov', overrides_doc)
        empty_input = empty_appearance_override_input(tmp_path / 'ov-empty')
        step = effective_appearance_step(root=ROOT, has_rank_credentials=False)
        run_job(
            tmp_path / 'job', engine,
            inputs=[dict(name='selected_appearance_records_raw', kind='parquet', path=str(legacy_path)), ov_input],
            steps=[step],
            outputs=[parquet_output(tmp_path / 'job', 'effective', 'SELECT * FROM selected_appearance_records',
                                    ['record_sha_hex', 'source'])],
        )
        run_job(
            tmp_path / 'job-empty', engine,
            inputs=[dict(name='selected_appearance_records_raw', kind='parquet', path=str(legacy_path)), empty_input],
            steps=[step],
            outputs=[parquet_output(tmp_path / 'job-empty', 'effective', 'SELECT * FROM selected_appearance_records',
                                    ['record_sha_hex', 'source'])],
        )

    eff = pq.read_table(tmp_path / 'job/effective.parquet')
    elem_names = [f.name for f in eff.schema.field('appearances').type.value_type]
    assert 'rank' not in elem_names and 'credentials' not in elem_names
    by_sha = {r['record_sha_hex']: r for r in eff.to_pylist()}
    assert by_sha[sha_patch]['appearances'][0]['name'] == 'Jane New'
    assert by_sha[sha_patch]['appearances'][0]['organization'] == 'Old Org'
    assert by_sha[sha_patch]['appearances'][0]['position'] == 'New Pos'
    assert by_sha[sha_pass]['appearances'][0]['name'] == 'Untouched Legacy'
    assert by_sha[sha_sup]['appearances'] == []
    assert by_sha[sha_sup]['collection_state'] == 'empty'

    empty_by_sha = {r['record_sha_hex']: r for r in pq.read_table(tmp_path / 'job-empty/effective.parquet').to_pylist()}
    assert empty_by_sha[sha_patch]['appearances'][0]['name'] == 'Jane Old'


def test_prepare_model_inputs_python_list_applies_override_with_aligned_struct_order(tmp_path):
    from archive_job_fixture import real_model_spec, spicy_input
    from congress_api.lake import meeting_records

    lake_schema = json.loads((ROOT / 'model/lake/appearance-records.schema.json').read_text())
    lake_elem_fields = [f['name'] for f in next(f for f in lake_schema['fields'] if f['name'] == 'appearances')['type']['element']['fields']]
    model_elem_fields = [f['name'] for f in APPEARANCE_RECORD_FIELDS['appearances']['List']['data_type']['Struct']]
    assert model_elem_fields == lake_elem_fields
    assert model_elem_fields[-2:] == ['rank', 'credentials']

    value, _digest, _html = real_model_spec(tmp_path)
    empty = {}
    for name in ('captures', 'readings', 'filename_readings'):
        empty[name] = tmp_path / f'empty-{name}.parquet'
        pq.write_table(pq.read_schema(value[name]['path']).empty_table(), empty[name])

    # Real active split override from model/registries/appearance-overrides.json (CHRG-106shrg73433 witness[7]).
    target_sha = '3a1371a2bb4f19d3b7d9301421e237005a2442475b4acfbb5e1381c57580c600'
    py_records = [dict(
        record_sha=target_sha,
        parser_version=ar.current_versions()['mods'],
        status='completed',
        source='mods',
        package_id='CHRG-106shrg73433',
        collection_state='present',
        appearances=[
            _row(f'mods:witness[{i}]', name=f'Witness {i}', name_key=f'witness {i}', display_order=i)
            for i in range(1, 9)
        ],
    )]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        prepared = prepare_model_inputs(
            **empty,
            parser_versions=dict(
                value['parser_versions'],
                meeting_records=meeting_records.current_versions(),
                appearance_records=ar.current_versions(),
            ),
            catalog_version=value['catalog_version'],
            engine=engine,
            scratch=tmp_path / 'prepared',
            meeting_records=[],
            appearance_records=py_records,
            spicy_regs=spicy_input(),
            include_entities=True,
        )
        steps = [
            s for s in prepared['prelude']
            if s['name'] in ('selected_appearance_records_raw', 'selected_appearance_records')
        ]
        assert [s['name'] for s in steps] == ['selected_appearance_records_raw', 'selected_appearance_records']
        needed = {'appearance_records_input', 'appearance_overrides', 'parser_versions'}
        inputs = [item for item in prepared['inputs'] if item['name'] in needed]
        run_job(
            tmp_path / 'job',
            engine,
            inputs=inputs,
            steps=steps,
            outputs=[parquet_output(tmp_path / 'job', 'effective', 'SELECT * FROM selected_appearance_records',
                                    ['record_sha_hex', 'source'])],
        )

    [rec] = pq.read_table(tmp_path / 'job/effective.parquet').to_pylist()
    assert rec['record_sha_hex'] == target_sha
    assert [(a['source_locator'], a['name'], a['display_order']) for a in rec['appearances'][5:]] == [
        ('mods:witness[6]', 'Witness 6', 6),
        ('mods:witness[7]', 'Kenneth Wykle', 7),
        ('mods:witness[7]/part[2]', 'Peter "Jack" Basso Jr.', 8),
        ('mods:witness[8]', 'Witness 8', 9),
    ]

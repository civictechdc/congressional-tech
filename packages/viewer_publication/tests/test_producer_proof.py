"""Gate 5: every pinned derived row names a current or compatible producer version."""
import json
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from archive_job_fixture import real_model_spec
from docspec_client.client import NativeDatasets
from viewer_publication.producer_proof import require_producers

from congress_api.lake import captures as _captures

CURRENT = _captures.current_version()  # the producer record's commit must compute it


def with_mapping(spec, tmp_path, values):
    """Staged captures carry e1's mapping_version; replace it with the values under test."""
    table = pq.read_table(spec['captures']['path'])
    rows = table.num_rows
    column = pa.array((values * rows)[:rows], pa.string())
    index = table.schema.get_field_index('mapping_version')
    path = tmp_path / 'captures-mapped.parquet'
    pq.write_table(table.set_column(index, pa.field('mapping_version', pa.string()), column), path)
    return dict(spec, captures=dict(kind='parquet', path=str(path)))


def without_mapping(spec, tmp_path):
    """The v21 shape: captures written with no mapping_version column at all."""
    table = pq.read_table(spec['captures']['path'])
    path = tmp_path / 'captures-unmapped.parquet'
    pq.write_table(table.drop_columns(['mapping_version']), path)
    return dict(spec, captures=dict(kind='parquet', path=str(path)))


JOB = 'packages/congress_api/src/congress_api/lake/daily.py'  # registered for every table


def head():
    import subprocess
    return subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True,
                          cwd=os.path.dirname(__file__)).stdout.strip()


def records_for(spec, **override):
    return {name: dict(dict(version=1, input=name, selector=spec[name], job=JOB, commit=head()), **override)
            for name in ('captures', 'readings', 'filename_readings') if spec.get(name) is not None}


def run(spec, tmp_path, name, records=None):
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        return require_producers(spec, engine=engine, work=tmp_path / name, mapping_current=CURRENT,
                                 records=records_for(spec) if records is None else records)


@pytest.fixture(scope='module')
def spec(tmp_path_factory):
    return real_model_spec(tmp_path_factory.mktemp('producer'))[0]


def test_valid_record_passes(spec, tmp_path):
    report = run(with_mapping(spec, tmp_path, [CURRENT]), tmp_path, 'ok')
    assert report['captures__mapping_version_null'] == 0 and report['captures__mapping_version_unknown'] == 0
    assert report['readings__parser_version_null'] == 0 and report['readings__other_versions_retained'] == 0


@pytest.mark.parametrize('value,rule', [(None, 'captures.mapping_version is NULL'),
                                         ('u' * 64, 'neither the current mapping nor registered compatible')])
def test_null_or_unknown_mapping_refuses_and_names_the_rule(spec, tmp_path, value, rule):
    with pytest.raises(ValueError, match=rule):
        run(with_mapping(spec, tmp_path, [value]), tmp_path, 'bad')


def test_captures_without_the_column_refuse(spec, tmp_path):
    """The v21 captures, written by an unrecorded pyarrow writer, have no mapping_version."""
    with pytest.raises(ValueError, match='captures has no mapping_version column'):
        run(without_mapping(spec, tmp_path), tmp_path, 'absent')


def test_staged_captures_carry_the_current_mapping(spec, tmp_path):
    """Cluster e1's captures stage writes mapping_version; unmodified rows pass the row rule."""
    report = run(spec, tmp_path, 'staged')
    assert report['captures__mapping_version_null'] == 0 and report['captures__mapping_version_unknown'] == 0


def test_registered_compatible_mapping_passes(spec, tmp_path, monkeypatch):
    import viewer_publication.producer_proof as module
    registry = tmp_path / 'compatible.json'
    registry.write_text(json.dumps(dict(version=1, entries=[dict(parser='captures', version='o' * 64, current=CURRENT)])))
    monkeypatch.setattr(module, 'REGISTRY', registry)
    monkeypatch.setattr(module.compatible, '__kwdefaults__', {'registry': registry})
    run(with_mapping(spec, tmp_path, [CURRENT, 'o' * 64]), tmp_path, 'compatible')


def test_null_reading_version_refuses_and_old_versions_are_only_reported(spec, tmp_path):
    readings = pq.read_table(spec['readings']['path'])
    rows = readings.to_pylist()
    old = dict(rows[0], parser_version='0' * 64)
    path = tmp_path / 'readings-history.parquet'
    pq.write_table(pa.Table.from_pylist(rows + [old], schema=readings.schema), path)
    mapped = with_mapping(spec, tmp_path, [CURRENT])
    report = run(dict(mapped, readings=dict(kind='parquet', path=str(path))), tmp_path, 'history')
    assert report['readings__other_versions_retained'] == 1
    nulls = readings.schema.set(readings.schema.get_field_index('parser_version'), pa.field('parser_version', pa.string()))
    path = tmp_path / 'readings-null.parquet'
    pq.write_table(pa.Table.from_pylist(rows + [dict(rows[0], parser_version=None)], schema=nulls), path)
    with pytest.raises(ValueError, match='readings: 1 rows: row carries no producer version'):
        run(dict(mapped, readings=dict(kind='parquet', path=str(path))), tmp_path, 'null')


@pytest.mark.parametrize('change,rule', [
    (lambda r: r.pop('captures'), 'captures: no producer record'),
    (lambda r: r['captures'].update(selector={'kind': 'parquet', 'path': '/elsewhere.parquet'}), 'captures: the producer record names another selector'),
    (lambda r: r['readings'].update(commit='0' * 40), 'readings: producing commit 000000000000 is not reachable from HEAD'),
    (lambda r: r['filename_readings'].update(job='not/a/checked-in/job.py'), "filename_readings: job 'not/a/checked-in/job.py' is not a producer registered"),
    # red-h2's probe: README.md as the job, an old commit, and version 99 were all accepted.
    (lambda r: r['captures'].update(job='README.md'), "captures: job 'README.md' is not a producer registered"),
    (lambda r: r['readings'].update(job='packages/congress_api/src/congress_api/cli/captures_ingest.py'), 'readings: job .* is not a producer registered'),
    (lambda r: r['captures'].update(version=99), 'captures: unknown producer record version 99'),
    (lambda r: r['captures'].update(commit=__import__('subprocess').run(['git', 'rev-parse', 'c9d70d6f'], capture_output=True, text=True).stdout.strip()),
     'captures: the code at c9d70d6f86de computes another version than the pinned rows carry'),
])
def test_snapshot_without_a_valid_producer_record_refuses(spec, tmp_path, change, rule):
    mapped = with_mapping(spec, tmp_path, [CURRENT])
    records = records_for(mapped)
    change(records)
    with pytest.raises(ValueError, match=rule):
        run(mapped, tmp_path, 'records', records=records)


def daily_chain(tmp_path, lineage, *, anchor_in_store=False):
    """An anchor import at snapshot 1, a daily record at 2 on it, a daily head at 3 on 2."""
    from congress_api.lake import meeting_records
    from congress_api.lake.producer_records import ProducerRecords, encode
    from viewer_publication.producer_proof import IMPORT
    metadata = tmp_path / 'm.metadata.json'
    metadata.write_text(json.dumps({'snapshots': [{'snapshot-id': s, 'parent-snapshot-id': p, 'summary': {'operation': o}}
                                                  for s, (p, o) in lineage.items()]}))
    pin = lambda s: {'kind': 'native_table', 'metadata_location': str(metadata), 'table_uuid': 'abcdef01', 'snapshot': s, 'schema_id': 0}
    origin = dict(version=1, input='meeting_records', selector=pin(9), job=JOB, commit=head())
    anchor = encode(dict(version=1, input='meeting_records', selector=pin(1), job=IMPORT, commit=head(), origin=dict(record=origin)))
    ledger = ProducerRecords({} if anchor_in_store else {'meeting_records': anchor}, root=tmp_path / 'ledger')
    if anchor_in_store:
        path = tmp_path / 'ledger/lake/producers/abcdef01/1.json'
        path.parent.mkdir(parents=True)
        path.write_bytes(anchor)
    base = ledger.find('meeting_records', pin(1))[1]
    daily = lambda s, b, ref: dict(version=1, input='meeting_records', selector=pin(s), job=JOB, commit=head(),
                                   base=dict(selector=pin(b), record=ref))
    middle = ledger.write(daily(2, 1, base))
    model = {'meeting_records': pin(3), 'parser_versions': {'meeting_records': meeting_records.current_versions()}}
    return model, ledger, daily(3, 2, middle)


APPENDS = {3: (2, 'append'), 2: (1, 'append'), 1: (None, 'append')}


def test_a_daily_chain_back_to_a_checked_in_anchor_passes(tmp_path):
    from viewer_publication.producer_proof import snapshot_reasons
    model, ledger, record = daily_chain(tmp_path, APPENDS)
    assert snapshot_reasons(model, {'meeting_records': record}, ledger=ledger) == []


@pytest.mark.parametrize('lineage,change,rule', [
    ({3: (1, 'append'), 1: (None, 'append')}, None, 'base snapshot 2 is not an ancestor reached by appends only'),
    ({3: (2, 'overwrite'), 2: (1, 'append'), 1: (None, 'append')}, None, 'base snapshot 2 is not an ancestor reached by appends only'),
    (APPENDS, lambda r: r['base']['record'].update(sha256='0' * 64), 'the record of base snapshot 2 is missing or differs from its pin'),
    (APPENDS, lambda r: r['base']['selector'].update(table_uuid='other'), 'the base snapshot belongs to another table'),
    (APPENDS, lambda r: r.pop('base'), "no producer record|must name the base"),
    (APPENDS, lambda r: r['base'].update(selector=dict(r['base']['selector'], snapshot=None)), 'an empty base has no record'),
])
def test_a_broken_daily_chain_refuses(tmp_path, lineage, change, rule):
    from viewer_publication.producer_proof import snapshot_reasons
    model, ledger, record = daily_chain(tmp_path, lineage)
    if change is not None:
        change(record)
    reasons = snapshot_reasons(model, {'meeting_records': record}, ledger=ledger) or ['no producer record']
    assert len(reasons) == 1 and __import__('re').search(rule, reasons[0])


@pytest.mark.parametrize('change,rule', [
    (None, None),
    (lambda r: r.update(job='scripts/one_off_fix.py'), "base 2: job 'scripts/one_off_fix.py' is not a producer registered for this table"),
    (lambda r: r.update(commit='0' * 40), 'base 2: producing commit 000000000000 is not reachable from HEAD'),
    (lambda r: r.update(commit=None), 'base 2: the producer record has no full commit'),
    (lambda r: r.update(input='readings'), 'base 2: the base record names another table'),
])
def test_a_daily_append_on_a_snapshot_another_registered_producer_wrote_ends_its_chain_there(tmp_path, change, rule):
    """Run 44087092120: the nightly appended onto a reviewed capture-stage append. That stage record
    is what the gate accepts at the head, so it is what the chain ends on, checked the same way."""
    from congress_api.lake.producer_records import ProducerRecords
    from viewer_publication.producer_proof import BACKFILL, snapshot_reasons
    model, _, head_record = daily_chain(tmp_path, APPENDS)
    pin = head_record['base']['selector']
    staged = dict(version=1, input='meeting_records', selector=pin, job=BACKFILL, commit=head())  # names no base
    if change is not None:
        change(staged)
    ledger = ProducerRecords({}, root=tmp_path / 'staged-ledger')
    record = dict(head_record, base=dict(selector=pin, record=ledger.write(staged)))
    reasons = snapshot_reasons(model, {'meeting_records': record}, ledger=ledger)
    assert reasons == ([] if rule is None else [f'producer proof: meeting_records {rule}'])
    # The same record at the head refuses in the same cases.
    at_head = snapshot_reasons(dict(model, meeting_records=pin), {'meeting_records': staged}, ledger=ledger)
    assert bool(at_head) == bool(reasons)


def test_an_import_in_the_chain_must_be_checked_in_and_the_chain_needs_its_store(tmp_path):
    from viewer_publication.producer_proof import snapshot_reasons
    model, ledger, record = daily_chain(tmp_path, APPENDS, anchor_in_store=True)
    # O(1) nightly/Gate-5 mode (full_chain=False, ct-k7rw) checks base 2 in full and trusts its base.record pin;
    # weekly maintenance / full_chain=True walks back to base 1 and flags the unchecked-in import anchor.
    assert snapshot_reasons(model, {'meeting_records': record}, ledger=ledger) == []
    assert snapshot_reasons(model, {'meeting_records': record}, ledger=ledger, full_chain=True) == [
        'producer proof: meeting_records base 1: an import record in the chain must be checked in beside the publish spec']
    # Direct append onto an unchecked-in import at base 1 still refuses even in O(1) mode.
    direct_on_import, _ = ledger.find('meeting_records', record['base']['selector'])
    assert snapshot_reasons(dict(model, meeting_records=record['base']['selector']),
                            {'meeting_records': direct_on_import}, ledger=ledger) == [
        'producer proof: meeting_records base 1: an import record in the chain must be checked in beside the publish spec']
    assert 'cannot be read without the producer record store' in snapshot_reasons(model, {'meeting_records': record})[0]


def test_an_import_record_passes_only_through_a_valid_origin():
    """Basin copies: the import's commit is checked, and the rows' versions through the origin."""
    from viewer_publication.producer_proof import IMPORT, snapshot_reasons
    from congress_api.lake import meeting_records
    selector = {'kind': 'native_table', 'metadata_location': 's3://x/m.json', 'table_uuid': 'u', 'snapshot': 1, 'schema_id': 0}
    model = {'meeting_records': selector, 'parser_versions': {'meeting_records': meeting_records.current_versions()}}
    origin = dict(version=1, input='meeting_records', selector=dict(selector, snapshot=9), job=JOB, commit=head())
    imported = lambda **o: {'meeting_records': dict(version=1, input='meeting_records', selector=selector, job=IMPORT, commit=head(), **o)}
    assert snapshot_reasons(model, imported(origin=dict(record=origin))) == []
    assert 'needs the origin record' in snapshot_reasons(model, imported())[0]
    assert 'origin: producing commit 000000000000 is not reachable' in snapshot_reasons(model, imported(origin=dict(record=dict(origin, commit='0' * 40))))[0]
    assert 'cannot name another import' in snapshot_reasons(model, imported(origin=dict(record=dict(origin, job=IMPORT))))[0]


def test_a_committee_delta_is_not_a_complete_snapshot_or_import_origin():
    from congress_api.lake import committee_records
    from viewer_publication.producer_proof import BACKFILL, IMPORT, snapshot_reasons

    name = 'committee_records'
    versions = {name: committee_records.current_versions()}
    source = dict(path='/fixture/delta.parquet', sha256='a'*64, size=49)
    selector = dict(kind='parquet', **source)
    origin = dict(version=1, input=name, selector=selector, job=BACKFILL, commit=head())
    delta = dict(origin, delta_only=True, final_reconciliation_required=True)
    native = dict(kind='native_table', metadata_location='s3://fixture/meta.json',
                  table_uuid='committee', snapshot=1, schema_id=0)

    def reasons(selected, proof):
        return snapshot_reasons({name: selected, 'parser_versions': versions}, {name: proof})

    def imported(origin_record, source_pin):
        return dict(version=1, input=name, selector=native, job=IMPORT, commit=head(),
                    origin=dict(record=origin_record), source=source_pin)

    assert 'a staged delta cannot produce a complete table' in reasons(selector, delta)[0]
    assert 'a staged delta cannot be the origin' in reasons(native, imported(delta, source))[0]
    assert 'does not match the import source pin' in reasons(
        native, imported(origin, dict(source, sha256='b'*64)))[0]
    unrelated = dict(origin, input='video_records', selector={'kind': 'native_table', 'snapshot': 7})
    assert 'the import origin names another table' in reasons(native, imported(unrelated, source))[0]
    assert 'must name a Parquet artifact or native snapshot' in reasons(
        native, imported(dict(origin, selector=dict(selector, kind='unknown')), source))[0]
    assert 'needs an exact native table pin' in reasons(
        native, imported(dict(origin, selector={'kind': 'native_table'}), source))[0]
    assert reasons(native, imported(origin, dict(source, path='/fixture/relocated.parquet'))) == []


def test_filename_proof_uses_historical_house_naming_bytes():
    from congress_api.lake import filenames
    from viewer_publication.producer_proof import versions_at

    # This release predates the Act citation repair, which changed house_naming only.
    historical = '6528235b033633460b3a2f008adb4dba66f2fcfb82c0640caf90203e5e86f4f1'
    assert filenames.current_version() != historical
    assert versions_at('412e115e')['filename_readings'] == historical


def test_readings_import_origin_must_support_selected_html_metadata():
    from congress_api.lake.compatible_versions import LEAF_PARSERS
    from congress_api.lake.readings import current_version
    from viewer_publication.producer_proof import IMPORT, snapshot_reasons

    selector = {'kind': 'native_table', 'metadata_location': 's3://x/m.json',
                'table_uuid': 'u', 'snapshot': 1, 'schema_id': 0}
    legacy = '085bb61c63dfd9a2087d1770d9a8cff44ff32f73'
    historical_capable = '7988f0d6f79efc5bba34a24ef57f121ad6029310'
    historical_html_metadata = '0fff8151c7752109cc3778d9570e682985edce2e1f90e04c3b638c37a6c4a129'
    capable = head()
    leaves = {parser: current_version(parser) for parser in LEAF_PARSERS}
    current = current_version('html_metadata')

    def reasons(origin_commit, parser_versions):
        origin = dict(version=1, input='readings', selector=dict(selector, snapshot=9),
                      job=JOB, commit=origin_commit)
        record = dict(version=1, input='readings', selector=selector, job=IMPORT, commit=capable,
                      origin=dict(record=origin))
        return snapshot_reasons(dict(readings=selector, parser_versions=parser_versions), {'readings': record})

    assert reasons(legacy, leaves) == []
    assert reasons(historical_capable, leaves) == []
    assert reasons(capable, leaves) == []
    assert 'origin: the code at 085bb61c63df computes another version' in reasons(
        legacy, dict(leaves, html_metadata=current))[0]
    assert reasons(historical_capable, dict(leaves, html_metadata=historical_html_metadata)) == []
    assert 'origin: the code at 7988f0d6f79e computes another version' in reasons(
        historical_capable, dict(leaves, html_metadata=current))[0]
    assert reasons(capable, dict(leaves, html_metadata=current)) == []
    assert f'origin: the code at {capable[:12]} computes another version' in reasons(
        capable, dict(leaves, html_metadata='f' * 64))[0]


def test_require_producers_merges_table_scans_into_one_job(spec, tmp_path, monkeypatch):
    import viewer_publication.producer_proof as module

    mapped = with_mapping(spec, tmp_path, [CURRENT])
    records = records_for(mapped)
    real_run_job = module.run_job
    calls = []

    def spy_run_job(*args, **kwargs):
        calls.append(len(kwargs.get('queries') or ()))
        return real_run_job(*args, **kwargs)

    monkeypatch.setattr(module, 'run_job', spy_run_job)
    report = run(mapped, tmp_path, 'merged', records=records)
    assert len(calls) == 1 and calls[0] >= 2
    assert report['captures__mapping_version_null'] == 0
    assert report['readings__parser_version_null'] == 0


def test_versions_at_fast_path_and_slim_archive_match_head(monkeypatch):
    import subprocess
    from viewer_publication import producer_proof as module

    commit = head()
    # Confirm slim producer tree paths omit A3-protected / non-producer trees
    entries = module._producer_tree_entries(commit, module.ROOT)
    paths = [path for path, _ in entries]
    assert 'uv.lock' in paths
    assert 'model/docspec-runtime-pin.json' in paths
    assert all(not p.startswith('packages/news_lake/') for p in paths)
    assert all(not p.startswith('packages/congress_docmeta/') for p in paths)

    # Compare slim git-archive path against in-process computation (forcing archive path first)
    monkeypatch.setattr(module, '_working_tree_clean_for', lambda _root, _paths: False)
    archive_versions = module.versions_at(commit, cache={})

    # Fast path on clean matching tree must skip git archive completely and match identically
    real_run = subprocess.run
    archive_calls = []

    def spy_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and 'archive' in cmd:
            archive_calls.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', spy_run)
    monkeypatch.setattr(module, '_working_tree_clean_for', lambda _root, _paths: True)
    monkeypatch.setattr(module, '_local_poppler_matches', lambda _pinned: True)
    fast_cache = {}
    fast_versions = module.versions_at(commit, cache=fast_cache)
    assert archive_calls == []
    assert fast_versions == archive_versions
    assert fast_versions == module._compute_versions_in_process()
    # Subsequent call hits cache
    assert module.versions_at(commit, cache=fast_cache) == archive_versions


def test_versions_at_skips_fast_path_when_producer_version_is_monkeypatched(monkeypatch):
    from congress_api.lake import filenames
    from viewer_publication import producer_proof as module

    commit = head()
    real_version = filenames.current_version()
    monkeypatch.setattr(filenames, 'current_version', lambda: 'f' * 64)
    monkeypatch.setattr(module, '_working_tree_clean_for', lambda _root, _paths: True)
    monkeypatch.setattr(module, '_local_poppler_matches', lambda _pinned: True)

    cache = {}
    computed = module.versions_at(commit, cache=cache)
    assert computed['filename_readings'] == real_version
    assert module.versions_at(commit, cache=cache)['filename_readings'] == real_version

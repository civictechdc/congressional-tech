"""Gate 5 records for the heads a daily run moves (ct-ud0b)."""
from hashlib import sha256
import json
import re
import subprocess

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.lake import compatible_versions, daily, readings, tables
from congress_api.lake.producer_records import (BACKFILL, CAPTURES_STAGE, DAILY_JOB, IMPORT, ProducerRecords, appended_from,
    encode, identity, key_for)
from congress_api.retention.provenance import file_pin, import_unreadable, run_job
from congress_api.retention.provenance_inventory import unreadable_inventory
from test_daily_producers import native_fixture

HEAD = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
WRITER = dict(job=DAILY_JOB, commit=HEAD, lockfile_digest='b' * 64)
PIN = dict(metadata_location='/m.json', table_uuid='01a1a36c-dac3-70d3-94aa-f571c0017da8', snapshot=7, schema_id=0)


@pytest.fixture
def clean_tree(monkeypatch):
    monkeypatch.setattr(daily, 'writer_identity', lambda root, job: dict(WRITER, job=job))


def test_a_record_is_written_once_and_found_by_its_snapshot(tmp_path):
    records = ProducerRecords(root=tmp_path)
    record = dict(version=1, input='captures', selector=dict(kind='native_table', **PIN), job=DAILY_JOB)
    reference = records.write(record)
    assert reference == dict(key=key_for(PIN), **identity(encode(record)))
    assert records.write(record) == reference
    with pytest.raises(ValueError, match='Another producer record already names this snapshot'):
        records.write(dict(record, job='other'))
    assert records.find('captures', PIN) == (record, reference)
    assert records.find('captures', dict(PIN, snapshot=8)) is None


def test_a_checked_in_anchor_is_found_before_the_store(tmp_path):
    anchor = encode(dict(version=1, input='captures', selector=dict(kind='native_table', **PIN)))
    records = ProducerRecords({'captures': anchor}, root=tmp_path)
    assert records.find('captures', PIN)[1] == dict(anchor='captures', **identity(anchor))
    assert records.find('captures', dict(PIN, snapshot=8)) is None


def test_lineage_accepts_only_an_append_path_to_the_base():
    lineage = {3: (2, 'append'), 2: (1, 'append'), 1: (None, 'append'), 9: (1, 'overwrite')}
    assert appended_from(lineage, 3, 1) and appended_from(lineage, 3, None) and appended_from(lineage, 1, 1)
    assert not appended_from(lineage, 1, 3)
    assert not appended_from(lineage, 9, 1)
    assert not appended_from(lineage, 4, 1)


def test_daily_records_each_head_it_moves_and_chains_the_next_run(tmp_path, clean_tree):
    value, engine, store = native_fixture(tmp_path, 2)
    records = ProducerRecords(root=tmp_path / 'ledger')
    first = daily.produce_daily(dict(value, receipt_inventory=value['receipt_inventory'][:1]), engine=engine,
                                raw_store=store, producer_records=records)
    assert first['status'] == 'completed' and set(first['producers']) == set(first['pins'])
    for name, pin in first['pins'].items():
        record, reference = records.find(name, pin)
        assert reference == first['producers'][name]
        assert record['job'] == DAILY_JOB and record['commit'] == HEAD and record['input'] == name
        base = record['base']
        assert base['record'] is None and base['selector']['snapshot'] is None
        assert base['selector']['table_uuid'] == pin['table_uuid']
    second = daily.produce_daily(dict(value, work=str(tmp_path / 'second')), engine=engine, raw_store=store,
                                 producer_records=records)
    assert second['status'] == 'completed' and 'captures' in second['producers']
    record, _ = records.find('captures', second['pins']['captures'])
    assert record['base'] == dict(selector=dict(kind='native_table', **first['pins']['captures']),
                                  record=first['producers']['captures'])
    third = daily.produce_daily(dict(value, work=str(tmp_path / 'third')), engine=engine, raw_store=store,
                                producer_records=records)
    assert third['status'] == 'completed' and third['producers'] == {}


def test_daily_refuses_before_appending_onto_a_head_without_a_record(tmp_path, clean_tree):
    value, engine, store = native_fixture(tmp_path, 2)
    first = daily.produce_daily(dict(value, receipt_inventory=value['receipt_inventory'][:1]), engine=engine, raw_store=store)
    result = daily.produce_daily(dict(value, work=str(tmp_path / 'second')), engine=engine, raw_store=store,
                                 producer_records=ProducerRecords(root=tmp_path / 'ledger'))
    assert result['status'] == 'producer_unrecorded'
    assert result['producers'] == dict(missing=['captures', 'filename_readings', 'readings'])
    assert not (tmp_path / 'second/captures').exists()
    from congress_api.lake import tables
    heads = tables.resolve_tables(engine=engine, work=tmp_path / 'heads', catalog_root=value['catalog_root'], tables=value['tables'])
    assert heads == first['pins']


def test_daily_refuses_from_an_unclean_checkout_before_any_append(tmp_path, monkeypatch):
    def unclean(root, job):
        raise ValueError('Raw receipt writers require a clean application tree')
    monkeypatch.setattr(daily, 'writer_identity', unclean)
    value, engine, store = native_fixture(tmp_path)
    result = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=ProducerRecords(root=tmp_path / 'ledger'))
    assert result['status'] == 'producer_unrecorded' and 'clean application tree' in result['producers']['unavailable']
    assert not (tmp_path / 'work/captures').exists()


def test_a_run_that_stops_after_appending_still_records_its_heads(tmp_path, clean_tree):
    from pyarrow import parquet as pq
    value, engine, store = native_fixture(tmp_path)
    item = pq.read_table(value['body_inventory']).to_pylist()[0]
    (tmp_path / 'raw' / item['relative_path']).unlink()
    records = ProducerRecords(root=tmp_path / 'ledger')
    result = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert result['status'] == 'pending' and set(result['producers']) == {'captures'}


def _failing_final_reads(monkeypatch, failures):
    """The final head read fails `failures` times as nightly 20261108T193702Z's did; earlier reads work."""
    from types import SimpleNamespace
    from docspec_client.models import DocSpecFailure
    real, waits = tables.resolve_tables, []

    def resolve(*, work, **kwargs):
        if work.name.startswith('producer-heads') and failures:
            failures.pop()
            raise DocSpecFailure(['docspec'], SimpleNamespace(returncode=1, stdout='',
                stderr='iceberg: Unexpected => client error (Connect): operation timed out'))
        return real(work=work, **kwargs)
    monkeypatch.setattr(tables, 'resolve_tables', resolve)
    monkeypatch.setattr(daily, 'SLEEP', waits.append)
    return waits


def _failing_owed_marks(monkeypatch, status, keys=None):
    """Owed-record writes that set `status` fail (only at `keys`, when given); the rest go through."""
    from congress_api.lake.producer_records import owed_key
    real, failed = ProducerRecords.owe, []

    def owe(self, intent, version):
        key = owed_key(intent['base']['selector'])
        if intent['owed']['status'] == status and (keys is None or key in keys):
            failed.append(key)
            raise OSError('storage unavailable')
        return real(self, intent, version)
    monkeypatch.setattr(ProducerRecords, 'owe', owe)
    return failed


def _heads(engine, value, work):
    return tables.resolve_tables(engine=engine, work=work, catalog_root=value['catalog_root'], tables=value['tables'])


def _owed_at(records, pin, snapshot):
    """The owed record a run left for this table when it started from `snapshot` (None: empty)."""
    return records.owed(dict(table_uuid=pin['table_uuid'], snapshot=snapshot))


def test_a_transient_final_head_failure_is_retried_and_the_records_written(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    waits = _failing_final_reads(monkeypatch, [1])
    result = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert result['status'] == 'completed' and waits == [daily.FINAL_HEAD_DELAYS[0]]
    assert set(result['producers']) == set(result['pins'])
    owed = {name: _owed_at(records, pin, None) for name, pin in result['pins'].items()}
    assert len({key for _, key, _ in owed.values()}) == len(owed)  # One owed record per table.
    for name, pin in result['pins'].items():
        assert records.find(name, pin)[1] == result['producers'][name]
        assert owed[name][0]['input'] == name and pin['table_uuid'] in owed[name][1]
        assert owed[name][0]['owed'] == dict(status='recorded', by='run', record=result['producers'][name])


def test_a_failed_owed_mark_never_fails_a_run_that_wrote_its_records(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    failed = _failing_owed_marks(monkeypatch, 'recorded')
    result = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert result['status'] == 'completed' and set(result['producers']) == set(result['pins'])
    assert sorted(failed) == sorted(note.split(' ')[0] for note in result['owed_unmarked'])
    assert all(records.find(name, pin)[1] == result['producers'][name] for name, pin in result['pins'].items())


def test_a_refusal_mark_is_retried_per_table_and_a_lasting_failure_names_its_key(tmp_path, clean_tree, monkeypatch):
    from congress_api.lake.producer_records import owed_key
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    initial = _heads(engine, value, tmp_path / 'initial')
    stuck = owed_key(initial['captures'])
    failed = _failing_owed_marks(monkeypatch, 'refused', {stuck})
    waits = []
    monkeypatch.setattr(daily, 'SLEEP', waits.append)
    _move_checkout_after_producing(monkeypatch)
    with pytest.raises(daily.CheckoutChanged, match='could not be marked refused and must not be completed') as error:
        daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert stuck in str(error.value) and failed == [stuck] * (len(daily.REFUSE_DELAYS) + 1)
    assert waits == list(daily.REFUSE_DELAYS)
    for name, pin in initial.items():
        assert _owed_at(records, pin, None)[0]['owed']['status'] == ('pending' if name == 'captures' else 'refused')


def _stop_after_producing(monkeypatch, stop):
    produce = daily._produce

    def produce_then_stop(*args):
        produce(*args)
        raise stop
    monkeypatch.setattr(daily, '_produce', produce_then_stop)


def _move_checkout_after_producing(monkeypatch):
    produce = daily._produce

    def produce_then_move_checkout(*args):
        produce(*args)
        monkeypatch.setattr(daily, 'writer_identity', lambda root, job: dict(WRITER, job=job, commit='c' * 40))
    monkeypatch.setattr(daily, '_produce', produce_then_move_checkout)


def test_a_run_of_forty_unrecorded_appends_is_completed_and_a_cycle_refused(tmp_path):
    records = ProducerRecords(root=tmp_path / 'ledger')
    empty = dict(metadata_location='/empty.json', table_uuid=PIN['table_uuid'], snapshot=None, schema_id=0)
    intent = dict(version=1, input='captures', job=DAILY_JOB, commit=HEAD, lockfile_digest='b' * 64,
                  decided_at='2026-11-08T19:37:02Z', base=dict(selector=dict(kind='native_table', **empty), record=None))
    records.owe(dict(intent, owed=dict(status='pending')), None)
    head = dict(PIN, metadata_location='/head.json', snapshot=40)
    lookups = []
    at = records.at
    records.at = lambda *args: lookups.append(args[2]) or at(*args)
    records.lineage = lambda location: {n: (n - 1 or None, 'append') for n in range(1, 41)}
    unmarked = []
    (record, reference), problem = daily._complete_owed(records, 'captures', head, unmarked)
    assert problem is None and not unmarked and lookups == list(range(39, 0, -1))
    assert record == dict(intent, selector=dict(kind='native_table', **head))
    assert records.find('captures', head) == (record, reference)
    assert records.owed(empty)[0]['owed'] == dict(status='recorded', by='preflight', record=reference)

    records.lineage = lambda location: {7: (8, 'append'), 8: (7, 'append')}
    assert daily._complete_owed(records, 'captures', dict(PIN, snapshot=7), unmarked) == (
        None, dict(reason='the head lineage repeats a snapshot'))
    records.lineage = lambda location: {7: (6, 'append')}
    assert daily._complete_owed(records, 'captures', dict(PIN, snapshot=7), unmarked) == (
        None, dict(reason='snapshot 6 is missing from the head lineage'))


def test_a_lost_final_read_with_a_changed_checkout_refuses_and_raises_the_read(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    failures = [1] * (len(daily.FINAL_HEAD_DELAYS) + 1)
    waits = _failing_final_reads(monkeypatch, failures)
    _move_checkout_after_producing(monkeypatch)
    with pytest.raises(OSError, match='operation timed out'):
        daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert waits == list(daily.FINAL_HEAD_DELAYS) and not failures
    heads = _heads(engine, value, tmp_path / 'heads')
    assert all(_owed_at(records, pin, None)[0]['owed'] == dict(
        status='refused', reason='Application commit changed during daily production') for pin in heads.values())


def test_a_failed_mark_while_a_run_stops_becomes_a_note_on_its_exception(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    failed = _failing_owed_marks(monkeypatch, 'recorded')
    _stop_after_producing(monkeypatch, ValueError('stopped after appending'))
    with pytest.raises(ValueError, match='stopped after appending') as stopped:
        daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    notes = '\n'.join(stopped.value.__notes__)
    assert failed and all(key + ' not marked recorded' in notes for key in failed)
    heads = _heads(engine, value, tmp_path / 'heads')
    assert all(records.find(name, pin) is not None for name, pin in heads.items())


def test_an_interrupt_reads_the_heads_once_and_leaves_the_rest_pending(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    failures = [1] * (len(daily.FINAL_HEAD_DELAYS) + 1)
    waits = _failing_final_reads(monkeypatch, failures)
    _stop_after_producing(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt) as stopped:
        daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert waits == [] and len(failures) == len(daily.FINAL_HEAD_DELAYS)
    assert 'Owed producer records not settled' in '\n'.join(stopped.value.__notes__)
    heads = _heads(engine, value, tmp_path / 'heads')
    assert all(_owed_at(records, pin, None)[0]['owed'] == dict(status='pending') for pin in heads.values())


def test_the_next_preflight_completes_what_a_killed_run_owed(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')

    def killed(*args, **kwargs):
        raise SystemExit('killed between the appends and the record write')
    settle = daily._settle_owed
    monkeypatch.setattr(daily, '_settle_owed', killed)
    with pytest.raises(SystemExit):
        daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    monkeypatch.setattr(daily, '_settle_owed', settle)
    heads = _heads(engine, value, tmp_path / 'heads')
    assert all(records.find(name, pin) is None for name, pin in heads.items())
    assert all(_owed_at(records, pin, None)[0]['owed'] == dict(status='pending') for pin in heads.values())
    second = daily.produce_daily(dict(value, work=str(tmp_path / 'second')), engine=engine, raw_store=store,
                                 producer_records=records)
    assert second['status'] == 'completed' and second['pins'] == heads and second['producers'] == {}
    for name, pin in heads.items():
        record, reference = records.find(name, pin)
        assert record['decided_at'] == value['decided_at'] and record['base']['record'] is None
        owed = _owed_at(records, pin, None)
        assert owed[0]['owed'] == dict(status='recorded', by='preflight', record=reference)
        assert {k: v for k, v in owed[0].items() if k != 'owed'} == {k: v for k, v in record.items() if k != 'selector'}


def test_a_changed_checkout_refuses_the_owed_records_for_good(tmp_path, clean_tree, monkeypatch):
    from congress_api.lake.producer_records import owed_key
    value, engine, store = native_fixture(tmp_path)
    records = ProducerRecords(root=tmp_path / 'ledger')
    _move_checkout_after_producing(monkeypatch)
    with pytest.raises(daily.CheckoutChanged, match='Application commit changed during daily production'):
        daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    monkeypatch.setattr(daily, 'writer_identity', lambda root, job: dict(WRITER, job=job))
    heads = _heads(engine, value, tmp_path / 'heads')
    refused = daily.produce_daily(dict(value, work=str(tmp_path / 'second')), engine=engine, raw_store=store,
                                  producer_records=records)
    assert refused['status'] == 'producer_unrecorded' and refused['producers']['missing'] == sorted(heads)
    state = dict(status='refused', reason='Application commit changed during daily production')
    assert refused['producers']['owed'] == {name: dict(key=owed_key(dict(pin, snapshot=None)),
        reason='the owed record is refused', owed=state) for name, pin in heads.items()}
    assert all(records.find(name, pin) is None for name, pin in heads.items())


def test_a_lost_final_read_is_completed_from_its_own_base_never_a_stale_one(tmp_path, clean_tree, monkeypatch):
    value, engine, store = native_fixture(tmp_path, 3)
    records = ProducerRecords(root=tmp_path / 'ledger')
    failures = [1] * (len(daily.FINAL_HEAD_DELAYS) + 1)
    waits = _failing_final_reads(monkeypatch, failures)
    with pytest.raises(OSError, match='operation timed out'):
        daily.produce_daily(dict(value, receipt_inventory=value['receipt_inventory'][:1]), engine=engine,
                            raw_store=store, producer_records=records)
    assert waits == list(daily.FINAL_HEAD_DELAYS) and not failures
    first = _heads(engine, value, tmp_path / 'first-heads')
    # As on 2026-11-08: the records are written by hand, leaving run A's owed records pending.
    for name, pin in first.items():
        if pin['snapshot'] is None:
            continue
        intent = _owed_at(records, pin, None)[0]
        records.write(dict({k: v for k, v in intent.items() if k != 'owed'}, selector=dict(kind='native_table', **pin)))

    # Run B appends onto those heads and loses its final read too.
    failures.extend([1] * (len(daily.FINAL_HEAD_DELAYS) + 1))
    later = '2026-10-29T12:00:00Z'
    with pytest.raises(OSError, match='operation timed out'):
        daily.produce_daily(dict(value, work=str(tmp_path / 'b'), decided_at=later,
                                 receipt_inventory=value['receipt_inventory'][:2]),
                            engine=engine, raw_store=store, producer_records=records)
    second = _heads(engine, value, tmp_path / 'second-heads')
    assert second['captures'] != first['captures']

    # Planted: B's owed captures record names another base record; the preflight refuses and names it.
    _, key, _ = _owed_at(records, first['captures'], first['captures']['snapshot'])
    saved = (tmp_path / 'ledger' / key).read_bytes()
    planted = json.loads(saved)
    planted['base']['record'] = dict(planted['base']['record'], sha256='0' * 64)
    (tmp_path / 'ledger' / key).write_bytes(encode(planted))
    refused = daily.produce_daily(dict(value, work=str(tmp_path / 'refused')), engine=engine, raw_store=store,
                                  producer_records=records)
    assert refused['status'] == 'producer_unrecorded' and refused['producers'] == dict(missing=['captures'],
        owed=dict(captures=dict(key=key, reason='the owed record names another table or base record')))
    assert records.find('captures', second['captures']) is None

    (tmp_path / 'ledger' / key).write_bytes(saved)
    third = daily.produce_daily(dict(value, work=str(tmp_path / 'third')), engine=engine, raw_store=store,
                                producer_records=records)
    assert third['status'] == 'completed'
    record, reference = records.find('captures', second['captures'])
    assert record['decided_at'] == later
    assert record['base'] == dict(selector=dict(kind='native_table', **first['captures']),
                                  record=records.find('captures', first['captures'])[1])
    assert _owed_at(records, first['captures'], first['captures']['snapshot'])[0]['owed']['record'] == reference
    # Run A's stale owed record at the empty base was never read.
    assert _owed_at(records, first['captures'], None)[0]['owed'] == dict(status='pending')


def test_gate_five_accepts_the_chain_a_daily_run_wrote(tmp_path, clean_tree):
    from viewer_publication.producer_proof import find_records, snapshot_reasons
    value, engine, store = native_fixture(tmp_path, 2)
    records = ProducerRecords(root=tmp_path / 'ledger')
    daily.produce_daily(dict(value, receipt_inventory=value['receipt_inventory'][:1]), engine=engine, raw_store=store,
                        producer_records=records)
    second = daily.produce_daily(dict(value, work=str(tmp_path / 'second')), engine=engine, raw_store=store,
                                 producer_records=records)
    versions = second['currentversions']
    model = dict({name: dict(pin, kind='native_table') for name, pin in second['pins'].items()},
                 parser_versions=dict(versions['parsers']), catalog_version=versions['filename_readings'])
    found = find_records(model, records, {})
    assert snapshot_reasons(model, found, mapping_current=versions['captures'], ledger=records) == []
    # Planted: the first night's captures record replaced in the store; the chain must refuse.
    first_key = json.loads(encode(found['captures']))['base']['record']['key']
    (tmp_path / 'ledger' / first_key).write_text(json.dumps(dict(json.loads((tmp_path / 'ledger' / first_key).read_text()),
                                                                 lockfile_digest='c' * 64)))
    # A store reads each record once (ct-k7rw), so the replacement is judged by the next run's store.
    assert snapshot_reasons(model, found, mapping_current=versions['captures'], ledger=records) == []
    assert snapshot_reasons(model, found, mapping_current=versions['captures'], ledger=ProducerRecords(root=tmp_path / 'ledger')) == [
        'producer proof: captures: the record of base snapshot '
        f"{found['captures']['base']['selector']['snapshot']} is missing or differs from its pin"]


def _stage(**change):
    """A captures snapshot another producer wrote, naming no base (the ct-z4w5 integration's shape)."""
    return dict(dict(version=1, input='captures', job=CAPTURES_STAGE, commit=HEAD), **change)


def _daily_on_import(selector, anchor, **base):
    return dict(version=1, input='captures', job=DAILY_JOB, commit=HEAD,
                base=dict(dict(selector=selector(1), record=anchor), **base))


APPENDS = {3: (2, 'append'), 2: (1, 'append'), 1: (None, 'append')}
# The parent of the commit that added captures_ingest.py: reachable, without that job.
BEFORE_CAPTURES_STAGE = '260768cc40d42c020455279ed4f3f1f774ac9566'


@pytest.mark.parametrize('planted,lineage,rule', [
    (lambda s, anchor: _daily_on_import(s, anchor), APPENDS, None),
    (lambda s, anchor: _stage(), APPENDS, None),
    (lambda s, anchor: _stage(job=BACKFILL), APPENDS, None),
    (lambda s, anchor: _stage(job='scripts/captures_ingest.py'), APPENDS,
     "base 2: job 'scripts/captures_ingest.py' is not a producer registered for this table"),
    (lambda s, anchor: _stage(commit='0' * 40), APPENDS, 'base 2: producing commit 000000000000 is not reachable from HEAD'),
    (lambda s, anchor: _stage(commit=None), APPENDS, 'base 2: the producer record has no full commit'),
    (lambda s, anchor: _stage(commit=BEFORE_CAPTURES_STAGE), APPENDS, 'base 2: job .* is not a file checked in at 260768cc40d4'),
    (lambda s, anchor: _stage(version=2), APPENDS, 'base 2: unknown producer record version 2'),
    (lambda s, anchor: _stage(job=BACKFILL, delta_only=True), APPENDS, 'base 2: a staged delta cannot produce a complete table'),
    (lambda s, anchor: _stage(job=BACKFILL, input='readings'), APPENDS, 'base 2: the base record names another table'),
    (lambda s, anchor: _stage(selector=dict(s(2), metadata_location='/elsewhere.json')), APPENDS, 'the base record names another snapshot'),
    (lambda s, anchor: _stage(job=IMPORT, origin=dict(record=_stage())), APPENDS,
     'base 2: an import record in the chain must be checked in beside the publish spec'),
    (lambda s, anchor: {k: v for k, v in _daily_on_import(s, anchor).items() if k != 'base'}, APPENDS,
     'captures: a daily record must name the base snapshot it appended onto'),
    (lambda s, anchor: _daily_on_import(s, dict(anchor, sha256='not-a-hex-digest')), APPENDS,
     'captures: the record of base snapshot 1 is missing or differs from its pin'),
    (lambda s, anchor: _daily_on_import(s, anchor), {3: (2, 'append'), 2: (1, 'overwrite'), 1: (None, 'append')},
     'captures: base snapshot 1 is not an ancestor reached by appends only'),
], ids=['daily-on-import', 'capture-stage', 'backfill', 'operator-script', 'unmerged-commit', 'no-commit',
        'job-not-at-commit', 'record-format', 'staged-delta', 'other-table', 'other-snapshot', 'import-in-bucket',
        'daily-without-base', 'daily-base-pin-malformed', 'daily-base-overwritten'])
def test_the_daily_refuses_exactly_the_bases_gate_five_refuses(tmp_path, clean_tree, planted, lineage, rule):
    """ct-medh: the preflight judges the captures head it would append onto (snapshot 2); gate 5
    judges that snapshot as the base of the record the append would leave (3). Each base gate 5
    refuses, the preflight refuses first in the same words; each it accepts, the preflight passes.
    Cannot see: a refusal gate 5 might give for a base shape not listed here."""
    from congress_api.lake import captures
    from viewer_publication.producer_proof import snapshot_reasons
    metadata = tmp_path / 'm.metadata.json'
    metadata.write_text(json.dumps({'snapshots': [{'snapshot-id': s, 'parent-snapshot-id': p, 'summary': {'operation': o}}
                                                  for s, (p, o) in lineage.items()]}))
    pin = lambda s: dict(metadata_location=str(metadata), table_uuid=PIN['table_uuid'], snapshot=s, schema_id=0)
    selector = lambda s: dict(kind='native_table', **pin(s))
    origin = dict(version=1, input='captures', selector=selector(9), job=DAILY_JOB, commit=HEAD)
    anchor = encode(dict(version=1, input='captures', selector=selector(1), job=IMPORT, commit=HEAD, origin=dict(record=origin)))
    records = ProducerRecords({'captures': anchor}, root=tmp_path / 'ledger')
    data = encode(dict(dict(selector=selector(2)), **planted(selector, dict(anchor='captures', **identity(anchor)))))
    path = tmp_path / 'ledger' / key_for(pin(2))
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    reference = dict(key=key_for(pin(2)), **identity(data))

    head = dict(version=1, input='captures', selector=selector(3), job=DAILY_JOB, commit=HEAD,
                base=dict(selector=selector(2), record=reference))
    gate = snapshot_reasons({'captures': selector(3)}, {'captures': head}, mapping_current=captures.current_version(),
                            ledger=records)
    chain, refusal = daily._producer_bases(records, {'captures': pin(2)})
    if rule is None:
        assert gate == [] and refusal is None and chain['bases'] == {'captures': reference}
    else:
        assert len(gate) == 1 and re.search(rule, gate[0]), gate
        assert chain is None and refusal == dict(refused={'captures': gate})


def test_the_pre_check_and_gate_five_trust_verified_pins_in_constant_reads_while_full_walk_rechecks_history(
    tmp_path, clean_tree, monkeypatch
):
    """ct-k7rw: nightly pre-check and gate 5 trust a verified daily record's `base.record` pin so
    reads per run are constant O(1) across any number of past nights; `full=True` / `full_chain=True`
    keeps the full walk back to the root for weekly maintenance and on-demand audits."""
    from congress_api.lake import captures
    from congress_api.lake.producer_records import base_problems
    from viewer_publication.producer_proof import find_records, snapshot_reasons
    nights = 30
    metadata = tmp_path / 'm.metadata.json'
    metadata.write_text(json.dumps({'snapshots': [{'snapshot-id': s, 'parent-snapshot-id': s - 1 if s > 1 else None,
                                                  'summary': {'operation': 'append'}} for s in range(1, nights + 3)]}))
    pin = lambda s: dict(metadata_location=str(metadata), table_uuid=PIN['table_uuid'], snapshot=s, schema_id=0)
    selector = lambda s: dict(kind='native_table', **pin(s))
    records = ProducerRecords(root=tmp_path / 'ledger')
    root_ref = records.write(_stage(selector=selector(1)))
    reference = root_ref
    for snapshot in range(2, nights + 2):
        reference = records.write(dict(version=1, input='captures', selector=selector(snapshot), job=DAILY_JOB, commit=HEAD,
                                       base=dict(selector=selector(snapshot - 1), record=reference)))
    head = nights + 1
    store = ProducerRecords(root=tmp_path / 'ledger')
    reads = []
    read = ProducerRecords._read
    monkeypatch.setattr(ProducerRecords, '_read', lambda self, key: reads.append(key) or read(self, key))

    assert store.find('captures', pin(head + 1)) is None
    chain, refusal = daily._producer_bases(store, {'captures': pin(head)})
    assert refusal is None and chain['bases'] == {'captures': reference}
    written = store.write(dict(version=1, input='captures', selector=selector(head + 1), job=DAILY_JOB, commit=HEAD,
                               base=dict(selector=selector(head), record=reference)))
    model = {'captures': selector(head + 1)}
    found = find_records(model, store, {})
    assert snapshot_reasons(model, found, mapping_current=captures.current_version(), ledger=store) == []
    # 1 miss on head+1 before write, 1 read on head (31), and 1 read on head+1 (32): O(1) independent of nights=30.
    read_existing = [key for key in reads if key != key_for(pin(head + 1))]
    assert read_existing == [key_for(pin(head))]
    assert store.find('captures', pin(head + 1))[1] == written

    # Full walk (`full_chain=True`) walks all 32 snapshots back to snapshot 1 and catches deep tampering.
    full_store = ProducerRecords(root=tmp_path / 'ledger')
    reads.clear()
    assert snapshot_reasons(model, find_records(model, full_store, {}), mapping_current=captures.current_version(),
                            ledger=full_store, full_chain=True) == []
    assert len(reads) == len(set(reads)) == nights + 2
    assert base_problems('captures', dict(selector=selector(head), record=reference),
                         ProducerRecords(root=tmp_path / 'ledger'), daily.ROOT, label='captures', full=True) == []

    # Tampering snapshot 1 (deep ancestor) is unseen by constant-read pin trust, caught by full_chain=True.
    (tmp_path / 'ledger' / root_ref['key']).write_bytes(encode(_stage(selector=selector(1), commit='0' * 40)))
    assert snapshot_reasons(model, find_records(model, ProducerRecords(root=tmp_path / 'ledger'), {}),
                            mapping_current=captures.current_version(), ledger=ProducerRecords(root=tmp_path / 'ledger')) == []
    deep_refusal = snapshot_reasons(model, find_records(model, ProducerRecords(root=tmp_path / 'ledger'), {}),
                                    mapping_current=captures.current_version(),
                                    ledger=ProducerRecords(root=tmp_path / 'ledger'), full_chain=True)
    assert len(deep_refusal) == 1 and 'snapshot 1 is missing or differs from its pin' in deep_refusal[0]


@pytest.mark.parametrize('job', [CAPTURES_STAGE, 'scripts/captures_ingest.py'])
def test_after_an_operator_append_the_nightly_appends_only_what_gate_five_accepts(tmp_path, clean_tree, monkeypatch, job):
    """ct-z4w5 on 2026-11-17: an operator appended to captures and recorded the snapshot by hand;
    the nightly appended onto it and gate 5 then refused the chain. Now a refused base stops the
    daily before it owes, appends or records anything, with the reason gate 5 gives after an append."""
    from viewer_publication.producer_proof import find_records, snapshot_reasons
    value, engine, store = native_fixture(tmp_path, 2)
    first = daily.produce_daily(dict(value, receipt_inventory=value['receipt_inventory'][:1]), engine=engine, raw_store=store)
    records = ProducerRecords(root=tmp_path / 'ledger')
    for name, pin in first['pins'].items():
        records.write(dict(version=1, input=name, selector=dict(kind='native_table', **pin),
                           job=job if name == 'captures' else BACKFILL, commit=HEAD))

    def night(work):
        result = daily.produce_daily(dict(value, work=str(tmp_path / work)), engine=engine, raw_store=store,
                                     producer_records=records)
        versions = result['currentversions']
        model = dict({name: dict(pin, kind='native_table') for name, pin in (result['pins'] or {}).items()},
                     parser_versions=versions.get('parsers'), catalog_version=versions.get('filename_readings'))
        return result, snapshot_reasons(model, find_records(model, records, {}), mapping_current=versions['captures'],
                                        ledger=records)

    result, gate = night('second')
    if job == CAPTURES_STAGE:
        assert result['status'] == 'completed' and result['pins']['captures'] != first['pins']['captures']
        assert gate == []
        return
    reason = (f"producer proof: captures base {first['pins']['captures']['snapshot']}: "
              f"job {job!r} is not a producer registered for this table")
    assert result['status'] == 'producer_unrecorded' and result['producers'] == dict(refused={'captures': [reason]})
    assert _heads(engine, value, tmp_path / 'after-refusal') == first['pins']
    assert all(_owed_at(records, pin, pin['snapshot']) is None for pin in first['pins'].values())
    assert not (tmp_path / 'second/captures').exists()
    # Yesterday's preflight, which accepted any recorded head: it appends, and gate 5 refuses.
    monkeypatch.setattr(daily, 'base_problems', lambda *args, **kwargs: [])
    result, gate = night('without-the-base-check')
    assert result['status'] == 'completed' and gate == [reason]


def test_scoped_html_metadata_preserves_native_history_on_stop_and_resume(tmp_path, clean_tree, monkeypatch):
    from viewer_publication.producer_proof import find_records, snapshot_reasons

    payloads = [f'<!doctype html><html><head><title>Fixture {i}</title></head><body>Page {i}</body></html>'.encode()
                for i in range(6)]
    keys = sorted(sha256(data).hexdigest() for data in payloads)
    value, engine, store = native_fixture(tmp_path, len(payloads), payloads=payloads, url_suffix='.html')
    records = ProducerRecords(root=tmp_path/'ledger')
    baseline = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert baseline['status'] == 'completed'
    table_specs = {name: value['tables'][name] for name in ('captures', 'readings')}
    authority = dict(engine=engine, catalog_root=value['catalog_root'])
    base = {name: baseline['pins'][name] for name in table_specs}
    version = readings.current_version('html_metadata')
    decision = tmp_path/'original-unreadable.jsonl'
    decision.write_text(json.dumps(dict(id='a'*64, body_sha256=keys[4], parser='html_metadata',
        parser_version=version, reason='timeout', decided_by='readings',
        decided_at=value['decided_at'], supersedes=None))+'\n')
    import_unreadable(store, decision, decided_at=value['decided_at'])
    snapshot = unreadable_inventory(store, work=tmp_path/'initial-unreadable')
    original_refusals = snapshot.rows()

    def pinned_scope(name, body_shas):
        path = tmp_path/(name+'.parquet')
        pq.write_table(pa.table({'body_sha': body_shas}), path)
        return dict(path=str(path), **file_pin(path))

    scope = pinned_scope('selected', keys[:5])
    options = dict(**authority, raw_store=store, producer_records=records, tables_spec=table_specs,
        scope=scope, decided_at=value['decided_at'], unreadable_snapshot=snapshot, batch_size=1)

    with pytest.raises(ValueError, match='bytes changed'):
        daily.produce_html_metadata(**dict(options, scope=dict(scope, sha256='0'*64)),
            work=tmp_path/'bad-digest', expected_heads=base)
    with pytest.raises(ValueError, match='missing from the pinned captures'):
        daily.produce_html_metadata(**dict(options, scope=pinned_scope('absent', ['0'*64])),
            work=tmp_path/'bad-body', expected_heads=base)

    real_append = readings.append
    def interrupt_after_append(staged, **kwargs):
        assert staged['parser'] == 'html_metadata'
        real_append(staged, **kwargs)
        raise KeyboardInterrupt('stopped after native append')

    with monkeypatch.context() as patch:
        patch.setattr(readings, 'append', interrupt_after_append)
        with pytest.raises(KeyboardInterrupt, match='stopped after native append'):
            daily.produce_html_metadata(**options, work=tmp_path/'interrupted', expected_heads=base)
    stopped = tables.resolve_tables(**authority, work=tmp_path/'stopped-heads', tables=table_specs)
    stopped_record, stopped_ref = records.find('readings', stopped['readings'])
    assert stopped['readings'] != base['readings'] and stopped['captures'] == base['captures']
    assert stopped_record['commit'] == HEAD and stopped_record['base'] == {
        'selector': dict(kind='native_table', **base['readings']),
        'record': baseline['producers']['readings'],
    }
    with pytest.raises(ValueError, match='expected captures or readings head changed'):
        daily.produce_html_metadata(**options, work=tmp_path/'stale-head', expected_heads=base)

    body = next(row for row in pq.read_table(value['body_inventory']).to_pylist()
                if row['body_sha'].hex() == keys[3])
    path = store.adapter.root/body['relative_path']
    stored = path.read_bytes()
    path.unlink()
    partial = daily.produce_html_metadata(**options, work=tmp_path/'partial', expected_heads=stopped)
    assert partial['status'] == 'pending'
    assert partial['readings']['work_items'] == 3 and partial['readings']['pending_reads'] == 1
    assert [batch['work_items'] for batch in partial['readings']['batches']] == [1, 1, 1]
    assert len([batch for batch in partial['readings']['batches'] if batch['append'] is not None]) == 2
    partial_pin = partial['pins']['readings']
    partial_record, partial_ref = records.find('readings', partial_pin)
    lineage = records.lineage(partial_pin['metadata_location'])
    assert lineage[lineage[partial_pin['snapshot']][0]] == (stopped['readings']['snapshot'], 'append')
    assert partial_record['base'] == {'selector': dict(kind='native_table', **stopped['readings']),
                                      'record': stopped_ref}

    path.write_bytes(stored)
    complete = daily.produce_html_metadata(**options, work=tmp_path/'complete', expected_heads=partial['pins'])
    assert complete['status'] == 'completed' and complete['readings']['work_items'] == 1
    assert partial['unreadable'] == complete['unreadable'] == original_refusals
    assert complete['pins']['captures'] == base['captures']
    assert set(complete['producers']) == {'readings'}
    current_pin = complete['pins']['readings']
    model = dict(readings=dict(kind='native_table', **current_pin),
                 parser_versions=compatible_versions.current_pins())
    found = find_records(model, records, {})
    assert found['readings']['base'] == {'selector': dict(kind='native_table', **partial_pin), 'record': partial_ref}
    assert snapshot_reasons(model, found, ledger=records) == []
    observed = run_job(tmp_path/'row-comparison', engine,
        inputs=[tables.table_input('before_rows', base['readings']), tables.table_input('after_rows', current_pin)],
        steps=[dict(name='retained', sql="SELECT * FROM after_rows WHERE parser<>'html_metadata'")], outputs=[],
        queries=[dict(name='changed', sql="""SELECT
            (SELECT count(*) FROM (SELECT * FROM before_rows EXCEPT ALL SELECT * FROM retained)) AS lost,
            (SELECT count(*) FROM (SELECT * FROM retained EXCEPT ALL SELECT * FROM before_rows)) AS gained"""),
            dict(name='added', sql="""SELECT encode(body_sha,'hex') AS sha,parser_version,status
                FROM after_rows WHERE parser='html_metadata' ORDER BY sha""")])
    assert observed == dict(changed=[dict(lost=0, gained=0)],
                            added=[dict(sha=key, parser_version=version, status='completed') for key in keys[:4]])
    no_op = daily.produce_html_metadata(**options, work=tmp_path/'no-op', expected_heads=complete['pins'])
    assert no_op['status'] == 'completed' and no_op['readings']['work_items'] == 0
    assert no_op['producers'] == {} and no_op['pins'] == complete['pins']


def test_scoped_html_metadata_bounds_stored_bytes_before_row_limit(tmp_path, clean_tree):
    payloads = [f'<html><head><title>Byte bound {i}</title></head><body>{i}</body></html>'.encode()
                for i in range(6)]
    value, engine, store = native_fixture(tmp_path, len(payloads), payloads=payloads, url_suffix='.html')
    records = ProducerRecords(root=tmp_path/'ledger')
    baseline = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    table_specs = {name: value['tables'][name] for name in ('captures', 'readings')}
    scope = tmp_path/'scope.parquet'
    pq.write_table(pa.table({'body_sha': sorted(sha256(data).hexdigest() for data in payloads)}), scope)
    options = dict(engine=engine, catalog_root=value['catalog_root'], raw_store=store,
        producer_records=records, tables_spec=table_specs,
        expected_heads={name: baseline['pins'][name] for name in table_specs},
        scope=dict(path=str(scope), **file_pin(scope)), batch_size=100,
        decided_at=value['decided_at'],
        unreadable_snapshot=unreadable_inventory(store, work=tmp_path/'unreadable'))
    with pytest.raises(ValueError, match='batch_bytes'):
        daily.produce_html_metadata(**options, batch_bytes=0, work=tmp_path/'invalid')
    assert not (tmp_path/'invalid').exists()

    # All six fit the row limit. A byte target smaller than their combined
    # stored size must instead produce multiple durable batches.
    stored = pq.read_table(value['body_inventory'], columns=['stored_bytes']).column('stored_bytes').to_pylist()
    bound = sum(stored)//2
    result = daily.produce_html_metadata(**options, batch_bytes=bound, work=tmp_path/'bounded')
    assert result['status'] == 'completed'
    batches = result['readings']['batches']
    assert 1 < len(batches) < len(payloads)
    assert sum(batch['work_items'] for batch in batches) == len(payloads)
    rows = [row for batch in batches for row in pq.read_table(batch['readings']).to_pylist()]
    assert {row['body_sha'] for row in rows} == {sha256(data).digest() for data in payloads}
    assert all(row['parser'] == 'html_metadata' and row['status'] == 'completed' for row in rows)
    assert result['pins']['captures'] == baseline['pins']['captures']


def test_scoped_html_metadata_uses_pinned_r2_listing_for_older_captures(tmp_path, clean_tree):
    from congress_api.retention.provenance_inventory import UnreadableInventory
    from test_daily_raw_listing import body_gets, body_key, fixture

    data = b'<!doctype html><html><head><title>Older capture</title></head><body>HTML source</body></html>'
    value, engine, bucket, store = fixture(tmp_path, [data], unpinned=(0,))
    records = ProducerRecords(root=tmp_path/'ledger')
    baseline = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert baseline['status'] == 'completed'
    tables_spec = {name: value['tables'][name] for name in ('captures', 'readings')}
    base = {name: baseline['pins'][name] for name in tables_spec}
    scope = tmp_path/'scope.parquet'
    pq.write_table(pa.table({'body_sha': [sha256(data).hexdigest()]}), scope)
    options = dict(engine=engine, catalog_root=value['catalog_root'], raw_store=store,
        producer_records=records, tables_spec=tables_spec, expected_heads=base,
        scope=dict(path=str(scope), **file_pin(scope)), batch_size=1, max_get_workers=2,
        decided_at=value['decided_at'], unreadable_snapshot=UnreadableInventory.from_qualified(store, qualified=[]))
    bucket.gets.clear()
    refused = daily.produce_html_metadata(**options, work=tmp_path/'without-listing')
    assert refused['status'] == 'raw_custody_required' and refused['readings']['missing_pins'] == 1
    assert refused['pins'] == base and refused['producers'] == {} and body_gets(bucket) == []

    key = body_key(data)
    metadata = bucket.head_object(Bucket='bucket', Key=key)
    listing = tmp_path/'listing.parquet'
    pq.write_table(pa.Table.from_pylist([dict(key=key, size=metadata['ContentLength'], etag=metadata['ETag'])],
                                       schema=daily.LISTING_SCHEMA), listing)
    produced = daily.produce_html_metadata(**options, work=tmp_path/'with-listing',
        body_listing=dict(path=str(listing), **file_pin(listing)))
    assert produced['status'] == 'completed' and produced['readings']['work_items'] == 1
    assert produced['readings']['raw_custody']['listing_etag'] == 1
    assert body_gets(bucket) == [dict(Key=key, IfMatch=metadata['ETag'], Range=None)]
    [batch] = produced['readings']['batches']
    [row] = pq.read_table(batch['readings']).to_pylist()
    assert (row['parser'], row['status'], row['body_sha']) == ('html_metadata', 'completed', sha256(data).digest())


def test_daily_html_delta_recovers_after_receipt_commit(tmp_path,clean_tree,monkeypatch):
    payloads=[f'<html><head><title>Daily page {n}</title></head><body>Evidence {n}</body></html>'.encode()
        for n in range(5)]
    value,engine,store=native_fixture(tmp_path,5,payloads=payloads,url_suffix='.html')
    records=ProducerRecords(root=tmp_path/'ledger')
    first=daily.produce_daily(dict(value,receipt_inventory=value['receipt_inventory'][:1]),
        engine=engine,raw_store=store,producer_records=records)
    old=sha256(payloads[0]).hexdigest()
    scope_file=tmp_path/'qualified-old-html.parquet'
    pq.write_table(pa.table({'body_sha':[old]}),scope_file)
    authority=dict(engine=engine,catalog_root=value['catalog_root'])
    table_specs={name:value['tables'][name] for name in ('captures','readings')}
    scoped=daily.produce_html_metadata(**authority,raw_store=store,producer_records=records,
        tables_spec=table_specs,expected_heads={name:first['pins'][name] for name in table_specs},
        scope=dict(path=str(scope_file),**file_pin(scope_file)),
        unreadable_snapshot=unreadable_inventory(store,work=tmp_path/'old-unreadable'),
        batch_size=1,decided_at=value['decided_at'],work=tmp_path/'old-html')
    assert scoped['status']=='completed' and scoped['readings']['work_items']==1
    # Commit every new receipt and leaf reading first. Receipt discovery must not be
    # the source of truth for the later derived retry.
    leaves=daily.produce_daily(dict(value,work=str(tmp_path/'new-leaves')),
        engine=engine,raw_store=store,producer_records=records)
    assert leaves['status']=='completed'
    new=sorted(sha256(data).hexdigest() for data in payloads[1:])
    decision=tmp_path/'settled-html-refusal.jsonl'
    decision.write_text(json.dumps(dict(id='d'*64,body_sha256=new[-1],parser='html_metadata',
        parser_version=readings.current_version('html_metadata'),reason='timeout',decided_by='readings',
        decided_at=value['decided_at'],supersedes=None))+'\n')
    imported=import_unreadable(store,decision,decided_at=value['decided_at'])
    policy=dict(captures=first['pins']['captures'],versions=compatible_versions.current_pins(),
        max_stored_bytes=1<<20)
    enabled=dict(value,derived_parsers=['html_metadata'],derived_scopes={'html_metadata':policy})
    def invoke(name,**changes):
        return daily.produce_daily(dict(enabled,work=str(tmp_path/name),**changes),
            engine=engine,raw_store=store,producer_records=records)
    bodies={row['body_sha'].hex():row for row in pq.read_table(value['body_inventory']).to_pylist()}
    missing_path=store.adapter.root/bodies[new[-2]]['relative_path']
    retained=missing_path.read_bytes();missing_path.unlink()
    # The derived pass appends once (ct-z4i9), so the missing body is the work it leaves.
    real_append=readings.append
    def stop_after_first(staged,**kwargs):
        assert staged['parser']=='html_metadata'
        real_append(staged,**kwargs)
        raise KeyboardInterrupt('interrupt after a derived native append')
    with monkeypatch.context() as patch:
        patch.setattr(readings,'append',stop_after_first)
        with pytest.raises(KeyboardInterrupt,match='derived native append'):
            invoke('interrupted')
    stopped=tables.resolve_tables(**authority,work=tmp_path/'stopped-daily-heads',tables=value['tables'])
    assert stopped['captures']==leaves['pins']['captures']
    assert stopped['readings']!=leaves['pins']['readings']
    assert records.find('readings',stopped['readings']) is not None
    partial=invoke('resumed-with-missing-body')
    assert partial['status']=='pending' and partial['new_receipt_keys']==[]
    derived=partial['producerreports']['html_metadata']
    assert derived['work_items']==1 and derived['pending_reads']==1
    assert derived['scope']['bodies_since_baseline']==4
    missing_path.write_bytes(retained)
    complete=invoke('resumed-complete')
    assert complete['status']=='completed' and complete['new_receipt_keys']==[]
    assert complete['producerreports']['html_metadata']['work_items']==1
    assert any(row['key']==imported['key'] for row in complete['provenance']['unreadable'])
    unchanged=invoke('unchanged')
    assert unchanged['status']=='completed' and unchanged['producerreports']['html_metadata']['work_items']==0
    assert unchanged['producerreports']['html_metadata']['read_bytes']==0 and unchanged['producers']=={}
    result=run_job(tmp_path/'daily-html-rows',engine,
        inputs=[tables.table_input('readings',unchanged['pins']['readings'])],steps=[],outputs=[],queries=[
        dict(name='rows',sql="SELECT encode(body_sha,'hex') AS sha,status FROM readings WHERE parser='html_metadata' ORDER BY sha"),
        dict(name='duplicates',sql='SELECT count(*) AS n FROM (SELECT body_sha,parser,parser_version FROM readings GROUP BY body_sha,parser,parser_version HAVING count(*)>1)')])
    assert result==dict(rows=[dict(sha=key,status='completed') for key in sorted([old,*new[:-1]])],duplicates=[dict(n=0)])


def html(name,pad=0):
    """An HTML page; `pad` hash-chained hex characters keep its stored (gzip) size apart."""
    filler=''.join(sha256(f'{name}{n}'.encode()).hexdigest() for n in range(pad//64+1))[:pad]
    return f'<html><head><title>{name}</title></head><body>{name} {filler}</body></html>'.encode()


def dated_receipts(tmp_path,value,store,writes):
    """Append receipts written on chosen days and families to a native_fixture value.

    `writes` holds (write_date, family, payload); each write is its own receipt.
    """
    from capture_qualification_helpers import write_qualified_bytes
    from congress_api.models.raw_fetch import BodyFile,FetchAttempt,FetchResult
    from congress_api.retention.body_store import BodyStore, LocalAdapter,LocalAdapter
    from congress_api.retention.receipt_writer import ReceiptWriter
    root=store.adapter.root;qualifications={}
    class QualifiedAdapter(LocalAdapter):
        def create(self,key,source,**kwargs):
            if key.startswith('receipts/'):
                qualifications[key]=write_qualified_bytes(root/key,source.read());return True
            return super().create(key,source,**kwargs)
    inventory=pq.read_table(value['body_inventory'])
    rows=inventory.to_pylist()
    for n,(day,family,data) in enumerate(writes):
        writer=ReceiptWriter(BodyStore(QualifiedAdapter(root)),identity=dict(job='capture',commit='a'*40,lockfile_digest='b'*64),
            run_id='dated'+str(n),write_date=day,archive_limits=None)
        entity=tmp_path/('dated-body'+str(n));entity.write_bytes(data);digest=sha256(data).hexdigest()
        url='https://docs.house.gov/dated'+str(n)+'.html'
        attempt=FetchAttempt(url,url,'2026-10-28T12:00:00Z','direct',200,None,{},(),True,
            BodyFile(entity,digest,len(data),'application/json',None,None,None))
        key,line=writer.write(FetchResult(attempt),family=family)
        value['receipt_inventory'].append(dict(key=key,path=str(root/key),qualification=qualifications[key]))
        capture=line['captures'][0];physical='bodies/sha256/'+digest[:2]+'/'+digest+capture['stored_suffix']
        if all(row['body_sha']!=bytes.fromhex(digest) for row in rows):
            rows.append(dict(body_sha=bytes.fromhex(digest),physical_key=physical,relative_path=physical,
                stored_bytes=capture['stored_bytes']))
    pq.write_table(pa.Table.from_pylist(rows,schema=inventory.schema),value['body_inventory'])
    return {row['body_sha'].hex():row['stored_bytes'] for row in rows}


def opened_bodies(monkeypatch):
    """Every body the html_metadata pass opens, in call order."""
    opened=[]
    real_execute=readings._execute_plan
    def counted(planned,**kwargs):
        if planned['parser']=='html_metadata':opened.append({item['body_sha'].hex() for item in kwargs['items']})
        return real_execute(planned,**kwargs)
    monkeypatch.setattr(readings,'_execute_plan',counted)
    return opened


@pytest.mark.parametrize('budget',['count','bytes'])
def test_daily_html_over_budget_reads_the_oldest_budget_and_carries_the_rest(tmp_path,clean_tree,monkeypatch,budget):
    # ct-hiec: a night past either derived budget reads the oldest budget's worth and carries
    # the rest to the next night instead of stopping at derived_budget_required.
    value,engine,store=native_fixture(tmp_path,1,payloads=[html('Baseline')],url_suffix='.html')
    x,y,z=html('Large X',pad=4000),html('Small Y'),html('Small Z')
    # Key order puts congress/ (day 29) first; day order puts documents/ (day 28) first. X is
    # captured first on day 29 and again on day 28, so its oldest capture is not its first.
    stored=dated_receipts(tmp_path,value,store,[('2026-10-29','congress/hearings',y),
        ('2026-10-29','congress/hearings',x),('2026-10-28','documents',z),('2026-10-28','documents',x)])
    X,Y,Z=(sha256(data).hexdigest() for data in (x,y,z))
    assert stored[X]>stored[Y]+stored[Z]
    records=ProducerRecords(root=tmp_path/'ledger')
    first=daily.produce_daily(dict(value,receipt_inventory=value['receipt_inventory'][:1]),
        engine=engine,raw_store=store,producer_records=records)
    leaves=daily.produce_daily(dict(value,work=str(tmp_path/'leaves')),engine=engine,raw_store=store,producer_records=records)
    assert first['status']==leaves['status']=='completed'
    policy=dict(captures=first['pins']['captures'],versions=compatible_versions.current_pins(),max_stored_bytes=1<<20)
    if budget=='count':
        limit=dict(max_work_items=2)
        # Oldest receipt day, then key: Z and X (day 28) before Y (day 29).
        nights=[({Z,X},dict(bodies=1,stored_bytes=stored[Y],unknown_sizes=0,oldest_day='2026-10-29')),({Y},None)]
    else:
        # Z fits; X would pass the bytes, so it waits, then reads alone though over budget.
        policy['max_stored_bytes']=stored[Z]+stored[Y]
        nights=[({Z},dict(bodies=2,stored_bytes=stored[X]+stored[Y],unknown_sizes=0,oldest_day='2026-10-28')),
            ({X},dict(bodies=1,stored_bytes=stored[Y],unknown_sizes=0,oldest_day='2026-10-29')),({Y},None)]
    enabled=dict(value,derived_parsers=['html_metadata'],derived_scopes={'html_metadata':policy},**limit if budget=='count' else {})
    opened=opened_bodies(monkeypatch)
    def night(name):
        report=daily.produce_daily(dict(enabled,work=str(tmp_path/name)),engine=engine,raw_store=store,producer_records=records)
        # Gate 5: the readings head each night moves has its record, and nothing else moves.
        assert report['status']=='completed' and set(report['producers'])<={'readings'}
        assert records.find('readings',report['pins']['readings']) is not None
        return report,report['producerreports']['html_metadata']
    for number,(read,carried) in enumerate(nights):
        report,derived=night('night-'+str(number))
        assert opened[number]==read and derived['work_items']==len(read)
        if carried:assert derived['carried']==carried and report['carried']=={'html_metadata':carried}
        else:assert 'carried' not in derived and 'carried' not in report
    settled,derived=night('settled')
    assert derived['work_items']==0 and 'carried' not in settled and settled['producers']=={}
    assert len(opened)==len(nights)
    rows=run_job(tmp_path/'carried-rows',engine,inputs=[tables.table_input('readings',settled['pins']['readings'])],
        steps=[],outputs=[],queries=[dict(name='rows',sql="""SELECT encode(body_sha,'hex') AS sha,count(*) AS n
            FROM readings WHERE parser='html_metadata' GROUP BY body_sha ORDER BY sha""")])['rows']
    baseline_sha=sha256(html('Baseline')).hexdigest()
    assert [row for row in rows if row['sha']!=baseline_sha]==[dict(sha=sha,n=1) for sha in sorted([X,Y,Z])]


def listed_fixture(tmp_path,payloads,unpinned):
    from test_daily_raw_listing import fixture
    value,engine,bucket,store=fixture(tmp_path,payloads,unpinned=unpinned)
    base=daily.produce_daily(dict(value,receipt_inventory=value['receipt_inventory'][:1]),engine=engine,raw_store=store)
    leaves=daily.produce_daily(dict(value,work=str(tmp_path/'leaves')),engine=engine,raw_store=store)
    assert base['status']==leaves['status']=='completed'
    policy=dict(captures=base['pins']['captures'],versions=compatible_versions.current_pins(),max_stored_bytes=1<<20)
    return dict(value,derived_parsers=['html_metadata'],derived_scopes={'html_metadata':policy}),engine,bucket,store,leaves


def test_daily_html_unknown_size_on_r2_is_read_alone_and_the_rest_carried(tmp_path,monkeypatch):
    # ct-hiec: an R2 capture with no stored size reads as 0 at admission and learns its size only
    # at custody. Mixed into one batch it would pass the byte budget there and refuse every night.
    from test_daily_raw_listing import body_key
    payloads=[html('Listed base'),html('Unpinned large',pad=4000),html('Pinned one'),html('Pinned two')]
    enabled,engine,bucket,store,_=listed_fixture(tmp_path,payloads,unpinned={1,2})
    size=lambda data:bucket.head_object(Bucket='bucket',Key=body_key(data))['ContentLength']
    big,one,two=(sha256(data).hexdigest() for data in payloads[1:])
    enabled['derived_scopes']['html_metadata']['max_stored_bytes']=size(payloads[1])-1
    opened=opened_bodies(monkeypatch)
    def night(name):
        report=daily.produce_daily(dict(enabled,work=str(tmp_path/name)),engine=engine,raw_store=store)
        assert report['status']=='completed',report['producerreports'].get('html_metadata')
        return report['producerreports']['html_metadata']
    alone=night('unknown-alone')
    assert opened==[{big}] and alone['work_items']==1 and alone['budget']['stored_bytes']==size(payloads[1])
    # The carried bytes are the known sizes only; the unknown one is counted, not guessed.
    assert alone['carried']==dict(bodies=2,stored_bytes=size(payloads[3]),unknown_sizes=1,oldest_day='2026-10-28')
    second=night('unknown-second')
    assert opened[1]=={one} and second['carried']==dict(bodies=1,stored_bytes=size(payloads[3]),
        unknown_sizes=0,oldest_day='2026-10-28')
    last=night('pinned-last')
    assert opened[2]=={two} and 'carried' not in last
    assert night('settled')['work_items']==0 and len(opened)==3


def test_daily_html_unknown_local_size_refuses_without_opening_a_body(tmp_path,monkeypatch):
    # The refusal that survives ct-hiec: a local capture with no stored size cannot be budgeted.
    from congress_api.retention.body_store import BodyStore, LocalAdapter,LocalAdapter
    enabled,engine,_,_,leaves=listed_fixture(tmp_path,[html('Local base'),html('Unpinned local')],unpinned={1})
    store=BodyStore(LocalAdapter(tmp_path/'raw'))
    def forbidden(planned,**kwargs):
        if planned['parser']=='html_metadata':raise AssertionError('Body opened before derived budget admission')
        return real(planned,**kwargs)
    real=readings._execute_plan
    monkeypatch.setattr(readings,'_execute_plan',forbidden)
    refused=daily.produce_daily(dict(enabled,work=str(tmp_path/'refused')),engine=engine,raw_store=store)
    assert refused['status']=='derived_budget_required' and refused['pins'] is None
    derived=refused['producerreports']['html_metadata']
    assert derived['budget']['missing_sizes']==1 and derived['budget']['work_items']==1
    after=tables.resolve_tables(engine=engine,catalog_root=enabled['catalog_root'],work=tmp_path/'after-heads',
        tables=enabled['tables'])
    assert after==leaves['pins']


def test_daily_html_reconsiders_superseded_baseline_refusals(tmp_path,clean_tree):
    payloads=[f'<html><head><title>Baseline refusal {n}</title></head><body>Body {n}</body></html>'.encode()
        for n in range(2)]
    value,engine,store=native_fixture(tmp_path,2,payloads=payloads,url_suffix='.html')
    records=ProducerRecords(root=tmp_path/'ledger')
    base=daily.produce_daily(value,engine=engine,raw_store=store,producer_records=records)
    keys=[sha256(data).hexdigest() for data in payloads]
    version=readings.current_version('html_metadata')
    def save(name,rows):
        path=tmp_path/(name+'.jsonl')
        path.write_text(''.join(json.dumps(row)+'\n' for row in rows))
        return import_unreadable(store,path,decided_at=value['decided_at'])
    def decision(identifier,body,parser='html_metadata',supersedes=None):
        return dict(id=identifier*64,body_sha256=body,parser=parser,
            parser_version=readings.current_version(parser),reason='timeout',decided_by='readings',
            decided_at=value['decided_at'],supersedes=supersedes)
    original=save('baseline-refusals',[decision('a',keys[0]),decision('b',keys[1])])
    policy=dict(captures=base['pins']['captures'],versions=compatible_versions.current_pins(),
        max_stored_bytes=1<<20)
    enabled=dict(value,derived_parsers=['html_metadata'],derived_scopes={'html_metadata':policy})
    def invoke(name):
        return daily.produce_daily(dict(enabled,work=str(tmp_path/name)),
            engine=engine,raw_store=store,producer_records=records)
    settled=invoke('baseline-settled')
    assert settled['status']=='completed' and settled['producerreports']['html_metadata']['work_items']==0
    # A correction supersedes the metadata refusal without replacing it with a
    # current metadata refusal. The maintained selection must reopen that pair.
    correction=save('corrections',[decision('c',keys[0],parser='html',supersedes='a'*64),
        decision('d',keys[1],supersedes='b'*64)])
    reopened=invoke('baseline-reopened')
    assert reopened['status']=='completed' and reopened['new_receipt_keys']==[]
    derived=reopened['producerreports']['html_metadata']
    assert derived['work_items']==1 and derived['read_bytes']>0
    assert derived['scope']['bodies_since_baseline']==0
    assert derived['scope']['reconsidered_baseline_bodies']==2
    assert {row['key'] for row in reopened['provenance']['unreadable']}=={original['key'],correction['key']}
    unchanged=invoke('completed-and-replacement-active')
    assert unchanged['status']=='completed' and unchanged['producerreports']['html_metadata']['work_items']==0
    assert unchanged['producerreports']['html_metadata']['read_bytes']==0 and unchanged['producers']=={}
    rows=run_job(tmp_path/'reopened-reading',engine,
        inputs=[tables.table_input('readings',unchanged['pins']['readings'])],steps=[],outputs=[],queries=[
        dict(name='rows',sql="SELECT encode(body_sha,'hex') AS sha,parser_version,status FROM readings WHERE parser='html_metadata'")])['rows']
    assert rows==[dict(sha=keys[0],parser_version=version,status='completed')]


def test_target_schema_mismatch_refuses_before_any_producer_record_write_or_body_fetch(tmp_path, clean_tree, monkeypatch):
    """ct-eav2: plant a new nullable column on a writer and prove no producer record write or body fetch runs."""
    from congress_api.lake import appearance_records, meeting_records
    from congress_api.retention.body_store import BodyStore, LocalAdapter

    value, engine, store = native_fixture(tmp_path, 1)
    meeting_ref = dict(namespace=['archive'], name='meeting_records')
    appearance_ref = dict(namespace=['archive'], name='appearance_records')
    tables.create_table(
        engine=engine, work=tmp_path / 'create-meetings', catalog_root=value['catalog_root'],
        table=meeting_ref, schema=tables.load_schema('meeting_records'), location=tmp_path / 'lake-meetings',
    )
    tables.create_table(
        engine=engine, work=tmp_path / 'create-appearances', catalog_root=value['catalog_root'],
        table=appearance_ref, schema=tables.load_schema('appearance_records'), location=tmp_path / 'lake-appearances',
    )
    value['tables'] = dict(value['tables'], meeting_records=meeting_ref, appearance_records=appearance_ref)

    # Plant a new nullable column on appearance_records that the target Iceberg table lacks.
    planted_schema = appearance_records.ARROW_SCHEMA.append(
        pa.field('planted_nullable_column', pa.list_(pa.string()), nullable=True)
    )
    monkeypatch.setattr(appearance_records, 'ARROW_SCHEMA', planted_schema)

    ledger = tmp_path / 'ledger'
    records = ProducerRecords(root=ledger)
    effects = []
    real_owe, real_write = records.owe, records.write
    monkeypatch.setattr(records, 'owe', lambda *a, **kw: (effects.append('owe'), real_owe(*a, **kw))[1])
    monkeypatch.setattr(records, 'write', lambda *a, **kw: (effects.append('write'), real_write(*a, **kw))[1])

    class NoBodyFetchAdapter(LocalAdapter):
        def get(self, *args, **kwargs):
            raise AssertionError('raw_store.get called before target schema check')

    # Also remove local body files so any local body open would fail immediately if reached.
    for body_file in (tmp_path / 'raw/bodies').rglob('*'):
        if body_file.is_file():
            body_file.unlink()

    with pytest.raises(ValueError, match=r'appearance_records.*planted_nullable_column'):
        daily.produce_daily(
            dict(value, work=str(tmp_path / 'refused-run')),
            engine=engine,
            raw_store=BodyStore(NoBodyFetchAdapter(tmp_path / 'raw')),
            producer_records=records,
        )
    assert effects == []
    assert not ledger.exists() or list(ledger.rglob('*')) == []



@pytest.mark.parametrize('stored,passes', [('same', True), ('nothing', False), ('other', False)])
def test_an_unacknowledged_producer_record_write_is_looked_for_before_it_fails(stored, passes):
    """Run 44087092120: the record's PUT timed out after the table had moved. The record is
    create-once with known bytes, so a lost response is checked against the store, not assumed lost."""
    from io import BytesIO
    from congress_api.lake.producer_records import ProducerRecords, encode, key_for
    record = dict(version=1, input='captures', job='packages/congress_api/src/congress_api/lake/daily.py', commit='a' * 40,
                  selector=dict(kind='native_table', table_uuid='abcdef01', snapshot=7, schema_id=0, metadata_location='s3://b/m.json'))
    data, key = encode(record), key_for(record['selector'])

    class Missing(Exception):
        response = {'Error': {'Code': 'NoSuchKey'}}

    class Client:
        puts = 0
        def put_object(self, **request):
            self.puts += 1
            assert request['Key'] == key and request['IfNoneMatch'] == '*'
            raise TimeoutError('Read timeout on endpoint URL')
        def get_object(self, *, Bucket, Key):
            if stored == 'nothing':
                raise Missing()
            return dict(Body=BytesIO(data if stored == 'same' else b'{"another": "record"}'), ETag='"e"')

    client = Client()
    ledger = ProducerRecords({}, client=client, bucket='raw')
    if passes:
        assert ledger.write(record)['key'] == key and client.puts == 1
    else:
        with pytest.raises(TimeoutError, match='Read timeout'):
            ledger.write(record)


def test_scoped_recovery_uses_1pk_point_lookup_and_snapshot_metadata_without_except_all(tmp_path, clean_tree):
    from congress_api.lake import captures, filenames

    value, engine, store = native_fixture(tmp_path, 1)
    records = ProducerRecords(root=tmp_path / 'ledger')
    base_run = daily.produce_daily(value, engine=engine, raw_store=store, producer_records=records)
    assert base_run['status'] == 'completed'
    base_pins = base_run['pins']

    # Export 1 existing capture row + 1 existing filename row as schema templates, then synthesize a fresh 1-row recovery.
    from congress_api.retention.provenance import parquet_output
    run_job(
        tmp_path / 'templates', engine,
        inputs=[tables.table_input('c', base_pins['captures']), tables.table_input('f', base_pins['filename_readings'])],
        steps=[],
        outputs=[
            parquet_output(tmp_path / 'templates', 'cap', 'SELECT * FROM c LIMIT 1', ['receipt_key']),
            parquet_output(tmp_path / 'templates', 'fn', 'SELECT * FROM f LIMIT 1', filenames.PK),
        ],
    )
    cap_tbl = pq.read_table(tmp_path / 'templates/cap.parquet')
    cap_row = cap_tbl.to_pylist()[0]
    recovery_key = 'receipts/recovery/2026-11-19/one-row.jsonl.gz'
    recovery_url = 'https://docs.house.gov/recovery-one.pdf'
    cap_row.update(
        receipt_key=recovery_key,
        mode='retained_import',
        original_url=recovery_url,
        mapping_version=captures.current_version(),
    )
    cap_stage = tmp_path / 'recovery-capture.parquet'
    pq.write_table(pa.Table.from_pylist([cap_row], schema=cap_tbl.schema), cap_stage)

    fn_tbl = pq.read_table(tmp_path / 'templates/fn.parquet')
    fn_row = fn_tbl.to_pylist()[0]
    fn_row.update(
        filename='recovery-one.pdf',
        source_url=recovery_url,
        catalog_version=filenames.current_version(),
    )
    fn_stage = tmp_path / 'recovery-filename.parquet'
    pq.write_table(pa.Table.from_pylist([fn_row], schema=fn_tbl.schema), fn_stage)

    prepared = dict(
        base=base_pins,
        versions={'captures': captures.current_version(), 'filename_readings': filenames.current_version()},
        decided_at='2026-11-19T12:00:00Z',
        receipt_key=recovery_key,
        filename_pairs=[['recovery-one.pdf', recovery_url]],
        stages={
            'captures': dict(path=str(cap_stage), **file_pin(cap_stage)),
            'filename_readings': dict(path=str(fn_stage), **file_pin(fn_stage)),
        },
    )
    work = tmp_path / 'scoped-recovery'
    result = daily.append_scoped_recovery(
        prepared, engine=engine, catalog_root=value['catalog_root'],
        targets=value['tables'], producer_records=records, work=work,
    )
    assert result['pins']['captures']['snapshot'] != base_pins['captures']['snapshot']
    assert result['pins']['filename_readings']['snapshot'] != base_pins['filename_readings']['snapshot']
    # Inspect the verification job: literal 1-PK WHERE predicate, NO EXCEPT ALL, NO full-table count(*) delta!
    verify_job = json.loads((work / 'attempt-1/verify-append-captures/job.json').read_text())
    sqls = {q['name']: q['sql'] for q in verify_job['queries']}
    assert 'EXCEPT ALL' not in ' '.join(sqls.values())
    assert 'added' not in sqls  # Iceberg snapshot summary proved exact total-records/added-records delta!
    assert f'"receipt_key"=\'{recovery_key}\'' in sqls['before_hit']
    assert f'"receipt_key"=\'{recovery_key}\'' in sqls['after_hash']
    assert recovery_key in result['receipt_keys']

    # Explicit deep_verify=True still runs full EXCEPT ALL when requested.
    cap_row2 = dict(cap_row, receipt_key='receipts/recovery/2026-11-19/two-row.jsonl.gz')
    cap_stage2 = tmp_path / 'recovery-capture-2.parquet'
    pq.write_table(pa.Table.from_pylist([cap_row2], schema=cap_tbl.schema), cap_stage2)
    fn_stage2 = tmp_path / 'recovery-filename-empty.parquet'
    pq.write_table(fn_tbl.slice(0, 0), fn_stage2)
    prepared2 = dict(
        base=result['pins'],
        versions=prepared['versions'],
        decided_at='2026-11-19T12:05:00Z',
        receipt_key=cap_row2['receipt_key'],
        filename_pairs=[],
        stages={
            'captures': dict(path=str(cap_stage2), **file_pin(cap_stage2)),
            'filename_readings': dict(path=str(fn_stage2), **file_pin(fn_stage2)),
        },
    )
    deep_work = tmp_path / 'scoped-recovery-deep'
    deep_result = daily.append_scoped_recovery(
        prepared2, engine=engine, catalog_root=value['catalog_root'],
        targets=value['tables'], producer_records=records, work=deep_work, deep_verify=True,
    )
    deep_job = json.loads((deep_work / 'attempt-1/verify-append-captures/job.json').read_text())
    assert 'EXCEPT ALL' in deep_job['queries'][0]['sql']
    assert cap_row2['receipt_key'] in deep_result['receipt_keys']


def test_producer_records_lineage_caches_immutable_metadata_reads():
    """ct-9bze: immutable Iceberg metadata JSONs are parsed at most once per ProducerRecords instance."""
    from io import BytesIO

    payload = json.dumps({
        'snapshots': [
            {'snapshot-id': 1, 'summary': {'operation': 'append'}},
            {'snapshot-id': 2, 'parent-snapshot-id': 1, 'summary': {'operation': 'append'}},
        ],
    }).encode()
    reads = []

    class FakeClient:
        def get_object(self, *, Bucket, Key):
            reads.append((Bucket, Key))
            return {'Body': BytesIO(payload), 'ETag': '"etag-1"'}

    records = ProducerRecords(client=FakeClient(), bucket='derived-bucket')
    location = 's3://derived-bucket/warehouse/captures/metadata/v1.metadata.json'
    first = records.lineage(location)
    second = records.lineage(location)
    assert first == {1: (None, 'append'), 2: (1, 'append')}
    assert second == first
    assert reads == [('derived-bucket', 'warehouse/captures/metadata/v1.metadata.json')]


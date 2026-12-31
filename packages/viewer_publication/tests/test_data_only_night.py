"""ct-pz32: a night only new receipts can explain needs no cause record, inside its tripwires."""
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication.data_only_night import (COLUMN_LOSS_FLOOR, DATA_ONLY_CAUSE, FILE_ROWS_PER_RECEIPT, GROUP_FLOOR,
                                                GROUP_ROWS_PER_RECEIPT, RECAPTURED_PAGES, REMOVED_DOCUMENTS,
                                                column_values, data_only_causes, recaptured_pages, unattended_causes)

PROFILE = dict(parser_versions={'html_metadata': 'c226'}, file_hashes={'model/sql/list.sql': 'a' * 64, 'model/sql/detail.sql': 'b' * 64})
INPUTS = dict(profile=PROFILE, entity_digests={'members': 'm' * 64}, provenance=[dict(key='provenance/reviews/r.jsonl', etag='"1"')],
              unprofiled_inputs=dict(producer_versions={'captures': 'c' * 64}, job_pins={'model_spec': 's' * 64, 'daily': 'd' * 64}))
LIVE_KEYS = ['receipts/documents/2026-11-16/a.jsonl.gz', 'receipts/house/pages/2026-11-16/b.jsonl.gz']
NEW_KEY = 'receipts/documents/2026-11-17/c.jsonl.gz'
NIGHT = [f'receipts/house/pages/2026-11-17/{n:04}.jsonl.gz' for n in range(1173)]   # the first measured night's size
REAL = Path(__file__).parent / 'fixtures/data-only-night'
ROWS = {'list.parquet': 400_000, 'detail.parquet': 300_000, 'url_state.parquet': 1_200_000, 'recoveries.parquet': 12_000,
        'channels.parquet': 100}


def group(file, name, count, cause='value differs on matched key', status='unverified', **extra):
    if name.startswith('changed ') and cause == 'value differs on matched key':
        extra.setdefault('value', True)  # as release_comparison.value_group marks a changed column
    return dict(file=file, group=name, cause=cause, count=count, status=status, **extra)


def link_rule(ok=True, **found):
    """The link rule's report: counts and answers for each kind, as release_comparison writes it."""
    rule = dict(ok=ok, missing=0, dangling=0, published_and_retired=0, demoted=0, unchecked=[])
    for prefix in ('', 'lookup_', 'address_'):
        rule.update({prefix + 'changed': 0, prefix + 'changed_answers': []})
    rule.update(found)
    return rule


def report(*groups, link_ok=True, rule=None):
    return dict(link_rule=rule or link_rule(link_ok), failing=[g for g in groups if g['status'] != 'verified'],
                files={name: dict(rows=dict(base=rows, candidate=rows), groups=[{k: v for k, v in g.items() if k != 'file'}
                                                                                 for g in groups if g['file'] == name])
                       for name, rows in ROWS.items()})


def live(keys=LIVE_KEYS, **changes):
    return dict(release_id='1' * 64, key='viewer-publications/releases/1/inputs/x.json', record=dict(INPUTS, **changes),
                receipt_keys=list(keys))


@pytest.fixture
def releases(tmp_path):
    """Two releases whose one file has a full column and a sparse one, written by the caller."""
    def write(name, titles, notes):
        (tmp_path / name).mkdir()
        pq.write_table(pa.table({'title': titles, 'note': pa.array(notes, pa.string()),
                                 'tags': pa.array([[t] if t else [] for t in titles], pa.list_(pa.string()))}),
                       tmp_path / name / 'list.parquet')
        return tmp_path / name
    return write


@pytest.fixture
def decide(releases):
    base = releases('base', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    same = releases('same', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    def run(value, *, record=INPUTS, records=None, keys=(*LIVE_KEYS, *NIGHT), candidate_dir=same, link_proof=None):
        return data_only_causes(value, candidate_record=record, live_records=[live()] if records is None else records,
                                candidate_receipt_keys=list(keys), base_dir=base, candidate_dir=candidate_dir, link_proof=link_proof)
    return run


def test_every_group_of_a_night_built_from_the_live_inputs_is_attributed_without_a_record(decide):
    value = report(group('list.parquet', 'changed title', 1097), group('list.parquet', 'added rows', 478, 'no surviving link key'),
                   group('url_state.parquet', 'removed URLs', -680, 'unexplained', 'unexplained'),
                   group('recoveries.parquet', 'changed bytes, no key or value difference found', 0, 'unexplained', 'unexplained', flag=True))
    entries, reasons, facts = decide(value)
    assert reasons == []
    assert [(e['id'], e['count']) for e in entries] == [
        ('list.parquet|changed title|value differs on matched key', 1097), ('list.parquet|added rows|no surviving link key', 478),
        ('url_state.parquet|removed URLs|unexplained', -680),
        ('recoveries.parquet|changed bytes, no key or value difference found|unexplained', 0)]
    assert all(e['cause'] == DATA_ONLY_CAUSE and e['disposition'] == 'explained' and e['automatic'] and e['tickets'] == ['ct-pz32']
               for e in entries)
    assert (facts['live_receipts'], facts['new_receipt_keys'], facts['groups'], facts['columns_compared']) == (2, NIGHT, 4, 3)
    from congress_api.lake.versions import version_digest
    assert facts['profile_sha256'] == version_digest(packages={}, files={}, values=PROFILE)


@pytest.mark.parametrize('change,names', [
    (dict(profile=dict(PROFILE, file_hashes=dict(PROFILE['file_hashes'], **{'model/sql/list.sql': 'c' * 64}))),
     'profile.file_hashes.model/sql/list.sql'),
    (dict(profile=dict(PROFILE, parser_versions={'html_metadata': 'next'})), 'profile.parser_versions.html_metadata'),
    (dict(entity_digests={'members': 'n' * 64}), 'entity_digests.members'),
    (dict(provenance=[dict(key='provenance/reviews/r.jsonl', etag='"2"')]), 'provenance'),
    (dict(unprofiled_inputs=dict(INPUTS['unprofiled_inputs'], producer_versions={'captures': 'e' * 64})),
     'unprofiled_inputs.producer_versions.captures'),
    (dict(unprofiled_inputs=dict(INPUTS['unprofiled_inputs'], job_pins={'model_spec': 's' * 64, 'daily': 'f' * 64})),
     'unprofiled_inputs.job_pins.daily'),
])
def test_a_changed_definition_pin_decision_or_producer_is_not_a_data_only_night(decide, change, names):
    entries, reasons, _ = decide(report(group('list.parquet', 'changed title', 3)), record=dict(INPUTS, **change))
    assert entries == [] and reasons == [f'data-only night: the candidate differs from the live release in {names}']
    # Every refusal found is named, not only the first: here also a night over its cap.
    stopped = decide(report(group('list.parquet', 'changed title', 9000), link_ok=False), record=dict(INPUTS, **change))[1]
    assert len(stopped) == 3 and stopped[0] == 'data-only night: the link rule failed (not ok)'


def test_an_input_neither_side_names_cannot_be_called_equal(decide):
    value = report(group('list.parquet', 'changed title', 3))
    old = live(); del old['record']['unprofiled_inputs']
    assert decide(value, records=[old])[1] == ['data-only night: the live release keeps no unprofiled_inputs to compare with']
    bare = {k: v for k, v in INPUTS.items() if k != 'unprofiled_inputs'}
    assert decide(value, record=bare, records=[old])[1] == ['data-only night: the candidate names no unprofiled_inputs']


def test_daily_qualification_provenance_may_grow_while_decisions_and_removed_ledgers_stop(tmp_path, releases):
    """Review 7b: daily capture appends receipt-bound provenance/qualifications/ ledgers without
    stopping a mixed data-only night, while decision edits, removed ledgers or unknown receipts stop."""
    import hashlib
    from congress_api.retention.provenance import file_pin
    from congress_api.retention.qualification_facts import build_qualification_fact
    from congress_shared.custody import verify_local_file
    from corpus_recovery.qualification import qualify

    base = releases('qbase', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    cand = releases('qcand', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    bad_pdf = tmp_path / 'bad.pdf'
    bad_pdf.write_bytes(b'%PDF-1.7\ntruncated')
    q_rec = qualify(verify_local_file(bad_pdf), tmp_path / 'qcache')

    q_key_1 = 'provenance/qualifications/20261116T120000Z-' + '1' * 64 + '.jsonl'
    q_key_2 = 'provenance/qualifications/20261117T120000Z-' + '2' * 64 + '.jsonl'
    q_path_2 = tmp_path / 'q2.jsonl'
    fact_2 = build_qualification_fact(q_rec, requested_url='https://fixture.test/doc.pdf', url='https://fixture.test/doc.pdf',
                                      receipt_key=NIGHT[0], retrieved_at='2026-11-17T12:00:00Z', http_status=200,
                                      headers={'Content-Type': 'application/pdf'})
    q_bytes_2 = (json.dumps(fact_2, sort_keys=True) + '\n').encode()
    q_path_2.write_bytes(q_bytes_2)
    etag_1 = '"' + 'a' * 32 + '"'
    etag_2 = '"' + hashlib.md5(q_bytes_2).hexdigest() + '"'

    live_prov = [*INPUTS['provenance'], dict(key=q_key_1, etag=etag_1)]
    cand_prov = [*live_prov, dict(key=q_key_2, etag=etag_2)]
    val = report(group('list.parquet', 'changed title', 5))

    entries, reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=cand_prov),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        qualification_files=[dict(key=q_key_2, path=str(q_path_2), **file_pin(q_path_2))],
    )
    assert reasons == [] and len(entries) == 1

    # Dropping or mutating an existing live qualification ledger stops the night.
    _, dropped_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*INPUTS['provenance'], dict(key=q_key_2, etag=etag_2)]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
    )
    assert dropped_reasons == ['data-only night: the candidate differs from the live release in provenance']

    # Citing an unknown receipt outside candidate_receipt_keys stops the night.
    q_path_unknown = tmp_path / 'q-unknown.jsonl'
    fact_unknown = build_qualification_fact(q_rec, requested_url='https://fixture.test/doc.pdf', url='https://fixture.test/doc.pdf',
                                            receipt_key='receipts/documents/2026-11-19/outside.jsonl.gz',
                                            retrieved_at='2026-11-19T12:00:00Z', http_status=200)
    raw_unk = (json.dumps(fact_unknown, sort_keys=True) + '\n').encode()
    q_path_unknown.write_bytes(raw_unk)
    _, unk_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=q_key_2, etag='"' + hashlib.md5(raw_unk).hexdigest() + '"')]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        qualification_files=[dict(key=q_key_2, path=str(q_path_unknown), **file_pin(q_path_unknown))],
    )
    assert any('cites unknown receipts' in r for r in unk_reasons)

    # Review 7c: unbound records (receipt_key=None) and retryable=True records citing unknown receipts also stop.
    from dataclasses import asdict
    from datetime import datetime, timezone
    from corpus_recovery.qualification import QualificationConfig, _finish, _identity

    q_path_unbound = tmp_path / 'q-unbound.jsonl'
    fact_unbound = build_qualification_fact(q_rec, requested_url='https://fixture.test/doc.pdf', url='https://fixture.test/doc.pdf',
                                            receipt_key=None, retrieved_at='2026-11-17T12:00:00Z', http_status=200)
    raw_unb = (json.dumps(fact_unbound, sort_keys=True) + '\n').encode()
    q_path_unbound.write_bytes(raw_unb)
    _, unb_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=q_key_2, etag='"' + hashlib.md5(raw_unb).hexdigest() + '"')]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        qualification_files=[dict(key=q_key_2, path=str(q_path_unbound), **file_pin(q_path_unbound))],
    )
    assert any('unbound' in r for r in unb_reasons)

    retry_rec = _finish({
        'body_sha256': q_rec['body_sha256'], 'body_bytes': q_rec['body_bytes'],
        'validator': _identity(), 'config': asdict(QualificationConfig()),
        'status': 'unresolved', 'media_type': 'application/pdf', 'reason': 'worker_timeout', 'retryable': True,
    })
    q_path_retry_unk = tmp_path / 'q-retry-unk.jsonl'
    fact_retry_unk = build_qualification_fact(retry_rec, requested_url='https://fixture.test/doc.pdf', url='https://fixture.test/doc.pdf',
                                              receipt_key='receipts/documents/2026-11-19/outside-retry.jsonl.gz',
                                              retrieved_at='2026-11-19T12:00:00Z', http_status=200)
    raw_ru = (json.dumps(fact_retry_unk, sort_keys=True) + '\n').encode()
    q_path_retry_unk.write_bytes(raw_ru)
    _, ru_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=q_key_2, etag='"' + hashlib.md5(raw_ru).hexdigest() + '"')]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        qualification_files=[dict(key=q_key_2, path=str(q_path_retry_unk), **file_pin(q_path_retry_unk))],
    )
    assert any('cites unknown receipts' in r for r in ru_reasons)


def test_daily_unreadable_provenance_may_grow_only_for_bounded_automated_additions(tmp_path, releases):
    """Daily ingest may append bounded automated producer unreadable ledgers on a data-only night."""
    import hashlib
    from congress_api.retention.provenance import file_pin
    from viewer_publication.data_only_night import UNREADABLE_RECORDS

    base = releases('ubase', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    cand = releases('ucand', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    u_key_1 = 'provenance/unreadable/readings-20261116.jsonl'
    u_key_2 = 'provenance/unreadable/readings-20261122.jsonl'

    def write_ledger(name, rows):
        p = tmp_path / name
        raw = b''.join((json.dumps(r, sort_keys=True, separators=(',', ':')) + '\n').encode() for r in rows)
        p.write_bytes(raw)
        return p, '"' + hashlib.md5(raw).hexdigest() + '"'

    def row(idx, *, decided_by='readings', supersedes=None, reason='parser_timeout'):
        return dict(
            id=f'unr-{idx:04d}',
            body_sha256=f'{idx + 1:064x}',
            parser='html',
            parser_version='v1',
            reason=reason,
            decided_by=decided_by,
            decided_at='2026-11-22T12:00:00Z',
            supersedes=supersedes,
        )

    u_path_2, etag_2 = write_ledger('u2.jsonl', [row(1)])
    live_prov = [*INPUTS['provenance'], dict(key=u_key_1, etag='"' + 'a' * 32 + '"')]
    cand_prov = [*live_prov, dict(key=u_key_2, etag=etag_2)]
    val = report(group('list.parquet', 'changed title', 5))

    entries, reasons, facts = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=cand_prov),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        unreadable_files=[dict(key=u_key_2, path=str(u_path_2), **file_pin(u_path_2))],
    )
    assert reasons == [] and len(entries) == 1
    assert facts['added_unreadable_files'] == [u_key_2]
    assert facts['caps']['unreadable_records'] == UNREADABLE_RECORDS

    # Dropping or mutating an existing live unreadable ledger stops the night.
    _, dropped_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*INPUTS['provenance'], dict(key=u_key_2, etag=etag_2)]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
    )
    assert dropped_reasons == ['data-only night: the candidate differs from the live release in provenance']

    # Missing verified local file or ETag mismatch stops the night.
    _, missing_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=cand_prov),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
    )
    assert any('lacks verified files' in r for r in missing_reasons)

    _, mismatch_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=u_key_2, etag='"' + 'b' * 32 + '"')]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        unreadable_files=[dict(key=u_key_2, path=str(u_path_2), **file_pin(u_path_2))],
    )
    assert any('do not match candidate ETag' in r for r in mismatch_reasons)

    # Superseding/withdrawing prior unreadable decisions stops the night.
    u_sup, etag_sup = write_ledger('u-sup.jsonl', [row(2, supersedes='unr-0001', reason='withdrawn')])
    _, sup_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=u_key_2, etag=etag_sup)]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        unreadable_files=[dict(key=u_key_2, path=str(u_sup), **file_pin(u_sup))],
    )
    assert any('supersedes or withdraws' in r for r in sup_reasons)

    # Non-automated writer (e.g., owner decision) stops the night.
    u_owner, etag_owner = write_ledger('u-owner.jsonl', [row(3, decided_by='owner')])
    _, owner_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=u_key_2, etag=etag_owner)]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        unreadable_files=[dict(key=u_key_2, path=str(u_owner), **file_pin(u_owner))],
    )
    assert any('not written by an automated producer' in r for r in owner_reasons)

    # Exceeding the per-night cap stops the night.
    u_big, etag_big = write_ledger('u-big.jsonl', [row(i) for i in range(UNREADABLE_RECORDS + 1)])
    _, big_reasons, _ = data_only_causes(
        val, candidate_record=dict(INPUTS, provenance=[*live_prov, dict(key=u_key_2, etag=etag_big)]),
        live_records=[live(provenance=live_prov)],
        candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=base, candidate_dir=cand,
        unreadable_files=[dict(key=u_key_2, path=str(u_big), **file_pin(u_big))],
    )
    assert any(f'more than the {UNREADABLE_RECORDS}' in r for r in big_reasons)


def test_any_kept_input_of_the_live_release_with_the_same_inputs_serves_and_every_kept_receipt_counts_as_live(decide):
    older = live(keys=['receipts/documents/2026-11-15/z.jsonl.gz'], entity_digests={'members': 'o' * 64})
    value = report(group('list.parquet', 'added rows', 2, 'no surviving link key'))
    # The older input's receipt is live too: a candidate without it dropped a receipt.
    assert 'absent from the candidate' in decide(value, records=[older, live()])[1][0]
    for records in ([older, live()], [live(), older]):
        entries, reasons, facts = decide(value, records=records, keys=[*LIVE_KEYS, 'receipts/documents/2026-11-15/z.jsonl.gz', NEW_KEY])
        assert reasons == [] and len(entries) == 1 and facts['live_receipts'] == 3 and facts['new_receipt_keys'] == [NEW_KEY]
    # A refusal compares with the nearest kept input, wherever it sorts.
    off = dict(INPUTS, entity_digests={'members': 'p' * 64})
    assert [decide(value, record=off, records=records)[1][0] for records in ([older, live()], [live(), older])] == [
        'data-only night: the candidate differs from the live release in entity_digests.members'] * 2


def test_receipts_must_only_grow_and_something_new_must_have_been_read(decide):
    value = report(group('list.parquet', 'changed title', 3))
    assert decide(value, keys=[LIVE_KEYS[0], NEW_KEY])[1] == [
        f"data-only night: 1 receipts the live release read are absent from the candidate (first ['{LIVE_KEYS[1]}'])"]
    assert decide(value, keys=LIVE_KEYS)[1] == [
        'data-only night: the candidate read no receipt the live release did not, so nothing explains a difference']
    # Even with nothing failing: a difference-free night is the traced proof's, and no receipt is no explanation.
    assert decide(report(), keys=LIVE_KEYS)[1]
    assert decide(value, records=[live(keys=[])])[1] == ['data-only night: the live release has no receipt set to compare with']
    assert decide(report(group('list.parquet', 'changed title', 3), link_ok=False))[1] == ['data-only night: the link rule failed (not ok)']


def test_a_catch_up_approves_itself_and_only_the_share_of_a_file_bounds_a_backlog(decide):
    """After a stopped night the next one carries two nights of receipts. No count of nights is
    kept: the caps follow the receipts, and 2% of a file is the ceiling however many there are."""
    two_nights = [*LIVE_KEYS, *NIGHT, *(f'receipts/senate/pages/2026-11-18/{n:04}.jsonl.gz' for n in range(1775))]
    catch_up = report(group('list.parquet', 'changed title', 4000), group('list.parquet', 'added rows', 1200, 'no surviving link key'))
    entries, reasons, facts = decide(catch_up, keys=two_nights)
    assert reasons == [] and len(entries) == 2 and facts['new_receipts'] == 2948
    backlog = [*LIVE_KEYS, *(f'receipts/documents/2026-11-0{n % 9}/{n}.jsonl.gz' for n in range(40_000))]
    assert decide(report(group('list.parquet', 'changed title', 8000)), keys=backlog)[1] == []      # 2% of 400,000
    assert 'more than the 8000 rows' in decide(report(group('list.parquet', 'changed title', 8001)), keys=backlog)[1][0]


@pytest.mark.parametrize('planted', [
    group('list.parquet', 'manifest digest disagrees with file', 0, 'unexplained', 'unexplained', flag=True),
    group('detail.parquet', 'column page_metadata removed', 0, 'schema'),
    group('list.parquet', 'NULL url', 500, 'defect: a published source address must not be null', 'defect'),
    group('channels.parquet', 'file added', 40, 'file absent from the base release'),
    group('list.parquet', 'added bills', 21, 'unexplained', 'unexplained'),
    group('list.parquet', 'live file now an alternate', 3, 'a person decides which file a link opens (ct-4qld)'),
    group('list.parquet', 'removed rows', -1, 'no surviving link key'),
    group('list.parquet', 'added rows', 3, 'no surviving link key', flag=True),
])
def test_only_the_shapes_a_capture_night_makes_are_explained_and_the_rest_wait_for_a_person(decide, planted):
    entries, reasons, _ = decide(report(group('list.parquet', 'changed title', 5, value=True), planted))
    assert entries == [] and len(reasons) == 1 and 'is not a difference new receipts alone explain' in reasons[0]
    assert planted['group'] in reasons[0]


@pytest.mark.parametrize('file,name,count,status,new,passes', [
    # Five rows for each new receipt: a night of 1,173 may move 5,865 in one group, a night of 400 only 2,000.
    ('url_state.parquet', 'added URLs', 5865, 'unverified', 1173, True), ('url_state.parquet', 'added URLs', 5866, 'unverified', 1173, False),
    ('url_state.parquet', 'added URLs', 2000, 'unverified', 400, True), ('url_state.parquet', 'added URLs', 2001, 'unverified', 400, False),
    # Never more than 2% of the file, however many receipts: 240 of recoveries' 12,000 rows.
    ('recoveries.parquet', 'added keys', 240, 'unverified', 1173, True), ('recoveries.parquet', 'added keys', 241, 'unverified', 1173, False),
    ('channels.parquet', 'added keys', GROUP_FLOOR, 'unverified', 1, True), ('channels.parquet', 'added keys', GROUP_FLOOR + 1, 'unverified', 1, False),
    # A verified group is proven to be what it says, not to be small.
    ('list.parquet', 'removed rows', -REMOVED_DOCUMENTS, 'verified', 1173, True), ('list.parquet', 'removed rows', -REMOVED_DOCUMENTS - 1, 'verified', 1173, False),
    ('url_state.parquet', 'removed URLs', -3000, 'verified', 1173, True), ('url_state.parquet', 'removed URLs', -40_000, 'verified', 1173, False),  # 0.25% of the queue
    ('recoveries.parquet', 'removed keys', -GROUP_FLOOR, 'verified', 1173, True), ('recoveries.parquet', 'removed keys', -GROUP_FLOOR - 1, 'verified', 1173, False),
    ('list.parquet', 'added keys', 8001, 'verified', 2000, False),
])
def test_tripwires_scale_with_the_nights_receipts_and_each_files_own_rows(decide, file, name, count, status, new, passes):
    changed = group('list.parquet', 'changed title', 5)
    entries, reasons, _ = decide(report(changed, group(file, name, count, 'fixture', status)), keys=[*LIVE_KEYS, *NIGHT[:new], *(
        f'receipts/senate/pages/2026-11-17/{n}.jsonl.gz' for n in range(max(0, new - len(NIGHT))))])
    assert bool(entries) == passes and bool(reasons) != passes


def test_the_real_capture_night_passes_every_group_check_and_the_real_wipe_stops_on_them_alone(decide):
    night = json.loads((REAL / 'capture-night-20261117-c998ffa0766f.json').read_text())
    from viewer_publication.data_only_night import _group_reasons
    assert _group_reasons(night, 1173) == []
    # The historical report kept counts only. It cannot attest to these 44 recording keys.
    entries, reasons, _ = decide(night)
    assert entries == [] and len(reasons) == 1 and 'the recording tables cannot identify the added recordings' in reasons[0]
    wipe = json.loads((REAL / 'html-metadata-wipe-20261116-08c465599d7b.json').read_text())
    entries, reasons, _ = decide(wipe)
    assert entries == [] and len(reasons) >= 18
    assert any('detail.parquet|changed page_metadata|value differs on matched key (12587)' in reason for reason in reasons)


def test_the_larger_real_night_is_stopped_only_by_what_a_person_must_see(decide):
    """Run 44087092120: 1,775 receipts. Its size is within what its receipts explain; a recaptured
    page (the link rule, until proven) and two single unverified removals are for a person."""
    night = json.loads((REAL / 'larger-capture-night-20261117-2ec7ae83a852.json').read_text())
    larger = [*LIVE_KEYS, *(f'receipts/senate/pages/2026-11-17/{n:04}.jsonl.gz' for n in range(1775))]
    removals = [
        'data-only night: people.parquet|removed keys|person_aliases states the key ambiguous (-1) is not a difference new receipts alone explain; it needs a cause record',
        'data-only night: recording_matches.parquet|removed keys|no evidence given (-1) is not a difference new receipts alone explain; it needs a cause record']
    entries, reasons, _ = decide(dict(night, link_rule=link_rule(False)), keys=larger)
    assert entries == [] and reasons == ['data-only night: the link rule failed (not ok)', *removals]
    # Measured on the smaller nights' fixed caps this night also tripped on its size; scaled to its receipts it does not.
    assert not any('more than' in reason for reason in reasons)
    assert decide(dict(night, link_rule=link_rule()), keys=larger)[1] == removals


BODY, NEWER, OTHER = 'a' * 64, 'b' * 64, 'c' * 64
PAGE = 'https://committee.house.gov/calendar/eventsingle.aspx?EventID=1'
RECEIPT = 'receipts/house/pages/2026-11-17/run-1.jsonl.gz'


def test_a_withdrawn_primary_cannot_be_proven_by_an_absent_recapture(tmp_path):
    changes = dict(changed=1, changed_answers=[dict(key='1a56', live_body=BODY, candidate_body=None)],
                   lookup_changed=1, lookup_changed_answers=[dict(key='8b19', live_body=BODY, candidate_bodies=[None])],
                   address_changed=1, address_changed_answers=[dict(key=PAGE, live_body=BODY,
                       candidate_rows=[2], candidate_bodies=[None])])
    proven, reasons, facts = recaptured_pages(link_rule(False, **changes), tmp_path, tmp_path,
        new_receipts=set(), trace=lambda keys: pytest.fail('no candidate file to trace'),
        read_receipt=lambda key: pytest.fail('no candidate file to read'))
    assert proven == [] and facts['recaptures'] == []
    assert len(reasons) == 3


def recapture(tmp_path, *, title='Hearing on Shipbuilding', status=200, url=PAGE, stores=NEWER, receipt=RECEIPT,
              title_source='page_title', media='text/html', **found):
    """One page captured again: its address, link key and lookup key all move from BODY to NEWER."""
    import gzip
    for name, titles in (('live', ['other', 'Hearing on Shipbuilding']), ('candidate', ['other', 'filler', title])):
        (tmp_path / name).mkdir(exist_ok=True)
        pq.write_table(pa.table({'title': titles}), tmp_path / name / 'list.parquet')
        page = name == 'live' or None   # the live row is always a page; the candidate row takes the arguments
        pq.write_table(pa.table({'title_source': pa.array([None] * (len(titles) - 1) + ['page_title' if page else title_source], pa.string()),
                                 'saved_media_type': pa.array([None] * (len(titles) - 1) + ['text/html' if page else media], pa.string())}),
                       tmp_path / name / 'detail.parquet')
    answers = dict(changed=1, changed_answers=[dict(key='1a56', live_row=1, live_body=BODY, candidate_row=2, candidate_body=NEWER)],
                   lookup_changed=1, lookup_changed_answers=[dict(key='6aea', live_row=1, live_body=BODY, candidate_rows=[2], candidate_bodies=[NEWER])],
                   address_changed=1, address_changed_answers=[dict(key=PAGE, live_row=1, live_body=BODY, candidate_rows=[2], candidate_bodies=[NEWER])])
    answers.update(found)
    line = json.dumps(dict(url=url, requested_url=url.replace('eventsingle', 'EventSingle'), http_status=status,
                           captures=[dict(sha256=stores, bytes=10)]))
    raw = {RECEIPT: gzip.compress(('{"url": "https://elsewhere"}\n' + line + '\n').encode())}
    read = []
    def read_receipt(key):
        read.append(key)
        return raw[key]
    proven, reasons, facts = recaptured_pages(link_rule(False, **answers), tmp_path / 'live', tmp_path / 'candidate', new_receipts={RECEIPT},
        trace=lambda keys: [dict(prefix=NEWER[:16], receipt_key=receipt, receipt_line=2, sha=NEWER)] if keys == {NEWER[:16]} else [],
        read_receipt=read_receipt)
    return proven, reasons, facts, read


def test_a_page_captured_again_at_its_own_address_under_its_title_is_proven_from_the_raw_receipt(tmp_path):
    proven, reasons, facts, read = recapture(tmp_path)
    assert reasons == [] and read == [RECEIPT]
    assert proven == [dict(kind='link_key', key='1a56', live_body=BODY, candidate_body=NEWER),
                      dict(kind='lookup_key', key='6aea', live_body=BODY, candidate_body=NEWER),
                      dict(kind='address', key=PAGE, live_body=BODY, candidate_body=NEWER)]
    assert facts['recaptures'] == [dict(address=PAGE, live_body=BODY, candidate_body=NEWER, receipt=RECEIPT, title='Hearing on Shipbuilding')]
    # The gate's own matcher accepts exactly these as proven and leaves nothing unnamed.
    from viewer_publication.release_gate import named_corrections
    rule = link_rule(False, changed=1, changed_answers=[dict(key='1a56', live_body=BODY, candidate_body=NEWER)],
                     lookup_changed=1, lookup_changed_answers=[dict(key='6aea', live_body=BODY, candidate_bodies=[NEWER])],
                     address_changed=1, address_changed_answers=[dict(key=PAGE, live_body=BODY, candidate_bodies=[NEWER])],
                     proven_corrections=proven)
    assert named_corrections(rule, [])[2] == dict(link_key=[], lookup_key=[], address=[])
    assert named_corrections(dict(rule, proven_corrections=[]), [])[2]['address']


@pytest.mark.parametrize('change', [
    dict(title='404 Not Found'), dict(title=None), dict(status=500), dict(url='https://committee.house.gov/other'),
    dict(media='application/pdf'), dict(title_source='link_text'), dict(title_source=None),   # a replaced file keeps its listing's title
    dict(address_changed_answers=[dict(key=PAGE, live_row=1, live_body=BODY, candidate_rows=[2], candidate_bodies=[None])]),
    dict(stores=OTHER), dict(receipt=LIVE_KEYS[0]), dict(receipt='unadmitted'),
    dict(changed_answers=[dict(key='1a56', live_row=1, live_body=BODY, candidate_row=2, candidate_body=OTHER)]),
    dict(address_changed_answers=[dict(key=PAGE, live_row=1, live_body=BODY, candidate_rows=[2, 2], candidate_bodies=[NEWER, OTHER])]),
    dict(address_changed=2),
])
def test_anything_but_that_page_under_that_title_from_a_new_receipt_is_left_to_a_person(tmp_path, change):
    proven, reasons, _, _ = recapture(tmp_path, **change)
    assert reasons and all(reason.startswith('data-only night: ') for reason in reasons)
    # Findings beyond the report's sample refuse the night even though the sampled page is proven.
    assert len(proven) < 3 or change == dict(address_changed=2)


def test_the_link_rule_on_a_data_night_stops_hard_findings_and_takes_proven_recaptures(decide, tmp_path):
    value = report(group('list.parquet', 'changed title', 3))
    for hard in (dict(missing=2), dict(dangling=1), dict(published_and_retired=1), dict(demoted=1), dict(unchecked=['links.parquet absent'])):
        stopped = decide(dict(value, link_rule=link_rule(False, **hard)), link_proof=lambda rule, new: pytest.fail('a hard finding has no proof'))[1]
        assert len(stopped) == 1 and stopped[0].startswith('data-only night: the link rule failed (')
    moved = link_rule(False, address_changed=1, address_changed_answers=[dict(key=PAGE, live_row=1, live_body=BODY, candidate_rows=[2], candidate_bodies=[NEWER])])
    assert 'they were not examined' in decide(dict(value, link_rule=moved))[1][0]
    # The proof scans the capture table, so a night something else already stopped does not run it.
    over = report(group('list.parquet', 'changed title', 9000), rule=moved)
    stopped = decide(over, link_proof=lambda rule, new: pytest.fail('the proof must not run on a night already stopped'))[1]
    assert len(stopped) == 2 and 'they were not examined' in stopped[0] and 'changed title' in stopped[1]
    proof = [dict(kind='address', key=PAGE, live_body=BODY, candidate_body=NEWER)]
    entries, reasons, facts = decide(dict(value, link_rule=moved), link_proof=lambda rule, new: (proof, [], dict(recaptures=[dict(address=PAGE)])))
    assert reasons == [] and len(entries) == 1 and facts['proven_corrections'] == proof and facts['recaptures'] == [dict(address=PAGE)]
    assert decide(dict(value, link_rule=moved), link_proof=lambda rule, new: ([], ['data-only night: live address would open another file'], {}))[1] == [
        'data-only night: live address would open another file']
    assert RECAPTURED_PAGES == 100


def test_many_groups_each_under_its_cap_still_stop_at_the_files_total(decide):
    columns = [group('detail.parquet', f'changed c{i}', 5000) for i in range(4)]     # 1,173 receipts: 17,595 a file
    entries, reasons, _ = decide(report(*columns))
    assert entries == [] and reasons == [
        f'data-only night: detail.parquet moves 20000 rows across its groups, more than the {FILE_ROWS_PER_RECEIPT * 1173} this night may '
        f'(the lesser of 6% of the file and {FILE_ROWS_PER_RECEIPT} for each of its 1173 new receipts)']
    assert decide(report(*columns[:3]))[1] == [] and GROUP_ROWS_PER_RECEIPT * 1173 >= 5000
    # A backlog cannot widen a file's total past 6% of it: 18,000 of detail's 300,000 rows.
    backlog = [*LIVE_KEYS, *(f'receipts/documents/2026-11-0{n % 9}/{n}.jsonl.gz' for n in range(40_000))]
    assert decide(report(*columns[:3], group('detail.parquet', 'changed c9', 3000)), keys=backlog)[1] == []
    assert '6% of the file' in decide(report(*columns[:3], group('detail.parquet', 'changed c9', 3001)), keys=backlog)[1][0]


def test_a_column_that_empties_stops_the_night_at_any_share_of_its_file(decide, releases):
    value = report(group('list.parquet', 'changed note', 200))                    # 0.05% of the file: no row cap sees it
    wiped = releases('wiped', ['t'] * 1000, [None] * 1000)
    assert decide(value, candidate_dir=wiped)[1] == [
        'data-only night: list.parquet:note lost 200 of its 200 values, more than the 5% one unattended night may']
    emptied = releases('emptied', ['t'] * 800 + [''] * 200, ['n'] * 200 + [None] * 800)   # 200 lists go empty
    assert decide(value, candidate_dir=emptied)[1] == [
        'data-only night: list.parquet:tags.list.element lost 200 of its 1000 values, more than the 5% one unattended night may']
    thinned = releases('thinned', ['t'] * 1000, ['n'] * (200 - COLUMN_LOSS_FLOOR) + [None] * (800 + COLUMN_LOSS_FLOOR))
    assert decide(value, candidate_dir=thinned)[1] == []
    assert column_values(wiped)['list.parquet', 'note'] == 0 and column_values(wiped)['list.parquet', 'title'] == 1000


def test_the_fetch_queue_is_bounded_by_its_row_caps_not_by_the_column_tripwire(decide, tmp_path):
    """A fetched address leaves the queue with its whole linked_from list (run 44065807228)."""
    def queue(name, linked):
        (tmp_path / name).mkdir()
        for file in ('url_state.parquet', 'list.parquet'):
            pq.write_table(pa.table({'linked_from': pa.array(linked, pa.list_(pa.string()))}), tmp_path / name / file)
        return tmp_path / name
    full, worked = queue('full', [['p'] * 10] * 100), queue('worked', [['p'] * 10] * 40 + [[]] * 60)
    value = report(group('url_state.parquet', 'changed linked_from', 60))
    run = lambda files: data_only_causes(value, candidate_record=INPUTS, live_records=[live()],
                                         candidate_receipt_keys=[*LIVE_KEYS, *NIGHT], base_dir=full, candidate_dir=files)
    # The same loss in a content file stops the night; in the queue it does not.
    assert run(worked)[1] == ['data-only night: list.parquet:linked_from.list.element lost 600 of its 1000 values, more than the 5% one unattended night may']
    (worked / 'list.parquet').write_bytes((full / 'list.parquet').read_bytes())
    entries, reasons, facts = run(worked)
    assert reasons == [] and len(entries) == 1 and facts['columns_compared'] == 1


def test_the_traced_proof_decides_every_night_it_can_read_and_data_only_only_the_rest():
    addition = report(group('list.parquet', 'added rows', 3, 'no surviving link key'))
    forbidden = lambda value: pytest.fail('data-only must not decide a night the traced proof can read')
    assert unattended_causes(addition, traced=lambda value: (['traced'], []), data_only=forbidden) == (['traced'], [], None)
    # A proof that ran and refused is final: over its cap, a contradiction in raw, a re-fetch it cannot verify.
    assert unattended_causes(addition, traced=lambda value: ([], ['already in the live release']), data_only=forbidden) == (
        [], ['already in the live release'], None)
    assert unattended_causes(report(), traced=lambda value: ([], ['re-fetch not verified']), data_only=forbidden) == (
        [], ['re-fetch not verified'], None)
    mixed = report(group('list.parquet', 'added rows', 3, 'no surviving link key'), group('list.parquet', 'changed title', 2, value=True))
    assert unattended_causes(mixed, traced=forbidden, data_only=lambda value: (['e'], [], {'f': 1})) == (['e'], [], {'f': 1})
    # The deciding reason leads; the traced proof ran no check, and one line says so.
    assert unattended_causes(mixed, traced=forbidden, data_only=lambda value: ([], ['definition differs'], {})) == (
        [], ['definition differs', 'automatic causes: 1 differences are not additions the traced proof reads, so it ran no check'], None)
    # A verified group the traced proof cannot read is a difference too, with nothing failing.
    quiet = report(group('url_state.parquet', 'removed URLs', -40_000, 'never attempted', 'verified'))
    assert quiet['failing'] == [] and unattended_causes(quiet, traced=forbidden, data_only=lambda value: ([], ['over the cap'], {}))[1][0] == 'over the cap'


def test_replaced_committee_page_recording_match_passes_when_traced_and_stops_when_dropped(tmp_path):
    """ct-618r step 2: a removed `committee_page` match passes unattended only when traced to a
    proven page recapture or a non-empty `recordings.event_ids` move onto a newly captured HTML page
    while the prior meeting retains coverage; a dropped match (`ct-mwod` shape) still stops."""
    base_d, cand_d = tmp_path / 'base', tmp_path / 'cand'
    base_d.mkdir(); cand_d.mkdir()
    old_page, new_page, kept_page = bytes.fromhex('11' * 32), bytes.fromhex('22' * 32), bytes.fromhex('33' * 32)
    for d, bodies, medias in (
        (base_d, [old_page, kept_page], ['text/html', 'text/html']),
        (cand_d, [old_page, kept_page, new_page], ['text/html', 'text/html', 'text/html']),
    ):
        pq.write_table(pa.table({'title': ['t'] * len(bodies)}), d / 'list.parquet')
        pq.write_table(pa.table({'saved_body': bodies, 'saved_media_type': medias}), d / 'detail.parquet')

    rm_schema = pa.schema([
        ('match_id', pa.string()), ('event_id', pa.int64()), ('video_key', pa.string()),
        ('basis', pa.string()), ('decision', pa.string()), ('status', pa.string()),
        ('source_ref', pa.string()), ('note', pa.string()),
    ])
    pq.write_table(pa.Table.from_pylist([
        dict(match_id='m_old', event_id=100, video_key='youtube:vidA', basis='committee_page',
             decision='linked', status='asserted', source_ref='committee_page:' + old_page.hex(), note=None),
        dict(match_id='m_kept', event_id=100, video_key='youtube:vidKeep', basis='committee_page',
             decision='linked', status='asserted', source_ref='committee_page:' + kept_page.hex(), note=None),
    ], schema=rm_schema), base_d / 'recording_matches.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(match_id='m_kept', event_id=100, video_key='youtube:vidKeep', basis='committee_page',
             decision='linked', status='asserted', source_ref='committee_page:' + kept_page.hex(), note=None),
        dict(match_id='m_new', event_id=200, video_key='youtube:vidA', basis='committee_page',
             decision='linked', status='asserted', source_ref='committee_page:' + new_page.hex(), note=None),
    ], schema=rm_schema), cand_d / 'recording_matches.parquet')

    rec_schema = pa.schema([('video_key', pa.string()), ('event_ids', pa.list_(pa.int64()))])
    pq.write_table(pa.Table.from_pylist([
        dict(video_key='youtube:vidA', event_ids=[100]),
        dict(video_key='youtube:vidKeep', event_ids=[100]),
    ], schema=rec_schema), base_d / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(video_key='youtube:vidA', event_ids=[200]),
        dict(video_key='youtube:vidKeep', event_ids=[100]),
    ], schema=rec_schema), cand_d / 'recordings.parquet')

    rm_group = group('recording_matches.parquet', 'removed keys', -1, 'no evidence given')
    add_group = group('recording_matches.parquet', 'added keys', 1, 'no evidence given')
    rep = dict(
        link_rule=link_rule(True),
        failing=[rm_group, add_group],
        files={
            'recording_matches.parquet': dict(rows=dict(base=1000, candidate=1000), groups=[
                {k: v for k, v in rm_group.items() if k != 'file'},
                {k: v for k, v in add_group.items() if k != 'file'},
            ]),
        },
    )
    def decide(proof=None, **options):
        return data_only_causes(rep, candidate_record=INPUTS, live_records=[live()], candidate_receipt_keys=[*LIVE_KEYS, *NIGHT],
                                base_dir=base_d, candidate_dir=cand_d, recording_page_proof=proof, **options)

    def pages(key, events):
        return lambda videos, new: {'youtube:vidA': {new_page.hex(): dict(receipt_key=key, receipt_line=1, event_ids=events)}}

    for proof in (None, pages(LIVE_KEYS[0], [200]), pages('outside', [200])):
        assert decide(proof)[1]
    for wrong_events in ([300], []):
        entries, reasons, _ = decide(pages(NIGHT[0], wrong_events))
        assert not entries and any('m_old lacks a corroborating new page receipt for event 200' in r for r in reasons)
    entries, reasons, facts = decide(pages(NIGHT[0], [200]))
    assert reasons == [] and len(entries) == 2
    replacement, = facts['replaced_recording_matches']
    assert replacement['reason'] == 'event_ids_replaced' and replacement['new_event_ids'] == [200]
    assert replacement['page_receipts'] == [dict(video_key='youtube:vidA', event_id=200, page_body=new_page.hex(),
                                                 receipt_key=NIGHT[0], receipt_line=1, event_ids=[200])]
    assert next(e for e in entries if 'removed keys' in e['id'])['tickets'] == ['ct-618r', 'ct-pz32']

    # Planted loss (`ct-mwod` shape: video drops to event_ids=[]): must STOP.
    pq.write_table(pa.Table.from_pylist([
        dict(video_key='youtube:vidA', event_ids=[]),
        dict(video_key='youtube:vidKeep', event_ids=[100]),
    ], schema=rec_schema), cand_d / 'recordings.parquet')
    entries_bad, reasons_bad, _ = data_only_causes(
        rep, candidate_record=INPUTS, live_records=[live()], candidate_receipt_keys=[*LIVE_KEYS, *NIGHT],
        base_dir=base_d, candidate_dir=cand_d,
    )
    assert entries_bad == [] and any('recording_matches.parquet|removed keys|no evidence given (-1)' in r for r in reasons_bad)


    # The recapture route needs both the admitted address recapture and the new page's video.
    matches = pq.read_table(cand_d / 'recording_matches.parquet').to_pylist()
    matches[0]['source_ref'] = 'committee_page:' + new_page.hex()
    pq.write_table(pa.Table.from_pylist(matches, schema=rm_schema), cand_d / 'recording_matches.parquet')
    rep['link_rule'] = link_rule(False, address_changed=1)
    def recapture(receipt):
        def prove(rule, new):
            assert new == set(NIGHT)
            return [], [], dict(recaptures=[dict(live_body=old_page.hex(), candidate_body=new_page.hex(), receipt=receipt)])
        return prove
    def page(receipt):
        return lambda videos, new: {'youtube:vidKeep': {new_page.hex(): dict(receipt_key=receipt, receipt_line=1)}}
    for key in (LIVE_KEYS[0], 'unadmitted'):
        assert decide(page(NIGHT[0]), link_proof=recapture(key))[1]
        assert decide(page(key), link_proof=recapture(NIGHT[0]))[1]
    assert decide(None, link_proof=recapture(NIGHT[0]))[1]
    entries, reasons, facts = decide(page(NIGHT[0]), link_proof=recapture(NIGHT[0]))
    assert not reasons and facts['replaced_recording_matches'][0]['reason'] == 'recaptured_page'



@pytest.fixture
def recording_sweep(tmp_path, request):
    """Run 44737429192's actual report groups and meeting 116718, with synthetic bulk page links."""
    import gzip
    from hashlib import sha256
    from viewer_publication.release_gate import new_recording_pages

    base, candidate = tmp_path / 'base', tmp_path / 'candidate'
    base.mkdir()
    candidate.mkdir()
    old_video, publisher_video = 'youtube:I-xxDkL4cdI', 'youtube:Fyr9cXKd6NU'
    old_page = 'd17c3b03720d639b04a8b33b4af1865ff4962f25406020d2138e320ef16f9ff7'
    via = '9d0dd2e13545e853a38db29b3c0d36e5b7eb2bf24709187f1f713f57410c4457'
    new_page = '63236de163cfa91880d2302494cc60ad5038ae8b40700566aed83af706350434'
    removed = 'cb35933e6a0e06e0badea192a6eb00491beed358f6a48090ffeed9b0a62fb9ed'
    generic = dict(match_id=removed, event_id=116718, video_key=old_video, basis='committee_page',
                   decision='linked', status='asserted', source_ref='committee_page:' + old_page, note='house_single_day_generic')
    committee = dict(generic, match_id='323ab6a5ab3aee32de624726160e10591a49d39c19867fb24880ba739e3f6fdc',
                     video_key=publisher_video, source_ref='committee_page:' + via, note='house_doc_link')
    publisher = dict(committee, match_id='50acb8ce1a88c442128a84ca418ef56dcad240bacad1c5d20203952df5d96827',
                     basis='publisher_link', source_ref='meetings.videos', note=None)
    pq.write_table(pa.Table.from_pylist([dict(event_id=116718, videos=[dict(video_key=publisher_video)])]),
                   candidate / 'meetings.parquet')
    known = {f'held:{n}': [] for n in range(16509)}
    known.update({old_video: [116718], publisher_video: [116718], 'youtube:Hu6j7gNk_qM': [115606]})
    added = {**{f'senate:banking{n:06}': [] for n in range(571)},
             **{f'youtube:A{n:010}': [] for n in range(102)},
             **{f'youtube:B{n:010}': [n] for n in range(51)}, **{f'senate:other{n:06}': [n] for n in range(4)}}
    current = dict(known, **added)
    current[old_video] = []
    current['youtube:Hu6j7gNk_qM'] = [115606, 115610]
    keys = [f'receipts/house/pages/2026-11-20/{n}.jsonl.gz' for n in range(1981)]
    links, traces, raw, objects, added_matches = [], [], {}, {}, []
    def page(videos, events=added):
        refs = []
        for video in videos:
            provider, identifier = video.split(':')
            url = ('https://youtu.be/' if provider == 'youtube' else 'https://senate.gov/isvp/?filename=') + identifier
            refs.append(f'<a href="{url}">Recording</a>')
            for event in events.get(video, ()):
                refs.append(f'<a href="https://docs.house.gov/meetings/VR/VR00/20261120/{event}/">Meeting</a>')
        data = ''.join(refs).encode()
        body = sha256(data).hexdigest()
        key = keys[len(traces)]
        traces.append(dict(sha=body, prefix=body[:16], receipt_key=key, receipt_line=1))
        raw[key] = gzip.compress(json.dumps(dict(mode='fetch', outcome='stored', http_status=200,
            url='https://veterans.house.gov/hearings/fixture',
            captures=[dict(sha256=body, complete=True, sniffed_format='html', stored_suffix='')])).encode())
        objects[f'bodies/sha256/{body[:2]}/{body}'] = data
        for video in videos:
            links.append(dict(extracted_key=video, page_body=body))
            for event in added.get(video, ()):
                added_matches.append(dict(committee, match_id=video, event_id=event, video_key=video,
                                          source_ref='committee_page:' + body))
        return body

    new_page = page([publisher_video], {publisher_video: getattr(request, 'param', [116718])})
    empty = [v for v in added if not added[v]]
    for i in range(0, len(empty), 4):
        page(empty[i:i + 4])
    for video in added:
        if added[video]:
            page([video])
    for directory, matches, recordings, bodies in [
        (base, [generic, committee, publisher], known, [old_page, via]),
        (candidate, [dict(committee, source_ref='committee_page:' + new_page,
                          note=f'house_doc_link [via committee_page:{via}]'), publisher, *added_matches], current, [old_page, via, new_page]),
    ]:
        if directory == candidate:
            for match in matches:
                match['recording_key'] = None
                if match['video_key'].startswith('senate:'):
                    match['recording_key'], match['video_key'] = match['video_key'], None
        pq.write_table(pa.Table.from_pylist(matches), directory / 'recording_matches.parquet')
        pq.write_table(pa.table({'video_key': list(recordings), 'event_ids': list(recordings.values())}),
                       directory / 'recordings.parquet')
        pq.write_table(pa.table({'saved_body': [bytes.fromhex(x) for x in bodies], 'saved_media_type': ['text/html'] * len(bodies)}),
                       directory / 'detail.parquet')
    path = tmp_path / 'recording_video_links.parquet'
    pq.write_table(pa.Table.from_pylist(links), path)
    groups = [
        group('recording_matches.parquet', 'removed keys', -1, 'no evidence given'),
        group('recording_matches.parquet', 'added keys', 71, 'no evidence given'),
        group('recording_matches.parquet', 'changed note', 18),
        group('recording_matches.parquet', 'changed source_ref', 23),
        group('recordings.parquet', 'added keys', 55, 'with event_ids; source not traced'),
        group('recordings.parquet', 'added keys', 673, 'empty event_ids; source not traced'),
        group('recordings.parquet', 'changed event_ids', 2),
    ]
    value = dict(link_rule=link_rule(), failing=groups, files={
        file: dict(rows=dict(base=n, candidate=m), groups=[g for g in groups if g['file'] == file])
        for file, n, m in [('recording_matches.parquet', 42827, 42897), ('recordings.parquet', 16512, 17240)]})

    def decide():
        from congress_shared.custody import verify_local_file
        def proof(videos, new):
            return new_recording_pages(videos, new, export=verify_local_file(path),
                trace=lambda prefixes: [r for r in traces if r['prefix'] in prefixes],
                read_receipt=raw.__getitem__, read_object=objects.__getitem__) if path.exists() else {}
        return data_only_causes(value, candidate_record=INPUTS, candidate_receipt_keys=[*LIVE_KEYS, *keys],
                                live_records=[live()], base_dir=base, candidate_dir=candidate,
                                recording_page_proof=proof)
    return decide, path, traces, raw, value, candidate


def test_nightly_recordings_pass_only_with_page_and_receipt_evidence(recording_sweep):
    decide, _, _, _, _, _ = recording_sweep
    entries, reasons, facts = decide()
    assert reasons == [] and len(entries) == 7
    assert facts['new_receipts'] == 1981 and len(facts['added_recording_pages']) == 673
    assert len(facts['added_recording_events']) == 55
    assert facts['added_recording_events']['senate:other000001'][1]['corroboration'] == 'committee_page'
    r, = facts['replaced_recording_matches']
    assert (r['event_id'], r['reason'], r['replacement_video_key']) == (116718, 'publisher_corroborated', 'youtube:Fyr9cXKd6NU')
    source, = r['page_receipts']
    assert source['receipt_key'].endswith('/0.jsonl.gz') and source['page_body'] == r['candidate_page']
    assert source['event_ids'] == [116718]


@pytest.mark.parametrize('recording_sweep', [[116719], []], indirect=True)
def test_publisher_replacement_requires_the_new_page_to_confirm_the_same_event(recording_sweep):
    decide, *_ = recording_sweep
    entries, reasons, _ = decide()
    assert not entries
    assert any('lacks a corroborating new page receipt for event 116718' in reason for reason in reasons)


@pytest.mark.parametrize('fault', ['phantom', 'no evidence', 'held body', 'wrong line', 'prefix collision', 'wrong raw',
                                   'no replacement receipt', 'lost publisher link', 'too many removals', 'wrong count',
                                   'small phantom', 'not stored', 'unlisted video', 'wrong HTML pairing', 'fabricated event',
                                   'unofficial event page', 'verified flip', 'concentrated', 'held replacement'])
def test_nightly_recordings_refuse_unproven_changes(recording_sweep, fault):
    import gzip
    decide, path, traces, raw, value, candidate = recording_sweep
    if fault == 'wrong HTML pairing':
        rows = pq.read_table(path).to_pylist()
        rows[1]['page_body'] = rows[-1]['page_body']
        pq.write_table(pa.Table.from_pylist(rows), path)
    elif fault == 'verified flip':
        value['files']['recordings.parquet']['groups'][1].update(status='verified', cause='empty event_ids; capture newly real')
        value['failing'] = [g for g in value['failing'] if g['status'] != 'verified']
        traces.pop(1)
    elif fault == 'fabricated event':
        video = 'youtube:B0000000001'
        for file, field, fake in [('recordings.parquet', 'event_ids', [9999]), ('recording_matches.parquet', 'event_id', 9999)]:
            rows = pq.read_table(candidate / file).to_pylist()
            next(r for r in rows if r['video_key'] == video)[field] = fake
            pq.write_table(pa.Table.from_pylist(rows), candidate / file)
    elif fault == 'unofficial event page':
        key = traces[-1]['receipt_key']
        line = json.loads(gzip.decompress(raw[key]))
        raw[key] = gzip.compress(json.dumps(dict(line, url='https://example.org/event')).encode())
    elif fault == 'held replacement':
        traces[0]['receipt_key'] = LIVE_KEYS[0]
    elif fault == 'concentrated':
        common = traces[1]['receipt_key']
        merged = json.loads(gzip.decompress(raw[common]))
        merged['captures'] = [
            cap for trace in traces[1:7]
            for cap in json.loads(gzip.decompress(raw[trace['receipt_key']]))['captures']
        ]
        for trace in traces[1:7]:
            trace.update(receipt_key=common, receipt_line=1)
        raw[common] = gzip.compress(json.dumps(merged).encode())
    elif fault == 'phantom':
        rows = pq.read_table(path).to_pylist()
        pq.write_table(pa.Table.from_pylist(rows[:-56]), path)  # remove the last unlinked key as well as all 55 linked keys
    elif fault == 'no evidence':
        path.unlink()
    elif fault == 'held body':
        traces.append(dict(traces[1], receipt_key=LIVE_KEYS[0]))
    elif fault == 'wrong line':
        traces[1]['receipt_line'] = 2
    elif fault == 'prefix collision':
        traces[1]['sha'] = traces[1]['prefix'] + 'f' * 48
    elif fault == 'small phantom':
        # A single invented key below every numeric cap still needs provenance.
        path.unlink()
        records = pq.read_table(candidate / 'recordings.parquet').to_pylist()
        keep = [r for r in records if r['video_key'].startswith('held:') or r['event_ids'] or r['video_key'] == 'youtube:I-xxDkL4cdI']
        pq.write_table(pa.Table.from_pylist([*keep, dict(video_key='youtube:phantom', event_ids=[])]), candidate / 'recordings.parquet')
        value['failing'][5]['count'] = 1
    elif fault == 'not stored':
        line = json.loads(gzip.decompress(raw[traces[1]['receipt_key']]))
        raw[traces[1]['receipt_key']] = gzip.compress(json.dumps(dict(line, http_status=404)).encode())
    elif fault == 'wrong raw':
        raw[traces[1]['receipt_key']] = gzip.compress(b'{"mode":"fetch","http_status":200,"outcome":"stored","captures":[]}')
    elif fault == 'no replacement receipt':
        traces.pop(0)
    elif fault == 'unlisted video':
        pq.write_table(pa.Table.from_pylist([dict(event_id=116718, videos=[dict(video_key='youtube:different')])]),
                       candidate / 'meetings.parquet')
    elif fault == 'lost publisher link':
        matches = pq.read_table(candidate / 'recording_matches.parquet')
        pq.write_table(matches.slice(0, 1), candidate / 'recording_matches.parquet')
    elif fault == 'too many removals':
        value['failing'][0]['count'] = -21
    else:
        value['failing'][5]['count'] = 672
    entries, reasons, _ = decide()
    assert not entries
    assert any(('removed keys' if fault in ('no replacement receipt', 'lost publisher link', 'too many removals', 'unlisted video', 'held replacement')
                else 'added recordings') in reason for reason in reasons)


def test_only_the_proceeding_video_can_corroborate_a_linked_addition(tmp_path):
    import gzip
    from hashlib import sha256
    from congress_shared.custody import verify_local_file
    from viewer_publication.data_only_night import _linked_additions
    from viewer_publication.release_gate import new_recording_pages

    markup = b'''<main><article><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=116718">Meeting</a>
        <iframe src="https://youtube.com/embed/Fyr9cXKd6NU"></iframe>
        <aside><a href="https://youtu.be/Sidebar0001">Related hearing</a></aside>
        <div class="region-sidebar"><a href="https://youtu.be/Sidebar0002">Related hearing</a></div>
        <div class="sidebar-nav"><a href="https://youtu.be/Sidebar0004">Related hearing</a></div>
        <nav><a href="https://youtu.be/Sidebar0003">Video archive</a></nav></article>
        <article><a href="https://youtu.be/Sibling0001">Other hearing</a></article></main>
        <div><a href="https://youtu.be/Outside0001">Elsewhere</a></div>
        <footer><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=999999">Calendar</a></footer>'''
    digest = sha256(markup).hexdigest()
    recordings = {f'youtube:{video}': {116718} for video in
                  ('Fyr9cXKd6NU', 'Sidebar0001', 'Sidebar0002', 'Sidebar0004', 'Sibling0001', 'Outside0001')}
    recordings['youtube:Sidebar0003'] = set()
    path = tmp_path / 'recording_video_links.parquet'
    pq.write_table(pa.Table.from_pylist([dict(extracted_key=k, page_body=digest) for k in recordings]), path)
    raw = gzip.compress(json.dumps(dict(url='https://transportation.house.gov/event', mode='fetch', outcome='stored',
        http_status=200, captures=[dict(sha256=digest, complete=True, sniffed_format='html')])).encode())
    pages = new_recording_pages(recordings, {'new'}, export=verify_local_file(path),
        trace=lambda keys: [dict(sha=digest, receipt_key='new', receipt_line=1)],
        read_receipt={'new': raw}.__getitem__, read_object=lambda key: markup)
    assert pages == {
        'youtube:Fyr9cXKd6NU': {digest: dict(receipt_key='new', receipt_line=1, event_ids=[116718])},
        'youtube:Sibling0001': {digest: dict(receipt_key='new', receipt_line=1, event_ids=[])},
        'youtube:Sidebar0003': {digest: dict(receipt_key='new', receipt_line=1, event_ids=[])}}
    claims = {key: {116718} for key in ('youtube:Fyr9cXKd6NU', 'youtube:Sidebar0004', 'youtube:Sibling0001')}
    pq.write_table(pa.Table.from_pylist([dict(event_id=116718, video_key=key, basis='committee_page',
        source_ref='committee_page:' + digest, decision='linked', status='asserted') for key in claims]),
        tmp_path / 'recording_matches.parquet')
    proven, reasons = _linked_additions(tmp_path / 'base', tmp_path, claims, pages)
    assert {v for v in claims if 116718 in proven[v]} == {'youtube:Fyr9cXKd6NU'}
    assert len(reasons) == 1 and '2 video/event pairs' in reasons[0]


@pytest.mark.parametrize('attribute', [
    'role="navigation"', 'role="complementary"', 'role="banner"', 'role="contentinfo"',
    'role="tree"', 'role="treeitem"', 'role="listitem"', 'role="grid"', 'role="feed"',
    'role="region unknown-role"', 'role="listbox"', 'role="option"',
    'hidden', 'aria-hidden="TRUE"', 'style="color: red; DISPLAY : none !important"',
    'style="visibility: HIDDEN"',
    'id="sidebar"', 'class="side-nav"', 'class="sidebar-nav"', 'class="related"', 'id="recent"',
    'class="more-hearings"', 'class="nav"', 'id="menu"', 'class="breadcrumb"', 'id="pager"', 'class="pagination"',
])
def test_proceeding_ignores_both_event_and_video_links_in_chrome(attribute):
    from viewer_publication.recording_pages import recording_page_events

    markup = f'''<main><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=116718">Hearing</a>
        <iframe src="https://youtube.com/embed/Fyr9cXKd6NU"></iframe><div {attribute}>
        <a href="https://www.congress.gov/event/118th-congress/house-event/116719">Other hearing</a>
        <a href="https://youtu.be/Sidebar0001">Other video</a></div></main>'''.encode()
    found = recording_page_events(markup, 'https://transportation.house.gov/hearing', {},
                                  {'youtube:Fyr9cXKd6NU', 'youtube:Sidebar0001'}, set())
    assert found == {'youtube:Fyr9cXKd6NU': [116718]}


@pytest.mark.parametrize('tag,role', [
    ('menu', ''), ('dialog', ''),
    *(('div', role) for role in ('menu', 'menubar', 'menuitem', 'toolbar', 'tablist',
                                 'dialog', 'alertdialog', 'search', 'status', 'tree')),
])
def test_widget_video_cannot_inherit_the_hearing_event(tag, role):
    from viewer_publication.recording_pages import recording_page_events

    attribute = f' role="{role}"' if role else ''
    link_role = ' role="treeitem"' if role == 'tree' else ''
    markup = f'''<main><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=200">Hearing</a>
        <iframe src="https://youtube.com/embed/Fyr9cXKd6NU"></iframe>
        <{tag}{attribute}><a{link_role} href="https://youtu.be/Sidebar0001">Other video</a></{tag}></main>'''.encode()
    found = recording_page_events(markup, 'https://transportation.house.gov/hearing', {},
                                  {'youtube:Fyr9cXKd6NU', 'youtube:Sidebar0001'}, set())
    assert found == {'youtube:Fyr9cXKd6NU': [200]}


@pytest.mark.parametrize('role', ['main', 'article', 'region', 'document', 'presentation', 'none', 'REGION document', ''])
def test_document_roles_keep_the_proceeding(role):
    from viewer_publication.recording_pages import recording_page_events

    markup = f'''<main><div role="{role}"><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=200">Meeting</a>
        <iframe src="https://youtube.com/embed/Fyr9cXKd6NU"></iframe></div></main>'''.encode()
    video = 'youtube:Fyr9cXKd6NU'
    assert recording_page_events(markup, 'https://transportation.house.gov/hearing', {}, {video}, set()) == {video: [200]}


def test_hidden_video_cannot_prove_even_an_unlinked_addition():
    from viewer_publication.recording_pages import recording_page_events

    markup = b'<main hidden><iframe src="https://youtube.com/embed/Fyr9cXKd6NU"></iframe></main>'
    assert recording_page_events(markup, 'https://transportation.house.gov/hearing', {}, set(), {'youtube:Fyr9cXKd6NU'}) == {}


@pytest.mark.parametrize('root', ['main', 'body'])
@pytest.mark.parametrize('section,article,calendar_event,expected', [
    (None, None, 200, [200]),
    (200, 200, 200, [200]),
    (None, 300, 200, []),
    (200, 300, 200, []),
    (200, 300, None, []),
])
def test_detail_page_requires_calendar_and_explicit_event_links_to_agree(root, section, article, calendar_event, expected):
    from viewer_publication.recording_pages import recording_page_events

    def link(event):
        return f'<a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID={event}">Hearing</a>' if event else ''

    markup = f'''<{root}><section>{link(section)}</section><article><h1>Bridge hearing</h1>
        <p>Hearing Date: November 20, 2026</p>{link(article)}
        <iframe src="https://youtube.com/embed/Fyr9cXKd6NU"></iframe></article></{root}>'''.encode()
    calendar = {('hspw', '2026-11-20'): {calendar_event: {}}} if calendar_event else {}
    video = 'youtube:Fyr9cXKd6NU'
    assert recording_page_events(markup, 'https://transportation.house.gov/hearings/bridge', calendar,
                                 {video}, set()) == {video: expected}


@pytest.mark.parametrize('date_field,other_day', [
    ('<p>Hearing Date: September 14, 2023</p>', '2023-09-14'),
    ('<p>Hearing Date: September 14, 2023</p>', None),
    ('', '2023-07-19'),
    ('<p hidden>Hearing Date: September 14, 2023</p>', '2023-07-19'),
    ('<p>Hearing Date: September 14, 2023</p><p>Hearing Date: October 2, 2023</p>', '2023-07-19'),
])
def test_detail_page_keeps_conflicting_links_without_a_proven_date_mismatch(date_field, other_day):
    from viewer_publication.recording_pages import recording_page_events

    # The metadata still identifies 200 when the displayed date is missing or ambiguous.
    video = 'youtube:b_jnl2BXNfs'
    markup = f'''<html><head><script type="application/ld+json">
        {{"@type":"Event","name":"Bridge hearing","startDate":"2023-09-14"}}</script></head><body>
        <section><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=200">Meeting</a></section>
        <article><h1>Bridge hearing</h1>{date_field}
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=300">Repository</a>
        <iframe src="https://youtube.com/embed/b_jnl2BXNfs"></iframe></article></body></html>'''.encode()
    calendar = {('hspw', '2023-09-14'): {200: dict(title='Bridge hearing')}}
    if other_day:
        calendar.setdefault(('hspw', other_day), {})[300] = dict(title='Road hearing')
    assert recording_page_events(markup, 'https://transportation.house.gov/hearings/bridge', calendar,
                                 {video}, set()) == {video: []}


def test_wrong_date_repository_link_cannot_claim_a_house_hearing_video():
    from viewer_publication.recording_pages import recording_page_events

    video = 'youtube:b_jnl2BXNfs'
    markup = b'''<main><h1>VA Electronic Health Record Modernization: Get Well Soon?</h1>
        <p class="hearing__date"><date>09.14.23</date></p>
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=116202">Committee Repository here</a>
        <iframe src="https://www.youtube.com/embed/b_jnl2BXNfs"></iframe></main>'''
    url = 'https://veterans.house.gov/hearings/electronic-health-record-modernization'
    calendar = {('hsvr', '2023-07-19'): {116202: dict(title='Legislative hearing')}}
    assert recording_page_events(markup, url, calendar, {video}, set()) == {video: []}

    # Two hearings on the displayed day require a title match to identify the recording.
    calendar['hsvr', '2023-09-14'] = {
        116317: dict(title='VA Electronic Health Record Modernization: Get Well Soon?'),
        300: dict(title='Veteran housing assistance'),
    }
    assert recording_page_events(markup, url, calendar, {video}, set()) == {video: [116317]}


def bridge_hearing_events(*, dates='<p>Hearing Date: September 14, 2023</p>', metadata_day=None,
                          current='Bridge repair funding', stale='Legislative hearing', sibling='',
                          heading='Bridge repair funding', metadata_title='Bridge repair funding', root='article', title='',
                          repository_event=116202):
    from viewer_publication.recording_pages import recording_page_events

    metadata = json.dumps({'@type': 'Event', 'name': metadata_title, 'startDate': metadata_day})
    head = f'<script type="application/ld+json">{metadata}</script>' if metadata_day else ''
    markup = f'''<html><head><title>{title}</title>{head}</head><body><{root}><h1>{heading}</h1>{dates}
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID={repository_event}">Repository</a>
        <iframe src="https://youtube.com/embed/b_jnl2BXNfs"></iframe></{root}>{sibling}</body></html>'''.encode()
    calendar = {('hspw', '2023-09-14'): {116317: dict(title=current, sittings=[])},
                ('hspw', '2023-07-19'): {116202: dict(title=stale, sittings=[])}}
    video = 'youtube:b_jnl2BXNfs'
    return recording_page_events(markup, 'https://transportation.house.gov/hearings/bridge', calendar, {video}, set())[video]


@pytest.mark.parametrize('root', ['article', 'main'])
def test_wrong_date_json_ld_cannot_restore_the_stale_explicit_event(root):
    date = '<header><p>Hearing Date: September 14, 2023</p></header>'
    assert bridge_hearing_events(dates=date, metadata_day='2023-07-19', root=root) == []


def test_incidental_date_in_prose_cannot_override_an_explicit_link():
    assert bridge_hearing_events(dates='<p>Last update: September 14, 2023</p>', metadata_day='2023-09-14') == []


@pytest.mark.parametrize('statement,expected', [
    ('<p>Event ID: 0116202</p>', []),
    ('<p><strong>Event ID:</strong> 119999</p>', []),
    ('<p>Event ID: 116317</p>', [116317]),
    ('<p hidden>Event ID: 116202</p>', [116317]),
    ('<p>https://congress.gov/event/118th-congress/house-event/119999</p>', []),
])
def test_visible_event_statement_must_agree_with_the_recording(statement, expected):
    assert bridge_hearing_events(sibling=statement) == expected


@pytest.mark.parametrize('deadline', ['September 21, 2023', '<time>September 21, 2023</time>'])
def test_filing_deadline_in_prose_does_not_conflict_with_hearing_date(deadline):
    assert bridge_hearing_events(repository_event=116317,
                                 sibling=f'<p>Written testimony is due {deadline}.</p>') == [116317]


def test_sitewide_committee_title_is_not_evidence_for_the_hearing_subject():
    assert bridge_hearing_events(heading='National cemetery maintenance funding',
                                 title="The House Committee on Veterans' Affairs",
                                 current='Putting Veterans First', stale='Reviewing the Digital G.I. Bill Program') == []


def test_subcommittee_hearing_heading_identifies_a_named_proceeding():
    assert bridge_hearing_events(heading='Subcommittee on Economic Opportunity Legislative Hearing',
                                 title="The House Committee on Veterans' Affairs",
                                 current='Economic Opportunity hearing',
                                 stale='Reviewing the Digital G.I. Bill Program') == [116317]


@pytest.mark.parametrize('current,stale,expected', [
    ('Road resurfacing', 'Bridge repair funding', []),
    ('Bridge repair', 'Repair funding', []),
    ('Bridge repair', 'Bridge repair funding', []),
    ('Bridge safety', 'Road resurfacing', [116317]),
    ('Bridge repair', 'Bridge safety', [116317]),
])
def test_discarding_a_wrong_date_link_requires_strictly_better_visible_title(current, stale, expected):
    assert bridge_hearing_events(current=current, stale=stale, metadata_day='2023-09-14',
                                 metadata_title=current) == expected


def test_generic_calendar_title_words_cannot_discard_an_explicit_event():
    assert bridge_hearing_events(heading='Open legislative hearing', current='Open legislative hearing',
                                 stale='Road resurfacing') == []


def test_calendar_corroboration_uses_the_page_title_without_the_committee_suffix():
    assert bridge_hearing_events(heading='Hearing', title='Road resurfacing | House Committee on Bridge Repair',
                                 current='Bridge repair funding', stale='Road safety', metadata_day='2023-09-14') == []
    assert bridge_hearing_events(heading='Hearing', title='Bridge safety | House Committee on Road Resurfacing',
                                 current='Bridge repair funding', stale='Road resurfacing', metadata_day='2023-09-14') == [116317]


@pytest.mark.parametrize('second_date', [
    '<dl><dt>Hearing Date:</dt><dd>July 19, 2023</dd></dl>',
    '<time>July 19, 2023</time>',
    '<span class="published date">July 19, 2023</span>',
    '<h2>Hearing on July 19, 2023</h2>',
    '<p>Hearing Date: July 19, 2023</p>',
    '<section><strong>Hearing Date:</strong> July 19, 2023</section>',
    '<p>This hearing has been rescheduled for July 19, 2023.</p>',
    '<p>The meeting will now take place on Wednesday, July 19, 2023.</p>',
])
def test_date_sources_cannot_hide_a_second_visible_proceeding_day(second_date):
    assert bridge_hearing_events(dates='<p>Hearing Date: September 14, 2023</p>' + second_date,
                                 metadata_day='2023-09-14') == []


def test_css_hidden_date_cannot_break_a_two_link_conflict():
    assert bridge_hearing_events(dates='<div style="display:none"><p>Hearing Date: September 14, 2023</p></div>',
                                 sibling='<section><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=116317">Meeting</a></section>',
                                 metadata_day='2023-09-14') == []


@pytest.mark.parametrize('tag', ['section', 'div', 'p'])
@pytest.mark.parametrize('root', ['article', 'main'])
def test_unknown_sibling_event_vetoes_a_detail_page_match(tag, root):
    sibling = f'<{tag}><a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=119999">Other meeting</a></{tag}>'
    assert bridge_hearing_events(sibling=sibling, root=root) == []


@pytest.mark.parametrize('tag,attributes', [('article', ''), ('li', ''),
                                            ('div', 'class="hearing-card"'), ('section', 'class="hearing"')])
def test_listing_binds_each_video_to_its_own_event(tag, attributes):
    from viewer_publication.recording_pages import page_links, recording_page_events

    url = 'https://transportation.house.gov/hearings/fixture'
    first, second = 'youtube:Fyr9cXKd6NU', 'youtube:Sibling0001'
    def block(video, event=''):
        return f'<{tag} {attributes}><a href="https://youtu.be/{video.split(":")[1]}">Watch</a>{event}</{tag}>'
    heading = '<h1>Bridge hearing</h1><p>Hearing Date: November 20, 2026</p>'
    calendar = {('hspw', '2026-11-20'): {116718: {}}}
    def page(*blocks):
        content = ''.join(blocks)
        if tag == 'li':
            content = f'<ul>{content}</ul>'
        return f'<main>{heading}{content}</main>'.encode()
    def events(markup):
        return recording_page_events(markup, url, calendar, {first, second}, set())
    # The same calendar identifies a single detail page but cannot identify two proceedings.
    assert events(page(block(first))) == {first: [116718]}
    assert events(page(block(first), block(second))) == {first: [], second: []}
    house = '<a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=116718">Meeting A</a>'
    congress = '<a href="https://www.congress.gov/event/118th-congress/house-event/0116719">Meeting B</a>'
    assert events(page(house, block(first), block(second))) == {first: [], second: []}
    assert events(page(block(first, house), block(second))) == {first: [116718], second: []}
    both = page(block(first, house), block(second, congress))
    assert events(both) == {first: [116718], second: [116719]}
    assert page_links(both, url, calendar) == ({first, second}, [])
    between = '<a href="https://youtu.be/Outside0001">Other recording</a>'
    listing = page(house, between, block(first, house), block(second))
    assert recording_page_events(listing, url, calendar, {'youtube:Outside0001'}, set()) == {}
    assert recording_page_events(page(house, block(first)), url, {}, {first}, set()) == {first: [116718]}


def test_new_publisher_match_must_name_the_event_on_the_page_or_in_the_held_listing(tmp_path):
    from viewer_publication.data_only_night import _linked_additions
    base, candidate = tmp_path / 'base', tmp_path / 'candidate'
    base.mkdir()
    candidate.mkdir()
    video, event, body = 'youtube:Fyr9cXKd6NU', 116718, 'c' * 64
    listing = pa.Table.from_pylist([dict(event_id=event, videos=[dict(video_key=video)])])
    pq.write_table(listing, candidate / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(event_id=event, video_key=video, basis='publisher_link',
        source_ref='meetings.videos', decision='linked', status='asserted')]), candidate / 'recording_matches.parquet')
    def prove(events):
        pages = {video: {body: dict(receipt_key='admitted-page', event_ids=events)}}
        return _linked_additions(base, candidate, {video: {event}}, pages)
    # The candidate agrees with itself about the wrong event. Its linking page names another one.
    assert prove([116719])[1]
    entries, reasons = prove([event])
    assert not reasons and entries[video][event]['corroboration'] == 'committee_page'
    pq.write_table(listing, base / 'meetings.parquet')
    entries, reasons = prove([])
    assert not reasons and entries[video][event]['corroboration'] == 'held_publisher'


def test_publisher_replacement_accepts_unchanged_source_ref_and_non_detail_house_page(recording_sweep, tmp_path):
    decide, path, traces, raw, _, candidate = recording_sweep
    base_dir = candidate.parent / 'base'
    publisher_video, event = 'youtube:Fyr9cXKd6NU', 116718
    held_via = '70b1b481cd641a3d523f83fb823cbb24d8d42c9b846e2c50259238c34ced0556'
    new_page = traces[0]['sha']

    cand_rows = pq.read_table(candidate / 'recording_matches.parquet').to_pylist()
    for r in cand_rows:
        if r.get('basis') == 'committee_page' and r.get('video_key') == publisher_video and r.get('event_id') == event:
            r['source_ref'] = 'committee_page:' + held_via
            r['note'] = 'house_doc_link'
    pq.write_table(pa.Table.from_pylist(cand_rows), candidate / 'recording_matches.parquet')

    # Keep held_via as base source_ref so candidate source_ref does not change, and omit new_page from detail.parquet.
    base_rows = pq.read_table(base_dir / 'recording_matches.parquet').to_pylist()
    for r in base_rows:
        if r.get('basis') == 'committee_page' and r.get('video_key') == publisher_video and r.get('event_id') == event:
            r['source_ref'] = 'committee_page:' + held_via
    pq.write_table(pa.Table.from_pylist(base_rows), base_dir / 'recording_matches.parquet')
    det_rows = [dict(saved_body=bytes.fromhex(held_via), saved_media_type='text/html')]
    pq.write_table(pa.Table.from_pylist(det_rows), base_dir / 'detail.parquet')
    pq.write_table(pa.Table.from_pylist(det_rows), candidate / 'detail.parquet')

    entries, reasons, facts = decide()
    assert not reasons and len(entries) == 7
    r, = facts['replaced_recording_matches']
    assert (r['event_id'], r['reason'], r['candidate_page']) == (event, 'publisher_corroborated', new_page)

    # A held page cannot corroborate the replacement even when candidate source_ref is unchanged.
    traces[0]['receipt_key'] = LIVE_KEYS[0]
    entries, reasons, _ = decide()
    assert not entries
    assert any('removed keys' in reason for reason in reasons)


def test_linked_addition_accepts_via_committee_page_citation(tmp_path):
    from viewer_publication.data_only_night import _linked_additions
    base, candidate = tmp_path / 'base', tmp_path / 'candidate'
    base.mkdir()
    candidate.mkdir()
    video, event = 'youtube:Fyr9cXKd6NU', 116718
    min_body, via_body = '0' * 64, 'f' * 64
    pq.write_table(pa.Table.from_pylist([dict(
        event_id=event, video_key=video, basis='committee_page',
        source_ref='committee_page:' + min_body,
        note=f'house_doc_link [via committee_page:{via_body}]',
        decision='linked', status='asserted',
    )]), candidate / 'recording_matches.parquet')

    pages = {video: {via_body: dict(receipt_key='admitted-page', receipt_line=1, event_ids=[event])}}
    proven, reasons = _linked_additions(base, candidate, {video: {event}}, pages)
    assert not reasons and proven[video][event]['corroboration'] == 'committee_page'

    wrong_pages = {video: {'a' * 64: dict(receipt_key='admitted-page', receipt_line=1, event_ids=[event])}}
    proven, reasons = _linked_additions(base, candidate, {video: {event}}, wrong_pages)
    assert not proven[video] and len(reasons) == 1


def test_proceeding_kind_narrows_same_day_markup_from_hearing():
    from viewer_publication.recording_pages import recording_page_events
    video = 'youtube:1OZov_getuU'
    markup = b'''<main><article class="single-post">
        <span class="date">Markup Date: July 25, 2014 9:00 am</span>
        <h1>Full Committee Business Meeting - July 25, 2014</h1>
        <iframe src="https://www.youtube.com/embed/1OZov_getuU"></iframe>
        <p>Resolution of the Committee on Oversight and Government Reform</p>
    </article></main>'''
    url = 'https://oversight.house.gov/markup/full-committee-business-meeting-july-25-2014/'
    calendar = {('hsgo', '2014-07-25'): {
        102581: dict(title='White House Office of Political Affairs hearing', meeting_type='HHRG', sittings=[]),
        102586: dict(title='a motion or resolution concerning David Simas', meeting_type='HMKP', sittings=[]),
    }}
    assert recording_page_events(markup, url, calendar, {video}, set()) == {video: [102586]}

    ambiguous = {('hsgo', '2014-07-25'): {
        102586: dict(title='First generic resolution', meeting_type='HMKP', sittings=[]),
        102587: dict(title='Second generic resolution', meeting_type='HMKP', sittings=[]),
    }}
    assert recording_page_events(markup, url, ambiguous, {video}, set()) == {video: []}


def test_strong_body_title_corroboration_and_joint_parenthetical_matching():
    from viewer_publication.recording_pages import recording_page_events
    video = 'youtube:bIDsOl6HeOI'
    url = 'https://waysandmeans.house.gov/event/ways-means-hold-meeting/'
    markup = b'''<main><h1>Ways and Means to Hold Meeting</h1>
        <span class="date-bar">February 14, 2017</span>
        <p>Adoption of Ways and Means Committee Authorization and Oversight Plan for the 115th Congress
        and Views and Estimates on the Fiscal Year 2018 Federal Budget and ratification of Subcommittee assignments.</p>
        <iframe src="https://www.youtube.com/embed/bIDsOl6HeOI"></iframe></main>'''
    calendar = {('hswm', '2017-02-14'): {
        105586: dict(title='Ways and Means Committee Authorization and Oversight Plan and Views and Estimates on the Fiscal Year 2018 Federal Budget',
                     meeting_type='HMKP', sittings=[]),
    }}
    assert recording_page_events(markup, url, calendar, {video}, set()) == {video: [105586]}

    # Weak body overlap with generic heading remains rejected when require_title is True.
    weak = b'''<main><h1>Ways and Means to Hold Meeting</h1>
        <span class="date-bar">February 14, 2017</span>
        <p>Committee oversight remarks only.</p>
        <iframe src="https://www.youtube.com/embed/bIDsOl6HeOI"></iframe></main>'''
    assert recording_page_events(weak, url, calendar, {video}, set()) == {video: []}

    # Joint hearing parenthetical suffix does not block exact title match against another hearing on the same day.
    rail_video = 'youtube:t2bXsHlAD-4'
    rail_markup = b'''<html><head><script type="application/ld+json">
        {"@type":"Event","name":"Rail Service Challenges and the Impact on Agriculture","startDate":"2022-09-15"}</script></head>
        <body><main><h1>Rail Service Challenges and the Impact on Agriculture</h1>
        <p>Hearing Date: September 15, 2022</p>
        <iframe src="https://www.youtube.com/embed/t2bXsHlAD-4"></iframe></main></body></html>'''
    rail_cal = {('hspw', '2022-09-15'): {
        115100: dict(title='Rail Service Challenges and the Impact on Agriculture (Joint Hearing with Agriculture)', meeting_type='HHRG', sittings=[]),
        115108: dict(title='FEMA Recovery Efforts in Puerto Rico', meeting_type='Hearing', sittings=[]),
    }}
    assert recording_page_events(rail_markup, 'https://transportation.house.gov/hearings/rail', rail_cal, {rail_video}, set()) == {rail_video: [115100]}


def test_postponed_page_keeps_corroborated_explicit_event_when_other_day_has_meetings():
    from viewer_publication.recording_pages import recording_page_events
    video = 'youtube:wz9NwXz-qOg'
    url = 'https://foreignaffairs.house.gov/committee-activity/hearings/postponed-foreign-policy'
    markup = b'''<main><article>
        <h1>POSTPONED: Foreign Policy, Interrupted: How Fraud, Waste, and Abuse Blunt America's Impact Abroad</h1>
        <div class="evo-hearing__field-evo-meeting-date"><time>Thu, 09/19/2024 - 1:17 PM</time></div>
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=117696">Repository</a>
        <iframe src="https://www.youtube.com/embed/wz9NwXz-qOg"></iframe></article></main>'''
    calendar = {
        ('hsfa', '2024-09-19'): {
            117655: dict(title='Israel and the Middle East', meeting_type='Hearing', sittings=[]),
            117666: dict(title='State Department Grant Awards', meeting_type='Hearing', sittings=[]),
        },
        ('hsfa', '2024-09-26'): {117696: dict(title="Foreign Policy, Interrupted: How Fraud, Waste, and Abuse Blunt America's Impact Abroad", meeting_type='Hearing', sittings=[])},
    }
    assert recording_page_events(markup, url, calendar, {video}, set()) == {video: [117696]}

    wrong_comm = {
        ('hsfa', '2024-09-19'): calendar['hsfa', '2024-09-19'],
        ('hsvr', '2024-09-26'): {117696: dict(title="Foreign Policy, Interrupted: How Fraud, Waste, and Abuse Blunt America's Impact Abroad", meeting_type='Hearing', sittings=[])},
    }
    assert recording_page_events(markup, url, wrong_comm, {video}, set()) == {video: []}


def test_combined_sitting_page_keeps_multiple_corroborated_explicit_events():
    from viewer_publication.recording_pages import recording_page_events
    video = 'youtube:6KsIx80B3ik'
    url = 'https://democrats-veterans.house.gov/events/hearings/combined'
    markup = b'''<main><div class="hearing article">
        <h1>Full Committee Business Meeting and Oversight Hearing</h1>
        <p>Hearing Date: March 23, 2023</p>
        <p>Full Committee Business Meeting to Authorize the Women Veterans Task Force
        followed by U.S. Department of Veterans Affairs Budget Request for Fiscal Years 2024 and 2025.</p>
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=115499">Markup</a>
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=115491">Hearing</a>
        <iframe src="https://www.youtube.com/embed/6KsIx80B3ik"></iframe></div></main>'''
    calendar = {('hsvr', '2023-03-23'): {
        115491: dict(title='U.S. Department of Veterans Affairs Budget Request for Fiscal Years 2024 and 2025', sittings=[]),
        115499: dict(title='Business Meeting to Authorize the Women Veteran Task Force', sittings=[]),
    }}
    assert recording_page_events(markup, url, calendar, {video}, set()) == {video: [115491, 115499]}

    uncorroborated = b'''<main><div class="hearing article">
        <h1>Full Committee Hearing</h1>
        <p>Hearing Date: March 23, 2023</p>
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=115499">One</a>
        <a href="https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=115491">Two</a>
        <iframe src="https://www.youtube.com/embed/6KsIx80B3ik"></iframe></div></main>'''
    assert recording_page_events(uncorroborated, url, calendar, {video}, set()) == {video: []}


def test_recaptured_pages_reads_list_and_detail_once_across_multiple_pages(tmp_path, monkeypatch):
    import gzip

    n = 5
    live_dir, cand_dir = tmp_path / 'live', tmp_path / 'candidate'
    live_dir.mkdir(); cand_dir.mkdir()
    titles = [f'Hearing {i}' for i in range(n)]
    for d in (live_dir, cand_dir):
        pq.write_table(pa.table({'title': titles}), d / 'list.parquet')
        pq.write_table(pa.table({'title_source': ['page_title'] * n, 'saved_media_type': ['text/html'] * n}), d / 'detail.parquet')

    raw_receipts = {}
    addr_answers, link_answers, lookup_answers, trace_rows = [], [], [], []
    for i in range(n):
        live_b = f'{i:064x}'
        cand_b = f'{(i + 100):064x}'
        url = f'https://committee.house.gov/calendar/eventsingle.aspx?EventID={i}'
        rkey = f'receipts/house/pages/2026-11-17/run-{i}.jsonl.gz'
        raw_receipts[rkey] = gzip.compress((json.dumps(dict(url=url, http_status=200, captures=[dict(sha256=cand_b)])) + '\n').encode())
        trace_rows.append(dict(prefix=cand_b[:16], receipt_key=rkey, receipt_line=1, sha=cand_b))
        addr_answers.append(dict(key=url, live_row=i, live_body=live_b, candidate_rows=[i], candidate_bodies=[cand_b]))
        link_answers.append(dict(key=f'{i:016x}', live_row=i, live_body=live_b, candidate_row=i, candidate_body=cand_b))
        lookup_answers.append(dict(key=f'{(i + 50):016x}', live_row=i, live_body=live_b, candidate_rows=[i], candidate_bodies=[cand_b]))

    read_calls = []
    real_read_table = pq.read_table

    def spy_read_table(path, *args, **kwargs):
        read_calls.append((Path(path).parent.name, Path(path).name))
        return real_read_table(path, *args, **kwargs)

    monkeypatch.setattr(pq, 'read_table', spy_read_table)
    rule = link_rule(False, changed=n, changed_answers=link_answers,
                     lookup_changed=n, lookup_changed_answers=lookup_answers,
                     address_changed=n, address_changed_answers=addr_answers)
    proven, reasons, facts = recaptured_pages(
        rule, live_dir, cand_dir, new_receipts=set(raw_receipts),
        trace=lambda _keys: trace_rows, read_receipt=lambda k: raw_receipts[k],
    )
    assert reasons == [] and len(facts['recaptures']) == n and len(proven) == 3 * n
    # Each release's list.parquet and detail.parquet are loaded once, not once per page.
    assert sorted(read_calls) == [('candidate', 'detail.parquet'), ('candidate', 'list.parquet'),
                                  ('live', 'detail.parquet'), ('live', 'list.parquet')]


def test_batched_receipts_scale_data_only_caps_by_record_count_and_fail_closed_on_corrupt_batch(releases):
    """Batched capture receipts (`*-batch-NNNNNN.jsonl.gz`) count valid JSON receipt lines
    so nightly caps scale with capture activity instead of batch file count, while failing
    closed on corrupt/empty/non-receipt batch payloads."""
    import gzip

    base = releases('base', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    same = releases('same', ['t'] * 1000, ['n'] * 200 + [None] * 800)
    batch_keys = [
        f'receipts/senate/pages/2026-12-22/20261222T033057Z-b741e540efc8-batch-{i:06d}.jsonl.gz'
        for i in range(1, 5)
    ]
    rec_line = json.dumps(dict(mode='fetch', outcome='stored', http_status=200, captures=[]))
    raw_batches = {
        key: gzip.compress(('\n'.join([rec_line] * 500) + '\n').encode())
        for key in batch_keys
    }
    value = report(
        group('detail.parquet', 'added rows', 277, 'no surviving link key'),
        group('detail.parquet', 'changed title', 63),
        group('url_state.parquet', 'changed attempts', 1970),
        group('url_state.parquet', 'changed linked_from', 2302),
    )

    # Without read_receipt, 4 batch keys cap each group at GROUP_FLOOR (50) and refuse.
    entries_uncounted, reasons_uncounted, _ = data_only_causes(
        value, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, *batch_keys], base_dir=base, candidate_dir=same,
    )
    assert not entries_uncounted and any('50 rows this night may add or change' in r for r in reasons_uncounted)

    # With read_receipt, 4 batch files x 500 lines = 2000 receipt records pass cleanly.
    entries, reasons, facts = data_only_causes(
        value, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, *batch_keys], base_dir=base, candidate_dir=same,
        read_receipt=raw_batches.__getitem__,
    )
    assert reasons == [] and len(entries) == 4
    assert facts['new_receipts'] == 4 and facts['new_receipt_records'] == 2000

    # A corrupt/empty/non-receipt batch fails closed.
    bad_batches = dict(raw_batches, **{batch_keys[0]: gzip.compress(b'{"not_a_receipt": 1}\n')})
    bad_entries, bad_reasons, _ = data_only_causes(
        value, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, *batch_keys], base_dir=base, candidate_dir=same,
        read_receipt=bad_batches.__getitem__,
    )
    assert not bad_entries and any('could not count receipt records' in r for r in bad_reasons)


def test_added_recording_pages_counts_unlinked_recordings_per_batched_receipt_line():
    """Multiple committee pages packed into one batched receipt file each get the per-record
    unlinked cap, while one single receipt line exceeding UNLINKED_PER_RECEIPT still refuses."""
    from viewer_publication.data_only_night import UNLINKED_PER_RECEIPT, added_recording_pages

    batch_key = 'receipts/senate/pages/2026-12-22/20261222T033057Z-b741e540efc8-batch-000001.jsonl.gz'
    spread_pages = {
        f'senate:v{i:03d}': {f'{i:064x}': dict(receipt_key=batch_key, receipt_line=(i // 4) + 1)}
        for i in range(UNLINKED_PER_RECEIPT + 4)
    }
    additions, reasons = added_recording_pages(list(spread_pages), spread_pages, {batch_key})
    assert reasons == [] and len(additions) == UNLINKED_PER_RECEIPT + 4

    concentrated_pages = {
        f'senate:c{i:03d}': {f'{i:064x}': dict(receipt_key=batch_key, receipt_line=1)}
        for i in range(UNLINKED_PER_RECEIPT + 1)
    }
    _, conc_reasons = added_recording_pages(list(concentrated_pages), concentrated_pages, {batch_key})
    assert conc_reasons == [
        f'data-only night: {batch_key}:1 accounts for {UNLINKED_PER_RECEIPT + 1} added recordings, '
        f'above the limit of {UNLINKED_PER_RECEIPT}'
    ]


@pytest.mark.parametrize('replace', [False, True], ids=['addition', 'replacement'])
def test_senate_recording_changes_require_a_new_publisher_listing(tmp_path, replace):
    """Exercise the filtered additions reader and the two-release replacement reader."""
    import gzip
    from hashlib import sha256

    base, candidate = tmp_path / 'base', tmp_path / 'candidate'
    event = 338969
    old, new = 'senate:fixtureold', 'senate:fixturenew'
    receipt = 'receipts/congress/meetings/2026-12-23/fixture.jsonl.gz'
    schema = pa.schema([
        ('match_id', pa.string()), ('event_id', pa.int64()), ('video_key', pa.string()), ('recording_key', pa.string()),
        ('basis', pa.string()), ('source_ref', pa.string()), ('decision', pa.string()), ('status', pa.string()),
        ('note', pa.string()),
    ])
    # A retained upload on a different event cannot corroborate this event.
    for directory, key in [(base, old if replace else None), (candidate, new)]:
        directory.mkdir()
        held = 'youtube:Fixture0001'
        meetings = [dict(event_id=event + 1, videos=[dict(video_key=held, url='https://youtu.be/Fixture0001')])]
        matches = [dict(match_id=held, event_id=event + 1, video_key=held, basis='publisher_link',
                        decision='linked', status='asserted', source_ref='meetings.videos')]
        recordings = [dict(video_key=held, event_ids=[event + 1])]
        if key:
            url = 'https://www.senate.gov/isvp/?filename=' + key.removeprefix('senate:')
            meetings.append(dict(event_id=event, videos=[dict(video_key=key, url=url)]))
            matches.append(dict(matches[0], event_id=event, match_id=key, video_key=None, recording_key=key))
            recordings.append(dict(video_key=key, event_ids=[event]))
        if replace and directory == candidate:
            recordings.append(dict(video_key=old, event_ids=[]))
        pq.write_table(pa.Table.from_pylist(meetings), directory / 'meetings.parquet')
        pq.write_table(pa.Table.from_pylist(recordings), directory / 'recordings.parquet')
        pq.write_table(pa.Table.from_pylist(matches, schema=schema), directory / 'recording_matches.parquet')

    groups = [group('recordings.parquet', 'added keys', 1, 'with event_ids; source not traced'),
              group('recording_matches.parquet', 'added keys', 1, 'no evidence given')]
    if replace:
        groups.append(group('recording_matches.parquet', 'removed keys', -1, 'no evidence given'))
    change = dict(link_rule=link_rule(), failing=groups, files={
        name: dict(rows=dict(base=100, candidate=101), groups=[g for g in groups if g['file'] == name])
        for name in ('recordings.parquet', 'recording_matches.parquet')})

    def decide(filename):
        body = json.dumps(dict(committeeMeeting=dict(eventId=str(event), videos=[
            dict(url='https://www.senate.gov/isvp/?filename=' + filename)]))).encode()
        digest = sha256(body).hexdigest()
        record = dict(mode='fetch', outcome='stored', http_status=200, retrieved_at='2026-12-23T08:56:40Z',
                      url=f'https://api.congress.gov/v3/committee-meeting/119/senate/{event}?format=json',
                      captures=[dict(sha256=digest, complete=True, stored_suffix='.gz', attempt=0, member_path=None)])
        store = {receipt: gzip.compress(json.dumps(record).encode()),
                 f'bodies/sha256/{digest[:2]}/{digest}.gz': gzip.compress(body)}
        return data_only_causes(change, candidate_record=INPUTS, live_records=[live()],
                                candidate_receipt_keys=[*LIVE_KEYS, receipt], read_receipt=store.__getitem__,
                                base_dir=base, candidate_dir=candidate)

    entries, reasons, facts = decide('fixturenew')
    assert not reasons and len(entries) == len(groups)
    assert facts['added_recording_events'][new][event]['corroboration'] == 'publisher_receipt'
    if replace:
        replacement, = facts['replaced_recording_matches']
        assert replacement['video_key'] == old and replacement['replacement_video_keys'] == [new]
    entries, reasons, _ = decide('fixtureother')
    assert not entries and any('lack publisher or committee-page corroboration' in reason for reason in reasons)


def test_congress_gov_publisher_video_replacement_and_addition_proven_from_raw_receipt(tmp_path):
    """A Congress.gov meeting receipt (including `nochamber`, e.g. CSCE event 338969) proves both
    a removed `publisher_link` match and its added replacement video, and fails closed without
    matching digest-verified raw receipt evidence."""
    import gzip
    from hashlib import sha256
    from viewer_publication.data_only_night import (
        RECORDING_MATCH_REMOVAL_ID,
        _publisher_meeting_receipts,
        _verified_congress_meeting_videos,
        data_only_causes,
    )

    base, candidate = tmp_path / 'base', tmp_path / 'candidate'
    base.mkdir()
    candidate.mkdir()
    event = 338969
    old_vk, new_vk = 'senate:csce121726', 'youtube:ZZOt4CO6u-s'
    old_url = 'https://www.senate.gov/isvp/?comm=csce&filename=csce121726'
    new_url = 'https://www.youtube.com/v/ZZOt4CO6u-s'
    detail_url = f'https://api.congress.gov/v3/committee-meeting/119/nochamber/{event}?format=json'

    rm_schema = pa.schema([
        ('match_id', pa.string()), ('event_id', pa.int64()), ('video_key', pa.string()),
        ('basis', pa.string()), ('source_ref', pa.string()), ('decision', pa.string()),
        ('status', pa.string()), ('note', pa.string()),
    ])
    pq.write_table(pa.Table.from_pylist([dict(event_id=event, videos=[dict(video_key=old_vk, url=old_url)])]),
                   base / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(event_id=event, videos=[dict(video_key=new_vk, url=new_url)])]),
                   candidate / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(video_key=old_vk, event_ids=[event])]),
                   base / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(video_key=old_vk, event_ids=[]), dict(video_key=new_vk, event_ids=[event])]),
                   candidate / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(
        match_id='m-old', event_id=event, video_key=old_vk, basis='publisher_link',
        source_ref='meetings.videos', decision='linked', status='asserted', note=None,
    )], schema=rm_schema), base / 'recording_matches.parquet')
    pq.write_table(pa.Table.from_pylist([dict(
        match_id='m-new', event_id=event, video_key=new_vk, basis='publisher_link',
        source_ref='meetings.videos', decision='linked', status='asserted', note=None,
    )], schema=rm_schema), candidate / 'recording_matches.parquet')

    receipt_key = 'receipts/congress/meetings/2026-12-23/20261223T085633Z-dc943156c748-batch-000001.jsonl.gz'
    groups = [
        ('meetings.parquet', 'changed videos', 'value differs on matched key', 1, {'value': True}),
        ('recordings.parquet', 'changed event_ids', 'value differs on matched key', 1, {'value': True}),
        ('recordings.parquet', 'added keys', 'no evidence given', 1, {}),
        ('recording_matches.parquet', 'added keys', 'no evidence given', 1, {}),
        ('recording_matches.parquet', 'removed keys', 'no evidence given', -1, {}),
    ]
    files = {}
    for filename, grp, cause, count, extra in groups:
        entry = files.setdefault(filename, {'rows': {'base': 1000, 'candidate': 1000}, 'groups': []})
        entry['groups'].append(dict(group=grp, cause=cause, count=count, status='unverified', **extra))
    report = dict(
        files=files,
        failing=[dict(file=f, **g) for f, d in files.items() for g in d['groups']],
        link_rule=dict(ok=True, missing=0, dangling=0, changed=0, lookup_changed=0,
                       address_changed=0, demoted=0, unchecked=[]),
    )

    def make_entry(payload_bytes, *, body_override=None, receipt_url=detail_url, requested_url=None,
                   retrieved_at='2026-12-23T08:56:40Z', http_status=200, captures_override=None):
        digest = sha256(payload_bytes).hexdigest()
        caps = ([dict(sha256=digest, complete=True, stored_suffix='.gz', attempt=0, member_path=None)]
                if captures_override is None else captures_override)
        rec = dict(mode='fetch', outcome='stored', http_status=http_status, url=receipt_url,
                   retrieved_at=retrieved_at, captures=caps)
        if requested_url is not None:
            rec['requested_url'] = requested_url
        return json.dumps(rec), {
            f'bodies/sha256/{digest[:2]}/{digest}.gz': gzip.compress(payload_bytes if body_override is None else body_override),
        }

    def make_store(payload_dict, **kw):
        line, objs = make_entry(json.dumps(payload_dict).encode(), **kw)
        return {receipt_key: gzip.compress((line + '\n').encode()), **objs}

    # Happy path: raw digest-verified Congress.gov nochamber detail body proves both swap and addition.
    good_store = make_store({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': new_url}]}})
    entries, reasons, facts = data_only_causes(
        report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=good_store.__getitem__,
    )
    assert reasons == [] and len(entries) == len(groups)
    repl, = facts['replaced_recording_matches']
    assert (repl['match_id'], repl['reason'], repl['replacement_video_keys']) == ('m-old', 'publisher_listing_updated', [new_vk])
    assert repl['publisher_receipt']['receipt_key'] == receipt_key
    assert facts['added_recording_events'][new_vk][event]['corroboration'] == 'publisher_receipt'
    assert any(e['id'] == RECORDING_MATCH_REMOVAL_ID and e['cause'] == 'Each removed recording match has a verified replacement.' for e in entries)

    # XML Congress.gov payload (with UTF-8 BOM and videos, plus omitted <videos>).
    xml_with_vid = (
        b'\xef\xbb\xbf<?xml version="1.0" encoding="UTF-8"?>'
        b'<api-root><committeeMeeting><congress>119</congress><chamber>NoChamber</chamber><eventId>338969</eventId>'
        b'<videos><item><url>https://www.youtube.com/v/ZZOt4CO6u-s</url></item></videos>'
        b'</committeeMeeting></api-root>'
    )
    assert _verified_congress_meeting_videos(xml_with_vid, event) == frozenset({new_vk})
    xml_no_vid = (
        b'<api-root><committeeMeeting><congress>119</congress><chamber>NoChamber</chamber>'
        b'<eventId>338969</eventId></committeeMeeting></api-root>'
    )
    assert _verified_congress_meeting_videos(xml_no_vid, event) == frozenset()
    xml_line, xml_objs = make_entry(xml_with_vid)
    xml_store = {receipt_key: gzip.compress((xml_line + '\n').encode()), **xml_objs}
    e_xml, r_xml, _ = data_only_causes(
        report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=xml_store.__getitem__,
    )
    assert r_xml == [] and len(e_xml) == len(groups)

    # Fail-closed 1: no read_receipt, still has old_vk, empty videos, wrong eventId, tampered digest, bad/redirected URL, non-200.
    for store in (
        None,
        make_store({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': old_url}, {'url': new_url}]}}),
        make_store({'committeeMeeting': {'eventId': str(event), 'videos': []}}),
        make_store({'committeeMeeting': {'eventId': '999999', 'videos': [{'url': new_url}]}}),
        make_store({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': new_url}]}},
                   body_override=b'{"committeeMeeting":{"eventId":"338969","videos":[]}}'),
        make_store({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': new_url}]}},
                   receipt_url='https://api.congress.gov/v3/committee-meeting/119/nochamber'),
        make_store({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': new_url}]}},
                   requested_url='https://api.congress.gov/v3/committee-meeting/119/nochamber/999999?format=json'),
        make_store({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': new_url}]}},
                   http_status=500),
    ):
        ent, reas, _ = data_only_causes(
            report, candidate_record=INPUTS, live_records=[live()],
            candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
            base_dir=base, candidate_dir=candidate,
            read_receipt=None if store is None else store.__getitem__,
        )
        assert not ent and reas

    # Fail-closed 2: newer capture omitting JSON "videos", newer corrupt body, missing/malformed retrieved_at,
    # and failed attempt=0 with valid attempt=1 MUST poison/refuse rather than falling back to stale captures.
    good_bytes = json.dumps({'committeeMeeting': {'eventId': str(event), 'videos': [{'url': new_url}]}}).encode()
    omitted_bytes = json.dumps({'committeeMeeting': {'eventId': str(event)}}).encode()
    assert _verified_congress_meeting_videos(omitted_bytes, event) == frozenset()

    l_early, o_early = make_entry(good_bytes, retrieved_at='2026-12-23T08:56:40Z')
    l_omitted, o_omitted = make_entry(omitted_bytes, retrieved_at='2026-12-23T08:56:40.500000+00:00')
    store_omitted = {receipt_key: gzip.compress(f'{l_early}\n{l_omitted}\n'.encode()), **o_early, **o_omitted}
    snaps = _publisher_meeting_receipts({event}, {receipt_key}, store_omitted.__getitem__)
    assert snaps[event]['videos'] == frozenset()  # newer fractional +00:00 beats earlier Z!

    l_corrupt, o_corrupt = make_entry(good_bytes, body_override=b'corrupt', retrieved_at='2026-12-23T09:00:00+00:00')
    store_corrupt = {receipt_key: gzip.compress(f'{l_early}\n{l_corrupt}\n'.encode()), **o_early, **o_corrupt}
    assert _publisher_meeting_receipts({event}, {receipt_key}, store_corrupt.__getitem__) == {}

    l_bad_ts, o_bad_ts = make_entry(good_bytes, retrieved_at='unknown')
    store_bad_ts = {receipt_key: gzip.compress(f'{l_early}\n{l_bad_ts}\n'.encode()), **o_early, **o_bad_ts}
    assert _publisher_meeting_receipts({event}, {receipt_key}, store_bad_ts.__getitem__) == {}

    good_sha = sha256(good_bytes).hexdigest()
    l_prior_attempt, o_prior = make_entry(
        good_bytes,
        captures_override=[
            dict(sha256=good_sha, complete=False, stored_suffix='.gz', attempt=0, member_path=None),
            dict(sha256=good_sha, complete=True, stored_suffix='.gz', attempt=1, member_path=None),
        ],
    )
    store_prior = {receipt_key: gzip.compress((l_prior_attempt + '\n').encode()), **o_prior}
    assert _publisher_meeting_receipts({event}, {receipt_key}, store_prior.__getitem__) == {}

    # Non-publisher committee_page additions MUST NOT read receipts/congress/meetings/ at all.
    called_keys = []
    def spy_read(k):
        called_keys.append(k)
        return good_store[k]
    cp_base, cp_cand = tmp_path / 'cp_base', tmp_path / 'cp_cand'
    cp_base.mkdir()
    cp_cand.mkdir()
    cp_body = 'a' * 64
    pq.write_table(pa.Table.from_pylist([dict(video_key=old_vk, event_ids=[event])]), cp_base / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(video_key=old_vk, event_ids=[event]), dict(video_key=new_vk, event_ids=[event])]),
                   cp_cand / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(
        match_id='m-cp', event_id=event, video_key=new_vk, basis='committee_page',
        source_ref=f'committee_page:{cp_body}', decision='linked', status='asserted', note=None,
    )], schema=rm_schema), cp_cand / 'recording_matches.parquet')
    cp_report = dict(
        files={'recordings.parquet': {'rows': {'base': 1000, 'candidate': 1001}, 'groups': [
            dict(group='added keys', cause='no evidence given', count=1, status='unverified'),
        ]}},
        failing=[dict(file='recordings.parquet', group='added keys', cause='no evidence given', count=1, status='unverified')],
        link_rule=dict(ok=True, missing=0, dangling=0, changed=0, lookup_changed=0,
                       address_changed=0, demoted=0, unchecked=[]),
    )
    e_cp, r_cp, _ = data_only_causes(
        cp_report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=cp_base, candidate_dir=cp_cand,
        recording_page_proof=lambda _w, _n: {new_vk: {cp_body: dict(receipt_key=receipt_key, event_ids=[event])}},
        read_receipt=spy_read, new_receipt_records=1,
    )
    assert r_cp == [] and len(e_cp) == 1
    assert called_keys == []

    # status='decided' on publisher_link must be rejected (status must be 'asserted').
    pq.write_table(pa.Table.from_pylist([dict(
        match_id='m-new', event_id=event, video_key=new_vk, basis='publisher_link',
        source_ref='meetings.videos', decision='linked', status='decided', note=None,
    )], schema=rm_schema), candidate / 'recording_matches.parquet')
    e_dec, r_dec, _ = data_only_causes(
        report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=good_store.__getitem__,
    )
    assert not e_dec and r_dec

    # Freshness & house_xml_updated guards when base/meetings.parquet carries provenance columns.
    pq.write_table(pa.Table.from_pylist([dict(
        match_id='m-new', event_id=event, video_key=new_vk, basis='publisher_link',
        source_ref='meetings.videos', decision='linked', status='asserted', note=None,
    )], schema=rm_schema), candidate / 'recording_matches.parquet')
    read_s = pa.struct([('body_sha256', pa.string()), ('retrieved_at', pa.string())])
    obs_s = pa.struct([('successful_read', read_s)])
    v_s = pa.list_(pa.struct([('video_key', pa.string()), ('url', pa.string())]))
    m_prov_schema = pa.schema([
        ('event_id', pa.int64()), ('videos', v_s),
        ('congress_gov_detail_observation', obs_s), ('house_xml_updated', pa.string()),
    ])
    # Same body_sha256 as base successful_read -> must refuse!
    pq.write_table(pa.Table.from_pylist([dict(
        event_id=event, videos=[dict(video_key=old_vk, url=old_url)],
        congress_gov_detail_observation=dict(successful_read=dict(body_sha256=good_sha, retrieved_at='2026-12-22T00:00:00Z')),
        house_xml_updated='2026-12-22T00:00:00Z',
    )], schema=m_prov_schema), base / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(
        event_id=event, videos=[dict(video_key=new_vk, url=new_url)],
        congress_gov_detail_observation=dict(successful_read=None),
        house_xml_updated='2026-12-22T00:00:00Z',
    )], schema=m_prov_schema), candidate / 'meetings.parquet')
    e_same_sha, r_same_sha, _ = data_only_causes(
        report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=good_store.__getitem__,
    )
    assert not e_same_sha and r_same_sha

    # Changed house_xml_updated on publisher_listing_updated -> must refuse!
    pq.write_table(pa.Table.from_pylist([dict(
        event_id=event, videos=[dict(video_key=old_vk, url=old_url)],
        congress_gov_detail_observation=dict(successful_read=None),
        house_xml_updated='2026-12-22T00:00:00Z',
    )], schema=m_prov_schema), base / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([dict(
        event_id=event, videos=[dict(video_key=new_vk, url=new_url)],
        congress_gov_detail_observation=dict(successful_read=None),
        house_xml_updated='2026-12-23T08:00:00Z',
    )], schema=m_prov_schema), candidate / 'meetings.parquet')
    e_hxml, r_hxml, _ = data_only_causes(
        report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=good_store.__getitem__,
    )
    assert not e_hxml and any('removed keys' in r for r in r_hxml)


def test_mixed_night_meeting_update_verified_plus_unverified_publisher_removal(tmp_path):
    """A mixed night with 1 MEETING_UPDATE-verified publisher_link removal (emptying videos) and
    1 unverified nochamber publisher_link replacement proves only the unverified removal cleanly."""
    import gzip
    from hashlib import sha256
    from viewer_publication.data_only_night import data_only_causes
    from viewer_publication.release_comparison import MEETING_UPDATE

    base, candidate = tmp_path / 'base', tmp_path / 'candidate'
    base.mkdir()
    candidate.mkdir()
    ev_verif, ev_unverif = 118340, 338969
    old_v_url = 'https://www.youtube.com/watch?v=OldVerif001'
    old_u_url = 'https://www.senate.gov/isvp/?comm=csce&filename=csce121726'
    new_u_url = 'https://www.youtube.com/v/ZZOt4CO6u-s'
    old_v_vk, old_u_vk, new_u_vk = 'youtube:OldVerif001', 'senate:csce121726', 'youtube:ZZOt4CO6u-s'

    read_s = pa.struct([
        ('body_sha256', pa.string()), ('receipt_key', pa.string()),
        ('source_url', pa.string()), ('retrieved_at', pa.timestamp('us', tz='UTC')),
    ])
    obs_s = pa.struct([('successful_read', read_s), ('latest_attempt', pa.struct([('evidence', pa.struct([('body_sha256', pa.string())]))]))])
    v_s = pa.list_(pa.struct([('video_key', pa.string()), ('url', pa.string())]))
    m_schema = pa.schema([('event_id', pa.int64()), ('videos', v_s), ('congress_gov_detail_observation', obs_s)])
    rm_schema = pa.schema([
        ('match_id', pa.string()), ('event_id', pa.int64()), ('video_key', pa.string()),
        ('basis', pa.string()), ('source_ref', pa.string()), ('decision', pa.string()),
        ('status', pa.string()), ('note', pa.string()),
    ])
    from datetime import datetime, timezone
    t1, t2 = datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc), datetime(2026, 12, 23, 8, 56, tzinfo=timezone.utc)
    pq.write_table(pa.Table.from_pylist([
        dict(event_id=ev_verif, videos=[dict(video_key=old_v_vk, url=old_v_url)],
             congress_gov_detail_observation=dict(
                 successful_read=dict(body_sha256='1' * 64, receipt_key='old-r', source_url=f'https://api.congress.gov/v3/committee-meeting/119/house/{ev_verif}', retrieved_at=t1),
                 latest_attempt=dict(evidence=dict(body_sha256='1' * 64)),
             )),
        dict(event_id=ev_unverif, videos=[dict(video_key=old_u_vk, url=old_u_url)],
             congress_gov_detail_observation=dict(successful_read=None, latest_attempt=None)),
    ], schema=m_schema), base / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(event_id=ev_verif, videos=[],
             congress_gov_detail_observation=dict(
                 successful_read=dict(body_sha256='2' * 64, receipt_key='new-r', source_url=f'https://api.congress.gov/v3/committee-meeting/119/house/{ev_verif}', retrieved_at=t2),
                 latest_attempt=dict(evidence=dict(body_sha256='2' * 64)),
             )),
        dict(event_id=ev_unverif, videos=[dict(video_key=new_u_vk, url=new_u_url)],
             congress_gov_detail_observation=dict(successful_read=None, latest_attempt=None)),
    ], schema=m_schema), candidate / 'meetings.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(video_key=old_v_vk, event_ids=[ev_verif]),
        dict(video_key=old_u_vk, event_ids=[ev_unverif]),
    ]), base / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(video_key=old_v_vk, event_ids=[]),
        dict(video_key=old_u_vk, event_ids=[]),
        dict(video_key=new_u_vk, event_ids=[ev_unverif]),
    ]), candidate / 'recordings.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(match_id='m-verif-old', event_id=ev_verif, video_key=old_v_vk, basis='publisher_link',
             source_ref='meetings.videos', decision='linked', status='asserted', note=None),
        dict(match_id='m-unverif-old', event_id=ev_unverif, video_key=old_u_vk, basis='publisher_link',
             source_ref='meetings.videos', decision='linked', status='asserted', note=None),
    ], schema=rm_schema), base / 'recording_matches.parquet')
    pq.write_table(pa.Table.from_pylist([
        dict(match_id='m-unverif-new', event_id=ev_unverif, video_key=new_u_vk, basis='publisher_link',
             source_ref='meetings.videos', decision='linked', status='asserted', note=None),
    ], schema=rm_schema), candidate / 'recording_matches.parquet')

    receipt_key = 'receipts/congress/meetings/2026-12-23/20261223T085633Z-dc943156c748-batch-000001.jsonl.gz'
    body = json.dumps({'committeeMeeting': {'eventId': str(ev_unverif), 'videos': [{'url': new_u_url}]}}).encode()
    digest = sha256(body).hexdigest()
    line = json.dumps(dict(
        mode='fetch', outcome='stored', http_status=200,
        url=f'https://api.congress.gov/v3/committee-meeting/119/nochamber/{ev_unverif}?format=json',
        retrieved_at='2026-12-23T08:56:40Z',
        captures=[dict(sha256=digest, complete=True, stored_suffix='.gz', attempt=0, member_path=None)],
    ))
    store = {
        receipt_key: gzip.compress((line + '\n').encode()),
        f'bodies/sha256/{digest[:2]}/{digest}.gz': gzip.compress(body),
    }
    rm_groups = [
        dict(group='removed keys', cause=MEETING_UPDATE, count=-1, status='verified', refetch_only=True),
        dict(group='removed keys', cause='no evidence given', count=-1, status='unverified'),
        dict(group='added keys', cause='no evidence given', count=1, status='unverified'),
    ]
    rec_groups = [
        dict(group='added keys', cause='no evidence given', count=1, status='unverified'),
        dict(group='changed event_ids', cause='value differs on matched key', count=2, status='unverified', value=True),
    ]
    report = dict(
        files={
            'recording_matches.parquet': {'rows': {'base': 1000, 'candidate': 1000}, 'groups': rm_groups},
            'recordings.parquet': {'rows': {'base': 1000, 'candidate': 1000}, 'groups': rec_groups},
        },
        failing=[
            dict(file='recording_matches.parquet', **g) for g in rm_groups if not g.get('refetch_only')
        ] + [dict(file='recordings.parquet', **g) for g in rec_groups],
        link_rule=dict(ok=True, missing=0, dangling=0, changed=0, lookup_changed=0,
                       address_changed=0, demoted=0, unchecked=[]),
    )
    (base / 'manifest.json').write_text(json.dumps({'release_id': '1' * 64, 'files': [
        {'name': 'meetings.parquet'}, {'name': 'recordings.parquet'}, {'name': 'recording_matches.parquet'},
    ]}))
    (candidate / 'manifest.json').write_text(json.dumps({'release_id': '2' * 64, 'files': [
        {'name': 'meetings.parquet'}, {'name': 'recordings.parquet'}, {'name': 'recording_matches.parquet'},
    ]}))
    entries, reasons, facts = data_only_causes(
        report, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=store.__getitem__,
    )
    assert reasons == [] and len(entries) == 4
    repl, = facts['replaced_recording_matches']
    assert repl['match_id'] == 'm-unverif-old' and repl['reason'] == 'publisher_listing_updated'

    # Also succeeds directly from report['files']['meetings.parquet']['congress_gov_updates'] without Diff.
    (base / 'manifest.json').unlink()
    (candidate / 'manifest.json').unlink()
    report_with_updates = dict(
        report,
        files={
            **report['files'],
            'meetings.parquet': {'rows': {'base': 2, 'candidate': 2}, 'groups': [], 'congress_gov_updates': [ev_verif]},
        },
    )
    e_fast, r_fast, f_fast = data_only_causes(
        report_with_updates, candidate_record=INPUTS, live_records=[live()],
        candidate_receipt_keys=[*LIVE_KEYS, receipt_key],
        base_dir=base, candidate_dir=candidate,
        read_receipt=store.__getitem__,
    )
    assert r_fast == [] and len(e_fast) == 4
    assert f_fast['replaced_recording_matches'][0]['match_id'] == 'm-unverif-old'

"""Reproduce reviewed capture and filename inputs from one new raw receipt."""
import json
from pathlib import Path

import pyarrow.parquet as pq

from congress_api.lake import capture_staging, captures, filenames, tables
from congress_api.lake.maintenance import verify_generations
from congress_api.lake.producer_records import ProducerRecords, encode, pin_of
from congress_api.lake.receipt_inventory import R2ReceiptStore, copy_receipts
from congress_api.retention.body_store import validate_key
from congress_api.retention.provenance import file_pin, instant, parquet_output, run_job
from congress_api.retention.writer_identity import writer_identity
from congress_shared.storage import connect_r2
from docspec_client.client import NativeDatasets
from viewer_publication.archive_model_job import _local, _pin, _selector
from viewer_publication.archive_publish_job import publication_configuration
from viewer_publication.producer_proof import BACKFILL, ROOT, find_records, snapshot_reasons

NAMES = ('captures', 'filename_readings')
FILE = {'path', 'size', 'sha256'}


def load_receipt_append(value, *, base):
    from viewer_publication.archive_backfill_job import _bucket

    if set(value) != {'version', 'bucket', 'work', 'engine_config', 'receipt_append'} or type(value['version']) is not int or value['version'] != 1:
        raise ValueError('Receipt append requires version 1, bucket, work and an engine config')
    bucket = _bucket(value['bucket'])
    job = value['receipt_append']
    if not isinstance(job, dict) or set(job) != {'receipt', 'base', 'reviewed', 'added_rows', 'decided_at'}:
        raise ValueError('Receipt append requires a pinned receipt, frozen bases and reviewed outputs')
    receipt = job['receipt']
    _pin(receipt, {'key', 'sha256', 'size'})
    validate_key(receipt['key'])
    if not receipt['key'].startswith('receipts/') or not receipt['key'].endswith('.jsonl.gz'):
        raise ValueError('Receipt append requires a raw gzip JSONL receipt key')
    instant(job['decided_at'])
    result = dict(job)
    for key, kind in [('base', 'native_table'), ('reviewed', 'parquet')]:
        if not isinstance(job[key], dict) or set(job[key]) != set(NAMES):
            raise ValueError(f'Receipt append requires {key} pins for both capture and filename tables')
        result[key] = {name: _selector(job[key][name], base) for name in NAMES}
        for selected in result[key].values():
            if selected['kind'] != kind:
                raise ValueError(f'Receipt append {key} must select an immutable {kind} input')
            if kind == 'native_table' and (selected['snapshot'] is None
                    or not selected['metadata_location'].startswith(f's3://{bucket}/')):
                raise ValueError('Receipt append base must select a snapshot in the raw bucket')
    counts = job['added_rows']
    if not isinstance(counts, dict) or set(counts) != set(NAMES) or any(type(n) is not int or n <= 0 for n in counts.values()):
        raise ValueError('Receipt append requires positive expected additions for each table')
    return dict(value, work=_local(value['work'], base), engine_config=_local(value['engine_config'], base),
                receipt_append=result)


def _combine(name, base, delta, expected, *, engine, work):
    """Copy every base row and append exactly the distinct, disjoint parsed keys."""
    keys = tables.TABLE_SPECS[name]['primary_key']
    primary_key = ','.join(keys)
    inputs = [tables.table_input('held', base), tables.table_input('delta', delta)]
    reports = run_job(work / 'counts', engine, inputs=inputs, steps=[], outputs=[], queries=[
            dict(name='base_rows', sql='SELECT count(*) AS n FROM held'),
            dict(name='delta_rows', sql='SELECT count(*) AS n FROM delta'),
            dict(name='delta_key_rows', sql=f'SELECT count(*) AS n FROM (SELECT {primary_key} FROM delta GROUP BY {primary_key})'),
            dict(name='key_overlap', sql=f'SELECT count(*) AS n FROM delta d JOIN held h USING ({primary_key})'),
        ])
    checks = {label: rows[0]['n'] for label, rows in reports.items()}
    if checks['delta_rows'] != expected or checks['delta_key_rows'] != expected or checks['key_overlap']:
        raise ValueError(f'{name}: delta does not add exactly {expected} new keys: {checks}')
    output = parquet_output(work, name, 'SELECT * FROM held UNION ALL SELECT * FROM delta', keys)
    output['settings']['footer_limit'] = 16 << 20
    run_job(work, engine, inputs=inputs, steps=[], outputs=[output])
    path = work / f'{name}.parquet'
    checks['combined_rows'] = pq.read_metadata(path).num_rows
    if checks['combined_rows'] != checks['base_rows'] + expected:
        raise ValueError(f'{name}: combined rows differ from base plus delta: {checks}')
    return dict(kind='parquet', path=str(path), **file_pin(path)), checks


def execute_receipt_append(spec, *, runtime_factory=None, storage_factory=None):
    job = spec['receipt_append']
    work = Path(spec['work'])
    writer = writer_identity(ROOT, BACKFILL)
    for name, pin in job['reviewed'].items():
        if file_pin(pin['path']) != {key: pin[key] for key in ('sha256', 'size')}:
            raise ValueError(f'{name}: reviewed input differs from its pin')

    bucket = spec['bucket']
    _, _, endpoint, _ = publication_configuration(spec['engine_config'], bucket=bucket)
    client = (storage_factory or connect_r2)(bucket=bucket, endpoint_url=endpoint)
    ledger = ProducerRecords(client=client, bucket=bucket)
    versions = dict(catalog_version=filenames.current_version(), **job['base'])
    reasons = snapshot_reasons(versions, find_records(versions, ledger, {}), ledger=ledger,
                               mapping_current=captures.current_version())
    if reasons:
        raise ValueError('Receipt append base producer proof refused:\n' + '\n'.join(reasons))

    work.mkdir(parents=True)
    receipt = job['receipt']
    head = client.head_object(Bucket=bucket, Key=receipt['key'])
    if head['ContentLength'] != receipt['size']:
        raise ValueError('Production receipt differs from the reviewed size')
    inventory = copy_receipts(R2ReceiptStore(client, bucket), [dict(key=receipt['key'], size=receipt['size'],
        etag=head['ETag'])], work / 'receipt', workers=1)
    qualified = json.loads(Path(inventory[0]['qualification']).read_text())
    if any(qualified[key] != receipt[key] for key in ('sha256', 'size')):
        raise ValueError('Production receipt bytes differ from the reviewed pin')

    report = {}
    with (runtime_factory or NativeDatasets.from_config)(spec['engine_config']) as engine:
        engine.verify_runtime()
        capture_staging.stage_captures(inventory, engine=engine, work=work / 'capture-stage')
        captured = work / 'capture-stage/captures.parquet'
        named = filenames.stage(captures=captured, recovery_files=[], engine=engine, work=work / 'filename-stage',
                                decided_at=job['decided_at'])
        if named['unreadable_pending']:
            raise ValueError('Receipt append produced unpublished filename refusals')
        for name, delta in [('captures', captured), ('filename_readings', named['readings'])]:
            selector, counts = _combine(name, pin_of(job['base'][name]), delta, job['added_rows'][name],
                                        engine=engine, work=work / name)
            reviewed = job['reviewed'][name]
            verified = 'matches reviewed Parquet SHA-256 and size'
            if any(selector[key] != reviewed[key] for key in ('sha256', 'size')):
                verify_generations(reviewed, selector, engine=engine, work=work / f'verify-{name}',
                                   keys=tables.TABLE_SPECS[name]['primary_key'], deep_verify=True)
                verified = 'EXCEPT ALL both ways against the reviewed Parquet input'
            report[name] = dict(selector=selector, counts=counts, verified=verified,
                receipt=receipt, reviewed=reviewed, delta=dict(path=str(delta), **file_pin(delta)),
                base=dict(selector=job['base'][name], record=ledger.find(name, job['base'][name])[1]))

    if writer_identity(ROOT, BACKFILL) != writer:
        raise ValueError('Receipt append writer identity changed during execution')
    producers = work / 'producers'
    producers.mkdir()
    for name, result in report.items():
        path = producers / f'{name}.json'
        path.write_bytes(encode(dict(version=1, input=name, **writer, **result)))
        result['producer'] = dict(path=str(path), **file_pin(path))
    result = dict(status='executed', tables=report)
    (work / 'backfill-report.json').write_bytes(encode(result))
    return result

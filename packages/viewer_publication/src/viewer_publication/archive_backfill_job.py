"""Plan or execute the bounded archive lake backfill job."""
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from congress_api.lake.daily import ALL_TABLE_NAMES,DAILY_CAPTURE_RECORDS
from viewer_publication.archive_model_job import _local,provenance_record_kind

FIELDS={'version','bucket','catalog_root','work','tables','batch_size','max_batches'}
OPTIONAL={'engine_config','decided_at','max_work_items','body_inventory','receipt_inventory','local_root','selective','resume','through','producers','derived_parsers','derived_scopes','qualify_html_metadata','qualify_gpo_mods','qualify_wikidata_reconcile'}


def _bucket(value):
    if not isinstance(value,str) or re.fullmatch('[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]',value) is None:
        raise ValueError('Invalid archive bucket')
    return value


def _table_ref(value):
    if (not isinstance(value,dict) or set(value)!={'namespace','name'}
            or not isinstance(value['namespace'],list) or not value['namespace']
            or any(not isinstance(p,str) or not p for p in value['namespace'])
            or not isinstance(value['name'],str) or not value['name']):
        raise ValueError('Invalid lake table reference')
    return dict(namespace=list(value['namespace']),name=value['name'])


EXPLORER_TABLE_NAMES=('video_records','committee_records')


def _tables(value):
    core=set(ALL_TABLE_NAMES)
    if not isinstance(value,dict) or not core<=value.keys() or set(value)-core-set(DAILY_CAPTURE_RECORDS)-set(EXPLORER_TABLE_NAMES):
        raise ValueError('Backfill job requires all five archive lake table references and supported optional tables')
    if 'video_records' in value and 'committee_records' not in value:
        raise ValueError('Selective backfill video records require the committee records table')
    refs={name:_table_ref(value[name]) for name in value}
    if len({json.dumps(t,sort_keys=True) for t in refs.values()})!=len(refs):
        raise ValueError('Backfill tables must name distinct explicit targets')
    return refs


def require_no_derived(spec):
    """A private backfill catalog cannot inherit a qualified daily captures baseline."""
    from congress_api.lake.daily import derived_parsers
    if derived_parsers(spec) or spec.get('derived_scopes',{})!={}:
        raise ValueError('Backfill derived passes are unsupported; use the qualified scoped HTML producer or daily scope')


def load_spec(path):
    """Validate the committed backfill job specification without opening runtime or storage."""
    path=Path(path).resolve();value=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value,dict):raise ValueError('Backfill job spec must be an object')
    require_no_derived(value)
    if value.get('status')=='blocked':
        if set(value)!={'status','reason'} or not isinstance(value.get('reason'),str) or not value['reason'].strip():
            raise ValueError('Blocked backfill job requires exactly its reason')
        return dict(value)
    if 'record_only' in value:
        from viewer_publication.archive_record_backfill import load_record_only
        return load_record_only(value,base=path.parent)
    if set(value)-FIELDS-OPTIONAL or not FIELDS<=set(value):
        raise ValueError('Backfill job requires version 1 and all explicit fields')
    if type(value['version']) is not int or value['version']!=1:
        raise ValueError('Backfill job requires version 1')
    base=path.parent
    work=_local(value['work'],base)
    if any(char in work for char in '\r\n\0'):
        raise ValueError('Backfill work path cannot contain control characters')
    catalog_root=value['catalog_root']
    if catalog_root is not None:
        if not isinstance(catalog_root,str) or not catalog_root.strip():
            raise ValueError('Backfill catalog_root must be None or a non-empty string')
        uri=urlsplit(catalog_root)
        if not uri.scheme:catalog_root=_local(catalog_root,base)
    for field_name in ('batch_size','max_batches'):
        number=value[field_name]
        if type(number) is not int or number<=0:
            raise ValueError(f'Backfill {field_name} must be a positive integer')
    result=dict(
        version=1,
        bucket=_bucket(value['bucket']),
        catalog_root=catalog_root,
        work=work,
        tables=_tables(value['tables']),
        batch_size=value['batch_size'],
        max_batches=value['max_batches'],
    )
    if 'engine_config' in value and value['engine_config'] is not None:
        result['engine_config']=_local(value['engine_config'],base)
    if 'decided_at' in value and value['decided_at'] is not None:
        if not isinstance(value['decided_at'],str) or not value['decided_at'].strip():
            raise ValueError('Backfill decided_at must be a non-empty ISO timestamp')
        result['decided_at']=value['decided_at']
    if 'max_work_items' in value and value['max_work_items'] is not None:
        if type(value['max_work_items']) is not int or value['max_work_items']<=0:
            raise ValueError('Backfill max_work_items must be a positive integer')
        result['max_work_items']=value['max_work_items']
    if 'derived_parsers' in value:
        from congress_api.lake.daily import derived_parsers
        result['derived_parsers']=derived_parsers(value)
    if 'body_inventory' in value and value['body_inventory'] is not None:
        result['body_inventory']=_local(value['body_inventory'],base)
    if 'local_root' in value and value['local_root'] is not None:
        result['local_root']=_local(value['local_root'],base)
    if 'receipt_inventory' in value and value['receipt_inventory'] is not None:
        if not isinstance(value['receipt_inventory'],list) or any(not isinstance(item,dict) for item in value['receipt_inventory']):
            raise ValueError('Backfill receipt_inventory must be a list of objects')
        result['receipt_inventory']=list(value['receipt_inventory'])
    if 'resume' in value and type(value['resume']) is not bool:
        raise ValueError('Backfill resume must be boolean')
    result['resume']=value.get('resume',False)
    if 'selective' in value:
        from viewer_publication.archive_selective import validate_selective
        result['selective']=validate_selective(value['selective'],base=base,catalog_root=catalog_root,tables=result['tables'])
    elif result['resume'] or 'through' in value or set(result['tables'])-set(ALL_TABLE_NAMES)-set(DAILY_CAPTURE_RECORDS):
        raise ValueError('Only a selective backfill can resume, stop early or build the Explorer tables')
    if 'through' in value:
        from viewer_publication.archive_selective import THROUGH
        if value['through'] not in THROUGH:raise ValueError('Selective through must be tables or model')
        result['through']=value['through']
    if 'producers' in value:
        from viewer_publication.archive_publish_job import _metadata_pin
        if not isinstance(value['producers'],dict) or not value['producers']:
            raise ValueError('Backfill producers must map each anchored table to its record pin')
        result['producers']={name:_metadata_pin(pin,base) for name,pin in value['producers'].items()}
    elif catalog_root is None and 'selective' not in value:
        # Gate 5: a head this job moves without a record refuses every later publish.
        raise ValueError('A daily backfill of the R2 lake requires the producer anchors the publisher pins')
    if 'qualify_html_metadata' in value:
        if type(value['qualify_html_metadata']) is not bool:
            raise ValueError('Backfill qualify_html_metadata must be boolean')
        if value['qualify_html_metadata'] and ('selective' in value or (catalog_root is None and 'producers' not in value)):
            raise ValueError('HTML metadata R2 qualification requires R2 producer anchors and cannot combine with selective')
        result['qualify_html_metadata']=value['qualify_html_metadata']
    if 'qualify_gpo_mods' in value:
        if type(value['qualify_gpo_mods']) is not bool:
            raise ValueError('Backfill qualify_gpo_mods must be boolean')
        if value['qualify_gpo_mods'] and ('selective' in value or value.get('qualify_html_metadata') or (catalog_root is None and 'producers' not in value)):
            raise ValueError('GPO MODS R2 qualification requires R2 producer anchors and cannot combine with selective')
        result['qualify_gpo_mods']=value['qualify_gpo_mods']
    if 'qualify_wikidata_reconcile' in value:
        if type(value['qualify_wikidata_reconcile']) is not bool:
            raise ValueError('Backfill qualify_wikidata_reconcile must be boolean')
        if value['qualify_wikidata_reconcile'] and ('selective' in value or value.get('qualify_html_metadata') or value.get('qualify_gpo_mods') or (catalog_root is None and 'producers' not in value)):
            raise ValueError('Wikidata reconciliation R2 qualification requires R2 producer anchors and cannot combine with selective')
        result['qualify_wikidata_reconcile']=value['qualify_wikidata_reconcile']
    return result


def _json_path(value):
    if isinstance(value,Path):return str(value)
    raise TypeError('Object of type '+type(value).__name__+' is not JSON serializable')


def _dumps(value):
    return json.dumps(value,sort_keys=True,default=_json_path)


def plan(spec, *, runtime_factory=None):
    require_no_derived(spec)
    if spec.get('status')=='blocked':return dict(spec)
    if 'record_only' in spec:
        return dict(status='planned',executed=False,work=spec['work'],**spec['record_only'])
    planned=dict(
        status='planned',
        executed=False,
        bucket=spec['bucket'],
        catalog_root=spec['catalog_root'],
        work=spec['work'],
        tables=spec['tables'],
        batch_size=spec['batch_size'],
        max_batches=spec['max_batches'],
    )
    if 'selective' in spec:
        planned.update(where=spec['selective']['where'],base=spec['selective']['base'],resume=spec['resume'])
        return planned
    for flag in ('qualify_html_metadata', 'qualify_gpo_mods', 'qualify_wikidata_reconcile'):
        if spec.get(flag):
            planned[flag]=True
    from tempfile import TemporaryDirectory
    from congress_api.lake.daily import inspect_targets, writer_field_paths
    from docspec_client.client import NativeDatasets, choose_runtime

    planned['writer_schemas'] = {name: sorted(writer_field_paths(name)) for name in spec['tables']}
    local_catalog = spec['catalog_root'] is not None and Path(spec['catalog_root']).exists()
    engine_config, _ = choose_runtime(spec.get('engine_config'), job_fallback=local_catalog)
    if isinstance(engine_config, str) and engine_config.strip():
        factory = runtime_factory or NativeDatasets.from_config
        with factory(engine_config) as engine:
            if (spec['catalog_root'] is None) == (getattr(engine, 'remote', None) is not None):
                engine.verify_runtime()
                max_items = spec.get('max_work_items', spec['batch_size'] * spec['max_batches'])
                with TemporaryDirectory(prefix='backfill-plan-') as temp:
                    inspected = inspect_targets(
                        spec['tables'], engine=engine, catalog_root=spec['catalog_root'],
                        work=temp, include_counts=True, max_work_items=max_items,
                    )
                planned['target_schemas'] = inspected['target_schemas']
                planned['record_counts'] = inspected['record_counts']
    return planned


def _execute_qualify_html_metadata(spec, *, runtime_factory=None, storage_factory=None, parser='html_metadata'):
    """Append missing derived readings across the R2 captures head and prove 0 pending items."""
    from concurrent.futures import ThreadPoolExecutor
    import sys
    import pyarrow as pa
    import pyarrow.parquet as pq
    from congress_api.lake import daily, filenames, readings, tables as lake_tables
    from congress_api.lake.producer_records import ProducerRecords
    from congress_api.retention.body_store import BodyStore, R2Adapter
    from congress_api.retention.provenance import file_pin
    from congress_api.retention.provenance_inventory import provenance_inventory, unreadable_inventory
    from congress_api.retention.r2 import configure_read_retries
    from congress_shared.storage import connect_r2
    from docspec_client.client import NativeDatasets, choose_runtime, runtime_record
    from viewer_publication import archive_model_profile, producer_proof
    from viewer_publication.archive_publish_job import _verify_metadata

    work = Path(spec['work'])
    if work.exists() or work.is_symlink():
        raise ValueError('Backfill work directory must be fresh')
    if spec.get('catalog_root') is not None or 'producers' not in spec:
        raise ValueError('HTML metadata R2 qualification requires R2 catalog_root=null and producer anchors')
    engine_config, choice = choose_runtime(spec.get('engine_config'), job_fallback=True)
    if not isinstance(engine_config, str) or not engine_config.strip():
        raise ValueError('Backfill execution requires an explicit engine_config or DOCSPEC_RUNTIME_CONFIG')
    work.mkdir(parents=True, exist_ok=False)
    runtime_factory = runtime_factory or NativeDatasets.from_config
    from viewer_publication.client import idle_evicting
    storage_factory = idle_evicting(storage_factory or connect_r2)
    decided_at = spec.get('decided_at') or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    with runtime_factory(engine_config) as engine:
        ran = runtime_record(engine_config, choice, log=sys.stderr)
        engine.verify_runtime()
        write_client = storage_factory(bucket=spec['bucket'], retries={'total_max_attempts': 1})
        reads = configure_read_retries(
            storage_factory(bucket=spec['bucket'], retries={'total_max_attempts': 1}, max_pool_connections=64)
        )
        raw_store = BodyStore(R2Adapter(reads, spec['bucket']))
        anchors = {}
        for name, pin in spec['producers'].items():
            identity = _verify_metadata(pin)
            anchors[name] = Path(pin['path']).read_bytes()
            identity.require(pin['path'])
        ledger = ProducerRecords(anchors, client=write_client, bucket=spec['bucket'])
        ingest_report = None
        if parser == 'wikidata_reconcile':
            ingest_prov = provenance_inventory(raw_store, work=work / 'ingest-provenance')
            decision_kinds = ('recoveries', 'reviews', 'unreadable')
            ingest_records = ingest_prov.qualify(
                row['key'] for row in ingest_prov.metadata()
                if provenance_record_kind(row['key']) in decision_kinds
            )
            ingest_provenance = {
                kind: [row for row in ingest_records if provenance_record_kind(row['key']) == kind]
                for kind in decision_kinds
            }
            ingest_daily_spec = dict(
                work=str(work / 'ingest-daily'),
                decided_at=decided_at,
                catalog_root=spec['catalog_root'],
                tables=spec['tables'],
                receipt_inventory=[],
                receipt_families=['wikidata/reconcile'],
                max_work_items=spec.get('max_work_items', spec['batch_size'] * spec['max_batches']),
                provenance=ingest_provenance,
            )
            ingest_out = daily.produce_daily(ingest_daily_spec, engine=engine, raw_store=raw_store, producer_records=ledger)
            if ingest_out.get('status') != 'completed':
                raise ValueError('wikidata/reconcile receipt ingest did not complete: ' + str(ingest_out.get('status')))
            ingest_report = dict(
                status=ingest_out['status'],
                discovered_receipts=ingest_out.get('discovered_receipts', 0),
                new_receipt_keys=list(ingest_out.get('new_receipt_keys') or []),
            )
        unreadable_snapshot = unreadable_inventory(raw_store, work=work / 'unreadable-inventory')
        tables_spec = {'captures': spec['tables']['captures'], 'readings': spec['tables']['readings']}
        heads = lake_tables.resolve_tables(
            engine=engine, catalog_root=spec['catalog_root'], work=work / 'initial-heads', tables=tables_spec,
        )
        daily.verify_target_schemas(heads, engine=engine, work=work / 'target-schemas')
        initial_plan = readings.plan(
            captures=heads['captures'], existing=heads['readings'],
            unreadable_files=unreadable_snapshot.files(), body_inventory=None, captured_copies=True,
            raw_ranges=False, local_root=work / 'unopened', engine=engine, work=work / 'initial-plan',
            decided_at=decided_at, parser=parser,
        )
        wl = pq.read_table(initial_plan['work_list'], columns=['body_sha'])
        hex_shas = sorted({b.hex() for b in wl['body_sha'].to_pylist()})
        scope_path = work / 'scope.parquet'
        pq.write_table(pa.table({'body_sha': pa.array(hex_shas, type=pa.string())}), scope_path)

        target_hexes = set(hex_shas)
        prefixes = sorted({f'bodies/sha256/{h[:2]}/' for h in hex_shas})
        listing_rows = []
        if prefixes:
            def list_one(prefix):
                matched = []
                paginator = reads.get_paginator('list_objects_v2')
                for page in paginator.paginate(Bucket=spec['bucket'], Prefix=prefix):
                    for obj in page.get('Contents', ()):
                        key = obj['Key']
                        stem = key.rsplit('/', 1)[-1].split('.', 1)[0]
                        if len(stem) == 64 and re.fullmatch('[0-9a-f]{64}', stem) and stem in target_hexes:
                            matched.append(dict(key=key, size=int(obj['Size']), etag=str(obj['ETag'])))
                return matched

            with ThreadPoolExecutor(max_workers=32) as pool:
                for fut in [pool.submit(list_one, prefix) for prefix in prefixes]:
                    listing_rows.extend(fut.result())
            listing_rows.sort(key=lambda r: r['key'])
        listing_path = work / 'body-listing.parquet'
        pq.write_table(pa.Table.from_pylist(listing_rows, schema=daily.LISTING_SCHEMA), listing_path)

        batches_count = 0
        if hex_shas:
            result = daily.produce_html_metadata(
                engine=engine, raw_store=raw_store, producer_records=ledger,
                catalog_root=spec['catalog_root'], work=work / 'produce', decided_at=decided_at,
                tables_spec=tables_spec, expected_heads=heads,
                scope=dict(path=str(scope_path), **file_pin(scope_path)),
                unreadable_snapshot=unreadable_snapshot,
                batch_size=max(spec['batch_size'], 10000), parser_workers=4, max_get_workers=64,
                body_listing=dict(path=str(listing_path), **file_pin(listing_path)),
                parser=parser,
            )
            if result.get('status') != 'completed':
                raise ValueError(f'{parser} R2 qualification did not complete: ' + str(result.get('status')))
            final_pins = result['pins']
            batches_count = len(result['readings']['batches'])
        else:
            final_pins = heads

        post_plan = readings.plan(
            captures=final_pins['captures'], existing=final_pins['readings'],
            unreadable_files=unreadable_snapshot.files(), body_inventory=None, captured_copies=True,
            raw_ranges=False, local_root=work / 'post-unopened', engine=engine, work=work / 'post-plan',
            decided_at=decided_at, parser=parser,
        )
        if post_plan['work_items'] != 0:
            raise ValueError(f"{parser} qualification left {post_plan['work_items']} pending items")

        proof_model = dict(
            captures=dict(kind='native_table', **final_pins['captures']),
            readings=dict(kind='native_table', **final_pins['readings']),
            parser_versions=archive_model_profile.current_parser_versions((parser,)),
            catalog_version=filenames.current_version(),
        )
        records = producer_proof.find_records(proof_model, ledger, anchors)
        gate5_report = producer_proof.require_producers(
            proof_model, engine=engine, work=work / 'gate5-proof', records=records, ledger=ledger,
        )

    flag_key = {
        'gpo_mods': 'qualify_gpo_mods',
        'wikidata_reconcile': 'qualify_wikidata_reconcile',
    }.get(parser, 'qualify_html_metadata')
    report = dict(
        status='executed',
        executed=True,
        **{flag_key: True},
        parser=parser,
        initial_heads=heads,
        initial_work_items=initial_plan['work_items'],
        listing_objects=len(listing_rows),
        batches_count=batches_count,
        final_pins=final_pins,
        post_work_items=post_plan['work_items'],
        gate5_report=gate5_report,
        engine_runtime=ran,
    )
    if ingest_report is not None:
        report['ingest_receipts'] = ingest_report
    (work / 'backfill-report.json').write_text(_dumps(report) + '\n', encoding='utf-8')
    return report


def execute(spec,*,runtime_factory=None,storage_factory=None,producer=None):
    """Run bounded lake backfill batches against the configured remote runtime and raw store."""
    require_no_derived(spec)
    if spec.get('status')=='blocked':return dict(spec)
    if 'record_only' in spec:
        from viewer_publication.archive_record_backfill import execute_record_only
        return execute_record_only(spec,runtime_factory=runtime_factory)
    if 'selective' in spec:
        from viewer_publication.archive_selective import execute_selective
        return execute_selective(spec,runtime_factory=runtime_factory)
    if spec.get('qualify_html_metadata'):
        return _execute_qualify_html_metadata(spec, runtime_factory=runtime_factory, storage_factory=storage_factory)
    if spec.get('qualify_gpo_mods'):
        return _execute_qualify_html_metadata(spec, runtime_factory=runtime_factory, storage_factory=storage_factory, parser='gpo_mods')
    if spec.get('qualify_wikidata_reconcile'):
        return _execute_qualify_html_metadata(spec, runtime_factory=runtime_factory, storage_factory=storage_factory, parser='wikidata_reconcile')
    work=Path(spec['work'])
    if work.exists() or work.is_symlink():
        raise ValueError('Backfill work directory must be fresh')
    import sys
    from tempfile import TemporaryDirectory
    from congress_api.lake import tables as lake_tables
    from congress_api.lake.daily import produce_daily, verify_target_schemas
    from congress_api.retention.body_store import BodyStore,R2Adapter
    from congress_api.retention.provenance_inventory import provenance_inventory
    from congress_api.retention.r2 import configure_read_retries
    from congress_shared.storage import connect_r2
    from docspec_client.client import NativeDatasets,choose_runtime,runtime_record
    engine_config,choice=choose_runtime(spec.get('engine_config'),job_fallback=True)
    if not isinstance(engine_config,str) or not engine_config.strip():
        raise ValueError('Backfill execution requires an explicit engine_config or DOCSPEC_RUNTIME_CONFIG')
    runtime_factory=runtime_factory or NativeDatasets.from_config
    from viewer_publication.client import idle_evicting
    storage_factory=idle_evicting(storage_factory or connect_r2)
    check_targets=producer is None
    producer=producer or produce_daily
    decided_at=spec.get('decided_at') or datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with runtime_factory(engine_config) as engine:
        ran=runtime_record(engine_config,choice,log=sys.stderr)
        engine.verify_runtime()
        verified_heads=None
        if check_targets:
            with TemporaryDirectory(prefix='backfill-preflight-') as temp:
                verified_heads=lake_tables.resolve_tables(
                    engine=engine, work=Path(temp)/'heads',
                    catalog_root=spec['catalog_root'], tables=spec['tables'],
                )
                verify_target_schemas(verified_heads, engine=engine, work=Path(temp)/'schemas')
        # Body GETs retry transient R2 server errors and throttling; writes keep one attempt.
        client=configure_read_retries(storage_factory(bucket=spec['bucket'],retries={'total_max_attempts':1}))
        raw_store=BodyStore(R2Adapter(client,spec['bucket']))
        snapshot=provenance_inventory(raw_store,work=work/'provenance')
        decision_kinds=('recoveries','reviews','unreadable')
        records=snapshot.qualify(row['key'] for row in snapshot.metadata()
            if provenance_record_kind(row['key']) in decision_kinds)
        provenance={kind:[row for row in records if provenance_record_kind(row['key'])==kind]
            for kind in decision_kinds}
        daily_spec=dict(
            work=str(work/'producer'),
            decided_at=decided_at,
            catalog_root=spec['catalog_root'],
            tables=spec['tables'],
            receipt_inventory=spec.get('receipt_inventory',[]),
            max_work_items=spec.get('max_work_items',spec['batch_size']*spec['max_batches']),
            provenance=provenance,
            # A pinned inventory only if the spec names one; otherwise bodies come from raw_store.
            **{k:spec[k] for k in ('body_inventory','local_root') if spec.get(k) is not None},
        )
        records=None
        if 'producers' in spec:
            from congress_api.lake.producer_records import ProducerRecords
            from viewer_publication.archive_publish_job import _verify_metadata
            anchors={}
            for name,pin in spec['producers'].items():
                identity=_verify_metadata(pin);anchors[name]=Path(pin['path']).read_bytes();identity.require(pin['path'])
            records=ProducerRecords(anchors,client=client,bucket=spec['bucket'])
        extra=dict(verified_heads=verified_heads) if verified_heads is not None and producer is produce_daily else {}
        production=producer(daily_spec,engine=engine,raw_store=raw_store,producer_records=records,**extra)
    work.mkdir(parents=True,exist_ok=True)
    report=dict(
        status='executed',
        executed=True,
        bucket=spec['bucket'],
        catalog_root=spec['catalog_root'],
        work=spec['work'],
        engine_config=engine_config,
        engine_runtime=ran,
        production=production,
    )
    (work/'backfill-report.json').write_text(_dumps(report)+'\n',encoding='utf-8')
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec',type=Path,required=True)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--plan',action='store_true')
    mode.add_argument('--execute',action='store_true')
    args=parser.parse_args(argv)
    try:
        spec=load_spec(args.spec)
        if spec.get('status')=='blocked':
            print(_dumps(spec))
            return 2
        result=execute(spec) if args.execute else plan(spec)
    except (ValueError,OSError) as error:
        parser.error(str(error))
    print(_dumps(result))
    return 0


if __name__=='__main__':
    raise SystemExit(main())

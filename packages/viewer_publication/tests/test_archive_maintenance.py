"""Verify raw custody and protect kept releases during maintenance."""
import base64
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import NAMESPACE_URL,uuid5

import pytest

from viewer_publication.archive_publish import POINTER,input_digest
from viewer_publication.receipt_pins import PREFIX,write_input_receipts

NOW=datetime(2026,10,28,12,tzinfo=timezone.utc)
LIVE='a'*64;PREVIOUS='b'*64;PINNED='c'*64;OLD='d'*64;RECENT='e'*64;BOUNDARY='f'*64


class Store:
    def __init__(self):
        self.objects={};self.times={};self.deleted=[];self.reads={};self.list_calls=0;self.pointer_calls=0
        self.live=dict(release_id=LIVE,previous_release_id=PREVIOUS);self.etag='pinned';self.change_pointer=False
    def create(self,key,body,**metadata):
        self.objects[key]=body;self.times[key]=NOW-timedelta(days=3)
    def get(self,key):
        self.reads[key]=self.reads.get(key,0)+1
        return self.objects[key]
    def pointer(self):
        self.pointer_calls+=1
        if self.change_pointer and self.pointer_calls>1:return dict(release_id=PINNED,previous_release_id=LIVE),'changed'
        return deepcopy(self.live),self.etag
    def inventory(self):
        self.list_calls+=1
        return [dict(Key=key,LastModified=self.times[key]) for key in sorted(self.objects)]
    def delete(self,key):self.deleted.append(key)


def add_input(store,release,identity,runtime_pins=None):
    keys=['receipts/documents/'+identity+'.jsonl.gz']
    from viewer_publication.archive_model_profile import profile_record
    snapshots={name:dict(kind='native_table',name=name,
        metadata_location='s3://fixture-lake/'+identity+'/'+name+'/metadata/00001.json',
        table_uuid=str(uuid5(NAMESPACE_URL,identity+'/'+name)),snapshot=1,schema_id=0)
        for name in ['captures','readings','filename_readings']}
    profile=profile_record(parser_versions={name:'fixture-'+identity for name in ['sniff','html','xml','json']},
        catalog_version='fixture-catalog',engine_revision='a'*40,runtime_pins=runtime_pins or {'platform':'fixture'},
        lake_versions={name:{'schema_sha256':'b'*64} for name in snapshots},
        writer_settings={'whole':{'compression':'zstd'}},snapshots=snapshots,file_hashes={'fixture.sql':'c'*64})['profile']
    record=dict(profile=profile,provenance=[],entity_digests={},snapshots=snapshots)
    record['input_digest']=input_digest(receipt_keys=keys,**{k:record[k] for k in ['profile','provenance','entity_digests']})
    return write_input_receipts(store,release,record['input_digest'],record,keys)


JOBS=Path(__file__).resolve().parents[3]/'model/jobs'


def committed_maintenance():
    """The committed spec, its references to other job files made absolute so a copy can live elsewhere."""
    spec=json.loads((JOBS/'maintenance.json').read_text())
    captures=dict(spec['raw_verification']['captures'],model_spec=str(JOBS/spec['raw_verification']['captures']['model_spec']))
    extra=dict(producer_chains=dict(publish_spec=str(JOBS/spec['producer_chains']['publish_spec']))) if 'producer_chains' in spec else {}
    return dict(spec,tables=str(JOBS/spec['tables']),raw_verification=dict(spec['raw_verification'],captures=captures),**extra)


def fixture():
    store=Store();records=[add_input(store,LIVE,'one'),add_input(store,LIVE,'two'),
                           add_input(store,PREVIOUS,'previous'),add_input(store,PINNED,'external')]
    for release,age in [(OLD,timedelta(days=2)),(RECENT,timedelta(days=3)),(BOUNDARY,timedelta(days=1))]:
        store.create(PREFIX+release+'/manifest.json',b'{}');store.times[PREFIX+release+'/manifest.json']=NOW-age
    store.create(PREFIX+OLD+'/list.parquet',b'old')
    # Retention takes the newest object in each release, preserving failed candidates.
    store.create(PREFIX+RECENT+'/candidate.parquet',b'new');store.times[PREFIX+RECENT+'/candidate.parquet']=NOW-timedelta(hours=1)
    return store,records


def test_plan_collects_every_kept_identity_and_uses_newest_object_age():
    from viewer_publication.archive_maintenance import maintain_releases
    store,records=fixture()
    result=maintain_releases(store,now=NOW,external_pins=(value for value in [PINNED]))
    assert result['status']=='planned' and store.deleted==[]
    assert sorted(record['input_digest'] for record in result['kept_inputs'])==sorted(record['input_digest'] for record in records)
    assert result['kept_releases']==[LIVE,PREVIOUS,PINNED]
    assert result['delete_keys']==[PREFIX+OLD+'/list.parquet',PREFIX+OLD+'/manifest.json']
    assert store.list_calls==1 and store.pointer_calls==1
    assert all(count==1 for count in store.reads.values())


def test_execute_rereads_pointer_before_only_old_derived_deletes():
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture()
    result=maintain_releases(store,now=NOW,external_pins=[PINNED],execute=True)
    assert result['status']=='executed' and store.deleted==result['delete_keys']
    assert store.pointer_calls==2
    assert all(key.startswith(PREFIX+OLD+'/') for key in store.deleted)


def test_execute_refuses_release_writes_if_external_pins_change_after_listing():
    from viewer_publication.archive_maintenance import maintain_releases
    from viewer_publication.archive_publish import SPICY_PINS

    store,_=fixture()
    pins=[PINNED]
    original_inventory=store.inventory
    def inventory():
        rows=original_inventory()
        pins.append(OLD)
        return rows
    def pin_source():
        return dict(version=1,updated_at=NOW.isoformat(),releases=pins)
    store.inventory=inventory
    with pytest.raises(ValueError,match='External release pins changed'):
        maintain_releases(store,now=NOW,external_pins_source=pin_source,execute=True)
    assert store.pointer_calls==2 and store.deleted==[]
    assert SPICY_PINS not in store.objects


@pytest.mark.parametrize('change',[None,{'base_release_id':'invalid'}, {'registry_sha256':None},
    {'schema_sha256':'g'*64}, {'relationships_version':2}, {'relationships_version':True}])
def test_metadata_only_release_preserves_valid_retention_inputs(change):
    from viewer_publication.archive_maintenance import maintain_releases
    from viewer_publication.receipt_pins import read_receipt_list
    store,records=fixture()
    record=deepcopy(records[0])
    original_profile=deepcopy(record['profile'])
    keys=read_receipt_list(record['receipt_keys_sha256'],store.get(
        PREFIX+LIVE+'/inputs/receipts/'+record['receipt_keys_sha256']+'.json.gz'))
    update=dict(base_release_id=PREVIOUS,registry_sha256='1'*64,schema_sha256='2'*64,relationships_version=1)
    if change:update.update(change)
    record['profile']['relationship_metadata_update']=update
    record['input_digest']=input_digest(receipt_keys=keys,**{k:record[k] for k in ['profile','provenance','entity_digests']})
    assert record['input_digest']!=records[0]['input_digest']
    write_input_receipts(store,LIVE,record['input_digest'],record,keys)
    if change:
        with pytest.raises(ValueError):maintain_releases(store,now=NOW,execute=True)
        assert store.deleted==[]
    else:
        result=maintain_releases(store,now=NOW)
        kept=next(item for item in result['kept_inputs'] if item['input_digest']==record['input_digest'])
        assert kept['profile'].pop('relationship_metadata_update')==update
        assert kept['profile']==original_profile
        assert store.deleted==[]


@pytest.mark.parametrize('failure',['identity','receipts','missing','pointer','escape'])
def test_invalid_kept_evidence_or_pointer_race_prevents_every_delete(failure):
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture()
    record_key=next(key for key in store.objects if key.startswith(PREFIX+LIVE+'/inputs/') and key.endswith('.json'))
    if failure=='identity':
        row=json.loads(store.objects[record_key]);row['profile']={'changed':True};store.objects[record_key]=json.dumps(row).encode()
    elif failure=='receipts':
        key=next(key for key in store.objects if key.startswith(PREFIX+LIVE+'/inputs/receipts/'));store.objects[key]=b'bad gzip'
    elif failure=='missing':
        for key in list(store.objects):
            if key.startswith(PREFIX+PREVIOUS+'/'):del store.objects[key]
    elif failure=='pointer':store.change_pointer=True
    else:store.objects['bodies/sha256/raw']=b'raw';store.times['bodies/sha256/raw']=NOW-timedelta(days=3)
    with pytest.raises(ValueError):maintain_releases(store,now=NOW,external_pins=[PINNED],execute=True)
    assert store.deleted==[]


def test_invalid_pin_or_naive_time_refuses_without_inventory():
    from viewer_publication.archive_maintenance import maintain_releases
    for now,pins in [(NOW,['../raw']),(datetime(2026,10,28),[])]:
        store,_=fixture()
        with pytest.raises(ValueError):maintain_releases(store,now=now,external_pins=pins,execute=True)
        assert store.list_calls==0 and store.deleted==[]


def test_sdk_adapter_lists_only_release_inventory_and_guards_delete_keys():
    from types import SimpleNamespace
    from viewer_publication.archive_maintenance import ArchiveMaintenanceStore
    class SDK:
        meta=SimpleNamespace(config=SimpleNamespace(retries={'total_max_attempts':1}))
        def __init__(self):self.calls=[]
        def get_object(self,**request):raise AssertionError('Unexpected SDK GET')
        def put_object(self,**request):raise AssertionError('Maintenance must not PUT')
        def list_objects_v2(self,**request):
            self.calls.append(('list',request))
            return dict(Contents=[dict(Key=PREFIX+OLD+'/list.parquet',LastModified=NOW)],IsTruncated=False)
        def delete_object(self,**request):self.calls.append(('delete',request));return {}
    client=SDK();store=ArchiveMaintenanceStore(client=client,bucket='archive-fixture')
    assert list(store.inventory())==[dict(Key=PREFIX+OLD+'/list.parquet',LastModified=NOW)]
    assert client.calls==[('list',dict(Bucket='archive-fixture',Prefix=PREFIX))]
    for bad in ['bodies/sha256/raw',PREFIX,PREFIX+OLD+'/',PREFIX+OLD+'/../raw',PREFIX+OLD+'/%2e%2e/raw']:
        with pytest.raises(ValueError):store.delete(bad)
    assert len(client.calls)==1
    store.delete(PREFIX+OLD+'/list.parquet')
    assert client.calls[-1]==('delete',dict(Bucket='archive-fixture',Key=PREFIX+OLD+'/list.parquet'))
    client.meta=SimpleNamespace(config=SimpleNamespace(retries={'total_max_attempts':2}))
    with pytest.raises(ValueError):ArchiveMaintenanceStore(client=client,bucket='archive-fixture')


def test_legacy_release_objects_are_preserved_without_reading_or_deleting():
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture();legacy=PREFIX+'filename-viewer-v4-old/list.parquet'
    store.create(legacy,b'legacy');store.times[legacy]=NOW-timedelta(days=100)
    result=maintain_releases(store,now=NOW,external_pins=[PINNED],execute=True)
    assert legacy not in store.deleted and legacy not in store.reads
    assert result['ignored_legacy_objects']==1
    assert all(key.startswith(PREFIX+OLD+'/') for key in store.deleted)


def test_kept_records_with_engine_limits_in_their_profile_still_validate():
    # Records before C3 pinned limits in runtime_pins (34 GiB, 2 threads on a Mac).
    # They keep their own profile and still validate to their own digest; the new
    # record shape carries limits as `engine_limits`, outside input_digest.
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture()
    legacy=add_input(store,LIVE,'legacy',runtime_pins=dict(platform='darwin-arm64',build_features=['remote'],
        binary_sha256='8'*64,limits=dict(compute_threads=2,memory_bytes=36507222016,scratch_bytes=6<<30,
        batch_rows=8192,max_batch_bytes=64<<20,max_metadata_bytes=32<<20)))
    result=maintain_releases(store,now=NOW,external_pins=[PINNED])
    assert legacy['input_digest'] in {record['input_digest'] for record in result['kept_inputs']}


def test_legacy_live_pointer_refuses_before_inventory_or_deletion():
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture();store.live=dict(release_id='filename-viewer-v4-old',previous_release_id=None)
    with pytest.raises(ValueError):maintain_releases(store,now=NOW,execute=True)
    assert store.list_calls==0 and store.deleted==[]


@pytest.mark.parametrize('failure',['missing_snapshots','empty_snapshots','incomplete_tables','unknown_tables',
    'native_uuid','native_schema','native_snapshot','native_metadata','wrong_name','parquet_digest',
    'missing_profile','profile_field','profile_file_hashes','profile_null_file_hashes'])
def test_unusable_kept_model_pins_refuse_before_deletes_or_purge_evidence(failure):
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture()
    key=next(key for key in store.objects if key.startswith(PREFIX+LIVE+'/inputs/') and key.endswith('.json'))
    record=json.loads(store.objects[key])
    if failure=='missing_snapshots':del record['snapshots']
    elif failure=='empty_snapshots':record['snapshots']={}
    elif failure=='incomplete_tables':del record['snapshots']['filename_readings']
    elif failure=='unknown_tables':record['snapshots']['unrecognized']=record['snapshots']['captures']
    elif failure=='native_uuid':record['snapshots']['captures']['table_uuid']='invalid'
    elif failure=='native_schema':del record['snapshots']['readings']['schema_id']
    elif failure=='native_snapshot':record['snapshots']['captures']['snapshot']='latest'
    elif failure=='native_metadata':record['snapshots']['captures']['metadata_location']=''
    elif failure=='wrong_name':record['snapshots']['readings']['name']='captures'
    elif failure=='parquet_digest':record['snapshots']['captures']=dict(kind='parquet',path='/not-opened/table.parquet',sha256='bad',size=1)
    elif failure=='missing_profile':del record['profile']
    elif failure=='profile_field':del record['profile']['runtime_pins']
    elif failure=='profile_file_hashes':record['profile']['file_hashes']={}
    else:record['profile']['file_hashes']=None
    if 'profile' in record:
        # Profiles are semantic: keep the mutated record's digest self-consistent,
        # so shape checks rather than a stale digest must protect the purge seam.
        from viewer_publication.receipt_pins import read_receipt_list
        keys=read_receipt_list(record['receipt_keys_sha256'],store.objects[
            PREFIX+LIVE+'/inputs/receipts/'+record['receipt_keys_sha256']+'.json.gz'])
        record['input_digest']=input_digest(receipt_keys=keys,**{k:record[k] for k in ['profile','provenance','entity_digests']})
        key=PREFIX+LIVE+'/inputs/'+record['input_digest']+'.json'
    store.create(key,json.dumps(record).encode())
    for execute in [False,True]:
        with pytest.raises(ValueError):maintain_releases(store,now=NOW,external_pins=[PINNED],execute=execute)
        assert store.deleted==[]


def test_every_historical_kept_native_selector_protects_its_generation(tmp_path):
    from congress_api.lake.maintenance import PIN_FIELDS,purge_generation
    from viewer_publication.archive_maintenance import maintain_releases
    store,records=fixture();result=maintain_releases(store,now=NOW,external_pins=[PINNED])
    for record in records:
        for selector in record['snapshots'].values():
            selected={key:selector[key] for key in PIN_FIELDS}
            with pytest.raises(ValueError,match='kept release pins'):
                purge_generation(selected,table='fixture_generation',kept_inputs=result['kept_inputs'],
                    engine=object(),work=tmp_path/'not-created',catalog_root='/not-opened')
    assert not (tmp_path/'not-created').exists() and store.deleted==[]


def test_valid_kept_parquet_selectors_require_no_local_payload_reads():
    from viewer_publication.archive_maintenance import maintain_releases
    store,_=fixture()
    for key in list(store.objects):
        if '/inputs/' in key and key.endswith('.json'):
            record=json.loads(store.objects[key]);record['snapshots']={name:dict(kind='parquet',
                path='/not-opened/'+name+'.parquet',sha256='a'*64,size=17)
                for name in ['captures','readings','filename_readings']}
            store.objects[key]=json.dumps(record).encode()
    result=maintain_releases(store,now=NOW,external_pins=[PINNED])
    assert len(result['kept_inputs'])==4 and store.deleted==[]


@pytest.mark.parametrize('historical',[True,False])
def test_kept_entity_parquet_profile_uses_its_original_parser_fields(historical):
    from viewer_publication import archive_maintenance
    from viewer_publication.receipt_pins import read_receipt_list

    store,records=fixture()
    record=deepcopy(records[3])
    old_digest=record['input_digest']
    for name in ('meeting_records','appearance_records'):
        record['snapshots'][name]=dict(kind='parquet',path='/not-opened/'+name+'.parquet',sha256='a'*64,size=17)
        record['profile']['lake_versions'][name]=dict(schema_sha256='b'*64)
    record['profile']['file_hashes'][archive_maintenance.PROFILE_SOURCE]=(
        archive_maintenance.LEGACY_PROFILE_SHA if historical else 'a'*64)
    prefix=PREFIX+PINNED+'/inputs/'
    keys=read_receipt_list(record['receipt_keys_sha256'],store.get(
        prefix+'receipts/'+record['receipt_keys_sha256']+'.json.gz'))
    record['input_digest']=input_digest(receipt_keys=keys,**{k:record[k] for k in ('profile','provenance','entity_digests')})
    del store.objects[prefix+old_digest+'.json']
    write_input_receipts(store,PINNED,record['input_digest'],record,keys)
    if historical:
        result=archive_maintenance.maintain_releases(store,now=NOW,external_pins=[PINNED])
        assert result['kept_releases']==[LIVE,PREVIOUS,PINNED]
    else:
        with pytest.raises(ValueError,match='requires pinned meeting_records'):
            archive_maintenance.maintain_releases(store,now=NOW,external_pins=[PINNED])
    assert store.deleted==[]


def test_maintenance_and_backfill_cli_plan_and_execute_specs(tmp_path,capsys,monkeypatch):
    from pathlib import Path
    from congress_api.lake.daily import ALL_TABLE_NAMES
    from congress_shared import storage
    from viewer_publication import archive_backfill_job,archive_maintenance
    from urllib import request
    root=Path(__file__).resolve().parents[3]
    store,_=fixture()
    client=RecordingS3(store)
    def fetch_pins(req,*,timeout):
        assert req.full_url=='https://data.spicygov.ai/pins/archive-releases.json'
        assert req.get_header('User-agent')=='CongressionalArchiveMaintenance/1.0'
        return io.BytesIO(json.dumps(dict(version=1,updated_at=NOW.isoformat(),releases=[PINNED])).encode())
    monkeypatch.setattr(storage,'connect_r2',lambda **_:client)
    monkeypatch.setattr(request,'urlopen',fetch_pins)
    assert archive_maintenance.main(['--spec',str(root/'model/jobs/maintenance.json'),'--plan'])==0
    maint_plan=json.loads(capsys.readouterr().out)
    assert maint_plan['status']=='planned' and maint_plan['executed'] is False
    assert maint_plan['tables']==json.loads((root/'model/jobs/publish-daily.json').read_text())['tables']
    assert maint_plan['raw_verification']['captures']==json.loads(
        (root/'model/jobs/publish-model.json').read_text())['captures']
    assert maint_plan['raw_verification']['body_workers']==8
    releases=maint_plan['releases']
    assert releases['kept_releases']==[LIVE,PREVIOUS,PINNED]
    assert set(releases['delete_keys'])>={PREFIX+OLD+'/list.parquet',PREFIX+OLD+'/manifest.json'}
    assert releases['delete_bytes']==sum(len(store.objects[key]) for key in releases['delete_keys'])
    assert client.calls.count('list_objects_v2')==1
    assert set(client.calls)=={'get_object','list_objects_v2'}

    assert archive_backfill_job.main(['--spec',str(root/'model/jobs/backfill.json'),'--plan'])==0
    backfill_plan=json.loads(capsys.readouterr().out)
    assert backfill_plan['status']=='planned' and backfill_plan['executed'] is False
    # Canonical backfill includes the qualified committee and playlist readings;
    # expensive recording-byte acquisition remains a separate opt-in scope.
    assert set(backfill_plan['tables'])==set(ALL_TABLE_NAMES)|{'committee_records','playlist_records'}
    assert 'video_records' not in backfill_plan['tables']
    committed=archive_backfill_job.load_spec(root/'model/jobs/backfill.json')
    publisher_raw=json.loads((root/'model/jobs/publish.json').read_text())['producers']
    from congress_api.retention.provenance import file_pin
    assert {name:(Path(pin['path']).name,pin['sha256']) for name,pin in committed['producers'].items()}=={
        name:(Path(pin['path']).name,file_pin(root/'model/jobs'/pin['path'])['sha256']) for name,pin in publisher_raw.items()}


def test_maintenance_names_exactly_the_tables_the_shipped_daily_writes():
    # 2026-11-11 (ct-yndj): ea2cf179 moved the daily, backfill, model and producer anchors to the
    # *_mvp_20261105 tables and left maintenance.json naming two superseded generations and
    # missing committee, playlist and video records. The daily owns the list.
    # Cannot see: whether a table exists in the live catalog (none is opened here).
    from viewer_publication.archive_maintenance import load_spec
    publish=json.loads((JOBS/'publish.json').read_text())
    daily=json.loads((JOBS/publish['daily']['path']).read_text())['tables']
    model=json.loads((JOBS/publish['model_spec']['path']).read_text())
    backfill=json.loads((JOBS/'backfill.json').read_text())['tables']
    tables=load_spec(JOBS/'maintenance.json')['tables']
    assert tables==daily
    assert backfill=={name:daily.get(name) for name in backfill}
    for name,table in tables.items():
        # The shipped release was built from this physical table, so it existed then.
        assert '/'+'/'.join([*table['namespace'],table['name']])+'/metadata/' in model[name]['metadata_location'],name


@pytest.mark.parametrize('entry',[dict(rebuild=dict(readings={})),dict(purge=[dict(table='readings',pin={})])])
def test_lake_rebuild_and_purge_need_an_explicit_table_map(tmp_path,entry):
    # The daily reference follows the live tables: a rebuild would aim at a live table and a
    # purge target would move whenever the daily moves. Both name their targets explicitly.
    from viewer_publication.archive_maintenance import load_spec
    lake={**dict(observations={},rebuild={},purge=[]),**entry}
    path=tmp_path/'maintenance.json'
    path.write_text(json.dumps(dict(committed_maintenance(),lake_maintenance=lake)))
    with pytest.raises(ValueError,match='explicit tables map'):load_spec(path)
    daily=json.loads((JOBS/'publish-daily.json').read_text())['tables']
    path.write_text(json.dumps(dict(committed_maintenance(),tables=daily,lake_maintenance=lake)))
    assert load_spec(path)['lake_maintenance']==lake


def test_maintenance_tables_must_name_a_spec_that_lists_tables(tmp_path):
    from viewer_publication.archive_maintenance import load_spec
    (tmp_path/'daily.json').write_text(json.dumps(dict(version=1)))
    path=tmp_path/'maintenance.json'
    path.write_text(json.dumps(dict(json.loads((JOBS/'maintenance.json').read_text()),tables='daily.json')))
    with pytest.raises(ValueError,match='lists its tables'):load_spec(path)


def test_a_daily_backfill_of_the_r2_lake_refuses_without_producer_anchors(tmp_path):
    from viewer_publication import archive_backfill_job
    root=Path(__file__).resolve().parents[3]
    value=json.loads((root/'model/jobs/backfill.json').read_text())
    del value['producers']
    spec=tmp_path/'backfill.json';spec.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='producer anchors'):archive_backfill_job.load_spec(spec)
    spec.write_text(json.dumps(dict(value,catalog_root=str(tmp_path/'catalog'))))
    assert 'producers' not in archive_backfill_job.load_spec(spec)


@pytest.mark.parametrize('entry',['load','plan','execute','selective','daily'])
@pytest.mark.parametrize('with_scope',[False,True])
def test_backfill_derived_opt_in_refuses_at_entry_before_effects(tmp_path,entry,with_scope):
    from congress_api.lake.compatible_versions import current_pins
    from viewer_publication import archive_backfill_job,archive_selective
    value=dict(derived_parsers=['html_metadata'],work=str(tmp_path/'must-not-exist'))
    if with_scope:
        value['derived_scopes']={'html_metadata':dict(captures=dict(metadata_location='/qualified.metadata.json',
            table_uuid='a'*32,snapshot=7,schema_id=0),versions=current_pins(),max_stored_bytes=1024)}
    def forbidden(*args,**kwargs):raise AssertionError('Runtime/storage/producer opened before derived mode refusal')
    with pytest.raises(ValueError,match='Backfill derived passes are unsupported'):
        if entry=='load':
            path=tmp_path/'unsupported.json';path.write_text(json.dumps(value))
            archive_backfill_job.load_spec(path)
        elif entry=='plan':archive_backfill_job.plan(value)
        elif entry=='execute':archive_backfill_job.execute(value,runtime_factory=forbidden,storage_factory=forbidden,producer=forbidden)
        elif entry=='selective':archive_selective.execute_selective(value,runtime_factory=forbidden)
        else:archive_selective._daily(SimpleNamespace(spec=value,state={},raw_store=forbidden))
    assert not (tmp_path/'must-not-exist').exists()


def test_maintenance_execute_verifies_runtime_before_storage_access_and_backfill_reads_through_raw_store(tmp_path):
    from pathlib import Path
    from viewer_publication import archive_backfill_job,archive_maintenance
    from congress_api.lake.daily import ALL_TABLE_NAMES
    events=[]
    class FailingRuntime:
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def verify_runtime(self):
            events.append('verify_runtime')
            raise ValueError('Runtime qualification failed')
    def never_storage(**_):
        events.append('storage')
        raise AssertionError('Storage must not be opened before engine verification')
    from archive_job_fixture import constructed_runtime
    stub_runtime=str(constructed_runtime(tmp_path/'stub-engine'))
    maint_spec=dict(
        version=1,
        bucket='archive-fixture',
        catalog_root=None,
        work=str(tmp_path/'maint-work'),
        external_pins=[],
        tables={name:dict(namespace=['archive'],name=name) for name in ALL_TABLE_NAMES},
        thresholds=dict(file_count=256,manifest_count=64,scan_planning_seconds=30.0),
        engine_config=stub_runtime,
        lake_maintenance=dict(observations={}),
    )
    with pytest.raises(ValueError,match='Runtime qualification failed'):
        archive_maintenance.execute(maint_spec,runtime_factory=lambda _:FailingRuntime(),storage_factory=never_storage,now=NOW)
    assert events==['verify_runtime']

    # The backfill's daily spec names no body inventory: readings reads bodies through raw_store
    # (an empty inventory made every new body a pending read).
    class OkRuntime:
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def verify_runtime(self):return dict(verified=True)
    from types import SimpleNamespace
    hooks=[]
    class BackfillR2:
        meta=SimpleNamespace(config=SimpleNamespace(retries={'total_max_attempts':1}),
            events=SimpleNamespace(register_first=lambda *a,**k:hooks.append(k.get('unique_id'))))
        def get_paginator(self,op):
            assert op=='list_objects_v2'
            history=dict(Key='provenance/verification/baseline.jsonl',Size=400<<20,ETag='"'+'a'*32+'"')
            return SimpleNamespace(paginate=lambda **_: [dict(Contents=[history],IsTruncated=False)])
    observed_daily={}
    anchor=tmp_path/'appearance_records.json';anchor.write_bytes(b'{"selector":{}}\n')
    def fake_producer(daily_spec,*,engine,raw_store,producer_records):
        observed_daily.update(daily_spec,producer_records=producer_records)
        assert 'body_inventory' not in daily_spec and 'local_root' not in daily_spec
        readings=dict(work_list=tmp_path/'work-list.parquet',batches=[dict(readings=tmp_path/'readings.parquet')])
        return dict(status='completed',pins={},producerreports=dict(readings=readings))
    backfill_spec=dict(
        version=1,
        bucket='archive-fixture',
        catalog_root=None,
        work=str(tmp_path/'backfill-work'),
        tables={name:dict(namespace=['archive'],name=name) for name in (*ALL_TABLE_NAMES,'committee_records','playlist_records')},
        batch_size=100,
        max_batches=2,
        engine_config=stub_runtime,
        producers=dict(appearance_records=dict(path=str(anchor),sha256=hashlib.sha256(anchor.read_bytes()).hexdigest(),
            size=anchor.stat().st_size)),
    )
    spec_path=tmp_path/'backfill.json';spec_path.write_text(json.dumps(backfill_spec))
    report=archive_backfill_job.execute(
        archive_backfill_job.load_spec(spec_path),
        runtime_factory=lambda _:OkRuntime(),
        storage_factory=lambda **_:BackfillR2(),
        producer=fake_producer,
    )
    assert report['status']=='executed' and report['production']['status']=='completed'
    assert hooks==['r2-http-429']
    assert observed_daily['max_work_items']==200
    assert {'committee_records','playlist_records'}<=observed_daily['tables'].keys()
    assert observed_daily['producer_records'].anchors==dict(appearance_records=anchor.read_bytes())
    written=json.loads((tmp_path/'backfill-work/backfill-report.json').read_text())
    assert written['production']['producerreports']['readings']==dict(
        work_list=str(tmp_path/'work-list.parquet'),batches=[dict(readings=str(tmp_path/'readings.parquet'))])
    with pytest.raises(TypeError,match='set'):archive_backfill_job._dumps(dict(production={1}))


WRITE_CALL=re.compile('put|delete|copy|write|upload|create|complete|abort|restore',re.IGNORECASE)


class RecordingS3:
    """An S3 SDK fake over a fixture release store that records every operation it is asked for."""
    def __init__(self,store):
        self.store,self.calls,self.retry_hooks=store,[],[]
        self.meta=SimpleNamespace(config=SimpleNamespace(retries={'total_max_attempts':1}),
            events=SimpleNamespace(register_first=lambda *a,**k:self.retry_hooks.append(k['unique_id'])))
    def __getattr__(self,name):
        if name.startswith('_'):raise AttributeError(name)
        def operation(*args,**request):
            self.calls.append(name)
            handler=getattr(type(self),'_'+name,None)
            return handler(self,**request) if handler else {}
        return operation
    def _get_object(self,*,Bucket,Key,**_):
        from botocore.exceptions import ClientError
        body=json.dumps(self.store.live).encode() if Key==POINTER else self.store.objects.get(Key)
        if body is None:
            raise ClientError({'Error':{'Code':'NoSuchKey'},'ResponseMetadata':{'HTTPStatusCode':404}},'GetObject')
        etag=hashlib.md5(body).hexdigest() if Key.startswith(('bodies/','receipts/','provenance/')) else self.store.etag
        return dict(Body=io.BytesIO(body),ContentLength=len(body),ETag='"'+etag+'"')
    def _list_objects_v2(self,*,Bucket,Prefix,**_):
        keys=sorted(key for key in self.store.objects if key.startswith(Prefix))
        return dict(Contents=[dict(Key=key,LastModified=self.store.times[key],Size=len(self.store.objects[key]),
                                  ETag='"'+hashlib.md5(self.store.objects[key]).hexdigest()+'"')
                              for key in keys],IsTruncated=False)
    def get_paginator(self,operation):
        assert operation=='list_objects_v2'
        return SimpleNamespace(paginate=lambda **request:[self.list_objects_v2(**request)])
    def _put_object(self,*,ContentMD5=None,**_):
        md5=base64.b64decode(ContentMD5).hex() if ContentMD5 else 'd'*32
        return dict(ETag='"'+md5+'"')


def _maintenance_run(tmp_path,monkeypatch,*,execute,pin_old_during_verification=False):
    """One maintenance run whose raw verification is valid and whose lake policy asks for a rebuild and a purge."""
    import congress_api.lake.maintenance as lake
    import congress_api.retention.raw_verifier as raw_verifier
    from congress_api.lake.daily import ALL_TABLE_NAMES
    from viewer_publication import archive_maintenance
    store,_=fixture();client=RecordingS3(store);lake_calls=[]
    if pin_old_during_verification:
        add_input(store,OLD,'pinned-during-verification')
    pin_path=tmp_path/'archive-releases.json'
    def write_pins(releases):
        pin_path.write_text(json.dumps(dict(version=1,updated_at=NOW.isoformat(),releases=releases)))
    write_pins([PINNED])
    def staged_verification(source,*,work,checked_at,body_workers,**_):
        assert body_workers==8
        # Plant a write in a phase intended to read only. The underlying fake
        # accepts writes, so the attempt must fail before it reaches that client.
        with pytest.raises(PermissionError,match='put_object'):
            source.client.put_object(Bucket=source.bucket,Key='provenance/verification/fault.jsonl',Body=b'{}')
        work=Path(work);work.mkdir(parents=True)
        records=work/'verification.jsonl'
        records.write_text(json.dumps(dict(key='bodies/sha256/aa/'+'a'*64+'.gz',sha256_verified=True))+'\n')
        report=dict(valid=True,listed=1,checked=1,accepted_records=1,
            records_sha256=hashlib.sha256(records.read_bytes()).hexdigest(),
            provenance_key='provenance/verification/20261028T120000Z-fixture.jsonl')
        (work/'report.json').write_text(json.dumps(report))
        if pin_old_during_verification:
            write_pins([PINNED,OLD])
        return report
    monkeypatch.setattr(raw_verifier,'verify',staged_verification)
    monkeypatch.setattr(lake,'rebuild_generation',lambda *a,**k:lake_calls.append('rebuild') or {})
    monkeypatch.setattr(lake,'purge_generation',lambda *a,**k:lake_calls.append('purge') or {})
    inputs=tmp_path/'inputs';inputs.mkdir()
    (inputs/'captures.parquet').write_bytes(b'not read: verification is staged')
    for name in ('receipt-inventory.json','verification-inventory.json'):(inputs/name).write_text('[]')
    class OkRuntime:
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def verify_runtime(self):return dict(verified=True)
    from archive_job_fixture import constructed_runtime
    spec=dict(version=1,bucket='archive-fixture',catalog_root=None,work=str(tmp_path/'work'),external_pins=[],
        external_pins_source=str(pin_path),
        tables={name:dict(namespace=['archive'],name=name) for name in ALL_TABLE_NAMES},
        thresholds=dict(file_count=256,manifest_count=64,scan_planning_seconds=30.0),
        engine_config=str(constructed_runtime(tmp_path/'stub-engine')),
        raw_verification=dict(captures=str(inputs/'captures.parquet'),
            receipt_inventory=str(inputs/'receipt-inventory.json'),
            verification_inventory=str(inputs/'verification-inventory.json'),apply_staged=True,body_workers=8),
        lake_maintenance=dict(observations=dict(captures=dict(file_count=999,manifest_count=0,scan_planning_seconds=0)),
            rebuild=dict(captures=dict(old_pin={},schema={},location='s3://fixture/new',keys=['k'],definition={})),
            purge=[dict(table='captures',pin={})]))
    path=tmp_path/'maintenance.json';path.write_text(json.dumps(spec))
    result=archive_maintenance.execute(path,runtime_factory=lambda _:OkRuntime(),
        storage_factory=lambda **_:client,now=NOW,execute=execute)
    return result,client,store,lake_calls


def test_a_dry_run_makes_no_storage_or_lake_writes(tmp_path,monkeypatch):
    result,client,store,lake_calls=_maintenance_run(tmp_path,monkeypatch,execute=False)
    assert [call for call in client.calls if WRITE_CALL.search(call)]==[]
    assert lake_calls==[] and store.deleted==[]
    assert result['executed'] is False and result['status']=='dry_run'
    assert result['releases']['delete_keys']==[PREFIX+OLD+'/list.parquet',PREFIX+OLD+'/manifest.json']
    assert result['raw_verification']['applied'] is None
    assert client.retry_hooks==['r2-http-429']


def test_an_executed_run_applies_verification_and_deletes_through_the_same_client(tmp_path,monkeypatch):
    result,client,_,lake_calls=_maintenance_run(tmp_path,monkeypatch,execute=True)
    writes=[call for call in client.calls if WRITE_CALL.search(call)]
    assert writes.count('put_object')==2 and writes.count('delete_object')==2
    assert lake_calls==['rebuild','purge'] and result['executed'] is True
    assert result['raw_verification']['applied']['provenance']=='provenance/verification/20261028T120000Z-fixture.jsonl'


def test_execute_keeps_release_pinned_during_raw_verification(tmp_path,monkeypatch):
    result,client,_,_=_maintenance_run(tmp_path,monkeypatch,execute=True,pin_old_during_verification=True)
    assert OLD in result['releases']['kept_releases']
    assert result['releases']['pointer']==dict(release_id=LIVE,previous_release_id=PREVIOUS)
    assert result['releases']['delete_keys']==[] and 'delete_object' not in client.calls


def test_cli_dry_run_stages_bucket_receipts_and_verification_for_native_checks(tmp_path,monkeypatch,capsys):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from congress_shared import storage
    from viewer_publication import archive_maintenance

    store,_=fixture()
    data=b'archive body'
    digest=hashlib.sha256(data).hexdigest()
    body_key=f'bodies/sha256/{digest[:2]}/{digest}'
    receipt_key='receipts/documents/2026-10-27/run.jsonl.gz'
    verification_key='provenance/verification/previous.jsonl'
    store.create(body_key,data)
    receipt=dict(captures=[dict(body_key=body_key,stored_bytes=len(data))])
    store.create(receipt_key,gzip.compress((json.dumps(receipt)+'\n').encode()))
    verification=dict(key=body_key,size=len(data),etag=hashlib.md5(data).hexdigest(),sha256_verified=True,
        stored_sha256=digest,checked_at=NOW.isoformat(),job='raw-verifier')
    store.create(verification_key,(json.dumps(verification)+'\n').encode())
    store.create('provenance/recovery/irrelevant.jsonl',b'invalid')
    client=RecordingS3(store)
    monkeypatch.setattr(storage,'connect_r2',lambda **_:client)

    captures=tmp_path/'captures.parquet'
    pq.write_table(pa.table({'body_key':pa.array([],type=pa.string())}),captures)
    spec=committed_maintenance()
    spec.pop('external_pins_source')
    spec.pop('producer_chains',None)
    work=tmp_path/'run'
    spec.update(work=str(work),engine_config=os.environ['DOCSPEC_JOB_CONFIG'],external_pins=[PINNED],
        raw_verification=dict(captures=str(captures),body_workers=8))
    spec_path=tmp_path/'maintenance.json'
    spec_path.write_text(json.dumps(spec))
    assert archive_maintenance.main(['--spec',str(spec_path),'--dry-run'])==0
    report=json.loads(capsys.readouterr().out)
    assert report['status']=='dry_run' and report['raw_verification']['verification']['valid']
    assert report['raw_verification']['verification']['listed']==1
    assert report['raw_verification']['applied'] is None
    assert set(client.calls)=={'get_object','list_objects_v2'}
    [baseline]=pq.read_table(work/'raw-verify/baseline.parquet').to_pylist()
    assert baseline['key']==body_key and baseline['has_capture'] and baseline['has_verification']
    inputs=work/'raw-verification-inputs'
    for name,key in [('receipt',receipt_key),('verification',verification_key)]:
        [row]=json.loads((inputs/(name+'-inventory.json')).read_text())
        assert row['key']==key and Path(row['path']).read_bytes()==store.objects[key]


def test_maintenance_can_stage_a_verifier_baseline_above_the_unreadable_file_limit(tmp_path):
    from congress_api.retention.provenance_inventory import MAX_OBJECT_BYTES
    from viewer_publication.archive_maintenance import ReadOnlyClient,_stage_raw_inventories

    store=Store()
    key='provenance/verification/baseline.jsonl'
    line=b'{"key":"bodies/sha256/aa/'+b'a'*64+b'","sha256_verified":false}\n'
    data=line*(MAX_OBJECT_BYTES//len(line)+1)
    store.create(key,data)
    client=RecordingS3(store)
    receipts,[baseline]=_stage_raw_inventories(ReadOnlyClient(client),'archive-fixture',tmp_path)
    assert receipts==[] and baseline['key']==key
    assert Path(baseline['path']).stat().st_size==len(data)
    assert set(client.calls)=={'get_object','list_objects_v2'}


@pytest.mark.parametrize('workers',[False,0,33,8.0,'8'])
def test_maintenance_spec_rejects_invalid_raw_body_worker_count(tmp_path,workers):
    from viewer_publication.archive_maintenance import load_spec

    spec=committed_maintenance()
    spec['raw_verification'].update(captures='captures.parquet',body_workers=workers)
    path=tmp_path/'maintenance.json'
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError,match='body_workers'):
        load_spec(path)


def test_backfill_plan_reports_target_schemas_and_record_counts_and_execute_refuses_before_storage(tmp_path, capsys):
    """ct-eav2: --plan reports target schema + record counts; --execute refuses missing target fields before storage."""
    import os
    import pyarrow.parquet as pq
    from congress_api.lake import appearance_records, tables
    from congress_api.lake.daily import ALL_TABLE_NAMES
    from docspec_client.client import NativeDatasets
    from viewer_publication import archive_backfill_job

    catalog = tmp_path / 'catalog'
    table_names = (*ALL_TABLE_NAMES, 'committee_records', 'playlist_records')
    refs = {name: dict(namespace=['archive'], name=name) for name in table_names}
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        for idx, name in enumerate(table_names):
            schema = tables.load_schema(name)
            if name == 'appearance_records':
                schema = dict(schema, fields=[
                    f for f in schema['fields'] if f['name'] not in ('committees', 'committee_members')
                ])
            tables.create_table(
                engine=engine, work=tmp_path / f'create-{name}', catalog_root=catalog,
                table=refs[name], schema=schema, location=tmp_path / 'lake' / name, create_namespace=(idx == 0),
            )
        current_cg = appearance_records.current_versions()['congress_gov']
        seed_rows = appearance_records.table([
            dict(record_sha='1' * 64, source='mods', parser_version='old-mods', status='completed', appearances=[]),
            dict(record_sha='2' * 64, source='mods', parser_version='old-mods', status='completed', appearances=[]),
            dict(record_sha='3' * 64, source='congress_gov', parser_version=current_cg, status='completed', appearances=[]),
        ]).drop_columns(['committees', 'committee_members'])
        seed_parquet = tmp_path / 'seed-appearances.parquet'
        pq.write_table(seed_rows, seed_parquet)
        tables.append_rows(
            seed_parquet, engine=engine, work=tmp_path / 'seed-append', catalog_root=catalog,
            table=refs['appearance_records'], keys=['record_sha', 'source', 'parser_version'], definition='seed',
        )
        from congress_api.lake import readings
        from congress_api.retention.provenance import json_input, parquet_output, run_job
        current_html = readings.current_version('html')
        cast_dir = tmp_path / 'seed-readings-cast'
        cast_dir.mkdir()
        raw_input = json_input(cast_dir, 'raw', [
            dict(body_hex='a' * 64, parser='html', parser_version='old-html', status='completed',
                 fingerprint_hex='f' * 64, links=[], fields=[], named_meetings=[]),
            dict(body_hex='a' * 64, parser='html', parser_version=current_html, status='completed',
                 fingerprint_hex='f' * 64, links=[], fields=[], named_meetings=[]),
            dict(body_hex='b' * 64, parser='html', parser_version='old-html', status='completed',
                 fingerprint_hex='e' * 64, links=[], fields=[], named_meetings=[]),
        ], **readings._reading_fields())
        run_job(
            cast_dir, engine,
            inputs=[raw_input], steps=[],
            outputs=[parquet_output(cast_dir, 'readings',
                                    f'SELECT {readings._LAKE_READING_COLUMNS} FROM raw', readings.PK)],
        )
        tables.append_rows(
            tmp_path / 'seed-readings-cast/readings.parquet', engine=engine, work=tmp_path / 'seed-readings-append',
            catalog_root=catalog, table=refs['readings'], keys=readings.PK, definition='seed-readings',
        )

    spec_path = tmp_path / 'backfill.json'
    spec_path.write_text(json.dumps(dict(
        version=1,
        bucket='archive-fixture',
        catalog_root=str(catalog),
        work=str(tmp_path / 'backfill-work'),
        tables=refs,
        batch_size=1,
        max_batches=1,
        engine_config=os.environ['DOCSPEC_JOB_CONFIG'],
    )))
    assert archive_backfill_job.main(['--spec', str(spec_path), '--plan']) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned['target_schemas']['captures']['compatible'] is True
    assert planned['target_schemas']['appearance_records']['compatible'] is False
    assert planned['target_schemas']['appearance_records']['missing_fields'] == ['committee_members', 'committees']
    assert 'committees' not in [c['name'] for c in planned['target_schemas']['appearance_records']['columns']]
    assert planned['record_counts']['appearance_records'] == dict(
        total_rows=3, current_rows=1, stale_records=2, would_touch=1,
    )
    assert planned['record_counts']['readings'] == dict(
        total_rows=3, current_rows=1, stale_records=1, would_touch=1,
    )
    assert not (tmp_path / 'backfill-work').exists()

    def forbidden_storage(**_kwargs):
        raise AssertionError('R2 storage opened before target schema compatibility check')

    with pytest.raises(ValueError, match=r'appearance_records.*committee_members.*committees'):
        archive_backfill_job.execute(archive_backfill_job.load_spec(spec_path), storage_factory=forbidden_storage)
    assert not (tmp_path / 'backfill-work').exists()


def test_backfill_qualify_wikidata_reconcile_validation_and_plan(tmp_path):
    """qualify_wikidata_reconcile validates boolean + exclusivity and surfaces in plan()."""
    from congress_api.lake.daily import ALL_TABLE_NAMES
    from viewer_publication import archive_backfill_job

    base = dict(
        version=1,
        bucket='archive-fixture',
        catalog_root=str(tmp_path / 'catalog'),
        work=str(tmp_path / 'work'),
        tables={name: {'namespace': ['congress'], 'name': name} for name in ALL_TABLE_NAMES},
        batch_size=1,
        max_batches=1,
    )
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps(dict(base, qualify_wikidata_reconcile='yes')))
    with pytest.raises(ValueError, match='Backfill qualify_wikidata_reconcile must be boolean'):
        archive_backfill_job.load_spec(bad)

    conflict = tmp_path / 'conflict.json'
    conflict.write_text(json.dumps(dict(base, qualify_gpo_mods=True, qualify_wikidata_reconcile=True)))
    with pytest.raises(ValueError, match='Wikidata reconciliation R2 qualification requires'):
        archive_backfill_job.load_spec(conflict)

    ok = tmp_path / 'ok.json'
    ok.write_text(json.dumps(dict(base, qualify_wikidata_reconcile=True)))
    loaded = archive_backfill_job.load_spec(ok)
    planned = archive_backfill_job.plan(loaded)
    assert planned['qualify_wikidata_reconcile'] is True


def test_execute_qualify_wikidata_reconcile_ingests_receipts_before_qualifying(tmp_path, monkeypatch):
    """_execute_qualify_html_metadata(..., parser='wikidata_reconcile') ingests wikidata/reconcile receipts first."""
    from archive_job_fixture import constructed_runtime
    from congress_api.lake import daily, readings, tables as lake_tables
    from congress_api.lake.daily import ALL_TABLE_NAMES
    from congress_api.retention import provenance_inventory
    from viewer_publication import archive_backfill_job, archive_model_profile, producer_proof

    calls = []
    anchor = tmp_path / 'anchor.json'
    anchor.write_text('{}')
    pin = dict(path=str(anchor), sha256=hashlib.sha256(b'{}').hexdigest(), size=2)
    stub_runtime = str(constructed_runtime(tmp_path / 'stub-engine'))
    spec = dict(
        version=1,
        bucket='archive-fixture',
        catalog_root=None,
        work=str(tmp_path / 'backfill-work'),
        tables={name: {'namespace': ['congress'], 'name': name} for name in ALL_TABLE_NAMES},
        batch_size=5000,
        max_batches=20,
        engine_config=stub_runtime,
        producers={'captures': pin, 'readings': pin},
        qualify_wikidata_reconcile=True,
    )
    spec_path = tmp_path / 'backfill.json'
    spec_path.write_text(json.dumps(spec))

    class OkRuntime:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def verify_runtime(self):
            return dict(verified=True)

    client = RecordingS3(fixture()[0])
    head_pin = dict(metadata_location='s3://archive-fixture/head.metadata.json', schema_id=0, snapshot=9, table_uuid='u')

    monkeypatch.setattr(provenance_inventory, 'provenance_inventory',
                        lambda *_a, **_k: SimpleNamespace(metadata=lambda: [], qualify=lambda _keys: []))
    monkeypatch.setattr(provenance_inventory, 'unreadable_inventory',
                        lambda *_a, **_k: SimpleNamespace(files=lambda: []))

    def fake_produce_daily(daily_spec, *, engine, raw_store, producer_records):
        calls.append(('produce_daily', daily_spec['receipt_families'], daily_spec['max_work_items']))
        assert daily_spec['receipt_families'] == ['wikidata/reconcile']
        assert daily_spec['max_work_items'] == 100000
        return dict(status='completed', discovered_receipts=1, new_receipt_keys=['receipts/wikidata/reconcile/2026-11-25/r.jsonl.gz'])

    monkeypatch.setattr(daily, 'produce_daily', fake_produce_daily)
    monkeypatch.setattr(daily, 'verify_target_schemas', lambda *a, **k: None)
    monkeypatch.setattr(lake_tables, 'resolve_tables', lambda **k: {name: head_pin for name in k['tables']})

    empty_wl = tmp_path / 'empty-wl.parquet'
    import pyarrow as pa
    import pyarrow.parquet as pq
    pq.write_table(pa.table({'body_sha': pa.array([], type=pa.binary(32))}), empty_wl)

    def fake_plan(**k):
        calls.append(('readings_plan', k['parser']))
        return dict(work_items=0, work_list=str(empty_wl))

    monkeypatch.setattr(readings, 'plan', fake_plan)
    monkeypatch.setattr(archive_model_profile, 'current_parser_versions', lambda parsers: {p: 'v1' for p in parsers})
    monkeypatch.setattr(producer_proof, 'find_records', lambda *a, **k: {})
    monkeypatch.setattr(producer_proof, 'require_producers', lambda *a, **k: {'readings__parser_version_null': 0})

    report = archive_backfill_job.execute(
        archive_backfill_job.load_spec(spec_path),
        runtime_factory=lambda _: OkRuntime(),
        storage_factory=lambda **_: client,
    )
    assert report['status'] == 'executed'
    assert report['qualify_wikidata_reconcile'] is True
    assert report['ingest_receipts'] == dict(
        status='completed',
        discovered_receipts=1,
        new_receipt_keys=['receipts/wikidata/reconcile/2026-11-25/r.jsonl.gz'],
    )
    assert calls == [
        ('produce_daily', ['wikidata/reconcile'], 100000),
        ('readings_plan', 'wikidata_reconcile'),
        ('readings_plan', 'wikidata_reconcile'),
    ]


def test_prune_only_mode_skips_raw_verification_and_engine_and_prunes_only_expired_releases(
    tmp_path, monkeypatch, capsys
):
    """Metadata-only R2 release pruning never downloads receipts/verification or starts DocSpec."""
    import congress_api.retention.raw_verifier as raw_verifier
    from congress_shared import storage
    from viewer_publication import archive_maintenance
    from viewer_publication.archive_publish import SPICY_PINS

    store, _ = fixture()
    # Add raw receipts and a simulated huge verification history object to prove prune-only ignores them.
    store.create('receipts/documents/2026-10-27/run.jsonl.gz', b'must-not-download')
    store.create('provenance/verification/huge-history.jsonl', b'must-not-download')

    get_keys = []

    class TrackingS3(RecordingS3):
        def _get_object(self, *, Bucket, Key, **_):
            get_keys.append(Key)
            if Key.startswith(('receipts/', 'provenance/verification/')):
                raise AssertionError(f'prune-only must never download {Key}')
            return super()._get_object(Bucket=Bucket, Key=Key)

        def _delete_object(self, *, Bucket, Key, **_):
            self.store.deleted.append(Key)
            return {}

    def forbidden_verify(*_a, **_k):
        raise AssertionError('prune-only must never run raw_verifier.verify')

    def forbidden_runtime(*_a, **_k):
        raise AssertionError('prune-only must never start native DocSpec runtime')

    monkeypatch.setattr(raw_verifier, 'verify', forbidden_verify)
    spec = committed_maintenance()
    spec.pop('external_pins_source')
    spec.update(external_pins=[PINNED])

    # 1. Dry-run: ReadOnlyClient, zero writes, zero receipt/verification reads.
    dry_work = tmp_path / 'prune-dry'
    dry_spec = dict(spec, work=str(dry_work))
    dry_client = TrackingS3(store)
    dry_result = archive_maintenance.execute(
        dry_spec,
        runtime_factory=forbidden_runtime,
        storage_factory=lambda **_: dry_client,
        now=NOW,
        execute=False,
        prune_only=True,
    )
    assert dry_result['status'] == 'dry_run'
    assert dry_result['mode'] == 'prune_only'
    assert dry_result['executed'] is False
    assert dry_result['engine_runtime'] is None
    assert dry_result['raw_verification'] is None
    assert [c for c in dry_client.calls if WRITE_CALL.search(c)] == []
    assert store.deleted == []
    assert dry_result['releases']['delete_releases'] == [OLD]
    assert dry_result['releases']['delete_keys'] == [PREFIX + OLD + '/list.parquet', PREFIX + OLD + '/manifest.json']
    assert (dry_work / 'maintenance-report.json').is_file()
    assert not any(k.startswith(('receipts/', 'provenance/')) for k in get_keys)

    # 2. CLI --prune-only --execute: deletes only expired unpinned OLD release; keeps LIVE, PREVIOUS, PINNED, RECENT, BOUNDARY.
    exec_work = tmp_path / 'prune-exec'
    exec_spec = dict(spec, work=str(exec_work))
    spec_path = tmp_path / 'maintenance.json'
    spec_path.write_text(json.dumps(exec_spec))
    exec_client = TrackingS3(store)
    monkeypatch.setattr(storage, 'connect_r2', lambda **_: exec_client)
    monkeypatch.setattr(archive_maintenance, '_now', lambda: NOW)
    assert archive_maintenance.main(['--spec', str(spec_path), '--prune-only', '--execute']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'executed'
    assert report['mode'] == 'prune_only'
    assert report['executed'] is True
    assert report['raw_verification'] is None
    assert report['engine_runtime'] is None
    assert report['releases']['delete_releases'] == [OLD]
    assert store.deleted == [PREFIX + OLD + '/list.parquet', PREFIX + OLD + '/manifest.json']
    assert all(key.startswith(PREFIX + OLD + '/') for key in store.deleted)
    assert not any(k.startswith(('receipts/', 'provenance/')) for k in get_keys)
    assert 'put_object' in exec_client.calls  # SPICY_PINS update
    assert (exec_work / 'maintenance-report.json').is_file()
    assert SPICY_PINS not in store.deleted


@pytest.mark.parametrize('pin', ['f' * 64, 'not-a-sha256', 123])
def test_kept_records_with_readability_checker_pin_validate_and_reject_invalid_pins(pin):
    from viewer_publication.archive_maintenance import maintain_releases
    from viewer_publication.receipt_pins import read_receipt_list

    store, records = fixture()
    record = deepcopy(records[0])
    keys = read_receipt_list(record['receipt_keys_sha256'], store.get(
        PREFIX + LIVE + '/inputs/receipts/' + record['receipt_keys_sha256'] + '.json.gz'))
    record['profile']['readability_checker'] = pin
    record['input_digest'] = input_digest(
        receipt_keys=keys, **{k: record[k] for k in ('profile', 'provenance', 'entity_digests')})
    write_input_receipts(store, LIVE, record['input_digest'], record, keys)
    if pin == 'f' * 64:
        result = maintain_releases(store, now=NOW, external_pins=[PINNED])
        kept = next(item for item in result['kept_inputs'] if item['input_digest'] == record['input_digest'])
        assert kept['profile']['readability_checker'] == pin
    else:
        with pytest.raises(ValueError, match='readability checker'):
            maintain_releases(store, now=NOW, external_pins=[PINNED], execute=True)
        assert store.deleted == []


def _policy_fixture(*, live_post_policy=True, prev_post_policy=False, live_manifest=True,
                    live_native_snapshots=True, prev_age=timedelta(hours=1)):
    from viewer_publication.archive_maintenance import CONTACT_POLICY_SOURCE
    from viewer_publication.archive_model_profile import profile_record

    class PointerStore(Store):
        def __init__(self):
            super().__init__()
            self.pointer_updates = []
            self.op_log = []

        def update_pointer(self, pointer, *, expected_etag):
            self.pointer_updates.append((deepcopy(pointer), expected_etag))
            self.op_log.append(('update_pointer', pointer['previous_release_id'], expected_etag))
            self.live = deepcopy(pointer)
            self.etag = 'updated-etag'

        def inventory(self):
            self.list_calls += 1
            return [dict(Key=key, LastModified=self.times[key])
                    for key in sorted(self.objects) if key.startswith(PREFIX)]

        def delete(self, key):
            self.op_log.append(('delete', key))
            super().delete(key)

    def _add(store, release, identity, *, post_policy, native_snapshots):
        keys = ['receipts/documents/' + identity + '.jsonl.gz']
        if native_snapshots:
            snapshots = {
                name: dict(
                    kind='native_table',
                    name=name,
                    metadata_location='s3://fixture-lake/' + identity + '/' + name + '/metadata/00001.json',
                    table_uuid=str(uuid5(NAMESPACE_URL, identity + '/' + name)),
                    snapshot=1,
                    schema_id=0,
                )
                for name in ['captures', 'readings', 'filename_readings']
            }
        else:
            snapshots = {
                name: dict(kind='parquet', path=f'/fixture/{name}.parquet', sha256='1' * 64, size=128)
                for name in ['captures', 'readings', 'filename_readings']
            }
        file_hashes = {'fixture.sql': 'c' * 64}
        if post_policy:
            file_hashes[CONTACT_POLICY_SOURCE] = '9' * 64
        profile = profile_record(
            parser_versions={name: 'fixture-' + identity for name in ['sniff', 'html', 'xml', 'json']},
            catalog_version='fixture-catalog',
            engine_revision='a' * 40,
            runtime_pins={'platform': 'fixture'},
            lake_versions={name: {'schema_sha256': 'b' * 64} for name in snapshots},
            writer_settings={'whole': {'compression': 'zstd'}},
            snapshots=snapshots,
            file_hashes=file_hashes,
        )['profile']
        record = dict(profile=profile, provenance=[], entity_digests={}, snapshots=snapshots)
        record['input_digest'] = input_digest(
            receipt_keys=keys, **{k: record[k] for k in ['profile', 'provenance', 'entity_digests']}
        )
        return write_input_receipts(store, release, record['input_digest'], record, keys)

    store = PointerStore()
    _add(store, LIVE, 'live', post_policy=live_post_policy, native_snapshots=live_native_snapshots)
    if live_manifest:
        store.create(PREFIX + LIVE + '/manifest.json', b'{"release_id":"' + LIVE.encode() + b'"}')
    _add(store, PREVIOUS, 'previous', post_policy=prev_post_policy, native_snapshots=True)
    for asset in ('manifest.json', 'detail.parquet', 'videos.parquet'):
        key = PREFIX + PREVIOUS + '/' + asset
        store.create(key, b'pre-policy-bytes')
        store.times[key] = NOW - prev_age
    store.create(PREFIX + OLD + '/manifest.json', b'{}')
    store.times[PREFIX + OLD + '/manifest.json'] = NOW - timedelta(days=2)
    store.create(PREFIX + RECENT + '/candidate.parquet', b'recent')
    store.times[PREFIX + RECENT + '/candidate.parquet'] = NOW - timedelta(hours=1)
    return store


def test_default_maintenance_preserves_pre_policy_previous_release_for_rollback():
    """Without --purge-pre-policy, normal rollback retention stays untouched."""
    from viewer_publication.archive_maintenance import maintain_releases

    store = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    result = maintain_releases(store, now=NOW, execute=True)
    assert result['purged_pre_policy_releases'] == []
    assert 'updated_pointer' not in result
    assert PREVIOUS in result['kept_releases']
    assert store.pointer_updates == []
    assert store.deleted == [PREFIX + OLD + '/manifest.json']


def test_purge_pre_policy_clears_pointer_before_deleting_pre_policy_previous_release(tmp_path, monkeypatch, capsys):
    """--purge-pre-policy clears previous_release_id with IfMatch before deleting pre-policy assets."""
    from congress_shared import storage
    from viewer_publication import archive_maintenance
    from viewer_publication.archive_publish import SPICY_PINS

    # 1. Plan mode is read-only and reports exact pre-policy purge plan.
    store = _policy_fixture(live_post_policy=True, prev_post_policy=False, prev_age=timedelta(hours=1))
    planned = archive_maintenance.maintain_releases(store, now=NOW, execute=False, purge_pre_policy=True)
    assert planned['purged_pre_policy_releases'] == [PREVIOUS]
    assert planned['updated_pointer'] == {'release_id': LIVE, 'previous_release_id': None}
    assert PREVIOUS not in planned['kept_releases']
    assert PREVIOUS in planned['delete_releases']
    assert RECENT not in planned['delete_releases']
    assert store.pointer_updates == [] and store.deleted == []

    # 2. Execute clears pointer FIRST, then deletes every PREVIOUS key (even < 1 day old) + OLD.
    executed = archive_maintenance.maintain_releases(store, now=NOW, execute=True, purge_pre_policy=True)
    assert executed['status'] == 'executed'
    assert executed['purged_pre_policy_releases'] == [PREVIOUS]
    assert store.pointer_updates == [({'release_id': LIVE, 'previous_release_id': None}, 'pinned')]
    assert store.op_log[0] == ('update_pointer', None, 'pinned')
    deleted_prev = [k for k in store.deleted if k.startswith(PREFIX + PREVIOUS + '/')]
    assert PREFIX + PREVIOUS + '/detail.parquet' in deleted_prev
    assert PREFIX + PREVIOUS + '/videos.parquet' in deleted_prev
    assert PREFIX + PREVIOUS + '/manifest.json' in deleted_prev
    assert PREFIX + OLD + '/manifest.json' in store.deleted
    assert all(not k.startswith(PREFIX + LIVE + '/') for k in store.deleted)
    assert all(not k.startswith(PREFIX + RECENT + '/') for k in store.deleted)

    # Remove deleted keys from mock store and verify a subsequent NORMAL run succeeds cleanly!
    for key in store.deleted:
        store.objects.pop(key, None)
    store.deleted.clear()
    followup = archive_maintenance.maintain_releases(store, now=NOW, execute=False)
    assert followup['kept_releases'] == [LIVE]
    assert followup['purged_pre_policy_releases'] == []

    # 3. End-to-end CLI --prune-only --purge-pre-policy --execute with real ArchiveMaintenanceStore + S3 IfMatch check.
    store2 = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    s3_ops = []

    class PurgeTrackingS3(RecordingS3):
        def _put_object(self, *, Bucket, Key, Body, **extra):
            s3_ops.append(('put', Key, extra.get('IfMatch')))
            if Key == POINTER:
                self.store.live = json.loads(Body.decode('utf-8'))
            return super()._put_object(Bucket=Bucket, Key=Key, Body=Body, **extra)

        def _delete_object(self, *, Bucket, Key, **_):
            s3_ops.append(('delete', Key))
            self.store.deleted.append(Key)
            return {}

    spec = committed_maintenance()
    spec.pop('external_pins_source')
    spec.update(external_pins=[], work=str(tmp_path / 'purge-cli'))
    spec_path = tmp_path / 'maint-purge.json'
    spec_path.write_text(json.dumps(spec), encoding='utf-8')
    client = PurgeTrackingS3(store2)
    monkeypatch.setattr(storage, 'connect_r2', lambda **_: client)
    monkeypatch.setattr(archive_maintenance, '_now', lambda: NOW)
    assert archive_maintenance.main(['--spec', str(spec_path), '--prune-only', '--purge-pre-policy', '--execute']) == 0
    cli_report = json.loads(capsys.readouterr().out)
    assert cli_report['releases']['purged_pre_policy_releases'] == [PREVIOUS]
    assert cli_report['releases']['updated_pointer'] == {'release_id': LIVE, 'previous_release_id': None}
    pointer_put_idx = next(i for i, op in enumerate(s3_ops) if op[0] == 'put' and op[1] == POINTER)
    spicy_pins_put_idx = next(i for i, op in enumerate(s3_ops) if op[0] == 'put' and op[1] == SPICY_PINS)
    first_delete_idx = next(i for i, op in enumerate(s3_ops) if op[0] == 'delete')
    assert s3_ops[pointer_put_idx] == ('put', POINTER, '"pinned"')
    assert pointer_put_idx < spicy_pins_put_idx < first_delete_idx


def test_purge_pre_policy_preserves_post_policy_previous_release():
    """If previous_release_id already carries the unified contact policy, keep it for rollback."""
    from viewer_publication.archive_maintenance import maintain_releases

    store = _policy_fixture(live_post_policy=True, prev_post_policy=True)
    result = maintain_releases(store, now=NOW, execute=True, purge_pre_policy=True)
    assert result['purged_pre_policy_releases'] == []
    assert 'updated_pointer' not in result
    assert PREVIOUS in result['kept_releases']
    assert store.pointer_updates == []
    assert store.deleted == [PREFIX + OLD + '/manifest.json']


@pytest.mark.parametrize(
    ('kwargs', 'match'),
    [
        (dict(live_post_policy=False), 'promoted live release is itself pre-policy'),
        (dict(live_manifest=False), 'promoted live release manifest is missing'),
        (dict(live_native_snapshots=False), 'Ring-1 Iceberg custody'),
    ],
)
def test_purge_pre_policy_fails_closed_when_promoted_live_or_custody_unverified(kwargs, match):
    from viewer_publication.archive_maintenance import maintain_releases

    store = _policy_fixture(**kwargs)
    with pytest.raises(ValueError, match=match):
        maintain_releases(store, now=NOW, execute=True, purge_pre_policy=True)
    assert store.pointer_updates == [] and store.deleted == []


def test_purge_pre_policy_refuses_externally_pinned_or_raced_or_readonly_pointer():
    from viewer_publication.archive_maintenance import maintain_releases

    # Externally pinned previous_release_id refuses rather than silently violating external pin.
    store = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    with pytest.raises(ValueError, match='externally pinned'):
        maintain_releases(store, now=NOW, external_pins=[PREVIOUS], execute=True, purge_pre_policy=True)
    assert store.pointer_updates == [] and store.deleted == []

    # Pointer race before execute aborts before any pointer update or delete.
    raced = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    raced.change_pointer = True
    with pytest.raises(ValueError, match='Live pointer changed'):
        maintain_releases(raced, now=NOW, execute=True, purge_pre_policy=True)
    assert raced.pointer_updates == [] and raced.deleted == []

    # Store lacking update_pointer fails closed before deleting previous_release_id.
    no_update = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    no_update.update_pointer = None
    with pytest.raises(ValueError, match='cannot clear previous_release_id'):
        maintain_releases(no_update, now=NOW, execute=True, purge_pre_policy=True)
    assert no_update.deleted == []

    # Strict boolean check on purge_pre_policy.
    with pytest.raises(ValueError, match='purge_pre_policy must be boolean'):
        maintain_releases(_policy_fixture(), now=NOW, execute=False, purge_pre_policy='true')

    # previous_release_id=None and previous_release_id==live_release are clean no-ops for pre-policy purge.
    for prev_val in (None, LIVE):
        noop_store = _policy_fixture(live_post_policy=True, prev_post_policy=False)
        noop_store.live = dict(release_id=LIVE, previous_release_id=prev_val)
        res = maintain_releases(noop_store, now=NOW, execute=True, purge_pre_policy=True)
        assert res['purged_pre_policy_releases'] == []
        assert 'updated_pointer' not in res
        assert noop_store.pointer_updates == []

    # Empty receipt_keys on promoted live release fails closed.
    empty_rcpt = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    rcpt_key = next(k for k in empty_rcpt.objects if k.startswith(PREFIX + LIVE + '/inputs/receipts/'))
    rec_key = next(k for k in empty_rcpt.objects if k.startswith(PREFIX + LIVE + '/inputs/') and k.endswith('.json'))
    rec = json.loads(empty_rcpt.objects[rec_key].decode('utf-8'))
    for k in (rcpt_key, rec_key):
        del empty_rcpt.objects[k]
    rec['input_digest'] = input_digest(
        receipt_keys=[], provenance=rec['provenance'], profile=rec['profile'], entity_digests=rec['entity_digests']
    )
    write_input_receipts(empty_rcpt, LIVE, rec['input_digest'], rec, [])
    with pytest.raises(ValueError, match='verified live receipt keys'):
        maintain_releases(empty_rcpt, now=NOW, execute=True, purge_pre_policy=True)
    assert empty_rcpt.pointer_updates == [] and empty_rcpt.deleted == []

    # Non-int snapshot (e.g., snapshot=None) on a live native_table fails closed.
    bad_snap = _policy_fixture(live_post_policy=True, prev_post_policy=False)
    rec_key = next(k for k in bad_snap.objects if k.startswith(PREFIX + LIVE + '/inputs/') and k.endswith('.json'))
    rec = json.loads(bad_snap.objects[rec_key].decode('utf-8'))
    rec['snapshots']['captures']['snapshot'] = None
    bad_snap.objects[rec_key] = json.dumps(rec).encode('utf-8')
    with pytest.raises(ValueError, match='Ring-1 Iceberg custody'):
        maintain_releases(bad_snap, now=NOW, execute=True, purge_pre_policy=True)
    assert bad_snap.pointer_updates == [] and bad_snap.deleted == []




"""The public publisher command plans safely and refuses before external effects."""
import json
import re
import os
from pathlib import Path
import subprocess

import pytest

from archive_job_fixture import model_spec, spicy_pin
from congress_api.retention.provenance import file_pin


DEFERRAL_FIELDS=dict(decided_on='2026-11-02',decided_by='owner',reason='Delay the performance gate till later.',restores_gate='ct-t915')


def publish_spec(tmp_path,deferred=False):
    model=tmp_path/'model.json';model.write_text(json.dumps(model_spec(tmp_path)))
    targets=tmp_path/'targets.json';targets.write_text(json.dumps(dict(version=1,status='deferred',ceilings=None,**DEFERRAL_FIELDS) if deferred else
        dict(version=1,status='owner-approved',basis='real-device',ceilings=dict(startupMs=100,searchMs=100,detailMs=100,heapBytes=1000000))))
    dist=tmp_path/'site';dist.mkdir()
    return dict(version=1,model_spec=dict(path=str(model),**file_pin(model)),bucket='derived-fixture',
        work=str(tmp_path/'publish'),public_origin='https://archive.fixture.test',
        receipt_keys=['receipts/documents/fixture.jsonl.gz'],provenance=[],run={'id':'fixture'},
        contract_next_release=str(tmp_path/'next'),targets=dict(path=str(targets),**file_pin(targets)),site_dist=str(dist))


def invoke(tmp_path,value,*args):
    from viewer_publication.archive_publish_job import main
    path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    return main(['--spec',str(path),*args])


def daily_report(tmp_path):
    from archive_job_fixture import versions
    parsers,catalog=versions()
    pins={name:dict(metadata_location='s3://derived-fixture/lake/'+name+'/metadata/00001.json',
        table_uuid='00000000-0000-4000-8000-000000000001',snapshot=i+1,schema_id=0)
        for i,name in enumerate(['captures','readings','filename_readings'])}
    row=dict(key='provenance/unreadable/new.jsonl',etag='a'*32,path=str(tmp_path/'checked.jsonl'),sha256='b'*64,size=17)
    return dict(status='completed',pins=pins,receipt_keys=['receipts/a.jsonl.gz','receipts/old.jsonl.gz'],
        new_receipt_keys=['receipts/a.jsonl.gz'],currentversions=dict(parsers=parsers,filename_readings=catalog),
        provenance=dict(recoveries=[],reviews=[],unreadable=[row])),[row]


def with_daily(tmp_path,value,*,pinned_inventory=True):
    daily=tmp_path/'daily.json'
    pinned=dict(body_inventory=str(tmp_path/'body-inventory.parquet'),local_root=str(tmp_path/'raw')) if pinned_inventory else {}
    daily.write_text(json.dumps(dict(work=str(tmp_path/'daily-work'),catalog_root=None,**pinned,
        provenance={kind:[] for kind in ['recoveries','reviews','unreadable']})))
    return dict(value,daily=dict(path=str(daily),**file_pin(daily)),receipt_keys=[],provenance=[])


def test_daily_plan_checks_its_pinned_description_without_opening_raw_or_runtime(tmp_path,capsys):
    value=with_daily(tmp_path,publish_spec(tmp_path))
    assert invoke(tmp_path,value,'--plan')==0
    plan=json.loads(capsys.readouterr().out)
    assert plan['daily']==value['daily'] and plan['executed'] is False
    assert not (tmp_path/'daily-work').exists() and not (tmp_path/'raw').exists()


def test_a_daily_description_without_a_body_inventory_plans(tmp_path,capsys):
    # The checked-in publish-daily.json reads bodies through raw_store, so it names no inventory.
    # Defect guarded: the loader resolving body_inventory and local_root unconditionally.
    value=with_daily(tmp_path,publish_spec(tmp_path),pinned_inventory=False)
    assert invoke(tmp_path,value,'--plan')==0
    assert json.loads(capsys.readouterr().out)['daily']==value['daily']


def test_nightly_work_requires_receipt_family_discovery(tmp_path,capsys):
    value=with_daily(tmp_path,publish_spec(tmp_path))
    with pytest.raises(SystemExit) as error:
        invoke(tmp_path,value,'--execute','--nightly-work',str(tmp_path/'candidate'))
    assert error.value.code==2 and 'requires daily receipt-family discovery' in capsys.readouterr().err
    assert not (tmp_path/'candidate').exists()


@pytest.mark.parametrize('change',['checksum','overlap','stale_receipts','stale_provenance','qualified_override'])
def test_daily_description_refuses_before_runtime_or_storage(tmp_path,capsys,change):
    value=with_daily(tmp_path,publish_spec(tmp_path));daily=json.loads(Path(value['daily']['path']).read_text())
    if change=='checksum':value['daily']['sha256']='0'*64
    elif change=='overlap':daily['work']=value['work']
    elif change=='stale_receipts':value['receipt_keys']=['receipts/stale.jsonl.gz']
    elif change=='stale_provenance':value['provenance']=[dict(key='provenance/backups/a.json',etag='opaque')]
    elif change=='qualified_override':daily['provenance']['reviews']=[{'key':'provenance/reviews/stale.jsonl'}]
    if change!='checksum':
        Path(value['daily']['path']).write_text(json.dumps(daily))
        value['daily']=dict(path=value['daily']['path'],**file_pin(value['daily']['path']))
    with pytest.raises(SystemExit) as error:invoke(tmp_path,value,'--execute')
    assert error.value.code==2
    assert {'checksum':'checksum mismatch','overlap':'separate','stale_receipts':'Daily publication',
            'stale_provenance':'Daily publication','qualified_override':'current raw inventory'}[change] in capsys.readouterr().err
    assert not (tmp_path/'daily-work').exists() and not Path(value['work']).exists()


def test_daily_handoff_uses_completed_heads_full_receipts_and_acknowledged_records(tmp_path):
    from viewer_publication.archive_publish_job import completed_daily_inputs
    from viewer_publication.archive_model_job import load_spec
    template=model_spec(tmp_path);path=tmp_path/'template.json';path.write_text(json.dumps(template))
    report,records=daily_report(tmp_path)
    selected,receipts=completed_daily_inputs(load_spec(path),report,records)
    assert receipts==report['receipt_keys'] and receipts!=report['new_receipt_keys']
    for name,pin in report['pins'].items():assert selected[name]==dict(kind='native_table',**pin)
    assert selected['unreadable_files']==[{k:v for k,v in records[0].items() if k!='etag'}]
    assert selected['parser_versions']==report['currentversions']['parsers']
    assert selected['catalog_version']==report['currentversions']['filename_readings']
    assert template['captures']['kind']=='parquet' and not (tmp_path/'release').exists()
    assert not Path(records[0]['path']).exists()  # Handoff consumes metadata only.


def test_daily_replays_old_readability_evidence_without_new_receipts(tmp_path,monkeypatch):
    from collections import Counter
    from hashlib import md5
    from types import SimpleNamespace
    from botocore.exceptions import ClientError
    from pypdf import PdfWriter
    from pypdf.generic import EncodedStreamObject,NameObject

    from congress_api.lake import daily
    from congress_api.retention.body_store import BodyStore,R2Adapter
    from congress_api.retention.qualification_facts import StaleQualification,build_qualification_fact,load_qualification_facts
    from congress_shared.custody import verify_local_file
    from corpus_recovery import qualification
    from viewer_publication.archive_publish_job import produce_daily_inputs
    from test_archive_publish import Store

    class RawStore(Store):
        def get_paginator(self,operation):
            assert operation=='list_objects_v2'
            return SimpleNamespace(paginate=lambda **request:[self.list_objects_v2(**request)])
        def list_objects_v2(self,**request):
            result=super().list_objects_v2(**request)
            for row in result['Contents']:
                raw=self.objects[row['Key']]
                row.update(Size=len(raw),ETag=md5(raw).hexdigest())
            return result
        def head_object(self,*,Bucket,Key):
            if Key not in self.objects:
                raise ClientError({'Error':{'Code':'404'}},'HeadObject')
            return super().head_object(Bucket=Bucket,Key=Key)
        def get_object(self,*,Bucket,Key,IfMatch=None):
            response=super().get_object(Bucket=Bucket,Key=Key)
            response['ETag']=md5(self.objects[Key]).hexdigest()
            assert IfMatch is None or IfMatch.strip('"')==response['ETag']
            return response
        def put_object(self,**request):
            data=request['Body'].read()
            assert request['IfNoneMatch']=='*' and request['Key'] not in self.objects
            super().put_object(**dict(request,Body=data))
            return {'ETag':md5(data).hexdigest()}

    report,_=daily_report(tmp_path)
    report.update(new_receipt_keys=[],provenance=dict(recoveries=[],reviews=[],unreadable=[]))
    def complete(selected,**_):
        Path(selected['work']).mkdir()
        return report
    monkeypatch.setattr(daily,'_validate',lambda *args:None)
    monkeypatch.setattr(daily,'produce_daily',complete)
    client=RawStore()
    current_identity=qualification._identity()
    old_identity=dict(current_identity,implementation_sha256='1'*64)
    monkeypatch.setattr(qualification,'_identity',lambda:old_identity)
    reasons={};keys={};old_facts=[]
    for kind,reason in [('encrypted','encrypted_pdf'),('corrupt','corrupt_pdf_stream'),('empty','empty_document_body')]:
        path=tmp_path/f'{kind}.pdf'
        if kind=='empty':
            empty_html=b'<html><head><title>Empty hearing</title></head><body></body></html>'
            path.write_bytes(empty_html)
        else:
            writer=PdfWriter()
            page=writer.add_blank_page(width=72,height=72)
            if kind=='encrypted':
                writer.encrypt('')
            else:
                stream=EncodedStreamObject()
                stream._data=b'not valid zlib data'
                stream[NameObject('/Filter')]=NameObject('/FlateDecode')
                page[NameObject('/Contents')]=writer._add_object(stream)
            with path.open('wb') as output:
                writer.write(output)
        body=verify_local_file(path)
        fact=qualification.qualify(body,tmp_path/'old-cache')
        assert fact['reason']==reason and not fact['retryable']
        key=f'bodies/sha256/{body.sha256[:2]}/{body.sha256}'
        keys[kind]=key+'.pdf' if kind=='corrupt' else key
        reasons[body.sha256]=reason
        old_facts.append(build_qualification_fact(fact,url=f'https://archive.fixture.test/{kind}.pdf',
            receipt_key=report['receipt_keys'][1]))
        if kind!='empty':
            client.objects[keys[kind]]=path.read_bytes()
    old_key='provenance/qualifications/old.jsonl'
    old_bytes=''.join(json.dumps(fact)+'\n' for fact in old_facts).encode()
    client.objects[old_key]=old_bytes
    monkeypatch.setattr(qualification,'_identity',lambda:current_identity)
    loaded=load_qualification_facts(old_facts)
    assert loaded['stale']==3 and not loaded['by_sha256']
    assert {fact['body_sha256'] for fact in loaded['stale_facts']}==reasons.keys()

    def nightly(name):
        return produce_daily_inputs(model_spec(tmp_path),dict(work=str(tmp_path/name),
            decided_at='2026-12-04T12:00:00Z',provenance=dict(recoveries=[],reviews=[],unreadable=[])),
            engine=None,raw_store=BodyStore(R2Adapter(client,'derived-fixture')))

    with pytest.raises(StaleQualification,match='replay required.*1 pending.*'+keys['empty'].split('/')[-1]):
        nightly('missing-body')
    client.objects[keys['empty']]=empty_html
    ready=nightly('body-restored')
    assert ready['status']=='ready' and ready['daily']['new_receipt_keys']==[]
    selected=load_qualification_facts(ready['model']['qualification_files'],require_replays=True)
    assert {sha:fact['reason'] for sha,fact in selected['by_sha256'].items()}==reasons
    assert selected['all_receipt_keys']=={report['receipt_keys'][1]}
    assert client.objects[old_key]==old_bytes
    assert nightly('retry')['provenance']==ready['provenance']
    assert Counter(key for op,key in client.events if op=='get' and key.startswith('bodies/'))==Counter(keys.values())


@pytest.mark.parametrize('derived_ran', [False, True], ids=['reuse-template', 'select-fresh'])
def test_daily_handoff_keeps_selected_html_metadata(tmp_path, derived_ran):
    from congress_api.lake.readings import current_version
    from viewer_publication.archive_publish_job import completed_daily_inputs

    current = current_version('html_metadata')
    template = model_spec(tmp_path)
    prior = '0' * 64 if derived_ran else current
    template['parser_versions']['html_metadata'] = prior
    report, records = daily_report(tmp_path)
    if derived_ran:
        report['currentversions']['html_metadata'] = current

    selected, _ = completed_daily_inputs(template, report, records)

    assert selected['parser_versions']['html_metadata'] == current
    assert selected['readings'] == dict(kind='native_table', **report['pins']['readings'])
    assert template['parser_versions']['html_metadata'] == prior


def test_daily_handoff_refuses_an_invalid_derived_result(tmp_path):
    from congress_api.lake.readings import current_version
    from viewer_publication.archive_publish_job import completed_daily_inputs

    template = model_spec(tmp_path)
    template['parser_versions']['html_metadata'] = current_version('html_metadata')
    report, records = daily_report(tmp_path)
    report['currentversions']['html_metadata'] = '0' * 64

    with pytest.raises(ValueError, match='Parser versions must match the current definitions'):
        completed_daily_inputs(template, report, records)


@pytest.mark.parametrize('change',['pending','backfill_required','missing_pin','old_parser',
                                  'receipt_delta','duplicate_record','backup','missing_ack'])
def test_daily_handoff_refuses_incomplete_or_inconsistent_evidence(tmp_path,change):
    from viewer_publication.archive_publish_job import completed_daily_inputs
    from viewer_publication.archive_model_job import load_spec
    template=model_spec(tmp_path);path=tmp_path/'template.json';path.write_text(json.dumps(template))
    report,records=daily_report(tmp_path)
    if change in {'pending','backfill_required'}:report['status']=change
    elif change=='missing_pin':del report['pins']['readings']
    elif change=='old_parser':report['currentversions']['parsers']['html']='old'
    elif change=='receipt_delta':report['receipt_keys']=None
    elif change=='duplicate_record':records.append(dict(records[0]))
    elif change=='backup':records.append(dict(records[0],key='provenance/unreadable/accepted-backup.json'))
    elif change=='missing_ack':records=[]
    with pytest.raises(ValueError):completed_daily_inputs(load_spec(path),report,records)
    assert not (tmp_path/'release').exists() and not (tmp_path/'publish').exists()


def test_native_daily_inputs_feed_the_same_guarded_publisher(tmp_path,monkeypatch):
    from archive_job_fixture import real_model_spec,native_daily_spec
    from docspec_client.client import NativeDatasets
    from hashlib import md5
    from congress_api.retention import provenance_inventory
    from congress_api.retention.body_store import BodyStore,R2Adapter
    from viewer_publication.archive_model_job import load_spec
    from viewer_publication.archive_publish_job import produce_daily_inputs
    from viewer_publication.archive_controller import run_publish
    from test_archive_controller import Runtime
    from test_archive_publish import Store
    model,_,_=real_model_spec(tmp_path)
    path=tmp_path/'template.json';path.write_text(json.dumps(model));model=load_spec(path)
    verification_key='provenance/verification/baseline.jsonl'
    baseline=(json.dumps(dict(key='bodies/sha256/aa/'+'a'*64,size=1,etag='b'*32,sha256_verified=False,
        stored_sha256=None,checked_at='2026-10-28T12:00:00Z',job='raw-verifier'))+'\n').encode()
    verification_etag='"'+md5(baseline).hexdigest()+'"'
    inventory_factory=provenance_inventory.provenance_inventory
    monkeypatch.setattr(provenance_inventory,'provenance_inventory',
        lambda *args,**options:inventory_factory(*args,**options,max_file_bytes=64,max_total_bytes=64))
    class PaginatedStore(Store):
        def get_paginator(self,operation):
            assert operation=='list_objects_v2'
            from types import SimpleNamespace
            return SimpleNamespace(paginate=lambda **request:[self.list_objects_v2(**request)])
        def get_object(self,*,Bucket,Key,IfMatch=None):
            response=super().get_object(Bucket=Bucket,Key=Key)
            if Key==verification_key:
                assert IfMatch==verification_etag
                response['ETag']=verification_etag
            return response
        def list_objects_v2(self,**request):
            page=super().list_objects_v2(**request)
            for item in page['Contents']:
                if item['Key']==verification_key:item.update(Size=len(baseline),ETag=verification_etag)
            return page
    store=PaginatedStore();probes=[]
    store.objects[verification_key]=baseline
    def probe(**context):
        probes.append(context['release_id'])
        return dict(status='passed',releaseId=context['release_id'],targets='owner-approved')
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as native:
        daily=native_daily_spec(tmp_path,model,native)
        result=produce_daily_inputs(model,daily,engine=native,raw_store=BodyStore(R2Adapter(store,'derived-fixture')))
        assert result['status']=='ready' and result['receipt_keys']==['receipts/documents/2026-10-27/slice.jsonl.gz']
        assert all(result['model'][name]['kind']=='native_table' for name in ['captures','readings','filename_readings'])
        [history]=result['model']['verification_files']
        assert history['key']==verification_key and Path(history['path']).read_bytes()==baseline
        published=run_publish(result['model'],first_release=True,client=store,engine=Runtime(native,store),bucket='derived-fixture',
            work=tmp_path/'publish',receipt_keys=result['receipt_keys'],provenance=result['provenance'],
            verified_files=result['verified_files'],run={'id':'daily'},public_origin='https://archive.fixture.test',
            contract=probe,canary=probe)
    assert published['status']=='published' and len(probes)==2
    assert 'viewer-publications/manifest.json' in store.objects


def test_interrupted_capture_recovers_missing_qualification_via_daily_publish_and_discovery(tmp_path):
    """Review 7b acceptance check: interrupt capture right after R2 receipt storage, discard runner
    scratch, and drive real produce_daily_inputs -> run_publish -> run_recovery_campaign -> 304 recheck -> release_gate."""
    from datetime import date, timedelta
    from hashlib import md5, sha256
    from io import BytesIO
    import shutil
    from types import SimpleNamespace
    import pyarrow as pa
    import pyarrow.parquet as pq
    from archive_job_fixture import native_daily_spec, real_model_spec
    from congress_api.acquisition.capture_scheduler import CapturePolicy, load_release, run_capture
    from congress_api.models.archive_profile import build_capture_profile
    from congress_api.retention.archive_members import ZipLimits
    from congress_api.retention.body_store import BodyStore, R2Adapter
    from congress_api.transport.raw_adapters import DirectAdapter
    from corpus_recovery.acceptance import VERSION as RECOVERY_VERSION
    from corpus_recovery.cdx import key as surt_key
    from corpus_recovery.discovery import Response
    from corpus_recovery.pipeline import run_recovery_campaign
    WAYBACK_FIELDS = ['urlkey', 'timestamp', 'original', 'mimetype', 'statuscode', 'digest', 'length']
    from botocore.exceptions import ClientError
    from docspec_client.client import NativeDatasets
    from test_archive_controller import Runtime
    from test_archive_publish import Store
    from viewer_publication.archive_controller import run_publish
    from viewer_publication.archive_model_job import load_spec
    from viewer_publication.archive_publish_job import produce_daily_inputs
    from viewer_publication.release_gate import automatic_causes, require_release_gates

    broken_url = 'https://docs.house.gov/meetings/FA/FA00/20261028/119222/HHRG-119-FA00-Wstate-Crash-20261028.pdf'
    corrupt_pdf = b'%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\ntruncated-without-eof'
    reqs_pq = tmp_path / 'recovery-requirements.parquet'
    pq.write_table(pa.Table.from_pylist([
        dict(original_url=broken_url, target_requirement='historical_exact',
             acceptance_policy=RECOVERY_VERSION, refresh_policy='historical_only'),
    ]), reqs_pq)

    seed_dir = tmp_path / 'seed'
    seed_dir.mkdir()
    model, _, _ = real_model_spec(seed_dir)
    model['recovery_requirements'] = dict(path=str(reqs_pq), **file_pin(reqs_pq), acceptance_policy=RECOVERY_VERSION)
    template_path = tmp_path / 'template.json'
    template_path.write_text(json.dumps(model))
    model = load_spec(template_path)

    class R2Store(Store):
        def __init__(self):
            super().__init__()
            self.encodings = {}

        def _is_pointer(self, key):
            return key in {'viewer-publications/manifest.json', 'viewer-publications/status.json'}

        def get_paginator(self, operation):
            assert operation == 'list_objects_v2'
            return SimpleNamespace(paginate=lambda **req: [self.list_objects_v2(**req)])

        def head_object(self, *, Bucket, Key):
            if self._is_pointer(Key):
                return super().head_object(Bucket=Bucket, Key=Key)
            if Key not in self.objects:
                raise ClientError({'Error': {'Code': '404', 'Message': 'Not Found'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'HeadObject')
            raw = self.objects[Key]
            meta = dict(ContentLength=len(raw), ETag=self.etag if self._is_pointer(Key) else f'"{md5(raw).hexdigest()}"')
            if Key in self.encodings:
                meta['ContentEncoding'] = self.encodings[Key]
            return meta

        def get_object(self, *, Bucket, Key, IfMatch=None):
            if self._is_pointer(Key):
                return super().get_object(Bucket=Bucket, Key=Key)
            if Key not in self.objects:
                raise ClientError({'Error': {'Code': 'NoSuchKey', 'Message': 'Missing'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'GetObject')
            raw = self.objects[Key]
            etag = f'"{md5(raw).hexdigest()}"'
            if IfMatch is not None and IfMatch.strip('"') != md5(raw).hexdigest():
                raise ClientError({'Error': {'Code': '412', 'Message': 'PreconditionFailed'}, 'ResponseMetadata': {'HTTPStatusCode': 412}}, 'GetObject')
            resp = dict(Body=BytesIO(raw), ContentLength=len(raw), ETag=etag)
            if Key in self.encodings:
                resp['ContentEncoding'] = self.encodings[Key]
            return resp

        def put_object(self, **request):
            key = request['Key']
            body_arg = request['Body']
            data = body_arg if isinstance(body_arg, (bytes, bytearray)) else body_arg.read()
            if self._is_pointer(key):
                return super().put_object(**dict(request, Body=bytes(data)))
            if request.get('IfNoneMatch') == '*' and key in self.objects:
                raise ClientError({'Error': {'Code': '412', 'Message': 'PreconditionFailed'}, 'ResponseMetadata': {'HTTPStatusCode': 412}}, 'PutObject')
            self.events.append(('put', key))
            self.requests.append(request)
            self.objects[key] = bytes(data)
            if request.get('ContentEncoding'):
                self.encodings[key] = request['ContentEncoding']
            return dict(ETag=f'"{md5(data).hexdigest()}"')

        def list_objects_v2(self, *, Bucket, Prefix='', Delimiter=None, **kwargs):
            contents, prefixes = [], set()
            for k in sorted(self.objects):
                if not k.startswith(Prefix):
                    continue
                rest = k[len(Prefix):]
                if Delimiter and Delimiter in rest:
                    prefixes.add(Prefix + rest.split(Delimiter, 1)[0] + Delimiter)
                    continue
                raw = self.objects[k]
                contents.append(dict(
                    Key=k, Size=len(raw),
                    ETag=self.etag if self._is_pointer(k) else f'"{md5(raw).hexdigest()}"',
                ))
            return dict(Contents=contents, CommonPrefixes=[dict(Prefix=p) for p in sorted(prefixes)], IsTruncated=False)

    r2 = R2Store()
    raw_seed = seed_dir / 'raw'
    for fpath in sorted(raw_seed.rglob('*')):
        if fpath.is_file():
            r2.objects[fpath.relative_to(raw_seed).as_posix()] = fpath.read_bytes()

    class _Resp:
        def __init__(self, status, headers, body, req_url, tracker):
            self.status_code, self.headers, self._body, self.url = status, dict(headers), body, req_url
            self._tracker = tracker
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def iter_content(self, chunk_size=65536):
            self._tracker['body_reads'] += 1
            if self._body:
                yield self._body

    class _Sess:
        def __init__(self, responder):
            self.responder = responder
            self.tracker = {'requests': [], 'body_reads': 0}
        def get(self, u, *, headers=None, allow_redirects=False, stream=True, timeout=None):
            self.tracker['requests'].append({'url': u, 'headers': dict(headers or {})})
            s, h, b = self.responder(u, headers or {})
            return _Resp(s, h, b, u, self.tracker)

    repo_root = Path(__file__).resolve().parents[3]
    scope_path = repo_root / 'model/registries/capture-scope.json'
    identity = {'job': 'capture-scheduler', 'commit': 'b' * 40, 'lockfile_digest': 'c' * 64}
    limits = ZipLimits(max_archive_bytes=1 << 20, max_member_bytes=1 << 20, max_total_bytes=2 << 20, max_directory_bytes=65536)

    def _probe(**context):
        return dict(status='passed', releaseId=context['release_id'], targets='owner-approved')

    def _materialize_release(rel_id: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        prefix = f'viewer-publications/releases/{rel_id}/'
        for k, data in r2.objects.items():
            if k.startswith(prefix):
                out_f = dest / k[len(prefix):]
                out_f.parent.mkdir(parents=True, exist_ok=True)
                out_f.write_bytes(data)
        return dest

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as native:
        daily_base = native_daily_spec(seed_dir, model, native)
        daily_base = {k: v for k, v in daily_base.items() if k not in ('body_inventory', 'local_root')}
        daily_base['receipt_families'] = ['documents']

        # Build an initial capture seed release with broken_url queued (attempts=0).
        seed_rel = tmp_path / 'seed-capture-rel'
        seed_rel.mkdir()
        pq.write_table(pa.table({
            'requested_url': pa.array([broken_url], pa.string()),
            'attempts': pa.array([0], pa.int32()),
            'last_attempt': pa.array([None], pa.timestamp('us', tz='UTC')),
            'last_status': pa.array([None], pa.int16()),
            'last_outcome': pa.array([None], pa.string()),
            'last_good_at': pa.array([None], pa.timestamp('us', tz='UTC')),
            'next_attempt_at': pa.array([None], pa.timestamp('us', tz='UTC')),
            'recheck_meeting_date': pa.array([None], pa.date32()),
            'linked_from': pa.array([[bytes.fromhex('11' * 32)]], pa.list_(pa.binary(32))),
            'capture_disposition': pa.array(['eligible'], pa.string()),
            'capture_reason': pa.array(['no_satisfying_recovery'], pa.string()),
            'capture_decision_id': pa.array([None], pa.string()),
        }), seed_rel / 'url_state.parquet')
        (seed_rel / 'capture_scope.json').write_bytes(scope_path.read_bytes())
        prof = build_capture_profile(
            engine_revision=native.source_revision,
            url_normalized_sql=(repo_root / 'model/sql/url-normalized.sql').read_text(),
            url_keys_sql=(repo_root / 'model/sql/url-keys.sql').read_text(),
            url_rules=json.loads((repo_root / 'model/registries/url-rules.json').read_text()),
            recovery_policy={'acceptance_policy': RECOVERY_VERSION, 'requirements_sha256': file_pin(reqs_pq)['sha256']},
        )
        (seed_rel / 'capture_profile.json').write_text(json.dumps(prof, sort_keys=True))
        pq.write_table(pa.Table.from_pylist([], schema=pa.schema([('canonical_url', pa.string()), ('variant_url', pa.string())])), seed_rel / 'url_variants.parquet')
        files = []
        for fn in ('url_state.parquet', 'capture_scope.json', 'capture_profile.json', 'url_variants.parquet'):
            raw_b = (seed_rel / fn).read_bytes()
            files.append(dict(name=fn, sha256=sha256(raw_b).hexdigest(), size=len(raw_b),
                              rows=pq.read_metadata(seed_rel / fn).num_rows if fn.endswith('.parquet') else None))
        seed_rel_id = sha256(json.dumps([1, [[f[k] for k in ('name', 'sha256', 'size', 'rows')] for f in files]], separators=(',', ':')).encode()).hexdigest()
        (seed_rel / 'manifest.json').write_text(json.dumps({'schema_version': 1, 'release_id': seed_rel_id, 'files': files}))

        # 1. Runner 1 crashes right after ReceiptWriter stores body + receipt in R2, BEFORE qualification!
        runner1_work = tmp_path / 'runner1-scratch'
        runner1_store = BodyStore(R2Adapter(r2, 'derived-fixture'))
        sess1 = _Sess(lambda _u, _h: (200, {'Content-Type': 'application/pdf', 'ETag': '"crash-v1"', 'Content-Length': str(len(corrupt_pdf))}, corrupt_pdf))
        def _crash_before_qualification(*_a, **_kw):
            raise RuntimeError('ephemeral-runner-terminated-after-receipt')

        with pytest.raises(RuntimeError, match='ephemeral-runner-terminated-after-receipt'):
            run_capture(
                load_release(release_root=seed_rel, work=runner1_work / 'load'),
                engine=native, work=runner1_work / 'capture', as_of='2026-10-28T06:00:00Z',
                request_budget=5, byte_budget=1 << 24, spool_budget=1 << 25,
                store=runner1_store, identity=identity, direct=DirectAdapter(sess1),
                resolve=lambda _: ['8.8.8.8'], archive_limits=limits, pace=lambda *_: None,
                qualify=_crash_before_qualification, qualification_store=runner1_store,
            )
        # Discard all runner 1 scratch; verify R2 has the receipt + body, and ZERO qualification provenance!
        shutil.rmtree(runner1_work)
        assert not runner1_work.exists()
        crashed_receipts = [k for k in r2.objects if k.startswith('receipts/') and k != 'receipts/documents/2026-10-27/slice.jsonl.gz']
        assert len(crashed_receipts) == 1
        assert [k for k in r2.objects if k.startswith('provenance/qualifications/')] == []

        # 2. Fresh Runner 2 drives real produce_daily_inputs + run_publish -> recovers qualification!
        # Review 7d: also plant a later receipt (deferred by max_work_items=1) and
        # an out-of-family receipt in R2, proving daily reconciliation qualifies ONLY admitted receipts!
        from congress_api.models.raw_fetch import BodyFile, FetchAttempt, FetchResult
        from congress_api.retention.qualification_facts import load_qualification_facts
        from congress_api.retention.receipt_writer import ReceiptWriter

        deferred_pdf = b'%PDF-1.7\n77 0 obj\n<< /Type /Catalog >>\ntruncated-deferred'
        deferred_file = tmp_path / 'deferred.pdf'
        deferred_file.write_bytes(deferred_pdf)
        out_fam_pdf = b'%PDF-1.7\n88 0 obj\n<< /Type /Catalog >>\ntruncated-out-family'
        out_fam_file = tmp_path / 'out-fam.pdf'
        out_fam_file.write_bytes(out_fam_pdf)
        plant_store = BodyStore(R2Adapter(r2, 'derived-fixture'))
        capture_day = date.fromisoformat(crashed_receipts[0].split('/')[-2])
        deferred_day = (capture_day + timedelta(days=1)).isoformat()
        w_def = ReceiptWriter(plant_store, identity=identity, run_id='def000000001', write_date=deferred_day, archive_limits=None)
        deferred_key, _ = w_def.write(
            FetchResult(final=FetchAttempt(
                requested_url='https://docs.house.gov/meetings/FA/FA00/20261001/119777/deferred.pdf',
                url='https://docs.house.gov/meetings/FA/FA00/20261001/119777/deferred.pdf',
                retrieved_at=f'{deferred_day}T06:00:00Z', transport='direct', http_status=200,
                provider_status=None, headers={'content-type': 'application/pdf'}, redirects=(), complete=True,
                body=BodyFile(path=deferred_file, sha256=sha256(deferred_pdf).hexdigest(), size=len(deferred_pdf),
                              media_type='application/pdf', sniffed_format=None, sniff_version=None, intact=None),
            )),
            family='documents',
        )
        w_out = ReceiptWriter(plant_store, identity=identity, run_id='out000000001', write_date='2026-10-28', archive_limits=None)
        out_fam_key, _ = w_out.write(
            FetchResult(final=FetchAttempt(
                requested_url='https://www.senate.gov/meetings/out-family.pdf',
                url='https://www.senate.gov/meetings/out-family.pdf',
                retrieved_at='2026-10-28T06:05:00Z', transport='direct', http_status=200,
                provider_status=None, headers={'content-type': 'application/pdf'}, redirects=(), complete=True,
                body=BodyFile(path=out_fam_file, sha256=sha256(out_fam_pdf).hexdigest(), size=len(out_fam_pdf),
                              media_type='application/pdf', sniffed_format=None, sniff_version=None, intact=None),
            )),
            family='senate/pages',
        )

        daily1 = dict(daily_base, work=str(tmp_path / 'runner2-daily'), max_work_items=1)
        runner2_store = BodyStore(R2Adapter(r2, 'derived-fixture'))
        res_daily1 = produce_daily_inputs(model, daily1, engine=native, raw_store=runner2_store)
        assert res_daily1['status'] == 'ready'
        assert crashed_receipts[0] in res_daily1['receipt_keys']
        assert deferred_key not in res_daily1['receipt_keys']
        assert out_fam_key not in res_daily1['receipt_keys']
        assert len(res_daily1['model']['qualification_files']) == 1
        assert load_qualification_facts(res_daily1['model']['qualification_files'])['all_receipt_keys'] == {crashed_receipts[0]}
        del r2.objects[deferred_key]
        del r2.objects[out_fam_key]
        q_prov_keys = [k for k in r2.objects if k.startswith('provenance/qualifications/')]
        assert len(q_prov_keys) == 1
        assert any(p['key'] == q_prov_keys[0] for p in res_daily1['provenance'])

        model1 = dict(res_daily1['model'], output=str(tmp_path / 'runner2-out'), scratch=str(tmp_path / 'runner2-model'))
        pub1 = run_publish(
            model1, first_release=True, client=r2, engine=Runtime(native, r2), bucket='derived-fixture',
            work=tmp_path / 'runner2-pub', receipt_keys=res_daily1['receipt_keys'],
            provenance=res_daily1['provenance'], verified_files=res_daily1['verified_files'],
            run={'id': 'daily-1'}, public_origin='https://archive.fixture.test',
            contract=_probe, canary=_probe,
        )
        assert pub1['status'] == 'published'
        rel1_dir = _materialize_release(pub1['release_id'], tmp_path / 'mat-rel1')
        state1_by_url = {r['requested_url']: r for r in pq.read_table(rel1_dir / 'url_state.parquet').to_pylist()}
        row1 = state1_by_url[broken_url]
        assert row1['attempts'] == 1 and row1['last_status'] == 200 and row1['last_good_at'] is not None
        assert row1['capture_disposition'] == 'eligible' and row1['capture_reason'] == 'body_not_qualified'
        night1_last_good = row1['last_good_at']

        # 3. Fresh Runner 3 drives scheduled discovery consumer (targets=None) -> starts archive lookup!
        from congress_api.lake import tables as lake_tables
        from congress_api.retention.provenance import parquet_output, run_job as run_docspec_job

        cap_export_dir = tmp_path / 'runner3-caps'
        cap_export_dir.mkdir()
        run_docspec_job(
            cap_export_dir / 'job', native,
            inputs=[lake_tables.table_input('captures', res_daily1['daily']['pins']['captures'])],
            steps=[],
            outputs=[parquet_output(cap_export_dir, 'captures', 'SELECT * FROM captures', ['receipt_key', 'receipt_line', 'capture_index'])],
        )
        wayback_queries = []
        def _wb_probe(_kind: str, q_url: str):
            wayback_queries.append(q_url)
            payload = json.dumps([
                WAYBACK_FIELDS,
                [surt_key(broken_url), '20261028000000', broken_url, 'application/pdf', '200', 'B' * 32, '8192'],
            ]).encode('utf-8')
            return Response(200, payload, True, 'ev:wb:crash', 'application/json', q_url)

        runner3_store = BodyStore(R2Adapter(r2, 'derived-fixture'))
        camp = run_recovery_campaign(
            tmp_path / 'runner3-discovery', campaign_id='m7-crash-recovery', targets=None, engine=native,
            policy=CapturePolicy(scope_path, resolve=lambda _: ['8.8.8.8']),
            captures=cap_export_dir / 'captures.parquet', store=runner3_store,
            state=rel1_dir / 'url_state.parquet', state_profile=rel1_dir / 'capture_profile.json',
            state_requirements=reqs_pq, discovery_kwargs={'wayback_call': _wb_probe, 'max_pages': 1},
        )
        assert len(wayback_queries) == 1 and 'HHRG-119-FA00-Wstate-Crash-20261028.pdf' in wayback_queries[0]
        assert len(camp['targets']) == 1 and camp['targets'][0]['usable_direct'] is False
        assert camp['targets'][0]['subtype'] == 'body_not_qualified'

        # 4. Fresh Runner 4 runs due recheck -> sends If-None-Match from R2 provenance, gets 304,
        # preserves last_good_at through real produce_daily_inputs + automatic_causes run_publish!
        runner4_store = BodyStore(R2Adapter(r2, 'derived-fixture'))
        sess4 = _Sess(lambda _u, h: (304, {'ETag': '"crash-v1"'}, b'') if h.get('If-None-Match') == '"crash-v1"' else (500, {}, b''))
        res_cap2 = run_capture(
            load_release(release_root=rel1_dir, work=tmp_path / 'runner4-load'),
            engine=native, work=tmp_path / 'runner4-capture',
            as_of=(row1['next_attempt_at'] + timedelta(days=1)).isoformat(),
            request_budget=5, byte_budget=1 << 24, spool_budget=1 << 25,
            store=runner4_store, identity=identity, direct=DirectAdapter(sess4),
            resolve=lambda _: ['8.8.8.8'], archive_limits=limits, pace=lambda *_: None,
            qualification_store=runner4_store,
        )
        assert sess4.tracker['body_reads'] == 0
        assert sess4.tracker['requests'][0]['headers'].get('If-None-Match') == '"crash-v1"'

        daily2 = dict(daily_base, work=str(tmp_path / 'runner5-daily'), decided_at='2026-11-06T12:00:00Z')
        runner5_store = BodyStore(R2Adapter(r2, 'derived-fixture'))
        res_daily2 = produce_daily_inputs(model, daily2, engine=native, raw_store=runner5_store)
        assert res_daily2['status'] == 'ready' and res_cap2['receipts'][0] in res_daily2['receipt_keys']

        model2 = dict(res_daily2['model'], output=str(tmp_path / 'runner5-out'), scratch=str(tmp_path / 'runner5-model'))
        pub2 = run_publish(
            model2, automatic_causes=True, client=r2, receipt_client=r2, engine=Runtime(native, r2),
            bucket='derived-fixture', work=tmp_path / 'runner5-pub',
            receipt_keys=res_daily2['receipt_keys'], provenance=res_daily2['provenance'],
            verified_files=res_daily2['verified_files'], run={'id': 'daily-2'},
            public_origin='https://archive.fixture.test', contract=_probe, canary=_probe,
        )
        assert pub2['status'] == 'published' and pub2['release_gates'] == 'passed'
        rel2_dir = _materialize_release(pub2['release_id'], tmp_path / 'mat-rel2')
        row2 = {r['requested_url']: r for r in pq.read_table(rel2_dir / 'url_state.parquet').to_pylist()}[broken_url]
        assert row2['attempts'] == 2 and row2['last_status'] == 304 and row2['last_outcome'] == 'unchanged'
        assert row2['last_good_at'] == night1_last_good
        assert row2['capture_disposition'] == 'eligible' and row2['capture_reason'] == 'body_not_qualified'

        # 5. Positive evidence required: tampering with rel2 url_state to clear body_not_qualified ->
        # no_satisfying_recovery on that body-less 304 is REFUSED by require_release_gates!
        forged_rel2 = tmp_path / 'forged-rel2'
        shutil.copytree(rel2_dir, forged_rel2)
        orig_tbl = pq.read_table(forged_rel2 / 'url_state.parquet')
        forged_rows = [
            dict(r, capture_reason='no_satisfying_recovery') if r['requested_url'] == broken_url else r
            for r in orig_tbl.to_pylist()
        ]
        pq.write_table(pa.Table.from_pylist(forged_rows, schema=orig_tbl.schema), forged_rel2 / 'url_state.parquet')
        mf = json.loads((forged_rel2 / 'manifest.json').read_bytes())
        for f_entry in mf['files']:
            if f_entry['name'] == 'url_state.parquet':
                raw_u = (forged_rel2 / 'url_state.parquet').read_bytes()
                f_entry.update(sha256=sha256(raw_u).hexdigest(), md5=md5(raw_u).hexdigest(), size=len(raw_u))
        (forged_rel2 / 'manifest.json').write_text(json.dumps(mf))

        with pytest.raises(ValueError, match='capture_reason is not implied by verified body qualifications'):
            require_release_gates(
                rel1_dir, forged_rel2, None, report_path=tmp_path / 'forged-gate.json',
                automatic=lambda rep: automatic_causes(
                    rep, rel1_dir, forged_rel2, engine=native,
                    captures=res_daily2['model']['captures'],
                    live_receipt_keys=set(res_daily1['receipt_keys']),
                    read_receipt=lambda k: r2.objects[k],
                    work=tmp_path / 'forged-auto',
                    candidate_receipt_keys=set(res_daily2['receipt_keys']),
                    qualification_files=res_daily2['model']['qualification_files'],
                ),
            )


def test_standalone_body_qualifications_pin_publishes_reuses_live_input_and_passes_maintenance(tmp_path):
    """Review 7c: standalone body_qualifications pin computes identical input_digest across
    run_publish, publish_candidate, matching_live_input, input_unchanged skip, and maintain_releases."""
    from datetime import datetime, timezone
    import io
    from pypdf import PdfWriter
    from archive_job_fixture import real_model_spec
    from congress_api.retention.qualification_facts import build_qualification_fact
    from congress_shared.custody import verify_local_file
    from corpus_recovery.qualification import qualify
    from docspec_client.client import NativeDatasets
    from test_archive_controller import Runtime
    from test_archive_publish import Store
    from viewer_publication.archive_controller import run_publish
    from viewer_publication.archive_maintenance import ArchiveMaintenanceStore, maintain_releases
    from viewer_publication.archive_model_job import load_spec
    from viewer_publication.archive_publish import NativeArchiveStore, matching_live_input

    seed_root = tmp_path / 'seed'
    seed_root.mkdir()
    model, _, _ = real_model_spec(seed_root)
    bad_file = tmp_path / 'standalone-bad.pdf'
    bad_file.write_bytes(b'%PDF-1.7\ntruncated')
    bad_rec = qualify(verify_local_file(bad_file), tmp_path / 'qcache')
    q_pin_a = tmp_path / 'standalone-quals-a.jsonl'
    q_pin_a.write_text(json.dumps(build_qualification_fact(
        bad_rec, requested_url='https://fixture.test/standalone.pdf', url='https://fixture.test/standalone.pdf',
        receipt_key='receipts/documents/2026-10-27/slice.jsonl.gz', retrieved_at='2026-10-27T12:00:00Z', http_status=200,
    )) + '\n')
    model['body_qualifications'] = dict(path=str(q_pin_a), **file_pin(q_pin_a))
    spec_a_path = tmp_path / 'spec-a.json'
    spec_a_path.write_text(json.dumps(model))
    loaded_a = load_spec(spec_a_path)

    class _MaintStore(Store):
        def list_objects_v2(self, *, Bucket, Prefix='', **kwargs):
            now = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
            return dict(
                Contents=[dict(Key=k, LastModified=now, Size=len(self.objects[k])) for k in sorted(self.objects) if k.startswith(Prefix)],
                IsTruncated=False,
            )

    store = _MaintStore()
    probe = lambda **ctx: dict(status='passed', releaseId=ctx['release_id'], targets='owner-approved')

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as native:
        # 1. Initial publish with standalone body_qualifications pin succeeds!
        pub_a = run_publish(
            dict(loaded_a, output=str(tmp_path / 'out-a'), scratch=str(tmp_path / 'scratch-a')),
            first_release=True, client=store, engine=Runtime(native, store), bucket='derived-fixture',
            work=tmp_path / 'pub-a', receipt_keys=['receipts/documents/2026-10-27/slice.jsonl.gz'],
            provenance=[], run={'id': 'standalone-1'}, public_origin='https://archive.fixture.test',
            contract=probe, canary=probe,
        )
        assert pub_a['status'] == 'published'

        # 2. matching_live_input recomputes identical digest including extra_pins!
        lookup_store = NativeArchiveStore(client=store, engine=Runtime(native, store), bucket='derived-fixture', work=tmp_path / 'lookup')
        found = matching_live_input(lookup_store, release_id=pub_a['release_id'], digest=pub_a['input_digest'])
        assert found is not None and found['snapshots']['body_qualifications'] == {'sha256': loaded_a['body_qualifications']['sha256'], 'size': loaded_a['body_qualifications']['size']}

        # 3. Repeating with identical body_qualifications pin returns input_unchanged!
        pub_same = run_publish(
            dict(loaded_a, output=str(tmp_path / 'out-same'), scratch=str(tmp_path / 'scratch-same')),
            client=store, engine=Runtime(native, store), bucket='derived-fixture',
            work=tmp_path / 'pub-same', receipt_keys=['receipts/documents/2026-10-27/slice.jsonl.gz'],
            provenance=[], run={'id': 'standalone-2'}, public_origin='https://archive.fixture.test',
            contract=probe, canary=probe,
        )
        assert pub_same['status'] == 'input_unchanged'

        # 4. Changing ONLY the standalone body_qualifications pin produces a new input_digest (not skipped)!
        good_writer = PdfWriter()
        good_writer.add_blank_page(width=72, height=72)
        good_buf = io.BytesIO()
        good_writer.write(good_buf)
        good_file = tmp_path / 'standalone-good.pdf'
        good_file.write_bytes(good_buf.getvalue())
        good_rec = qualify(verify_local_file(good_file), tmp_path / 'qcache')
        q_pin_b = tmp_path / 'standalone-quals-b.jsonl'
        q_pin_b.write_text(json.dumps(build_qualification_fact(
            good_rec, requested_url='https://fixture.test/standalone.pdf', url='https://fixture.test/standalone.pdf',
            receipt_key='receipts/documents/2026-10-27/slice.jsonl.gz', retrieved_at='2026-10-27T12:00:00Z', http_status=200,
        )) + '\n')
        model_b = dict(model, body_qualifications=dict(path=str(q_pin_b), **file_pin(q_pin_b)))
        spec_b_path = tmp_path / 'spec-b.json'
        spec_b_path.write_text(json.dumps(model_b))
        loaded_b = load_spec(spec_b_path)
        pub_b = run_publish(
            dict(loaded_b, output=str(tmp_path / 'out-b'), scratch=str(tmp_path / 'scratch-b')),
            client=store, engine=Runtime(native, store), bucket='derived-fixture',
            work=tmp_path / 'pub-b', receipt_keys=['receipts/documents/2026-10-27/slice.jsonl.gz'],
            provenance=[], run={'id': 'standalone-3'}, public_origin='https://archive.fixture.test',
            contract=probe, canary=probe,
        )
        assert pub_b['input_digest']!=pub_a['input_digest']
        assert pub_b['status'] in ('published','release_unchanged')

        # 5. maintain_releases validates kept input records carrying snapshots['body_qualifications'] cleanly!
        maint=maintain_releases(
            ArchiveMaintenanceStore(client=store,bucket='derived-fixture'),
            now=datetime(2026,11,5,12,tzinfo=timezone.utc),
        )
        assert maint['status']=='planned'
        assert pub_a['input_digest'] in {r['input_digest'] for r in maint['kept_inputs']}


def test_daily_budget_refuses_before_raw_inventory_or_cache_effects(tmp_path):
    from congress_api.retention.body_store import BodyStore,R2Adapter
    from viewer_publication.archive_publish_job import produce_daily_inputs
    class NeverStorage:
        def get_paginator(self,*_):raise AssertionError('Raw LIST before budget admission')
    class NeverNative:
        remote=None
        def run_job(self,*_,log=None):raise AssertionError('Native work before budget admission')
    daily=dict(work=str(tmp_path/'daily'),decided_at='2026-10-28T12:00:00Z',catalog_root=str(tmp_path/'catalog'),
        tables={name:dict(namespace=['archive'],name=name) for name in ['captures','readings','filename_readings']},
        receipt_inventory=[],body_inventory=str(tmp_path/'unopened.parquet'),local_root=str(tmp_path/'raw'),
        max_work_items=0,provenance={kind:[] for kind in ['recoveries','reviews','unreadable']})
    with pytest.raises(ValueError,match='max_work_items'):
        produce_daily_inputs(model_spec(tmp_path),daily,engine=NeverNative(),raw_store=BodyStore(R2Adapter(NeverStorage(),'bucket')))
    assert not (tmp_path/'daily-provenance').exists() and not (tmp_path/'daily').exists()


def test_daily_snapshot_supplies_custody_for_new_acknowledged_decisions(tmp_path):
    from congress_api.retention.body_store import BodyStore,LocalAdapter
    from congress_api.retention.provenance import import_unreadable,imported_unreadable_provenance
    from congress_api.retention.provenance_inventory import provenance_inventory
    store=BodyStore(LocalAdapter(tmp_path/'durable'))
    snapshot=provenance_inventory(store,work=tmp_path/'snapshot')
    decisions=tmp_path/'decision.jsonl'
    decisions.write_text(json.dumps(dict(id='d'*64,body_sha256='b'*64,parser='html',parser_version='v1',
        reason='timeout',decided_by='readings',decided_at='2026-10-28T12:00:00Z',supersedes=None))+'\n')
    imported=import_unreadable(store,decisions,decided_at='2026-10-28T12:00:00Z')
    public,custody=imported_unreadable_provenance(imported,store,decisions)
    assert snapshot.rows()==[public]
    assert snapshot.verified()=={public['path']:custody}
    snapshot.verified()[public['path']].require(public['path'])


def test_default_plan_never_opens_runtime_targets_or_data_or_creates_work(tmp_path,capsys):
    value=publish_spec(tmp_path)
    Path(value['targets']['path']).unlink()
    assert invoke(tmp_path,value)==0
    result=json.loads(capsys.readouterr().out)
    assert result['status']=='planned' and result['executed'] is False
    assert result['model_spec']==value['model_spec']
    assert not Path(value['work']).exists()
    assert not (tmp_path/'model').exists() and not (tmp_path/'release').exists()
    assert not (tmp_path/'unopened-runtime.json').exists()


@pytest.mark.parametrize('change,match',[
    ('unknown','unknown'),('version','version 1'),('http','HTTPS'),('origin_path','origin'),
    ('pin','SHA-256'),('receipt','receipt'),('provenance','provenance'),('run','run metadata'),
    ('work_overlap','separate'),('command','unknown'),
])
def test_strict_spec_refuses_before_effects(tmp_path,capsys,change,match):
    value=publish_spec(tmp_path)
    if change=='unknown':value['extra']=True
    elif change=='version':value['version']=True
    elif change=='http':value['public_origin']='http://archive.fixture.test'
    elif change=='origin_path':value['public_origin']='https://archive.fixture.test/nested'
    elif change=='pin':value['model_spec']['sha256']='bad'
    elif change=='receipt':value['receipt_keys']=['other/unsafe']
    elif change=='provenance':value['provenance']=[dict(key='provenance/reviews/test.jsonl',etag='')]
    elif change=='run':value['run']={}
    elif change=='work_overlap':value['work']=str(tmp_path/'model')
    elif change=='command':value['contract_command']=['echo','passed']
    with pytest.raises(SystemExit) as error:invoke(tmp_path,value,'--execute')
    assert error.value.code==2 and match in capsys.readouterr().err
    assert not (tmp_path/'publish').exists()


@pytest.mark.parametrize('status',['pending','backfill_required','raw_custody_required','producer_unrecorded','running'])
def test_a_daily_stop_exits_nonzero_so_the_nightly_records_it(tmp_path,capsys,monkeypatch,status):
    from viewer_publication import archive_publish_job
    monkeypatch.setattr(archive_publish_job,'load_spec',lambda path:{})
    monkeypatch.setattr(archive_publish_job,'execute',lambda spec:dict(status=status,daily=dict(status=status)))
    assert archive_publish_job.main(['--spec',str(tmp_path/'unread.json'),'--execute'])==2
    assert json.loads(capsys.readouterr().out)['status']==status


@pytest.mark.parametrize('result,code',[
    (dict(status='published',daily=dict(status='completed')),0),
    (dict(status='published'),0),
])
def test_a_completed_daily_or_no_daily_exits_zero(tmp_path,capsys,monkeypatch,result,code):
    from viewer_publication import archive_publish_job
    monkeypatch.setattr(archive_publish_job,'load_spec',lambda path:{})
    monkeypatch.setattr(archive_publish_job,'execute',lambda spec:result)
    assert archive_publish_job.main(['--spec',str(tmp_path/'unread.json'),'--execute'])==code


@pytest.mark.parametrize('which',['publisher','model'])
def test_blocked_jobs_refuse_without_runtime(tmp_path,capsys,which):
    value=publish_spec(tmp_path)
    if which=='publisher':value=dict(status='blocked',reason='Owner target binding pending')
    else:
        path=Path(value['model_spec']['path']);path.write_text(json.dumps(dict(status='blocked',reason='Owner model binding pending')))
        value['model_spec']=dict(path=str(path),**file_pin(path))
    assert invoke(tmp_path,value,'--execute')==2
    assert json.loads(capsys.readouterr().out)['status']=='blocked'
    assert not (tmp_path/'publish').exists()


@pytest.mark.parametrize('change,match',[
    ('model_pin','checksum mismatch'),('target_pin','checksum mismatch'),('pending','owner-approved'),
    ('invalid_ceiling','owner-approved'),('existing_work','fresh'),('missing_dist','site_dist'),
])
def test_execute_checks_local_pins_targets_and_work_before_runtime(tmp_path,capsys,change,match):
    value=publish_spec(tmp_path)
    if change=='model_pin':Path(value['model_spec']['path']).write_text('{}')
    elif change=='target_pin':Path(value['targets']['path']).write_text('{}')
    elif change in {'pending','invalid_ceiling'}:
        path=Path(value['targets']['path']);targets=json.loads(path.read_text())
        if change=='pending':targets['status']='owner-gated'
        else:targets['ceilings']['heapBytes']=0
        path.write_text(json.dumps(targets));value['targets']=dict(path=str(path),**file_pin(path))
    elif change=='existing_work':Path(value['work']).mkdir()
    elif change=='missing_dist':Path(value['site_dist']).rmdir()
    with pytest.raises(SystemExit) as error:invoke(tmp_path,value,'--execute')
    assert error.value.code==2 and match in capsys.readouterr().err
    assert not (tmp_path/'model').exists() and not (tmp_path/'release').exists()


def test_execute_requires_remote_before_storage_connection(tmp_path,capsys):
    value=publish_spec(tmp_path);path=Path(value['model_spec']['path'])
    model=json.loads(path.read_text());model['engine_config']=os.environ['DOCSPEC_JOB_CONFIG']
    path.write_text(json.dumps(model));value['model_spec']=dict(path=str(path),**file_pin(path))
    with pytest.raises(SystemExit) as error:invoke(tmp_path,value,'--execute')
    assert error.value.code==2 and 'remote native engine' in capsys.readouterr().err
    assert not Path(value['work']).exists()


def test_fixed_site_probe_arguments_use_one_publisher_and_declared_paths(tmp_path):
    from viewer_publication.archive_publish_job import load_spec,probe_commands
    value=publish_spec(tmp_path);path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    spec=load_spec(path);candidate=tmp_path/'release';release='a'*64
    commands=probe_commands(spec,release=candidate,release_id=release,probe_selectors=dict(saved_row=7,link_key='0123456789abcdef'))
    assert commands['contract']==['npm','run','contract:archive','--','--release',str(candidate),
        '--next-release',value['contract_next_release'],'--dist',value['site_dist'],'--targets',value['targets']['path'],
        '--output',str(tmp_path/'publish/contract.json'),'--link-key','0123456789abcdef']
    assert commands['canary']==['npm','run','canary:archive','--','--pointer','https://archive.fixture.test/viewer-publications/manifest.json',
        '--release',release,'--raw','https://archive.fixture.test/','--targets',value['targets']['path'],
        '--output',str(tmp_path/'publish/canary.json'),'--saved-row','7']


def remote_config(tmp_path,*,endpoint=None,owned_prefix=None):
    path=tmp_path/'public-remote.json'
    path.write_text(json.dumps(dict(owned_prefix=owned_prefix or 's3://derived-fixture/__r2_data_catalog/ct-archive-v2',
        properties={'s3.endpoint':endpoint or 'https://'+'a'*32+'.r2.cloudflarestorage.com','s3.region':'auto',
                    'uri':'https://catalog.cloudflarestorage.com/'+'a'*32+'/derived-fixture',
                    'warehouse':'a'*32+'_derived-fixture','docspec.namespace-generation':'00000000-0000-4000-8000-000000000001'},
        secret_env={'token':'DOCSPEC_CATALOG_TOKEN','s3.access-key-id':'DOCSPEC_R2_ACCESS','s3.secret-access-key':'DOCSPEC_R2_SECRET'})))
    return path


@pytest.mark.parametrize('endpoint,prefix',[
    ('https://different-provider.test',None),('http://'+'a'*32+'.r2.cloudflarestorage.com',None),
    ('https://'+'a'*32+'.r2.cloudflarestorage.com/other-account',None),
    (None,'s3://other-bucket/viewer-publications'),(None,'s3://derived-fixture/other-namespace'),
    (None,'s3://derived-fixture/viewer-publications-other'),
])
def test_destination_refuses_provider_bucket_or_namespace_before_any_native_or_sdk_call(tmp_path,endpoint,prefix):
    from viewer_publication.archive_publish_job import execute,load_spec
    value=publish_spec(tmp_path);path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    remote=remote_config(tmp_path,endpoint=endpoint,owned_prefix=prefix);events=[]
    runtime=tmp_path/'public-runtime.json';runtime.write_text(json.dumps(dict(version=1,binary='/unopened/binary',
        workspace=str(tmp_path/'workspace'),remote=str(remote),credentials='/unopened/credentials.json')))
    modelpath=Path(value['model_spec']['path']);model=json.loads(modelpath.read_text());model['engine_config']=str(runtime)
    modelpath.write_text(json.dumps(model));value['model_spec']=dict(path=str(modelpath),**file_pin(modelpath));path.write_text(json.dumps(value))
    class Runtime:
        def __init__(self):self.remote=remote
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def verify_runtime(self):events.append('native');raise AssertionError('Must refuse before native activity')
    def storage_factory(**kwargs):events.append('sdk');raise AssertionError('Must refuse before SDK activity')
    with pytest.raises(ValueError,match='destination'):
        execute(load_spec(path),runtime_factory=lambda _:Runtime(),storage_factory=storage_factory)
    assert events==[] and not Path(value['work']).exists()


def test_metadata_first_probe_selectors_are_required_and_not_daily_owner_options(tmp_path):
    from viewer_publication.archive_publish_job import load_spec,probe_commands
    value=publish_spec(tmp_path);path=tmp_path/'publish.json';path.write_text(json.dumps(value));spec=load_spec(path)
    # Native metadata selects a saved row beyond metadata-only rows at the start.
    selectors=dict(saved_row=7,link_key='0123456789abcdef')
    commands=probe_commands(spec,release=tmp_path/'release',release_id='a'*64,probe_selectors=selectors)
    assert commands['contract'][-2:]==['--link-key',selectors['link_key']]
    assert commands['canary'][-2:]==['--saved-row','7']
    for invalid in [None,{},dict(saved_row=True,link_key='0'*16),dict(saved_row=-1,link_key='0'*16),
                    dict(saved_row=1,link_key='ABCDEF0123456789'),dict(saved_row=1,link_key='0'*15),
                    dict(saved_row=1,link_key='0'*16,extra=True)]:
        with pytest.raises(ValueError,match='probe selectors'):
            probe_commands(spec,release=tmp_path/'release',release_id='a'*64,probe_selectors=invalid)


def END_TO_END_PASSED(command,**kwargs):
    """The gate's fixed command, recorded; test_release_end_to_end.py runs it in this lane."""
    assert command[1:4]==['scripts/dev.py','test','production-offline'] and kwargs['check'] is True


@pytest.fixture
def producers_recorded(monkeypatch):
    """These fixtures stage captures before cluster e1's mapping_version column exists, so gate 5
    is recorded here instead of run; test_producer_proof.py runs it on real rows, and
    test_execute_refuses_captures_without_a_producer_version proves execute calls it."""
    import viewer_publication.producer_proof as module
    calls=[]
    monkeypatch.setattr(module,'require_producers',lambda model,**kw:calls.append(sorted(k for k in model if model.get(k) is not None)))
    return calls


@pytest.mark.parametrize('targets',['measured','deferred'])
def test_execute_binds_matching_destination_and_records_actual_native_probe_commands(tmp_path,capfd,targets,producers_recorded):
    from docspec_client.client import NativeDatasets
    from viewer_publication.archive_publish_job import execute,load_spec
    from archive_job_fixture import real_model_spec
    from test_archive_controller import Runtime as NativeTransport
    from test_archive_publish import Store
    value=publish_spec(tmp_path,deferred=targets=='deferred');model,_,_=real_model_spec(tmp_path)
    path=Path(value['model_spec']['path']);path.write_text(json.dumps(model));value['model_spec']=dict(path=str(path),**file_pin(path))
    specpath=tmp_path/'publish.json';specpath.write_text(json.dumps(value));spec=load_spec(specpath)
    remote=remote_config(tmp_path);store=Store();events=[];commands=[];configs=[]
    runtime=tmp_path/'public-runtime.json';settings=json.loads(Path(os.environ['DOCSPEC_JOB_CONFIG']).read_text())
    # Fake transport owns its credentials; these public references are never opened.
    original=Path(os.environ['DOCSPEC_JOB_CONFIG']).parent
    for field in ['binary','limits','workspace']:
        if field in settings:settings[field]=str((original/settings[field]).resolve())
    settings.update(remote=str(remote),credentials='/unopened/fake-credentials.json')
    runtime.write_text(json.dumps(settings));model['engine_config']=str(runtime)
    Path(value['model_spec']['path']).write_text(json.dumps(model))
    value['model_spec']=dict(path=value['model_spec']['path'],**file_pin(value['model_spec']['path']))
    value['receipt_keys']=['receipts/documents/2026-10-27/slice.jsonl.gz']
    value['first_release']=True  # an empty store: the explicit, recorded bootstrap
    specpath.write_text(json.dumps(value));spec=load_spec(specpath)
    class Runtime(NativeTransport):
        def __init__(self,native,configuration):super().__init__(native,store);self.remote=Path(configuration['remote'])
        def __enter__(self):return self
        def __exit__(self,*_):self.native.close()
        def verify_runtime(self):events.append('qualified');return self.native.verify_runtime()
    def runtime_factory(path):
        configuration=json.loads(Path(path).read_text());configs.append(configuration)
        return Runtime(NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),configuration)
    def storage_factory(**kwargs):
        assert events and events[0]=='qualified'
        assert kwargs==dict(bucket='derived-fixture',endpoint_url='https://'+'a'*32+'.r2.cloudflarestorage.com',retries={'total_max_attempts':1})
        events.append('sdk');return store
    def process_runner(command,**kwargs):
        assert command[:3] in [['npm','run','contract:archive'],['npm','run','canary:archive']]
        assert kwargs['check'] is True and kwargs['cwd'].name=='site'
        commands.append(command)
        # External browser execution is recorded; native model and publisher remain actual.
        manifest=json.loads((Path(model['output'])/'manifest.json').read_text())
        output=Path(command[command.index('--output')+1])
        output.write_text(json.dumps(dict(status='passed',releaseId=manifest['release_id'],
            targets='deferred' if targets=='deferred' else 'owner-approved')))
    result=execute(spec,runtime_factory=runtime_factory,storage_factory=storage_factory,process_runner=process_runner,end_to_end_runner=END_TO_END_PASSED)
    assert result['status']=='published' and len(commands)==2 and events.index('sdk')>events.index('qualified')
    assert producers_recorded and 'captures' in producers_recorded[0]
    native=json.loads((Path(model['scratch'])/'result.json').read_text())
    selectors=next(query['data'][0] for query in native['queries'] if query['name']=='probe_selectors')
    assert commands[0][-2:]==['--link-key',selectors['link_key']]
    assert commands[1][-2:]==['--saved-row',str(selectors['saved_row'])]
    assert spec['provenance']==value['provenance']
    assert len(configs)==2 and configs[0]['remote']!=configs[1]['remote']
    assert all(configs[0][name]==configs[1][name] for name in ['binary','limits','binary_sha256','source_revision'])
    assert not Path(configs[1]['remote']).exists()  # Owned startup metadata was cleaned up.
    # The release's input record names how site timing stood when it was published.
    records=[json.loads(body) for key,body in store.objects.items() if '/inputs/' in key and key.endswith('.json')]
    assert len(records)==1
    recorded=records[0]['run']['site_targets']
    if targets=='deferred':
        assert recorded==dict(status='deferred',timing='unverified',**DEFERRAL_FIELDS)
        assert 'timing is unverified for this release' in capfd.readouterr().err
    else:
        assert recorded==dict(status='owner-approved',basis='real-device',measured_release_id=None,timing='verified')
    # The candidate folder says which runtime file, binary and limits built its model (ct-64t4).
    from archive_job_fixture import runtime_ran
    for name in ('model-intent.json','completed-model.json'):
        assert json.loads((Path(value['work'])/name).read_text())['engine_runtime']==runtime_ran(runtime)


@pytest.mark.parametrize('change',['catalog_account','catalog_bucket','warehouse','namespace','inline_secret','endpoint_override'])
def test_destination_description_cannot_select_another_account_or_persist_secrets(tmp_path,change):
    from viewer_publication.archive_publish_job import publication_configuration
    path=remote_config(tmp_path);remote=json.loads(path.read_text())
    if change=='catalog_account':remote['properties']['uri']='https://catalog.cloudflarestorage.com/'+'b'*32+'/derived-fixture'
    elif change=='catalog_bucket':remote['properties']['uri']='https://catalog.cloudflarestorage.com/'+'a'*32+'/other-bucket'
    elif change=='warehouse':remote['properties']['warehouse']='a'*32+'_other-bucket'
    elif change=='namespace':remote['properties']['docspec.namespace-generation']=''
    elif change=='inline_secret':remote['properties']['token']='synthetic-inline-secret'
    elif change=='endpoint_override':remote['secret_env']['s3.endpoint']='DOCSPEC_ENDPOINT'
    path.write_text(json.dumps(remote));runtime=tmp_path/'runtime.json'
    runtime.write_text(json.dumps(dict(version=1,remote=str(path))))
    with pytest.raises(ValueError,match='destination'):publication_configuration(runtime,bucket='derived-fixture')


def test_shared_native_probe_skips_empty_hidden_and_unreadable_saved_bodies(tmp_path):
    from docspec_client.client import NativeDatasets
    from congress_api.retention.provenance import run_job
    from viewer_publication.archive_model import probe_selectors_query
    details="""SELECT list_row,decode(repeat('01',32),'hex') AS saved_body,
        decode('0123456789abcdef','hex') AS link_key,hidden,saved_suffix,saved_bytes
        FROM (VALUES (0,false,'',0),(1,true,'',1),(2,false,'.gz',1125899906842624),
            (3,false,'.gz',20),(4,false,'',30)) AS t(list_row,hidden,saved_suffix,saved_bytes)"""
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        reports=run_job(tmp_path,engine,inputs=[],steps=[dict(name='details',sql=details)],
            outputs=[],queries=[probe_selectors_query()])
    assert reports['probe_selectors']==[dict(saved_row=3,link_key='0123456789abcdef')]


@pytest.mark.parametrize('change',['missing','not_json','no_ticket','bad_ticket','no_date','bad_date','not_owner',
    'empty_reason','ceilings','extra_field'])
def test_only_a_recorded_owner_deferral_stands_in_for_targets(tmp_path,change):
    from viewer_publication.archive_publish_job import load_spec,execute
    value=publish_spec(tmp_path,deferred=True);target=Path(value['targets']['path']);targets=json.loads(target.read_text())
    if change=='no_ticket':del targets['restores_gate']
    elif change=='bad_ticket':targets['restores_gate']='later'
    elif change=='no_date':del targets['decided_on']
    elif change=='bad_date':targets['decided_on']='2026-13-45'
    elif change=='not_owner':targets['decided_by']='agent'
    elif change=='empty_reason':targets['reason']=' '
    elif change=='ceilings':targets['ceilings']=dict(startupMs=1,searchMs=1,detailMs=1,heapBytes=1)
    elif change=='extra_field':targets['note']='skip'
    target.write_text('{deferred' if change=='not_json' else json.dumps(targets))
    value['targets']=dict(path=str(target),**file_pin(target))
    if change=='missing':target.unlink()
    path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    def never(*args,**kwargs):pytest.fail('An unrecorded deferral reached runtime or SDK')
    with pytest.raises((ValueError,OSError),match='targets|No such file|Expecting'):
        execute(load_spec(path),runtime_factory=never,storage_factory=never)
    assert not Path(value['work']).exists()


@pytest.mark.parametrize('status',['measured','provisional-emulated','owner-gated'])
def test_raw_startup_refuses_unqualified_or_unmeasured_targets_before_sdk(tmp_path,status):
    from viewer_publication.archive_publish_job import load_spec,execute
    value=publish_spec(tmp_path);target=Path(value['targets']['path']);targets=json.loads(target.read_text())
    targets.update(status=status,basis='emulated' if status=='provisional-emulated' else 'unknown')
    target.write_text(json.dumps(targets));value['targets']=dict(path=str(target),**file_pin(target))
    path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    def never(*args,**kwargs):pytest.fail('Unqualified raw targets reached runtime or SDK')
    with pytest.raises(ValueError,match='targets'):
        execute(load_spec(path),runtime_factory=never,storage_factory=never)
    assert not Path(value['work']).exists()


def select_fixture_release(tmp_path,store,directory,documents,previous=None):
    """A real release in the fake bucket, selected by the live pointer."""
    from test_archive_publish import encoded,real_release
    base,manifest=real_release(tmp_path/directory,documents,retired=[])
    for name in [item['name'] for item in manifest['files']]+['manifest.json']:
        store.objects['viewer-publications/releases/'+manifest['release_id']+'/'+name]=(base['release']/name).read_bytes()
    store.objects['viewer-publications/manifest.json']=encoded(dict(release_id=manifest['release_id'],previous_release_id=previous))


@pytest.mark.parametrize('outcome',[
    'completed','pending','backfill_required','nightly-resume','nightly-changed','nightly-refused',
    'nightly-corrupt','nightly-corrupt-input','nightly-corrupt-status','nightly-corrupt-identity',
    'nightly-corrupt-etag','nightly-pointer-moved','nightly-reconcile-new','hosted-kept','hosted-new-receipts',
])
def test_actual_execute_daily_path_publishes_only_completed_work(tmp_path,outcome,producers_recorded,monkeypatch):
    """Only external catalog storage, SDK and browser execution are adapted."""
    from copy import deepcopy
    import pyarrow.parquet as pq
    from test_daily_producers import native_fixture
    from docspec_client.client import NativeDatasets
    from congress_api.lake import daily as daily_module,tables
    # A commit gate 5 accepts: a second night's preflight judges the first night's records (ct-medh).
    head=subprocess.run(['git','rev-parse','HEAD'],check=True,capture_output=True,text=True).stdout.strip()
    monkeypatch.setattr(daily_module,'writer_identity',lambda root,job:dict(job=job,commit=head,lockfile_digest='d'*64))
    from test_archive_publish import Store,Native
    from viewer_publication.archive_publish_job import load_spec,execute
    nightly=outcome.startswith('nightly-');hosted=outcome.startswith('hosted-')
    count=2 if outcome in {'backfill_required','hosted-new-receipts'} or nightly else 1
    payloads=[f'%PDF-1.7\n% Authored startup report {i}\n%%EOF\n'.encode()
              for i in range(count)] if outcome=='completed' or nightly or hosted else None
    raw=tmp_path/'producer';raw.mkdir()
    daily,initial,raw_store=native_fixture(raw,count,payloads=payloads)
    try:heads=tables.resolve_tables(engine=initial,work=tmp_path/'heads',catalog_root=daily['catalog_root'],tables=daily['tables'])
    finally:initial.close()
    catalog=daily['catalog_root'];daily['catalog_root']=None
    receipt_objects={}
    if nightly:
        from test_daily_receipt_discovery import Bucket
        receipt_objects={row['key']:Path(row['path']).read_bytes() for row in daily['receipt_inventory']}
        receipt_bucket=Bucket(receipt_objects)
        daily.update(receipt_families=['documents'],receipt_inventory=[],max_work_items=1)
    if outcome=='pending':
        row=pq.read_table(daily['body_inventory']).to_pylist()[0]
        (Path(daily['local_root'])/row['relative_path']).unlink()
    elif outcome=='backfill_required':
        # Keep every receipt past the nightly cut so the readings budget itself refuses.
        daily['max_work_items']=1
        monkeypatch.setattr(daily_module,'_within_budget',lambda stage,selected,*a,**k:(list(selected),0))
    elif outcome=='hosted-new-receipts':
        daily['max_work_items']=1  # one receipt a run: the re-run's daily ingest admits the second
    value=publish_spec(tmp_path);remote=remote_config(tmp_path)
    runtime=tmp_path/'remote-runtime.json';settings=json.loads(Path(os.environ['DOCSPEC_JOB_CONFIG']).read_text())
    base=Path(os.environ['DOCSPEC_JOB_CONFIG']).parent
    for name in ['binary','limits','workspace']:
        if name in settings:settings[name]=str((base/settings[name]).resolve())
    settings.update(remote=str(remote),credentials='/unopened/fake-credentials.json')
    runtime.write_text(json.dumps(settings))
    from archive_job_fixture import versions
    parsers,filename_version=versions()
    model=dict(version=1,engine_config=str(runtime),output=str(tmp_path/'release'),scratch=str(tmp_path/'model'),
        parser_versions=parsers,catalog_version=filename_version,
        **{name:dict(kind='native_table',**head) for name,head in heads.items()})
    path=Path(value['model_spec']['path']);path.write_text(json.dumps(model));value['model_spec']=dict(path=str(path),**file_pin(path))
    path=tmp_path/'daily.json';path.write_text(json.dumps(daily))
    value.update(daily=dict(path=str(path),**file_pin(path)),receipt_keys=[],provenance=[],
        first_release=outcome not in {'nightly-refused','nightly-corrupt-etag','nightly-pointer-moved'} and not hosted)
    path=tmp_path/'publish.json';path.write_text(json.dumps(value));spec=load_spec(path)
    assert spec['_daily']['catalog_root'] is None
    class SDK(Store):
        def get_paginator(self,operation):
            from types import SimpleNamespace
            assert operation=='list_objects_v2'
            return SimpleNamespace(paginate=lambda **request:[self.list_objects_v2(**request)])
        def list_objects_v2(self,**request):
            if nightly and request['Prefix'].startswith('receipts/'):
                return receipt_bucket.list_objects_v2(**request)
            return super().list_objects_v2(**request)
        def get_object(self,*,Bucket,Key,IfMatch=None):
            if nightly and Key.startswith('receipts/'):
                self.events.append(('raw-get',Key))
                return receipt_bucket.get_object(Bucket=Bucket,Key=Key,IfMatch=IfMatch)
            return super().get_object(Bucket=Bucket,Key=Key)
    store=SDK();commands=[];catalog_calls=[]
    class Runtime:
        def __init__(self,configuration):
            self.native=NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
            self.remote=Path(configuration['remote']);self.upload=Native(store)
        def __enter__(self):return self
        def __exit__(self,*_):self.native.close()
        def __getattr__(self,name):return getattr(self.native,name)
        def create_file(self,request):return self.upload.create_file(request)
        def run_job(self,path,log=None):
            job=json.loads(Path(path).read_text())
            if not job.get('table_operations'):return self.native.run_job(path)
            # Simulate the external catalog with an owned native local catalog.
            # No SQL, schema, inputs, admission or result is changed.
            assert 'catalog_root' not in job
            routed=deepcopy(job);routed['catalog_root']=catalog
            assert {k:v for k,v in routed.items() if k!='catalog_root'}==job
            catalog_calls.append(job['table_operations'])
            target=Path(path).with_name('local-catalog-job.json');target.write_text(json.dumps(routed))
            return self.native.run_job(target)
    def runtime_factory(path):return Runtime(json.loads(Path(path).read_text()))
    def process_runner(command,**kwargs):
        assert (outcome=='completed' or nightly) and kwargs['check'] is True
        commands.append(command)
        release=Path(command[command.index('--release')+1])
        release_id=(json.loads((release/'manifest.json').read_text())['release_id']
                    if command[2]=='contract:archive' else str(release))

        Path(command[command.index('--output')+1]).write_text(json.dumps(
            dict(status='passed',releaseId=release_id,targets='owner-approved')))
    options=dict(runtime_factory=runtime_factory,storage_factory=lambda **_:store,
        process_runner=process_runner,end_to_end_runner=END_TO_END_PASSED)
    if nightly:
        _interrupt_nightly_wrapper(tmp_path,path,options,store,receipt_objects,outcome,monkeypatch)
        assert catalog_calls and producers_recorded
        return
    if hosted:
        _rerun_hosted_with_kept_candidate(tmp_path,spec,options,store,outcome,monkeypatch)
        return
    result=execute(spec,**options)
    assert catalog_calls and result['status']==('published' if outcome=='completed' else outcome)
    # Gate 5: each head the run moved has its record in the bucket, even when the run stopped.
    recorded={json.loads(body)['input'] for key,body in store.objects.items()
              if key.startswith('lake/producers/') and not key.startswith('lake/producers/owed/')}
    owed={json.loads(body)['input']:json.loads(body)['owed'] for key,body in store.objects.items()
          if key.startswith('lake/producers/owed/')}
    assert {name for name,state in owed.items() if state['status']=='recorded'}==recorded
    assert recorded==set(result['daily']['producers']) and 'captures' in recorded
    if outcome=='completed':
        assert len(commands)==2 and 'viewer-publications/manifest.json' in store.objects
        assert result['daily']['receipt_keys']==sorted(row['key'] for row in daily['receipt_inventory'])
        # ct-pz32: the published input record names the inputs no profile does, for the next night to compare.
        (kept,)=[json.loads(body) for key,body in store.objects.items() if re.fullmatch('viewer-publications/releases/[0-9a-f]{64}/inputs/[0-9a-f]{64}[.]json',key)]
        assert kept['unprofiled_inputs']==dict(producer_versions=result['daily']['currentversions'],
            job_pins=dict(model_spec=spec['model_spec']['sha256'],daily=spec['daily']['sha256'],producers={}))
        assert 'captures' in kept['unprofiled_inputs']['producer_versions']
    else:
        assert commands==[] and not Path(model['output']).exists() and not Path(model['scratch']).exists()
        assert not any(key.startswith('viewer-publications/') for key in store.objects)


def _rerun_hosted_with_kept_candidate(tmp_path,spec,options,store,outcome,monkeypatch):
    """ct-31qi: a gate stops a hosted run; its re-run gets only what the Actions cache carries, runs
    the daily ingest again and resumes the kept candidate exactly when the ingest found nothing new."""
    from archive_job_fixture import next_hosted_runner
    from viewer_publication import archive_controller,archive_publish_job
    from viewer_publication.archive_publish_job import execute,kept_candidate_paths
    select_fixture_release(tmp_path,store,'selected',['A'])
    live=store.objects['viewer-publications/manifest.json']
    calls=dict(builds=[],ingests=[])
    for module,name,counted in [(archive_controller,'build_prepared_release','builds'),
                                (archive_publish_job,'produce_daily_inputs','ingests')]:
        original=getattr(module,name)
        monkeypatch.setattr(module,name,lambda *args,original=original,counted=counted,**kwargs:
            calls[counted].append(True) or original(*args,**kwargs))
    kept=dict(spec,_keep_candidate=True);work=Path(spec['work']);model=spec['_model'];daily=Path(spec['_daily']['work'])
    checkpoints=[]
    for run in range(2):
        with pytest.raises(ValueError,match='no recorded cause'):execute(kept,**options)
        checkpoints.append(json.loads((work/'completed-model.json').read_text()))
        if run==0:
            next_hosted_runner(tmp_path/'actions-cache',kept=kept_candidate_paths(work,model),
                owned=[work,model['output'],model['scratch'],daily,daily.with_name(daily.name+'-provenance')])
    assert len(calls['ingests'])==2 and store.objects['viewer-publications/manifest.json']==live
    if outcome=='hosted-kept':
        assert len(calls['builds'])==1 and checkpoints[1]==checkpoints[0]
    else:
        assert len(calls['builds'])==2 and checkpoints[1]['identity']!=checkpoints[0]['identity']


def _interrupt_nightly_wrapper(tmp_path,spec_path,options,store,receipts,outcome,monkeypatch):
    """Run the scheduled wrapper and actual bound CLI with local external-service substitutes."""
    import importlib.util
    import fcntl
    import sys
    from types import SimpleNamespace
    from viewer_publication import archive_controller,archive_publish_job

    def load_script(name,path):
        binding=importlib.util.spec_from_file_location(name,path)
        module=importlib.util.module_from_spec(binding)
        binding.loader.exec_module(module)
        return module

    root=Path(__file__).resolve().parents[3]
    nightly=load_script('nightly_publish',root/'scripts/nightly_publish.py')
    runner=load_script('run_archive_job',root/'.github/scripts/run-archive-job.py')
    head=subprocess.run(['git','rev-parse','HEAD'],cwd=root,check=True,capture_output=True,text=True).stdout.strip()
    budgets=tmp_path/'disk-budgets.json'
    monkeypatch.setenv('ARCHIVE_DISK_BUDGETS',str(budgets))
    monkeypatch.setenv('RUNNER_TEMP',str(tmp_path/'runner-temp'))
    _,roots=nightly.DISK['job_roots']('publish',root/'model/jobs/publish.json',temp=tmp_path,
        nightly_work=tmp_path/'candidate')
    def allowance(names):
        return dict(revision=head,measurement='bounded test fixture; no production qualification',workload='fixture',
            filesystems=[dict(roots=list(names),peak_additional_bytes=1,headroom_bytes=15*2**30)])
    budgets.write_text(json.dumps(dict(version=1,operations={'setup':allowance(['fixture']),
        'publish-fresh':allowance(roots),'publish-resume':allowance(roots)})))
    monkeypatch.setattr(nightly,'main_checkout',lambda _:tmp_path)
    monkeypatch.setattr(nightly,'git',lambda *args,**_: head if args[0]=='rev-parse' else '')
    monkeypatch.setattr(nightly,'publish_env',lambda *args:dict(os.environ))
    monkeypatch.setattr(nightly,'setup_roots',lambda *args:dict(fixture=tmp_path))
    def run_once():
        directory=tmp_path/'.cache/archive-release/nightly';directory.mkdir(parents=True,exist_ok=True)
        with (directory/'lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return nightly.run(root,False,lock_fd=lock.fileno())
    execute=archive_publish_job.execute
    publication_results=[]
    def execute_bound(spec):
        outcome=execute(spec,**options)
        publication_results.append(outcome)
        return outcome
    monkeypatch.setattr(archive_publish_job,'execute',execute_bound)
    produce=archive_publish_job.produce_daily_inputs
    productions=[]
    def produce_once(*args,**kwargs):
        productions.append(True)
        return produce(*args,**kwargs)
    monkeypatch.setattr(archive_publish_job,'produce_daily_inputs',produce_once)
    build=archive_controller.build_prepared_release
    builds=[]
    def interrupt_after_export(prepared,**kwargs):
        manifest=build(prepared,**kwargs)
        result=prepared['scratch']/'result.json'
        builds.append(result)
        if len(builds)==1:
            # A structurally valid native result above the old wrapper's evidence-copy limit.
            raw=json.loads(result.read_text())
            result.write_text(json.dumps(dict(raw,padding='x'*7_300_000)))
            native=prepared['scratch']/'native';native.mkdir(exist_ok=True)
            (native/'interrupted-export.arrow').write_bytes(b'disposable native spill')
            raise OSError('injected interruption after completed export')
        return manifest
    monkeypatch.setattr(archive_controller,'build_prepared_release',interrupt_after_export)
    responses=[]
    def invoke_owner(command,**_):
        index=command.index('--spec')
        assert command[index-1]=='viewer_publication.archive_publish_job'
        assert command[index+2]=='--execute' and command[index+3]=='--nightly-work'
        args=command[index:]
        args[1]=str(spec_path)
        try:
            return SimpleNamespace(returncode=archive_publish_job.main(args))
        except SystemExit as error:
            return SimpleNamespace(returncode=error.code)
    monkeypatch.setattr(runner,'subprocess',SimpleNamespace(run=invoke_owner))
    def step(name,command,**_):
        if 'publish' not in command:
            return  # external dependency setup is outside this fixture
        monkeypatch.setattr(sys,'argv',[str(item) for item in command[2:]])
        code=runner.main()
        responses.append((name,code))
        if code:
            raise nightly.StepFailed(name,code)
        if outcome in {'nightly-resume','nightly-reconcile-new'} and len(responses)==2:
            raise nightly.StepFailed(name,9)  # lose the success acknowledgement after the pointer flip
    monkeypatch.setattr(nightly,'step',step)

    evidence=tmp_path/'.cache/archive-release/nightly'
    active=evidence/'candidate'
    pointer='viewer-publications/manifest.json'
    if outcome in {'nightly-refused','nightly-corrupt-etag','nightly-pointer-moved'}:
        select_fixture_release(tmp_path,store,'selected',['A'])
    selected=store.objects.get(pointer)
    assert run_once()==2 and store.objects.get(pointer)==selected
    assert not (active/'archive-publish/completed-model.json').exists()
    intent=json.loads((active/'archive-publish/model-intent.json').read_text())
    result=Path(intent['stage']['scratch'])/'result.json'
    assert not (result.parent/'native').exists()
    assert result.stat().st_size>nightly.EVIDENCE_MAX_BYTES
    pinned=file_pin(result)
    raw_reads=[event for event in store.events if event[0]=='raw-get']
    # Discovery inspected both receipts, but the oldest-first budget admitted one.
    assert {key for _,key in raw_reads}==receipts.keys() and len(receipts)==2
    summary=active/'archive-daily/daily-summary.json'
    daily=json.loads(summary.read_text())
    assert daily['receipt_keys']==[min(receipts)]

    if outcome.startswith('nightly-corrupt'):
        if outcome=='nightly-corrupt':
            daily['publication']['deferred']='0'*64
            summary.write_text(json.dumps(daily))
        elif outcome=='nightly-corrupt-status':
            summary.write_text(json.dumps(dict(daily,status='backfill_required')))
        elif outcome=='nightly-corrupt-etag':
            assert run_once()==2  # The comparison refuses and leaves a completed checkpoint.
            checkpoint=active/'archive-publish/completed-model.json'
            saved=json.loads(checkpoint.read_text())
            checkpoint.write_text(json.dumps(dict(saved,pointer_etag='"different"')))
        else:
            field='identity' if outcome=='nightly-corrupt-identity' else 'input_digest'
            intent[field]='0'*64
            (active/'archive-publish/model-intent.json').write_text(json.dumps(intent))
            if field=='input_digest':
                receipts['receipts/documents/2026-10-29/added.jsonl.gz']=next(iter(receipts.values()))
        assert run_once()==2
        assert len(productions)==len(builds)==1 and file_pin(result)==pinned
        assert store.objects.get(pointer)==selected
        assert not (active/'inputs-changed.json').exists()
        assert not list(evidence.glob('*/superseded-candidate*'))
        assert not list(evidence.glob('*/candidate-before-backfill*'))
        return

    if outcome=='nightly-refused':
        assert run_once()==2
        assert len(builds)==1 and file_pin(result)==pinned
        assert store.objects[pointer]==selected and ('put',pointer) not in store.events
        [gate]=active.glob('archive-publish/candidate-*/release-gate.json')
        assert json.loads(gate.read_text())['reasons']
        return

    if outcome=='nightly-pointer-moved':
        select_fixture_release(tmp_path,store,'external',['A','B'],json.loads(selected)['release_id'])
        store.etag='external-etag'
        moved=store.objects[pointer]
        assert run_once()==2  # The fresh candidate still needs reviewed causes.
        assert len(productions)==len(builds)==2 and store.objects[pointer]==moved
        [stale]=evidence.glob('*/superseded-candidate/inputs-changed.json')
        assert 'Selected release changed' in stale.read_text()
        return

    if outcome=='nightly-changed':
        receipts['receipts/documents/2026-10-29/added.jsonl.gz']=next(iter(receipts.values()))
        assert run_once()==0 and pointer in store.objects
        assert len(builds)==2 and not active.exists()
        [stale]=evidence.glob('*/superseded-candidate/inputs-changed.json')
        assert 'receipt selection changed' in stale.read_text()
        assert file_pin(stale.parent/'archive-model/result.json')==pinned
        return

    assert run_once()==9
    assert file_pin(result)==pinned and pointer in store.objects
    selected=store.objects[pointer]
    if outcome=='nightly-reconcile-new':
        receipts['receipts/documents/2026-10-29/added.jsonl.gz']=next(iter(receipts.values()))
    assert run_once()==0
    assert publication_results[-1]['live_release_basis']=='selected_pointer_reconciled'
    assert publication_results[-1]['status']=='release_unchanged'
    durable=json.loads(store.objects['viewer-publications/status.json'])
    assert durable['live_release_basis']=='selected_pointer_reconciled'
    assert len(productions)==1
    assert len(builds)==1 and not active.exists()
    assert [event for event in store.events if event[0]=='raw-get']==raw_reads
    assert store.objects[pointer]==selected and store.events.count(('put',pointer))==1
    [held]=evidence.glob('*/candidate/archive-model/result.json')
    assert file_pin(held)==pinned
    for gate in ('contract','canary'):
        [receipt]=held.parents[1].glob(f'archive-publish/probe-*/{gate}.json')
        assert json.loads(receipt.read_text())['status']=='passed'
    if outcome=='nightly-reconcile-new':
        # The next normal invocation still processes the newly available work.
        value=json.loads(spec_path.read_text())
        spec_path.write_text(json.dumps(dict(value,first_release=False)))
        assert run_once()==2  # This fixture has no reviewed cause record.
        assert len(productions)==len(builds)==2
        assert store.objects[pointer]==selected and store.events.count(('put',pointer))==1
        pending=json.loads((active/'archive-daily/daily-summary.json').read_text())
        assert set(pending['receipt_keys'])>set(daily['receipt_keys'])


def test_nightly_summary_carries_the_daily_status_and_html_backlog(tmp_path):
    # ct-hiec: a carried html_metadata backlog is visible beside daily_status, not only in the candidate.
    import runpy
    record_daily=runpy.run_path(str(Path(__file__).resolve().parents[3]/'scripts/nightly_publish.py'))['record_daily']
    report=tmp_path/'archive-daily/daily-summary.json'
    report.parent.mkdir()
    carried={'html_metadata':dict(bodies=3,stored_bytes=10,unknown_sizes=0,oldest_day='2026-11-08')}
    report.write_text(json.dumps(dict(status='completed',carried=carried)))
    summary={}
    record_daily(summary,tmp_path)
    assert summary=={'daily_status':'completed','daily_carried':carried}
    report.write_text(json.dumps(dict(status='completed',carried=None)))
    summary={}
    record_daily(summary,tmp_path)
    assert summary=={'daily_status':'completed'}


def test_nightly_interrupted_retirement_cannot_leave_an_active_checkpoint(tmp_path,monkeypatch):
    import runpy
    import shutil

    launcher=Path(__file__).resolve().parents[3]/'scripts/nightly_publish.py'
    archive_candidate=runpy.run_path(str(launcher))['archive_candidate']
    candidate=tmp_path/'candidate'
    checkpoint=candidate/'archive-publish/completed-model.json'
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text('{}')
    journal=candidate/'archive-publish/publication-assets.json'
    journal.write_bytes(b'{malformed upload journal')
    report=candidate/'archive-daily/daily-summary.json'
    report.parent.mkdir()
    report.write_text('{')  # The interrupted producer may also leave incomplete JSON.
    run=tmp_path/'run'
    run.mkdir()
    def interrupt(path):
        assert path==run/'candidate-retiring' and not candidate.exists()
        raise OSError('stopped during cleanup')
    monkeypatch.setattr(shutil,'rmtree',interrupt)
    with pytest.raises(OSError,match='stopped during cleanup'):
        archive_candidate(candidate,run/'candidate')
    assert not candidate.exists()
    assert (run/'candidate/archive-publish/completed-model.json').read_text()=='{}'
    assert (run/'candidate/archive-publish/publication-assets.json').read_bytes()==b'{malformed upload journal'
    assert (run/'candidate/archive-daily/daily-summary.json').read_text()=='{'


def test_nightly_lock_survives_a_dead_launcher(tmp_path):
    import sys
    import time

    launcher=Path(__file__).resolve().parents[3]/'scripts/nightly_publish.py'
    child=tmp_path/'.claude/worktrees/nightly/scripts/nightly_publish.py'
    child.parent.mkdir(parents=True)
    ready=tmp_path/'child-ready'
    stop=tmp_path/'child-stop'
    done=tmp_path/'child-done'
    child.write_text(f'''
import os, sys, time
from pathlib import Path
os.fstat(int(sys.argv[sys.argv.index('--lock-fd')+1]))
Path({str(ready)!r}).touch()
deadline=time.monotonic()+15
while not Path({str(stop)!r}).exists() and time.monotonic()<deadline:
    time.sleep(.02)
Path({str(done)!r}).touch()
''')
    launch=[sys.executable,'-c',f'''
import importlib.util
from pathlib import Path
binding=importlib.util.spec_from_file_location('nightly_publish',{str(launcher)!r})
nightly=importlib.util.module_from_spec(binding)
binding.loader.exec_module(nightly)
nightly.main_checkout=lambda _:Path({str(tmp_path)!r})
nightly.update_worktree=lambda *args,**kwargs:None
raise SystemExit(nightly.main([]))
''']
    first=subprocess.Popen(launch,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    def wait_for(path):
        deadline=time.monotonic()+5
        while not path.exists() and time.monotonic()<deadline:
            time.sleep(.02)
        assert path.exists()
    try:
        wait_for(ready)
        first.kill()
        first.wait(timeout=5)
        retry=subprocess.run(launch,capture_output=True,text=True,timeout=5)
        assert retry.returncode==3 and 'another run holds the lock' in retry.stderr
    finally:
        if first.poll() is None:
            first.kill()
            first.wait(timeout=5)
        stop.touch()
        if ready.exists():
            wait_for(done)


@pytest.mark.parametrize('change',['basis','profile','raw_runs','harness','median'])
def test_seed_target_metadata_uses_shared_validator_before_runtime(tmp_path,change):
    from viewer_publication.archive_publish_job import execute,load_spec,SITE
    value=publish_spec(tmp_path);target=Path(value['targets']['path'])
    script="""import {writeTargets,measurementProfiles} from './scripts/archive-targets.mjs';
const sample={releaseId:'ab'.repeat(32),startupMs:100,searchMs:20,detailMs:30,heapBytes:1000000,workerHeapBytes:100000};
const measurements=['phone','desktop'].map(kind=>({deviceClass:kind+'-profile',basis:'emulated',origin:{kind:'model'},harnessCommit:'cd'.repeat(20),profile:measurementProfiles[kind],samples:Array.from({length:5},()=>({...sample}))}));
await writeTargets({measurements,basis:'emulated',harnessCommit:'cd'.repeat(20),output:process.argv[1]});"""
    target.unlink()
    subprocess.run(['node','--input-type=module','-e',script,str(target)],cwd=SITE,check=True,capture_output=True,text=True)
    targets=json.loads(target.read_text())
    if change=='basis':targets['basis']='real-device'
    elif change=='profile':targets['profile']['phone']['cpuSlowdown']=1
    elif change=='raw_runs':targets['raw_runs']['phone'].pop()
    elif change=='harness':targets['harness_commit']='missing'
    else:targets['profile']['phone']['medians']['startupMs']=1
    target.write_text(json.dumps(targets));value['targets']=dict(path=str(target),**file_pin(target))
    path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    def never(*args,**kwargs):pytest.fail('Malformed shared target metadata reached runtime or SDK')
    with pytest.raises(ValueError,match='targets'):
        execute(load_spec(path),runtime_factory=never,storage_factory=never)
    assert not Path(value['work']).exists()


@pytest.mark.parametrize('invalid',[None,True,'short','AB'*32])
def test_expected_rebuild_identity_refuses_invalid_pins_before_effects(tmp_path,invalid):
    from viewer_publication.archive_publish_job import load_spec
    value=publish_spec(tmp_path);value['run']['expected_release_id']=invalid
    path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='expected.*release|Expected.*release'):load_spec(path)
    assert not Path(value['work']).exists()


def test_daily_handoff_binds_all_five_table_pins_when_present(tmp_path):
    from congress_api.lake import appearance_records,meeting_records
    from viewer_publication.archive_model_job import load_spec
    from viewer_publication.archive_publish_job import ALL_TABLES,completed_daily_inputs
    template=dict(model_spec(tmp_path),spicy_regs=spicy_pin(tmp_path));path=tmp_path/'template.json';path.write_text(json.dumps(template))
    report,records=daily_report(tmp_path)
    for idx,name in enumerate(['meeting_records','appearance_records'],start=4):
        report['pins'][name]=dict(metadata_location='s3://derived-fixture/lake/'+name+'/metadata/00001.json',
            table_uuid='00000000-0000-4000-8000-000000000001',snapshot=idx,schema_id=0)
    report['currentversions']['meeting_records']=meeting_records.current_versions()
    report['currentversions']['appearance_records']=appearance_records.current_versions()
    selected,receipts=completed_daily_inputs(load_spec(path),report,records)
    assert receipts==report['receipt_keys']
    for name in ALL_TABLES:
        assert selected[name]==dict(kind='native_table',**report['pins'][name])
    assert selected['parser_versions']['meeting_records']==meeting_records.current_versions()
    assert selected['parser_versions']['appearance_records']==appearance_records.current_versions()


def test_daily_handoff_keeps_the_checked_in_explorer_pins_and_their_parser_versions(tmp_path):
    """Hosted run 41766667237: daily reports only page parsers, so the template's Explorer versions must survive."""
    from viewer_publication.archive_model_job import EXPLORER_TABLES,load_spec
    from viewer_publication.archive_publish_job import ALL_TABLES,_expected_entity_versions,completed_daily_inputs
    root=Path(__file__).resolve().parents[3]
    template=load_spec(root/'model/jobs/publish-model.json')
    entity=_expected_entity_versions()
    page={name:value for name,value in template['parser_versions'].items()
          if name not in entity and name not in EXPLORER_TABLES}
    decision=template['recording_decision_files'][0]
    record_path=tmp_path/'decisions.jsonl';record_path.write_bytes(b'')
    records=[dict(key=decision['key'],path=str(record_path),etag='"'+'0'*32+'"',sha256=decision['sha256'],size=decision['size'])]
    production=dict(status='completed',receipt_keys=['receipts/2026/11/03/a.jsonl.gz'],
        pins={name:{k:template[name][k] for k in ('metadata_location','table_uuid','snapshot','schema_id')} for name in ALL_TABLES},
        currentversions=dict(parsers=page,filename_readings=template['catalog_version'],**entity),
        provenance=dict(recoveries=[],reviews=[],unreadable=[]))
    selected,_=completed_daily_inputs(template,production,records)
    for name in EXPLORER_TABLES:
        assert selected[name]['snapshot']==template[name]['snapshot']
        assert selected['parser_versions'][name]==template['parser_versions'][name]
    assert [row['key'] for row in selected['recording_decision_files']]==[decision['key']]


@pytest.mark.parametrize('table',['meeting_records','appearance_records'])
@pytest.mark.parametrize('kind',['composite_scalar','arbitrary_scalar'])
def test_daily_handoff_rejects_scalar_composite_entity_versions(tmp_path,table,kind):
    from congress_api.lake import appearance_records,meeting_records
    from viewer_publication.archive_model_job import load_spec
    from viewer_publication.archive_publish_job import completed_daily_inputs
    template=model_spec(tmp_path);path=tmp_path/'template.json';path.write_text(json.dumps(template))
    report,records=daily_report(tmp_path)
    for idx,name in enumerate(['meeting_records','appearance_records'],start=4):
        report['pins'][name]=dict(metadata_location='s3://derived-fixture/lake/'+name+'/metadata/00001.json',
            table_uuid='00000000-0000-4000-8000-000000000001',snapshot=idx,schema_id=0)
    report['currentversions']['meeting_records']=meeting_records.current_versions()
    report['currentversions']['appearance_records']=appearance_records.current_versions()
    mod=meeting_records if table=='meeting_records' else appearance_records
    report['currentversions'][table]=mod.current_version() if kind=='composite_scalar' else 'scalar-hash'
    with pytest.raises(ValueError,match=table):
        completed_daily_inputs(load_spec(path),report,records)


def test_daily_produce_to_publish_handoff_to_completeness_checks_end_to_end(tmp_path):
    """ct-yymr: End-to-end daily.produce_daily -> completed_daily_inputs -> completeness_checks."""
    import hashlib
    import pyarrow as pa
    import pyarrow.parquet as pq
    from capture_qualification_helpers import write_qualified_bytes
    from congress_api.lake import appearance_records,filenames,meeting_records,readings,tables
    from congress_api.lake.daily import ALL_TABLE_NAMES,produce_daily
    from congress_api.models.raw_fetch import BodyFile,FetchAttempt,FetchResult
    from congress_api.retention.body_store import BodyStore,LocalAdapter
    from congress_api.retention.receipt_writer import ReceiptWriter
    from congress_api.retention.provenance import run_job
    from docspec_client.client import NativeDatasets
    from viewer_publication.archive_model import admission_checks,prepare_model_inputs
    from viewer_publication.archive_model_job import load_spec,model_arguments
    from viewer_publication.archive_publish_job import completed_daily_inputs

    engine=NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    root=tmp_path/'raw';qualifications={}
    class QualifiedAdapter(LocalAdapter):
        def create(self,key,source,**kwargs):
            if key.startswith('receipts/'):
                qualifications[key]=write_qualified_bytes(root/key,source.read());return True
            return super().create(key,source,**kwargs)
    store=BodyStore(QualifiedAdapter(root))
    writer=ReceiptWriter(store,identity=dict(job='capture',commit='a'*40,lockfile_digest='b'*64),
        run_id='daily',write_date='2026-10-28',archive_limits=None)
    detail_payload=json.dumps({
        'committeeMeeting':{
            'eventId':'115538',
            'congress':118,
            'chamber':'House',
            'title':'Daily Hearing E2E',
            'date':'2024-07-09T14:00:00Z',
            'committees':[{'systemCode':'hsju00','name':'Judiciary','chamber':'House'}],
            'witnesses':[{'name':'Dr. Jane Doe','organization':'ACME'}],
        }
    }).encode()
    entity=tmp_path/'body0';entity.write_bytes(detail_payload);digest=hashlib.sha256(detail_payload).hexdigest()
    body=BodyFile(entity,digest,len(detail_payload),'application/json',None,None,None)
    url='https://api.congress.gov/v3/committee-meeting/118/house/115538'
    attempt=FetchAttempt(url,url,'2026-10-28T12:00:00Z','direct',200,None,{},(),True,body)
    key,line=writer.write(FetchResult(attempt),family='congress/meetings')
    capture=line['captures'][0];physical='bodies/sha256/'+digest[:2]+'/'+digest+capture['stored_suffix']
    body_inv_path=tmp_path/'body-inventory.parquet'
    pq.write_table(pa.Table.from_pylist([dict(body_sha=bytes.fromhex(digest),physical_key=physical,
        relative_path=physical,stored_bytes=capture['stored_bytes'])],
        schema=pa.schema([('body_sha',pa.binary(32)),('physical_key',pa.string()),('relative_path',pa.string()),
            ('stored_bytes',pa.int64())])),body_inv_path)

    catalog_root=str(tmp_path/'catalog')
    five_tables={name:dict(namespace=['archive'],name=name) for name in ALL_TABLE_NAMES}
    schema=json.loads((Path(__file__).resolve().parents[3]/'model/lake/captures.schema.json').read_text())
    tables.create_table(engine=engine,work=tmp_path/'create-captures',catalog_root=catalog_root,
        table=five_tables['captures'],schema=schema,location=tmp_path/'lake-captures',create_namespace=True)
    readings.create_table(engine=engine,work=tmp_path/'create-readings',catalog_root=catalog_root,
        table=five_tables['readings'],location=tmp_path/'lake-readings')
    filenames.create_table(engine=engine,work=tmp_path/'create-filenames',catalog_root=catalog_root,
        table=five_tables['filename_readings'],location=tmp_path/'lake-filenames')
    meeting_records.create_table(engine=engine,work=tmp_path/'create-meetings',catalog_root=catalog_root,
        table=five_tables['meeting_records'],location=tmp_path/'lake-meetings')
    appearance_records.create_table(engine=engine,work=tmp_path/'create-appearances',catalog_root=catalog_root,
        table=five_tables['appearance_records'],location=tmp_path/'lake-appearances')

    daily_spec=dict(
        work=str(tmp_path/'daily-work'),
        decided_at='2026-10-28T12:00:00Z',
        catalog_root=catalog_root,
        tables=five_tables,
        receipt_inventory=[dict(key=key,path=str(root/key),qualification=qualifications[key])],
        body_inventory=str(body_inv_path),
        local_root=str(root),
        max_work_items=25,
        provenance={kind:[] for kind in ['recoveries','reviews','unreadable']},
    )
    report=produce_daily(daily_spec,engine=engine,raw_store=store)
    assert report['status']=='completed'

    template=dict(model_spec(tmp_path),spicy_regs=spicy_pin(tmp_path));path=tmp_path/'template.json';path.write_text(json.dumps(template))
    selected,receipts=completed_daily_inputs(load_spec(path),report,[])
    assert receipts==[key]
    with model_arguments(selected) as arguments:
        prepared=prepare_model_inputs(
            **arguments,
            parser_versions=selected['parser_versions'],
            catalog_version=selected['catalog_version'],
            engine=engine,
            scratch=tmp_path/'e2e-scratch',
        )
        assert prepared['include_entities'] is True
        checks=admission_checks(
            parser_versions=prepared['parser_versions'],
            catalog_version=prepared['catalog_version'],
            include_entities=True,
        )
        adm_dir=prepared['scratch']/'admission';adm_dir.mkdir()
        reports=run_job(adm_dir,engine,inputs=prepared['inputs'],steps=prepared['steps'],outputs=[],queries=checks)
    for query_name in ('profile_completeness','entity_profile_completeness'):
        assert query_name in reports
        assert {k:v for k,v in reports[query_name][0].items() if v}=={}



def test_failing_end_to_end_gate_refuses_before_any_runtime_or_sdk(tmp_path,monkeypatch):
    from viewer_publication.archive_publish_job import execute,load_spec
    value=publish_spec(tmp_path);path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    remote=remote_config(tmp_path)
    runtime=tmp_path/'public-runtime.json';runtime.write_text(json.dumps(dict(version=1,binary='/unopened/binary',
        workspace=str(tmp_path/'workspace'),remote=str(remote),credentials='/unopened/credentials.json')))
    modelpath=Path(value['model_spec']['path']);model=json.loads(modelpath.read_text());model['engine_config']=str(runtime)
    modelpath.write_text(json.dumps(model));value['model_spec']=dict(path=str(modelpath),**file_pin(modelpath));path.write_text(json.dumps(value))
    def never(*a,**k):raise AssertionError('runtime or SDK before the end-to-end gate')
    def failed(command,**kwargs):raise subprocess.CalledProcessError(1,command)
    with pytest.raises(ValueError,match='end-to-end gate'):
        execute(load_spec(path),runtime_factory=never,storage_factory=never,end_to_end_runner=failed)
    monkeypatch.delenv('DOCSPEC_JOB_CONFIG')
    with pytest.raises(ValueError,match='end-to-end gate'):
        execute(load_spec(path),runtime_factory=never,storage_factory=never,end_to_end_runner=END_TO_END_PASSED)
    assert not Path(value['work']).exists()


def test_execute_refuses_captures_without_a_producer_version(tmp_path):
    """Gate 5 runs in execute, before run_publish: a spec with no producer records refuses
    and names the rule broken, for every pinned table."""
    from docspec_client.client import NativeDatasets
    from viewer_publication.archive_publish_job import execute,load_spec
    from archive_job_fixture import real_model_spec
    from test_archive_controller import Runtime as NativeTransport
    from test_archive_publish import Store
    value=publish_spec(tmp_path);model,_,_=real_model_spec(tmp_path)
    remote=remote_config(tmp_path);store=Store()
    runtime=tmp_path/'public-runtime.json';settings=json.loads(Path(os.environ['DOCSPEC_JOB_CONFIG']).read_text())
    original=Path(os.environ['DOCSPEC_JOB_CONFIG']).parent
    for field in ['binary','limits','workspace']:
        if field in settings:settings[field]=str((original/settings[field]).resolve())
    settings.update(remote=str(remote),credentials='/unopened/fake-credentials.json')
    runtime.write_text(json.dumps(settings));model['engine_config']=str(runtime)
    path=Path(value['model_spec']['path']);path.write_text(json.dumps(model));value['model_spec']=dict(path=str(path),**file_pin(path))
    value.update(receipt_keys=['receipts/documents/2026-10-27/slice.jsonl.gz'],first_release=True)
    specpath=tmp_path/'publish.json';specpath.write_text(json.dumps(value))
    class Runtime(NativeTransport):
        def __init__(self,native,configuration):super().__init__(native,store);self.remote=Path(configuration['remote'])
        def __enter__(self):return self
        def __exit__(self,*_):self.native.close()
    def runtime_factory(path):
        return Runtime(NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),json.loads(Path(path).read_text()))
    def never(*a,**k):raise AssertionError('no probe before gate 5')
    with pytest.raises(ValueError,match='captures: no producer record'):
        execute(load_spec(specpath),runtime_factory=runtime_factory,storage_factory=lambda **_:store,
                process_runner=never,end_to_end_runner=END_TO_END_PASSED)
    assert not Path(model['output']).exists() and 'viewer-publications/manifest.json' not in store.objects


def test_a_first_release_cannot_name_link_history(tmp_path):
    """M10: a bootstrap has no earlier release, so a link_history beside it is refused at load."""
    from viewer_publication.archive_publish_job import load_spec
    value=publish_spec(tmp_path);value.update(first_release=True,link_history=['a'*64])
    path=tmp_path/'publish.json';path.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='A first release has no link history'):
        load_spec(path)


def test_the_shipped_daily_writes_every_capture_record_table_the_shipped_model_reads():
    # 2026-11-09 (ct-85dm): the model read video_records while the scheduled daily did not name it.
    # The weekly refresh replaced all 52 YouTube cache bodies, nothing read them, and the nightly
    # refused at unsettled_video_records = 52. The fixtures above never read the shipped specs.
    # Cannot see: the live table heads, the raw bodies, or backfill.json (which leaves video out).
    from congress_api.lake.daily import DAILY_CAPTURE_RECORDS
    jobs=Path(__file__).resolve().parents[3]/'model/jobs'
    publish=json.loads((jobs/'publish.json').read_text())
    model=json.loads((jobs/publish['model_spec']['path']).read_text())
    tables=json.loads((jobs/publish['daily']['path']).read_text())['tables']
    read={name for name in DAILY_CAPTURE_RECORDS if name in model}
    assert read and read<=set(tables)
    for name in read:
        target='/'+'/'.join([*tables[name]['namespace'],tables[name]['name']])+'/metadata/'
        assert target in model[name]['metadata_location'],name


def test_execute_wires_retrying_receipt_client_when_automatic_causes_is_enabled(tmp_path,monkeypatch):
    """ct-xyo9 (6): archive_publish_job.execute passes a configure_read_retries-wrapped receipt_client to
    run_publish when automatic_causes=True (whether or not _daily built one first), while keeping single-attempt writes.
    The publication client itself also gets GetObject retries (run 44031131350)."""
    from congress_api.retention import r2 as r2_mod
    from docspec_client.client import NativeDatasets
    from viewer_publication import archive_controller,archive_publish_job,producer_proof
    from viewer_publication.archive_publish_job import execute,load_spec
    from archive_job_fixture import real_model_spec
    from test_archive_controller import Runtime as NativeTransport
    from test_archive_publish import Store
    value=publish_spec(tmp_path);model,_,_=real_model_spec(tmp_path)
    remote=remote_config(tmp_path);store=Store()
    runtime=tmp_path/'public-runtime.json';settings=json.loads(Path(os.environ['DOCSPEC_JOB_CONFIG']).read_text())
    original=Path(os.environ['DOCSPEC_JOB_CONFIG']).parent
    for field in ['binary','limits','workspace']:
        if field in settings:settings[field]=str((original/settings[field]).resolve())
    settings.update(remote=str(remote),credentials='/unopened/fake-credentials.json')
    runtime.write_text(json.dumps(settings));model['engine_config']=str(runtime)
    path=Path(value['model_spec']['path']);path.write_text(json.dumps(model));value['model_spec']=dict(path=str(path),**file_pin(path))
    value.update(receipt_keys=['receipts/documents/2026-10-27/slice.jsonl.gz'],automatic_causes=True)
    specpath=tmp_path/'publish.json';specpath.write_text(json.dumps(value))
    class Runtime(NativeTransport):
        def __init__(self,native,configuration):super().__init__(native,store);self.remote=Path(configuration['remote'])
        def __enter__(self):return self
        def __exit__(self,*_):self.native.close()
    def runtime_factory(cfg_path):
        return Runtime(NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),json.loads(Path(cfg_path).read_text()))
    storage_calls,wrapped=[],[]
    def storage_factory(**kwargs):
        client=object()
        storage_calls.append((client,kwargs))
        return client
    monkeypatch.setattr(r2_mod,'configure_read_retries',lambda c:(wrapped.append(c) or ('retrying',c)))
    monkeypatch.setattr(producer_proof,'find_records',lambda *a,**k:{})
    monkeypatch.setattr(producer_proof,'require_producers',lambda *a,**k:None)
    captured={}
    def fake_run_publish(*args,**kwargs):
        captured.update(kwargs)
        return dict(status='published')
    monkeypatch.setattr(archive_controller,'run_publish',fake_run_publish)
    result=execute(load_spec(specpath),runtime_factory=runtime_factory,storage_factory=storage_factory,
                   end_to_end_runner=END_TO_END_PASSED)
    assert result==dict(status='published')
    assert len(storage_calls)==2
    assert all(k['retries']=={'total_max_attempts':1} for _,k in storage_calls)
    assert captured['client']==('retrying',storage_calls[0][0])
    assert captured['receipt_client']==('retrying',storage_calls[1][0])
    assert wrapped==[storage_calls[0][0],storage_calls[1][0]]


def test_metadata_pin_accepts_path_only_and_string_entries_and_preserves_toctou(tmp_path):
    from viewer_publication import archive_backfill_job
    from viewer_publication.archive_publish_job import _metadata_pin, _verify_metadata, load_spec

    value = publish_spec(tmp_path)
    model_path = Path(value['model_spec']['path'])
    targets_path = Path(value['targets']['path'])
    prod_path = tmp_path / 'producer.json'
    prod_path.write_text(json.dumps({'version': 1}))
    expected_model_pin = file_pin(model_path)
    expected_targets_pin = file_pin(targets_path)
    expected_prod_pin = file_pin(prod_path)

    # Path string and path-only dict both populate sha256/size at load time.
    value['model_spec'] = str(model_path)
    value['targets'] = {'path': str(targets_path)}
    value['producers'] = {'captures': {'path': str(prod_path)}}
    spec_path = tmp_path / 'publish-path-only.json'
    spec_path.write_text(json.dumps(value))
    loaded = load_spec(spec_path)
    assert loaded['model_spec'] == dict(path=str(model_path.resolve()), **expected_model_pin)
    assert loaded['targets'] == dict(path=str(targets_path.resolve()), **expected_targets_pin)
    assert loaded['producers']['captures'] == dict(path=str(prod_path.resolve()), **expected_prod_pin)

    # TOCTOU .require() still fires if the underlying file changes after load.
    orig_model = model_path.read_bytes()
    model_path.write_bytes(orig_model + b' ')
    with pytest.raises(ValueError):
        loaded['_model_identity'].require(loaded['model_spec']['path'])
    model_path.write_bytes(orig_model)
    prod_path.write_text(json.dumps({'version': 2}))
    with pytest.raises(ValueError):
        _verify_metadata(loaded['producers']['captures'])

    # _verify_metadata accepts string, path-only dict, and legacy pinned dict; refuses symlinks and mismatched legacy pins.
    prod_path.write_text(json.dumps({'version': 1}))
    assert _verify_metadata(str(prod_path))['sha256'] == expected_prod_pin['sha256']
    assert _verify_metadata({'path': str(prod_path)})['sha256'] == expected_prod_pin['sha256']
    assert _verify_metadata(dict(path=str(prod_path), **expected_prod_pin))['sha256'] == expected_prod_pin['sha256']
    with pytest.raises(ValueError):
        _verify_metadata(dict(path=str(prod_path), sha256='0' * 64, size=expected_prod_pin['size']))
    link = tmp_path / 'link.json'
    link.symlink_to(prod_path)
    with pytest.raises(ValueError, match='regular file'):
        _metadata_pin(str(link), tmp_path)

    # archive_backfill_job loads shipped path-only producers without modification.
    root = Path(__file__).resolve().parents[3]
    backfill = archive_backfill_job.load_spec(root / 'model/jobs/backfill.json')
    raw_backfill = json.loads((root / 'model/jobs/backfill.json').read_text())
    assert set(backfill['producers']) == set(raw_backfill['producers'])
    assert all(set(v) == {'path'} for v in raw_backfill['producers'].values())
    assert all({'path', 'sha256', 'size'} == set(v) for v in backfill['producers'].values())

    # Shipped publish.json strips sha256/size from all 12 sibling paths while keeping every producer key.
    raw_publish = json.loads((root / 'model/jobs/publish.json').read_text())
    for key in ('model_spec', 'daily', 'targets'):
        assert set(raw_publish[key]) == {'path'}
    assert set(raw_publish['producers']) == set(raw_backfill['producers'])
    assert all(set(v) == {'path'} for v in raw_publish['producers'].values())

    # Unwired declared_changes field is rejected from publish.json (model/jobs/declared-changes.json is canonical).
    bad_dir = tmp_path / 'declared-changes-rejected'
    bad_dir.mkdir()
    bad_spec = publish_spec(bad_dir)
    bad_spec['declared_changes'] = {'path': str(prod_path)}
    bad_path = bad_dir / 'publish-declared-changes.json'
    bad_path.write_text(json.dumps(bad_spec))
    with pytest.raises(ValueError, match='unknown fields'):
        load_spec(bad_path)



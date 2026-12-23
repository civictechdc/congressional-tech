"""Archive transport below the one maintained model publication path.

Model pinning, completeness, profile preparation and early-skip ordering belong
to the caller. This module accepts pinned actual model artifacts, never a passed
flag or an injectable model-policy implementation. Reader probes are external.
"""
from base64 import b64decode
from collections import deque
from datetime import datetime,timezone
import fcntl
from hashlib import md5,sha256
from io import BytesIO
import json
from pathlib import Path
import re
import time
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import Request,urlopen
import zlib

from congress_api.retention.derived_files import copy_checked
from congress_shared.custody import custody_identity,write_atomic_bytes
from . import archive_multipart
from congress_shared.storage import single_put_md5
from viewer_publication.archive_gate import gate_and_flip,validate_receipt
from viewer_publication.archive_format import release_identity
from viewer_publication.archive_parquet import verify_release_export
from viewer_publication.client import require_publication_client
from viewer_publication.archive_comparison_acceptance import require_comparison
from viewer_publication.release_gate import client_reader,fetch_release,load_declared_changes,require_release_gates
from viewer_publication.receipt_pins import (PREFIX,receipt_list,read_receipt_list,
    write_input_receipts,kept_receipt_keys)

POINTER='viewer-publications/manifest.json'
STAGED_POINTER='viewer-publications/staged.json'
EXPLORER_STAGED_POINTER='viewer-publications/explorer-staged.json'
EXPLORER_LIVE_POINTER='viewer-publications/explorer-live.json'
STATUS='viewer-publications/status.json'
SPICY_PINS='viewer-publications/pins/spicy-generations.json'
IMMUTABLE='public,max-age=31536000,immutable'
# Control objects are small metadata, never release assets. Bound SDK readback.
CONTROL_BYTES=32<<20
MAX_INLINE_BUNDLE_SHA_BYTES=64<<20
BUNDLE_STREAM_CHUNK_BYTES=1<<20
DIGEST=re.compile('[0-9a-f]{64}')


def _encoded(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def _sha(value):
    if not isinstance(value,str) or DIGEST.fullmatch(value) is None:
        raise ValueError('Expected lowercase SHA-256')
    return value


def _status_code(error):
    response=getattr(error,'response',{})
    return response.get('ResponseMetadata',{}).get('HTTPStatusCode')


def _is_not_found(error):
    if _status_code(error)==404:
        return True
    code=((getattr(error,'response',None) or {}).get('Error') or {}).get('Code')
    return code in {'404','NoSuchKey','NotFound'}


def _read(client,bucket,key):
    response=client.get_object(Bucket=bucket,Key=key)
    body=response['Body']
    try:
        size=response['ContentLength']
        if type(size) is not int or size<0 or size>CONTROL_BYTES:
            raise ValueError('Archive control object exceeds the metadata allowance')
        value=body.read(size+1)
        if len(value)!=size:raise ValueError('Archive control object size changed')
        return value,response
    finally:
        body.close()


def _valid_entity_digests(entity_digests):
    if not isinstance(entity_digests,dict):
        raise ValueError('Reference entity digests must be a mapping or empty in phase one')
    for key,value in entity_digests.items():
        if not isinstance(key,str) or not key.strip() or not isinstance(value,str) or DIGEST.fullmatch(value) is None:
            raise ValueError('Reference entity digests must be 64-char hex or empty in phase one')
    return {key:entity_digests[key] for key in sorted(entity_digests)}


def write_spicy_generations(client,*,bucket,generations):
    """Write the pinned union of (family, digest) pairs for spicy-regs retention."""
    require_publication_client(client)
    pairs=sorted({(item['family'],_sha(item['digest'])) if isinstance(item,dict) else (item[0],_sha(item[1])) for item in generations})
    payload=dict(version=1,generations=[dict(family=family,digest=digest) for family,digest in pairs])
    raw=_encoded(payload)
    client.put_object(Bucket=bucket,Key=SPICY_PINS,Body=raw,ContentLength=len(raw),
        ContentType='application/json',CacheControl='no-store')
    return payload


def _collect_spicy_generations(client,store,bucket,*,live,previous,candidate_digests):
    pairs={(family,digest) for family,digest in candidate_digests.items()}
    try:
        existing_raw,_=_read(client,bucket,SPICY_PINS)
        existing=json.loads(existing_raw)
        for item in existing.get('generations',[]):
            if isinstance(item,dict) and isinstance(item.get('family'),str) and DIGEST.fullmatch(str(item.get('digest',''))):
                pairs.add((item['family'],item['digest']))
    except Exception as error:
        if _status_code(error)!=404:raise
    for release_id in [r for r in (live,previous) if r is not None]:
        for key in store.keys(PREFIX+release_id+'/inputs/'):
            if key.endswith('.json') and '/inputs/receipts/' not in key:
                record=json.loads(store.get(key))
                for family,digest in (record.get('entity_digests') or {}).items():
                    if isinstance(family,str) and isinstance(digest,str) and DIGEST.fullmatch(digest):
                        pairs.add((family,digest))
    return sorted(pairs)


def extra_pins_for_snapshots(snapshots):
    """Extract standalone non-table pins from snapshots so all input_digest callers agree."""
    if isinstance(snapshots,dict) and snapshots.get('body_qualifications') is not None:
        return {'body_qualifications':snapshots['body_qualifications']}
    return None


def input_digest(*,receipt_keys,provenance,profile,entity_digests,extra_pins=None):
    """Hash semantic inputs and explicit standalone pins; table snapshots and run fields stay out."""
    if not isinstance(profile,dict) or not profile:
        raise ValueError('Input identity requires the semantic model profile')
    entities=_valid_entity_digests(entity_digests)
    keys=list(receipt_keys)
    receipt_list(keys)
    keys=sorted(set(keys))
    pinned={}
    for item in provenance:
        key,etag=item['key'],item['etag']
        if (not isinstance(key,str) or not key.startswith('provenance/') or
                any(part in {'','.','..'} for part in key.split('/')) or
                any(char in key for char in '\\%?#') or not isinstance(etag,str) or not etag):
            raise ValueError('Input identity requires provenance keys and ETags')
        if key in pinned and pinned[key]!=etag:raise ValueError('Conflicting pinned provenance ETags')
        pinned[key]=etag
    identity=[keys,[[key,pinned[key]] for key in sorted(pinned)],entities,profile]
    if extra_pins:
        identity.append(extra_pins)
    return sha256(_encoded(identity)).hexdigest()


class NativeArchiveStore:
    """Adapt receipt metadata and release assets to qualified create-only uploads.

    Metadata GET/LIST remains in the injected SDK. The same get/keys interface
    supports receipt_pins.kept_receipt_keys in the separate maintenance job.
    """
    def __init__(self,*,client,engine,bucket,work,comparison_acceptance=None,asset_journal=None):
        require_comparison(comparison_acceptance)
        self.comparison_acceptance=comparison_acceptance
        require_publication_client(client)
        if not re.fullmatch('[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]',bucket):
            raise ValueError('Invalid archive bucket')
        if not getattr(engine,'remote',None) or not callable(getattr(engine,'create_file',None)):
            raise ValueError('Publication requires an explicitly configured remote native engine')
        self.client,self.engine,self.bucket=client,engine,bucket
        self.work=Path(work);self.serial=0
        self.asset_journal=Path(asset_journal) if asset_journal is not None else None
        self.work.mkdir(parents=True,exist_ok=False)
    @staticmethod
    def _key(key):
        if (not isinstance(key,str) or re.fullmatch(re.escape(PREFIX)+'[a-f0-9]{64}/.+',key) is None
                or any(part in {'','.','..'} for part in key.split('/'))
                or any(char in key for char in '\\%?#') or any(ord(char)<32 for char in key)):
            raise ValueError('Archive asset destination must stay inside one release prefix')
        return key
    def get(self,key):
        self._key(key)
        return _read(self.client,self.bucket,key)[0]
    def keys(self,prefix):
        self._key(prefix+'x')
        token=None
        while True:
            request=dict(Bucket=self.bucket,Prefix=prefix)
            if token is not None:request['ContinuationToken']=token
            page=self.client.list_objects_v2(**request)
            for item in page.get('Contents',[]):
                key=self._key(item['Key'])
                if not key.startswith(prefix):raise ValueError('Archive listing escaped its requested prefix')
                yield key
            if not page.get('IsTruncated'):return
            next_token=page.get('NextContinuationToken')
            if not next_token or next_token==token:raise ValueError('Archive listing did not advance')
            token=next_token
    def upload_file(self,key,source,facts,*,content_type,_bind_source=True):
        require_comparison(self.comparison_acceptance)
        key=self._key(key)
        source=Path(source)
        _sha(facts['sha256'])
        if (not isinstance(facts['md5'],str) or re.fullmatch('[a-f0-9]{32}',facts['md5']) is None
                or type(facts['size']) is not int or facts['size']<0):
            raise ValueError('Publication upload requires exact file facts')
        if self.asset_journal is not None or facts['size']>=archive_multipart.THRESHOLD:
            return self._resumable_upload(key,source,facts,content_type=content_type,
                bind_source=_bind_source or facts['size']>=archive_multipart.THRESHOLD)
        return self._transfer_file(key,source,facts,content_type=content_type)

    def _remote_asset_identity(self,key,facts,transport=None):
        if not callable(getattr(self.client,'head_object',None)):
            raise ValueError('Publication continuation requires metadata-only asset HEAD')
        metadata=self.client.head_object(Bucket=self.bucket,Key=key)
        observed=metadata.get('ETag')
        if isinstance(observed,str) and observed.startswith('"') and observed.endswith('"'):
            observed=observed[1:-1]
        kind=transport.get('kind') if isinstance(transport,dict) else None
        if kind=='multipart':
            archive_multipart.require_plan(transport,facts['size'])
            matches=observed==transport['etag']
        elif kind=='multipart_existing':
            if (set(transport)!={'kind','etag'}
                    or not archive_multipart.is_valid_multipart_etag(transport['etag'])):
                raise ValueError('Invalid publication multipart transport identity')
            matches=observed==transport['etag']
        elif kind=='multipart_stream':
            matches=((archive_multipart.is_valid_single_etag(observed) and observed==facts['md5'])
                     or archive_multipart.is_valid_multipart_etag(observed))
        else:
            matches=single_put_md5(metadata.get('ETag'))==facts['md5']
        if metadata.get('ContentLength')!=facts['size'] or not matches:
            raise ValueError('Remote publication asset identity changed: '+key)

    def _resumable_upload(self,key,source,facts,*,content_type,bind_source):
        # Retained local stage files have one owner. Persist their exact inode
        # custody through transfer; a restart checks custody before opening
        # any payload, then verifies the immutable object's HEAD identity.
        path=self.asset_journal or self.work/'multipart-assets.json';path.parent.mkdir(parents=True,exist_ok=True)
        expected={name:facts[name] for name in ('sha256','md5','size')}
        expected['content_type']=content_type
        local=dict(path=str(source.resolve()),custody=list(custody_identity(source))) if bind_source else None
        if local is not None and local['custody'][2]!=facts['size']:
            raise ValueError('Local publication asset size changed: '+key)
        def require_local():
            if bind_source and local['custody']!=list(custody_identity(source)):
                raise ValueError('Local publication asset changed during transfer: '+key)
        with path.with_suffix(path.suffix+'.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if path.is_symlink():raise ValueError('Unsafe publication asset journal')
            state=dict(version=1,bucket=self.bucket,assets={})
            if path.exists():
                if path.stat().st_size>CONTROL_BYTES:raise ValueError('Publication asset journal is oversized')
                try:state=json.loads(path.read_text())
                except ValueError as error:raise ValueError('Corrupt publication asset journal') from error
                if (not isinstance(state,dict) or set(state)!={'version','bucket','assets'} or state['version'] not in (1,2)
                        or state['bucket']!=self.bucket or not isinstance(state['assets'],dict)):
                    raise ValueError('Publication asset journal identity changed')
            def save():write_atomic_bytes(path,_encoded(state),fsync_dir=True)
            def upgrade():
                if state['version']==1:
                    for entry in state['assets'].values():
                        if not isinstance(entry,dict) or set(entry)!={'facts','source','phase'}:
                            raise ValueError('Corrupt publication asset journal entry')
                        entry.update(transport=dict(kind='single_put'),upload=None)
                    state['version']=2
            saved=state['assets'].get(key)
            had_saved=saved is not None
            if saved is not None:
                fields={'facts','source','phase'}|({'transport','upload'} if state['version']==2 else set())
                if (not isinstance(saved,dict) or set(saved)!=fields
                        or saved['facts']!=expected or saved['source']!=local
                        or saved['phase'] not in ('started','acknowledged')):
                    raise ValueError('Local publication asset identity changed: '+key)
                transport=saved.get('transport',dict(kind='single_put'))
                attempt=saved.get('upload')
                if transport==dict(kind='single_put'):
                    if attempt is not None:raise ValueError('Invalid single-PUT publication journal')
                else:
                    kind=transport.get('kind') if isinstance(transport,dict) else None
                    if kind=='multipart':
                        archive_multipart.require_plan(transport,facts['size'])
                    elif kind=='multipart_existing':
                        if (set(transport)!={'kind','etag'}
                                or not archive_multipart.is_valid_multipart_etag(transport['etag'])):
                            raise ValueError('Invalid publication multipart transport identity')
                    elif kind=='multipart_stream':
                        pb=transport.get('part_bytes')
                        if set(transport)!={'kind','part_bytes'} or type(pb) is not int or pb<=0:
                            raise ValueError('Invalid publication multipart transport identity')
                    else:
                        raise ValueError('Invalid publication multipart transport identity')
                    if attempt is not None and (not isinstance(attempt,dict) or set(attempt)!={'id','stage'}
                            or not isinstance(attempt['id'],str) or not 1<=len(attempt['id'])<=4096
                            or attempt['stage'] not in {'uploading','completing','completed','aborted','closed'}):
                        raise ValueError('Invalid publication multipart attempt')
                try:self._remote_asset_identity(key,facts,transport)
                except Exception as error:
                    if (_status_code(error)!=404 or saved['phase']=='acknowledged'
                            or attempt is not None and attempt['stage'] in {'completed','closed'}):raise
                    # The previous outcome was unknown and HEAD proves no object
                    # is visible yet. A later completion still must be create-only.
                    if attempt is not None:
                        archive_multipart.abort_attempt(self.client,self.bucket,key,attempt)
                        saved['upload']=dict(attempt,stage='aborted');save()
                else:
                    require_local()
                    if attempt is not None and attempt['stage'] not in {'completed','aborted','closed'}:
                        # HEAD can match an earlier competing upload while our
                        # failed attempt still owns unfinished parts. Close only
                        # that retained upload ID; abort never deletes the object.
                        archive_multipart.abort_attempt(self.client,self.bucket,key,attempt)
                        saved['upload']=dict(attempt,stage='closed');save()
                    if saved['phase']!='acknowledged':
                        saved['phase']='acknowledged';save()
                    return 'already_exists'
            else:
                saved=dict(facts=expected,source=local,phase='started')
                if state['version']==2:saved.update(transport=dict(kind='single_put'),upload=None)
                if facts['size']<archive_multipart.THRESHOLD:
                    state['assets'][key]=saved;save()
            if facts['size']>=archive_multipart.THRESHOLD:
                require_publication_client(self.client)
                if any(not callable(getattr(self.client,name,None)) for name in
                        ('create_multipart_upload','upload_part','complete_multipart_upload','abort_multipart_upload')):
                    raise ValueError('Large publication assets require the conditional multipart SDK')
                existing_plan=saved['transport'] if saved.get('transport',{}).get('kind')=='multipart' else None
                if existing_plan is None:
                    archive_multipart.require_inventory(facts['size'])
                    if not had_saved:
                        if not callable(getattr(self.client,'head_object',None)):
                            raise ValueError('Publication continuation requires metadata-only asset HEAD')
                        # HEAD content-addressed key first without reading multi-GB local bytes.
                        exists,observed_etag=archive_multipart.head_existing(
                            self.client,bucket=self.bucket,key=key,size=facts['size'],expected_md5=facts['md5'])
                        if exists:
                            require_local()
                            upgrade()
                            if archive_multipart.is_valid_single_etag(observed_etag) and observed_etag==facts['md5']:
                                saved.update(transport=dict(kind='single_put'),upload=None,phase='acknowledged')
                            else:
                                saved.update(transport=dict(kind='multipart_existing',etag=observed_etag),
                                             upload=None,phase='acknowledged')
                            state['assets'][key]=saved;save()
                            return 'already_exists'
                    upgrade()
                    saved.update(transport=dict(kind='multipart_stream',part_bytes=archive_multipart.PART_BYTES),
                                 upload=None)
                def on_transport(plan):
                    saved['transport']=plan
                def record(attempt):
                    saved['upload']=attempt
                    state['assets'][key]=saved
                    save()
                require_comparison(self.comparison_acceptance)
                outcome=archive_multipart.transfer(
                    self.client,bucket=self.bucket,key=key,source=source,facts=facts,
                    plan=existing_plan,content_type=content_type,cache_control=IMMUTABLE,
                    record=record,custody=tuple(local['custody']),on_transport=on_transport)
            else:
                outcome=self._transfer_file(key,source,facts,content_type=content_type)
            require_local()
            self._remote_asset_identity(key,facts,saved.get('transport'))
            saved['phase']='acknowledged';save()
            return outcome

    def _transfer_file(self,key,source,facts,*,content_type):
        self.serial+=1
        destination='s3://'+self.bucket+'/'+key
        spec=dict(source=str(source.resolve()),destination=destination,sha256=facts['sha256'],
            md5=facts['md5'],size=facts['size'],content_type=content_type,cache_control=IMMUTABLE)
        path=self.work/f'cx_upload_{self.serial:06d}.json'
        path.write_bytes(_encoded(spec))
        require_comparison(self.comparison_acceptance)
        result=self.engine.create_file(path)
        if (not isinstance(result,dict) or result.get('result') not in {'created','already_exists'}
                or any(result.get(name)!=spec[name] for name in ['destination','sha256','md5','size'])):
            raise ValueError('Native upload returned no matching acknowledged outcome')
        return result['result']
    def create(self,key,body,*,content_type,content_md5,cache_control):
        require_comparison(self.comparison_acceptance)
        self._key(key)
        if cache_control!=IMMUTABLE or not isinstance(body,bytes) or len(body)>CONTROL_BYTES:
            raise ValueError('Invalid immutable archive metadata')
        checksum=b64decode(content_md5,validate=True).hex()
        if len(checksum)!=32:raise ValueError('Invalid Content-MD5')
        self.serial+=1
        source=self.work/f'cx_control_{self.serial:06d}.bin';source.write_bytes(body)
        outcome=self.upload_file(key,source,dict(sha256=sha256(body).hexdigest(),md5=checksum,size=len(body)),content_type=content_type,_bind_source=False)
        if outcome=='already_exists' and self.asset_journal is None and self.get(key)!=body:
            label='input record' if re.search('/inputs/[a-f0-9]{64}[.]json$',key) else 'receipt list'
            raise ValueError('Existing '+label+' differs from the requested exact bytes')


def read_pointer(client,*,bucket,evidence=None):
    """Read the outgoing pointer once; the caller retains both value and ETag."""
    require_publication_client(client)
    try:raw,response=_read(client,bucket,POINTER)
    except Exception as error:
        if _status_code(error)==404:return None,None
        raise
    if evidence is not None:
        held=copy_checked(BytesIO(raw),evidence,size=len(raw),key='archive outgoing pointer')
    etag=response.get('ETag')
    if not isinstance(etag,str) or not etag.strip():raise ValueError('Live archive pointer has no ETag')
    if evidence is not None:
        proof=_encoded(dict(etag=etag,sha256=held['sha256'],bytes=held['bytes']))
        copy_checked(BytesIO(proof),Path(evidence).with_suffix('.response.json'),
            size=len(proof),key='archive outgoing pointer response')
    value=json.loads(raw)
    if not isinstance(value,dict):raise ValueError('Invalid archive pointer shape')
    legacy=(type(value.get('version')) in (int,str) and str(value['version'])=='1'
        and type(value.get('publisher_version')) in (int,str) and str(value['publisher_version'])=='10'
        and isinstance(value.get('catalog_id'),str) and bool(value['catalog_id'])
        and isinstance(value.get('manifest'),str) and bool(value['manifest'])
        and 'release_id' not in value and 'previous_release_id' not in value)
    if legacy:return None,etag
    if 'release_id' not in value:raise ValueError('Unknown archive pointer shape')
    _sha(value['release_id'])
    if value.get('previous_release_id') is not None:_sha(value['previous_release_id'])
    return value,etag


def matching_live_input(store,*,release_id,digest):
    """Read one exact input record, after the caller's native completeness gate.

    Searching by its content-addressed key covers any identity of the live release
    without a growing LIST plus per-input GET loop. Physical/run fields are kept.
    """
    key=PREFIX+_sha(release_id)+'/inputs/'+_sha(digest)+'.json'
    try:raw=store.get(key)
    except Exception as error:
        if _status_code(error)==404:return None
        raise
    record=json.loads(raw)
    keys=read_receipt_list(record['receipt_keys_sha256'],store.get(
        PREFIX+release_id+'/inputs/receipts/'+record['receipt_keys_sha256']+'.json.gz'))
    actual=input_digest(receipt_keys=keys,provenance=record['provenance'],
        profile=record['profile'],entity_digests=record['entity_digests'],
        extra_pins=extra_pins_for_snapshots(record.get('snapshots')))
    if actual!=digest or record.get('input_digest')!=digest:
        raise ValueError('Live input record differs from its semantic identity')
    return record


def write_staged_pointer(client,*,bucket,release_id,previous_release_id=None,detail_entry=None):
    """Write the staged release pointer ahead of the live manifest pointer flip."""
    require_publication_client(client)
    _sha(release_id)
    if previous_release_id is not None:
        _sha(previous_release_id)
    payload=dict(
        release_id=release_id,
        previous_release_id=previous_release_id,
        staged_at=datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
    )
    if isinstance(detail_entry,dict) and 'sha256' in detail_entry and 'size' in detail_entry:
        payload['detail']={'sha256':_sha(detail_entry['sha256']),'size':int(detail_entry['size'])}
    raw=_encoded(payload)
    client.put_object(Bucket=bucket,Key=STAGED_POINTER,Body=raw,ContentLength=len(raw),
        ContentType='application/json',CacheControl='no-store')
    return payload


def read_staged_pointer(client,*,bucket):
    """Read the staged release pointer if present, else None."""
    require_publication_client(client)
    try:
        raw,_=_read(client,bucket,STAGED_POINTER)
    except Exception as error:
        if _is_not_found(error):
            return None
        raise
    value=json.loads(raw)
    if not isinstance(value,dict) or 'release_id' not in value:
        raise ValueError('Invalid staged archive pointer shape')
    _sha(value['release_id'])
    if value.get('previous_release_id') is not None:
        _sha(value['previous_release_id'])
    return value


def clear_staged_pointer(client,*,bucket):
    """Remove the staged release pointer once promoted (best-effort if supported)."""
    if not callable(getattr(client,'delete_object',None)):
        return False
    try:
        client.delete_object(Bucket=bucket,Key=STAGED_POINTER)
        return True
    except Exception as error:
        if _is_not_found(error):
            return False
        raise


EXPLORER_POINTER_SHAS=('release_id','index_sha256','bundle_sha256','record_pool','record_root','selector_sha256')


def explorer_bundle_key(release_id,index_sha256):
    return f'viewer-publications/catalogs/explorer-browse/{_sha(release_id)}/explorer-browse-{_sha(index_sha256)}.tar.gz'


def explorer_selector_key(record_pool,record_root):
    return f'viewer-publications/catalogs/{_sha(record_pool)}/selector-{_sha(record_root)}.json'


def validate_explorer_pointer(payload):
    """Validate explorer-staged.json / explorer-live.json shape and SHA-256 digests."""
    if not isinstance(payload,dict):
        raise ValueError('Explorer pointer must be a JSON object')
    allowed={'version',*EXPLORER_POINTER_SHAS,'bundle_size','staged_at','promoted_at'}
    if set(payload)-allowed:
        raise ValueError('Explorer pointer has unknown fields')
    if type(payload.get('version',1)) is not int or payload.get('version',1)!=1:
        raise ValueError('Explorer pointer version must be 1')
    result={'version':1}
    for field in EXPLORER_POINTER_SHAS:
        result[field]=_sha(payload.get(field))
    size=payload.get('bundle_size')
    if type(size) is not int or size<=0:
        raise ValueError('Explorer pointer requires a positive integer bundle_size')
    result['bundle_size']=size
    for opt in ('staged_at','promoted_at'):
        if opt in payload:
            if not isinstance(payload[opt],str) or not payload[opt].strip():
                raise ValueError(f'Explorer pointer {opt} must be a non-empty string')
            result[opt]=payload[opt]
    return result


def read_explorer_staged_pointer(client,*,bucket):
    """Read viewer-publications/explorer-staged.json if present, else None. Fails closed if corrupt."""
    require_publication_client(client)
    try:
        raw,_=_read(client,bucket,EXPLORER_STAGED_POINTER)
    except Exception as error:
        if _is_not_found(error):
            return None
        raise
    try:
        payload=json.loads(raw)
    except ValueError as error:
        raise ValueError('Corrupt explorer-staged.json pointer') from error
    return validate_explorer_pointer(payload)


def clear_explorer_staged_pointer(client,*,bucket):
    if not callable(getattr(client,'delete_object',None)):
        return False
    try:
        client.delete_object(Bucket=bucket,Key=EXPLORER_STAGED_POINTER)
        return True
    except Exception as error:
        if _is_not_found(error):
            return False
        raise


def _decode_selector_bytes(raw,response):
    encoding=str(response.get('ContentEncoding') or '').lower()
    if encoding=='gzip':
        decompressor=zlib.decompressobj(16+zlib.MAX_WBITS)
        decoded=decompressor.decompress(raw,CONTROL_BYTES+1)
        if len(decoded)>CONTROL_BYTES or decompressor.unconsumed_tail:
            raise ValueError('Explorer selector exceeds the metadata allowance after decompression')
        decoded+=decompressor.flush()
        if len(decoded)>CONTROL_BYTES:
            raise ValueError('Explorer selector exceeds the metadata allowance after decompression')
        return decoded
    return raw


def verify_explorer_bundle(client,*,bucket,bundle_key,expected_size,expected_sha256):
    """Verify the Explorer browse bundle via HEAD/size and bounded streaming SHA-256.

    Bundles up to ``MAX_INLINE_BUNDLE_SHA_BYTES`` are streamed in 1 MiB chunks and
    checked against ``expected_sha256``. Larger bundles fall back to the HEAD size
    check here; ``deploy-pages.yml`` unconditionally verifies ``bundle_sha256`` via
    ``sha256sum --check`` before extraction.
    """
    _sha(expected_sha256)
    if type(expected_size) is not int or expected_size<=0:
        raise ValueError('Explorer bundle requires a positive integer expected_size')
    try:
        head=client.head_object(Bucket=bucket,Key=bundle_key)
    except Exception as error:
        raise ValueError(f'Staged Explorer bundle is missing or unreadable: {bundle_key}') from error
    if head.get('ContentLength')!=expected_size:
        raise ValueError(
            f'Staged Explorer bundle size mismatch for {bundle_key}: '
            f"expected {expected_size}, got {head.get('ContentLength')!r}"
        )
    if expected_size>MAX_INLINE_BUNDLE_SHA_BYTES:
        return False
    response=client.get_object(Bucket=bucket,Key=bundle_key)
    body=response['Body']
    try:
        hasher=sha256()
        total=0
        while True:
            chunk=body.read(BUNDLE_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            total+=len(chunk)
            if total>expected_size:
                raise ValueError(
                    f'Staged Explorer bundle size mismatch for {bundle_key}: '
                    f'exceeded expected {expected_size} bytes'
                )
            hasher.update(chunk)
    finally:
        body.close()
    if total!=expected_size:
        raise ValueError(
            f'Staged Explorer bundle size mismatch for {bundle_key}: '
            f'expected {expected_size}, read {total}'
        )
    if hasher.hexdigest()!=expected_sha256:
        raise ValueError(f'Staged Explorer bundle SHA-256 mismatch: {bundle_key}')
    return True


def _verify_explorer_pointer_artifacts(client,*,bucket,pointer,label='Staged'):
    """Verify the bundle and selector referenced by a validated Explorer pointer."""
    release_id=pointer['release_id']
    bundle_key=explorer_bundle_key(release_id,pointer['index_sha256'])
    verify_explorer_bundle(
        client,bucket=bucket,bundle_key=bundle_key,
        expected_size=pointer['bundle_size'],expected_sha256=pointer['bundle_sha256'],
    )
    selector_key=explorer_selector_key(pointer['record_pool'],pointer['record_root'])
    raw,response=_read(client,bucket,selector_key)
    decoded=_decode_selector_bytes(raw,response)
    if sha256(decoded).hexdigest()!=pointer['selector_sha256']:
        raise ValueError(f'{label} Explorer selector SHA-256 mismatch: {selector_key}')
    try:
        selector=json.loads(decoded)
    except ValueError as error:
        raise ValueError(f'{label} Explorer selector is invalid JSON: {selector_key}') from error
    if (not isinstance(selector,dict)
            or selector.get('scope')!='archive'
            or selector.get('release_id')!=release_id
            or not isinstance(selector.get('root'),dict)
            or selector['root'].get('sha256')!=pointer['record_root']):
        raise ValueError(f'{label} Explorer selector fields do not match pointer: {selector_key}')


def verify_staged_explorer_pointer(client,*,bucket,release_id):
    """Read-only verification of explorer-staged.json, its bundle, and its selector.

    Returns None when absent, ``{'status': 'skipped', ...}`` when staged for another
    release, or ``{'status': 'verified', 'pointer': ...}`` when valid. Fails closed on
    corrupt pointers, missing/mismatched bundles, or invalid selectors.
    """
    _sha(release_id)
    staged=read_explorer_staged_pointer(client,bucket=bucket)
    if staged is None:
        return None
    if staged['release_id']!=release_id:
        return dict(status='skipped',reason='release_mismatch',staged_release_id=staged['release_id'])
    _verify_explorer_pointer_artifacts(client,bucket=bucket,pointer=staged,label='Staged')
    return dict(status='verified',pointer=staged)


def seed_explorer_live_pointer(client,*,bucket,pointer,overwrite=False):
    """Verify live R2 artifacts and seed viewer-publications/explorer-live.json (no-store)."""
    require_publication_client(client)
    validated=validate_explorer_pointer(pointer)
    _verify_explorer_pointer_artifacts(client,bucket=bucket,pointer=validated,label='Live seed')
    live_payload={k:v for k,v in validated.items() if k!='staged_at'}
    live_payload.setdefault('promoted_at',datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
    encoded=_encoded(live_payload)
    condition={} if overwrite else {'IfNoneMatch':'*'}
    client.put_object(Bucket=bucket,Key=EXPLORER_LIVE_POINTER,Body=encoded,ContentLength=len(encoded),
        ContentType='application/json',CacheControl='no-store',**condition)
    return dict(status='seeded',pointer_key=EXPLORER_LIVE_POINTER,pointer=live_payload)


def commit_staged_explorer_pointer(client,*,bucket,release_id,verified=None):
    """Conditionally write explorer-live.json (no-store) and delete explorer-staged.json."""
    require_publication_client(client)
    _sha(release_id)
    if verified is None:
        verified=verify_staged_explorer_pointer(client,bucket=bucket,release_id=release_id)
    if verified is None or verified.get('status')=='skipped':
        return verified
    if verified.get('status')!='verified' or not isinstance(verified.get('pointer'),dict):
        raise ValueError('Invalid verified Explorer pointer state')
    staged=validate_explorer_pointer(verified['pointer'])
    if staged['release_id']!=release_id:
        raise ValueError(f'Verified Explorer pointer release_id mismatch: {staged["release_id"]}')
    try:
        _,response=_read(client,bucket,EXPLORER_LIVE_POINTER)
    except Exception as error:
        if not _is_not_found(error):
            raise
        condition={'IfNoneMatch':'*'}
    else:
        etag=response.get('ETag')
        if not isinstance(etag,str) or not etag.strip():
            raise ValueError('Live Explorer pointer has no ETag')
        condition={'IfMatch':etag}
    live_payload={k:v for k,v in staged.items() if k!='staged_at'}
    live_payload['promoted_at']=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    encoded=_encoded(live_payload)
    client.put_object(Bucket=bucket,Key=EXPLORER_LIVE_POINTER,Body=encoded,ContentLength=len(encoded),
        ContentType='application/json',CacheControl='no-store',**condition)
    clear_explorer_staged_pointer(client,bucket=bucket)
    return dict(status='promoted',**live_payload)


def promote_staged_explorer_pointer(client,*,bucket,release_id):
    """Verify and promote explorer-staged.json to explorer-live.json when it matches `release_id`."""
    verified=verify_staged_explorer_pointer(client,bucket=bucket,release_id=release_id)
    if verified is None or verified.get('status')=='skipped':
        return verified
    return commit_staged_explorer_pointer(client,bucket=bucket,release_id=release_id,verified=verified)


def _validate_http_url(url,*,allow_loopback_http=True):
    parsed=urlsplit(url)
    loopback=parsed.hostname in {'localhost','127.0.0.1','::1'}
    if (parsed.scheme not in ('https','http')
            or (parsed.scheme=='http' and not (allow_loopback_http and loopback))
            or not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ValueError(f'Invalid SpicyEngine URL: {url!r}')
    return url


def check_spicyengine_health(origin,*,expected_release_id,timeout=15.0,fetcher=None):
    """Query `{origin}/v1/health` and check whether it serves `expected_release_id`."""
    _sha(expected_release_id)
    _validate_http_url(origin)
    health_url=origin.rstrip('/')+'/v1/health'
    if fetcher is not None:
        payload=fetcher(health_url,timeout)
    else:
        req=Request(health_url,headers={'User-Agent':'congressional-tech-release-gate/1','Accept':'application/json'})
        with urlopen(req,timeout=timeout) as response:
            payload=json.load(response)
    if not isinstance(payload,dict):
        raise ValueError('SpicyEngine health response must be a JSON object')
    observed=payload.get('release_id')
    serenedb=payload.get('serenedb')
    connected=True if not isinstance(serenedb,dict) else (serenedb.get('connected') is not False)
    return (observed==expected_release_id and connected),observed,payload


def trigger_spicyengine_sync(sync_url,*,release_id,token=None,timeout=30.0,opener=None):
    """Notify an external SpicyEngine sync hook that `release_id` is staged."""
    _sha(release_id)
    _validate_http_url(sync_url)
    headers={
        'User-Agent':'congressional-tech-release-gate/1',
        'Content-Type':'application/json',
        'Accept':'application/json',
    }
    if token:
        headers['Authorization']=f'Bearer {token}'
    body=_encoded({'release_id':release_id})
    req=Request(sync_url,data=body,headers=headers,method='POST')
    if opener is not None:
        return opener(req,timeout)
    with urlopen(req,timeout=timeout) as response:
        return response.status


def wait_for_spicyengine_sync(origin,*,expected_release_id,trigger=None,timeout_seconds=1200.0,
                              poll_interval=5.0,clock=None,sleep=None,fetcher=None):
    """Ensure SpicyEngine serves `expected_release_id` before flipping the public pointer."""
    _sha(expected_release_id)
    if timeout_seconds<0 or poll_interval<0:
        raise ValueError('SpicyEngine sync timeout and poll interval must be non-negative')
    clock=clock or time.monotonic
    sleep=sleep or time.sleep
    deadline=clock()+timeout_seconds
    last_observed=None
    last_error=None
    triggered=False
    while True:
        try:
            matched,observed,payload=check_spicyengine_health(
                origin,expected_release_id=expected_release_id,fetcher=fetcher)
            last_observed=observed
            last_error=None
            if matched:
                return payload
        except Exception as error:
            last_error=f'{type(error).__name__}: {error}'
        if trigger is not None and not triggered:
            triggered=True
            trigger(expected_release_id)
            continue
        now=clock()
        if now>=deadline:
            raise RuntimeError(
                f'SpicyEngine at {origin} did not serve release {expected_release_id} '
                f'within {timeout_seconds}s (observed={last_observed!r}, error={last_error!r})'
            )
        sleep(min(poll_interval,max(0.0,deadline-now)))


def write_status(client,*,bucket,status,comparison_acceptance=None):
    """Conditionally write the fixed no-store control object, without retry."""
    require_publication_client(client)
    try:
        _,response=_read(client,bucket,STATUS)
    except Exception as error:
        if _status_code(error)!=404:raise
        condition={'IfNoneMatch':'*'}
    else:
        etag=response.get('ETag')
        if not isinstance(etag,str) or not etag.strip():raise ValueError('Archive status has no ETag')
        condition={'IfMatch':etag}
    raw=_encoded(status)
    if status.get('status')!='failed':require_comparison(comparison_acceptance)
    return client.put_object(Bucket=bucket,Key=STATUS,Body=raw,ContentLength=len(raw),
        ContentType='application/json',CacheControl='no-store',**condition)


def _read_pinned_json(pin):
    path=Path(pin['path']);_sha(pin['sha256'])
    if type(pin['size']) is not int or not 0<=pin['size']<=CONTROL_BYTES or path.is_symlink():
        raise ValueError('Invalid pinned model control artifact')
    with path.open('rb') as source:raw=source.read(pin['size']+1)
    if len(raw)!=pin['size'] or sha256(raw).hexdigest()!=pin['sha256']:
        raise ValueError('Pinned model control artifact changed')
    return json.loads(raw),raw


def _candidate(release,manifest_pin,result_pin,*,input_record,receipt_keys):
    """Check actual model metadata; transfer adapters verify known asset identities.

    Release identity remains the archive_format producer's identity. This stage
    rechecks its pinned bytes and native export facts, not a second model formula.
    """
    if Path(manifest_pin['path']).resolve()!=(release/'manifest.json').resolve():
        raise ValueError('Pinned manifest is outside the candidate release')
    manifest,raw=_read_pinned_json(manifest_pin)
    result,_=_read_pinned_json(result_pin)
    if 'error' in result or not isinstance(result.get('outputs'),list) or not isinstance(result.get('queries'),list):
        raise ValueError('Native model result is incomplete or failed')
    if (isinstance(input_record.get('profile'),dict) and input_record['profile'].get('kind')=='seed_v5') or (
            isinstance(manifest.get('origin'),dict) and (manifest['origin'].get('kind')=='seed_v5'
            or manifest['origin'].get('display_only') is True)):
        raise ValueError('Seed manifest requires its pinned seed profile')
    if isinstance(manifest.get('origin'),dict) and manifest['origin'].get('kind')=='converted_catalog':
        # A converted legacy catalog skips the unique document-key check (its
        # documents can share a saved body); it is a parity fixture, never a release.
        raise ValueError('A converted catalog is a parity fixture and is never published')
    for name in ['invariants','model_invariants','url_state_invariants','profile_completeness']:
        checks=[entry for entry in result['queries'] if entry['name']==name]
        if (len(checks)!=1 or len(checks[0]['data'])!=1 or not checks[0]['data'][0]
                or any(type(value) is not int or value!=0 for value in checks[0]['data'][0].values())):
            raise ValueError('Native model check did not pass: '+name)
    release_id=_sha(manifest['release_id'])
    if manifest.get('schema_version')!=1 or not isinstance(manifest.get('files'),list):
        raise ValueError('Invalid archive manifest')
    names=set();listed=0
    for item in manifest['files']:
        name=item['name'];_sha(item['sha256'])
        if (not isinstance(name,str) or not name or name in names or '/' in name or '\\' in name
                or name in {'.','..','manifest.json'} or any(c in name for c in '%?#') or any(ord(c)<32 for c in name)):
            raise ValueError('Invalid candidate file name')
        if (not isinstance(item['md5'],str) or re.fullmatch('[a-f0-9]{32}',item['md5']) is None
                or type(item['rows']) is not int or item['rows']<0
                or type(item['size']) is not int or item['size']<0):
            raise ValueError('Invalid candidate file facts')
        names.add(name)
        if name=='list.parquet':listed+=item['rows']
        source=release/name
        if not source.is_file() or source.is_symlink():raise ValueError('Missing or unsafe candidate asset')
        if name.endswith('.parquet'):
            verify_release_export(item, result['outputs'])
    if release_identity(manifest['schema_version'],manifest['files'])!=release_id:
        raise ValueError('Candidate release identity differs from its content metadata')
    index_policy=(input_record.get('profile') or {}).get('text_index')
    if index_policy is not None or manifest.get('text_index'):
        from viewer_publication.archive_text_index import validate_attachment
        validate_attachment(manifest,release,index_policy.get('definition') if index_policy else None)
    if listed==0:raise ValueError('An empty document list cannot be published')
    return manifest,raw,release_id,result


def _extract_relationship_invariants(native_result):
    """Extract the single relationship_invariants row, preserving malformed/empty/duplicate states."""
    if not isinstance(native_result,dict) or 'queries' not in native_result:
        return None
    queries=native_result['queries']
    if not isinstance(queries,list):
        return {'_error':'relationship_invariants queries entry is malformed'}
    entries=[entry for entry in queries if isinstance(entry,dict) and entry.get('name')=='relationship_invariants']
    if not entries:
        return None
    if len(entries)!=1:
        return {'_error':f'relationship_invariants has {len(entries)} query entries (expected 1)'}
    data=entries[0].get('data')
    if not isinstance(data,list) or len(data)!=1 or not isinstance(data[0],dict):
        return {'_error':'relationship_invariants query entry is empty or malformed'}
    return data[0]


def _invoke_post_flip_sidecar(post_flip_sidecar,status:dict,*,client,bucket:str,release_id:str,manifest:dict,pointer_etag:str|None)->None:
    """Invoke optional additive post-flip sidecar hook without failing or reverting live release."""
    import inspect
    try:
        sig=inspect.signature(post_flip_sidecar)
        params=sig.parameters
        available={'client':client,'bucket':bucket,'release_id':release_id,'manifest':manifest,'status':status,'pointer_etag':pointer_etag}
        if any(p.kind==inspect.Parameter.VAR_KEYWORD for p in params.values()):
            result=post_flip_sidecar(**available)
        else:
            kw={name:available[name] for name,p in params.items()
                if name in available and p.kind in {inspect.Parameter.POSITIONAL_OR_KEYWORD,inspect.Parameter.KEYWORD_ONLY}}
            pos=[p for p in params.values() if p.kind in {inspect.Parameter.POSITIONAL_ONLY,inspect.Parameter.POSITIONAL_OR_KEYWORD}]
            if kw:
                result=post_flip_sidecar(**kw)
            elif len(pos)==1 and not any(p.kind==inspect.Parameter.KEYWORD_ONLY and p.default is inspect.Parameter.empty for p in params.values()):
                result=post_flip_sidecar(status)
            else:
                result=post_flip_sidecar()
        if isinstance(result,dict):
            merged={'status':result.get('status') or 'published'}
            merged.update({k:v for k,v in result.items() if k!='status'})
            status['ddk_sidecar']=merged
        else:
            status['ddk_sidecar']={'status':'published'}
    except Exception as error:
        status['ddk_sidecar']={'status':'failed','error_type':type(error).__name__,'error':str(error)}

def _is_spent_cause_record(release_causes, *, live, release_id, store, live_entries=None, max_depth=64):
    """Return True only when a pinned cause record's candidate is live or a verified live ancestor.

    A record targeting today's candidate (`cand == release_id`) or today's live base (`base == live`)
    is never treated as spent. Ancestry is rooted strictly in immutable `base_release.release_id`
    links under `viewer-publications/releases/<id>/inputs/<digest>.json` (never mutable pointer
    fields such as `previous_release_id`), recognizing records left pinned 2+ unattended nights
    after a gated cutover while staying fail-closed on rollbacks, unrelated releases, and storage
    transport errors (ct-pz32).
    """
    if not isinstance(release_causes, dict) or live is None:
        return False
    cand = release_causes.get('candidate_release_id')
    if not isinstance(cand, str) or DIGEST.fullmatch(cand) is None:
        return False
    if cand == release_id or release_causes.get('base_release_id') == live:
        return False
    if cand == live:
        return True
    visited = {live}
    queue = deque()

    def _enqueue_base(rec):
        base_rec = rec.get('base_release') if isinstance(rec, dict) else None
        parent = base_rec.get('release_id') if isinstance(base_rec, dict) else None
        if isinstance(parent, str) and DIGEST.fullmatch(parent) is not None and parent not in visited:
            visited.add(parent)
            queue.append(parent)
            return parent == cand
        return False

    if live_entries is not None:
        for item in live_entries:
            if isinstance(item, dict) and _enqueue_base(item.get('record')):
                return True
    else:
        queue.append(live)

    scanned = 0
    while queue and scanned < max_depth:
        rid = queue.popleft()
        if rid == cand:
            return True
        scanned += 1
        prefix = PREFIX + rid + '/inputs/'
        try:
            keys = sorted({
                key for key in store.keys(prefix)
                if re.fullmatch(re.escape(prefix) + '[a-f0-9]{64}[.]json', key)
            })
        except Exception as error:
            if _is_not_found(error):
                continue
            raise
        for key in keys:
            try:
                raw = store.get(key)
            except Exception as error:
                if _is_not_found(error):
                    continue
                raise
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(rec, dict) or rec.get('input_digest') != key[len(prefix):-5]:
                continue
            if _enqueue_base(rec):
                return True
    return False


def publish_candidate(*,client,engine,bucket,work,release,manifest_pin,result_pin,
                      input_record,receipt_keys,pointer,expected_etag,public_origin,contract,canary,measured_release_id=None,comparison_acceptance=None,asset_journal=None,
                      base_release=None,release_causes=None,link_history_dirs=(),first_release=False,automatic_captures=None,
                      automatic_qualifications=(),automatic_unreadable=(),selected_pointer_reconciled=False,receipt_client=None,
                      stage_only=False,pre_flip_sync=None,post_flip_sidecar=None,declared_changes=None):
    """Upload a pinned model candidate and use the existing reader gates and CAS.

    The caller owns actual model planning, completeness and early skip. This stage
    accepts actual pinned native artifacts. Only external storage/engine and reader
    probe adapters are injected; no model or admission policy callback is accepted.
    Gates 1 and 2 (release_gate) compare the candidate with `base_release`, the
    fetched copy of the pinned live release, before any contract, upload or flip.
    `receipt_client` reads raw receipts for the automatic proof (one GET per new receipt,
    thousands on a backlog night); the job passes a client whose reads retry, since `client`
    must keep a single attempt for its writes.
    """
    require_publication_client(client)
    started=perf_counter();failure=None
    status=dict(status='failed',input_digest=input_record.get('input_digest'),release_id=None,
        live_release=None,live_release_basis='unknown',rows={},bytes=0,durations={})
    try:
        origin=urlsplit(public_origin)
        if origin.scheme!='https' or not origin.netloc or origin.username or origin.password or origin.query or origin.fragment:
            raise ValueError('Production canary requires an HTTPS public origin without credentials')
        live=_sha(pointer['release_id']) if pointer is not None else None
        if ((expected_etag is not None and (not isinstance(expected_etag,str) or not expected_etag.strip())) or
                (live is not None and expected_etag is None)):
            raise ValueError('Outgoing pointer and ETag must be pinned together')
        status.update(live_release=live,live_release_basis='pinned_at_start')
        require_comparison(comparison_acceptance)
        store=NativeArchiveStore(client=client,engine=engine,bucket=bucket,work=Path(work)/'uploads',comparison_acceptance=comparison_acceptance,asset_journal=asset_journal)
        receipt_keys=sorted(set(receipt_keys))
        digest=input_digest(receipt_keys=receipt_keys,provenance=input_record['provenance'],
            profile=input_record['profile'],entity_digests=input_record['entity_digests'],
            extra_pins=extra_pins_for_snapshots(input_record.get('snapshots')))
        if input_record.get('input_digest')!=digest:raise ValueError('Input record semantic identity differs')
        manifest,raw,release_id,native_result=_candidate(Path(release),manifest_pin,result_pin,
            input_record=input_record,receipt_keys=receipt_keys)
        if measured_release_id is not None:
            if _sha(measured_release_id)!=release_id:
                raise ValueError('Measured site targets identify a different release')
        if automatic_captures is not None:
            from viewer_publication.recording_pages import verified_export
            recording_export=verified_export(native_result,Path(result_pin['path']).parent)
        status.update(release_id=release_id,rows={item['name']:item['rows'] for item in manifest['files']},
            bytes=sum(item['size'] for item in manifest['files']))
        if release_id==live:
            write_input_receipts(store,release_id,digest,input_record,receipt_keys)
            if input_record['entity_digests']:
                previous=pointer.get('previous_release_id') if pointer else None
                pairs=_collect_spicy_generations(client,store,bucket,live=live,previous=previous,candidate_digests=input_record['entity_digests'])
                write_spicy_generations(client,bucket=bucket,generations=pairs)
            status['status']='release_unchanged'
            if selected_pointer_reconciled:status['live_release_basis']='selected_pointer_reconciled'
            return dict(status)
        if live is not None:
            if first_release:raise ValueError('A first release cannot replace a live release')
            if base_release is None:raise ValueError('Gates 1 and 2 require the fetched live release')
            fetch_release(client_reader(client,bucket,live),live,base_release,
                          candidate_dir=Path(release),candidate_manifest=manifest)
        elif not first_release:
            # A missing or legacy-format pointer is not proof that nothing was published:
            # the gates would check nothing. Only an explicit, recorded bootstrap may proceed.
            raise ValueError('No live release to compare with; a first release must be declared (first_release)')
        else:
            # The declaration is checked, not trusted: no other release may exist under the
            # prefix (this candidate's own objects from an interrupted attempt are allowed).
            token=None
            while True:
                request=dict(Bucket=bucket,Prefix=PREFIX)
                if token is not None:request['ContinuationToken']=token
                page=client.list_objects_v2(**request)
                # Only engine releases count (PREFIX + 64-hex id); legacy viewer files under the same
                # prefix and this candidate's own objects from an interrupted attempt do not.
                if any(re.match(re.escape(PREFIX)+'[a-f0-9]{64}/',item['Key']) and not item['Key'].startswith(PREFIX+release_id+'/')
                       for item in page.get('Contents',[])):
                    raise ValueError('first_release declared, but releases already exist under '+PREFIX)
                token=page.get('NextContinuationToken')
                if not page.get('IsTruncated') or not token:break
            status['first_release']=True
        automatic=None
        live_entries=None
        if automatic_captures is not None and live is not None:
            # ct-ud0b: unattended nightly publication. The live receipt set comes from the live
            # release's own input records; raw lines are read from the raw bucket, never the model.
            from viewer_publication.receipt_pins import kept_input_records
            from viewer_publication.release_gate import automatic_causes, cause_evidence_pin
            entries,_=kept_input_records(store,[live])
            live_entries=entries
            held={key for entry in entries for key in entry['receipt_keys']}
            def read_object(key):
                body=(receipt_client or client).get_object(Bucket=bucket,Key=key)['Body']
                try:return body.read()
                finally:body.close()
            def automatic(report, *, diff=None):
                # The traced proof decides every night it can read; a night that also changed existing
                # rows goes to the data-only rule (ct-pz32). See data_only_night.unattended_causes.
                from viewer_publication.data_only_night import data_only_causes,recaptured_pages,unattended_causes
                from viewer_publication.release_gate import capture_job,new_recording_pages
                def recording_pages(videos,new):
                    return new_recording_pages(videos,new,export=recording_export,read_receipt=read_object,read_object=read_object,
                        meetings=Path(release)/'meetings.parquet',
                        trace=lambda keys:capture_job(Path(work)/'recording-pages',engine,automatic_captures,keys=keys)['trace'])
                found,stopped,facts=unattended_causes(report,
                    traced=lambda value:automatic_causes(value,base_release,Path(release),engine=engine,
                        captures=automatic_captures,live_receipt_keys=held,read_receipt=read_object,work=Path(work)/'automatic',
                        candidate_receipt_keys=receipt_keys,recording_export=recording_export,read_object=read_object,
                        qualification_files=automatic_qualifications,diff=diff),
                    data_only=lambda value:data_only_causes(value,candidate_record=input_record,live_records=entries,
                        candidate_receipt_keys=receipt_keys,base_dir=base_release,candidate_dir=Path(release),
                        qualification_files=automatic_qualifications,unreadable_files=automatic_unreadable,
                        recording_page_proof=recording_pages,read_receipt=read_object,
                        # A page captured again at its own address is proven from the raw receipt that stored it.
                        link_proof=lambda rule,new:recaptured_pages(rule,base_release,Path(release),new_receipts=new,read_receipt=read_object,
                            trace=lambda keys:capture_job(Path(work)/'recaptures',engine,automatic_captures,keys=keys)['trace'])))
                if facts is None:return found,stopped
                # The gate's own verdict reads these as it reads the model's published corrections.
                report['link_rule']['proven_corrections']=[*report['link_rule'].get('proven_corrections',[]),*facts['proven_corrections']]
                evidence=Path(work)/'data-only-night.json'
                write_atomic_bytes(evidence,(json.dumps(facts,indent=1)+'\n').encode())
                report['data_only_night']=cause_evidence_pin(evidence)
                return [dict(entry,evidence=[report['data_only_night']]) for entry in found],[]
        # A cause record whose candidate is already live or a verified ancestor of live is spent:
        # it names no later comparison, and left pinned it would refuse unattended nights after a
        # gated release (ct-pz32).
        if _is_spent_cause_record(release_causes,live=live,release_id=release_id,
                store=store,live_entries=live_entries):
            release_causes=None
        rel_invariants=_extract_relationship_invariants(native_result)
        active_declared=declared_changes if declared_changes is not None else load_declared_changes()
        require_release_gates(Path(base_release) if live is not None else None,Path(release),release_causes,
            report_path=Path(work)/'release-gate.json',history=link_history_dirs,automatic=automatic,
            declared_changes=active_declared,relationship_invariants=rel_invariants)
        status['release_gates']='passed'
        contract_receipt=contract(release_id=release_id,release=Path(release),manifest=manifest)
        validate_receipt(contract_receipt,release_id=release_id,name='contract',manifest_origin=manifest.get('origin'))
        write_input_receipts(store,release_id,digest,input_record,receipt_keys)
        def uploaded_canary():
            begin=perf_counter();prefix=PREFIX+release_id+'/'
            for item in manifest['files']:
                store.upload_file(prefix+item['name'],Path(release)/item['name'],item,
                    content_type=('application/vnd.apache.parquet' if item['name'].endswith('.parquet')
                                  else 'application/vnd.sqlite3' if item['name'].endswith('.sqlite') else 'application/json'))
            store.upload_file(prefix+'manifest.json',manifest_pin['path'],
                dict(sha256=sha256(raw).hexdigest(),md5=md5(raw).hexdigest(),size=len(raw)),content_type='application/json')
            if input_record['entity_digests']:
                previous=pointer.get('previous_release_id') if pointer else None
                pairs=_collect_spicy_generations(client,store,bucket,live=live,previous=previous,candidate_digests=input_record['entity_digests'])
                write_spicy_generations(client,bucket=bucket,generations=pairs)
            status['durations']['upload']=perf_counter()-begin
            return canary(release_id=release_id,public_origin=public_origin.rstrip('/'),manifest=manifest)
        begin=perf_counter()
        if stage_only:
            canary_receipt=uploaded_canary()
            validate_receipt(canary_receipt,release_id=release_id,name='canary',manifest_origin=manifest.get('origin'))
            require_comparison(comparison_acceptance)
            detail_entry=next((f for f in manifest['files'] if f['name']=='detail.parquet'),None)
            write_staged_pointer(client,bucket=bucket,release_id=release_id,previous_release_id=live,detail_entry=detail_entry)
            status['durations']['stage']=perf_counter()-begin
            status.update(status='staged',live_release=live,live_release_basis='staged_before_flip')
            return dict(status,staged=dict(
                release_id=release_id,
                previous_release_id=live,
                expected_etag=expected_etag,
                contract_receipt=contract_receipt,
                canary_receipt=canary_receipt,
                manifest=manifest,
            ))
        transfer=gate_and_flip(client,bucket=bucket,release_id=release_id,previous_release_id=live,expected_etag=expected_etag,
            contract=lambda:contract_receipt,canary=uploaded_canary,manifest_origin=manifest.get('origin'),comparison_acceptance=comparison_acceptance,
            before_flip=pre_flip_sync)
        if not isinstance(transfer.etag,str) or not transfer.etag.strip():
            status.update(live_release=None,live_release_basis='unacknowledged_pointer_write')
            raise ValueError('Publication requires an acknowledged pointer ETag')
        clear_staged_pointer(client,bucket=bucket)
        status['durations']['gates_and_flip']=perf_counter()-begin
        status.update(status='published',live_release=release_id,live_release_basis=(
            'selected_pointer_reconciled' if transfer.reconciled else 'conditional_flip_acknowledged'))
        if post_flip_sidecar is not None:
            _invoke_post_flip_sidecar(
                post_flip_sidecar,status,client=client,bucket=bucket,release_id=release_id,
                manifest=manifest,pointer_etag=transfer.etag,
            )
        return dict(status)
    except BaseException as error:
        failure=error;status['error_type']=type(error).__name__
        raise
    finally:
        status['durations']['total']=perf_counter()-started
        try:write_status(client,bucket=bucket,status=status,comparison_acceptance=comparison_acceptance)
        except BaseException:
            if failure is None:raise
            failure.add_note('Archive status update also failed')


def commit_staged_release(*,client,bucket,release_id,previous_release_id,expected_etag,
                          contract_receipt,canary_receipt,manifest,pre_flip_sync=None,comparison_acceptance=None,
                          post_flip_sidecar=None):
    """Commit the conditional live pointer for a release already uploaded and canary-checked."""
    require_publication_client(client)
    require_comparison(comparison_acceptance)
    _sha(release_id)
    if previous_release_id is not None:
        _sha(previous_release_id)
    remote_raw,_=_read(client,bucket,PREFIX+release_id+'/manifest.json')
    remote_manifest=json.loads(remote_raw)
    if remote_manifest.get('release_id')!=release_id or release_identity(remote_manifest['schema_version'],remote_manifest['files'])!=release_id:
        raise ValueError('Staged remote archive manifest differs from expected release_id')
    status=dict(
        status='failed',
        release_id=release_id,
        live_release=previous_release_id,
        live_release_basis='staged_before_flip',
        rows={item['name']:item['rows'] for item in manifest['files']},
        bytes=sum(item['size'] for item in manifest['files']),
        durations={},
    )
    started=perf_counter();failure=None
    try:
        transfer=gate_and_flip(
            client,
            bucket=bucket,
            release_id=release_id,
            previous_release_id=previous_release_id,
            expected_etag=expected_etag,
            contract=lambda:contract_receipt,
            canary=lambda:canary_receipt,
            manifest_origin=manifest.get('origin'),
            comparison_acceptance=comparison_acceptance,
            before_flip=pre_flip_sync,
        )
        if not isinstance(transfer.etag,str) or not transfer.etag.strip():
            status.update(live_release=None,live_release_basis='unacknowledged_pointer_write')
            raise ValueError('Publication requires an acknowledged pointer ETag')
        clear_staged_pointer(client,bucket=bucket)
        status.update(
            status='published',
            live_release=release_id,
            live_release_basis='selected_pointer_reconciled' if transfer.reconciled else 'conditional_flip_acknowledged',
            pointer_etag=transfer.etag,
        )
        if post_flip_sidecar is not None:
            _invoke_post_flip_sidecar(
                post_flip_sidecar,status,client=client,bucket=bucket,release_id=release_id,
                manifest=manifest,pointer_etag=transfer.etag,
            )
        return dict(status)
    except BaseException as error:
        failure=error;status['error_type']=type(error).__name__
        raise
    finally:
        status['durations']['total']=perf_counter()-started
        try:write_status(client,bucket=bucket,status=status,comparison_acceptance=comparison_acceptance)
        except BaseException:
            if failure is None:raise
            failure.add_note('Archive status update also failed')

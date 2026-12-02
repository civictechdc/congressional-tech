"""Append-only provenance records, pinned local-only import stages, and the engine job helpers they run on."""
from contextlib import nullcontext
from datetime import datetime
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory,mkdtemp
from urllib.parse import urlsplit
from uuid import uuid4

from congress_shared.custody import custody_identity,issue_verified_file,verify_local_file

from congress_api.retention.body_store import BodyStore,LocalAdapter,R2Adapter,validate_record
from congress_api.retention.receipt_privacy import cut_paths


KINDS=frozenset({'recoveries','reviews','unreadable','org_decisions'})
VERDICTS=frozenset({'hide','duplicate_of','title_override','kind_override','withdraw'})
ORG_VERDICTS=frozenset({'same','different','unsure','withdraw'})
TARGET_REQUIREMENTS=frozenset({'historical_exact','requested_content','current_official_counterpart'})
RECOVERY_V2_FIELDS=frozenset({'recovery_record_version','target_requirement','acceptance_status',
                              'acceptance_policy','qualification_sha256'})


def instant(value):
    if not isinstance(value,str):raise ValueError('An explicit source timestamp is required')
    try: stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError:raise ValueError('Invalid timestamp') from None
    if stamp.tzinfo is None:raise ValueError('Timestamp must include its timezone')
    return stamp


def timestamp_key(value):
    return instant(value).strftime('%Y%m%dT%H%M%S%z')


def validate_provenance(kind,row):
    if kind not in KINDS or not isinstance(row,dict):raise ValueError('Unsupported provenance kind')
    if kind=='unreadable':
        identities=set(row)&{'body_sha256','record_sha'}
        if len(identities)!=1:raise ValueError('Unreadable decision needs one input identity')
        required={'id','parser','parser_version','reason','decided_by','decided_at','supersedes'}|identities
    elif kind=='org_decisions':
        required={'id','subject','verdict','object','note','reviewer','decided_at','supersedes'}
    else:
        required=({'id','target','verdict','value','note','reviewer','decided_at','supersedes'} if kind=='reviews' else
            {'id','original_url','recovered_url','recovered_filename','body_sha256','kind','match_basis',
             'evidence_sha256','identity_note','decided_by','decided_at','supersedes'})
        if kind=='recoveries' and set(row)&RECOVERY_V2_FIELDS:
            required |= RECOVERY_V2_FIELDS
    if set(row)!=required or not isinstance(row['id'],str) or not row['id'].strip():
        raise ValueError('Incomplete provenance record')
    def text(name,*,nullable=False,allow_blank=False):
        value=row[name]
        if nullable and value is None:return
        if not isinstance(value,str) or (not allow_blank and not value.strip()):
            raise ValueError('Invalid provenance '+name)

    def url(name,*,nullable=False):
        if nullable and row[name] is None:return
        text(name)
        try:parts=urlsplit(row[name])
        except ValueError:raise ValueError('Invalid provenance '+name) from None
        if parts.scheme not in {'http','https'} or not parts.netloc:
            raise ValueError('Invalid provenance '+name)

    def digest(name,*,nullable=False):
        value=row[name]
        if nullable and value is None:return
        if not isinstance(value,str) or re.fullmatch('[0-9a-fA-F]{64}',value) is None:
            raise ValueError('Invalid provenance '+name)

    instant(row['decided_at'])
    if row['supersedes'] is not None and (not isinstance(row['supersedes'],str) or not row['supersedes'].strip()
                                         or row['supersedes']==row['id']):
        raise ValueError('Invalid superseded decision')
    if kind=='unreadable':
        identity=next(iter(identities))
        digest(identity)
        if re.fullmatch('[0-9a-f]{64}',row[identity]) is None:
            raise ValueError('Unreadable identity must be canonical lowercase SHA-256')
        for name in ('parser','parser_version','reason','decided_by'):text(name)
        if (re.fullmatch('[a-z][a-z0-9_]*',row['reason']) is None
                or (row['reason']=='withdrawn' and row['supersedes'] is None)):
            raise ValueError('Invalid unreadable reason')
    elif kind=='reviews':
        verdict=row['verdict']
        if (not isinstance(verdict,str) or verdict not in VERDICTS or not isinstance(row['target'],str)
                or re.fullmatch('[0-9a-f]{16}',row['target']) is None):
            raise ValueError('Invalid review target or verdict')
        text('reviewer')
        text('note',nullable=True,allow_blank=True)
        value=row['value']
        if ((verdict=='kind_override' and (not isinstance(value,list) or not value or
                any(not isinstance(v,str) or not v for v in value)))
            or verdict=='duplicate_of' and (not isinstance(value,str) or not re.fullmatch('[0-9a-f]{16}',value))
            or verdict=='title_override' and (not isinstance(value,str) or not value)
            or verdict=='hide' and type(value) is not bool
            or verdict=='withdraw' and (value is not None or row['supersedes'] is None)):
            raise ValueError('Invalid review value')
    elif kind=='org_decisions':
        verdict=row['verdict']
        if not isinstance(verdict,str) or verdict not in ORG_VERDICTS:
            raise ValueError('Invalid org decision verdict')
        if (not isinstance(row['subject'],str)
                or re.fullmatch(r'(?:(?:bag|witness):)?[0-9a-f]{16}',row['subject']) is None):
            raise ValueError('Invalid org decision subject')
        if (not isinstance(row['object'],str)
                or re.fullmatch(r'(?:(?:org|bag):[0-9a-f]{16}|wikidata:Q[0-9]+)',row['object']) is None):
            raise ValueError('Invalid org decision object')
        if verdict=='withdraw' and row['supersedes'] is None:
            raise ValueError('Withdrawing an org decision requires supersedes')
        text('note')
        text('reviewer')
    else:
        url('original_url')
        url('recovered_url',nullable=True)
        digest('body_sha256')
        digest('evidence_sha256',nullable=True)
        text('kind')
        text('decided_by')
        text('match_basis',nullable=True)
        text('recovered_filename',nullable=True,allow_blank=True)
        text('identity_note',nullable=True,allow_blank=True)
        if 'recovery_record_version' in row:
            if type(row['recovery_record_version']) is not int or row['recovery_record_version']!=2:
                raise ValueError('Invalid recovery record version')
            if not isinstance(row['target_requirement'],str) or row['target_requirement'] not in TARGET_REQUIREMENTS:
                raise ValueError('Invalid recovery target requirement')
            if row['acceptance_status'] != ('rejected' if row['kind']=='rejected' else 'accepted'):
                raise ValueError('Recovery acceptance status disagrees with kind')
            text('acceptance_policy')
            if not isinstance(row['qualification_sha256'],str) or re.fullmatch('[0-9a-f]{64}',row['qualification_sha256']) is None:
                raise ValueError('Invalid recovery qualification identity')
            if row['evidence_sha256'] is None:
                raise ValueError('Recovery acceptance requires evidence identity')
    validate_record(row)
    def paths(value):
        if isinstance(value,str) and cut_paths(value)[1]:raise ValueError('Local path in public provenance')
        if isinstance(value,dict):
            for k,v in value.items():paths(k);paths(v)
        elif isinstance(value,list):
            for child in value:paths(child)
    paths(row)
    return row


def _put_identical(store,key,path):
    """Reconcile create-only provenance against exact frozen bytes after a lost ACK."""
    try:return store.put(key,path,'application/x-ndjson')
    except Exception:
        import hashlib
        with Path(path).open('rb') as source:md5=hashlib.file_digest(source,'md5').hexdigest()
        existing=store.adapter.head(key)
        if existing is None or existing.get('size')!=Path(path).stat().st_size or existing.get('etag','').strip('"')!=md5:
            raise
        return None


def write_records(store,kind,records,*,timestamp):
    if kind=='unreadable':raise ValueError('Use content-qualified import_unreadable for unreadable decisions')
    if not isinstance(timestamp,str) or not re.fullmatch('[0-9A-Za-z+_.-]+',timestamp):
        raise ValueError('Invalid provenance timestamp key')
    key=f'provenance/{kind}/{timestamp}.jsonl'
    with TemporaryDirectory(prefix='raw-provenance-') as temporary:
        path=Path(temporary)/'records.jsonl'
        count=0;seen=set()
        with path.open('x',encoding='utf-8') as out:
            for row in records:
                validate_provenance(kind,row)
                if row['id'] in seen:raise ValueError('Duplicate provenance decision ID')
                seen.add(row['id'])
                out.write(json.dumps(row,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')
                count+=1
        if not count:raise ValueError('Empty provenance batch')
        _put_identical(store,key,path)
    return key,count



def import_unreadable(store, decisions_path, *, decided_at, expected=None,cache=None):
    """Validate and freeze producer decisions, then import exact bytes create-only."""
    from congress_api.retention.provenance_inventory import MAX_OBJECT_BYTES
    stamp=timestamp_key(decided_at)
    with TemporaryDirectory(prefix='raw-unreadable-') as temporary:
        frozen=Path(temporary)/'decisions.jsonl'
        digest=sha256();count=0;size=0;seen=set()
        with Path(decisions_path).open('rb') as source,frozen.open('xb') as out:
            while line:=source.readline(MAX_OBJECT_BYTES+1-size):
                if size+len(line)>MAX_OBJECT_BYTES:
                    raise ValueError('Unreadable import exceeds its byte limit')
                row=validate_provenance('unreadable',json.loads(line))
                if row['id'] in seen:raise ValueError('Duplicate unreadable decision ID')
                seen.add(row['id'])
                out.write(line);digest.update(line);size+=len(line);count+=1
        if not count:raise ValueError('Empty unreadable batch')
        if expected is not None and expected!=dict(sha256=digest.hexdigest(),size=size):
            raise ValueError('Reviewed unreadable decisions changed before import')
        key='provenance/unreadable/'+stamp+'-'+digest.hexdigest()+'.jsonl'
        remote=isinstance(getattr(store,'adapter',None),R2Adapter)
        if remote:
            root=Path(cache) if cache is not None else Path(decisions_path).resolve().parent/'unreadable-cache'
            root.mkdir(parents=True,exist_ok=True)
            persistent=Path(mkdtemp(prefix='ack-',dir=root))/'decisions.jsonl'
            frozen.replace(persistent);frozen=persistent
        before=custody_identity(frozen)
        result=store.put(key,frozen,'application/x-ndjson')
        if custody_identity(frozen)!=before:
            raise ValueError('Unreadable decisions changed during durable import')
        if remote:
            # These exact frozen bytes were validated above and acknowledged by
            # the single-PUT boundary. No GET or post-write reread is required.
            custody=issue_verified_file(frozen,dict(sha256=digest.hexdigest(),bytes=size,md5=result.md5))
            public=dict(key=key,path=str(frozen),sha256=digest.hexdigest(),size=size,etag=result.md5)
            store.remember_provenance(public,custody)
    return dict(key=key,records=count,sha256=digest.hexdigest(),size=size,
                **(dict(etag=result.md5) if remote else {}))


def local_unreadable_inventory(store):
    """List current decision filenames once, without reading their records."""
    if not isinstance(store,BodyStore) or not isinstance(store.adapter,LocalAdapter):
        raise ValueError('Execution requires a current unreadable inventory reader')
    root=store.adapter.root.resolve()
    return [dict(key=p.relative_to(root).as_posix(),path=str(p))
            for p in sorted((root/'provenance/unreadable').glob('*.jsonl'))]


def imported_unreadable_provenance(imported,store,path):
    """Bind the acknowledged import to verified local bytes and private custody."""
    if isinstance(getattr(store,'adapter',None),R2Adapter):
        try:public,custody,_=store._provenance_cache[imported['key']]
        except KeyError:raise ValueError('Acknowledged unreadable import lacks frozen cache custody') from None
        if any(public[k]!=imported[k] for k in ('sha256','size','etag')):
            raise ValueError('Acknowledged unreadable provenance differs from import')
        custody.require(public['path'])
        return dict(public),custody
    if isinstance(getattr(store,'adapter',None),LocalAdapter):
        path=store.adapter.root/imported['key']
    try:
        custody=verify_local_file(path,expected_sha256=imported['sha256'],expected_size=imported['size'])
    except (OSError,ValueError):
        raise ValueError('Acknowledged unreadable provenance changed or disappeared') from None
    public=dict(key=imported['key'],sha256=imported['sha256'],size=imported['size'],
                path=str(custody.path),etag=None)
    store.remember_provenance(public,custody)
    return public,custody


def record_review(store,record,*,timestamp):
    return write_records(store,'reviews',[record],timestamp=timestamp)[0]


def ephemeral_fsync_enabled(durable_fsync=None):
    """Whether local scratch/journal writes should call os.fsync().

    Honors explicit booleans first, then ``CONGRESS_DURABLE_FSYNC`` (1/true/yes vs
    0/false/no), and skips per-file fsync storms on ephemeral GitHub Actions runners
    (``GITHUB_ACTIONS=true``) while keeping atomic temp-file ``os.replace()``.
    """
    if durable_fsync is not None:
        return bool(durable_fsync)
    env_val = os.environ.get('CONGRESS_DURABLE_FSYNC')
    if env_val is not None:
        token = env_val.strip().lower()
        if token in {'1', 'true', 'yes', 'on'}:
            return True
        if token in {'0', 'false', 'no', 'off', ''}:
            return False
    return os.environ.get('GITHUB_ACTIONS') != 'true'


def durable_json(path, value, *, durable_fsync=None):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    sync=ephemeral_fsync_enabled(durable_fsync)
    temporary=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    with temporary.open('x') as target:
        json.dump(value,target,ensure_ascii=False,separators=(',',':'),sort_keys=True)
        target.flush()
        if sync:
            os.fsync(target.fileno())
    os.replace(temporary,path)
    if sync:
        descriptor=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(descriptor)
        finally:os.close(descriptor)


def file_pin(path):
    with Path(path).open('rb') as source:
        digest=file_digest(source,'sha256').hexdigest()
        return dict(sha256=digest,size=source.tell())


def stage_records(root,kind,records,*,decided_at):
    root=Path(root)
    key,count=write_records(BodyStore(LocalAdapter(root)),kind,records,timestamp=timestamp_key(decided_at))
    return key,count


def finish_stage(root,*,kind,provenance,records,inputs,extra=None):
    root=Path(root)
    value=dict(version=1,kind=kind,provenance=provenance,records=records,inputs=inputs,
               files=[dict(path=provenance,**file_pin(root/provenance))],**(extra or {}))
    durable_json(root/'manifest.json',value)
    return value


def load_stage(root):
    root=Path(root)
    if root.is_symlink():raise ValueError('Stage root must not be a symlink')
    root=root.resolve()
    value=json.loads((root/'manifest.json').read_text())
    if value.get('version')!=1 or value.get('kind') not in KINDS or not value.get('files'):
        raise ValueError('Invalid provenance stage')
    seen=set();count=0
    for item in value['files']:
        relative=Path(item['path']);path=(root/relative).resolve()
        if relative.is_absolute() or '..' in relative.parts or not path.is_relative_to(root) or item['path'] in seen:
            raise ValueError('Unsafe provenance stage path')
        seen.add(item['path'])
        if not item['path'].startswith('provenance/'+value['kind']+'/') or not item['path'].endswith('.jsonl'):
            raise ValueError('Wrong provenance stage prefix')
        if file_pin(path)!={k:item[k] for k in ('sha256','size')}:raise ValueError('Staged provenance changed')
        if value['kind']=='unreadable' and item['path']!=('provenance/unreadable/'+
                timestamp_key(value.get('decided_at'))+'-'+item['sha256']+'.jsonl'):
            raise ValueError('Unreadable stage is not content-qualified')
        with path.open() as source:
            for line in source:
                validate_provenance(value['kind'],json.loads(line));count+=1
    if count!=value['records']:raise ValueError('Stage record count differs')
    for item in value.get('artifacts',[]):
        relative=Path(item['path']);path=(root/relative).resolve()
        if relative.is_absolute() or '..' in relative.parts or not path.is_relative_to(root):
            raise ValueError('Unsafe staged artifact path')
        if file_pin(path)!={k:item[k] for k in ('sha256','size')}:
            raise ValueError('Staged import evidence changed')
    return root,value


def apply_staged(root,store):
    root,value=load_stage(root)
    for item in value['files']:
        if value['kind']=='unreadable':
            import_unreadable(store,root/item['path'],decided_at=value['decided_at'],
                expected={name:item[name] for name in ('sha256','size')})
        else:
            _put_identical(store,item['path'],root/item['path'])
    return dict(objects=len(value['files']),records=value['records'])


# JSONL staging serializes source records only. Every join/selection/export below
# is a declarative engine job; Python never matches rows across inputs.
def field(name,kind):
    return dict(name=name,data_type=kind,nullable=True,dict_id=0,dict_is_ordered=False,metadata={})


def struct(**fields):return {'Struct':[field(k,v) for k,v in fields.items()]}
def list_of(kind):return {'List':field('item',kind)}


def json_input(directory,table_name,records,**fields):
    import gzip
    path=Path(directory)/(table_name+'.jsonl.gz')
    with gzip.open(path,'wt',encoding='utf-8') as out:
        for row in records:out.write(json.dumps(row,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')
    return dict(name=table_name,kind='json_lines',files=[dict(key=table_name,path=str(path))],
                schema=dict(fields=[field(k,v) for k,v in fields.items()],metadata={}))


def parquet_output(root,name,sql,order):
    return dict(name=name,path=str(Path(root)/(name+'.parquet')),sql=sql,
        settings=dict(profile='whole',row_group_rows=65536,order_by=[dict(field=k) for k in order],
            columns=[],dictionary_columns=[],delta_columns=[],created_by='docspec raw provenance v1',footer_limit=512<<10))


def _run_job_raw(root,engine,*,inputs,steps,outputs,queries=()):
    from congress_api.lake.model_sql import check_relations
    check_relations(inputs,steps)
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    path=root/'job.json'
    path.write_text(json.dumps(dict(scratch=str(root/'native'),inputs=inputs,steps=steps,
                                   outputs=outputs,queries=list(queries)),separators=(',',':')))
    result=engine.run_job(path,log=root/'engine.log')
    (root/'result.json').write_text(json.dumps(result,separators=(',',':')))
    return result


def run_job(root,engine,*,inputs,steps,outputs,queries=()):
    """Run one engine job in `root`, leaving `job.json`, the engine's stderr in `engine.log`, and `result.json`.

    `engine.log` is this job's own metric lines and error text. The model build submits its job itself
    (`viewer_publication.archive_format`) and keeps no such log yet (ct-zlj6)."""
    result=_run_job_raw(root,engine,inputs=inputs,steps=steps,outputs=outputs,queries=queries)
    return {query['name']:query['data'] for query in result.get('queries',[])}


def bounded_engine(engine,directory,**ceilings):
    """The same pinned runtime with each named limit at most its ceiling; the derived `limits.json` sits in `directory`.

    An engine already within every ceiling is returned as it is. A runtime without limits cannot run a
    native job at all, so it passes through and the engine's own refusal keeps its order. Close a returned
    engine that is not the one passed in."""
    if getattr(engine,'limits',None) is None:return engine
    limits=json.loads(Path(engine.limits).read_text())
    for name in ceilings:
        if type(limits.get(name)) is not int or limits[name]<=0:
            raise ValueError(f'A bounded engine requires positive native {name}')
    if all(limits[name]<=ceiling for name,ceiling in ceilings.items()):return engine
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    path=directory/'limits.json'
    path.write_text(json.dumps({**limits,**{name:min(limits[name],ceiling) for name,ceiling in ceilings.items()}},indent=2)+'\n')
    return engine.with_limits(path)


QUERY_MEMORY_BYTES=2<<30
QUERY_SCRATCH_BYTES=2<<30


def _query_job(engine,queries,tables,*,memory_bytes=QUERY_MEMORY_BYTES,scratch_bytes=QUERY_SCRATCH_BYTES,work=None):
    """One throwaway `run_job` of `queries` over `tables`: no steps, no outputs, memory and scratch lowered.

    The engine plans no DDL or DML in a job query, so nothing is written outside the job's folder. `work`
    keeps the job (`job.json`, `engine.log`, `result.json`, and `limits.json` when a limit was lowered) and
    must be absent or empty, so no
    earlier run's file sits beside it. Otherwise the folder is temporary and removed on return; dev.py turns
    the watchdog's TERM into a return, and a KILLed query leaves at most `scratch_bytes` of spill behind."""
    from congress_api.lake.tables import table_input
    inputs=[table_input(name,source) for name,source in tables.items()]
    if work is not None and Path(work).is_dir() and any(Path(work).iterdir()):
        raise ValueError(f'{work} is not empty: a kept query needs a folder of its own')
    with nullcontext(work) if work is not None else TemporaryDirectory(prefix='docspec-query-') as root:
        bounded=bounded_engine(engine,root,memory_bytes=memory_bytes,scratch_bytes=scratch_bytes)
        try:
            result=_run_job_raw(root,bounded,inputs=inputs,steps=[],outputs=[],queries=queries)
            return {entry['name']:entry for entry in result.get('queries',[])}
        finally:
            if bounded is not engine:bounded.close()


def query_result(engine,sql,tables,**options):
    """Column names and rows of one read-only statement over `tables` (name: Parquet path or exact table pin).

    The engine refuses a statement whose result schema repeats a column name (`invalid_sql`, ct-pyai) and
    records `columns` in the statement's output order alongside each row's sorted JSON map, so rows come
    back in the statement's column order without a planning pre-pass. Values are the engine's JSON: binary
    as lowercase hex, timestamps as RFC 3339 text. The result must fit the runtime's `max_metadata_bytes`,
    and the engine charges its Arrow batches and serialized JSON buffer to the memory pool. Options are
    `_query_job`'s. A pin is read through whatever object connection `engine` has: none for a local runtime."""
    entry=_query_job(engine,[dict(name='query',sql=sql)],tables,**options)['query']
    columns=entry['columns']
    rows=entry['data']
    if rows and sorted(rows[0])!=sorted(columns):
        raise ValueError(f'The engine returned columns {sorted(rows[0])}, its schema names {columns}')
    return columns,[{name:row[name] for name in columns} for row in rows]


def query(engine,sql,tables,**options):
    """Rows of one read-only statement over `tables`, in the statement's column order (`query_result`)."""
    return query_result(engine,sql,tables,**options)[1]


def explain(engine,sql,tables,*,analyze=False,**options):
    """The engine's plans for `sql` by plan type (`logical_plan`, `physical_plan`); nothing is run.

    With `analyze` the statement runs and its plan says what each operator did (`Plan with Metrics`)."""
    sql=('EXPLAIN ANALYZE ' if analyze else 'EXPLAIN ')+sql
    return {row['plan_type']:row['plan'] for row in _query_job(engine,[dict(name='plan',sql=sql)],tables,**options)['plan']['data']}


def parquet_records(path):
    import pyarrow.parquet as pq
    with pq.ParquetFile(path) as source:
        for batch in source.iter_batches(batch_size=1024):
            yield from batch.to_pylist()


def active_unreadable_where(table='unreadable', alias='u'):
    """SQL predicate for non-withdrawn, non-superseded unreadable records."""
    return (f"coalesce({alias}.reason,'')<>'withdrawn' "
            f"AND NOT EXISTS (SELECT 1 FROM {table} s WHERE s.supersedes={alias}.id)")


def active_unreadable_rows(rows):
    """Filter validated unreadable dicts to active (non-withdrawn, non-superseded) decisions."""
    items = list(rows)
    superseded = {row.get('supersedes') for row in items if row.get('supersedes')}
    return [row for row in items if row['id'] not in superseded and row.get('reason') != 'withdrawn']


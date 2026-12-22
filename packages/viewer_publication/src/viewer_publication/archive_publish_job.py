"""Plan or execute the one guarded archive publication path."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
from tempfile import TemporaryDirectory
from uuid import UUID,uuid4

from congress_api.lake.daily import DAILY_CAPTURE_RECORDS
from congress_api.retention.body_store import validate_key
from congress_api.retention.derived_files import file_identity,check_identity
from viewer_publication.archive_model_job import (
    load_spec as load_model_spec,validate_spec as validate_model_spec,_local,_pin,
    TABLES,OPTIONAL_TABLES,ENTITY_TABLES,EXPLORER_TABLES,PROVENANCE,provenance_record_kind,provenance_etag_md5,
)
from viewer_publication.recording_pages import EXPORT as RECORDING_LINKS_EXPORT, verified_export
from viewer_publication.receipt_pins import receipt_list
from viewer_publication.archive_comparison_acceptance import ComparisonAcceptance,require_comparison

ROOT=Path(__file__).resolve().parents[4]
SITE=ROOT/'apps/site'
# Base daily pins and the optional meeting/appearance pair.
ALL_TABLES=(*TABLES,*ENTITY_TABLES)
FIELDS={'version','model_spec','bucket','work','public_origin','receipt_keys','provenance','run',
        'contract_next_release','targets'}
METADATA_BYTES=1<<20
# Gate 3 (ct-tk10): raw receipt lines through every producer to release files.
END_TO_END=['scripts/dev.py','test','production-offline','--path',
    'packages/viewer_publication/tests/test_release_end_to_end.py','--','-q']


def _expected_entity_versions():
    from congress_api.lake import appearance_records,meeting_records
    return {
        'meeting_records':meeting_records.current_versions(),
        'appearance_records':appearance_records.current_versions(),
    }


def completed_daily_inputs(template,production,records):
    """Bind only a completed producer's fresh pins and complete receipt set."""
    if not isinstance(production,dict) or production.get('status')!='completed':
        raise ValueError('Publication requires completed daily production')
    pins=production.get('pins');keys=production.get('receipt_keys');versions=production.get('currentversions')
    if (not isinstance(pins,dict) or set(pins)-set(DAILY_CAPTURE_RECORDS) not in (set(TABLES),set(ALL_TABLES))
            or not isinstance(keys,list) or any(not isinstance(key,str) for key in keys)
            or keys!=sorted(set(keys)) or not isinstance(versions,dict)
            or not {'parsers','filename_readings'}<=versions.keys()):
        raise ValueError('Daily publication requires fresh pins, complete receipt keys and definitions')
    if not isinstance(versions.get('parsers'),dict):
        raise ValueError('Daily publication requires page parser versions')
    from congress_api.lake.compatible_versions import DERIVED_PARSERS
    merged_parsers=dict(versions['parsers'])
    template_parsers=template.get('parser_versions') or {}
    # The readings head retains settled derived rows when their daily pass is disabled.
    for name in DERIVED_PARSERS:
        if name in versions:
            merged_parsers[name]=versions[name]
        elif name in template_parsers:
            merged_parsers[name]=template_parsers[name]
    if 'meeting_records' in pins or 'appearance_records' in pins:
        for entity_name,expected_ver in _expected_entity_versions().items():
            ver=versions.get(entity_name)
            if not isinstance(ver,dict) or ver!=expected_ver:
                raise ValueError(f'Daily publication {entity_name} producer version differs from current source-scoped definitions')
            if entity_name in pins:
                merged_parsers[entity_name]=dict(ver)
    # Unchanged entity and Explorer selectors keep their pinned parser definitions.
    for name in (*ENTITY_TABLES,*EXPLORER_TABLES):
        if name not in pins and template.get(name) is not None and name in template_parsers:
            merged_parsers[name]=dict(template_parsers[name])
    for name,module in DAILY_CAPTURE_RECORDS.items():
        if name in pins:
            version=versions.get(name)
            if version!=module.current_versions():
                raise ValueError(f'Daily publication {name} producer version differs from current definitions')
            merged_parsers[name]=dict(version)
        elif template.get(name) is not None and name not in merged_parsers:
            merged_parsers[name]=dict(template['parser_versions'][name])
    receipt_list(keys)
    value=dict(template,parser_versions=merged_parsers,catalog_version=versions['filename_readings'])
    for name in pins:
        if (not isinstance(pins[name],dict)
                or set(pins[name])!={'metadata_location','table_uuid','snapshot','schema_id'}):
            raise ValueError('Invalid daily native table pin')
        value[name]=dict(pins[name],kind='native_table')
    selected={};families={family:[] for family in PROVENANCE.values()}
    for row in records:
        _pin(row,{'key','path','etag','sha256','size'})
        kind=provenance_record_kind(row['key'])
        if kind is None or row['key'] in selected:raise ValueError('Daily records must have distinct recognized keys')
        provenance_etag_md5(row['etag'])
        selected[row['key']]=row
        families[kind].append({k:v for k,v in row.items() if k!='etag'})
    produced=production.get('provenance')
    if not isinstance(produced,dict) or set(produced)!={'recoveries','reviews','unreadable'}:
        raise ValueError('Daily production requires complete decision provenance')
    for kind,rows in produced.items():
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise ValueError('Invalid daily decision provenance')
        actual={key:row for key,row in selected.items() if provenance_record_kind(key)==kind}
        if (len(rows)!=len(actual) or {row.get('key') for row in rows}!=set(actual)
                or any(row!=actual[row['key']] for row in rows)):
            raise ValueError('Daily provenance differs from checked records and acknowledged imports')
    for name,kind in PROVENANCE.items():value[name]=sorted(families[kind],key=lambda row:row['key'])
    # Recording decisions only feed the Explorer tables, which daily does not produce; the
    # template carries those pins when a release has them, so the decisions go with them.
    if not all(value.get(name) is not None for name in EXPLORER_TABLES):value['recording_decision_files']=[]
    if not all(value.get(name) is not None for name in ENTITY_TABLES):
        value['org_decision_files']=[]
        value.pop('include_org_entities',None)
        value.pop('publish_org_entities',None)
        value.pop('include_wikidata_links',None)
    return validate_model_spec(value,base=Path.cwd()),list(keys)


def produce_daily_inputs(template,daily,*,engine,raw_store,producer_records=None,retain=False):
    """Run the maintained producer once against one complete raw snapshot."""
    from congress_api.lake.daily import produce_daily,_validate as validate_daily
    from congress_api.retention.body_store import BodyStore,LocalAdapter
    from congress_api.retention.provenance_inventory import provenance_inventory
    from congress_api.retention.qualification_facts import (
        import_qualifications,load_qualification_facts,reconcile_store_receipt_qualifications,
        retry_retained_qualifications,
    )
    from corpus_recovery.qualification import qualify as run_qualify
    if not isinstance(daily,dict) or daily.get('provenance')!={kind:[] for kind in ['recoveries','reviews','unreadable']}:
        raise ValueError('Daily publication selects provenance from the current raw inventory')
    validate_daily(daily,engine,raw_store)
    work=Path(daily['work']).resolve()
    if work.exists() or work.is_symlink():raise ValueError('Daily production work must be fresh')
    snapshot=provenance_inventory(raw_store,work=work.with_name(work.name+'-provenance'),
        include_verification_history=True)
    full={row['key']:row for row in snapshot.metadata()}
    records=snapshot.qualify([key for key in full if provenance_record_kind(key) is not None])
    selected=dict(daily,provenance={kind:[row for row in records if provenance_record_kind(row['key'])==kind]
        for kind in ['recoveries','reviews','unreadable']})
    # Bodies are read from raw_store itself unless the spec pins an inventory; an empty
    # inventory made every new body a pending read, so daily publication never got past readings.
    if selected.get('body_inventory') is not None and not Path(selected['body_inventory']).exists():
        raise ValueError('The pinned daily body inventory is absent: '+str(selected['body_inventory']))
    production=produce_daily(selected,engine=engine,raw_store=raw_store,producer_records=producer_records)
    summary={key:production.get(key) for key in ['status','pins','receipt_keys','new_receipt_keys','currentversions','producers','carried']}
    summary_path=work/'daily-summary.json'
    if retain:
        from viewer_publication.archive_controller import _save_continuation
        _save_continuation(summary_path,summary)
    else:
        with summary_path.open('x') as target:json.dump(summary,target,sort_keys=True)
    new_receipts=list(production.get('new_receipt_keys') or [])
    is_completed=production['status']=='completed'
    reconcile_new=bool(template.get('recovery_requirements') is not None and new_receipts)
    if not is_completed and not reconcile_new:return dict(status=production['status'],daily=summary)
    prov_work=work.with_name(work.name+'-provenance')
    body_reader=BodyStore(LocalAdapter(daily['local_root'])) if daily.get('local_root') else raw_store
    cache_dir=work/'qualification-cache'
    sources=[row for row in records if provenance_record_kind(row['key'])=='qualifications']
    if template.get('body_qualifications') is not None:
        sources.append(template['body_qualifications'])
    existing_quals=load_qualification_facts(sources)
    if reconcile_new:
        local_paths={
            item['key']:item['path']
            for item in (daily.get('receipt_inventory') or ())
            if isinstance(item,dict) and isinstance(item.get('key'),str) and isinstance(item.get('path'),str)
        }
        for rk in new_receipts:
            copied=work/'receipts'/rk
            if copied.is_file():
                local_paths[rk]=copied
        reconcile_store_receipt_qualifications(
            raw_store,existing_loaded=existing_quals,qualify_fn=run_qualify,
            cache_dir=cache_dir,work=work/'qualification-reconcile',
            decided_at=daily['decided_at'],receipt_keys=new_receipts,
            local_receipt_paths=local_paths,body_store=body_reader,
            persist=True,remember=is_completed,provenance_cache=prov_work)
    if not is_completed:return dict(status=production['status'],daily=summary)
    if existing_quals['stale_facts']:
        # The body may have arrived many nights ago. Replay it independently of
        # the receipt delta and preserve the old facts under their original pins.
        replayed=retry_retained_qualifications(body_reader,existing_quals['stale_facts'],
            qualify_fn=run_qualify,cache_dir=cache_dir,work=work/'qualification-replay')
        settled=[fact for fact in replayed if not fact['retryable']]
        import_qualifications(raw_store,settled,decided_at=daily['decided_at'],cache=prov_work,remember=True)
    records=snapshot.rows()
    model,keys=completed_daily_inputs(template,production,records)
    if existing_quals['stale_facts']:
        load_qualification_facts([*sources, *(row for row in model['qualification_files'] if row['key'] not in full)],
            require_replays=True)
    for row in records:
        if row['key'] not in full:
            if provenance_record_kind(row['key']) not in {'unreadable','qualifications'}:
                raise ValueError('Unexpected daily provenance addition')
            full[row['key']]=dict(key=row['key'],etag=row['etag'],size=row['size'])
    provenance=[dict(key=key,etag=full[key]['etag']) for key in sorted(full)]
    handoff={}
    if retain:
        from congress_api.lake.receipt_inventory import retained_discovery,receipt_metadata_digest
        deferred=receipt_metadata_digest(retained_discovery(work/'receipt-discovery'),exclude=keys)
        _save_continuation(summary_path,dict(summary,publication=dict(
            records=records,provenance=provenance,deferred=deferred)))
        handoff['daily_summary_sha256']=sha256(summary_path.read_bytes()).hexdigest()
    return dict(status='ready',model=model,receipt_keys=keys,daily=summary,provenance=provenance,
        verified_files=snapshot.verified(),**handoff)


def resume_daily_inputs(template,daily,*,publish_work):
    """Rebind the completed daily inputs before consulting the current selection."""
    from viewer_publication.archive_controller import _read_continuation
    _,checkpoint=_read_continuation(publish_work,daily=True)
    summary_path=Path(daily['work'])/'daily-summary.json'
    if summary_path.is_symlink():raise ValueError('Retained daily summary must be a regular file')
    raw=summary_path.read_bytes()
    digest=sha256(raw).hexdigest()
    if digest!=checkpoint['daily_summary_sha256']:
        raise ValueError('Retained daily summary differs from the model continuation')
    summary=json.loads(raw)
    retained=summary.pop('publication',None) if isinstance(summary,dict) else None
    if not isinstance(retained,dict) or set(retained)!={'records','provenance','deferred'}:
        raise ValueError('Retained daily summary lacks complete publication inputs')
    records=retained['records']
    model,keys=completed_daily_inputs(template,dict(summary,provenance={
        kind:[row for row in records if provenance_record_kind(row['key'])==kind]
        for kind in ('recoveries','reviews','unreadable')}),records)
    return dict(status='ready',model=model,receipt_keys=keys,daily=summary,
        provenance=retained['provenance'],verified_files=None,daily_summary_sha256=digest,
        deferred_receipt_digest=retained['deferred'])


def _require_current_daily(daily,retained,*,engine,raw_store,work):
    from congress_api.lake.receipt_inventory import R2ReceiptStore,discover_receipts,receipt_metadata_digest
    from congress_api.lake.tables import resolve_tables
    from viewer_publication.archive_controller import PublicationInputsChanged
    heads=resolve_tables(engine=engine,work=work/'heads',catalog_root=daily['catalog_root'],tables=daily['tables'])
    if heads!=retained['daily']['pins']:
        raise PublicationInputsChanged('Daily catalog heads changed since the retained candidate')
    adapter=raw_store.adapter
    rows=discover_receipts(R2ReceiptStore(adapter.client,adapter.bucket),daily['receipt_families'],
        existing=heads['captures'],engine=engine,work=work/'receipt-discovery')
    if receipt_metadata_digest(rows)!=retained['deferred_receipt_digest']:
        raise PublicationInputsChanged('Daily receipt selection changed since the retained candidate')


def nightly_spec(spec,root):
    """Put the Mac's active candidate outside worktree cleanup using the same publisher."""
    if not spec.get('_daily',{}).get('receipt_families') or spec.get('resume'):
        raise ValueError('Nightly work requires daily receipt-family discovery')
    root=Path(root).resolve()
    work=root/'archive-publish'
    model=dict(spec['_model'],output=str(root/'archive-release'),scratch=str(root/'archive-model'))
    if model.get('text_index'):
        model['text_index']=dict(model['text_index'],work=os.environ.get('CONGRESS_TEXT_INDEX_WORK',str(root.parent/'text-index-work')))
    resume=(work/'completed-model.json').exists() or (
        (work/'model-intent.json').exists() and (Path(model['output'])/'manifest.json').exists())
    return dict(spec,work=str(work),_model=model,_daily=dict(spec['_daily'],work=str(root/'archive-daily')),
                _nightly=True,resume=resume)


# ct-31qi: a hosted runner keeps nothing, so a re-run after a gate stop rebuilt the same candidate
# (about 22 minutes and 10 GiB). The publish workflow carries these paths to the next run in the
# Actions cache: what a resumed publish reads besides the run's own fresh inputs. Of the model's
# evidence (1.4 GB on 2026-11-12) the gates read only these files (release_gate.automatic_causes);
# an evidence file missing on a resume can only refuse a gate, never pass one.
KEPT_EVIDENCE=(RECORDING_LINKS_EXPORT,)


def kept_candidate_paths(work,model):
    """The checkpoint, the base record a resume after the flip writes again, the release, the native
    result and the kept gate evidence."""
    work,scratch=Path(work),Path(model['scratch'])
    return [work/'completed-model.json',work/'base-release-record.json',Path(model['output']),
            scratch/'result.json',*(scratch/'evidence'/name for name in KEPT_EVIDENCE)]


def _kept_candidate_damage(work,model,engine):
    """Why a kept candidate cannot be resumed, from local files only; None when it can.

    The controller's own reader and definition check, then every file the checkpoint pins, every
    release file and each kept evidence file against the bytes its build recorded. Input identity
    and the selected release stay the controller's to compare.
    """
    from viewer_publication.archive_controller import _read_continuation,_require_model_definition,_stage_paths
    from congress_api.retention.provenance import file_pin
    try:
        source,checkpoint=_read_continuation(work)
        stage=_stage_paths(None,model_spec=model,work=work)
        if source.name!='completed-model.json' or _stage_paths(checkpoint.get('stage'),model_spec=model,work=work)!=stage:
            return 'the checkpoint is not a completed model in this run\'s stage'
        _require_model_definition(checkpoint,engine)
        output,scratch=Path(stage['output']),Path(stage['scratch'])
        held=[(output/'manifest.json',checkpoint['manifest_pin']),(scratch/'result.json',checkpoint['result_pin'])]
        if any(Path(pin['path'])!=path for path,pin in held):return 'the checkpoint pins files outside its stage'
        result=json.loads((scratch/'result.json').read_text())
        held+=[(output/item['name'],item) for item in json.loads((output/'manifest.json').read_text())['files']]
        for path,item in held:
            if file_pin(path)!={key:item[key] for key in ('sha256','size')}:return 'kept file differs from its build: '+path.name
        verified_export(result,scratch)
    except (ValueError,OSError,KeyError,TypeError) as error:
        return str(error) or type(error).__name__
    return None


def publish_kept_candidate(publish,*,work,model,engine):
    """Resume the kept candidate when it is this run's; otherwise discard it and build fresh.

    `publish(resume)` runs the controller. A damaged kept candidate, or one built from other model
    definitions, is never resumed. The controller compares the rest before anything is uploaded:
    other inputs or another selected release raise PublicationInputsChanged. Both paths reach the
    same gates, contract, upload, canary and conditional flip, and a candidate already live is
    recorded, not published again.
    """
    from viewer_publication.archive_controller import PublicationInputsChanged
    work=Path(work);owned=[work,Path(model['output']),Path(model['scratch'])]
    if not any(path.exists() or path.is_symlink() for path in owned):return publish(False)
    reason=(_kept_candidate_damage(work,model,engine) if (work/'completed-model.json').is_file()
            else 'no completed model checkpoint')
    if reason is None:
        print('Resuming the kept candidate if its inputs are this run\'s',file=sys.stderr)
        try:return publish(True)
        except PublicationInputsChanged as error:reason=str(error)
    print('Building fresh; kept candidate discarded: '+reason,file=sys.stderr)
    for path in owned:
        if path.is_symlink() or path.is_file():path.unlink()
        elif path.exists():shutil.rmtree(path)
    return publish(False)


def _metadata_pin(value,base):
    if isinstance(value,str) or (isinstance(value,dict) and set(value)=={'path'}):
        raw_value=value if isinstance(value,str) else value['path']
        if not isinstance(raw_value,str) or not raw_value.strip() or urlsplit(raw_value).scheme:
            raise ValueError('Expected an explicit local path')
        if (Path(base)/raw_value).is_symlink():
            raise ValueError('Publication metadata must be a regular file')
        path=_local(raw_value,base)
        file_path=Path(path)
        if file_path.is_symlink():raise ValueError('Publication metadata must be a regular file')
        if file_path.stat().st_size>METADATA_BYTES:raise ValueError('Publication metadata exceeds the small JSON allowance')
        identity=file_identity(file_path)
        return dict(path=path,sha256=identity['sha256'],size=identity['bytes'])
    _pin(value,{'path','sha256','size'})
    if value['size']>METADATA_BYTES:raise ValueError('Publication metadata exceeds the small JSON allowance')
    return dict(value,path=_local(value['path'],base))


def _verify_metadata(pin):
    if isinstance(pin,str):
        path=Path(pin);expected=None
    elif isinstance(pin,dict) and 'path' in pin:
        path=Path(pin['path'])
        if 'sha256' in pin or 'size' in pin:
            _pin(pin,{'path','sha256','size'})
            expected=dict(sha256=pin['sha256'],bytes=pin['size'])
        elif set(pin)=={'path'}:
            expected=None
        else:
            raise ValueError('Publication metadata pin has unknown fields')
    else:
        raise ValueError('Publication metadata pin must be a path or object')
    if path.is_symlink():raise ValueError('Publication metadata must be a regular file')
    if path.stat().st_size>METADATA_BYTES:raise ValueError('Publication metadata exceeds the small JSON allowance')
    identity=file_identity(path)
    if expected is not None:
        check_identity(identity,expected,str(path))
    return identity


def _read_metadata(pin):
    identity=_verify_metadata(pin)
    value=json.loads(Path(pin['path']).read_text())
    identity.require(pin['path'])
    return value,identity


def load_spec(path):
    """Read only the publisher/model descriptions and current code definitions."""
    path=Path(path).resolve();value=json.loads(path.read_text())
    if not isinstance(value,dict):raise ValueError('Publication job spec must be an object')
    if value.get('status')=='blocked':
        if set(value)!={'status','reason'} or not isinstance(value['reason'],str) or not value['reason'].strip():
            raise ValueError('Blocked publication job requires exactly its reason')
        return value
    if set(value)-FIELDS-{'site_dist','daily','model_kind','comparison_acceptance','resume','release_causes','link_history','first_release','producers','automatic_causes'}:raise ValueError('Publication job has unknown fields')
    if not FIELDS<=value.keys() or type(value['version']) is not int or value['version']!=1:
        raise ValueError('Publication job requires version 1 and all explicit inputs')
    base=path.parent
    result=dict(value)
    if type(value.get('resume',False)) is not bool:raise ValueError('Publication resume must be boolean')
    if value.get('resume') and 'daily' in value:raise ValueError('Daily publication resume requires the scheduled candidate directory')
    kind=value.get('model_kind','raw')
    if kind!='raw':raise ValueError('Unknown publication model_kind')
    result['model_kind']=kind
    if 'comparison_acceptance' in value:
        selected=value['comparison_acceptance']
        if kind!='raw' or 'daily' in value:raise ValueError('Comparison acceptance selects only an explicit raw model publication')
        if (not isinstance(selected,dict) or set(selected)!={'receipt','mapping_digest'} or
                not isinstance(selected['mapping_digest'],str) or re.fullmatch('[a-f0-9]{64}',selected['mapping_digest']) is None):
            raise ValueError('Comparison acceptance requires its receipt pin and mapping digest')
        result['comparison_acceptance']=dict(receipt=_metadata_pin(selected['receipt'],base),mapping_digest=selected['mapping_digest'])
    for name in ['model_spec','targets']:result[name]=_metadata_pin(value[name],base)
    # Gates 1 and 2: the committed cause record for this candidate, and the earlier
    # releases whose keys seed the ledger when the live release has none.
    if 'release_causes' in value:result['release_causes']=_metadata_pin(value['release_causes'],base)
    producers=value.get('producers',{})
    if not isinstance(producers,dict):raise ValueError('producers must map each pinned table to its record pin')
    result['producers']={name:_metadata_pin(pin,base) for name,pin in producers.items()}
    history=value.get('link_history',[])
    if (not isinstance(history,list) or len(set(history))!=len(history)
            or any(not isinstance(item,str) or re.fullmatch('[a-f0-9]{64}',item) is None for item in history)):
        raise ValueError('link_history must list distinct 64-hex release IDs')
    result['link_history']=list(history)
    if type(value.get('first_release',False)) is not bool:raise ValueError('first_release must be boolean')
    if type(value.get('automatic_causes',False)) is not bool:raise ValueError('automatic_causes must be boolean')
    if value.get('first_release') and history:raise ValueError('A first release has no link history')
    for name in ['work','contract_next_release']:result[name]=_local(value[name],base)
    result['site_dist']=_local(value['site_dist'],base) if 'site_dist' in value else str(SITE/'dist')
    origin=urlsplit(value['public_origin']) if isinstance(value['public_origin'],str) else None
    if (origin is None or origin.scheme!='https' or not origin.hostname or origin.username or origin.password
            or origin.query or origin.fragment or origin.path not in {'','/'}
            or any(char.isspace() or ord(char)<32 for char in value['public_origin'])):
        raise ValueError('Publication requires an HTTPS public origin without a path or credentials')
    # Accessing port also refuses malformed authorities before any SDK construction.
    try:origin.port
    except ValueError:raise ValueError('Invalid HTTPS public origin') from None
    result['public_origin']=value['public_origin'].rstrip('/')
    if not isinstance(value['bucket'],str) or re.fullmatch('[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]',value['bucket']) is None:
        raise ValueError('Invalid archive bucket')
    if not isinstance(value['receipt_keys'],list):raise ValueError('Publication receipt keys must be a list')
    receipt_list(value['receipt_keys'])
    if not isinstance(value['run'],dict) or not value['run']:raise ValueError('Publication requires explicit run metadata')
    if 'expected_release_id' in value['run']:
        expected=value['run']['expected_release_id']
        if not isinstance(expected,str) or re.fullmatch('[a-f0-9]{64}',expected) is None:
            raise ValueError('Invalid expected publication release ID')
    if not isinstance(value['provenance'],list):raise ValueError('Publication provenance must be a list')
    seen=set()
    for item in value['provenance']:
        if (not isinstance(item,dict) or set(item)!={'key','etag'} or not isinstance(item['key'],str)
                or not item['key'].startswith('provenance/') or not isinstance(item['etag'],str) or not item['etag'].strip()
                or item['key'] in seen):raise ValueError('Publication requires distinct provenance keys and ETags')
        validate_key(item['key']);seen.add(item['key'])
    result['_model_identity']=_verify_metadata(result['model_spec'])
    result['_model']=load_model_spec(result['model_spec']['path'])
    result['_model_identity'].require(result['model_spec']['path'])
    if result['_model'].get('status')=='blocked':return result['_model']
    if 'comparison_acceptance' in result and result['_model']['captures'].get('kind')!='native_table':raise ValueError('Comparison acceptance requires the exact native capture selector')
    directories=[Path(result['work']),Path(result['_model']['output']),Path(result['_model']['scratch'])]
    if 'daily' in value:
        if value['receipt_keys'] or value['provenance']:
            raise ValueError('Daily publication derives receipt and provenance identities from production')
        result['daily']=_metadata_pin(value['daily'],base)
        daily,result['_daily_identity']=_read_metadata(result['daily'])
        if (not isinstance(daily,dict) or daily.get('provenance')!={kind:[] for kind in ['recoveries','reviews','unreadable']}):
            raise ValueError('Daily publication selects provenance from the current raw inventory')
        if daily.get('catalog_root','missing') is not None:
            raise ValueError('Daily publisher requires its configured remote lake catalog')
        from congress_api.lake.daily import derived_scopes
        derived_scopes(daily)
        # body_inventory and local_root are optional (daily reads bodies through raw_store
        # unless the spec pins an inventory); only paths that are given are resolved.
        for name in ['work','body_inventory','local_root']:
            if name=='work' or daily.get(name) is not None:
                daily[name]=_local(daily.get(name),Path(result['daily']['path']).parent)
        result['_daily']=daily
        daywork=Path(daily['work']);directories.extend([daywork,daywork.with_name(daywork.name+'-provenance')])
    if any(left.is_relative_to(right) or right.is_relative_to(left)
           for index,left in enumerate(directories) for right in directories[index+1:]):
        raise ValueError('Publication work, model output and model scratch must be separate')
    return result


def _producer_ledger(spec, client):
    from congress_api.lake.producer_records import ProducerRecords
    anchors = {}
    for name, entry in spec.get('producers', {}).items():
        identity = _verify_metadata(entry)
        anchors[name] = Path(entry['path']).read_bytes()
        identity.require(entry['path'])
    return ProducerRecords(anchors, client=client, bucket=spec['bucket']), anchors


def _prove_selected_producers(model, engine, work, ledger, anchors):
    from viewer_publication.producer_proof import find_records, require_producers
    return require_producers(model, engine=engine, work=work,
                             records=find_records(model, ledger, anchors), ledger=ledger)


def check_candidate_inputs(spec, *, client, engine, work):
    """Run the publisher's producer check against the inputs of a completed frozen model."""
    from congress_api.retention.provenance import file_pin
    from viewer_publication.archive_publish import _candidate
    from viewer_publication.producer_proof import ROW_VERSIONED

    if '_daily' in spec:
        raise ValueError('Review requires the resolved frozen model and its producer records')
    model = spec['_model']
    release = Path(model['output'])
    scratch = Path(model['scratch'])
    profile = json.loads((scratch / 'profile.json').read_text())
    def pin(path):
        return dict(path=str(path), **file_pin(path))
    manifest, _, release_id, _ = _candidate(
        release, pin(release / 'manifest.json'), pin(scratch / 'result.json'),
        input_record=profile, receipt_keys=spec['receipt_keys'])
    for entry in manifest['files']:
        if file_pin(release / entry['name']) != {key: entry[key] for key in ('sha256', 'size')}:
            raise ValueError('Reviewed candidate file changed: ' + entry['name'])

    tables = {'captures', *ROW_VERSIONED}
    built = {name: value for name, value in profile['snapshots'].items() if name in tables}
    selected = {name: model[name] for name in tables if model.get(name) is not None}
    if built.keys() != selected.keys():
        raise ValueError('Candidate and publication spec have different producer inputs')
    for name, selector in selected.items():
        if selector.get('kind') == 'parquet':
            actual = dict(kind='parquet', **file_pin(selector['path']))
            expected = {k: v for k, v in selector.items() if k != 'path'}
            observed = {k: v for k, v in built[name].items() if k != 'path'}
            if actual != expected or actual != observed:
                raise ValueError('Candidate Parquet input differs from its producer selection: ' + name)
        elif {k: v for k, v in built[name].items() if k != 'name'} != selector:
            raise ValueError('Candidate snapshot differs from its producer selection: ' + name)
    if profile['profile']['parser_versions'] != model['parser_versions']:
        raise ValueError('Candidate parser versions differ from its producer selection')
    ledger, anchors = _producer_ledger(spec, client)
    report = _prove_selected_producers(model, engine, work, ledger, anchors)
    return dict(candidate_release=release_id, model_spec_sha256=spec['model_spec']['sha256'],
                producer_checks=report)


def _public_configuration(path):
    path=Path(path)
    if path.stat().st_size>METADATA_BYTES:raise ValueError('Publication destination metadata is oversized')
    identity=file_identity(path);value=json.loads(path.read_text());identity.require(path)
    if not isinstance(value,dict):raise ValueError('Invalid publication destination configuration')
    return value,identity


def publication_configuration(path,*,bucket):
    """Read public destination metadata; never read the credential file.

    The model keeps its lake scope. A derived upload runtime changes only the
    owned object prefix, using the same explicit R2 account/bucket and native pins.
    """
    from docspec_client.client import runtime_paths
    path=Path(path).resolve();settings,runtime_identity=_public_configuration(path)
    if not settings.get('remote'):raise ValueError('Publication requires an explicitly configured remote native engine')
    settings=runtime_paths(settings,path.parent)
    remote,remote_identity=_public_configuration(settings['remote'])
    properties=remote.get('properties');references=remote.get('secret_env')
    allowed={'uri','warehouse','s3.endpoint','s3.region','s3.path-style-access',
             's3.disable-ec2-metadata','s3.disable-config-load','docspec.namespace-generation'}
    if (set(remote)!={'owned_prefix','properties','secret_env'} or not isinstance(properties,dict)
            or set(properties)-allowed or any(not isinstance(value,str) for value in properties.values())
            or not isinstance(references,dict)
            or not {'token','s3.access-key-id','s3.secret-access-key'}<=references.keys()
            or references.keys()-{'token','s3.access-key-id','s3.secret-access-key','s3.session-token'}
            or any(not isinstance(key,str) or not isinstance(value,str)
                   or re.fullmatch('DOCSPEC_[A-Z0-9_]+',value) is None for key,value in references.items())):
        raise ValueError('Publication destination requires public properties and explicit secret environment references')
    endpoint=properties.get('s3.endpoint')
    account=(re.fullmatch(r'https://([a-f0-9]{32})\.r2\.cloudflarestorage\.com',endpoint)
             if isinstance(endpoint,str) else None)
    scope=remote.get('owned_prefix')
    if (account is None or properties.get('s3.region')!='auto' or not isinstance(scope,str)
            or re.fullmatch(re.escape('s3://'+bucket+'/__r2_data_catalog/')+r'[A-Za-z0-9][A-Za-z0-9_.-]*/?',scope) is None):
        raise ValueError('Publication destination must be one explicit R2 account, bucket and lake namespace')
    account=account[1]
    if (properties.get('uri')!='https://catalog.cloudflarestorage.com/'+account+'/'+bucket
            or properties.get('warehouse')!=account+'_'+bucket):
        raise ValueError('Publication destination catalog and object provider identities differ')
    try:
        if UUID(properties.get('docspec.namespace-generation','')).int==0:raise ValueError
    except (ValueError,TypeError,AttributeError):
        raise ValueError('Publication destination requires an explicit catalog namespace generation') from None
    return settings,remote,endpoint,[(path,runtime_identity),(Path(settings['remote']),remote_identity)]


class PublicationRuntime:
    """Use lake SQL and publication uploads through their two explicit scopes."""
    def __init__(self,model,uploads):self.model,self.uploads=model,uploads
    def __getattr__(self,name):return getattr(self.model,name)
    @property
    def remote(self):return self.uploads.remote
    def create_file(self,spec):return self.uploads.create_file(spec)
    def verify_runtime(self):
        model=self.model.verify_runtime();uploads=self.uploads.verify_runtime()
        if model!=uploads:raise ValueError('Publication runtime qualification pins differ')
        return model


def probe_commands(spec,*,release,release_id,probe_selectors):
    """Fixed external probes; a job description cannot supply executable commands."""
    if (not isinstance(probe_selectors,dict) or set(probe_selectors)!={'saved_row','link_key'}
            or type(probe_selectors['saved_row']) is not int or probe_selectors['saved_row']<0
            or not isinstance(probe_selectors['link_key'],str)
            or re.fullmatch('[a-f0-9]{16}',probe_selectors['link_key']) is None):
        raise ValueError('Publication requires actual native probe selectors')
    targets=spec['targets']['path'];work=Path(spec['work']);origin=spec['public_origin']
    return dict(contract=['npm','run','contract:archive','--','--release',str(release),
        '--next-release',spec['contract_next_release'],'--dist',spec['site_dist'],'--targets',targets,
        '--output',str(work/'contract.json'),'--link-key',probe_selectors['link_key']],
        canary=['npm','run','canary:archive','--','--pointer',origin+'/viewer-publications/manifest.json',
        '--release',release_id,'--raw',origin+'/','--targets',targets,'--output',str(work/'canary.json'),'--saved-row',str(probe_selectors['saved_row'])])


def require_end_to_end(runner=None):
    """Run the fixed end-to-end gate through the project runner on the local-only engine.

    dev.py doctor refuses a DOCSPEC_JOB_CONFIG with remote or credentials keys.
    """
    if not os.environ.get('DOCSPEC_JOB_CONFIG'):
        raise ValueError('Publication requires the end-to-end gate (DOCSPEC_JOB_CONFIG local-only)')
    try:(runner or subprocess.run)([sys.executable,*END_TO_END],cwd=ROOT,check=True,timeout=900,env={**os.environ})
    except (subprocess.SubprocessError,OSError) as error:
        raise ValueError('Publication requires the end-to-end gate (DOCSPEC_JOB_CONFIG local-only)') from error


def execute(spec,*,runtime_factory=None,storage_factory=None,process_runner=None,end_to_end_runner=None,
            stage_only=False,pre_flip_sync=None,emit_debug_evidence=False):
    """Refuse local problems, qualify a remote runtime, then connect the SDK."""
    spec['_model_identity'].require(spec['model_spec']['path'])
    acceptance=None
    if 'comparison_acceptance' in spec:
        selected=spec['comparison_acceptance']
        acceptance=ComparisonAcceptance(selected['receipt'],expected_mapping_digest=selected['mapping_digest'],
            capture_pin={k:v for k,v in spec['_model']['captures'].items() if k!='kind'})
        require_comparison(acceptance,captures=spec['_model']['captures'])
    targets,target_identity=_read_metadata(spec['targets'])
    # The site owns profile, median and run validation. Execute its fixed local
    # metadata command once, before constructing a runtime or SDK client.
    target_identity.require(spec['targets']['path'])
    try:
        checked=subprocess.run(['npm','run','--silent','targets:archive','--','--check',spec['targets']['path'],
            '--origin-kind','model','--display-only','false'],
            cwd=SITE,check=True,capture_output=True,text=True,timeout=30)
        if len(checked.stdout.encode())>METADATA_BYTES:raise ValueError('Target validator output exceeds the metadata allowance')
        target_metadata=json.loads(checked.stdout)
    except (subprocess.SubprocessError,ValueError) as error:
        raise ValueError('Publication requires valid measured site targets (owner-approved or candidate-bound provisional-emulated) or a recorded owner deferral') from error
    target_identity.require(spec['targets']['path'])
    deferred=targets.get('status')=='deferred'
    if (not isinstance(target_metadata,dict)
            or set(target_metadata)!={'status','basis','measured_release_id'}|({'deferral'} if deferred else set())
            or target_metadata['status']!=targets.get('status') or target_metadata['basis']!=targets.get('basis')):
        raise ValueError('Shared targets validation differs from the pinned metadata')
    if deferred:
        deferral=target_metadata['deferral']
        if (not isinstance(deferral,dict) or deferral.get('timing')!='unverified'
                or any(deferral.get(name)!=targets.get(name) for name in ('decided_on','decided_by','reason','restores_gate'))):
            raise ValueError('Shared targets validation differs from the pinned metadata')
        # A deferred speed gate is recorded with the release, never skipped silently.
        site_targets=dict(status='deferred',**deferral)
        print(f"Site speed targets are deferred (owner decision {deferral['decided_on']}; restored by {deferral['restores_gate']}): "
              'timing is unverified for this release.',file=sys.stderr)
    else:
        site_targets=dict(status=target_metadata['status'],basis=target_metadata['basis'],
            measured_release_id=target_metadata['measured_release_id'],timing='verified')
    measured_release_id=target_metadata['measured_release_id']
    expected_release_id=spec['run'].get('expected_release_id')
    if (expected_release_id is not None and measured_release_id is not None
            and expected_release_id!=measured_release_id):
        raise ValueError('Measured site targets differ from the approved release')
    measured_release_id=expected_release_id or measured_release_id
    # A kept candidate is resumed or discarded by publish_kept_candidate; the daily work is never kept.
    reusable=spec.get('resume',False) or spec.get('_keep_candidate',False)
    for name in ['work']:
        path=Path(spec[name])
        if (path.exists() or path.is_symlink()) and not reusable:raise ValueError('Publication work must be fresh')
    for name in ['output','scratch']:
        path=Path(spec['_model'][name])
        if (path.exists() or path.is_symlink()) and not reusable:raise ValueError('Model output and scratch must be fresh')
    if '_daily' in spec:
        spec['_daily_identity'].require(spec['daily']['path'])
        path=Path(spec['_daily']['work'])
        if not spec.get('resume') and any(p.exists() or p.is_symlink() for p in [path,path.with_name(path.name+'-provenance')]):
            raise ValueError('Daily production work and provenance cache must be fresh')
    if not Path(spec['site_dist']).is_dir():raise ValueError('Publication site_dist must already exist; build the site first')
    from docspec_client.client import NativeDatasets,choose_runtime,runtime_record
    from congress_shared.storage import connect_r2
    from viewer_publication.archive_controller import run_publish,_publication_directory
    runtime_factory=runtime_factory or NativeDatasets.from_config
    from viewer_publication.client import idle_evicting
    storage_factory=idle_evicting(storage_factory or connect_r2)
    process_runner=process_runner or subprocess.run
    engine_config,choice=choose_runtime(spec['_model'].get('engine_config'))
    if not engine_config:raise ValueError('Publication requires model engine_config or DOCSPEC_RUNTIME_CONFIG')
    settings,remote,endpoint,configuration_pins=publication_configuration(engine_config,bucket=spec['bucket'])
    require_end_to_end(end_to_end_runner)
    # Printed before any engine work, and sealed with the model's continuation in the candidate folder.
    ran=runtime_record(engine_config,choice,log=sys.stderr)
    def require_configuration():
        for path,identity in configuration_pins:identity.require(path)
        require_comparison(acceptance)
    parent=_publication_directory(Path(spec['work']).parent,fresh=False)
    with TemporaryDirectory(prefix='.'+Path(spec['work']).name+'-startup-',dir=parent) as directory:
        directory=Path(directory)
        upload_remote=directory/'remote.json';upload_settings=directory/'runtime.json'
        upload_remote.write_text(json.dumps(dict(remote,owned_prefix='s3://'+spec['bucket']+'/viewer-publications')))
        upload_settings.write_text(json.dumps(dict(settings,remote=str(upload_remote),workspace=str(directory/'workspace'))))
        with runtime_factory(engine_config) as model, runtime_factory(upload_settings) as uploads:
            if (Path(model.remote).resolve()!=Path(settings['remote']) or Path(uploads.remote).resolve()!=upload_remote):
                raise ValueError('Publication destination differs from the loaded runtime')
            engine=PublicationRuntime(model,uploads)
            engine.verify_runtime();require_configuration()
            spec['_model_identity'].require(spec['model_spec']['path'])
            target_identity.require(spec['targets']['path'])
            from congress_api.retention.r2 import configure_read_retries
            # Writes keep their single attempt (conditional flips are not safely repeatable). Reads are:
            # the retry hook covers GetObject only, so a transient R2 stall on a control read (run
            # 44031131350 lost a built candidate to one 180 s read timeout) does not end the night.
            client=configure_read_retries(storage_factory(bucket=spec['bucket'],endpoint_url=endpoint,retries={'total_max_attempts':1}))
            selected_model=spec['_model'];keys=spec['receipt_keys'];provenance=spec['provenance'];verified=None;daily=None;reads=None
            ledger, anchors = _producer_ledger(spec, client)
            if '_daily' in spec:
                from congress_api.retention.body_store import BodyStore,R2Adapter
                spec['_daily_identity'].require(spec['daily']['path'])
                # Body reads get their own client: a transient R2 server error on one of thousands of
                # GETs retries, while this job's writes keep their single attempt.
                reads=configure_read_retries(storage_factory(bucket=spec['bucket'],endpoint_url=endpoint,retries={'total_max_attempts':1}))
                raw_store=BodyStore(R2Adapter(reads,spec['bucket']))
                if spec.get('resume'):
                    daily=resume_daily_inputs(selected_model,spec['_daily'],publish_work=Path(spec['work']))
                else:
                    retention={'retain':True} if spec.get('_nightly') else {}
                    daily=produce_daily_inputs(selected_model,spec['_daily'],engine=model,
                        raw_store=raw_store,producer_records=ledger,**retention)
                spec['_daily_identity'].require(spec['daily']['path'])
                spec['_model_identity'].require(spec['model_spec']['path']);require_configuration()
                if daily['status']!='ready':return daily
                selected_model=daily['model'];keys=daily['receipt_keys'];provenance=daily['provenance'];verified=daily['verified_files']
            # Gate 5: every pinned derived row names a current or compatible producer, before any build.
            proof_work=(parent/'producer-proof'/uuid4().hex if spec.get('_nightly') else directory/'producer-proof')
            _prove_selected_producers(selected_model, engine, proof_work, ledger, anchors)
            def probe(name,context):
                target_identity.require(spec['targets']['path']);require_configuration()
                probe_spec=spec
                if spec.get('resume',False):
                    probe_work=Path(spec['work'])/('probe-'+uuid4().hex)
                    probe_work.mkdir()
                    probe_spec=dict(spec,work=str(probe_work))
                commands=probe_commands(probe_spec,release=context.get('release',spec['_model']['output']),
                    release_id=context['release_id'],probe_selectors=context.get('probe_selectors'))
                process_runner(commands[name],cwd=SITE,check=True,timeout=180)
                receipt_path=Path(probe_spec['work'])/(name+'.json')
                if receipt_path.stat().st_size>METADATA_BYTES:raise ValueError('Site probe receipt exceeds the metadata allowance')
                receipt=json.loads(receipt_path.read_text())
                target_identity.require(spec['targets']['path']);require_configuration()
                return receipt
            options=dict(client=client,engine=engine,bucket=spec['bucket'],work=spec['work'],run=dict(spec['run'],site_targets=site_targets),
                public_origin=spec['public_origin'],contract=lambda **context:probe('contract',context),
                canary=lambda **context:probe('canary',context))
            if spec.get('automatic_causes'):
                # The automatic proof reads one raw receipt per new receipt key; a transient error on
                # one of thousands of GETs must retry, never end the night (ct-gc99).
                if reads is None:
                    reads=configure_read_retries(storage_factory(bucket=spec['bucket'],endpoint_url=endpoint,retries={'total_max_attempts':1}))
                options['receipt_client']=reads
            if spec.get('_nightly'):
                options['daily_summary_sha256']=daily['daily_summary_sha256']
                if spec.get('resume'):
                    options['check_current_daily']=lambda:_require_current_daily(
                        spec['_daily'],daily,engine=model,raw_store=raw_store,work=directory/'resume-daily')
            if daily is not None:
                # What decides content beside the profile and the receipts: the producers' current
                # versions (captures is in no profile) and the committed specs that pin tables by hand.
                options['unprofiled_inputs']=dict(producer_versions=daily['daily']['currentversions'],
                    job_pins=dict(model_spec=spec['model_spec']['sha256'],daily=spec['daily']['sha256'],
                        producers={name:pin['sha256'] for name,pin in sorted(spec.get('producers',{}).items())}))
            causes=None
            if 'release_causes' in spec:
                from viewer_publication.release_gate import load_causes
                causes=load_causes(spec['release_causes'])
            carried_html_metadata=0
            if daily is not None:
                carried_html_metadata=int((((daily['daily'].get('carried') or {}).get('html_metadata') or {}).get('bodies')) or 0)
            def publish(resume):
                return run_publish(selected_model,receipt_keys=keys,provenance=provenance,verified_files=verified,engine_runtime=ran,
                    measured_release_id=measured_release_id,comparison_acceptance=acceptance,resume=resume,
                    release_causes=causes,link_history=spec.get('link_history',[]),
                    first_release=spec.get('first_release',False),automatic_causes=spec.get('automatic_causes',False),
                    carried_html_metadata=carried_html_metadata,stage_only=stage_only,pre_flip_sync=pre_flip_sync,
                    emit_debug_evidence=emit_debug_evidence,**options)
            result=(publish_kept_candidate(publish,work=spec['work'],model=selected_model,engine=engine)
                    if spec.get('_keep_candidate') else publish(spec.get('resume',False)))
            spec['_model_identity'].require(spec['model_spec']['path']);require_configuration()
            return dict(result,daily=daily['daily']) if daily is not None else result


def _staged_publication_path(spec):
    return Path(spec['work']) / 'staged-publication.json'


SPICYENGINE_SYNC_MODES = ('async', 'blocking', 'disabled')


def _resolve_spicyengine_sync_mode(mode=None):
    if mode is None:
        if os.environ.get('SPICYENGINE_SYNC_DISABLED') == 'true':
            return 'disabled'
        resolved = (os.environ.get('SPICYENGINE_SYNC_MODE') or 'async').strip().lower()
    else:
        resolved = str(mode).strip().lower()
    if resolved not in SPICYENGINE_SYNC_MODES:
        raise ValueError(f'Invalid SPICYENGINE_SYNC_MODE: {resolved!r} (expected one of {SPICYENGINE_SYNC_MODES})')
    return resolved


def _sanitize_markdown_text(value):
    """Collapse CR/LF runs into single spaces for one-line logs and Markdown bullets."""
    return re.sub(r'[\r\n]+', ' ', str(value)).strip()


def _escape_markdown_prose(value):
    """Neutralize active Markdown/HTML link or tag syntax in one-line summary prose."""
    text = _sanitize_markdown_text(value)
    return text.replace('\\', '\\\\').replace('`', '\\`').replace('[', '\\[').replace(']', '\\]').replace('<', '&lt;').replace('>', '&gt;')


def _markdown_code_span(value):
    """Render an arbitrary value safely inside a single-line Markdown inline code span."""
    text = _sanitize_markdown_text(value)
    fence = '`' * (max((len(m) for m in re.findall(r'`+', text)), default=0) + 1)
    if text.startswith(('`', ' ')) or text.endswith(('`', ' ')):
        return f'{fence} {text} {fence}'
    return f'{fence}{text}{fence}'


def _emit_spicyengine_warning(message, *, details=None):
    """Print a stderr warning and append a sanitized Markdown alert to GITHUB_STEP_SUMMARY when set."""
    clean_message = _sanitize_markdown_text(message)
    print(f'Warning: {clean_message}', file=sys.stderr)
    summary_path = (os.environ.get('GITHUB_STEP_SUMMARY') or '').strip()
    if summary_path:
        try:
            if not Path(summary_path).is_symlink():
                lines = ['\n### SpicyEngine Sync Warning\n', f'- {_escape_markdown_prose(clean_message)}\n']
                for key, value in (details or {}).items():
                    if value is not None:
                        lines.append(f'- {_markdown_code_span(key)}: {_markdown_code_span(value)}\n')
                with open(summary_path, 'a', encoding='utf-8') as handle:
                    handle.writelines(lines)
        except OSError:
            pass


def _trigger_async_spicyengine_sync(
    trigger,
    release_id,
    *,
    spicyengine_origin=None,
    health_fetcher=None,
    health_timeout=15.0,
):
    """Fire a non-blocking SpicyEngine sync hook or drift health probe without failing the flip."""
    from viewer_publication.archive_publish import check_spicyengine_health

    spicyengine_origin = (spicyengine_origin or '').strip() or None
    if trigger is not None:
        try:
            response = trigger(release_id)
            return {'mode': 'async', 'status': 'triggered', 'response': response}
        except Exception as error:
            message = f'async SpicyEngine sync trigger failed for {release_id}: {type(error).__name__}: {error}'
            _emit_spicyengine_warning(
                message,
                details={
                    'expected_release_id': release_id,
                    'reason': 'trigger_failed',
                    'error': f'{type(error).__name__}: {error}',
                },
            )
            return {
                'mode': 'async',
                'status': 'warning',
                'reason': 'trigger_failed',
                'error_type': type(error).__name__,
                'error': str(error),
            }

    if spicyengine_origin:
        try:
            matched, observed, _payload = check_spicyengine_health(
                spicyengine_origin,
                expected_release_id=release_id,
                timeout=health_timeout,
                fetcher=health_fetcher,
            )
        except Exception as error:
            message = (
                f'SpicyEngine health check failed at {spicyengine_origin} for {release_id}: '
                f'{type(error).__name__}: {error}'
            )
            _emit_spicyengine_warning(
                message,
                details={
                    'origin': spicyengine_origin,
                    'expected_release_id': release_id,
                    'reason': 'health_check_failed',
                    'error': f'{type(error).__name__}: {error}',
                },
            )
            return {
                'mode': 'async',
                'status': 'warning',
                'reason': 'health_check_failed',
                'origin': spicyengine_origin,
                'error_type': type(error).__name__,
                'error': str(error),
            }
        if matched:
            return {
                'mode': 'async',
                'status': 'synced',
                'origin': spicyengine_origin,
                'observed_release_id': observed,
            }
        reason = 'unhealthy' if observed == release_id else 'release_drift'
        if reason == 'release_drift':
            message = (
                f'SpicyEngine at {spicyengine_origin} serves {observed!r}, behind live release {release_id}; '
                'hosted MCP document search will return SPICYENGINE_MISMATCH until SpicyEngine updates.'
            )
        else:
            message = (
                f'SpicyEngine at {spicyengine_origin} reports unhealthy status for release {release_id} '
                '(serenedb disconnected).'
            )
        _emit_spicyengine_warning(
            message,
            details={
                'origin': spicyengine_origin,
                'expected_release_id': release_id,
                'observed_release_id': observed,
                'reason': reason,
            },
        )
        return {
            'mode': 'async',
            'status': 'warning',
            'reason': reason,
            'origin': spicyengine_origin,
            'observed_release_id': observed,
            'expected_release_id': release_id,
        }

    message = (
        f'SpicyEngine sync is enabled (mode=async) for {release_id}, but neither '
        'SPICYENGINE_SYNC_URL nor SPICYENGINE_ORIGIN is configured; set SPICYENGINE_ORIGIN/'
        'SPICYENGINE_SYNC_URL or explicitly opt out with SPICYENGINE_SYNC_DISABLED=true.'
    )
    _emit_spicyengine_warning(
        message,
        details={'expected_release_id': release_id, 'reason': 'unconfigured'},
    )
    return {'mode': 'async', 'status': 'warning', 'reason': 'unconfigured'}


def commit_staged(
    spec,
    *,
    storage_factory=None,
    spicyengine_origin=None,
    spicyengine_sync_url=None,
    spicyengine_sync_token=None,
    spicyengine_sync_mode=None,
    spicyengine_timeout=1200.0,
    skip_body_text_check=False,
    allow_missing_spicyengine_origin=False,
    health_fetcher=None,
    sync_trigger=None,
    clock=None,
    sleep=None,
):
    """Verify staged body_text, promote archive/body_text/explorer pointers, and sync SpicyEngine."""
    from congress_api.retention.r2 import configure_read_retries
    from congress_shared.storage import connect_r2
    from viewer_publication import body_text_export, body_text_publish
    from viewer_publication.archive_publish import (
        commit_staged_explorer_pointer,
        commit_staged_release,
        trigger_spicyengine_sync,
        verify_staged_explorer_pointer,
        wait_for_spicyengine_sync,
    )
    from viewer_publication.client import idle_evicting

    if type(allow_missing_spicyengine_origin) is not bool:
        raise ValueError('allow_missing_spicyengine_origin must be boolean')
    sync_mode = _resolve_spicyengine_sync_mode(spicyengine_sync_mode)
    spicyengine_origin = (spicyengine_origin or '').strip() or None
    spicyengine_sync_url = (spicyengine_sync_url or '').strip() or None
    spicyengine_sync_token = (spicyengine_sync_token or '').strip() or None
    if sync_mode == 'blocking' and not spicyengine_origin and not allow_missing_spicyengine_origin:
        raise ValueError(
            'SpicyEngine origin is required for commit_staged in blocking mode '
            '(pass --spicyengine-origin / SPICYENGINE_ORIGIN or set SPICYENGINE_SYNC_MODE=async/disabled)'
        )
    staged_path = _staged_publication_path(spec)
    if not staged_path.is_file() or staged_path.is_symlink():
        raise ValueError(f'Missing staged publication state: {staged_path}')
    staged = json.loads(staged_path.read_text())
    if not isinstance(staged, dict) or staged.get('bucket') != spec['bucket']:
        raise ValueError('Staged publication state differs from publish spec bucket')

    acceptance = None
    if 'comparison_acceptance' in spec:
        selected = spec['comparison_acceptance']
        acceptance = ComparisonAcceptance(
            selected['receipt'],
            expected_mapping_digest=selected['mapping_digest'],
            capture_pin={k: v for k, v in spec['_model']['captures'].items() if k != 'kind'},
        )
        require_comparison(acceptance, captures=spec['_model']['captures'])

    endpoint = None
    engine_config = spec['_model'].get('engine_config') or os.environ.get('DOCSPEC_RUNTIME_CONFIG')
    if engine_config and Path(engine_config).is_file():
        _, _, endpoint, _ = publication_configuration(engine_config, bucket=spec['bucket'])

    factory = idle_evicting(storage_factory or connect_r2)
    client_kwargs = dict(bucket=spec['bucket'], retries={'total_max_attempts': 1})
    if endpoint is not None:
        client_kwargs['endpoint_url'] = endpoint
    client = configure_read_retries(factory(**client_kwargs))

    status = staged.get('status')
    release_id = staged.get('release_id')
    trigger = sync_trigger
    if trigger is None and spicyengine_sync_url and sync_mode != 'disabled':
        trigger = lambda rid: trigger_spicyengine_sync(
            spicyengine_sync_url, release_id=rid, token=spicyengine_sync_token
        )

    if status == 'staged':
        manifest = staged['manifest']
        detail_entry = next((f for f in manifest['files'] if f['name'] == 'detail.parquet'), None)
        definition = body_text_export.load_definition()
        explorer_state = {}

        def ensure_synced():
            if not skip_body_text_check:
                staged_bt, _ = body_text_publish._read_optional_pointer(
                    client, bucket=spec['bucket'], key=body_text_publish.STAGED_POINTER_KEY
                )
                target_bt_key = (
                    body_text_publish.STAGED_POINTER_KEY
                    if staged_bt is not None
                    else definition['pointer']
                )
                body_text_publish.verify_body_text_pointer(
                    client,
                    bucket=spec['bucket'],
                    release_id=release_id,
                    detail_entry=detail_entry,
                    pointer_key=target_bt_key,
                    definition=definition,
                )
            explorer_state['verified'] = verify_staged_explorer_pointer(
                client, bucket=spec['bucket'], release_id=release_id
            )
            if sync_mode == 'blocking' and spicyengine_origin:
                wait_for_spicyengine_sync(
                    spicyengine_origin,
                    expected_release_id=release_id,
                    trigger=trigger,
                    timeout_seconds=spicyengine_timeout,
                    fetcher=health_fetcher,
                    clock=clock,
                    sleep=sleep,
                )

        committed = commit_staged_release(
            client=client,
            bucket=spec['bucket'],
            release_id=release_id,
            previous_release_id=staged.get('previous_release_id'),
            expected_etag=staged.get('expected_etag'),
            contract_receipt=staged['contract_receipt'],
            canary_receipt=staged['canary_receipt'],
            manifest=manifest,
            pre_flip_sync=ensure_synced,
            comparison_acceptance=acceptance,
        )
        promoted = None
        if not skip_body_text_check:
            promoted = body_text_publish.promote_staged_body_text(
                client,
                bucket=spec['bucket'],
                release_id=release_id,
                detail_entry=detail_entry,
                definition=definition,
            )
        verified_explorer = explorer_state['verified'] if 'verified' in explorer_state else None
        explorer_promoted = (
            commit_staged_explorer_pointer(
                client, bucket=spec['bucket'], release_id=release_id, verified=verified_explorer
            )
            if verified_explorer is not None else None
        )
        if sync_mode == 'async':
            sync_result = _trigger_async_spicyengine_sync(
                trigger, release_id, spicyengine_origin=spicyengine_origin, health_fetcher=health_fetcher,
            )
        elif sync_mode == 'blocking':
            sync_result = {'mode': 'blocking', 'status': 'synced' if spicyengine_origin else 'skipped'}
        else:
            sync_result = {'mode': 'disabled', 'status': 'skipped'}
        result = dict(committed, body_text=promoted, spicyengine_sync=sync_result)
        if explorer_promoted is not None:
            result['explorer'] = explorer_promoted
        return result

    if status in ('input_unchanged', 'release_unchanged'):
        promoted = None
        verified_explorer = verify_staged_explorer_pointer(client, bucket=spec['bucket'], release_id=release_id)
        if not skip_body_text_check:
            staged_bt, _ = body_text_publish._read_optional_pointer(
                client, bucket=spec['bucket'], key=body_text_publish.STAGED_POINTER_KEY
            )
            if isinstance(staged_bt, dict) and staged_bt.get('release_id') == release_id:
                definition = body_text_export.load_definition()
                release_raw = client.get_object(
                    Bucket=spec['bucket'], Key=f'viewer-publications/releases/{release_id}/manifest.json'
                )['Body'].read()
                release_manifest = json.loads(release_raw)
                detail_entry = next((f for f in release_manifest['files'] if f['name'] == 'detail.parquet'), None)
                body_text_publish.verify_body_text_pointer(
                    client,
                    bucket=spec['bucket'],
                    release_id=release_id,
                    detail_entry=detail_entry,
                    pointer_key=body_text_publish.STAGED_POINTER_KEY,
                    definition=definition,
                )
                if sync_mode == 'blocking' and spicyengine_origin:
                    wait_for_spicyengine_sync(
                        spicyengine_origin,
                        expected_release_id=release_id,
                        trigger=trigger,
                        timeout_seconds=spicyengine_timeout,
                        fetcher=health_fetcher,
                        clock=clock,
                        sleep=sleep,
                    )
                promoted = body_text_publish.promote_staged_body_text(
                    client,
                    bucket=spec['bucket'],
                    release_id=release_id,
                    detail_entry=detail_entry,
                    definition=definition,
                )
        explorer_promoted = (
            commit_staged_explorer_pointer(
                client, bucket=spec['bucket'], release_id=release_id, verified=verified_explorer
            )
            if verified_explorer is not None else None
        )
        if promoted is not None:
            sync_result = (
                _trigger_async_spicyengine_sync(
                    trigger, release_id, spicyengine_origin=spicyengine_origin, health_fetcher=health_fetcher,
                ) if sync_mode == 'async'
                else {'mode': sync_mode, 'status': 'synced' if (sync_mode == 'blocking' and spicyengine_origin) else 'skipped'}
            )
            out = dict(status='body_text_promoted', release_id=release_id, body_text=promoted, spicyengine_sync=sync_result)
            if explorer_promoted is not None:
                out['explorer'] = explorer_promoted
            return out
        if explorer_promoted is not None and explorer_promoted.get('status') == 'promoted':
            return dict(status='explorer_promoted', release_id=release_id, explorer=explorer_promoted)
        return dict(status=status, release_id=release_id)

    raise ValueError(f'Unknown staged publication status: {status!r}')


def commit_remote_staged(
    spec,
    *,
    expected_release_id=None,
    storage_factory=None,
    spicyengine_origin=None,
    spicyengine_sync_url=None,
    spicyengine_sync_token=None,
    spicyengine_sync_mode=None,
    spicyengine_timeout=120.0,
    skip_body_text_check=False,
    allow_missing_spicyengine_origin=False,
    health_fetcher=None,
    sync_trigger=None,
    clock=None,
    sleep=None,
):
    """Promote an already-staged R2 release, body_text pointer, and explorer-live.json.

    In ``async`` mode (default), flips archive/body_text/explorer pointers first and triggers
    SpicyEngine sync without blocking or failing the release on transient sync errors.
    In ``blocking`` mode, verifies live SpicyEngine ``/v1/health`` before flipping.
    """
    from datetime import datetime, timezone
    from time import perf_counter
    from congress_api.retention.r2 import configure_read_retries
    from congress_shared.storage import connect_r2
    from viewer_publication import body_text_publish
    from viewer_publication import body_text_export
    from viewer_publication.archive_format import release_identity
    from viewer_publication.archive_publish import (
        PREFIX,
        _read,
        _sha,
        clear_staged_pointer,
        commit_staged_explorer_pointer,
        read_pointer,
        read_staged_pointer,
        trigger_spicyengine_sync,
        verify_staged_explorer_pointer,
        wait_for_spicyengine_sync,
        write_status,
    )
    from viewer_publication.client import VerifiedTransfer, idle_evicting, publish_manifest_pointer

    if type(allow_missing_spicyengine_origin) is not bool:
        raise ValueError('allow_missing_spicyengine_origin must be boolean')
    sync_mode = _resolve_spicyengine_sync_mode(spicyengine_sync_mode)
    spicyengine_origin = (spicyengine_origin or '').strip() or None
    spicyengine_sync_url = (spicyengine_sync_url or '').strip() or None
    spicyengine_sync_token = (spicyengine_sync_token or '').strip() or None
    if expected_release_id is not None:
        _sha(expected_release_id)
    if sync_mode == 'blocking' and not spicyengine_origin and not allow_missing_spicyengine_origin:
        raise ValueError(
            'SpicyEngine origin is required for commit_remote_staged in blocking mode '
            '(pass --spicyengine-origin / SPICYENGINE_ORIGIN or set SPICYENGINE_SYNC_MODE=async/disabled)'
        )

    acceptance = None
    if 'comparison_acceptance' in spec:
        selected = spec['comparison_acceptance']
        acceptance = ComparisonAcceptance(
            selected['receipt'],
            expected_mapping_digest=selected['mapping_digest'],
            capture_pin={k: v for k, v in spec['_model']['captures'].items() if k != 'kind'},
        )
        require_comparison(acceptance, captures=spec['_model']['captures'])

    endpoint = None
    engine_config = spec['_model'].get('engine_config') or os.environ.get('DOCSPEC_RUNTIME_CONFIG')
    if engine_config and Path(engine_config).is_file():
        _, _, endpoint, _ = publication_configuration(engine_config, bucket=spec['bucket'])

    factory = idle_evicting(storage_factory or connect_r2)
    client_kwargs = dict(bucket=spec['bucket'], retries={'total_max_attempts': 1})
    if endpoint is not None:
        client_kwargs['endpoint_url'] = endpoint
    client = configure_read_retries(factory(**client_kwargs))

    bucket = spec['bucket']
    staged = read_staged_pointer(client, bucket=bucket)
    if staged is None:
        raise ValueError('No staged release pointer exists in R2 (viewer-publications/staged.json)')
    release_id = staged['release_id']
    previous_release_id = staged.get('previous_release_id')
    if expected_release_id is not None and release_id != expected_release_id:
        raise ValueError(
            f'Staged release {release_id} differs from expected_release_id {expected_release_id}'
        )

    remote_raw, _ = _read(client, bucket, PREFIX + release_id + '/manifest.json')
    remote_manifest = json.loads(remote_raw)
    if (
        not isinstance(remote_manifest, dict)
        or not isinstance(remote_manifest.get('files'), list)
        or not all(isinstance(item, dict) for item in remote_manifest['files'])
        or 'schema_version' not in remote_manifest
    ):
        raise ValueError('Staged remote archive manifest has invalid shape')
    if (
        remote_manifest.get('release_id') != release_id
        or release_identity(remote_manifest['schema_version'], remote_manifest['files']) != release_id
    ):
        raise ValueError('Staged remote archive manifest differs from expected release_id')
    detail_entry = next((f for f in remote_manifest['files'] if f.get('name') == 'detail.parquet'), None)
    staged_detail = staged.get('detail')
    if staged_detail is not None:
        if (
            not isinstance(staged_detail, dict)
            or set(staged_detail) != {'sha256', 'size'}
            or type(staged_detail['size']) is not int
            or staged_detail['size'] < 0
        ):
            raise ValueError('Staged pointer detail pin has invalid shape')
        _sha(staged_detail['sha256'])
        if (
            detail_entry is None
            or detail_entry.get('sha256') != staged_detail['sha256']
            or type(detail_entry.get('size')) is not int
            or detail_entry['size'] != staged_detail['size']
        ):
            raise ValueError('Staged pointer detail pin differs from remote release manifest')

    live_pointer, expected_etag = read_pointer(client, bucket=bucket)
    live_release = live_pointer.get('release_id') if isinstance(live_pointer, dict) else None

    definition = body_text_export.load_definition()
    trigger = sync_trigger
    if trigger is None and spicyengine_sync_url and sync_mode != 'disabled':
        trigger = lambda rid: trigger_spicyengine_sync(
            spicyengine_sync_url, release_id=rid, token=spicyengine_sync_token
        )

    explorer_state = {}

    def ensure_synced():
        if not skip_body_text_check:
            staged_bt, _ = body_text_publish._read_optional_pointer(
                client, bucket=bucket, key=body_text_publish.STAGED_POINTER_KEY
            )
            target_bt_key = (
                body_text_publish.STAGED_POINTER_KEY
                if staged_bt is not None
                else definition['pointer']
            )
            body_text_publish.verify_body_text_pointer(
                client,
                bucket=bucket,
                release_id=release_id,
                detail_entry=detail_entry,
                pointer_key=target_bt_key,
                definition=definition,
            )
        explorer_state['verified'] = verify_staged_explorer_pointer(
            client, bucket=bucket, release_id=release_id
        )
        if sync_mode == 'blocking' and spicyengine_origin:
            wait_for_spicyengine_sync(
                spicyengine_origin,
                expected_release_id=release_id,
                trigger=trigger,
                timeout_seconds=spicyengine_timeout,
                fetcher=health_fetcher,
                clock=clock,
                sleep=sleep,
            )

    rows_map = {item['name']: item['rows'] for item in remote_manifest['files']}
    total_bytes = sum(item['size'] for item in remote_manifest['files'])

    if live_release == release_id:
        ensure_synced()
        started = perf_counter()
        status = dict(
            status='failed',
            release_id=release_id,
            live_release=release_id,
            live_release_basis='selected_pointer_reconciled',
            rows=rows_map,
            bytes=total_bytes,
            durations={},
        )
        if isinstance(expected_etag, str) and expected_etag.strip():
            status['pointer_etag'] = expected_etag
        failure = None
        try:
            promoted = None
            if not skip_body_text_check:
                staged_bt, _ = body_text_publish._read_optional_pointer(
                    client, bucket=bucket, key=body_text_publish.STAGED_POINTER_KEY
                )
                if isinstance(staged_bt, dict) and staged_bt.get('release_id') == release_id:
                    promoted = body_text_publish.promote_staged_body_text(
                        client,
                        bucket=bucket,
                        release_id=release_id,
                        detail_entry=detail_entry,
                        definition=definition,
                    )
            verified_explorer = explorer_state['verified'] if 'verified' in explorer_state else None
            explorer_promoted = (
                commit_staged_explorer_pointer(
                    client, bucket=bucket, release_id=release_id, verified=verified_explorer
                )
                if verified_explorer is not None else None
            )
            clear_staged_pointer(client, bucket=bucket)
            sync_result = (
                _trigger_async_spicyengine_sync(
                    trigger, release_id, spicyengine_origin=spicyengine_origin, health_fetcher=health_fetcher,
                ) if sync_mode == 'async'
                else {'mode': sync_mode, 'status': 'synced' if (sync_mode == 'blocking' and spicyengine_origin) else 'skipped'}
            )
            status['status'] = 'published'
            out = dict(
                status='already_published',
                release_id=release_id,
                live_release=release_id,
                pointer_etag=status.get('pointer_etag'),
                body_text=promoted,
                spicyengine_sync=sync_result,
            )
            if explorer_promoted is not None:
                out['explorer'] = explorer_promoted
            return out
        except BaseException as error:
            failure = error
            status['error_type'] = type(error).__name__
            raise
        finally:
            status['durations']['total'] = perf_counter() - started
            try:
                write_status(client, bucket=bucket, status=status, comparison_acceptance=acceptance)
            except BaseException:
                if failure is None:
                    raise
                failure.add_note('Archive status update also failed')

    if live_release != previous_release_id:
        raise ValueError(
            f'Live manifest release {live_release!r} differs from staged previous_release_id {previous_release_id!r}'
        )
    if not isinstance(expected_etag, str) or not expected_etag.strip():
        raise ValueError('Live manifest pointer has no ETag for conditional flip')

    ensure_synced()

    status = dict(
        status='failed',
        release_id=release_id,
        live_release=previous_release_id,
        live_release_basis='staged_before_flip',
        rows=rows_map,
        bytes=total_bytes,
        durations={},
    )
    started = perf_counter()
    failure = None
    try:
        pointer = {
            'release_id': release_id,
            'previous_release_id': previous_release_id,
            'published_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        }
        try:
            transfer = publish_manifest_pointer(
                client, bucket=bucket, pointer=pointer, expected_etag=expected_etag
            )
            if not isinstance(transfer.etag, str) or not transfer.etag.strip():
                raise ValueError('Pointer PUT returned no ETag')
        except Exception as error:
            # Reconcile an unacknowledged conditional PUT matching archive_gate.gate_and_flip.
            try:
                selected, observed_etag = read_pointer(client, bucket=bucket)
            except Exception as read_error:
                status.update(live_release=None, live_release_basis='unacknowledged_pointer_write')
                error.add_note('Pointer reconciliation failed: ' + type(read_error).__name__)
                raise error
            if selected != pointer:
                raise
            raw = json.dumps(
                pointer, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False
            ).encode('utf-8')
            transfer = VerifiedTransfer(
                bucket=bucket,
                key='viewer-publications/manifest.json',
                bytes=len(raw),
                sha256=sha256(raw).hexdigest(),
                etag=observed_etag,
                reconciled=True,
            )
        if not isinstance(transfer.etag, str) or not transfer.etag.strip():
            status.update(live_release=None, live_release_basis='unacknowledged_pointer_write')
            raise ValueError('Publication requires an acknowledged pointer ETag')
        status.update(
            live_release=release_id,
            live_release_basis=(
                'selected_pointer_reconciled' if transfer.reconciled else 'remote_staged_commit_acknowledged'
            ),
            pointer_etag=transfer.etag,
        )
        promoted = None
        if not skip_body_text_check:
            promoted = body_text_publish.promote_staged_body_text(
                client,
                bucket=bucket,
                release_id=release_id,
                detail_entry=detail_entry,
                definition=definition,
            )
        verified_explorer = explorer_state['verified'] if 'verified' in explorer_state else None
        explorer_promoted = (
            commit_staged_explorer_pointer(
                client, bucket=bucket, release_id=release_id, verified=verified_explorer
            )
            if verified_explorer is not None else None
        )
        clear_staged_pointer(client, bucket=bucket)
        sync_result = (
            _trigger_async_spicyengine_sync(
                trigger, release_id, spicyengine_origin=spicyengine_origin, health_fetcher=health_fetcher,
            ) if sync_mode == 'async'
            else {'mode': sync_mode, 'status': 'synced' if (sync_mode == 'blocking' and spicyengine_origin) else 'skipped'}
        )
        status['status'] = 'published'
        out = dict(status, body_text=promoted, spicyengine_sync=sync_result)
        if explorer_promoted is not None:
            out['explorer'] = explorer_promoted
        return out
    except BaseException as error:
        failure = error
        status['error_type'] = type(error).__name__
        raise
    finally:
        status['durations']['total'] = perf_counter() - started
        try:
            write_status(client, bucket=bucket, status=status, comparison_acceptance=acceptance)
        except BaseException:
            if failure is None:
                raise
            failure.add_note('Archive status update also failed')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec',type=Path,required=True)
    mode=parser.add_mutually_exclusive_group();mode.add_argument('--plan',action='store_true');mode.add_argument('--execute',action='store_true')
    mode.add_argument('--check-binding', action='store_true', help='Plan with the cause evidence available in this Git checkout')
    mode.add_argument('--commit-staged', action='store_true', help='Verify body_text/SpicyEngine sync and commit a staged release')
    mode.add_argument('--commit-remote-staged', action='store_true', help='Verify R2 staged pointers and SpicyEngine sync, then commit the live pointers')
    parser.add_argument('--expected-release-id', default=None, help='Require viewer-publications/staged.json to match this 64-hex release ID')
    parser.add_argument('--nightly-work',type=Path,help='Use the scheduled Mac candidate directory')
    parser.add_argument('--keep-candidate',action='store_true',
        help='Resume a candidate an earlier hosted run left in the work directories when it is this run\'s; otherwise delete it and build fresh')
    parser.add_argument('--stage-only',action='store_true',help='Upload and canary the release without flipping the live manifest pointer')
    parser.add_argument('--emit-debug-evidence',action='store_true',
        help='Emit diagnostic Parquet files under archive-model/evidence/ in addition to recording_video_links.parquet')
    parser.add_argument('--spicyengine-origin',default=os.environ.get('SPICYENGINE_ORIGIN'))
    parser.add_argument('--spicyengine-sync-url',default=os.environ.get('SPICYENGINE_SYNC_URL'))
    parser.add_argument('--spicyengine-sync-mode',choices=SPICYENGINE_SYNC_MODES,default=None)
    parser.add_argument('--spicyengine-sync-timeout',type=float,default=float(os.environ.get('SPICYENGINE_SYNC_TIMEOUT', '1200')))
    parser.add_argument('--skip-body-text-check',action='store_true')
    args=parser.parse_args(argv)
    if args.expected_release_id is not None and not args.commit_remote_staged:
        parser.error('--expected-release-id requires --commit-remote-staged')
    if args.nightly_work is not None and not args.execute:
        parser.error('--nightly-work requires --execute')
    if args.keep_candidate and (not args.execute or args.nightly_work is not None):
        parser.error('--keep-candidate requires --execute without --nightly-work')
    if args.stage_only and not args.execute:
        parser.error('--stage-only requires --execute')
    if args.emit_debug_evidence and not args.execute:
        parser.error('--emit-debug-evidence requires --execute')
    stage_only = args.stage_only or (args.execute and os.environ.get('ARCHIVE_STAGE_ONLY') == 'true')
    from viewer_publication.archive_controller import PublicationInputsChanged,_save_continuation
    try:
        spec=load_spec(args.spec)
        if spec.get('status')=='blocked':print(json.dumps(spec,sort_keys=True));return 2
        if not args.execute and not args.commit_staged and not args.commit_remote_staged:
            from viewer_publication.release_gate import DECLARED_CHANGES_PATH, load_causes, load_declared_changes
            if 'release_causes' in spec:
                # The binding runner plans from the checkout root. Standalone plans and
                # publication with the original run artifacts still check every file.
                tracked = None
                if args.check_binding and Path('.git').exists():
                    tracked = set(os.fsdecode(subprocess.check_output(['git', 'ls-files', '-z'])).split('\0'))
                load_causes(spec['release_causes'], tracked=tracked)
            decl_path = Path(args.spec).parent / 'declared-changes.json'
            if decl_path.exists() or decl_path.is_symlink():
                load_declared_changes(decl_path)
            elif args.check_binding and (DECLARED_CHANGES_PATH.exists() or DECLARED_CHANGES_PATH.is_symlink()):
                load_declared_changes(DECLARED_CHANGES_PATH)
        if args.nightly_work is not None:spec=nightly_spec(spec,args.nightly_work)
        if args.keep_candidate:
            if spec.get('resume'):raise ValueError('A declared resume and a kept candidate are separate paths')
            spec=dict(spec,_keep_candidate=True)
        if args.commit_staged or args.commit_remote_staged:
            sync_mode = _resolve_spicyengine_sync_mode(args.spicyengine_sync_mode)
            disabled = sync_mode == 'disabled'
            origin = None if disabled else (args.spicyengine_origin or None)
            sync_url = None if disabled else (args.spicyengine_sync_url or None)
            if args.commit_remote_staged:
                result = commit_remote_staged(
                    spec,
                    expected_release_id=args.expected_release_id,
                    spicyengine_origin=origin,
                    spicyengine_sync_url=sync_url,
                    spicyengine_sync_token=os.environ.get('SPICYENGINE_SYNC_TOKEN') or None,
                    spicyengine_sync_mode=sync_mode,
                    spicyengine_timeout=args.spicyengine_sync_timeout,
                    skip_body_text_check=args.skip_body_text_check,
                    allow_missing_spicyengine_origin=disabled,
                )
            else:
                result = commit_staged(
                    spec,
                    spicyengine_origin=origin,
                    spicyengine_sync_url=sync_url,
                    spicyengine_sync_token=os.environ.get('SPICYENGINE_SYNC_TOKEN') or None,
                    spicyengine_sync_mode=sync_mode,
                    spicyengine_timeout=args.spicyengine_sync_timeout,
                    skip_body_text_check=args.skip_body_text_check,
                    allow_missing_spicyengine_origin=disabled,
                )
            print(json.dumps(result, sort_keys=True))
            return 0
        exec_kwargs = dict(emit_debug_evidence=True) if args.emit_debug_evidence else {}
        if stage_only:
            exec_kwargs['stage_only'] = True
        result = (
            execute(spec, **exec_kwargs)
            if args.execute
            else dict(status='planned', executed=False, model_spec=spec['model_spec'], bucket=spec['bucket'],
                      work=spec['work'], public_origin=spec['public_origin'], targets=spec['targets'],
                      site_dist=spec['site_dist'])
        )
        if args.execute and stage_only:
            work_dir = Path(spec['work'])
            work_dir.mkdir(parents=True, exist_ok=True)
            if result.get('status') == 'staged':
                staged_payload = dict(status='staged', bucket=spec['bucket'], **result['staged'])
                _save_continuation(_staged_publication_path(spec), staged_payload)
            elif result.get('status') in ('input_unchanged', 'release_unchanged'):
                staged_payload = dict(status=result['status'], bucket=spec['bucket'], release_id=result['release_id'])
                _save_continuation(_staged_publication_path(spec), staged_payload)
        if not args.execute and spec.get('_model',{}).get('text_index'):
            result['text_index']=spec['_model']['text_index']
        if not args.execute and 'daily' in spec:result['daily']=spec['daily']
    except PublicationInputsChanged as error:
        if args.nightly_work is None or not spec.get('resume'):parser.error(str(error))
        _save_continuation(args.nightly_work/'inputs-changed.json',dict(reason=str(error)))
        print(str(error),file=sys.stderr)
        return 2
    except (ValueError,OSError,subprocess.SubprocessError) as error:
        parser.error('\n'.join([str(error),*getattr(error,'__notes__',())]))
    daily=result.get('daily') if args.execute else None
    stopped=isinstance(daily,dict) and daily.get('status')!='completed'
    if stage_only and isinstance(result, dict) and 'staged' in result:
        result = {k: v for k, v in result.items() if k != 'staged'}
    print(json.dumps(result,sort_keys=True));return 2 if stopped else 0


if __name__=='__main__':raise SystemExit(main())

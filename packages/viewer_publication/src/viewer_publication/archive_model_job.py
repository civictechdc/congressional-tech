"""Plan or execute the maintained archive model over exact immutable inputs.

A model-only build (no publish, pointer or upload) proves a model or engine change:
``--from-candidate <candidate> --build <fresh folder> --runtime <runtime.json>`` binds this
checkout's model to the completed daily a candidate holds, as the publisher binds it, and
keeps the spec, the runtime copy and its workspace, the ledger, output and scratch in the
build folder. ``--ledger``/``--ledger-base`` pass the retired-link ledger the publisher
passes, and ``--expect-release-id`` fails a control build that does not reproduce a release.
Every build prints the runtime file, binary and limits it runs under (a ``[docspec-runtime]``
line on stderr, before the build) and returns them in its result line as ``engine_runtime``.
``--plan`` checks every pinned local input against its pin and names each one missing or
changed, in seconds; run it before a watched ``--execute``, which repeats the check before it
builds a runtime but only after the watchdog has admitted it.
"""
import argparse
from contextlib import contextmanager
from collections.abc import Mapping
from hashlib import md5
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import sys
from urllib.parse import urlsplit
from uuid import UUID

from congress_api.retention.body_store import validate_key
from congress_api.retention.derived_files import file_identity, check_identity, retain_verified_file
from congress_shared.custody import custody_identity,VerifiedFile
from congress_shared.storage import single_put_md5 as provenance_etag_md5

TABLES=('captures','readings','filename_readings')
ENTITY_TABLES=('meeting_records','appearance_records')
# The Explorer tables (ct-gi01): with recording decisions they add meeting_coverage, videos,
# channels, recording_matches and committee_records. All three inputs or none.
EXPLORER_TABLES=('video_records','committee_records')
OPTIONAL_TABLES=(*ENTITY_TABLES,*EXPLORER_TABLES,'playlist_records','transcript_headings')
OPTIONAL={'engine_config',*OPTIONAL_TABLES,'spicy_regs','refspec','recovery_requirements','text_index','historical_recording_matcher','pdf_cover_evidence','body_qualifications','include_org_entities','publish_org_entities','include_wikidata_links'}
PROVENANCE={'recovery_files':'recoveries','review_files':'reviews','verification_files':'verification',
            'unreadable_files':'unreadable','variant_files':'url_variants',
            'recording_decision_files':'recording_decisions','qualification_files':'qualifications',
            'org_decision_files':'org_decisions'}
REQUIRED={'version',*TABLES,'parser_versions','catalog_version','output','scratch'}
RELEASE_ID=re.compile('[a-f0-9]{12,64}')


def provenance_record_kind(key):
    """Recognize model records; other raw provenance remains identity metadata."""
    parts=key.split('/') if isinstance(key,str) else []
    if (len(parts)==3 and parts[0]=='provenance' and parts[1] in PROVENANCE.values()
            and parts[2].endswith('.jsonl') and parts[2][:-6]):
        return parts[1]
    return None


def _local(value,base):
    if not isinstance(value,str) or not value.strip() or urlsplit(value).scheme:
        raise ValueError('Expected an explicit local path')
    return str((base/value).resolve())


def _pin(value,fields):
    if not isinstance(value,dict) or set(value)!=fields:
        raise ValueError('Input selector requires exactly its declared immutable fields')
    if (not isinstance(value['sha256'],str) or re.fullmatch('[a-f0-9]{64}',value['sha256']) is None
            or type(value['size']) is not int or value['size']<0):
        raise ValueError('Input selector requires a SHA-256 and byte size pin')


def _selector(value,base):
    if not isinstance(value,dict):raise ValueError('A model input requires an immutable selector')
    if value.get('kind')=='parquet':
        _pin(value,{'kind','path','sha256','size'})
        return dict(value,path=_local(value['path'],base))
    if value.get('kind')!='native_table' or set(value)!={'kind','metadata_location','table_uuid','snapshot','schema_id'}:
        raise ValueError('Native input selector requires exact metadata, UUID, snapshot and schema')
    location=value['metadata_location']
    if not isinstance(location,str) or not location.strip():raise ValueError('Invalid native metadata selector')
    uri=urlsplit(location)
    if uri.scheme not in {'','file','s3'} or uri.query or uri.fragment or uri.username or uri.password:
        raise ValueError('Native metadata selector must not contain mutable lookup or credentials')
    if uri.scheme=='s3' and (not uri.netloc or not uri.path.strip('/')):
        raise ValueError('Invalid native metadata selector')
    try:UUID(value['table_uuid'])
    except (ValueError,AttributeError,TypeError):raise ValueError('Native selector requires a table UUID') from None
    if (type(value['schema_id']) is not int or value['schema_id']<0 or
            (value['snapshot'] is not None and (type(value['snapshot']) is not int or
             not -(1<<63)<=value['snapshot']<(1<<63)))):
        raise ValueError('Native selector requires an exact snapshot and schema ID')
    return dict(value,metadata_location=_local(location,base) if not uri.scheme else location)


def load_spec(path):
    """Read only the job description and current definitions, never input payloads."""
    path=Path(path).resolve();value=json.loads(path.read_text())
    return validate_spec(value,base=path.parent)


def validate_spec(value,*,base):
    """Apply the same selector and definition checks to file or daily inputs."""
    if not isinstance(value,dict):raise ValueError('Model job spec must be an object')
    if value.get('status')=='blocked':
        if not isinstance(value.get('reason'),str) or not value['reason']:
            raise ValueError('Blocked model job requires its reason')
        return dict(status='blocked',reason=value['reason'])
    if set(value)-REQUIRED-PROVENANCE.keys()-OPTIONAL:raise ValueError('Model job has unknown fields')
    if not REQUIRED<=value.keys() or type(value['version']) is not int or value['version']!=1:
        raise ValueError('Model job requires version 1 and all explicit inputs')
    result=dict(value,**{name:_selector(value[name],base) for name in TABLES})
    if value.get('text_index') is not None:
        from viewer_publication.archive_text_index import validate_policy
        result['text_index']=validate_policy(value['text_index'],base)
    if value.get('historical_recording_matcher') is not None:
        matcher=value['historical_recording_matcher']
        _pin(matcher,{'path','sha256','size'})
        result['historical_recording_matcher']=dict(matcher,path=_local(matcher['path'],base))
    if value.get('recovery_requirements') is not None:
        requirement=value['recovery_requirements']
        _pin(requirement,{'path','sha256','size','acceptance_policy'})
        if not isinstance(requirement['acceptance_policy'],str) or not requirement['acceptance_policy'].strip():
            raise ValueError('Recovery requirements need a policy version')
        result['recovery_requirements']=dict(requirement,path=_local(requirement['path'],base))
    if value.get('pdf_cover_evidence') is not None:
        cover=value['pdf_cover_evidence']
        _pin(cover,{'path','sha256','size','selection_sha256'})
        if not isinstance(cover['selection_sha256'],str) or re.fullmatch('[0-9a-f]{64}',cover['selection_sha256']) is None:
            raise ValueError('PDF cover evidence requires an exact accepted-selection digest')
        result['pdf_cover_evidence']=dict(cover,path=_local(cover['path'],base))
    if value.get('body_qualifications') is not None:
        quals=value['body_qualifications']
        _pin(quals,{'path','sha256','size'})
        result['body_qualifications']=dict(quals,path=_local(quals['path'],base))
    for name in OPTIONAL_TABLES:
        if value.get(name) is not None:
            result[name]=_selector(value[name],base)
    if value.get('spicy_regs') is not None:
        _pin(value['spicy_regs'],{'path','sha256','size'})
        result['spicy_regs']=dict(value['spicy_regs'],path=_local(value['spicy_regs']['path'],base))
    elif any(value.get(name) is not None for name in OPTIONAL_TABLES):
        raise ValueError('Entity inputs require pinned spicy-regs generations')
    if value.get('refspec') is not None:
        _pin(value['refspec'],{'path','sha256','size'})
        result['refspec']=dict(value['refspec'],path=_local(value['refspec']['path'],base))
    explorer=[value.get(name) is not None for name in EXPLORER_TABLES]+[bool(value.get('recording_decision_files'))]
    if any(explorer) and not (all(explorer) and all(value.get(name) is not None for name in ENTITY_TABLES)):
        raise ValueError('Explorer tables require video_records, committee_records and recording decisions together, with the entity tables')
    for org_flag in ('include_org_entities','publish_org_entities','include_wikidata_links'):
        if value.get(org_flag) is not None and type(value[org_flag]) is not bool:
            raise ValueError(f'{org_flag} must be a boolean')
    if (value.get('include_org_entities') or value.get('publish_org_entities') or value.get('include_wikidata_links') or value.get('org_decision_files')) and not all(value.get(name) is not None for name in ENTITY_TABLES):
        raise ValueError('Organization entity tables require meeting_records and appearance_records')
    for name in ['output','scratch']:result[name]=_local(value[name],base)
    if 'engine_config' in value:result['engine_config']=_local(value['engine_config'],base)
    output,scratch=Path(result['output']),Path(result['scratch'])
    if output.is_relative_to(scratch) or scratch.is_relative_to(output):
        raise ValueError('Model output and scratch must be separate fresh directories')
    for name,family in PROVENANCE.items():
        files=value.get(name,[])
        if not isinstance(files,list):raise ValueError('Pinned provenance inputs must be arrays')
        result[name]=[]
        for item in files:
            _pin(item,{'key','path','sha256','size'})
            key=item['key']
            if provenance_record_kind(key)!=family:
                raise ValueError('Expected a provenance record of the declared object family')
            validate_key(key)
            result[name].append(dict(item,path=_local(item['path'],base)))
    from congress_api.lake import compatible_versions,filenames
    from viewer_publication.archive_model_profile import SELECTED_SOURCES,current_parser_versions
    pv=value.get('parser_versions')
    if not isinstance(pv,dict):
        raise ValueError('Parser versions must match the current definitions')
    for name in SELECTED_SOURCES:
        if value.get(name) is not None and name not in pv:
            raise ValueError(f'Model job with {name} requires pinned {name} parser_versions')
    if pv!=current_parser_versions(pv.keys()):
        raise ValueError('Parser versions must match the current definitions')
    # A stale or unproved compatible entry refuses here, before any input is opened.
    compatible_versions.load_registry()
    if value['catalog_version']!=filenames.current_version():
        raise ValueError('Catalog version must match the current definition')
    return result


def _spicy_tables(text,base):
    """The generations a spicy-regs input states and the tables it pins, by name, with local paths.

    Each table path is ``generations/<family>/<digest>/<key>``, spicy-regs' own layout, so a
    table cannot be read under a generation other than the one its family states.
    """
    from viewer_publication.archive_model import SPICY_SCHEMAS,spicy_generations
    value=json.loads(text)
    if not isinstance(value,dict) or set(value)!={'version','source','generations','tables'} or value['version']!=1:
        raise ValueError('spicy-regs input requires version 1, its source, generations and tables')
    generations=spicy_generations(value['generations'])
    tables=value['tables']
    if not isinstance(tables,dict) or set(tables)!=set(SPICY_SCHEMAS):
        raise ValueError('spicy-regs input must pin every table: '+', '.join(sorted(SPICY_SCHEMAS)))
    pinned={}
    for name,table in sorted(tables.items()):
        _pin(table,{'family','key','path','sha256','size','rows'})
        if table['family'] not in generations or table['path']!=(
                f"generations/{table['family']}/{generations[table['family']]}/{table['key']}"):
            raise ValueError('spicy-regs table is not under its stated generation: '+name)
        pinned[name]=dict(table,path=_local(table['path'],base))
    return generations,pinned


def _spicy_arguments(pin,hold):
    """Read the pinned spicy-regs input and hold each table it binds to a stated generation."""
    generations,tables=_spicy_tables(Path(hold(pin)).read_text(),Path(pin['path']).parent)
    return dict(generations=generations,tables={name:dict(kind='parquet',path=hold(table)) for name,table in tables.items()})


def _refspec_tables(text,base):
    from viewer_publication.refspec_inputs import refspec_tables_from_manifest
    manifest,tables=refspec_tables_from_manifest(text,base)
    return manifest,tables


def _refspec_arguments(pin,hold):
    """Verify and hold the pinned RefSpec manifest, view-manifest, and tables."""
    from viewer_publication.refspec_inputs import fetch_pinned,refspec_profile_pin
    held_manifest=hold(pin)
    manifest,tables=_refspec_tables(Path(held_manifest).read_text(),Path(pin['path']).parent)
    # Run full row/view-manifest consistency check before holding individual tables.
    fetch_pinned(pin['path'],expected_sha256=pin['sha256'],expected_size=pin['size'],offline=True)
    held_tables={
        name:dict(kind='parquet',path=hold(table))
        for name,table in tables.items() if not name.startswith('_')
    }
    if '_view_manifest' in tables:
        hold(tables['_view_manifest'])
    return dict(tables=held_tables,pin=refspec_profile_pin(dict(pin,path=held_manifest)))


class CheckedInputs(dict):
    """check_inputs' result: {path: VerifiedFile} for every pinned local input of one spec.

    model_arguments refuses an input this mapping lacks instead of reading it itself, so the check
    and the build cannot drift apart over which spec fields are inputs.
    """


def check_inputs(spec):
    """Check every pinned local input against its pin and name each one missing, unreadable or changed.

    One sha256 and size pass per physical file (hard-linked aliases share it), by file_identity,
    the pass model_arguments makes when it holds a file, so a bound but unfetched or changed file
    is refused in seconds, before any runtime, folder or watchdog admission. Returns CheckedInputs,
    model_arguments' verified_files, so execution reads each file once. A lake table is pinned by
    snapshot and is not read here; the spicy-regs input is checked before the tables it names are.
    """
    checked,by_file,problems=CheckedInputs(),{},[]
    def check(label,pin):
        path=pin['path']
        try:
            physical=custody_identity(path)[:2]
            if physical not in by_file:by_file[physical]=file_identity(path)
        except FileNotFoundError:
            problems.append(f'Pinned model input missing: {path} ({label})');return False
        except (OSError,ValueError) as error:
            problems.append(f'Pinned model input unreadable: {path} ({label}): {error}');return False
        try:check_identity(by_file[physical],dict(sha256=pin['sha256'],bytes=pin['size']),path)
        except ValueError:
            problems.append(f'Pinned model input changed: {path} ({label})');return False
        checked[path]=by_file[physical]
        return True
    for name in PROVENANCE:
        for value in spec[name]:check(name+' '+value['key'],value)
    for name in (*TABLES,*OPTIONAL_TABLES):
        if spec.get(name) is not None and spec[name]['kind']=='parquet':check(name,spec[name])
    for name in ('historical_recording_matcher','recovery_requirements','pdf_cover_evidence','body_qualifications'):
        if spec.get(name) is not None:check(name,spec[name])
    spicy=spec.get('spicy_regs')
    if spicy is not None and check('spicy_regs',spicy):
        for name,table in _spicy_tables(Path(spicy['path']).read_text(),Path(spicy['path']).parent)[1].items():
            check('spicy_regs '+name,table)
    refspec_pin=spec.get('refspec')
    if refspec_pin is not None and check('refspec',refspec_pin):
        _manifest,ref_tables=_refspec_tables(Path(refspec_pin['path']).read_text(),Path(refspec_pin['path']).parent)
        for name,table in ref_tables.items():
            check('refspec '+name,table)
        from viewer_publication.refspec_inputs import fetch_pinned
        try:
            fetch_pinned(refspec_pin['path'],expected_sha256=refspec_pin['sha256'],expected_size=refspec_pin['size'],offline=True)
        except Exception as error:
            problems.append(f'Pinned model input changed: {refspec_pin["path"]} (refspec): {error}')
    if problems:raise ValueError(f'{len(problems)} pinned model inputs missing, unreadable or changed: '+'; '.join(problems))
    return checked


def _require_fresh(spec):
    for name in ['output','scratch']:
        path=Path(spec[name])
        if path.exists() or path.is_symlink():
            raise ValueError('Model output and scratch must be fresh')


def preflight(spec):
    """What execution checks before it builds a runtime or holds anything: fresh output and scratch, then the inputs."""
    _require_fresh(spec)
    return check_inputs(spec)


@contextmanager
def model_arguments(spec, *, provenance_etags=None,verified_files=None,allow_existing_output=False):
    """Hold verified local inputs until native consumption completes successfully.

    The retained names prevent original-path replacement from selecting new bytes.
    Custody checks on exit reject in-place changes before the caller accepts output.
    One physical file has one verification and one retained name, including aliases.
    """
    if not allow_existing_output:_require_fresh(spec)
    if verified_files is None:verified_files={}
    if not isinstance(verified_files,Mapping):raise ValueError('Verified input custody must be a path mapping')
    etags=None
    if provenance_etags is not None:
        keys={value['key'] for name in PROVENANCE for value in spec[name]}
        if not isinstance(provenance_etags,Mapping) or set(provenance_etags)!=keys:
            raise ValueError('Selected provenance keys must exactly match their ETags')
        etags={}
        for key,etag in provenance_etags.items():
            etags[key]=provenance_etag_md5(etag)
    parent=Path(spec['scratch']).parent
    parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.'+Path(spec['scratch']).name+'-inputs-',dir=parent) as directory:
        retained={}

        def hold(value,expected_md5=None):
            path=Path(value['path'])
            identity=custody_identity(path)
            physical=identity[:2]
            expected=dict(sha256=value['sha256'],bytes=value['size'])
            key='Pinned model input changed: '+str(path)
            if physical in retained:
                source,verified=retained[physical]
                verified.require(verified.path)
                if identity!=source.custody:
                    raise ValueError('Verified catalog file custody changed: '+str(path))
                check_identity(verified,expected,key)
                if expected_md5 is not None and source.get('md5')!=expected_md5:
                    raise ValueError('Local provenance bytes differ from the selected ETag')
                return str(verified.path)
            verified=verified_files.get(str(path))
            if verified is not None:
                if not isinstance(verified,VerifiedFile):raise ValueError('Expected process-local verified input custody')
                verified.require(path)
            elif isinstance(verified_files,CheckedInputs):
                raise ValueError('Pinned model input was not checked before execution: '+str(path))
            else:
                verified=file_identity(path,additional_hashes={'md5':md5} if expected_md5 is not None else None)
            check_identity(verified,expected,key)
            if expected_md5 is not None and verified.get('md5')!=expected_md5:
                raise ValueError('Local provenance bytes differ from the selected ETag')
            destination=Path(directory)/(str(len(retained))+'-'+path.name)
            owned=retain_verified_file(path,destination,expected=verified,key=key)
            retained[physical]=(verified,owned)
            return str(owned.path)

        arguments={}
        # Verify provenance first so any physical aliases share its one SHA/MD5 pass.
        for name in PROVENANCE:
            arguments[name]=[dict(key=value['key'],path=hold(value,None if etags is None else etags[value['key']]))
                             for value in spec[name]]
        for name in TABLES:
            value=spec[name]
            arguments[name]=(dict(kind='parquet',path=hold(value))
                             if value['kind']=='parquet' else dict(value))
        for name in OPTIONAL_TABLES:
            if spec.get(name) is not None:
                value=spec[name]
                arguments[name]=(dict(kind='parquet',path=hold(value))
                                 if value['kind']=='parquet' else dict(value))
        if spec.get('historical_recording_matcher') is not None:
            matcher=spec['historical_recording_matcher']
            arguments['historical_recording_matcher']=dict(matcher,path=hold(matcher))
        if spec.get('recovery_requirements') is not None:
            value=spec['recovery_requirements']
            arguments['recovery_requirements']=dict(value,path=hold(value))
        if spec.get('pdf_cover_evidence') is not None:
            value=spec['pdf_cover_evidence']
            arguments['pdf_cover_evidence']=dict(value,path=hold(value))
        if spec.get('body_qualifications') is not None:
            value=spec['body_qualifications']
            arguments['body_qualifications']=dict(value,path=hold(value))
        if spec.get('spicy_regs') is not None:
            arguments['spicy_regs']=_spicy_arguments(spec['spicy_regs'],hold)
        if spec.get('refspec') is not None:
            arguments['refspec']=_refspec_arguments(spec['refspec'],hold)
        for _source,verified in retained.values():verified.require(verified.path)
        yield arguments
        for _source,verified in retained.values():verified.require(verified.path)


def bind_candidate(candidate,build,runtime):
    """Write ``<build>/model-spec.json`` for the completed daily a candidate holds.

    The binding is the publisher's resume path (``resume_daily_inputs``): the daily summary
    must match the digest sealed in the candidate's model intent, and completed_daily_inputs
    binds this checkout's template to its pins, catalog version and provenance records. It
    refuses, as the publisher does, a daily whose entity versions differ from this checkout's.
    A candidate is a copy, so each record is read from its own archive-daily-provenance. Every
    pinned input of the bound spec is checked (check_inputs) before anything is written, so a
    refused bind runs again as it is once the input is right. The runtime is copied with its file
    paths made absolute and its workspace in the build; the credentials file is named, never opened.
    Returns the spec's path, the model definition files added, removed or changed since the
    candidate's model intent (a changed model is what the command is for, so it is reported, not
    refused; ``_require_model_definition`` refuses a publisher resume on the same comparison), and
    the check's result.
    """
    from docspec_client.client import runtime_paths
    # Imported here: archive_controller and archive_publish_job import this module.
    from viewer_publication.archive_controller import _read_continuation
    from viewer_publication.archive_model_profile import _definition_hashes
    from viewer_publication.archive_publish_job import ROOT,resume_daily_inputs
    candidate,build,runtime=Path(candidate).resolve(),Path(build).resolve(),Path(runtime).resolve()
    if build.exists() or build.is_symlink():raise ValueError('The build folder must be fresh: '+str(build))
    template=load_spec(ROOT/'model/jobs/publish-model.json')
    model=resume_daily_inputs(template,dict(work=str(candidate/'archive-daily')),
                               publish_work=candidate/'archive-publish')['model']
    _,intent=_read_continuation(candidate/'archive-publish',daily=True)
    try:
        recorded,current=intent['profile']['profile']['file_hashes'],_definition_hashes(ROOT)
        changes=sorted(name for name in recorded.keys()|current.keys() if recorded.get(name)!=current.get(name))
    except (KeyError,TypeError,AttributeError):
        raise ValueError("The candidate's model intent lacks its model definition hashes") from None
    held=candidate/'archive-daily-provenance'
    for name in PROVENANCE:
        model[name]=[dict(row,path=str(held/Path(row['path']).name)) for row in model[name]]
    settings=json.loads(runtime.read_text())
    if not isinstance(settings,dict):raise ValueError('Engine runtime must be an object: '+str(runtime))
    settings=runtime_paths(settings,runtime.parent)
    bound=dict(model,output=str(build/'archive-release'),scratch=str(build/'archive-model'),engine_config=str(build/'runtime.json'))
    checked=check_inputs(validate_spec(bound,base=build))
    (build/'workspace').mkdir(parents=True)
    (build/'runtime.json').write_text(json.dumps(dict(settings,workspace=str(build/'workspace')),indent=1))
    path=build/'model-spec.json'
    path.write_text(json.dumps(bound,indent=1,sort_keys=True))
    return path,changes,checked


def check_ledger(*,ready=None,base=None):
    """Refuse a ledger the build cannot read, before a candidate is bound or anything is written."""
    if ready is not None:
        for name in ('prior_links','prior_sources','base_retired','prior_witnesses',
                     'base_witness_key_map','prior_people','base_person_aliases'):
            if not (Path(ready)/(name+'.parquet')).is_file():
                raise ValueError(f'Ledger folder lacks {name}.parquet: {Path(ready).resolve()}')
    if base is not None:
        from viewer_publication.release_gate import require_ledger_history
        require_ledger_history(base,[])


def ledger_files(spec,*,ready=None,base=None):
    """The retired-link ledger the publisher passes, as (prior_links, base_retired) paths; check_ledger first.

    ``ready`` holds the files a past publish wrote (its ``archive-publish/ledger``); ``base`` is
    a release folder carrying retired_links.parquet, derived beside the output by the same two
    release_gate calls the publisher's fetch_base makes. Neither: (None, None), an empty ledger.
    """
    if ready is not None:
        ready=Path(ready).resolve()
        return ready/'prior_links.parquet',ready/'base_retired.parquet'
    if base is None:return None,None
    from viewer_publication.release_gate import prior_links
    folder=Path(spec['output']).parent/'ledger'
    if folder.exists() or folder.is_symlink():raise ValueError('The derived ledger folder must be fresh: '+str(folder))
    return prior_links(base,[],folder)


def execute(spec,*,prior_links=None,base_retired=None,verified_files=None,emit_debug_evidence=False):
    """Verify inputs, then invoke the one maintained model producer.

    prior_links/base_retired are the retired-link ledger (ledger_files); without them the
    model's ledger starts empty, and every key the base had retired vanishes from the release.
    verified_files is preflight's result when the caller has run it already (the CLI does,
    before it derives a ledger); otherwise preflight runs here first.
    The runtime is the spec's engine_config or the client's fallback (choose_runtime; a
    --from-candidate build names the copy in its build folder, so it never falls back). Its
    record (runtime_record) is printed before the build and returned as `engine_runtime`.
    """
    if verified_files is None:verified_files=preflight(spec)
    from docspec_client.client import NativeDatasets,choose_runtime,runtime_record
    from viewer_publication.archive_model import build_release
    engine_config,choice=choose_runtime(spec.get('engine_config'))
    if not engine_config:raise ValueError('Model execution requires engine_config or DOCSPEC_RUNTIME_CONFIG')
    with model_arguments(spec,verified_files=verified_files) as arguments:
        with NativeDatasets.from_config(engine_config) as engine:
            ran=runtime_record(engine_config,choice,log=sys.stderr)
            manifest=build_release(**arguments,parser_versions=spec['parser_versions'],
                catalog_version=spec['catalog_version'],engine=engine,
                output=Path(spec['output']),scratch=Path(spec['scratch']),
                prior_links=prior_links,base_retired=base_retired,
                include_org_entities=bool(spec.get('include_org_entities') or spec.get('publish_org_entities') or spec.get('include_wikidata_links')),
                publish_org_entities=bool(spec.get('publish_org_entities')),
                include_wikidata_links=bool(spec.get('include_wikidata_links')),
                emit_debug_evidence=emit_debug_evidence)
    if spec.get('text_index'):
        from viewer_publication.archive_text_index import finish_text_index
        manifest=finish_text_index(spec,spec['output'])
    if prior_links is None:
        ledger=None
    else:
        ledger=dict(prior_links=str(prior_links),base_retired=str(base_retired))
        for name in ('prior_witnesses','base_witness_key_map','prior_people','base_person_aliases',
                     'prior_organizations','prior_organization_redirects','prior_witness_organizations',
                     'prior_org_registry_matches'):
            sibling=Path(prior_links).with_name(f'{name}.parquet')
            if sibling.is_file():
                ledger[name]=str(sibling)
    return dict(status='built',executed=True,release_id=manifest['release_id'],engine_config=engine_config,engine_runtime=ran,ledger=ledger,
        output=spec['output'],scratch=spec['scratch'],rows={entry['name']:entry['rows'] for entry in manifest['files']})


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--spec',type=Path)
    source.add_argument('--from-candidate',type=Path,metavar='CANDIDATE',
        help='a completed daily candidate (archive-daily, archive-daily-provenance, archive-publish) to bind into --build')
    source.add_argument('--retire-build',type=Path,metavar='BUILD',
        help='record release/evidence digests and retire output, scratch, workspace and ledger of a model-only build')
    parser.add_argument('--build',type=Path,help='fresh folder for the spec, runtime copy, workspace, ledger, output and scratch '
                        '(retire heavy output/scratch after comparison with --retire-build <folder> --execute)')
    parser.add_argument('--runtime',type=Path,help='the engine runtime file the build copies, its workspace moved into --build')
    mode=parser.add_mutually_exclusive_group();mode.add_argument('--plan',action='store_true');mode.add_argument('--execute',action='store_true')
    ledger=parser.add_mutually_exclusive_group()
    ledger.add_argument('--ledger',type=Path,help='folder with ready-made prior_links, prior_sources and base_retired Parquet')
    ledger.add_argument('--ledger-base',type=Path,help='release folder carrying retired_links.parquet to derive the ledger from')
    parser.add_argument('--expect-release-id',help='fail unless the built release id starts with these 12 to 64 hex characters')
    parser.add_argument('--emit-debug-evidence',action='store_true',
                        help='emit diagnostic Parquet files under scratch/evidence/ in addition to recording_video_links.parquet')
    args=parser.parse_args(argv)
    if args.retire_build is not None:
        if args.build or args.runtime or args.ledger or args.ledger_base or args.expect_release_id or args.emit_debug_evidence:
            parser.error('--retire-build takes only --plan or --execute')
        import runpy
        from viewer_publication.archive_publish_job import ROOT
        disk=runpy.run_path(str(ROOT/'scripts/archive_disk.py'))
        try:
            result=disk['retire_model_build'](args.retire_build,execute=args.execute)
        except (ValueError,OSError) as error:
            parser.error(str(error))
        print(json.dumps(result,sort_keys=True))
        return 0
    if args.from_candidate is None and (args.build or args.runtime) or args.from_candidate and not (args.build and args.runtime):
        parser.error('--from-candidate needs --build and --runtime, and --spec takes neither')
    if not args.execute and (args.ledger or args.ledger_base or args.expect_release_id or args.emit_debug_evidence):
        parser.error('--ledger, --ledger-base, --expect-release-id and --emit-debug-evidence apply only with --execute')
    if args.expect_release_id is not None and not RELEASE_ID.fullmatch(args.expect_release_id):
        parser.error('An expected release id is 12 to 64 lowercase hex characters')
    if args.from_candidate and args.execute and not (args.ledger or args.ledger_base):
        parser.error('A candidate build needs the ledger its publisher passed: --ledger or --ledger-base')
    try:
        check_ledger(ready=args.ledger,base=args.ledger_base)
        # A candidate's bind has checked its inputs already; each file is read once.
        path,changes,verified=(bind_candidate(args.from_candidate,args.build,args.runtime) if args.from_candidate
                               else (args.spec,None,None))
        spec=load_spec(path)
        if spec.get('status')=='blocked':
            print(json.dumps(spec,sort_keys=True));return 2
        if args.execute:
            if verified is None:verified=preflight(spec)
            prior,retired=ledger_files(spec,ready=args.ledger,base=args.ledger_base)
            result=execute(spec,prior_links=prior,base_retired=retired,verified_files=verified,
                           emit_debug_evidence=args.emit_debug_evidence)
        else:
            if verified is None:verified=check_inputs(spec)
            files={id(identity):identity for identity in verified.values()}  # aliases share one identity
            result=dict(status='planned',executed=False,
                inputs={name:spec[name] for name in (*TABLES,*OPTIONAL_TABLES) if spec.get(name) is not None},output=spec['output'],scratch=spec['scratch'],
                parser_versions=spec['parser_versions'],catalog_version=spec['catalog_version'],
                verified_inputs=dict(files=len(files),bytes=sum(identity['bytes'] for identity in files.values())))
            if spec.get('historical_recording_matcher'):
                result['inputs']['historical_recording_matcher']=spec['historical_recording_matcher']
            if spec.get('pdf_cover_evidence'):
                result['inputs']['pdf_cover_evidence']=spec['pdf_cover_evidence']
            if spec.get('body_qualifications'):
                result['inputs']['body_qualifications']=spec['body_qualifications']
            if spec.get('text_index'):
                result['text_index']=spec['text_index']
        if args.from_candidate:result.update(spec=str(path),model_definition_changes_from_candidate=changes)
    except (ValueError,OSError) as error:parser.error(str(error))
    print(json.dumps(result,sort_keys=True))
    if args.expect_release_id and not result['release_id'].startswith(args.expect_release_id):
        print(f"Built release {result['release_id']} differs from the expected {args.expect_release_id}",file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':raise SystemExit(main())

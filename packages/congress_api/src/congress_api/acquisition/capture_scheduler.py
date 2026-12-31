"""Public release scheduling and bounded, append-only raw capture."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from dataclasses import replace
from contextlib import ExitStack
import hashlib
import ipaddress
from itertools import chain
import json
import os
import resource
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import parse_qsl, urlsplit

import pyarrow as pa
import pyarrow.parquet as pq

from congress_api.acquisition.admission import AdmissionDenied
from congress_api.acquisition.capture_seeds import inventories
from congress_api.models.archive_profile import RULE_FIELDS, validate_capture_profile
from congress_api.acquisition.fetcher import CaptureScope, Fetcher, HostPacer
from congress_api.acquisition.public_release import file_identity, open_release
from congress_api.retention.archive_members import ZipLimits
from congress_api.retention.body_store import validate_record
from congress_api.retention.pipeline_raw import new_run_id
from congress_api.retention.receipt_privacy import LocalPathRefused
from congress_api.retention.provenance import field, json_input, parquet_output, run_job
from congress_api.retention.receipt_writer import ReceiptWriter
from congress_api.retention.receipt_privacy import credential_parameters

PAGE_BYTES = 8 << 20
WIKIDATA_RECONCILE_HOST = 'wikidata-reconciliation.wmcloud.org'
WIKIDATA_RECONCILE_USER_AGENT = 'congressional-tech-reconcile/1.0 (anonymous)'
PACING = dict(default_gap_seconds=0.2,provider_gap_seconds=0,
              hosts={'docs.house.gov':dict(gap_seconds=1.2,backoffs={'403':60}),
                     WIKIDATA_RECONCILE_HOST:dict(gap_seconds=0.25,backoffs={'429':20,'503':20})})


def default_request_headers(url):
    """Return fixed anonymous headers for hosts that require explicit client identification."""
    if urlsplit(url).hostname == WIKIDATA_RECONCILE_HOST:
        return {'User-Agent': WIKIDATA_RECONCILE_USER_AGENT, 'Accept': 'application/json'}
    return {}


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def _utc(value):
    stamp = datetime.fromisoformat(value.replace('Z','+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Scheduler time needs a timezone')
    return stamp.astimezone(timezone.utc).isoformat()


def _positive(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(name + ' must be a positive integer')
    return value


def resolve_host(host):
    return list({item[4][0] for item in socket.getaddrinfo(host,None,type=socket.SOCK_STREAM)})


class CapturePolicy:
    def __init__(self, path, *, resolve=resolve_host):
        value=json.loads(Path(path).read_text())
        if (not isinstance(value,dict) or set(value)!={'version','entries'} or type(value['version']) is not int or value['version']!=1
                or not isinstance(value['entries'],list)):
            raise ValueError('Invalid capture scope registry')
        self.entries=[]
        families=set()
        for entry in value['entries']:
            if (not isinstance(entry,dict) or set(entry)!={'family','patterns','exclusions'}
                    or not isinstance(entry['family'],str) or entry['family'] in families
                    or not re.fullmatch(r'[a-z0-9_-]+(?:/[a-z0-9_-]+)*',entry['family'])
                    or not isinstance(entry['patterns'],list) or not entry['patterns']
                    or not isinstance(entry['exclusions'],list)
                    or any(not isinstance(x,str) or not x for x in entry['patterns']+entry['exclusions'])):
                raise ValueError('Invalid capture scope entry')
            families.add(entry['family'])
            scope=CaptureScope(entry['patterns'],entry['exclusions'],resolve=resolve)
            self.entries.append((entry,scope))
        self.digest=hashlib.sha256(
            json.dumps({'version':1,'entries':[entry for entry,_ in self.entries]},sort_keys=True,separators=(',',':')).encode('utf-8')
        ).hexdigest()

    def require_capture(self):
        if not self.entries:
            raise ValueError('Cannot capture with an empty scope registry')

    def pattern_family(self,url):
        """Check static URL syntax and capture-scope regexes without live DNS resolution."""
        if not _safe_reference(url):return None
        try:
            if not ipaddress.ip_address(urlsplit(url).hostname).is_global:return None
        except ValueError:
            pass
        return next((entry['family'] for entry,scope in self.entries if scope.matches_static(url)),None)

    def family(self,url):
        if not isinstance(url,str) or len(url.encode('utf-8'))>16384:return None
        return next((entry['family'] for entry,scope in self.entries if scope(url)),None)

    def __call__(self,url):
        return self.family(url) is not None

    def sql(self,column):
        choices=[]
        for entry,_ in self.entries:
            include=' OR '.join(f'regexp_like({column},{_literal(pattern)})' for pattern in entry['patterns'])
            exclude=' OR '.join(f'regexp_like({column},{_literal(pattern)})' for pattern in entry['exclusions']) or 'false'
            choices.append(f'WHEN ({include}) AND NOT ({exclude}) THEN {_literal(entry["family"])}')
        return 'CASE '+' '.join(choices)+" ELSE cast(NULL AS VARCHAR) END" if choices else 'cast(NULL AS VARCHAR)'


def _safe_reference(value):
    """Check URI references without resolving or rewriting their identity."""
    if not isinstance(value,str):return False
    try:
        if len(value.encode('utf-8'))>16384 or any(ord(c)<0x20 or ord(c)==0x7f for c in value):return False
        validate_record(value)
        parts=urlsplit(value)
        if parts.scheme.lower() not in {'','http','https'} or (parts.scheme and not parts.hostname):
            return False
        names={row['parameter'].casefold() for row in credential_parameters()}
        return (parts.username is None and parts.password is None and
            not any(name.casefold() in names for name,_ in parse_qsl(parts.query,keep_blank_values=True)))
    except (ValueError,UnicodeError):
        return False


def _require_capture_authority(release):
    """Display-only releases never authorize queue work or network capture."""
    origins=(release,release.get('origin'),release.get('manifest_origin'))
    if any(isinstance(origin,dict) and (origin.get('kind')=='seed_v5'
            or origin.get('display_only') is True) for origin in origins):
        raise ValueError('A display-only release cannot authorize capture')


def load_release(*,work,release_root=None,pointer=None,session=None):
    """Select one public release once; verify all release-pinned scheduler inputs."""
    release_id,manifest,fetch=open_release(work=work,release_root=release_root,pointer=pointer,session=session)
    _require_capture_authority(manifest)
    selected={name:fetch(name) for name in ('url_state.parquet','capture_scope.json','capture_profile.json','url_variants.parquet')}
    CapturePolicy(selected['capture_scope.json'])
    files={row['name']:row for row in manifest['files']}
    return dict(release_id=release_id,state=selected['url_state.parquet'],scope=selected['capture_scope.json'],
        profile=selected['capture_profile.json'],variants=selected['url_variants.parquet'],
        origin='public' if pointer else 'local',manifest_origin=manifest.get('origin'),
        identities={name:files[name] for name in selected})


def _records(path):
    with pq.ParquetFile(path) as source:
        for batch in source.iter_batches(batch_size=64):
            yield from batch.to_pylist()


def _url_binding(release,engine):
    """Bind SQL, rules, variants and engine to the selected immutable release."""
    _require_capture_authority(release)
    for key,name in [('state','url_state.parquet'),('scope','capture_scope.json'),
                     ('profile','capture_profile.json'),('variants','url_variants.parquet')]:
        file_identity(release[key],release['identities'][name])
    profile=validate_capture_profile(json.loads(Path(release['profile']).read_text()),
        engine_revision=engine.source_revision)
    definitions={name:profile['sql'][name]['text'] for name in ('url_normalized','url_keys')}
    binding=dict(sql=definitions,rules=profile['url_rules'],variants_sha256=release['identities']['url_variants.parquet']['sha256'],
        engine_revision=profile['engine_revision'])
    digest=hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    if release.get('url_key_definition_sha256',digest)!=digest:
        raise ValueError('Capture profile changed within the capture run')
    return binding,digest,profile


def _profile_inputs(release,binding,work):
    return [json_input(work,'url_rules',binding['rules'],**{name:'Utf8' for name in RULE_FIELDS}),
            dict(name='url_variants',kind='parquet',path=str(Path(release['variants']).resolve()))]


def _key_steps(binding,sources):
    union=' UNION ALL '.join(f"SELECT {_literal(prefix+':')} || {column} AS input_id,{column} AS url FROM {name}"
        for name,prefix,column in sources)
    return [dict(name='url_inputs',sql=f'SELECT DISTINCT input_id,url FROM ({union}) WHERE url IS NOT NULL'),
        dict(name='url_normalized',sql=binding['sql']['url_normalized'],materialize=True),
        dict(name='url_keys',sql=binding['sql']['url_keys'],materialize=True)]


def _key_queries():
    # A historical state address the shared definition cannot key (e.g. '' or
    # 'http://File URL path: ...') is unfetchable: it is counted and never
    # scheduled. Any other missing, empty or duplicate key is a definition fault.
    return [dict(name='invalid_url_keys',sql='''SELECT count(*) AS violations FROM url_inputs i
        FULL JOIN url_keys k ON i.input_id=k.input_id WHERE i.input_id IS NULL OR k.input_id IS NULL
        OR (k.url IS DISTINCT FROM i.url)
        OR ((k.url_key IS NULL OR k.url_key='') AND k.input_id NOT LIKE 'state:%')'''),
        dict(name='unkeyable_states',sql='''SELECT count(*) AS states FROM url_keys
            WHERE input_id LIKE 'state:%' AND (url_key IS NULL OR url_key='')'''),
        dict(name='duplicate_url_keys',sql='''SELECT count(*) AS violations FROM
            (SELECT input_id FROM url_keys GROUP BY input_id HAVING count(*)>1)''')]


def _check_keys(values):
    if any(values[name][0]['violations'] for name in ('invalid_url_keys','duplicate_url_keys')):
        raise ValueError('Shared url_key definition did not preserve one key per input')


# Fetch-address repairs reuse the release's bound url_rules: these wrapper rules
# already give the observed and repaired spellings one url_key. Trailing encoded
# spaces have no keying rule, so a trimmed spelling is a separate-key candidate
# that stays bound to the observed row's key.
ADDRESS_REPAIR_RULES=('download-ampersand-query','senate-notfound','lis-gpo')
TRAILING_SPACES=r'(?:%20)+$'
DISCOVERY_URL_SQL='url_resolve(href,coalesce(url_resolve(base_href,context),context))'


def _repair_spelling(rules):
    """One regex for observed spellings that have a repaired fetch address."""
    patterns=[rule['pattern'] for rule in rules if rule['id'] in ADDRESS_REPAIR_RULES]
    return '|'.join(f'(?:{pattern})' for pattern in [*patterns,TRAILING_SPACES])


def _address_repairs_sql(source):
    """Repaired fetch spellings of (url,url_key) rows; each keeps its source key."""
    ids=','.join(map(_literal,ADDRESS_REPAIR_RULES))
    return f"""SELECT CASE r.decoder WHEN 'percent' THEN uri_normalize_encoding(url_resolve(
            percent_decode_utf8(regexp_replace(s.url,r.pattern,r.replacement)),cast(NULL AS VARCHAR)))
        ELSE regexp_replace(s.url,r.pattern,r.replacement) END AS url,s.url_key
        FROM ({source}) s JOIN url_rules r ON r.id IN ({ids}) AND regexp_like(s.url,r.pattern)
        UNION ALL SELECT regexp_replace(s.url,{_literal(TRAILING_SPACES)},'') AS url,s.url_key
        FROM ({source}) s WHERE regexp_like(s.url,{_literal(TRAILING_SPACES)})"""


def _campaign_candidates_sql(targets):
    """Explicit campaign candidates carry their target's url_key, not their own."""
    return f"""SELECT cc.candidate_url AS url,kt.url_key FROM campaign_candidates cc
        JOIN ({targets}) kt ON kt.url=cc.target_url WHERE kt.url_key IS NOT NULL"""


def reviewed_cutoffs(urls):
    urls=tuple(urls)
    if len(urls)>1024 or any(not isinstance(url,str) or not url or len(url.encode('utf-8'))>16384 for url in urls):
        raise ValueError('Reviewed cutoff input exceeds its metadata allowance')
    for url in urls:
        validate_record(url)
    return urls


def _record_attempt(path,url,*,attempted,complete=None,outcome=None,http_status=None,error_type=None,receipt_key=None):
    import gzip
    with gzip.open(path,'at',encoding='utf-8') as out:
        out.write(json.dumps(dict(url=url,attempted=attempted,complete=complete,outcome=outcome,
            http_status=http_status,error_type=error_type,receipt_key=receipt_key))+'\n')


def _attempted_input(work,path,**fields):
    # A zero-file JSON input has zero native partitions and cannot build a hash join.
    # An actual empty file preserves an unattempted run without inventing a URL row.
    if path is None or not Path(path).exists():
        return json_input(work,'attempted',(),**fields)
    return dict(name='attempted',kind='json_lines',files=[dict(key='attempted',path=str(path))],
                schema=dict(fields=[field(name,kind) for name,kind in fields.items()],metadata={}))


def _reviewed_history(work,engine,inputs,binding,seed_sql):
    """Resolve reviewed keys and their candidate history without making a partial release cache.

    The first job keys all state addresses using the pinned definition. Later jobs only expand
    related keys through the existing address/campaign rules. Python reads convergence counts,
    never matches URLs or state rows. Refuse a deep chain instead of silently truncating history.
    """
    work=Path(work)/'reviewed-history';initial=work/'initial';initial.mkdir(parents=True,exist_ok=True)
    steps=[dict(name='history_seeds',sql=f'SELECT url FROM ({seed_sql})')]
    steps.extend(_key_steps(binding,[('states','state','requested_url'),
        ('history_seeds','seed','url'),('cutoffs','cutoff','url')]))
    values=run_job(initial,engine,inputs=inputs,steps=steps,outputs=[
        parquet_output(initial,'url_keys','SELECT input_id,url,url_key FROM url_keys ORDER BY input_id',['input_id']),
        parquet_output(initial,'reviewed_keys',"SELECT DISTINCT url_key FROM url_keys WHERE input_id LIKE 'cutoff:%' ORDER BY url_key",['url_key'])],
        queries=_key_queries())
    _check_keys(values)
    history=initial/'url_keys.parquet';keys=initial/'reviewed_keys.parquet'
    shared=[item for item in inputs if item['name'] in {'url_rules','url_variants','campaign_candidates'}]
    for number in range(8):
        current=work/f'candidates-{number}';current.mkdir()
        candidates=_address_repairs_sql('SELECT url,url_key FROM related_sources')
        if any(item['name']=='campaign_candidates' for item in shared):
            candidates+=' UNION ALL '+_campaign_candidates_sql('SELECT url,url_key FROM related_sources')
        steps=[dict(name='related_sources',sql="""SELECT DISTINCT h.url,h.url_key FROM reviewed_keys r
            JOIN history_url_keys h ON h.url_key=r.url_key
            WHERE h.input_id LIKE 'state:%' OR h.input_id LIKE 'seed:%'""",materialize=True),
            dict(name='related_candidates',sql=f"SELECT DISTINCT arrow_cast(url,'Utf8') AS url FROM ({candidates})",materialize=True)]
        steps.extend(_key_steps(binding,[('related_candidates','candidate','url')]))
        steps.append(dict(name='next_keys',sql='SELECT url_key FROM reviewed_keys UNION SELECT url_key FROM url_keys',materialize=True))
        result=run_job(current,engine,inputs=[*shared,
            dict(name='history_url_keys',kind='parquet',path=str(history)),
            dict(name='reviewed_keys',kind='parquet',path=str(keys))],steps=steps,
            outputs=[parquet_output(current,'reviewed_keys','SELECT url_key FROM next_keys ORDER BY url_key',['url_key'])],
            queries=[*_key_queries(),dict(name='growth',sql="""SELECT count(*) AS added FROM reviewed_keys r
                RIGHT ANTI JOIN next_keys n ON n.url_key=r.url_key"""),
                dict(name='size',sql='SELECT count(*) AS keys FROM next_keys')])
        _check_keys(result)
        keys=current/'reviewed_keys.parquet'
        if result['growth'][0]['added']==0:
            return dict(url_keys=str(history),root_keys=str(initial/'reviewed_keys.parquet'),keys=str(keys),rounds=number+1,
                related_keys=result['size'][0]['keys'],unkeyable_states=values['unkeyable_states'][0]['states'])
    raise ValueError('Reviewed history needs more than eight candidate expansions; no partial queue was planned')


def _reviewed_state_step():
    # Build only the related keys; scan the full state metadata on the right. No row-group pushdown is claimed.
    return dict(name='keyed_states',sql="""SELECT s.*,h.url_key FROM history_keys r
        JOIN history_url_keys h ON r.url_key=h.url_key AND h.input_id LIKE 'state:%'
        JOIN states s ON h.url=s.requested_url""",materialize=True)


def _reviewed_inputs(history):
    return [dict(name='reviewed_keys',kind='parquet',path=history['root_keys']),
            dict(name='history_keys',kind='parquet',path=history['keys']),
            dict(name='history_url_keys',kind='parquet',path=history['url_keys'])]


def _reviewed_mode(reviewed_only,urls,cache):
    if type(reviewed_only) is not bool:
        raise ValueError('reviewed_only must be a boolean')
    if reviewed_only and (not urls or cache is not None):
        raise ValueError('Reviewed-only planning needs named URLs and cannot use a full-release state cache')


def cutoff_report(release,*,urls,attempted,engine,work,as_of,stop_reason,discovery_files=(),
                  _keyed_states_cache=None,campaign=None,reviewed_only=False):
    """Account for every reviewed URL, including deadline/budget/scope deferrals."""
    _require_capture_authority(release)
    urls=reviewed_cutoffs(urls)
    _reviewed_mode(reviewed_only,urls,_keyed_states_cache)
    if not urls:return []
    binding,_,profile=_url_binding(release,engine)
    work=Path(work);work.mkdir(parents=True,exist_ok=True)
    policy=CapturePolicy(release['scope'])
    reuse_keyed_states=_keyed_states_cache is not None and Path(_keyed_states_cache).is_file()
    state_path=Path(_keyed_states_cache if reuse_keyed_states else release['state']).resolve()
    state_columns=pq.read_schema(state_path).names
    inputs=[dict(name='keyed_states' if reuse_keyed_states else 'states',kind='parquet',path=str(state_path)),
        json_input(work,'cutoffs',(dict(url=url) for url in urls),url='Utf8'),
        dict(name='discovery',kind='json_lines',files=list(discovery_files),
            schema=dict(fields=[field(k,'Utf8') for k in ('href','base_href','context')],metadata={})),
        _attempted_input(work,attempted,url='Utf8',attempted='Boolean',complete='Boolean',
            outcome='Utf8',http_status='Int32',error_type='Utf8',receipt_key='Utf8')]
    inputs.extend(_profile_inputs(release,binding,work))
    key_sources=[('attempted','attempted','url'),('cutoffs','cutoff','url'),
        ('discovered_urls','discovery','url'),('reviewed_repairs','repair','candidate_url')]
    if not reuse_keyed_states and not reviewed_only:
        key_sources.insert(0,('states','state','requested_url'))
    if campaign is not None:
        inputs.extend([dict(name='campaign_targets',kind='parquet',path=str(campaign.table_path(campaign.target_table))),
                       dict(name='campaign_candidates',kind='parquet',path=str(campaign.table_path(campaign.candidate_table)))])
        key_sources.append(('campaign_targets','target','target_url'))
    repairs_sql=_address_repairs_sql("SELECT url,url AS url_key FROM cutoffs")
    steps=[dict(name='discovered_urls',sql=f"SELECT DISTINCT {DISCOVERY_URL_SQL} AS url FROM discovery"),
        dict(name='reviewed_repairs',sql=f"""SELECT DISTINCT url_key AS cutoff_url,
            arrow_cast(url,'Utf8') AS candidate_url FROM ({repairs_sql})""",materialize=True)]
    if reviewed_only:
        seed_sql=f'SELECT {DISCOVERY_URL_SQL} AS url FROM discovery'
        if campaign is not None:seed_sql+=' UNION ALL SELECT target_url AS url FROM campaign_targets'
        history=_reviewed_history(work,engine,inputs,binding,seed_sql)
        inputs.extend(_reviewed_inputs(history))
        steps.append(_reviewed_state_step())
    steps.extend(_key_steps(binding,key_sources))
    state_key, state_source = ('s.url_key', 'keyed_states s') if reuse_keyed_states or reviewed_only else (
        'k.url_key', "states s JOIN url_keys k ON k.input_id='state:' || s.requested_url AND k.url_key IS NOT NULL")
    state_fields=', '.join(f'cast(s.{name} AS VARCHAR) AS {name}' if name in state_columns and
        (profile['version']==2 or not name.startswith('capture_')) else f'cast(NULL AS VARCHAR) AS {name}'
        for name in ('last_outcome','capture_disposition','capture_reason'))
    last_status='s.last_status' if 'last_status' in state_columns else 'cast(NULL AS INT)'
    selected_states_sql=f"""SELECT s.requested_url,s.next_attempt_at,{state_fields},
        {last_status} AS last_status,{policy.sql('s.requested_url')} AS family,{state_key} AS url_key FROM {state_source}"""
    campaign_target_source="""SELECT t.target_url AS url,k.url_key FROM campaign_targets t JOIN url_keys k
            ON k.input_id='target:' || t.target_url""" if campaign is not None else 'SELECT url,url_key FROM reviewed_cutoffs WHERE false'
    alias_sql=_address_repairs_sql("""SELECT requested_url AS url,url_key FROM selected_states
        UNION SELECT url,url_key FROM keyed_campaign_targets
        UNION SELECT url,url_key FROM keyed_discovery""")
    if campaign is not None:
        alias_sql+=" UNION ALL "+_campaign_candidates_sql("SELECT url,url_key FROM keyed_campaign_targets")
    steps.extend([dict(name='reviewed_cutoffs',sql="""SELECT DISTINCT c.url,k.url_key FROM cutoffs c JOIN url_keys k
            ON k.input_id='cutoff:' || c.url"""),
        # A different-key repair may have its own state. Look it up by key,
        # then require the literal candidate so its other aliases cannot supply the state.
        dict(name='reviewed_state_keys',sql="""SELECT url AS cutoff_url,url_key,cast(NULL AS VARCHAR) AS candidate_url
            FROM reviewed_cutoffs
            UNION ALL SELECT r.cutoff_url,k.url_key,r.candidate_url FROM reviewed_repairs r
            JOIN reviewed_cutoffs c ON c.url=r.cutoff_url
            JOIN url_keys k ON k.input_id='repair:' || r.candidate_url WHERE k.url_key<>c.url_key"""),
        dict(name='selected_states',sql=f"""SELECT s.*,k.cutoff_url FROM reviewed_state_keys k
            JOIN ({selected_states_sql}) s ON k.url_key=s.url_key
            WHERE k.candidate_url IS NULL OR s.requested_url=k.candidate_url""",materialize=True),
        dict(name='keyed_campaign_targets',sql=campaign_target_source),
        dict(name='campaign_keys',sql="SELECT DISTINCT url_key FROM keyed_campaign_targets"),
        dict(name='keyed_discovery',sql="""SELECT d.url,k.url_key FROM discovered_urls d JOIN url_keys k
            ON k.input_id='discovery:' || d.url"""),
        dict(name='discovered_targets',sql="""SELECT c.url AS cutoff_url,
            coalesce(min(CASE WHEN c.url=d.url THEN d.url END),min(d.url)) AS url FROM keyed_discovery d
            JOIN reviewed_cutoffs c ON d.url_key=c.url_key GROUP BY c.url"""),
        # Same candidate addresses plan_queue requests on behalf of a key.
        dict(name='attempt_aliases',sql=f"""SELECT arrow_cast(url,'Utf8') AS url,
            arrow_cast(url_key,'Utf8') AS url_key FROM ({alias_sql})""",materialize=True),
        dict(name='in_scope_aliases',sql=f"""SELECT DISTINCT a.url_key FROM (
            SELECT url,url_key FROM attempt_aliases UNION ALL SELECT url,url_key FROM keyed_discovery
            UNION ALL SELECT url,url_key FROM keyed_campaign_targets
            UNION ALL SELECT requested_url AS url,url_key FROM selected_states) a
            WHERE {policy.sql('a.url')} IS NOT NULL"""),
        dict(name='selected_attempts',sql="""SELECT a.*,k.url_key FROM attempted a JOIN url_keys k
                ON k.input_id='attempted:' || a.url
            UNION SELECT a.*,x.url_key FROM attempted a JOIN attempt_aliases x ON x.url=a.url""")])
    known_target='(s.requested_url IS NOT NULL OR d.url IS NOT NULL OR c.url_key IS NOT NULL)'
    outside_scope=f"({known_target} AND sc.url_key IS NULL)"
    as_of_sql=f"to_timestamp({_literal(_utc(as_of))})"
    retained_result=f"""(s.capture_disposition IS NULL AND s.last_outcome IN ('stored','unchanged')
        AND s.next_attempt_at>{as_of_sql})"""
    repair_governs="""(s.family IS NOT NULL AND (original.family IS NULL OR original.capture_disposition='eligible'
        OR coalesce(original.last_outcome,'') NOT IN ('stored','unchanged')))"""
    values=run_job(work,engine,inputs=inputs,outputs=[],steps=steps,
        queries=[*_key_queries(),dict(name='cutoffs',sql=f"""SELECT requested_url,disposition,reason,
            next_attempt_at,complete,outcome,http_status,candidate_url,receipt_key,
            state_url,discovered_url,retained_outcome,retained_http_status FROM (SELECT k.url AS requested_url,
            CASE WHEN a.error_type='local_path_in_receipt' THEN 'refused'
                 WHEN a.attempted THEN 'attempted'
                 WHEN a.url IS NOT NULL OR s.capture_disposition='excluded' THEN 'refused'
                 WHEN s.capture_disposition='satisfied' THEN 'retained'
                 WHEN {outside_scope} THEN 'refused'
                 WHEN {retained_result} THEN 'retained'
                 ELSE 'deferred' END AS disposition,
            CASE WHEN a.url IS NOT NULL THEN a.error_type
                 WHEN NOT {known_target} THEN 'not_in_release'
                 WHEN s.capture_disposition IN ('satisfied','excluded') THEN coalesce(s.capture_reason,s.capture_disposition)
                 WHEN {outside_scope} THEN 'outside_capture_scope'
                 WHEN s.next_attempt_at>{as_of_sql} THEN 'not_due'
                 ELSE {_literal(stop_reason or 'not_attempted')} END AS reason,
            s.next_attempt_at,a.complete,a.outcome,a.http_status,
            CASE WHEN a.attempted THEN a.url END AS candidate_url,a.receipt_key,
            s.requested_url AS state_url,d.url AS discovered_url,
            s.last_outcome AS retained_outcome,s.last_status AS retained_http_status,
            row_number() OVER(PARTITION BY k.url ORDER BY a.attempted DESC NULLS LAST,
                CASE WHEN a.receipt_key IS NOT NULL THEN 0 ELSE 1 END,
                CASE WHEN k.url=a.url THEN 0 ELSE 1 END,a.url,
                CASE WHEN s.capture_disposition IN ('satisfied','excluded') THEN 0 ELSE 1 END,
                CASE WHEN repair.candidate_url IS NOT NULL AND {repair_governs} THEN 0 ELSE 1 END,
                CASE WHEN k.url=s.requested_url THEN 0 ELSE 1 END,
                s.next_attempt_at DESC NULLS LAST,s.requested_url) AS ordinal
            FROM reviewed_cutoffs k LEFT JOIN selected_states original
                ON k.url=original.cutoff_url AND k.url=original.requested_url
            LEFT JOIN selected_states s ON k.url=s.cutoff_url AND (k.url_key=s.url_key OR
                (original.requested_url IS NOT NULL AND {repair_governs}
                 AND (original.capture_disposition IS NULL OR original.capture_disposition='eligible')))
            LEFT JOIN reviewed_repairs repair ON k.url=repair.cutoff_url AND s.requested_url=repair.candidate_url
            LEFT JOIN discovered_targets d ON k.url=d.cutoff_url
            LEFT JOIN campaign_keys c ON k.url_key=c.url_key
            LEFT JOIN in_scope_aliases sc ON k.url_key=sc.url_key
            LEFT JOIN selected_attempts a ON k.url_key=a.url_key) WHERE ordinal=1 ORDER BY requested_url""")])
    _check_keys(values)
    if campaign is not None:
        campaign.require_custody()
    return values['cutoffs']


def plan_queue(release,*,engine,work,as_of,request_budget,seed_inventories=(),
               seed_files=(),discovery_files=(),attempted=None,cutoff_urls=(),_keyed_states_cache=None,campaign=None,
               reviewed_only=False,only_family=None):
    """Use shared URL keys; reviewed_only explicitly limits history and work to the named cutoffs."""
    _require_capture_authority(release)
    _positive(request_budget,'request budget');as_of=_utc(as_of)
    if only_family is not None and (not isinstance(only_family,str) or not only_family.strip()):
        raise ValueError('only_family must be a non-empty family name')
    cutoff_urls=reviewed_cutoffs(cutoff_urls)
    _reviewed_mode(reviewed_only,cutoff_urls,_keyed_states_cache)
    binding,definition_sha256,profile=_url_binding(release,engine)
    work=Path(work);work.mkdir(parents=True,exist_ok=True)
    required={'requested_url','attempts','next_attempt_at','last_outcome'}
    schema=pq.read_schema(release['state'])
    if not required.issubset(schema.names):
        raise ValueError('url_state has no scheduler schema')
    timestamp=schema.field('next_attempt_at').type
    if (not pa.types.is_int32(schema.field('attempts').type)
            or not pa.types.is_string(schema.field('requested_url').type)
            or not pa.types.is_timestamp(timestamp) or timestamp.unit!='us' or timestamp.tz!='UTC'):
        raise ValueError('url_state has incompatible scheduler column types')
    policy=CapturePolicy(release['scope'])
    recovery_eligibility=profile['version']==2
    if recovery_eligibility and not {'capture_disposition','capture_reason','capture_decision_id'}.issubset(schema.names):
        raise ValueError('Version 2 capture requires explicit eligibility fields')
    if campaign is not None:
        if profile['version'] != 2:
            raise ValueError('Campaign capture requires a recovery-bound version 2 profile')
        requirement_pins=[pin for pin in campaign.tables.values() if pin.sha256 == profile['recovery_policy']['requirements_sha256']]
        if not requirement_pins:
            raise ValueError('Campaign does not pin the profile recovery requirements')
        requirements_path=requirement_pins[0].path
        if not {'capture_disposition','capture_reason','capture_decision_id'}.issubset(schema.names):
            raise ValueError('Campaign capture requires explicit eligibility fields')
        target_path=campaign.table_path(campaign.target_table)
        candidate_path=campaign.table_path(campaign.candidate_table)
        for path,columns in ((target_path,{'target_url'}),(candidate_path,{'target_url','candidate_url'}),
                             (requirements_path,{'original_url','target_requirement','acceptance_policy'})):
            table_schema=pq.read_schema(path)
            if not columns.issubset(table_schema.names) or any(not pa.types.is_string(table_schema.field(c).type) for c in columns):
                raise ValueError('Invalid campaign table schema')
        campaign.require_custody()
    reuse_keyed_states=_keyed_states_cache is not None and Path(_keyed_states_cache).is_file()
    export_keyed_states=_keyed_states_cache is not None and not reuse_keyed_states
    inputs=[dict(name='keyed_states' if reuse_keyed_states else 'states',kind='parquet',
                 path=str(Path(_keyed_states_cache if reuse_keyed_states else release['state']).resolve()))]
    if campaign is not None:
        inputs.extend([dict(name='campaign_targets',kind='parquet',path=str(target_path)),
                       dict(name='campaign_candidates',kind='parquet',path=str(candidate_path)),
                       dict(name='campaign_requirements',kind='parquet',path=str(requirements_path))])
    files=list(seed_files)
    if seed_inventories:
        seeded=json_input(work,'weekly',inventories(seed_inventories),url='Utf8',source='Utf8',pointer='Utf8')
        files.extend(seeded['files'])
    inputs.append(dict(name='seeds',kind='json_lines',files=files,
        schema=dict(fields=[field(k,'Utf8') for k in ('url','source','pointer')],metadata={})))
    inputs.append(dict(name='discovery',kind='json_lines',files=list(discovery_files),
        schema=dict(fields=[field(k,'Utf8') for k in ('href','base_href','context','source','pointer')],metadata={})))
    inputs.append(_attempted_input(work,attempted,url='Utf8'))
    inputs.append(json_input(work,'cutoffs',(dict(url=url) for url in cutoff_urls),url='Utf8'))
    inputs.extend(_profile_inputs(release,binding,work))
    campaign_seeds = " UNION ALL SELECT target_url AS url,'campaign' AS source,'[]' AS pointer FROM campaign_targets" if campaign is not None else ''
    seed_sql=f"""SELECT url,source,pointer FROM seeds UNION ALL
        SELECT {DISCOVERY_URL_SQL} AS url,source,pointer FROM discovery"""+campaign_seeds
    steps=[dict(name='seed_rows',sql=seed_sql)]
    history=None
    if reviewed_only:
        history=_reviewed_history(work,engine,inputs,binding,seed_sql)
        inputs.extend(_reviewed_inputs(history))
    key_sources=[('seed_rows','seed','url'),('attempted','attempted','url'),('cutoffs','cutoff','url')]
    if not reuse_keyed_states and not reviewed_only:
        key_sources.insert(0,('states','state','requested_url'))
    steps.extend(_key_steps(binding,key_sources))
    if reviewed_only:
        steps.append(_reviewed_state_step())
    elif not reuse_keyed_states:
        steps.append(dict(name='keyed_states',sql="""SELECT s.*,k.url_key FROM states s JOIN url_keys k
            ON k.input_id='state:' || s.requested_url AND k.url_key IS NOT NULL""",materialize=True))
    disposition = 's.capture_disposition' if recovery_eligibility else 'cast(NULL AS VARCHAR)'
    outcome = "coalesce(cast(s.last_outcome AS VARCHAR),'')"
    campaign_filter = " AND (capture_disposition IS NULL OR capture_disposition='eligible')" if recovery_eligibility else ''
    if campaign is not None:
        campaign_filter += " AND EXISTS (SELECT 1 FROM campaign_allowed ca WHERE ca.url=scoped.requested_url)"
    explicit_candidates = (" UNION ALL SELECT url,url_key,'campaign' AS tier FROM ("
        + _campaign_candidates_sql('SELECT url,url_key FROM keyed_seeds') + ")") if campaign is not None else ''
    bad_spelling = _literal(_repair_spelling(binding['rules']))
    repair_states='keyed_states s'+(' JOIN reviewed_keys r ON r.url_key=s.url_key' if reviewed_only else '')
    steps.extend([
        dict(name='keyed_seeds',sql="""SELECT s.*,k.url_key FROM seed_rows s JOIN url_keys k
            ON k.input_id='seed:' || s.url"""+
            (' JOIN reviewed_keys r ON r.url_key=k.url_key' if reviewed_only else '')),
        # Seed keys and a reused keyed_states cache arrive as different string
        # types; a materialized union needs one declared type.
        dict(name='repair_sources',sql=f"""SELECT arrow_cast(url,'Utf8') AS url,arrow_cast(url_key,'Utf8') AS url_key FROM (
            SELECT url,url_key FROM keyed_seeds WHERE url_key IS NOT NULL
            UNION SELECT s.requested_url AS url,s.url_key FROM {repair_states} WHERE s.url_key IS NOT NULL)""",materialize=True),
        dict(name='keyed_cutoffs',sql="""SELECT DISTINCT k.url_key FROM cutoffs c JOIN url_keys k
            ON k.input_id='cutoff:' || c.url"""),
        dict(name='observations',sql="""SELECT url_key,min(url) AS url,array_agg(DISTINCT json_array(url,source,pointer)
            ORDER BY json_array(url,source,pointer)) AS observations FROM keyed_seeds GROUP BY url_key"""),
        # Fetch addresses per target key: observed seeds, repaired spellings of
        # seeds/states, and explicit campaign candidates (bound to the target key).
        dict(name='candidate_urls',sql=f"""SELECT DISTINCT url,url_key,tier FROM (
            SELECT url,url_key,'seed' AS tier FROM keyed_seeds WHERE url_key IS NOT NULL
            UNION ALL SELECT url,url_key,'repair' AS tier FROM ({_address_repairs_sql('SELECT url,url_key FROM repair_sources')}){explicit_candidates})
            WHERE url IS NOT NULL""",materialize=True),
        # An attempted candidate suppresses its own key and every target key it serves.
        dict(name='keyed_attempts',sql="""SELECT k.url_key FROM attempted a JOIN url_keys k
                ON k.input_id='attempted:' || a.url
            UNION SELECT c.url_key FROM attempted a JOIN candidate_urls c ON c.url=a.url"""),
        dict(name='state_urls',sql="SELECT DISTINCT requested_url AS url FROM keyed_states",materialize=True),
        # A key is done when any of its rows is satisfied/excluded; its candidates
        # are done unless they also serve another open key.
        dict(name='done_keys',sql=f"SELECT DISTINCT url_key FROM keyed_states s WHERE {disposition} IN ('satisfied','excluded')",materialize=True),
        dict(name='done_urls',sql="""SELECT c.url FROM candidate_urls c JOIN done_keys d ON c.url_key=d.url_key
            EXCEPT SELECT c.url FROM candidate_urls c LEFT ANTI JOIN done_keys d ON c.url_key=d.url_key"""),
        # The observed target address has failed or yielded only an unsatisfying body.
        dict(name='unusable_keys',sql=f"""SELECT DISTINCT url_key FROM keyed_states s
            WHERE (s.attempts>0 AND {outcome} NOT IN ('stored','unchanged'))
               OR ({outcome} IN ('stored','unchanged') AND {disposition}='eligible')"""),
        dict(name='seed_urls',sql=f"""SELECT url_key,url,tier,in_scope FROM (
            SELECT *,row_number() OVER(PARTITION BY url_key ORDER BY
                CASE WHEN in_scope THEN 0 ELSE 1 END,CASE WHEN bad THEN 1 ELSE 0 END,
                CASE WHEN tier='campaign' AND unusable AND NOT has_state THEN 0
                     WHEN tier='seed' THEN 1
                     WHEN tier='campaign' AND NOT has_state THEN 2
                     WHEN NOT has_state THEN 3
                     WHEN tier='campaign' THEN 4
                     ELSE 5 END,url) AS ordinal FROM (
                SELECT c.url_key,c.url,c.tier,{policy.sql('c.url')} IS NOT NULL AS in_scope,
                    regexp_like(c.url,{bad_spelling}) AS bad,u.url_key IS NOT NULL AS unusable,
                    su.url IS NOT NULL AS has_state
                FROM candidate_urls c LEFT JOIN unusable_keys u ON c.url_key=u.url_key
                LEFT JOIN state_urls su ON su.url=c.url)) WHERE ordinal=1""",materialize=True)]
        # Consult related history without scheduling it independently. The chosen address's
        # own row still governs its cooldown, retained result and completed attempts.
        + ([dict(name='planning_states',sql="""SELECT s.* FROM (
            SELECT s.requested_url FROM reviewed_keys r JOIN keyed_states s ON s.url_key=r.url_key
            UNION SELECT url AS requested_url FROM seed_urls) w
            JOIN keyed_states s ON s.requested_url=w.requested_url""",materialize=True)] if reviewed_only else [])
        + ([dict(name='campaign_allowed',sql="""SELECT target_url AS url FROM campaign_targets
            UNION SELECT c.candidate_url AS url FROM campaign_candidates c JOIN campaign_targets t ON c.target_url=t.target_url
            UNION SELECT o.url FROM seed_urls o JOIN keyed_seeds ks ON o.url_key=ks.url_key JOIN campaign_targets t ON ks.url=t.target_url""")] if campaign is not None else [])
        + [
        # 'keep' moves the row's schedule to a better address; 'reset' repairs a
        # stored-but-unsatisfying observed address that the candidate never had.
        dict(name='state_candidates',sql=f"""SELECT s.requested_url,s.attempts,cast(s.last_outcome AS VARCHAR) AS last_outcome,
            s.next_attempt_at,s.url_key,{disposition} AS capture_disposition,o.url AS candidate_url,
            own.url IS NOT NULL AS candidate_has_state,CASE
            WHEN o.url IS NULL OR o.url=s.requested_url OR NOT o.in_scope THEN cast(NULL AS VARCHAR)
            WHEN {outcome} IN ('stored','unchanged') AND {disposition}='eligible'
                 AND (regexp_like(s.requested_url,{bad_spelling}) OR o.tier='campaign') THEN 'reset'
            WHEN {policy.sql('s.requested_url')} IS NULL THEN 'keep'
            WHEN {outcome} NOT IN ('stored','unchanged') AND regexp_like(s.requested_url,{bad_spelling}) THEN 'keep'
            WHEN {outcome} NOT IN ('stored','unchanged') AND s.attempts>0 AND o.tier='campaign' THEN 'keep'
            END AS repair
            FROM {'planning_states' if reviewed_only else 'keyed_states'} s
            LEFT JOIN seed_urls o ON s.url_key=o.url_key LEFT JOIN state_urls own ON own.url=o.url"""),
        # A candidate with its own state row is governed by that row, never by a stale spelling.
        # The NULL branch names the published timestamp type: DataFusion 55 unions widen a
        # bare TIMESTAMP to nanoseconds (apache/datafusion#27023).
        dict(name='candidates',sql="""SELECT CASE WHEN repair IS NULL THEN requested_url ELSE candidate_url END AS requested_url,
                requested_url AS observed_url,attempts,
                CASE WHEN repair IS DISTINCT FROM 'reset' THEN last_outcome END AS last_outcome,
                CASE WHEN repair IS DISTINCT FROM 'reset' THEN next_attempt_at END AS next_attempt_at,
                url_key,capture_disposition
            FROM state_candidates WHERE repair IS NULL OR NOT candidate_has_state
            UNION ALL SELECT o.url AS requested_url,o.url AS observed_url,0 AS attempts,cast(NULL AS VARCHAR) AS last_outcome,
                arrow_cast(NULL,'Timestamp(Microsecond, Some("UTC"))') AS next_attempt_at,o.url_key,cast(NULL AS VARCHAR) AS capture_disposition
            FROM seed_urls o LEFT ANTI JOIN keyed_states s ON o.url_key=s.url_key
            LEFT ANTI JOIN state_urls own ON own.url=o.url"""),
        # Owner-reviewed cutoffs (-1) run before everything, so a reviewed target is
        # attempted within one run's budget; the other classes keep their numbers.
        dict(name='scoped',sql=f"""SELECT c.*,{policy.sql('requested_url')} AS family,
            CASE WHEN k.url_key IS NOT NULL THEN -1 WHEN attempts=0 THEN 0 WHEN last_outcome='size_limit'
            THEN 1 WHEN last_outcome IN ('stored','unchanged') AND next_attempt_at IS NULL THEN 3 ELSE 2 END AS priority
            FROM candidates c LEFT JOIN keyed_cutoffs k ON c.url_key=k.url_key
            LEFT ANTI JOIN keyed_attempts a ON c.url_key=a.url_key
            LEFT ANTI JOIN done_keys dk ON c.url_key=dk.url_key
            LEFT ANTI JOIN done_urls du ON c.requested_url=du.url"""),
        dict(name='eligible',sql=f"SELECT * FROM scoped WHERE family IS NOT NULL AND nullif(trim(requested_url),'') IS NOT NULL AND (next_attempt_at IS NULL OR next_attempt_at<=to_timestamp({_literal(as_of)})){campaign_filter}" + (f" AND family={_literal(only_family)}" if only_family is not None else '')),
        dict(name='due_keys',sql="""SELECT * FROM (SELECT *,row_number() OVER(PARTITION BY url_key
            ORDER BY priority,next_attempt_at NULLS FIRST,requested_url) AS ordinal FROM eligible) WHERE ordinal=1"""),
        # A repaired address can serve more than one key; request it once.
        dict(name='due',sql="""SELECT requested_url,observed_url,family,priority,next_attempt_at,url_key FROM (
            SELECT *,row_number() OVER(PARTITION BY requested_url ORDER BY priority,next_attempt_at NULLS FIRST,url_key) AS url_ordinal
            FROM due_keys) WHERE url_ordinal=1""",materialize=True),
        dict(name='top_due',sql=f"""SELECT requested_url,observed_url,family,priority,next_attempt_at,url_key FROM due
            ORDER BY priority,next_attempt_at NULLS FIRST,requested_url LIMIT {request_budget}""")])
    outputs=[parquet_output(work,'queue',
        f"""SELECT d.requested_url,d.family,d.priority,d.next_attempt_at,
            coalesce(o.observations,make_array(json_array(d.observed_url,{_literal('release:'+release['release_id'])},'[]'))) AS observations
            FROM top_due d LEFT JOIN observations o ON d.url_key=o.url_key
            ORDER BY d.priority,d.next_attempt_at NULLS FIRST,d.requested_url""",
        ['priority','next_attempt_at','requested_url'])]
    if export_keyed_states:
        outputs.append(parquet_output(work,'keyed_states',
            f"""SELECT requested_url,attempts,cast(last_outcome AS VARCHAR) AS last_outcome,
               {'last_status' if 'last_status' in schema.names else 'cast(NULL AS INT) AS last_status'},
               next_attempt_at,url_key{',capture_disposition,capture_reason,capture_decision_id' if recovery_eligibility else ''}
               FROM keyed_states ORDER BY url_key,requested_url""",
            ['url_key','requested_url']))
    states_table='keyed_states' if reuse_keyed_states or reviewed_only else 'states'
    eligibility_invalid=" OR capture_disposition IS NULL OR capture_disposition NOT IN ('eligible','satisfied','excluded')" if recovery_eligibility else ''
    campaign_queries=[]
    if campaign is not None:
        campaign_queries=[dict(name='bad_campaign_targets',sql="SELECT count(*) AS violations FROM campaign_targets WHERE target_url IS NULL OR target_url=''"),
            dict(name='duplicate_campaign_targets',sql="SELECT count(*) AS violations FROM (SELECT target_url FROM campaign_targets GROUP BY target_url HAVING count(*)>1)"),
            dict(name='bad_campaign_candidates',sql="SELECT count(*) AS violations FROM campaign_candidates c LEFT ANTI JOIN campaign_targets t ON c.target_url=t.target_url"),
            dict(name='null_campaign_candidates',sql="SELECT count(*) AS violations FROM campaign_candidates WHERE target_url IS NULL OR candidate_url IS NULL OR candidate_url=''"),
            # Every target needs its requirement (as campaign.plan's state check enforces).
            dict(name='bad_campaign_requirements',sql=f"SELECT count(*) AS violations FROM campaign_targets t LEFT JOIN campaign_requirements r ON r.original_url=t.target_url WHERE r.original_url IS NULL OR r.target_requirement IS NULL OR r.acceptance_policy IS NULL OR r.target_requirement<>{_literal(campaign.requirement)} OR r.acceptance_policy<>{_literal(profile['recovery_policy']['acceptance_policy'])}"),
            dict(name='bad_campaign_state',sql=f"SELECT count(*) AS violations FROM {states_table} WHERE capture_disposition IS NULL OR capture_disposition NOT IN ('eligible','satisfied','excluded')")]
    values=run_job(work,engine,inputs=inputs,steps=steps,outputs=outputs,queries=[
        *campaign_queries,
        *_key_queries(),dict(name='counts',sql="SELECT count(*) AS due,count(*) FILTER(WHERE priority=0) AS queue,count(*) FILTER(WHERE priority IN (-1,1)) AS cutoffs FROM due"),
        dict(name='bad_states',sql=f"SELECT count(*) AS violations FROM {states_table} WHERE requested_url IS NULL OR attempts IS NULL OR attempts<0 OR octet_length(requested_url)>16384{eligibility_invalid}"),
        dict(name='large_observations',sql='SELECT count(*) AS violations FROM observations WHERE array_length(observations)>256'),
        dict(name='duplicates',sql=f'SELECT count(*) AS violations FROM (SELECT requested_url FROM {states_table} GROUP BY requested_url HAVING count(*)>1)')])
    _check_keys(values)
    if campaign is not None:
        campaign.require_custody()
        if any(values[q['name']][0]['violations'] for q in campaign_queries):
            raise ValueError('Invalid campaign membership or eligibility')
    if any(values[name][0]['violations'] for name in ('bad_states','duplicates','large_observations')):
        raise ValueError('Invalid or duplicate url_state rows')
    result=dict(queue=str(work/'queue.parquet'),counts=dict(values['counts'][0],unkeyable_states=values['unkeyable_states'][0]['states']),release_id=release['release_id'],
                as_of=as_of,seed_files=files,url_key_definition_sha256=definition_sha256)
    if history is not None:
        result['counts']['unkeyable_states']=history['unkeyable_states']
        result['history_scope']=dict(mode='reviewed_only',urls=list(cutoff_urls),
            related_keys=history['related_keys'],candidate_rounds=history['rounds'],
            source_state_rows=release['identities']['url_state.parquet']['rows'])
    return result


def _provider_terminal(transport,status,error):
    return transport!='direct' and (status in {401,402,403,429} or error in {
        'provider_quota','provider_credits','provider_http_error','invalid_provider_response'})


class _Counted:
    def __init__(self,adapter,stats,admission,kind,cost,entity_limit,wire,spool_guard,provider_state):
        self.adapter,self.stats,self.admission,self.kind,self.cost=adapter,stats,admission,kind,cost
        self.entity_limit=entity_limit;self.wire=wire;self.spool_guard=spool_guard;self.provider_state=provider_state
    def hop(self,url,destination,*,limit,headers,prior_validators=None):
        import inspect
        from congress_api.acquisition.capture_journal import UnknownRemoteOutcome
        lock,disabled=self.provider_state
        # Account-state observation and admission form one atomic boundary.
        # Network calls already admitted can finish outside this short lock.
        with lock:
            if disabled:
                error=AdmissionDenied('Network admission is deferred after a terminal or uncertain response')
                error.resource='unknown' if '*' in disabled else 'provider'
                raise error
            self.spool_guard()
            allowance=min(limit,self.entity_limit) if self.kind=='direct' else limit
            wire_attempt=self.wire.reserve(self.kind,allowance)
            self.last_wire_attempt=wire_attempt
            try:attempt=self.admission.reserve(self.kind,self.cost)
            except AdmissionDenied:
                self.wire.settle(wire_attempt,0)
                raise
            self.last_attempt=attempt
        self.stats['requests']+=1
        params = inspect.signature(self.adapter.hop).parameters
        accepts_validators = 'prior_validators' in params
        try:
            if accepts_validators and prior_validators is not None:
                result=self.adapter.hop(url,destination,limit=allowance,headers=headers,prior_validators=prior_validators)
            else:
                result=self.adapter.hop(url,destination,limit=allowance,headers=headers)
        except Exception:
            with lock:disabled.add('*')
            raise
        from congress_api.transport.raw_adapters import network_outcome_unknown
        if network_outcome_unknown(result):
            with lock:disabled.add('*')
            raise UnknownRemoteOutcome('Uncertain network response retains its reservation')
        if _provider_terminal(self.kind,result.provider_status,result.error):
            with lock:disabled.add(self.kind)
        # Keep a conservative upper cost until authoritative billing replaces it.
        self.admission.settle(attempt,self.cost)
        delivered=result.wire_bytes if result.wire_bytes is not None else result.size if result.size is not None else destination.stat().st_size
        self.wire.settle(wire_attempt,delivered)
        self.stats['fetched_bytes']+=delivered
        return replace(result,wire_bytes=delivered)


def _allowance(byte_budget,spool_budget,archive_limits,hops):
    # Source+prepared copy+compression overhead, plus all expanded members and
    # a member's preparation. Each redirect can consume its full allowance.
    # Admit the full entity range; BodyStore separately checks actual encoded
    # stored bytes against single-PUT capacity. Compression headroom belongs
    # in the spool reservation, not an arbitrary half-size entity ceiling.
    overhead=2*archive_limits.max_total_bytes+2*archive_limits.max_member_bytes+6*archive_limits.max_directory_bytes+(16<<20)
    limit=min(byte_budget//hops,max(0,(spool_budget-overhead)//3),5*1024**3)
    return limit,3*limit+overhead


def read_discovery_payload(payload):
    """Shared worker entry; bound and verify the owned file before parsing."""
    from congress_api.parsers.archive_readings import read_page
    payload=json.loads(payload.decode('utf-8'))
    path=Path(payload['path'])
    if path.stat().st_size!=payload['bytes'] or payload['bytes']>PAGE_BYTES:
        raise ValueError('Discovery input exceeds or differs from its declared bytes')
    with path.open('rb') as source:body=source.read(PAGE_BYTES+1)
    if len(body)!=payload['bytes'] or hashlib.sha256(body).hexdigest()!=payload['sha256']:
        raise ValueError('Discovery input changed after raw storage')
    return read_page(body,payload['parser'])


def _run_capture(release,*,engine,work,as_of,request_budget,byte_budget,spool_budget,
                store,identity,direct,provider=None,resolve=resolve_host,pace=None,
                archive_limits=None,seed_inventories=(),cutoff_urls=(),
                discover=None,max_discovery_jobs=8,headers=None,worker_factory=None,workers=1,campaign=None,only_family=None,
                admission=None,provider_cost=None,firecrawl=None,firecrawl_cost=None,max_entity_bytes=16<<20,
                qualify=None,qualification_cache=None,qualifications=None,qualification_store=None,
                receipt_batch_size=None,durable_fsync=None):
    """Bounded raw writer. No state/index or table writes occur here."""
    _require_capture_authority(release)
    if only_family is not None and (not isinstance(only_family,str) or not only_family.strip()):
        raise ValueError('only_family must be a non-empty family name')
    for name,value in [('request budget',request_budget),('byte budget',byte_budget),('spool budget',spool_budget),('discovery jobs',max_discovery_jobs),('workers',workers)]:
        _positive(value,name)
    if type(max_entity_bytes) is not int or not 0<max_entity_bytes<=16<<20:
        raise ValueError('Capture entity capacity is qualified only through 16MiB')
    _,url_key_digest,_=_url_binding(release,engine)
    release=dict(release,url_key_definition_sha256=url_key_digest)
    if discover is None and worker_factory is None:
        try:
            from congress_api.retention.parser_worker import ParserWorker
        except ModuleNotFoundError as error:
            if error.name!='congress_api.retention.parser_worker':raise
            raise ValueError('Shared bounded discovery worker is unavailable') from None
        worker_factory=ParserWorker
    as_of=_utc(as_of);cutoff_urls=reviewed_cutoffs(cutoff_urls)
    headers=headers or default_request_headers
    work=Path(work);work.mkdir(parents=True,exist_ok=True)
    from congress_api.acquisition.admission import Admission
    for adapter,cost in ((provider,provider_cost),(firecrawl,firecrawl_cost)):
        if adapter is not None and (type(cost) is not int or cost <= 0 or admission is None):
            raise ValueError('Paid transport requires a positive per-call cost bound and shared admission')
    admission=admission or Admission(work/'admission.sqlite',request_budget,0)
    wire=Admission(work/'wire-admission.sqlite',2**63-1,byte_budget)
    dns_cache,dns_lock={},threading.Lock()
    def cached_resolve(host):
        with dns_lock:
            if host in dns_cache:return dns_cache[host]
        addrs=resolve(host)
        with dns_lock:
            dns_cache[host]=addrs
        return addrs
    policy=CapturePolicy(release['scope'],resolve=cached_resolve);policy.require_capture()
    archive_limits=archive_limits or ZipLimits(max_archive_bytes=min(16<<20,max(1,spool_budget//16)),
        max_member_bytes=min(16<<20,max(1,spool_budget//16)),max_total_bytes=min(32<<20,max(1,spool_budget//8)),
        max_directory_bytes=min(256<<10,max(1,spool_budget//256)));hops=7*(1+int(provider is not None)+int(firecrawl is not None))
    stats=dict(release_id=release['release_id'],as_of=as_of,run_id=new_run_id(),requests=0,
        fetched_bytes=0,captures=0,receipts=[],refusals=[],discovery_errors=[],discovery_refused=0,cutoffs=[],cutoff_attempts=[],
        validator_unchanged=0,qualifications=dict(checked=0,qualified=0,failed=0,failed_urls=[]),
        qualification_metrics=dict(elapsed_seconds=0.0,cache_hits=0,retried=0,provenance_key=None),
        budgets=dict(requests=request_budget,bytes=byte_budget,spool=spool_budget,max_entity_bytes=max_entity_bytes),spool_reserved_bound=0,
        url_key_definition_sha256=url_key_digest,writer=identity,reviewed_cutoff_urls=list(cutoff_urls),stop_reason=None)
    from congress_shared.custody import verify_local_file
    from congress_api.retention.qualification_facts import (
        StaleQualification, build_qualification_fact, expects_pdf_response, import_qualifications,
        load_qualification_facts, load_store_qualifications, merge_fact, refresh_url_entry,
        repair_qualifications_ledger, retry_retained_qualifications, scan_local_store_validators,
        verify_qualification_fact,
    )
    qual_cache_dir = Path(qualification_cache).resolve() if qualification_cache is not None else (work / 'qualification-cache')
    qualifications_ledger = work / 'qualifications.jsonl'
    repair_qualifications_ledger(qualifications_ledger)
    if qualify is None:
        def qualify_fn(verified_body, cache_dir):
            from corpus_recovery.qualification import qualify as run_qualify
            return run_qualify(verified_body, cache_dir)
    else:
        qualify_fn = qualify
    validator_lock = threading.Lock()
    by_sha256 = {}
    by_url = {}
    covered_receipt_keys = set()
    retryable_candidates = {}
    def _merge_url_entries(entries):
        for u, info in entries.items():
            prev = by_url.get(u)
            if prev is None or (str(info.get('retrieved_at') or ''), str(info.get('receipt_key') or '')) >= (
                    str(prev.get('retrieved_at') or ''), str(prev.get('receipt_key') or '')):
                by_url[u] = info
    def _merge_loaded(loaded):
        for sha, info in loaded['by_sha256'].items():
            prev = by_sha256.get(sha)
            if prev is None or (prev.get('retryable') and not info.get('retryable')):
                by_sha256[sha] = info
        _merge_url_entries(loaded['by_url'])
        covered_receipt_keys.update(loaded.get('receipt_keys', ()))
        for rf in loaded.get('retryable_facts', ()):
            retryable_candidates[(rf['body_sha256'], rf.get('url') or rf.get('requested_url'), rf.get('receipt_key'))] = rf
    if qualification_store is not None:
        _merge_loaded(load_store_qualifications(qualification_store, work=work / 'qualification-inventory'))
    # The ledger is a convenience index; each operation's committed.json is the atomic record
    # and is folded in below, so a torn ledger tail loses nothing.
    for source in (qualifications, qual_cache_dir if qual_cache_dir.exists() else None,
                   qualifications_ledger if qualifications_ledger.exists() else None):
        if source is None:
            continue
        _merge_loaded(load_qualification_facts(source))
    def _append_ledger_fact(fact):
        from congress_api.retention.provenance import ephemeral_fsync_enabled
        repair_qualifications_ledger(qualifications_ledger)
        with qualifications_ledger.open('a', encoding='utf-8') as q_out:
            q_out.write(json.dumps(fact, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n')
            q_out.flush()
            if ephemeral_fsync_enabled(durable_fsync):
                os.fsync(q_out.fileno())
    def _has_cached_sha(sha_hex):
        if not qual_cache_dir.is_dir():
            return False
        for item in qual_cache_dir.glob('*.json'):
            try:
                data = json.loads(item.read_text(encoding='utf-8'))
            except Exception:
                continue
            if isinstance(data, dict) and data.get('body_sha256') == sha_hex and not data.get('retryable', False):
                return True
        return False
    def _run_qualify(verified_body):
        had_cached = _has_cached_sha(verified_body.sha256)
        before = set(qual_cache_dir.glob('*.json')) if qual_cache_dir.is_dir() else set()
        t0 = time.monotonic()
        rec = qualify_fn(verified_body, qual_cache_dir)
        elapsed = time.monotonic() - t0
        after = set(qual_cache_dir.glob('*.json')) if qual_cache_dir.is_dir() else set()
        hit = had_cached and after == before and not rec.get('retryable', False)
        with validator_lock:
            stats['qualification_metrics']['elapsed_seconds'] = round(
                stats['qualification_metrics']['elapsed_seconds'] + elapsed, 6
            )
            if hit:
                stats['qualification_metrics']['cache_hits'] += 1
        return rec
    pending_retries = [
        rf for rf in retryable_candidates.values()
        if by_sha256.get(rf['body_sha256'], {}).get('retryable')
    ]
    if qualify_fn is not False and pending_retries:
        retried_facts = retry_retained_qualifications(
            store, pending_retries,
            qualify_fn=lambda vb, _cd: _run_qualify(vb),
            cache_dir=qual_cache_dir,
            work=work / 'qualification-retries',
        )
        for fact in retried_facts:
            merge_fact(by_sha256, by_url, fact)
            if not fact.get('retryable') and isinstance(fact.get('receipt_key'), str):
                covered_receipt_keys.add(fact['receipt_key'])
            stats['qualification_metrics']['retried'] += 1
            _append_ledger_fact(fact)
    local_store_root = getattr(store.adapter, 'root', None)
    if local_store_root is not None and by_sha256:
        _merge_url_entries(scan_local_store_validators(local_store_root, by_sha256=by_sha256))
    def lookup_validators(target_url):
        with validator_lock:
            entry = by_url.get(target_url)
            return dict(entry) if entry is not None else None
    from congress_api.acquisition.capture_journal import DurableCapture,durable_json
    def _write_durable(path,value):
        if durable_fsync is None:
            durable_json(path,value)
        else:
            durable_json(path,value,durable_fsync=durable_fsync)
    binding=dict(release_id=release['release_id'],as_of=as_of,identity=identity,
                 budgets=stats['budgets'],campaign_id=getattr(campaign,'campaign_id',None),campaign_sha256=getattr(campaign,'descriptor_sha256',None),
                 only_family=only_family,provider_cost=provider_cost,firecrawl_cost=firecrawl_cost,
                 admission_path=str(Path(admission.path).resolve()),spend_cap=admission.spend_cap,
                 store_destination=str(getattr(store.adapter,'root',getattr(store.adapter,'bucket','unknown'))),
                 archive_limits=vars(archive_limits),workers=workers,max_entity_bytes=max_entity_bytes)
    journal=DurableCapture(work/'attempts',binding,durable_fsync=durable_fsync)
    def operation_for(url):
        return hashlib.sha256(json.dumps([binding,url],sort_keys=True,separators=(',',':')).encode()).hexdigest()
    protected_spool_bytes=sum(path.stat().st_size for path in (work/'attempts').glob('*/quarantine/*.body'))
    stats['protected_scratch_bytes']=protected_spool_bytes
    # A killed receipt writer can leave disposable expansion scratch. Remove
    # only directories carrying our owner marker and a durable source record.
    import shutil
    for abandoned in work.glob('raw-receipt-*'):
        marker=abandoned/'capture-owner.json'
        if abandoned.is_symlink() or not marker.is_file():continue
        owner=json.loads(marker.read_text())
        operation=owner.get('operation_id','')
        if owner.get('kind')!='receipt-scratch-v1' or not re.fullmatch('[a-f0-9]{64}',operation):continue
        if not ((work/'attempts'/operation/'downloaded.json').exists() or (work/'attempts'/operation/'committed.json').exists()):
            continue
        shutil.rmtree(abandoned)
    context=work/'run.json'
    if context.exists():run=json.loads(context.read_text())
    else:
        run=dict(run_id=stats['run_id'],write_date=datetime.now(timezone.utc).date().isoformat())
        _write_durable(context,run)
    stats['run_id']=run['run_id']
    summary_path=work/'summary.json'
    acknowledged={};completed_ops=set();completed_keys=set();restored_ops=set();restored_keys=set();discovery_paths={}
    if summary_path.exists():
        previous=json.loads(summary_path.read_text())
        pending_acknowledgements=previous.get('receipts_pending_completion',[])
        if pending_acknowledgements and (previous['run_id']!=run['run_id'] or
                previous['release_id']!=release['release_id'] or previous['as_of']!=as_of):
            raise ValueError('Pending receipt acknowledgements belong to another capture run')
        for attempt in pending_acknowledgements:
            operation=operation_for(attempt['url'])
            frozen=work/'frozen-receipts'/operation/'receipt.json'
            if frozen.exists() and json.loads(frozen.read_text())['key']!=attempt['receipt_key']:
                raise ValueError('Pending receipt acknowledgement differs from its frozen key')
            acknowledged[operation]=attempt
    writer=ReceiptWriter(store,identity=identity,run_id=run['run_id'],write_date=run['write_date'],
                         archive_limits=archive_limits,batch_size=receipt_batch_size,durable_fsync=durable_fsync)
    # A fresh invocation has disposable plans; attempts and frozen receipts stay
    # under the original durable owner. Reconstruct continuation before planning.
    invocation=0
    while (work/('plan-0' if invocation==0 else f'invocation-{invocation}')).exists():invocation+=1
    plan_work=work if invocation==0 else work/f'invocation-{invocation}'
    plan_work.mkdir(parents=True,exist_ok=True)
    attempted=plan_work/'attempted.jsonl.gz';discovered=[];discovered_ops=set();generation=0
    def add_discovery(name,links,*,ops=()):
        entry=json_input(plan_work,name,links,href='Utf8',base_href='Utf8',context='Utf8',source='Utf8',pointer='Utf8')
        discovered.extend(entry['files'])
        discovered_ops.update(ops)
    stats['fetched_bytes']=sum((row.get('transfer',{}).get('wire_bytes') or row.get('transfer',{}).get('size',0))
        for p in (work/'attempts').glob('*/*.json') for row in [json.loads(p.read_text())])
    restored_links=[];disabled_providers=set();restored_qualifications=[]
    for committed in sorted((work/'attempts').glob('*/committed.json')):
        op_id=committed.parent.name
        journal.cleanup(op_id)
        completed=json.loads(committed.read_text())
        line=completed['line'];url=line['requested_url']
        completed_ops.add(op_id)
        completed_keys.add(completed['key'])
        restored_ops.add(op_id)
        restored_keys.add(completed['key'])
        if _provider_terminal(line['transport'],line['provider_status'],line.get('error_type')):disabled_providers.add(line['transport'])
        stats['captures']+=1;stats['receipts'].append(completed['key'])
        if line.get('error_type')=='validator_unchanged':
            stats['validator_unchanged']+=1
        if isinstance(completed.get('qualification'), dict):
            try:
                q_restored = verify_qualification_fact(completed['qualification'])
            except StaleQualification:
                q_restored = None
            if q_restored is not None:
                merge_fact(by_sha256, by_url, q_restored)
                restored_qualifications.append(q_restored)
                stats['qualifications']['checked'] += 1
                if q_restored['url_qualified']:
                    stats['qualifications']['qualified'] += 1
                else:
                    stats['qualifications']['failed'] += 1
                    if url not in stats['qualifications']['failed_urls']:
                        stats['qualifications']['failed_urls'].append(url)
        _record_attempt(attempted,url,attempted=True,complete=completed['result']['final']['complete'],
            outcome=line['outcome'],http_status=line['http_status'],error_type=completed['result']['final']['error'],
            receipt_key=completed['key'])
        restored_links.extend(completed['links'])
    if receipt_batch_size is not None:
        writer.advance_batch_sequence(completed_keys | {item['receipt_key'] for item in acknowledged.values()})
    if restored_links:
        add_discovery('restored-discovery',restored_links,ops=restored_ops)
    parser_workers={};worker_stack=ExitStack();parser_lock=threading.Lock()
    worker_version=hashlib.sha256(json.dumps(['capture-discovery',identity['commit'],
        identity['lockfile_digest']],separators=(',',':')).encode()).hexdigest()
    keyed_states_cache=plan_work/'plan-0/keyed_states.parquet'
    plan=plan_queue(release,engine=engine,work=plan_work/'plan-0',as_of=as_of,
        request_budget=request_budget,seed_inventories=seed_inventories,cutoff_urls=cutoff_urls,
        _keyed_states_cache=keyed_states_cache,campaign=campaign,only_family=only_family,attempted=attempted if attempted.exists() else None,discovery_files=discovered)
    stats['initial_counts']=plan['counts'];seed_files=plan['seed_files']
    acknowledgement_lock=threading.Lock()
    pending_commits={}
    def pending_rows(selected_plan):
        retained=[];urls=set()
        with acknowledgement_lock:
            buffered_ops={op_id for items in pending_commits.values() for op_id,_,_,_ in items}
        for request_file in sorted((work/'attempts').glob('*/request.json')):
            op_dir=request_file.parent
            if (op_dir/'committed.json').exists() or op_dir.name in buffered_ops:
                continue
            retained_request=json.loads(request_file.read_text());url=retained_request['url']
            row=retained_request.get('row') or dict(requested_url=url,priority=0,
                observations=[json.dumps([url,'resume:'+release['release_id'],'[]'])])
            retained.append(row);urls.add(url)
        return iter(chain(retained,(row for row in _records(selected_plan['queue']) if row['requested_url'] not in urls)))
    pending=pending_rows(plan)
    pace=pace or HostPacer(PACING)
    for record in (work/'attempts').glob('*/*.json'):
        saved=json.loads(record.read_text())
        if saved.get('phase')=='started':disabled_providers.add('*')
        elif saved.get('phase')=='downloaded' and isinstance(saved.get('transfer'),dict):
            transfer=saved['transfer'];transport=record.name.split('-',1)[0]
            if _provider_terminal(transport,transfer.get('provider_status'),transfer.get('error')):
                disabled_providers.add(transport)
    provider_state=(threading.Lock(),disabled_providers)

    def _finalize_flushed_commits():
        if receipt_batch_size is None:
            return
        flushed=writer.flushed_keys
        ready=[]
        with acknowledgement_lock:
            for batch_key in [k for k in pending_commits if k in flushed]:
                ready.extend(pending_commits.pop(batch_key))
        for op_id,comp_path,comp_payload,op_links in ready:
            _write_durable(comp_path,comp_payload)
            with acknowledgement_lock:
                completed_ops.add(op_id)
                completed_keys.add(comp_payload['key'])
                if op_links:
                    discovery_paths[op_id]=comp_path
            journal.cleanup(op_id)

    def _capture_one(row,url,family,limit,allow_discovery):
        local_stats=dict(requests=0,fetched_bytes=0)
        observations=[dict(url=value[0],source=value[1],pointer=json.loads(value[2]))
                      for value in map(json.loads,row['observations'])]
        links=[];disc_errors=[];disc_refused=0
        operation_id=operation_for(url)
        spool=journal.directory(operation_id)
        request_path=spool/'request.json'
        if request_path.exists():limit=json.loads(request_path.read_text())['limit']
        else:_write_durable(request_path,dict(url=url,limit=limit,row={name:row[name] for name in ('requested_url','priority','observations')}))
        def spool_guard():
            remaining=max(0,spool_budget-protected_spool_bytes)
            _,overhead=_allowance(0,0,archive_limits,hops)
            share=(overhead+(remaining-overhead)//workers) if remaining>=overhead else remaining//workers
            allowed,_=_allowance(2**63-1,share,archive_limits,hops)
            if limit>allowed:
                error=AdmissionDenied('Protected scratch leaves insufficient room for a network attempt')
                error.resource='scratch'
                raise error
        def factory(directory):
            return Fetcher(scope=policy,direct=_Counted(direct,local_stats,admission,'direct',0,max_entity_bytes,wire,spool_guard,provider_state),
                provider=_Counted(provider,local_stats,admission,'zyte',provider_cost,max_entity_bytes,wire,spool_guard,provider_state) if provider is not None else None,
                firecrawl=_Counted(firecrawl,local_stats,admission,'firecrawl',firecrawl_cost,max_entity_bytes,wire,spool_guard,provider_state) if firecrawl is not None else None,
                pace=pace,directory=directory,spool_limit=limit,headers=headers,validators=lookup_validators)
        # The stable spool survives body PUT, qualification, and receipt failures.
        result=journal.fetch(operation_id,url,factory)
        # Completed acquisition bypasses request/byte admission, while receipt
        # preparation and expansion still require their scratch reservation.
        spool_guard()
        try:
            key,line=writer.write(result,family=family,observations=observations,
                                  operation_id=operation_id,freeze_dir=work/'frozen-receipts')
        except LocalPathRefused:
            # This item fails with a recorded reason; the run continues (invariant 3).
            return operation_id,row,url,result,None,None,local_stats,[],[],0,None
        # Acknowledgement precedes discovery and the local completion marker.
        # Keep its reporting facts even when either later step raises.
        attempt_record=dict(url=url,attempted=True,complete=result.final.complete,outcome=line['outcome'],
            http_status=line['http_status'],error_type=result.final.error,receipt_key=key)
        with acknowledgement_lock:
            acknowledged[operation_id]=attempt_record
        body=result.final.body
        parser=line['captures'][0]['sniffed_format'] if (body is not None and line['captures']) else None
        qualification_fact=None
        if qualify_fn is not False:
            if line['outcome']=='unchanged' and body is None:
                # A body-less recheck keeps the earlier verdict and validators of the resource
                # that answered; changed metadata on a 304 is not a replacement (review 7).
                target=result.final.url if isinstance(result.final.url,str) and result.final.url else url
                with validator_lock:
                    prior_v=by_url.get(target)
                    if prior_v is not None:
                        by_url[target]=refresh_url_entry(prior_v,retrieved_at=line['retrieved_at'],
                            receipt_key=key,http_status=line['http_status'])
            elif (body is not None and body.path is not None
                    and line['outcome'] in ('stored','unchanged')
                    and (parser=='pdf'
                         or expects_pdf_response(url,line.get('response_headers'))
                         or expects_pdf_response(result.final.url,line.get('response_headers')))):
                # qualify() keys its own cache on body, implementation and configuration.
                verified_body=verify_local_file(body.path,expected_sha256=body.sha256,expected_size=body.size)
                q_record=_run_qualify(verified_body)
                qualification_fact=build_qualification_fact(
                    q_record,
                    requested_url=url,
                    url=result.final.url,
                    receipt_key=key,
                    retrieved_at=line['retrieved_at'],
                    http_status=line['http_status'],
                    headers=line.get('response_headers'),
                )
                with validator_lock:
                    merge_fact(by_sha256,by_url,qualification_fact)
                    _append_ledger_fact(qualification_fact)
        # The writer's outcome owns "this is a document": no discovery on a 202 or empty page.
        if (allow_discovery and body is not None and line['outcome'] in ('stored','unchanged')
                and parser in {'html','xml','json'}
                and (qualification_fact is None or qualification_fact['url_qualified'])):
            if body.size>PAGE_BYTES:
                disc_errors.append(dict(url=url,reason='discovery_size_limit'))
            else:
                if discover is not None:
                    facts=discover(body.path.read_bytes(),parser)
                else:
                    with parser_lock:
                        if parser not in parser_workers:
                            parser_workers[parser]=worker_stack.enter_context(worker_factory(parser,worker_version,
                                'congress_api.acquisition.capture_scheduler:read_discovery_payload',
                                timeout_seconds=30,memory_bytes=512<<20,max_input_bytes=PAGE_BYTES+16384))
                        outcome=parser_workers[parser].parse(body.sha256,json.dumps(dict(path=str(body.path),bytes=body.size,
                            sha256=body.sha256,parser=parser),ensure_ascii=False,separators=(',',':')).encode('utf-8'))
                    if outcome['status'] in {'unreadable','size_limit'}:
                        facts=dict(status='error',error_type=outcome.get('reason',outcome['status']))
                    elif outcome['status']=='completed':facts=outcome['value']
                    else:raise ValueError('Invalid bounded discovery worker result')
                if facts['status']!='completed':
                    disc_errors.append(dict(url=url,reason=facts['error_type']))
                else:
                    for index,link in enumerate(facts['links']):
                        if (not _safe_reference(link['href']) or facts['base_href'] is not None
                                and not _safe_reference(facts['base_href'])):
                            disc_refused+=1
                            continue
                        links.append(dict(href=link['href'],base_href=facts['base_href'],context=result.final.url,
                            source=key,pointer=json.dumps([index])))
        from congress_api.acquisition.capture_journal import encode_result
        completion_path=spool/'committed.json'
        committed_payload=dict(key=key,line=line,result=encode_result(result),links=links)
        if qualification_fact is not None:
            committed_payload['qualification']=qualification_fact
        if receipt_batch_size is None:
            _write_durable(completion_path,committed_payload)
            with acknowledgement_lock:
                completed_ops.add(operation_id)
                completed_keys.add(key)
                if links:
                    discovery_paths[operation_id]=completion_path
            journal.cleanup(operation_id)
        else:
            with acknowledgement_lock:
                pending_commits.setdefault(key,[]).append((operation_id,completion_path,committed_payload,links))
            _finalize_flushed_commits()
        return operation_id,row,url,result,key,line,local_stats,links,disc_errors,disc_refused,qualification_fact

    recorded_ops=set(completed_ops)

    def _commit(outcome_tuple):
        operation_id,row,url,result,key,line,local_stats,links,disc_errors,disc_refused,qualification_fact=outcome_tuple
        stats['requests']+=local_stats['requests']
        stats['fetched_bytes']+=local_stats['fetched_bytes']
        if line is None:
            stats['refusals'].append(dict(url=url,reason='local_path_in_receipt'))
            _record_attempt(attempted,url,attempted=True,complete=result.final.complete,
                http_status=result.final.http_status,error_type='local_path_in_receipt')
            return []
        _record_attempt(attempted,**acknowledged[operation_id])
        recorded_ops.add(operation_id)
        stats['receipts'].append(key);stats['captures']+=1
        if line.get('error_type')=='validator_unchanged':
            stats['validator_unchanged']+=1
        if qualification_fact is not None:
            stats['qualifications']['checked']+=1
            if qualification_fact.get('url_qualified',qualification_fact['qualified']):
                stats['qualifications']['qualified']+=1
            else:
                stats['qualifications']['failed']+=1
                if url not in stats['qualifications']['failed_urls']:
                    stats['qualifications']['failed_urls'].append(url)
        if row['priority'] in (-1,1):
            stats['cutoff_attempts'].append(dict(url=url,outcome=line['outcome'],complete=result.final.complete,
                reason=result.final.error))
        stats['discovery_errors'].extend(disc_errors)
        stats['discovery_refused']+=disc_refused
        if _provider_terminal(line['transport'],line['provider_status'],line.get('error_type')):
            stats['stop_reason']='provider_unavailable'
            stats['provider_failure']=dict(transport=line['transport'],status=line['provider_status'],error=line.get('error_type'))
        return links

    pool=None
    body_exception=None
    try:
        pool=worker_stack.enter_context(ThreadPoolExecutor(max_workers=workers)) if workers>1 else None
        inflight=set();wire_reservations={};exhausted=False;held_row=None
        while True:
            while len(inflight)<workers and not exhausted and stats['stop_reason'] is None:
                row=held_row if held_row is not None else next(pending,None)
                held_row=None
                if row is None:
                    exhausted=True
                    if not inflight:stats['stop_reason']='request_budget' if admission.totals()['requests']>=request_budget else 'queue_empty'
                    break
                operation_id=operation_for(row['requested_url'])
                previous_root=work/'attempts'/operation_id
                continuing=(previous_root/'request.json').exists()
                if admission.totals()['requests']>=request_budget and not continuing:
                    held_row=row
                    if not inflight:stats['stop_reason']='request_budget'
                    break
                active=len(inflight)+1
                _,min_overhead=_allowance(0,0,archive_limits,hops)
                protected=protected_spool_bytes
                available_spool=max(0,spool_budget-protected)
                worker_spool=(min_overhead+(available_spool-min_overhead)//workers) if available_spool>=min_overhead else available_spool//workers
                available=byte_budget-stats['fetched_bytes']-sum(wire_reservations.values())
                limit,reserved=_allowance(max(0,available)//max(1,workers-len(inflight)),worker_spool,archive_limits,hops)
                if continuing:limit=json.loads((previous_root/'request.json').read_text())['limit']
                if limit<=0:
                    held_row=row
                    if not inflight:stats['stop_reason']='byte_or_spool_budget'
                    break
                url=row['requested_url']
                if campaign is not None:
                    campaign.require_custody()
                if not isinstance(url,str) or not url.strip():
                    stats['refusals'].append(dict(url=url,reason='missing_url'))
                    _record_attempt(attempted,url if isinstance(url,str) else '',attempted=False,error_type='missing_url')
                    continue
                try:validate_record(url)
                except ValueError:
                    stats['refusals'].append(dict(reason='unsafe_recorded_url'))
                    continue
                family=policy.family(url)
                if family is None:
                    stats['refusals'].append(dict(url=url,reason='outside_capture_scope'))
                    _record_attempt(attempted,url,attempted=False,error_type='outside_capture_scope')
                    continue
                scratch_limit,_=_allowance(2**63-1,worker_spool,archive_limits,hops)
                if limit<=scratch_limit:
                    stats['spool_reserved_bound']=max(stats['spool_reserved_bound'],protected+min_overhead+active*3*limit)
                if pool is None:
                    outcome_tuple=_capture_one(row,url,family,limit,generation<max_discovery_jobs)
                    links=_commit(outcome_tuple)
                    if links and generation<max_discovery_jobs:
                        generation+=1
                        add_discovery(f'discovered-{generation}',links,ops=(outcome_tuple[0],))
                        plan=plan_queue(release,engine=engine,work=plan_work/f'plan-{generation}',as_of=as_of,
                            request_budget=request_budget,seed_files=seed_files,
                            discovery_files=discovered,attempted=attempted,cutoff_urls=cutoff_urls,
                            _keyed_states_cache=keyed_states_cache,campaign=campaign,only_family=only_family)
                        pending=pending_rows(plan);exhausted=False
                else:
                    future=pool.submit(_capture_one,row,url,family,limit,generation<max_discovery_jobs)
                    inflight.add(future);wire_reservations[future]=hops*limit
            if stats['stop_reason'] is not None:
                break
            if not inflight:
                if exhausted:
                    stats['stop_reason']='request_budget' if admission.totals()['requests']>=request_budget else 'queue_empty'
                    break
                continue
            done,inflight=wait(inflight,return_when=FIRST_COMPLETED)
            batch_links=[];batch_link_ops=[]
            for fut in done:
                wire_reservations.pop(fut,None)
                outcome_tuple=fut.result()
                item_links=_commit(outcome_tuple)
                if item_links:
                    batch_links.extend(item_links);batch_link_ops.append(outcome_tuple[0])
            if batch_links and generation<max_discovery_jobs:
                if inflight:
                    rest,_=wait(inflight)
                    inflight=set()
                    for fut in rest:
                        wire_reservations.pop(fut,None)
                        outcome_tuple=fut.result()
                        item_links=_commit(outcome_tuple)
                        if item_links:
                            batch_links.extend(item_links);batch_link_ops.append(outcome_tuple[0])
                generation+=1
                add_discovery(f'discovered-{generation}',batch_links,ops=batch_link_ops)
                plan=plan_queue(release,engine=engine,work=plan_work/f'plan-{generation}',as_of=as_of,
                    request_budget=request_budget,seed_files=seed_files,
                    discovery_files=discovered,attempted=attempted,cutoff_urls=cutoff_urls,
                    _keyed_states_cache=keyed_states_cache,campaign=campaign,only_family=only_family)
                pending=pending_rows(plan);exhausted=False
        return stats
    except AdmissionDenied as error:
        stats['stop_reason']={'scratch':'byte_or_spool_budget','provider':'provider_unavailable','unknown':'unknown_remote_outcome'}.get(getattr(error,'resource',None),'request_or_spend_budget')
        return stats
    except Exception as error:
        body_exception=error
        stats.update(stop_reason='error',error_type=type(error).__name__)
        raise
    finally:
        # Drain writers before flushing batched receipts, reading durable completions or closing parsers.
        if pool is not None:pool.shutdown(wait=True)
        flush_error=None
        if receipt_batch_size is not None:
            try:
                writer.flush()
            except Exception as error:
                flush_error=error
                stats['flush_error']=type(error).__name__
                if stats['stop_reason']!='error':
                    stats.update(stop_reason='error',error_type=type(error).__name__)
            _finalize_flushed_commits()
        stats['discovery_jobs']=generation
        # Include worker acknowledgements even if the dispatcher never received
        # their results. Committed records from previous invocations are already in stats.
        if receipt_batch_size is not None:
            flushed=writer.flushed_keys | restored_keys
            confirmed_acks={op:item for op,item in acknowledged.items() if item['receipt_key'] in flushed}
        else:
            confirmed_acks=acknowledged
        recorded_keys=set(stats['receipts'])
        stats['receipts']=sorted(recorded_keys | {item['receipt_key'] for item in confirmed_acks.values()})
        if receipt_batch_size is not None:
            flushed=writer.flushed_keys | restored_keys
            stats['receipts']=[key for key in stats['receipts'] if key in flushed]
            stats['captures']=len(restored_ops | confirmed_acks.keys())
        else:
            stats['captures']=len(completed_ops | confirmed_acks.keys())
        stats['receipts_pending_completion']=[
            confirmed_acks[op]
            for op in sorted(confirmed_acks.keys()-completed_ops,key=lambda op:(confirmed_acks[op]['receipt_key'],op))
        ]
        try:
            if qualification_store is not None:
                qual_sources = [
                    *([qualifications_ledger] if qualifications_ledger.is_file() and qualifications_ledger.stat().st_size > 0 else []),
                    *restored_qualifications,
                ]
                if qual_sources:
                    imported_q = import_qualifications(qualification_store, qual_sources, decided_at=as_of)
                    if imported_q is not None:
                        stats['qualification_metrics']['provenance_key'] = imported_q['key']
            if cutoff_urls and (unreported:=[op for op in discovery_paths if op in confirmed_acks and op not in discovered_ops]):
                # A worker can finish discovery while another fails, before the
                # dispatcher has copied those links into a plan input.
                links=(link for op in sorted(unreported)
                    for link in json.loads(discovery_paths[op].read_text())['links'])
                terminal_discovery=json_input(plan_work,'unreported-discovery',links,
                    href='Utf8',base_href='Utf8',context='Utf8',source='Utf8',pointer='Utf8')
                discovered.extend(terminal_discovery['files'])
            worker_stack.close()
            if cutoff_urls:
                for op in sorted(confirmed_acks.keys()-recorded_ops):
                    _record_attempt(attempted,**confirmed_acks[op])
            stats['fetched_bytes']=sum((row.get('transfer',{}).get('wire_bytes') or row.get('transfer',{}).get('size',0))
                for p in (work/'attempts').glob('*/*.json') for row in [json.loads(p.read_text())])
            stats['wire_admission']=wire.totals()
            stats['admission']=admission.totals()
            stats['requests']=stats['admission']['requests']
            stats['resources']=dict(peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1 if os.uname().sysname=='Darwin' else 1024),
                retained_scratch_bytes=sum(p.stat().st_size for p in work.rglob('*') if p.is_file()),
                scope='capture process high water; native/parser child limits are separate')
            # D discovery replans plus initial planning and this report give D+2
            # linear input passes (ten at the default D=8), not one per capture.
            stats['cutoffs']=cutoff_report(release,urls=cutoff_urls,attempted=attempted,engine=engine,
                work=plan_work/'cutoff-report',as_of=as_of,stop_reason=stats['stop_reason'],
                discovery_files=discovered,_keyed_states_cache=keyed_states_cache,campaign=campaign)
        except Exception as error:
            stats['summary_error']=type(error).__name__
            if stats['stop_reason']!='error':
                stats.update(stop_reason='error',error_type=type(error).__name__)
                raise
        finally:
            _write_durable(summary_path,stats)
        if flush_error is not None:
            if body_exception is None:
                raise flush_error
            body_exception.add_note(f'Batched receipt flush also failed: {type(flush_error).__name__}: {flush_error}')


def run_capture(release,**options):
    """Resume one pinned campaign, with one active local writer per work root."""
    _require_capture_authority(release)
    import fcntl
    work=Path(options['work']);work.mkdir(parents=True,exist_ok=True)
    with (work/'capture.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Capture work is already active') from None
        return _run_capture(release,**options)

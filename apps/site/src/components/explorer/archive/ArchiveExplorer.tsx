import {HearingReader} from './HearingMaterials.tsx';
import {useEffect,useMemo,useRef,useState} from 'react';
import {readSavedCopy} from '../reader/archive-display.ts';
import {createArchiveClient} from '../reader/archive-client.ts';
import {canonicalWitnessPilotKey, createWitnessPilotReader, type PilotProfile} from './witness-pilot.ts';
import {openSavedBlob} from './saved-tab.ts';
import {
  ArchiveDetail,
  ArchiveRows,
  CommitteeDetail,
  HearingDetail,
  MemberDetail,
  OrganizationDetail,
  PersonDetail,
  SubjectDetail,
  WitnessDetail,
  keyHex,
} from './ArchiveDetail.tsx';
import {
  ARCHIVE_TABS,
  ArchiveEntityRows,
  normalizeArchiveTab,
  visibleArchiveTabs,
  type ArchiveTab,
} from './ArchiveEntityBrowse.tsx';
import {AccountabilityView, ChangeFilter, type AccountabilityKind} from './AccountabilityView.tsx';
import {
  GuidedRecipesBar,
  PassageResults,
  TopOrganizationsResults,
  normalizeSearchMode,
  type SearchMode,
} from './PassageSearchResults.tsx';
import {passageReleaseMismatch,searchSpicyPassages} from './spicy-search.ts';
import {ArchiveFormatFilter,formatLabel} from './ArchiveFormats.tsx';
import {
  buildCommitteeGroups,
  indexCommittees,
  committeeLabel,
  congressLabel,
  congressOptionLabel,
  documentKindLabel,
  expandCommitteeKeys,
  formatMeasure,
} from './archive-metadata.ts';
import {RequestMessage,useRequest,integer} from '../view/request-state.tsx';
import {canonicalKind,mergeKindFacets} from '../reader/kind-synonyms.ts';
import {formatRankedName} from '../reader/archive-entities.ts';

import {ExplorerLink} from './ExplorerLink.tsx';
import {
  classifyErrorStatus,
  classifyReferrer,
  extractHttpStatus,
  extractUrlHost,
  newSearchId,
  nowMs,
  scrubArchiveQuery,
  trackClientError,
  trackSearch,
  trackViewOpen,
} from '../telemetry.ts';

// Older notice labels disambiguate equal titles with a shortened link key.
// Readers can identify each edition by its order and capture date instead.
function editionLabel({label,key}:{label:string;key:string},index:number) {
  if (!label || label===key) return 'Edition '+(index+1);
  const short=key.slice(0,8);
  if (label.endsWith(', '+short+')')) return label.slice(0,-(short.length+3))+')';
  if (label.endsWith(' ('+short+')')) return label.slice(0,-(short.length+3));
  return label;
}

export function RemovedDocumentNotice({removed,onNavigate}:{removed:any;onNavigate?:(key:string)=>void}){
  if(!removed)return null;
  const items:Array<{key:string;label:string}>=removed.versionItems??[];
  return <section className="archive-removed-notice" aria-label="Retired archive link">
    <h2>This archive link has been retired</h2>
    <p>The archive has no designated replacement for this link.</p>
    {items.length > 0 ? <><h3>Other editions at this address</h3>
      <ol>{items.map((item,i)=><li key={item.key}><ExplorerLink tab="documents" field="key" value={item.key} onOpen={onNavigate}>
        {editionLabel(item,i)}
      </ExplorerLink></li>)}</ol></> : <p>No other public edition was found at this address.</p>}
    {(removed.lastFilename||removed.lastRelease) && <details><summary>Link history</summary>
      {removed.lastFilename && <p>Former filename · {removed.lastFilename}</p>}
      {removed.lastRelease && <p>Last archive release · <code>{removed.lastRelease}</code></p>}
    </details>}
  </section>;
}

const pageSize=30;
const missingResults={status:'error',message:''} as const;
export type Navigation={
  tab:ArchiveTab;
  text:string;
  mode:SearchMode;
  churn:AccountabilityKind;
  congress:string;
  chamber:string;
  committee:string;
  kind:string;
  hearing:string;
  subject:string;
  subjectKind:string;
  witness:string;
  person:string;
  org:string;
  member:string;
  format:string;
  sort:string;
  offset:number;
  key:string;
  mark:string;
  mt:string;
  mu:string;
};
const emptyNavigation:Navigation={
  tab:'documents',
  text:'',
  mode:'metadata',
  churn:'all',
  congress:'',
  chamber:'',
  committee:'',
  kind:'',
  hearing:'',
  subject:'',
  subjectKind:'',
  witness:'',
  person:'',
  org:'',
  member:'',
  format:'',
  sort:'',
  offset:0,
  key:'',
  mark:'',
  mt:'',
  mu:'',
};
export const readArchiveNavigation=(search:string=location.search):Navigation=>{
  const q=new URLSearchParams(search);
  return {
    tab:normalizeArchiveTab(q.get('tab')),
    text:q.get('q')||'',
    mode:normalizeSearchMode(q.get('mode')),
    churn:(q.get('churn') as AccountabilityKind)||'all',
    congress:q.get('congress')||'',
    chamber:q.get('chamber')||'',
    committee:q.get('committee')||q.get('committee_key')||'',
    kind:q.get('kind')||'',
    hearing:q.get('hearing')||q.get('meeting')||q.get('event_id')||'',
    subject:q.get('subject')||q.get('bill')||q.get('nomination')||q.get('measure')||'',
    subjectKind:q.get('subject_kind')||'',
    witness:q.get('witness')||q.get('witness_key')||'',
    person:q.get('person')||q.get('person_key')||'',
    org:q.get('org')||q.get('org_id')||q.get('organization')||'',
    member:q.get('member')||q.get('bioguide_id')||'',
    format:q.get('format')||'',
    sort:q.get('sort')||'',
    offset:Math.max(0,Number(q.get('offset'))||0),
    key:q.get('key')||'',
    mark:q.get('mark')||'',
    mt:q.get('mt')||'',
    mu:q.get('mu')||'',
  };
};

export function buildArchiveViewFilters(nav: Navigation): string {
  const parts: string[] = [`tab=${nav.tab}`];
  if (nav.tab === 'documents') parts.push(`mode=${nav.mode}`);
  if (nav.tab === 'accountability' && nav.churn && nav.churn !== 'all') parts.push(`churn=${nav.churn}`);
  if (nav.congress) parts.push(`congress=${nav.congress}`);
  if (nav.chamber) parts.push(`chamber=${nav.chamber}`);
  if (nav.committee) parts.push(`committee=${nav.committee}`);
  if (nav.kind) parts.push(`kind=${nav.kind}`);
  if (nav.format) parts.push(`format=${nav.format}`);
  if (nav.subjectKind) parts.push(`subject_kind=${nav.subjectKind}`);
  return parts.join('&');
}

export function describeArchiveView(nav: Navigation): {
  route_template: string;
  item_id: string;
  filters: string;
} {
  const filters = buildArchiveViewFilters(nav);
  if (nav.key) return { route_template: '/archive/document', item_id: nav.key, filters };
  if (nav.tab === 'hearings' && nav.hearing) return { route_template: '/archive/hearing', item_id: nav.hearing, filters };
  if (nav.tab === 'committees' && nav.committee) return { route_template: '/archive/committee', item_id: nav.committee, filters };
  if (nav.tab === 'witnesses' && (nav.person || nav.witness)) {
    return { route_template: '/archive/witness', item_id: nav.person || nav.witness, filters };
  }
  if (nav.tab === 'organizations' && nav.org) return { route_template: '/archive/organization', item_id: nav.org, filters };
  if (nav.tab === 'members' && nav.member) return { route_template: '/archive/member', item_id: nav.member, filters };
  if (nav.tab === 'subjects' && nav.subject) return { route_template: '/archive/subject', item_id: nav.subject, filters };
  return { route_template: `/archive/${nav.tab}`, item_id: '', filters };
}

export default function ArchiveExplorer({pointerUrl,rawBase,pilotUrl,pilotKeys}:{pointerUrl:string;rawBase:string;pilotUrl?:string;pilotKeys?:string[]}){
  const [historyEpoch,setHistoryEpoch]=useState(0);
  const [client,setClient]=useState<ReturnType<typeof createArchiveClient>>();
  const [nav,setNav]=useState<Navigation>(emptyNavigation);
  const lastViewKeyRef=useRef('');
  useEffect(()=>{
    setNav(readArchiveNavigation());const connection=createArchiveClient(new URL(pointerUrl,location.href).href,new URL(rawBase,location.href).href,()=>location.reload(),
      pilotUrl?new URL(pilotUrl,location.href).href:undefined, pilotKeys?.includes('*'));setClient(connection);
    const pop=()=>{setNav(readArchiveNavigation());setHistoryEpoch(value=>value+1);};window.addEventListener('popstate',pop);
    const dispose=()=>connection.dispose();const hide=(event:PageTransitionEvent)=>{if(!event.persisted)dispose();};window.addEventListener('pagehide',hide);
    return ()=>{window.removeEventListener('popstate',pop);window.removeEventListener('pagehide',hide);dispose();};
  },[pointerUrl,rawBase,pilotUrl,pilotKeys]);
  useEffect(()=>{
    if(!client)return;
    const view=describeArchiveView(nav);
    const viewKey=`${view.route_template}|${view.item_id}|${nav.tab}|${nav.mode}`;
    if(viewKey===lastViewKeyRef.current)return;
    const isInitial=lastViewKeyRef.current==='';
    lastViewKeyRef.current=viewKey;
    trackViewOpen({
      surface:'archive',
      route_template:view.route_template,
      item_id:view.item_id,
      filters:view.filters,
      referrer_kind:isInitial?classifyReferrer():'internal',
    });
  },[client,nav]);
  function navigate(change:Partial<Navigation>,replace=false){
    setNav(previous=>{
      const next={...previous,...change};
      const url=new URL(location.href);
      url.search='';
      for(const [name,value] of Object.entries({
        tab:next.tab==='documents'?'':next.tab,
        q:next.text,
        mode:next.mode==='metadata'?'':next.mode,
        churn:next.churn==='all'?'':next.churn,
        congress:next.congress,
        chamber:next.chamber,
        committee:next.committee,
        kind:next.kind,
        hearing:next.hearing,
        subject:next.subject,
        subject_kind:next.subjectKind,
        witness:next.witness,
        person:next.person,
        org:next.org,
        member:next.member,
        format:next.format,
        sort:next.sort,
        offset:next.offset,
        key:next.key,
        mark:next.mark,
        mt:next.mt,
        mu:next.mu,
      }))if(value)url.searchParams.set(name,String(value));
      history[replace?'replaceState':'pushState']({},'',url);
      return next;
    });
  }
  const lookup=client?.profiles;
  if (!client) return <p role="status">Loading the document archive…</p>;
  const props = {client,nav,navigate,rawBase:new URL(rawBase,location.href).href};
  if (lookup && nav.tab==='witnesses' && nav.person && !nav.witness && (pilotKeys?.includes('*') || pilotKeys?.includes(canonicalWitnessPilotKey(nav.person)))) {
    return <WitnessPilotRoute key={historyEpoch} {...props} lookup={lookup}/>;
  }
  return <Workspace key={historyEpoch} {...props}/>;

}

type WorkspaceProps = {
  client:ReturnType<typeof createArchiveClient>;
  nav:Navigation;
  navigate:(change:Partial<Navigation>,replace?:boolean)=>void;
  rawBase:string;
};
function WitnessPilotRoute({lookup,...props}:WorkspaceProps & {lookup:ReturnType<typeof createWitnessPilotReader>}) {
  // The shared workspace replaces an alias in the URL as soon as it renders.
  // Keep that same request and its redirect notice during the replacement.
  const redirect=useRef<{from:string;to:string}|null>(null);
  const requested=redirect.current?.to===props.nav.person ? redirect.current.from : props.nav.person;
  const [state,retry]=useRequest(async signal=>{
    const profile=await lookup(requested,props.client.releaseId,signal,props.client.pinRelease);
    signal.throwIfAborted();
    redirect.current=profile?.person?.redirected_from ? {from:requested,to:profile.person.person_key} : null;
    return profile;
  },[lookup,props.client,requested],true,{surface:'archive',routeTemplate:'/archive/witness',actionName:'witness_pilot'});
  if (state.status!=='ready') return <RequestMessage state={state} retry={retry} noun="this witness profile"/>;
  return <Workspace {...props} pilot={state.value ?? undefined}/>;
}

export function Workspace({client,nav,navigate,rawBase,pilot}:WorkspaceProps & {pilot?:PilotProfile}){
  const workspaceRef=useRef<HTMLDivElement>(null);
  const tabsRef=useRef<HTMLElement>(null);
  const [filtersOpen,setFiltersOpen]=useState(false);
  const [selection,setSelection]=useState<number|null>(null),[savedError,setSavedError]=useState('');
  const [info,retryInfo]=useRequest(signal=>pilot
    ? Promise.resolve({releaseId:pilot.releaseId,count:pilot.entityCounts.list,committees:pilot.committees,entityCounts:pilot.entityCounts})
    : client.request('info',{view:'workspace'},signal),[client,pilot],true,{surface:'archive',routeTemplate:'/archive',actionName:'archive_info'});
  const allFacets:any[]=info.status==='ready'?info.value.facets??[]:[];
  const committeeRows=info.status==='ready'?info.value.committees:undefined;
  const committeesCatalog=useMemo(()=>indexCommittees(committeeRows),[committeeRows]);
  const kindSets:string[][]=info.status==='ready'?info.value.kindSynonyms??[]:[];
  const selectedKind=canonicalKind(nav.kind,kindSets);
  const entityCounts:Record<string,number>|undefined=info.status==='ready'?info.value.entityCounts:undefined;
  const committeeFacets=allFacets.filter(item=>item.facet==='committee_keys');
  const effectiveSort=nav.sort||'document_date';
  const activeTab=nav.tab;
  const isDocTab=activeTab==='documents';
  const isDetail=selection!==null||Boolean(nav.key);
  const isAccountabilityTab=activeTab==='accountability';
  const activeTabMeta=ARCHIVE_TABS.find(item=>item.key===nav.tab)??ARCHIVE_TABS[0];
  const visibleTabs=visibleArchiveTabs(entityCounts);
  useEffect(()=>{
    const strip=tabsRef.current;
    const selected=strip?.querySelector<HTMLElement>('[aria-current="page"]');
    if(!strip||!selected)return;
    const reveal=()=>{
      if(strip.scrollWidth<=strip.clientWidth)return;
      const left=strip.getBoundingClientRect().left+strip.clientLeft;
      const right=left+strip.clientWidth;
      const button=selected.getBoundingClientRect();
      if(button.left<left)strip.scrollLeft+=button.left-left;
      else if(button.right>right)strip.scrollLeft+=button.right-right;
    };
    reveal();
    if(typeof ResizeObserver==='undefined')return;
    // The available tabs and loaded fonts can change the width of the strip.
    const observer=new ResizeObserver(reveal);
    observer.observe(strip);
    for(const button of strip.querySelectorAll('button'))observer.observe(button);
    return ()=>observer.disconnect();
  },[activeTab,entityCounts]);
  const hasOrganizations=typeof entityCounts?.organizations==='number';

  const docSearchRef=useRef<{sig:string;id:string}>({sig:'',id:''});
  const accountabilitySearchRef=useRef<{sig:string;id:string}>({sig:'',id:''});
  const entitySearchRef=useRef<{sig:string;id:string}>({sig:'',id:''});

  const [rows,retryRows]=useRequest(async signal=>{
    if(!isDocTab||nav.mode!=='metadata')return null;
    const committeeKeys=nav.committee?expandCommitteeKeys(nav.committee,committeeFacets,committeesCatalog):[];
    const filterArgs={
      congress:nav.congress?[Number(nav.congress)]:[],
      committee_keys:committeeKeys,
      document_kind:nav.kind?[nav.kind]:[],
      meeting_keys:nav.hearing?[nav.hearing]:[],
      subject:nav.subject||undefined,
      witness:nav.witness||undefined,
      person:nav.person||undefined,
      org:nav.org||undefined,
      member:nav.member||undefined,
      format:nav.format?[nav.format]:[],
      sort:effectiveSort,
      offset:nav.offset,
      limit:pageSize,
    };
    const trimmed=nav.text.trim();
    const hasFilter=Boolean(
      nav.congress||nav.committee||nav.kind||nav.hearing||nav.subject||nav.witness||nav.person||nav.org||nav.member||nav.format,
    );
    const isUrlLookup=/^https?:\/\//i.test(trimmed);
    const isSearch=isUrlLookup||Boolean(trimmed)||hasFilter;
    const querySig=JSON.stringify([
      nav.text,nav.congress,nav.committee,nav.kind,nav.hearing,nav.subject,nav.witness,nav.person,nav.org,nav.member,nav.format,effectiveSort,
    ]);
    if(!isSearch)docSearchRef.current={sig:'',id:''};
    const shouldEmit=isSearch&&docSearchRef.current.sig!==querySig;
    const searchId=isSearch
      ?(shouldEmit?newSearchId():docSearchRef.current.id||newSearchId())
      :undefined;
    const started=nowMs();
    if(isUrlLookup){
      const result=await client.request('lookup',{url:trimmed,query:filterArgs},signal);
      if(!signal.aborted&&shouldEmit){
        if(searchId)docSearchRef.current={sig:querySig,id:searchId};
        const host=extractUrlHost(trimmed);
        const total=Number(result?.total??result?.rows?.length??0);
        trackSearch({
          surface:'archive',
          route_template:'/archive/documents',
          engine_path:'url-lookup',
          item_id:host,
          query_norm:host?`url:${host}`:'[redacted]',
          result_count:total,
          status:total===0?'zero':'ok',
          latency_ms:nowMs()-started,
          search_id:searchId,
          filters:buildArchiveViewFilters(nav),
        });
      }
      return {...result,completedQuery:nav.text,searchId};
    }
    const result=await client.request('search',{text:nav.text,...filterArgs},signal);
    if(!signal.aborted&&shouldEmit){
      if(searchId)docSearchRef.current={sig:querySig,id:searchId};
      const total=Number(result?.total??0);
      trackSearch({
        surface:'archive',
        route_template:'/archive/documents',
        engine_path:'archive-worker',
        query_norm:scrubArchiveQuery(trimmed),
        result_count:total,
        status:total===0?'zero':'ok',
        latency_ms:nowMs()-started,
        search_id:searchId,
        filters:buildArchiveViewFilters(nav),
      });
    }
    return {...result,completedQuery:nav.text,searchId};
  },[
    client,
    isDocTab,
    nav.mode,
    nav.text,
    nav.congress,
    nav.committee,
    nav.kind,
    nav.hearing,
    nav.subject,
    nav.witness,
    nav.person,
    nav.org,
    nav.member,
    nav.format,
    effectiveSort,
    nav.offset,
    nav.committee?committeeFacets.length:0,
  ],!isDetail && (!nav.committee || info.status==='ready'),{surface:'archive',routeTemplate:'/archive/documents',actionName:'document_search'});

  const activeReleaseId=info.status==='ready'?info.value.releaseId:undefined;
  const showingPassages=isDocTab&&nav.mode==='passages'&&!isDetail;
  const [passageRows,retryPassageRows]=useRequest(async signal=>{
    const trimmed=nav.text.trim();
    const searchId=trimmed?newSearchId():undefined;
    const started=nowMs();
    const result=await searchSpicyPassages(nav.text,{limit:10,signal});
    if(!signal.aborted&&trimmed){
      const elapsed=nowMs()-started;
      if(result.state==='unavailable'){
        trackSearch({
          surface:'archive',
          route_template:'/archive/documents',
          engine_path:'spicyengine',
          query_norm:scrubArchiveQuery(trimmed),
          status:'unavailable',
          latency_ms:elapsed,
          search_id:searchId,
          filters:'mode=passages',
        });
        trackClientError({
          surface:'archive',
          route_template:'/archive/documents',
          action_name:'passage_search',
          status:classifyErrorStatus(result.reason),
          http_status:extractHttpStatus(result.reason),
        });
      }else{
        const total=Number(result.total??result.results.length);
        trackSearch({
          surface:'archive',
          route_template:'/archive/documents',
          engine_path:'spicyengine',
          query_norm:scrubArchiveQuery(trimmed),
          result_count:total,
          status:total===0?'zero':'ok',
          latency_ms:elapsed,
          search_id:searchId,
          filters:'mode=passages',
        });
      }
    }
    return {...result,searchId};
  },[isDocTab,nav.mode,nav.text],showingPassages,{surface:'archive',routeTemplate:'/archive/documents',actionName:'passage_search'});
  // Metadata can arrive before or after the passages. Neither order needs a second POST.
  const passages=passageRows.status==='ready'?{
    ...passageRows.value,
    releaseMismatch:passageReleaseMismatch(activeReleaseId,passageRows.value.releaseId),
  }:null;

  const [topOrgs,retryTopOrgs]=useRequest(async signal=>{
    if(!isDocTab||nav.mode!=='top_orgs')return null;
    const trimmed=nav.text.trim();
    const searchId=trimmed?newSearchId():undefined;
    const started=nowMs();
    const result=await client.topOrganizations({topic:nav.text,congress:nav.congress||undefined,limit:20,includeIdentifiers:false},signal);
    if(!signal.aborted&&trimmed){
      const unavailable=result?.state==='unavailable';
      const total=unavailable?undefined:Number(result?.totalOrgs??result?.rows?.length??0);
      trackSearch({
        surface:'archive',
        route_template:'/archive/documents',
        engine_path:'archive-worker',
        query_norm:scrubArchiveQuery(trimmed),
        result_count:total,
        status:unavailable?'unavailable':total===0?'zero':'ok',
        latency_ms:nowMs()-started,
        search_id:searchId,
        filters:nav.congress?`mode=top_orgs&congress=${nav.congress}`:'mode=top_orgs',
      });
    }
    return result?{...result,searchId}:result;
  },[client,isDocTab,nav.mode,nav.text,nav.congress],!isDetail,{surface:'archive',routeTemplate:'/archive/documents',actionName:'top_orgs'});

  const [accountabilityRows,retryAccountability]=useRequest(async signal=>{
    if(!isAccountabilityTab)return null;
    const trimmed=nav.text.trim();
    const isSearch=Boolean(trimmed)||nav.churn!=='all'||Boolean(nav.congress);
    const querySig=JSON.stringify([nav.text,nav.churn,nav.congress]);
    if(!isSearch)accountabilitySearchRef.current={sig:'',id:''};
    const shouldEmit=isSearch&&accountabilitySearchRef.current.sig!==querySig;
    const searchId=isSearch
      ?(shouldEmit?newSearchId():accountabilitySearchRef.current.id||newSearchId())
      :undefined;
    const started=nowMs();
    const result=await client.accountability({kind:nav.churn||'all',q:nav.text||undefined,congress:nav.congress||undefined,offset:nav.offset,limit:pageSize},signal);
    if(!signal.aborted&&shouldEmit){
      if(searchId)accountabilitySearchRef.current={sig:querySig,id:searchId};
      const total=Number(result?.total??0);
      trackSearch({
        surface:'archive',
        route_template:'/archive/accountability',
        engine_path:'archive-worker',
        query_norm:scrubArchiveQuery(trimmed),
        result_count:total,
        status:total===0?'zero':'ok',
        latency_ms:nowMs()-started,
        search_id:searchId,
        filters:buildArchiveViewFilters(nav),
      });
    }
    return result?{...result,searchId}:result;
  },[client,isAccountabilityTab,nav.churn,nav.text,nav.congress,nav.offset],!isDetail,{surface:'archive',routeTemplate:'/archive/accountability',actionName:'accountability'});

  const entityBrowseKind=nav.tab==='hearings'
    ?'meetings'
    :nav.tab==='committees'
      ?'committees'
      :nav.tab==='witnesses'
        ?'witness_directory'
        :nav.tab==='organizations'
          ?'organizations'
          :nav.tab==='members'
            ?'members'
            :nav.subjectKind==='bills'
              ?'bills'
              :nav.subjectKind==='nominations'
                ?'nominations'
                :'subjects';

  const isInspectingEntity=!isDocTab&&!isAccountabilityTab&&(
    (nav.tab==='hearings'&&Boolean(nav.hearing))||
    (nav.tab==='committees'&&Boolean(nav.committee))||
    (nav.tab==='witnesses'&&(Boolean(nav.witness)||Boolean(nav.person)))||
    (nav.tab==='organizations'&&Boolean(nav.org))||
    (nav.tab==='members'&&Boolean(nav.member))||
    (nav.tab==='subjects'&&Boolean(nav.subject))
  );

  const [entityRows,retryEntityRows]=useRequest(async signal=>{
    if(isDocTab||isAccountabilityTab||isInspectingEntity)return null;
    const trimmed=nav.text.trim();
    const isSearch=Boolean(trimmed)||Boolean(nav.congress||nav.chamber||(nav.tab!=='committees'&&nav.committee)||nav.subjectKind);
    const querySig=JSON.stringify([nav.tab,entityBrowseKind,nav.text,nav.congress,nav.chamber,nav.committee,nav.subjectKind]);
    if(!isSearch)entitySearchRef.current={sig:'',id:''};
    const shouldEmit=isSearch&&entitySearchRef.current.sig!==querySig;
    const searchId=isSearch
      ?(shouldEmit?newSearchId():entitySearchRef.current.id||newSearchId())
      :undefined;
    const started=nowMs();
    const result=await client.listEntities(entityBrowseKind,{
      view:'cards',
      q:nav.text||undefined,
      congress:nav.congress||undefined,
      chamber:nav.chamber||undefined,
      committee:nav.tab==='committees'?undefined:nav.committee||undefined,
      offset:nav.offset,
      limit:pageSize,
    },signal);
    if(!signal.aborted&&shouldEmit){
      if(searchId)entitySearchRef.current={sig:querySig,id:searchId};
      const total=Number(result?.total??0);
      trackSearch({
        surface:'archive',
        route_template:`/archive/${nav.tab}`,
        engine_path:'archive-worker',
        query_norm:scrubArchiveQuery(trimmed),
        result_count:total,
        status:total===0?'zero':'ok',
        latency_ms:nowMs()-started,
        search_id:searchId,
        filters:buildArchiveViewFilters(nav),
      });
    }
    return result?{...result,searchId}:result;
  },[
    client,
    isDocTab,
    isAccountabilityTab,
    nav.tab,
    entityBrowseKind,
    nav.text,
    nav.congress,
    nav.chamber,
    nav.committee,
    nav.offset,
  ],!isDetail && !isInspectingEntity,{surface:'archive',routeTemplate:`/archive/${nav.tab}`,actionName:'entity_list'});

  // Replacing an index or retired key with its verified canonical URL keeps the already opened document.
  const openedTarget=useRef<{canonical:string;request:string}|null>(null);
  const target=nav.key
    ? openedTarget.current?.canonical===nav.key ? openedTarget.current.request : 'key:'+nav.key
    : selection===null ? '' : 'row:'+selection;
  const [detail,retryDetail]=useRequest(async signal=>{
    if(!target)return null;
    const key=target.startsWith('key:')?target.slice(4):null;
    const result=key ? await (pilot?.loadDocument(key,signal) ?? client.request('entry',{key},signal))
      : await client.request('entry',{index:Number(target.slice(4))},signal);
    signal.throwIfAborted();
    const canonical=result?.entry?.detail?.link_key;
    openedTarget.current=canonical ? {canonical:keyHex(canonical),request:target} : null;
    return result;
  },[client,target,pilot],true,{surface:'archive',routeTemplate:'/archive/document',actionName:'document_detail'});

  const [entityView,retryEntityView]=useRequest(async signal=>{
    const viewing = (tab: string) => isDocTab || nav.tab === tab;
    const inlinePreview = (request:Promise<any>) => isDocTab ? request.catch(()=>null) : request;
    const witnessRead = nav.witness && viewing('witnesses') && (isDocTab || !nav.person)
      ? client.getWitness(nav.witness,signal) : Promise.resolve(null);
    const personRead = pilot ? Promise.resolve(pilot.person)
      : nav.person && viewing('witnesses') ? client.getPerson(nav.person,signal) : Promise.resolve(null);
    const [meeting,subject,witness,person,org,member,committee]=await Promise.all([
      nav.hearing&&viewing('hearings')?client.getMeeting(nav.hearing,signal):Promise.resolve(null),
      nav.subject&&viewing('subjects')?inlinePreview(client.getSubject(nav.subject,signal)):Promise.resolve(null),
      inlinePreview(witnessRead),
      inlinePreview(personRead),
      nav.org&&viewing('organizations')?inlinePreview(client.getOrganization(nav.org,signal)):Promise.resolve(null),
      nav.member&&viewing('members')?inlinePreview(client.getMember(nav.member,signal)):Promise.resolve(null),
      nav.committee&&viewing('committees')?inlinePreview(client.getCommittee(nav.committee,{congress:nav.congress||undefined},signal)):Promise.resolve(null),
    ]);
    return {meeting,subject,witness,person,org,member,committee};
  },[client,isDocTab,nav.tab,nav.hearing,nav.subject,nav.witness,nav.person,nav.org,nav.member,nav.committee,nav.congress,pilot],!isDetail,{surface:'archive',routeTemplate:describeArchiveView(nav).route_template,actionName:'entity_detail'});

  const [redirectNote,setRedirectNote]=useState('');
  useEffect(()=>{if(detail.status==='ready'&&detail.value&&detail.value.entry&&detail.value.entry.detail.link_key&&!nav.key){navigate({key:keyHex(detail.value.entry.detail.link_key)},true);setSelection(null);}},[detail]);
  // A retired key with a successor opens the successor; the address bar then names it.
  useEffect(()=>{if(detail.status==='ready'&&detail.value?.redirectedFrom&&detail.value.entry?.detail.link_key){setRedirectNote(`The link you followed (${detail.value.redirectedFrom}) now points to this document.`);navigate({key:keyHex(detail.value.entry.detail.link_key)},true);}},[detail]);
  useEffect(()=>{if(!nav.key)setRedirectNote('');},[nav.key]);
  // An earlier witness key opens its successor; the address bar then names the current key.
  const [witnessRedirect,setWitnessRedirect]=useState<{from:string;to:string}|null>(null);
  useEffect(()=>{const witness=entityView.status==='ready'?entityView.value?.witness:null;if(witness?.redirected_from&&nav.witness.toLowerCase()===witness.redirected_from){setWitnessRedirect({from:witness.redirected_from,to:witness.witness_key});navigate({witness:witness.witness_key},true);}},[entityView]);
  const [personRedirect,setPersonRedirect]=useState<{from:string;to:string}|null>(null);
  useEffect(()=>{const person=entityView.status==='ready'?entityView.value?.person:null;if(person?.redirected_from&&nav.person.toLowerCase()===String(person.redirected_from).toLowerCase()){setPersonRedirect({from:person.redirected_from,to:person.person_key});navigate({person:person.person_key},true);}},[entityView]);
  const [orgRedirect,setOrgRedirect]=useState<{from:string;to:string}|null>(null);
  useEffect(()=>{if(!nav.org)setOrgRedirect(null);},[nav.org]);
  useEffect(()=>{
    const org=entityView.status==='ready'?entityView.value?.org:null;
    if(org?.redirected_from&&nav.org.toLowerCase()===String(org.redirected_from).toLowerCase()){
      setOrgRedirect({from:org.redirected_from,to:org.org_id});
      navigate({org:org.org_id},true);
    }else if(org&&!org.redirected_from&&orgRedirect&&String(org.org_id).toLowerCase()!==String(orgRedirect.to).toLowerCase()){
      setOrgRedirect(null);
    }
  },[entityView,nav.org]);
  function witnessNotice(){
    const witness=entityView.status==='ready'?entityView.value?.witness:null;
    if(witness?.retired)return witness.retired.status==='ambiguous'
      ?<p role="status" className="archive-removed-notice">The witness link you followed ({witness.retired.key}) named a witness listing that has since been re-recorded, and more than one current witness matches it: {witness.retired.candidates.map((key:string,i:number)=><span key={key}>{i?', ':''}<a href={'?tab=witnesses&witness='+key} onClick={event=>{event.preventDefault();filter({tab:'witnesses',witness:key});}}>{key}</a></span>)}.</p>
      :<p role="status" className="archive-removed-notice">The witness link you followed ({witness.retired.key}) named a witness listing that has since been re-recorded, and no current witness matches it.</p>;
    if(witnessRedirect&&nav.witness===witnessRedirect.to)return <p role="status" className="archive-redirect-note">The witness link you followed ({witnessRedirect.from}) now points to this witness.</p>;
    return null;
  }
  useEffect(()=>{
    if(typeof window!=='undefined'&&window.scrollY>200){
      workspaceRef.current?.scrollIntoView({block:'start'});
    }
  },[selection,nav.key,nav.tab,nav.offset,nav.hearing,nav.committee,nav.witness,nav.org,nav.member,nav.subject]);

  const select=(index:number)=>{
    const key=pilot?.person?.documents?.find((doc:any)=>doc.list_row===index)?.link_key;
    setSelection(key?null:index);
    navigate({key:key||'',mark:'',mt:''});
    setSavedError('');
  };
  const close=()=>{setSelection(null);navigate({key:'',mark:'',mt:''});};
  async function openSaved(record:any){
    const tab=window.open('about:blank','_blank');if(tab)tab.opener=null;
    try{const result=await readSavedCopy(record,rawBase);if(result.blob){if(!tab)throw new Error('Allow a new tab to open this saved file.');await openSavedBlob(tab,result.blob);}else if(tab)tab.location.href=result.url;}
    catch(error){
      tab?.close();
      trackClientError({
        surface:'archive',
        route_template:'/archive/document',
        action_name:'open_proof',
        status:classifyErrorStatus(error),
        http_status:extractHttpStatus(error),
      });
      setSavedError(error instanceof Error?error.message:String(error));
    }
  }
  const filter=(change:Partial<Navigation>)=>{setSelection(null);navigate({...change,key:'',mark:'',mt:'',offset:0});};

  function openDocumentFilter(field:'key'|'hearing'|'committee'|'person'|'witness'|'org'|'member'|'subject',value:string) {
    setSelection(null);
    navigate({...emptyNavigation,[field]:value});
  }

  const inspectHearing=(hearing:string)=>filter({tab:'hearings',hearing,committee:'',subject:'',witness:'',person:'',org:'',member:''});
  const inspectCommittee=(committee:string)=>filter({tab:'committees',committee,hearing:'',subject:'',witness:'',person:'',org:'',member:''});
  const inspectWitnessEntry=(witness:string,person:string)=>{
    setSelection(null);
    navigate({
      tab:'witnesses',witness,person,org:'',hearing:'',subject:'',member:'',key:'',mark:'',mt:'',
      committee:nav.tab==='witnesses'?nav.committee:'',
      offset:nav.tab==='witnesses'?nav.offset:0,
    });
  };
  const inspectWitness=(witness:string)=>inspectWitnessEntry(witness,'');
  const inspectPerson=(person:string)=>inspectWitnessEntry('',person);
  const inspectOrganization=(org:string)=>filter({tab:'organizations',org,committee:'',hearing:'',subject:'',witness:'',person:'',member:''});
  const inspectMember=(member:string)=>filter({tab:'members',member,committee:'',hearing:'',subject:'',witness:'',person:'',org:''});
  const inspectSubject=(subject:string)=>filter({tab:'subjects',subject,committee:'',hearing:'',witness:'',person:'',org:'',member:''});

  const clearInspectedEntity=()=>{
    if(nav.tab==='hearings')filter({hearing:''});
    else if(nav.tab==='committees')filter({committee:''});
    else if(nav.tab==='witnesses')navigate({witness:'',person:''});
    else if(nav.tab==='organizations')filter({org:''});
    else if(nav.tab==='members')filter({member:''});
    else if(nav.tab==='subjects')filter({subject:''});
  };

  const congresses=allFacets
    .filter(item=>item.facet==='congress'&&Number(item.value)>=100)
    .sort((a,b)=>Number(b.value)-Number(a.value));
  const committeeGroups=buildCommitteeGroups(committeeFacets,committeesCatalog);
  const kinds=mergeKindFacets(allFacets.filter(item=>item.facet==='document_kind'),kindSets)
    .sort((a,b)=>Number(b.count)-Number(a.count)||String(a.value).localeCompare(String(b.value)));
  const formats=allFacets
    .filter(item=>item.facet==='format')
    .sort((a,b)=>Number(b.count)-Number(a.count)||String(a.value).localeCompare(String(b.value)));

  const directoryRecords=entityRows.status==='ready'&&entityRows.value?.mode==='records';
  const resultNoun=directoryRecords?'witness records':activeTabMeta.noun;
  const resultSingular=directoryRecords?'witness record':activeTabMeta.singular;

  const activeEntities=entityView.status==='ready'?entityView.value:null;
  const rawHearingTitle=activeEntities?.meeting?.title?String(activeEntities.meeting.title):'';
  const shortHearingTitle=rawHearingTitle.length>60?`${rawHearingTitle.slice(0,60)}…`:rawHearingTitle;

  const showFilterBar=!isDetail&&!isInspectingEntity&&nav.tab!=='organizations'&&(!isDocTab||nav.mode!=='passages');
  const showsCongress=nav.tab!=='organizations'&&(!isDocTab||nav.mode!=='passages');
  const showsChamber=showsCongress&&(nav.tab==='hearings'||nav.tab==='committees'||nav.tab==='members'||nav.tab==='witnesses');
  const showsCommittee=showsCongress&&!isAccountabilityTab&&(!isDocTab||nav.mode==='metadata')&&nav.tab!=='committees';
  const showsDocMetadataFilters=isDocTab&&nav.mode==='metadata';

  const activeFilters=[
    nav.text&&{label:`Search: "${nav.text.length>45?`${nav.text.slice(0,45)}…`:nav.text}"`,clear:()=>filter({text:''})},
    showsCongress&&nav.congress&&{label:congressLabel(nav.congress)||`Congress ${nav.congress}`,clear:()=>filter({congress:''})},
    showsChamber&&nav.chamber&&{label:`Chamber: ${nav.chamber.charAt(0).toUpperCase()+nav.chamber.slice(1)}`,clear:()=>filter({chamber:''})},
    showsCommittee&&nav.committee&&{label:committeeLabel(nav.committee,committeesCatalog,nav.congress||undefined),clear:()=>filter({committee:''})},
    showsDocMetadataFilters&&nav.kind&&{label:documentKindLabel(selectedKind),clear:()=>filter({kind:''})},
    showsDocMetadataFilters&&nav.hearing&&{label:shortHearingTitle?`Hearing: ${shortHearingTitle}`:`Hearing ${nav.hearing}`,clear:()=>filter({hearing:''})},
    showsDocMetadataFilters&&nav.subject&&{label:formatMeasure(nav.subject),clear:()=>filter({subject:''})},
    nav.tab==='subjects'&&nav.subjectKind&&{label:nav.subjectKind==='bills'?'Legislation only':'Nominations only',clear:()=>filter({subjectKind:''})},
    showsDocMetadataFilters&&nav.witness&&{label:activeEntities?.witness?.name?`Witness: ${formatRankedName(activeEntities.witness.name,activeEntities.witness.rank)}`:`Witness ${nav.witness}`,clear:()=>filter({witness:''})},
    showsDocMetadataFilters&&nav.person&&{label:activeEntities?.person?.name?`Person: ${formatRankedName(activeEntities.person.name,activeEntities.person.rank)}`:`Person ${nav.person}`,clear:()=>filter({person:''})},
    showsDocMetadataFilters&&nav.org&&{label:activeEntities?.org?.display_name?`Organization: ${activeEntities.org.display_name}`:`Organization ${nav.org}`,clear:()=>filter({org:''})},
    showsDocMetadataFilters&&nav.member&&{label:activeEntities?.member?.name?`Member: ${activeEntities.member.name}`:`Member ${nav.member}`,clear:()=>filter({member:''})},
    showsDocMetadataFilters&&nav.format&&{label:formatLabel(nav.format),clear:()=>filter({format:''})},
  ].filter(Boolean) as Array<{label:string;clear:()=>void}>;

  const documents=rows.status==='ready'?rows.value:null;
  const exactCount=documents ? documents.total-(documents.partialCount??0) : 0;
  const exactOnPage=documents ? Math.min(documents.rows.length,Math.max(0,exactCount-nav.offset)) : 0;
  const documentProps={committeesCatalog,sort:effectiveSort,onSelect:select,searchId:documents?.searchId};

  const inspectedEntityValue=!isInspectingEntity||!activeEntities?null:
    nav.tab==='hearings'?activeEntities.meeting:
    nav.tab==='committees'?activeEntities.committee:
    nav.tab==='witnesses'?(nav.person?activeEntities.person:activeEntities.witness):
    nav.tab==='organizations'?activeEntities.org:
    nav.tab==='members'?activeEntities.member:
    activeEntities.subject;

  function switchTab(tab: ArchiveTab) {
    setFiltersOpen(false);
    setSelection(null);
    navigate({
      tab,
      key:'',
      offset:0,
      ...(tab!=='documents'?{mode:'metadata'}:{}),
      ...(nav.tab==='committees'&&tab!=='committees'?{committee:''}:{}),
      ...(tab==='hearings'?{hearing:''}:{}),
      ...(tab==='committees'?{committee:''}:{}),
      ...(tab==='witnesses'?{witness:'',person:''}:{}),
      ...(tab==='organizations'?{org:''}:{}),
      ...(tab==='members'?{member:''}:{}),
      ...(tab==='subjects'?{subject:''}:{}),
    });
  }

  return <HearingReader.Provider value={{getMeeting:client.getMeeting,select}}><div ref={workspaceRef} className="explorer archive-workspace" data-archive-release={info.status==='ready'?info.value.releaseId:undefined} data-archive-ready={info.status==='ready'?'true':undefined}>
    <label className="archive-tab-picker">Explore
      <select value={nav.tab} onChange={event=>switchTab(normalizeArchiveTab(event.target.value))}>
        {visibleTabs.map(item=><option key={item.key} value={item.key}>{item.label}</option>)}
      </select>
    </label>
    <nav ref={tabsRef} className="explorer-tabs" aria-label="Archive workspaces">
      {visibleTabs.map(item=><button key={item.key} type="button" aria-current={nav.tab===item.key?'page':undefined}
        data-archive-tab={item.key} onClick={()=>switchTab(item.key)}>{item.label}</button>)}
    </nav>
    {!isDetail && !isInspectingEntity && <form className="archive-search" onSubmit={event=>{
      event.preventDefault();
      const data=new FormData(event.currentTarget);
      filter({
        text:String(data.get('q')||''),
        ...(isInspectingEntity?{
          ...(nav.tab==='hearings'?{hearing:''}:{}),
          ...(nav.tab==='committees'?{committee:''}:{}),
          ...(nav.tab==='witnesses'?{witness:'',person:''}:{}),
          ...(nav.tab==='organizations'?{org:''}:{}),
          ...(nav.tab==='members'?{member:''}:{}),
          ...(nav.tab==='subjects'?{subject:''}:{}),
        }:{}),
      });
    }}>
      <label>
        <span>{isDocTab?(nav.mode==='passages'?'Search inside documents':nav.mode==='top_orgs'?'Find top testifying organizations by topic':'Search documents, legislation, or paste a URL'):isAccountabilityTab?'Search archive changes':`Search ${activeTabMeta.noun}`}</span>
        <input
          type="search"
          name="q"
          defaultValue={nav.text}
          key={`${nav.tab}:${nav.mode}:${nav.text}`}
          placeholder={isDocTab?(nav.mode==='passages'?'Words or phrase':nav.mode==='top_orgs'?'Topic or policy area':'Title, bill or URL'):isAccountabilityTab?'Title or filename':'Name, title or ID'}
        />
      </label>
      <button className="explorer-button archive-search-button" type="submit">Search</button>
    </form>}
    {!isDetail&&isDocTab&&<GuidedRecipesBar
      mode={nav.mode}
      currentQuery={nav.text}
      onSelectMode={mode=>filter({mode})}
      onRunRecipe={(mode,topic)=>filter({mode,text:topic})}
      onOpenAccountability={()=>filter({tab:'accountability',mode:'metadata',churn:'all'})}
    />}
    {showFilterBar && !isAccountabilityTab && <button type="button" className="archive-filter-toggle explorer-text-button"
      aria-expanded={filtersOpen} aria-controls="archive-filter-fields" onClick={()=>setFiltersOpen(!filtersOpen)}>
      {filtersOpen?'Hide filters':showsDocMetadataFilters?'Filters and sorting':'Show filters'}
    </button>}
    {showFilterBar&&<div id="archive-filter-fields" className={isAccountabilityTab?'archive-filters archive-change-filters':'archive-filters'}>
      {isAccountabilityTab&&<ChangeFilter kind={nav.churn} onChange={churn=>filter({churn})}
        counts={accountabilityRows.status==='ready'?accountabilityRows.value?.counts:undefined}/>}
      <label><span>Congress</span><select value={nav.congress} onChange={event=>filter({congress:event.target.value})}><option value="">All congresses</option>{congresses.map((item:any)=><option key={item.value} value={item.value}>{congressOptionLabel(item.value)}{!isAccountabilityTab&&nav.tab!=='witnesses'&&` (${integer(Number(item.count))})`}</option>)}</select></label>
      {showsChamber&&<label><span>Chamber</span><select value={nav.chamber} onChange={event=>filter({chamber:event.target.value})}><option value="">All chambers</option><option value="house">House</option><option value="senate">Senate</option><option value="joint">Joint</option></select></label>}
      {nav.tab==='subjects'&&<label><span>Subject type</span><select value={nav.subjectKind} onChange={event=>filter({subjectKind:event.target.value})}><option value="">Bills &amp; nominations</option><option value="bills">Bills &amp; resolutions</option><option value="nominations">Presidential nominations</option></select></label>}
      {showsCommittee&&<label><span>Committee</span><select value={nav.committee} onChange={event=>filter({committee:event.target.value})}><option value="">All committees</option>
        {committeeGroups.primary.length>0&&<optgroup label="Committees">{committeeGroups.primary.map(item=><option key={item.value} value={item.value}>{item.label}{nav.tab!=='witnesses'&&` (${integer(item.count)})`}</option>)}</optgroup>}
        {committeeGroups.subItems.length>0&&<optgroup label="Subcommittees">{committeeGroups.subItems.map(item=><option key={item.value} value={item.value}>{item.label}{nav.tab!=='witnesses'&&` (${integer(item.count)})`}</option>)}</optgroup>}
      </select></label>}
      {showsDocMetadataFilters&&<>
        <label><span>Document type</span><select value={selectedKind} onChange={event=>filter({kind:event.target.value})}><option value="">All document types</option>{kinds.map((item:any)=><option key={item.value} value={item.value}>{documentKindLabel(item.value)} ({integer(Number(item.count))})</option>)}</select></label>
        <ArchiveFormatFilter options={formats} value={nav.format} onChange={format=>filter({format})}/>
        <label><span>Order</span><select value={effectiveSort} onChange={event=>filter({sort:event.target.value==='document_date'?'':event.target.value})}><option value="document_date">Document date, newest first</option><option value="first_captured">Capture date, newest first</option><option value="filename">Filename (A–Z)</option></select></label>
      </>}
    </div>}
    {!isDetail&&!isInspectingEntity&&activeFilters.length>0&&<div className="archive-active-filters" aria-label="Active filters">
      {activeFilters.map((item,i)=><button key={i} type="button" className="archive-filter-pill" onClick={item.clear}>{item.label} <span aria-hidden="true">×</span></button>)}
      <button type="button" className="explorer-text-button" onClick={()=>filter({text:'',churn:'all',congress:'',chamber:'',committee:'',kind:'',hearing:'',subject:'',subjectKind:'',witness:'',person:'',org:'',member:'',format:''})}>Clear filters</button>
    </div>}
    {!showingPassages&&info.status!=='ready'&&<RequestMessage state={info} retry={retryInfo} noun="the archive"/>}
    {savedError&&<p role="alert" className="explorer-alert">{savedError}</p>}
    {!isDetail&&isDocTab&&activeEntities&&<>
      {nav.hearing&&activeEntities.meeting&&<HearingDetail
        meeting={activeEntities.meeting}
        committeesCatalog={committeesCatalog}
        rawBase={rawBase}
        compact
        onSelect={select}
        onCommittee={inspectCommittee}
        onSubject={inspectSubject}
        onWitness={inspectWitness}
        onMember={inspectMember}
        onPerson={inspectPerson}
        onOrganization={inspectOrganization}
        onInspect={()=>inspectHearing(nav.hearing)}
        onClose={()=>filter({hearing:''})}
      />}
      {nav.subject&&activeEntities.subject&&<SubjectDetail
        subject={activeEntities.subject}
        committeesCatalog={committeesCatalog}
        compact
        onSelect={select}
        onHearing={inspectHearing}
        onCommittee={inspectCommittee}
        onMember={inspectMember}
        onSubject={inspectSubject}
        onInspect={()=>inspectSubject(nav.subject)}
        onClose={()=>filter({subject:''})}
      />}
      {nav.witness&&witnessNotice()}
      {nav.witness&&activeEntities.witness&&!activeEntities.witness.retired&&<WitnessDetail
        witness={activeEntities.witness}
        committeesCatalog={committeesCatalog}
        compact
        onSelect={select}
        onHearing={inspectHearing}
        onWitness={inspectWitness}
        onCommittee={inspectCommittee}
        onMember={inspectMember}
        onPerson={inspectPerson}
        onOrganization={inspectOrganization}
        onInspect={()=>inspectWitness(nav.witness)}
        onClose={()=>filter({witness:''})}
      />}
      {nav.person&&activeEntities.person&&<PersonDetail
        person={personRedirect&&nav.person===personRedirect.to?{...activeEntities.person,redirectedFrom:personRedirect.from}:activeEntities.person}
        committeesCatalog={committeesCatalog}
        compact
        onSelect={select}
        onHearing={inspectHearing}
        onWitness={inspectWitness}
        onCommittee={inspectCommittee}
        onMember={inspectMember}
        onPerson={inspectPerson}
        onOrganization={inspectOrganization}
        onInspect={()=>inspectPerson(nav.person)}
        onClose={()=>filter({person:''})}
      />}
      {nav.org&&activeEntities.org&&<OrganizationDetail
        organization={orgRedirect&&nav.org===orgRedirect.to?{...activeEntities.org,redirectedFrom:orgRedirect.from}:activeEntities.org}
        committeesCatalog={committeesCatalog}
        compact
        onSelect={select}
        onHearing={inspectHearing}
        onPerson={inspectPerson}
        onWitness={inspectWitness}
        onCommittee={inspectCommittee}
        onOrganization={inspectOrganization}
        onInspect={()=>inspectOrganization(nav.org)}
        onClose={()=>filter({org:''})}
      />}
      {nav.member&&activeEntities.member&&<MemberDetail
        member={activeEntities.member}
        committeesCatalog={committeesCatalog}
        compact
        onSelect={select}
        onHearing={inspectHearing}
        onCommittee={inspectCommittee}
        onSubject={inspectSubject}
        onInspect={()=>inspectMember(nav.member)}
        onClose={()=>filter({member:''})}
      />}
      {nav.committee&&!nav.hearing&&!nav.subject&&!nav.witness&&!nav.person&&!nav.member&&!nav.org&&activeEntities.committee&&<CommitteeDetail
        committee={activeEntities.committee}
        committeesCatalog={committeesCatalog}
        compact
        onSelect={select}
        onCommittee={inspectCommittee}
        onHearing={inspectHearing}
        onMember={inspectMember}
        onCongressChange={congress=>filter({congress})}
        onInspect={()=>inspectCommittee(nav.committee)}
        onClose={()=>filter({committee:''})}
      />}
    </>}
    {isDetail?<div className="archive-detail-view"><button type="button" className="explorer-button archive-back-button" onClick={close}>← Back to {isDocTab?'documents':activeTabMeta.noun}</button>{detail.status==='ready'&&detail.value?.removed?<RemovedDocumentNotice removed={detail.value.removed} onNavigate={key=>navigate({...emptyNavigation,key})}/>:detail.status==='ready'?detail.value&&<>{redirectNote&&<p role="status" className="archive-redirect-note">{redirectNote}</p>}<ArchiveDetail entry={detail.value.entry} versions={detail.value.versions} meetings={detail.value.meetings} meetingDetails={detail.value.meetingDetails} relationStates={detail.value.relation_states} committees={detail.value.committees} subjects={detail.value.subjects} witnesses={detail.value.witnesses} members={detail.value.members} committeesCatalog={committeesCatalog} rawBase={rawBase} mark={nav.mark||null} markText={nav.mt||null} markUnit={nav.mu||null} onSelectedText={(index,signal)=>client.request('selectedText',{index},signal)} onPageMetadata={(index,signal)=>client.request('pageMetadata',{index},signal)} onSelect={select} onHearing={inspectHearing} onMeasure={inspectSubject} onSubject={inspectSubject} onCommittee={inspectCommittee} onWitness={inspectWitness} onPerson={inspectPerson} onMember={inspectMember} onOpenSaved={openSaved}/></>:<RequestMessage state={detail} retry={retryDetail} noun="this document"/>}</div>:
      isAccountabilityTab?(
        accountabilityRows.status==='ready'&&accountabilityRows.value?<AccountabilityView
          data={accountabilityRows.value}
          committeesCatalog={committeesCatalog}
          kindFilter={nav.churn||'all'}
          onSelect={select}
          onNavigateKey={key=>navigate({key})}
          offset={nav.offset}
          pageSize={pageSize}
          onOffsetChange={offset=>navigate({offset})}
          searchId={accountabilityRows.value.searchId}
        />:<RequestMessage state={accountabilityRows.status==='ready'?missingResults:accountabilityRows} retry={retryAccountability} noun="archive changes"/>
      ):showingPassages?(
        passages?<>
          {passages.state==='ready'&&passages.query&&<p role="status" className="explorer-muted" data-passage-mode={passages.mode}>
            {passages.mode==='hybrid'?'Searched for keywords and related ideas.':
              passages.fallback==='timeout'?'Searched by keyword because the combined search took too long.':
              passages.fallback==='503'?'Searched by keyword because the combined search was unavailable.':
              'Searched by keyword.'}
          </p>}
          <PassageResults
            data={passages}
            activeReleaseId={activeReleaseId}
            searchId={passages.searchId}
            onOpenKey={key=>navigate({key})}
            onRetry={retryPassageRows}
            onSwitchToMetadata={()=>filter({mode:'metadata'})}
          />
        </>:<RequestMessage state={passageRows.status==='error'?passageRows:{status:'loading'}} retry={retryPassageRows} noun="passage search results"/>
      ):isDocTab&&nav.mode==='top_orgs'?(
        topOrgs.status==='ready'&&topOrgs.value?<TopOrganizationsResults
          data={topOrgs.value}
          searchId={topOrgs.value.searchId}
          onInspectOrganization={inspectOrganization}
          onSwitchToMetadata={()=>filter({mode:'metadata'})}
        />:<RequestMessage state={topOrgs.status==='ready'?missingResults:topOrgs} retry={retryTopOrgs} noun="top testifying organizations"/>
      ):isDocTab?(
        documents?<section aria-label="Document results" data-archive-query={documents.completedQuery}>
          <div className="archive-results-bar"><p className="archive-total" data-archive-total>
            {documents.total===1?'1 document':`${integer(documents.total)} documents`}
          </p></div>
          {documents.total===0?<div className="archive-zero-boundary" role="status">
            <p className="explorer-muted">No matching documents found.</p>
            {nav.text.trim()&&<button type="button" className="archive-measure-pill" onClick={()=>filter({mode:'passages'})}>
              Search inside full document text
            </button>}
          </div>:<>
            {exactOnPage>0&&<ArchiveRows {...documentProps} rows={documents.rows.slice(0,exactOnPage)} offset={nav.offset}/>}
            {documents.partialCount>0&&<>
              <p className="archive-notice" role="status">
                Partial matches ({integer(documents.partialCount)}) contain some of your search words. Rarer words rank higher.
              </p>
              <ArchiveRows {...documentProps} rows={documents.rows.slice(exactOnPage)} offset={nav.offset+exactOnPage}/>
            </>}
            <nav className="explorer-pagination" aria-label="Document pages">
              <button type="button" className="explorer-button" disabled={!nav.offset} onClick={()=>navigate({offset:Math.max(0,nav.offset-pageSize)})}>Previous</button>
              <span>{integer(nav.offset+1)}–{integer(Math.min(nav.offset+documents.rows.length,documents.total))} of {integer(documents.total)}</span>
              <button type="button" className="explorer-button" disabled={documents.next===null} onClick={()=>navigate({offset:documents.next})}>Next</button>
            </nav>
          </>}
        </section>:<RequestMessage state={rows.status==='ready'?missingResults:rows} retry={retryRows} noun="document results"/>
      ):isInspectingEntity?(
        <div className="archive-detail-view" data-archive-entity-inspector={nav.tab}>
          <button type="button" className="explorer-button archive-back-button" onClick={clearInspectedEntity}>← Back to {activeTabMeta.noun}</button>
          {entityView.status!=='ready'?<RequestMessage state={entityView} retry={retryEntityView} noun={`this ${activeTabMeta.singular}`}/>:!inspectedEntityValue?(
            <p className="explorer-muted">No matching {activeTabMeta.singular} found.</p>
          ):(
            <>
              {nav.tab==='hearings'&&activeEntities?.meeting&&<HearingDetail
                meeting={activeEntities.meeting}
                committeesCatalog={committeesCatalog}
                rawBase={rawBase}
                releaseId={activeReleaseId}
                onSelect={select}
                onCommittee={inspectCommittee}
                onSubject={inspectSubject}
                onWitness={inspectWitness}
                onMember={inspectMember}
                onPerson={inspectPerson}
                onOrganization={inspectOrganization}
                onFilterDocuments={()=>openDocumentFilter('hearing',nav.hearing)}
              />}
              {nav.tab==='committees'&&activeEntities?.committee&&<CommitteeDetail
                committee={activeEntities.committee}
                committeesCatalog={committeesCatalog}
                onSelect={select}
                onCommittee={inspectCommittee}
                onHearing={inspectHearing}
                onMember={inspectMember}
                onFilterDocuments={()=>openDocumentFilter('committee',nav.committee)}
              />}
              {nav.tab==='witnesses'&&nav.witness&&witnessNotice()}
              {nav.tab==='witnesses'&&nav.witness&&activeEntities?.witness&&!activeEntities.witness.retired&&<WitnessDetail
                witness={activeEntities.witness}
                committeesCatalog={committeesCatalog}
                onSelect={select}
                onHearing={inspectHearing}
                onWitness={inspectWitness}
                onCommittee={inspectCommittee}
                onMember={inspectMember}
                onPerson={inspectPerson}
                onOrganization={inspectOrganization}
                onFilterDocuments={()=>openDocumentFilter('witness',nav.witness)}
              />}
              {nav.tab==='witnesses'&&nav.person&&activeEntities?.person&&<PersonDetail
                person={personRedirect&&nav.person===personRedirect.to?{...activeEntities.person,redirectedFrom:personRedirect.from}:activeEntities.person}
                committeesCatalog={committeesCatalog}
                onSelect={select}
                onHearing={inspectHearing}
                onWitness={inspectWitness}
                onCommittee={inspectCommittee}
                onMember={inspectMember}
                onPerson={inspectPerson}
                onOrganization={inspectOrganization}
                onFilterDocuments={()=>openDocumentFilter('person',nav.person)}
              />}
              {nav.tab==='organizations'&&nav.org&&activeEntities?.org&&<OrganizationDetail
                organization={orgRedirect&&nav.org===orgRedirect.to?{...activeEntities.org,redirectedFrom:orgRedirect.from}:activeEntities.org}
                committeesCatalog={committeesCatalog}
                rawBase={rawBase}
                releaseId={activeReleaseId}
                onSelect={select}
                onHearing={inspectHearing}
                onPerson={inspectPerson}
                onWitness={inspectWitness}
                onCommittee={inspectCommittee}
                onOrganization={inspectOrganization}
                onFilterDocuments={()=>openDocumentFilter('org',nav.org)}
              />}
              {nav.tab==='members'&&activeEntities?.member&&<MemberDetail
                member={activeEntities.member}
                committeesCatalog={committeesCatalog}
                onSelect={select}
                onHearing={inspectHearing}
                onCommittee={inspectCommittee}
                onSubject={inspectSubject}
                onFilterDocuments={()=>openDocumentFilter('member',nav.member)}
              />}
              {nav.tab==='subjects'&&activeEntities?.subject&&<SubjectDetail
                subject={activeEntities.subject}
                committeesCatalog={committeesCatalog}
                onSelect={select}
                onHearing={inspectHearing}
                onCommittee={inspectCommittee}
                onMember={inspectMember}
                onSubject={inspectSubject}
                onFilterDocuments={()=>openDocumentFilter('subject',nav.subject)}
              />}
            </>
          )}
        </div>
      ):(
        nav.tab==='organizations'&&info.status==='ready'&&!hasOrganizations
          ?<p className="explorer-muted">Organizations are not published in this release.</p>
          :entityRows.status==='ready'&&entityRows.value?<section aria-label={`${activeTabMeta.label} results`} data-archive-entity-tab={nav.tab}>
            <div className="archive-results-bar">
              <p className="archive-total" data-archive-entity-total>{integer(entityRows.value.total)} {entityRows.value.total===1?resultSingular:resultNoun}</p>
            </div>
            <ArchiveEntityRows tab={activeTab} rows={entityRows.value.rows} committeesCatalog={committeesCatalog}
              onInspectHearing={inspectHearing} onInspectCommittee={inspectCommittee} onInspectWitness={inspectWitness}
              onInspectPerson={inspectPerson} onInspectOrganization={inspectOrganization} onInspectMember={inspectMember} onInspectSubject={inspectSubject}
              onFilterDocuments={openDocumentFilter} searchId={entityRows.value.searchId} offset={nav.offset}/>
            {entityRows.value.total>0&&<nav className="explorer-pagination" aria-label={`${activeTabMeta.label} pages`}>
              <button type="button" className="explorer-button" disabled={!nav.offset} onClick={()=>navigate({offset:Math.max(0,nav.offset-pageSize)})}>Previous</button>
              <span>{integer(nav.offset+1)}–{integer(Math.min(nav.offset+entityRows.value.rows.length,entityRows.value.total))} of {integer(entityRows.value.total)}</span>
              <button type="button" className="explorer-button" disabled={entityRows.value.next===null} onClick={()=>navigate({offset:entityRows.value.next})}>Next</button>
            </nav>}
          </section>:<RequestMessage state={entityRows.status==='ready'?missingResults:entityRows} retry={retryEntityRows} noun={activeTabMeta.noun}/>
      )}
  </div></HearingReader.Provider>;
}

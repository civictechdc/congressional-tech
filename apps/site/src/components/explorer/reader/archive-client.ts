import {normalizePersonKey} from './witness-labels.ts';
import {memberFilterKeys,personFilterKeys,toFilterList} from './entity-filters.ts';
import {requireArchiveReleaseId} from './startup.ts';
import {awaitShared} from './cache.ts';
import {supportsPersonSearch} from './person-document-search.ts';
import {createBrowseReader} from './browse-reader.ts';
import {createWitnessPilotReader} from '../archive/witness-pilot.ts';
import {createWorkerClient} from './client.ts';
import {nowMs, trackDataPerf} from '../telemetry.ts';
export function createArchiveClient(pointerUrl:string,rawBase:string,onReload:()=>void, selectorUrl?:string, allRecords=false){
  let releaseId:string|undefined;
  let bootPerfReported=false;
  let bootInfoPending=false;
  function reportColdBootPerf(enginePath:'archive-pointer'|'browse-cache'|'archive-worker', started:number, id?:unknown){
    if(bootPerfReported) return;
    bootPerfReported=true;
    trackDataPerf({
      surface:'archive',
      route_template:'/archive',
      engine_path:enginePath,
      status:'ok',
      latency_ms:nowMs()-started,
      item_id:typeof id==='string'?id.slice(0,16):'',
    });
  }
  function pinRelease(id:string) {
    requireArchiveReleaseId(id);
    if (releaseId && id !== releaseId) throw new Error('The archive release changed. Reload this page.');
    releaseId = id;
  }
  const client=createWorkerClient({context:()=>({pointerUrl,rawBase,releaseId}),
    unavailableMessage:'The archive stopped loading. Try again or reload this page.',
    createWorker(){const worker=new Worker(new URL('./archive-worker.ts',import.meta.url),{type:'module'});worker.addEventListener('message',({data})=>{if(data.event==='reload')onReload();});return worker;},
    validate(_url,data){pinRelease(data.releaseId);}});
  const lifetime=new AbortController();
  let selecting:Promise<string>|undefined;
  function selectedRelease(signal?:AbortSignal) {
    if(releaseId) return Promise.resolve(releaseId);
    if(!selecting){
      const started=nowMs();
      selecting=fetch(pointerUrl,{cache:'no-store',signal:AbortSignal.any([lifetime.signal,AbortSignal.timeout(30_000)])})
        .then(async response=>{
          if(!response.ok) throw Error('Could not read the archive pointer.');
          const release_id=(await response.json())?.release_id;
          lifetime.signal.throwIfAborted();
          pinRelease(release_id);
          if(!bootInfoPending){
            reportColdBootPerf('archive-pointer',started,release_id);
          }
          return release_id as string;
        }).catch(error=>{selecting=undefined;throw error;});
    }
    return awaitShared(selecting,signal);
  }
  const catalog=import.meta.env?.EXPLORER_BROWSE_CATALOG;
  const browse=catalog ? createBrowseReader(catalog,new URL(import.meta.env.BASE_URL.replace(/\/$/,'')+'/data/explorer-browse/',location.origin).href,
    selectedRelease) : undefined;
  const profiles=selectorUrl ? createWitnessPilotReader(selectorUrl,pointerUrl,fetch,allRecords,allRecords?catalog?.releaseId:undefined) : undefined;
  const records=allRecords ? profiles?.document : undefined;
  const entityOperations=new Set(['meeting','committee','member','organization','subject','bill','nomination','witness']);
  async function request(operation:string,args:any={},signal?:AbortSignal) {
    if(records && profiles && operation==='person') {
      const stop=signal??lifetime.signal;
      const profile=await profiles(args.personKey,await selectedRelease(stop),stop,pinRelease);
      if(profile) return profile.person;
    }
    const preparedEntity=entityOperations.has(operation) || (operation==='search' && supportsPersonSearch(args));
    if(records && (operation==='entry'||operation==='openDocument'||preparedEntity)) {
      const stop=signal??lifetime.signal;
      const release=await selectedRelease(stop);
      const answer=preparedEntity
        ? await records.entity(operation,args,release,stop,pinRelease)
        : await records(args,release,stop,pinRelease);
      if(answer) return answer.value;
    }
    if(records && (operation==='search'||operation==='facets'||operation==='lookup')) {
      const query=operation==='lookup'?args.query:args;
      const members=new Set(memberFilterKeys.flatMap(k=>toFilterList(query?.[k])).map(id=>id.toLowerCase()));
      // A missing direct search already tried the same index. It only covers visible rows.
      const people=new Set(preparedEntity || query?.includeHidden ? [] :
        personFilterKeys.flatMap(k=>toFilterList(query?.[k])).map(normalizePersonKey));
      if(members.size || people.size) {
        const stop=signal??lifetime.signal;
        const release=await selectedRelease(stop);
        const preparedMemberRows=new Map<string,number[]>();
        const preparedPersonRows=new Map<string,number[]>();
        for(const person of people) {
          const result=await records.entity('personRows',{person},release,stop,pinRelease);
          if(result)preparedPersonRows.set(person,result.value);
        }
        for(const id of members) {
          const result=await records.entity('memberRows',{bioguideId:id},release,stop,pinRelease);
          if(result)preparedMemberRows.set(id,result.value);
        }
        const filtered={...query,preparedMemberRows,preparedPersonRows};
        return client.request('/'+operation,signal,operation==='lookup'?{...args,query:filtered}:filtered);
      }
    }
    const measureBoot=operation==='info'&&!bootPerfReported;
    const bootStarted=measureBoot?nowMs():0;
    if(measureBoot)bootInfoPending=true;
    try{
      if(browse) {
        const answer=await browse.lookup(operation,args,signal);
        if(answer) {
          if(measureBoot)reportColdBootPerf('browse-cache',bootStarted,answer.value?.releaseId);
          return answer.value;
        }
      }
      const result=await client.request('/'+operation,signal,args);
      if(measureBoot)reportColdBootPerf('archive-worker',bootStarted,result?.releaseId);
      return result;
    }finally{
      if(measureBoot)bootInfoPending=false;
    }
  }
  return {
    ...client,
    profiles,
    dispose(){lifetime.abort();browse?.dispose();client.dispose();},
    pinRelease,
    get releaseId(){return releaseId;},
    request,
    openDocument:(indexOrKey:number|string,signal?:AbortSignal)=>
      request('openDocument',typeof indexOrKey==='string'&&!/^\d+$/.test(indexOrKey)?{key:indexOrKey}:{index:Number(indexOrKey)},signal),
    getMeeting:(chamberOrEventId:any,maybeEventId?:any,signal?:AbortSignal)=>{
      const actualSignal=maybeEventId instanceof AbortSignal?maybeEventId:signal;
      const hasChamber=maybeEventId!==undefined&&!(maybeEventId instanceof AbortSignal);
      return request('meeting',hasChamber?{chamber:chamberOrEventId,eventId:maybeEventId}:{eventId:chamberOrEventId},actualSignal);
    },
    getCommittee:(committeeKey:string,options:any={},signal?:AbortSignal)=>
      request('committee',{...options,committeeKey},signal),
    getWitness:(witnessKey:string,signal?:AbortSignal)=>
      request('witness',{witnessKey},signal),
    getPerson:(personKey:string,signal?:AbortSignal)=>
      request('person',{personKey},signal),
    getOrganization:(orgId:string,signal?:AbortSignal)=>
      request('organization',{orgId},signal),
    getMember:(bioguideId:string,signal?:AbortSignal)=>
      request('member',{bioguideId},signal),
    getSubject:(subjectKey:string,signal?:AbortSignal)=>
      request('subject',{subjectKey},signal),
    getBill:(subjectKey:string,signal?:AbortSignal)=>
      request('bill',{subjectKey},signal),
    getNomination:(subjectKey:string,signal?:AbortSignal)=>
      request('nomination',{subjectKey},signal),
    listEntities:(kind:string,options:any={},signal?:AbortSignal)=>
      request('entities',{...options,kind},signal),
    accountability:(options:any={},signal?:AbortSignal)=>
      request('accountability',options,signal),
    topOrganizations:(options:any={},signal?:AbortSignal)=>
      request('topOrganizations',options,signal),
  };
}

import {createWorkerClient} from './client.ts';
export function createArchiveClient(pointerUrl:string,rawBase:string,onReload:()=>void){
  let releaseId:string|undefined;
  function pinRelease(id:string) {
    if (!/^[a-f0-9]{64}$/.test(id)) throw new Error('The archive did not identify its release.');
    if (releaseId && id !== releaseId) throw new Error('The archive release changed. Reload this page.');
    releaseId = id;
  }
  const client=createWorkerClient({context:()=>({pointerUrl,rawBase,releaseId}),
    unavailableMessage:'The archive stopped loading. Try again or reload this page.',
    createWorker(){const worker=new Worker(new URL('./archive-worker.ts',import.meta.url),{type:'module'});worker.addEventListener('message',({data})=>{if(data.event==='reload')onReload();});return worker;},
    validate(_url,data){pinRelease(data.releaseId);}});
  const request=(operation:string,args:any={},signal?:AbortSignal)=>client.request('/'+operation,signal,args);
  return {
    ...client,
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

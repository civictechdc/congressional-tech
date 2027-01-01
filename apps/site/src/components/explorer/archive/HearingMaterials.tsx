import {createContext,useContext,useEffect,useState} from 'react';
import {ExplorerLink} from './ExplorerLink.tsx';
import {PublicLink} from './ArchiveRows.tsx';
import {WitnessDocumentList} from './HearingDocuments.tsx';
import {hearingMedia} from './hearing-resources.ts';
import {eventId,publicationId,publications,uniqueDocuments,type Publication} from './hearing-timeline.ts';

type Reader = {getMeeting:(id:string,signal:AbortSignal)=>Promise<any>;select:(row:number)=>void};
export const HearingReader=createContext<Reader|null>(null);

export function PublicationLinks({groups,onSelect,linkedPackage}:{
  groups:Publication[]; onSelect?:(row:number)=>void; linkedPackage?:string;
}) {
  return <>{groups.map(({id,copies},i)=>{
    const suffix=groups.length>1?' '+(i+1):'';
    return <div key={id} className="archive-publication">
      {id!==linkedPackage && <PublicLink url={'https://www.govinfo.gov/app/details/'+id}>Read published record{suffix}</PublicLink>}
      {onSelect && copies.map((copy,index)=><button key={copy.list_row} type="button"
        className="explorer-text-button" title={copy.filename||id}
        aria-label={'Open archived copy of '+id+(copies.length>1?' · '+(index+1):'')}
        onClick={()=>onSelect(copy.list_row)}>Open archived copy{copies.length>1?' '+(index+1):''}</button>)}
    </div>;
  })}</>;
}

// Use the event's explicit witness files. A document credited to multiple
// people stays in the shared list, so it is never attributed to the first one.
function EventFiles({meeting,docs,select}:{meeting:any;docs:any[];select:Reader['select']}) {
  const byRow=new Map<number,Map<string,any>>();
  for (const witness of meeting.witnesses??[]) {
    const key=witness.person_key || witness.witness_key;
    if (!key || !witness.name) continue;
    for (const doc of witness.documents??[]) {
      const owners=byRow.get(doc.list_row) ?? new Map();
      owners.set(key,witness);
      byRow.set(doc.list_row,owners);
    }
  }
  const groups=new Map<string,{witness?:any;files:any[]}>();
  for (const doc of docs) {
    const owners=byRow.get(doc.list_row);
    const witness=owners?.size===1 ? owners.values().next().value : undefined;
    const key=witness?.person_key || witness?.witness_key || '';
    const group=groups.get(key) ?? {witness,files:[]};
    group.files.push(doc);
    groups.set(key,group);
  }
  return <>{[...groups].map(([key,{witness,files}])=><div key={key}>
    {witness && <strong><ExplorerLink tab="witnesses" field={witness.person_key?'person':'witness'} value={key}>{witness.name}</ExplorerLink></strong>}
    <WitnessDocumentList documents={files} label={witness?.name || 'Documents from this hearing'}
      context={witness?.name} hearingDay={meeting.meeting_date?.slice(0,10)} onSelect={select}/>
  </div>)}</>;
}

// Read each linked event only on demand. A hearing's other files
// belong to the event, not to the individual whose profile is open.
function MoreMaterials({event,peer,reader,exclude,known,showVideos,shownPrints}:{
  event:string;peer?:string;reader:Reader;exclude:Set<number>;known:boolean;showVideos:boolean;shownPrints:Set<string>;
}) {
  const [expanded,setExpanded]=useState(false);
  const [meeting,setMeeting]=useState<any>();
  const [failed,setFailed]=useState(false);
  const read=reader.getMeeting;
  useEffect(()=>{
    if (!expanded || meeting || failed) return;
    const controller=new AbortController();
    const ids=peer ? [event,peer] : [event];
    Promise.all(ids.map(id=>read(id,controller.signal))).then(values=>{
      if (controller.signal.aborted) return;
      if (values.some((v,i)=>!v || eventId(v)!==ids[i])) setFailed(true);
      else setMeeting(peer ? {...values[0],documents:values.flatMap(v=>v.documents??[]),
        witnesses:values.flatMap(v=>v.witnesses??[]),transcripts:values.flatMap(v=>v.transcripts??[])} : values[0]);
    },()=>{if (!controller.signal.aborted) setFailed(true);});
    return ()=>controller.abort();
  },[event,peer,expanded,read,meeting,failed]);
  const files=uniqueDocuments([...(meeting?.documents??[]),...(meeting?.witnesses??[]).flatMap((w:any)=>w.documents??[])])
    .filter(doc=>Number.isSafeInteger(doc.list_row)&&!exclude.has(doc.list_row));
  const docs=files.filter(doc=>!publicationId(doc));
  const prints=publications(files,(meeting?.transcripts??[]).filter((t:any)=>!exclude.has(t.list_row)))
    .filter(group=>!shownPrints.has(group.id));
  const players=showVideos&&meeting ? hearingMedia(meeting).players.filter(p=>p.url) : [];
  return <details onToggle={e=>setExpanded(e.currentTarget.open)} className="archive-more-materials">
    <summary>{known?'More hearing documents':'Hearing materials'}</summary>
    {failed ? <p role="alert">Couldn’t load this hearing’s materials. <button type="button" onClick={()=>setFailed(false)}>Retry</button></p> :
      !meeting ? expanded && <p role="status">Loading hearing materials…</p> : <>
        <PublicationLinks groups={prints} onSelect={reader.select}/>
        {players.map(p=><PublicLink key={p.url} url={p.url} actionName="play_video">{p.label}</PublicLink>)}
        <EventFiles meeting={meeting} docs={docs} select={reader.select}/>
        {!docs.length && !prints.length && !players.length && <p>No additional archived materials for this hearing.</p>}
      </>}
  </details>;
}

export function HearingMaterials({listing,event,documents=[],onSelect,linkedPackage,currentRow}:{
  listing:any;event:string;documents?:any[];currentRow?:number;onSelect?:(row:number)=>void;linkedPackage?:string;
}) {
  const reader=useContext(HearingReader);
  const materials=listing?.materials;
  const players=hearingMedia(materials ? {videos:materials.videos?.map((url:string)=>({url}))} : listing??{}).players.filter(p=>p.url);
  const groups=publications(documents,materials?.prints ?? listing?.transcripts)
    .map(group=>({...group,copies:group.copies.filter(copy=>copy.list_row!==currentRow)}))
    .filter(group=>group.id!==linkedPackage || group.copies.length);
  const rows=new Set<number>(documents.filter(d=>Number.isSafeInteger(d.list_row)&&!publicationId(d)).map(d=>d.list_row));
  const more=reader && event && (!materials || materials.files>rows.size);
  const peer=materials?.cohosts?.find((id:string)=>id!==event);
  if (!more && !players.length && !groups.length && !peer) return null;
  return <div className="archive-materials" data-hearing-materials={event}>
    <PublicationLinks groups={groups} onSelect={onSelect??reader?.select} linkedPackage={linkedPackage}/>
    {players.map(p=><PublicLink key={p.url} url={p.url} actionName="play_video">{p.label}</PublicLink>)}
    {peer && <ExplorerLink tab="hearings" field="hearing" value={peer}>Joint hearing · other committee’s listing</ExplorerLink>}
    {more && <MoreMaterials key={event} reader={reader} event={event} peer={peer} known={Boolean(materials)}
      exclude={new Set(documents.map(d=>d.list_row))} showVideos={!players.length} shownPrints={new Set([linkedPackage??'',...groups.map(group=>group.id)])}/>}
  </div>;
}

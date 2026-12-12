import {normalizePersonKey} from '../reader/witness-labels.ts';
import {decodePersonDocuments,pagePersonDocuments,supportsPersonSearch} from '../reader/person-document-search.ts';

type Ref = [string,number];
type Ranges = [string|number,Ref][];
type Root = {schema:2;release_id:string;entityCounts:Record<string,number>;
  personSearch?:{maxCaptured:number;groups:Record<string,Ref>};includesRetired?:boolean;entities?:Record<string,Ref>;rowsPerDirectory:number; people:Record<string,Ref>; links:Record<string,Ref>; rows:Ref[]};
const keyPattern=/^(?:[a-f0-9]{16}|[A-Z][0-9]{6})$/;
const docKey=/^[0-9a-f]{16}$/;
const digest=/^[0-9a-f]{64}$/;
const object=(v:any)=>v!==null && typeof v==='object' && !Array.isArray(v);
function check(ok:unknown,reason:string):asserts ok { if (!ok) throw new Error(reason); }

export function openPublishedRecords(root:Root,releaseId:string,read:(digest:string,size:number,signal:AbortSignal)=>Promise<any>,
  restoreDates:(row:any)=>void) {
  check(root?.schema===2 && root.release_id===releaseId && object(root.people) && object(root.links) &&
    Array.isArray(root.rows) && object(root.entityCounts) && Number.isSafeInteger(root.entityCounts.list) &&
    root.entityCounts.list>=0 && Number.isSafeInteger(root.rowsPerDirectory) && root.rowsPerDirectory>0 &&
    root.rows.length===Math.ceil(root.entityCounts.list/root.rowsPerDirectory),'Invalid archive record index.');
  // Keep only completed immutable directories. A cancelled or failed request is always retryable.
  const directories=new Map<string,any>();
  async function fetchRef(ref:Ref,signal:AbortSignal,cache=false){
    check(Array.isArray(ref) && digest.test(ref[0]) && Number.isSafeInteger(ref[1]) &&
      ref[1]>0 && ref[1]<=16*1024*1024,'Invalid archive record reference.');
    if(cache&&directories.has(ref[0])) return directories.get(ref[0]);
    const result=await read(ref[0],ref[1],signal);
    signal.throwIfAborted();
    if(cache){
      if(directories.size>=12) directories.delete(directories.keys().next().value!);
      directories.set(ref[0],result);
    }
    return result;
  }

  async function ranged(ref:Ref,key:number|string,signal:AbortSignal) {
    const ranges:Ranges=await fetchRef(ref,signal,true);
    check(Array.isArray(ranges) && ranges.length && ranges.every((pair,i)=>Array.isArray(pair) &&
      pair.length===2 && typeof pair[0]===typeof key && (!i||ranges[i-1][0]<pair[0])),
      'Invalid archive record ranges.');
    // Each bounded directory holds one entry per response block, sorted by its first key.
    const match=ranges.findLast(([start])=>start<=key);
    if(!match) return null;
    const records=await fetchRef(match[1],signal);
    check(object(records),'Invalid archive record block.');
    return Object.hasOwn(records,key)?records[key]:null;
  }
  async function personRecord(key:string,signal:AbortSignal){
    const ref=root.people[key.slice(-2)];
    return ref ? ranged(ref,key,signal):null;
  }
  async function document(args:{key?:string;index?:number},signal:AbortSignal){
    let row=args.index;
    let redirectedFrom:string|undefined;
    if(args.key){
      const key=args.key.toLowerCase();
      if(!docKey.test(key)) return null;
      const ref=root.links[key.slice(-2)];
      if(!ref) {
        if(root.includesRetired)throw new Error('This document was not found in the archive.');
        return null;
      }
      const keys=await fetchRef(ref,signal,true);
      check(object(keys),'Invalid archive document key index.');
      if(!Object.hasOwn(keys,key)){
        if(root.includesRetired)throw new Error('This document was not found in the archive.');
        return null;
      }
      const found=keys[key];
      if(object(found)){
        if(found.removed){
          const gone=found.removed;
          check(gone.key===key && gone.successor===null && Array.isArray(gone.versions) && Array.isArray(gone.versionItems),
            'Invalid removed archive document.');
          return {value:{removed:gone}};
        }
        check(Number.isSafeInteger(found.redirect) && found.redirect>=0 && found.redirect<root.entityCounts.list,'Invalid retired document successor.');
        row=found.redirect;redirectedFrom=key;
      }else{
        check(Number.isSafeInteger(found) && found>=0 && found<root.entityCounts.list,'Invalid archive document row.');
        row=found;
      }
    }
    if(row===undefined||!Number.isSafeInteger(row)||row<0||row>=root.entityCounts.list)return null;
    const result=await ranged(root.rows[Math.floor(row/root.rowsPerDirectory)],row,signal);
    check(object(result)&& result.entry?.document?.list_row===row && docKey.test(result.entry.detail?.link_key) &&
      result.entry.releaseId===releaseId && Array.isArray(result.entry.sources) && Array.isArray(result.entry.recoveries) &&
      Array.isArray(result.versions) && Array.isArray(result.meetings),'Invalid published archive document.');
    restoreDates(result.entry.document);
    for(const version of result.versions) restoreDates(version);
    // The page and older clients use both names for this collection.
    result.meetingDetails=result.meetings;
    if(redirectedFrom)result.redirectedFrom=redirectedFrom;
    return {value:result};
  }
  async function person(key:string,signal:AbortSignal){
    const common={releaseId,entityCounts:root.entityCounts,committees:[],loadDocument:()=>undefined};
    let record=keyPattern.test(key)?await personRecord(key,signal):null;
    if(record===null) return {...common,person:null};
    let canonical=key;
    if(record.status==='redirected'){
      canonical=record.target;
      check(keyPattern.test(canonical),'Invalid witness successor.');
      record=await personRecord(canonical,signal);
      check(record?.status==='active','Missing witness successor.');
    }
    if(record.status==='unresolved'||record.status==='ambiguous'){
      if(record.status==='ambiguous')check(Array.isArray(record.candidates)&&record.candidates.length>1&&record.candidates.every((k:string)=>keyPattern.test(k)),
        'Invalid witness candidates.');
      return {...common,person:{person_key:key,retired:{...record,key}}};
    }
    const person=record.person;
    check(record.status==='active' && person?.person_key===canonical && Array.isArray(person.appearances) &&
      Array.isArray(person.documents) && Array.isArray(record.committees),'Invalid published witness.');
    const rows=new Map<string,number>();
    for(const doc of person.documents){
      check(docKey.test(doc.link_key)&&Number.isSafeInteger(doc.list_row)&&doc.list_row>=0&&doc.list_row<root.entityCounts.list&&!rows.has(doc.link_key),
        'Invalid witness document reference.');
      rows.set(doc.link_key,doc.list_row);
      restoreDates(doc);
    }
    person.hearings=person.appearances;
    if(canonical!==key) person.redirected_from=key;
    return {...common,person,committees:record.committees,loadDocument(key:string,signal:AbortSignal){
      const index=rows.get(key);
      if(index===undefined) return undefined;
      return document({index},signal).then(result=>{
        check(result?.value?.entry?.detail?.link_key===key,'Witness document key mismatch.');return result.value;
      });
    }};
  }
  // Person search and member cards have different rules. Cache their row numbers separately.
  let lastPerson: {key:string; rows:number[]} | undefined;
  let lastMember: {key:string; rows:number[]} | undefined;
  async function entity(operation:string,args:Record<string,any>,signal:AbortSignal){
    if(operation==='search'||operation==='personRows'){
      const index=root.personSearch;
      if(!index || (operation==='search' && !supportsPersonSearch(args)))return null;
      const key=normalizePersonKey(args.person);
      if(!keyPattern.test(key))return null;
      if(operation==='personRows' && lastPerson?.key===key)return {value:lastPerson.rows};
      const ref=index.groups[key.slice(-2)];
      if(!ref)return null;
      const encoded=await ranged(ref,key,signal);
      if(encoded===null)return null;
      const docs=decodePersonDocuments(encoded,root.entityCounts.list);
      lastPerson={key,rows:docs.map(doc=>doc.list_row)};
      return operation==='personRows' ? {value:lastPerson.rows} : pagePersonDocuments(args,index.maxCaptured,docs);
    }
    const memberRows=operation==='memberRows';
    let kind=memberRows?'member':operation;
    const key=String(args.eventId??args.event_id??args.committeeKey??args.committee_key??
      args.bioguideId??args.bioguide_id??args.orgId??args.org_id??args.subjectKey??args.subject_key??
      args.bill_id??args.nomination_id??args.witnessKey??args.witness_key??args.key??'').trim().toLowerCase();
    if(!key || !root.entities || args.date || args.congress) return null;
    if(memberRows && lastMember?.key===key)return {value:lastMember.rows};
    if(kind==='subject')kind=/^(?:\d+-)?pn[- ]?\d/i.test(key)?'nomination':'bill';
    if(!Object.hasOwn(root.entities,kind))return null;
    const directories=await fetchRef(root.entities[kind],signal,true);
    check(object(directories),'Invalid archive entity directory.');
    const directory=directories[key.slice(-2)];
    if(!directory) return null;
    const value=await ranged(directory,key,signal);
    if(!value)return null;
    const id=value.event_id && kind==='meeting' ? value.event_id :
      ({committee:value.committee_key,member:value.bioguide_id,organization:value.org_id,
        witness:value.witness_key,bill:value.bill_id,nomination:value.nomination_id} as Record<string,any>)[kind];
    check(String(id??'').toLowerCase()===key,'Invalid published entity key.');
    if(kind==='meeting' && args.chamber && String(args.chamber).toLowerCase()!==String(value.chamber).toLowerCase())return null;
    if(kind==='organization')value.hearings=value.appearances;
    const restore=(rows:any[])=>{for(const doc of rows??[])restoreDates(doc);};
    restore(value.documents);
    if(kind==='member' && (value.preparedHearings==='verified'||value.preparedHearings==='partial')){
      check(Array.isArray(value.documents) && Array.isArray(value.list_rows) && value.list_rows.length===value.documents.length &&
        value.list_rows.every((row:number,i:number)=>Number.isSafeInteger(row) && row>=0 &&
          row<root.entityCounts.list && row===value.documents[i]?.list_row),'Invalid reviewed member documents.');
      lastMember={key,rows:value.list_rows.slice()};
      if(memberRows)return {value:lastMember.rows};
    }else if(memberRows)return null;
    if(kind==='meeting')for(const witness of value.witnesses??[])restore(witness.documents);
    return {value};
  }
  return {person,document,entity};
}

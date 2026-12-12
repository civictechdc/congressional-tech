import {openPublishedRecords} from './published-records.ts';
import {withVerifiedBytes} from '../reader/startup.ts';

type Asset = {path:string; sha256:string; size:number};
type Entry = {status:'active'; asset:Asset} | {status:'redirected'; target:string} |
  {status:'ambiguous'; candidates:string[]} | {status:'unknown'|'unresolved'};
type Root = {release_id:string; entries:Record<string,Entry>; entityCounts:Record<string,number>};
export type PilotProfile = {
  releaseId:string; person:any; committees:any[]; entityCounts:Record<string,number>;
  loadDocument:(key:string, signal:AbortSignal)=>Promise<any> | undefined;
};

const digest = /^[a-f0-9]{64}$/;
const docKey = /^[a-f0-9]{16}$/;
const personKey = /^(?:[a-f0-9]{16}|[A-Z][0-9]{6})$/;
export const canonicalWitnessPilotKey = (value:string) => /^[a-z]\d{6}$/i.test(value) ? value.toUpperCase() : value.toLowerCase();
const isObject = (value:unknown):value is Record<string,any> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

function check(ok:unknown, message:string):asserts ok {
  if (!ok) throw new Error(message);
}

export function witnessPilotScope(raw:string|undefined):string[] {
  if (!raw?.trim()) return [];
  if (raw.trim()==='*') return ['*'];
  const keys=raw.split(',').map(key=>canonicalWitnessPilotKey(key.trim()));
  check(keys.every(key=>personKey.test(key)) && new Set(keys).size===keys.length,
    'PUBLIC_WITNESS_PILOT_KEYS must contain distinct scoped person keys.');
  return keys;
}

function validHeader(value:any, releaseId:string) {
  check(isObject(value) && value.schema === 1 && value.release_id === releaseId,
    'The witness data does not match the selected archive release.');
}

// The Parquet list reader exposes dates as Date objects to the presentation code.
function restoreDocumentDates(doc:Record<string,any>) {
  for (const name of ['document_date','first_captured']) {
    const value = doc[name];
    if (value == null) continue;
    const date = new Date(value);
    check(typeof value==='string' && Number.isFinite(date.getTime()) && date.toISOString()===value,
      'Invalid witness document date.');
    doc[name] = date;
  }
}

/** One instance per page. Only verified, immutable lookup metadata is retained. */
export function createWitnessPilotReader(selectorUrl:string, pointerUrl:string, fetcher:typeof fetch=fetch, archiveScope=false, selectorReleaseId?:string) {
  const selector = new URL(selectorUrl);
  check(!selector.username && !selector.password && !selector.search && !selector.hash &&
    (selector.protocol === 'https:' || (selector.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(selector.hostname))),
    'Invalid witness preview URL.');
  if(selectorReleaseId!==undefined)check(digest.test(selectorReleaseId),'Invalid pinned witness release.');
  let root:Root | undefined;
  let legacy=false;
  let records:ReturnType<typeof openPublishedRecords>|undefined;

  async function json(url:string, signal:AbortSignal) {
    const deadline=AbortSignal.any([signal,AbortSignal.timeout(30_000)]);
    const response = await fetcher(url,{signal:deadline, cache:'no-store', redirect:'error'});
    check(response.ok, 'Could not read the witness release selection.');
    return response.json();
  }

  async function asset(ref:Asset, signal:AbortSignal, maxBytes=4*1024*1024) {
    check(isObject(ref) && digest.test(ref.sha256) && ref.path === `objects/${ref.sha256}.json`,
      'Invalid witness asset reference.');
    const url = new URL(ref.path,selector).href;
    const bytes = await withVerifiedBytes({maxBytes, deadlineMs:30_000},'Witness asset',
      read => read((input:RequestInfo | URL,init:RequestInit)=>fetcher(input,{...init,redirect:'error'}),url,ref.sha256,ref.size,'witness data'),signal);
    return JSON.parse(new TextDecoder().decode(bytes));
  }

  async function selectedRoot(expected:string|undefined, signal:AbortSignal):Promise<Root> {
    if (!root) {
      const [pointer,choice] = await Promise.all([
        expected ? Promise.resolve({release_id:expected}) : json(pointerUrl,signal),
        json(selector.href,signal),
      ]);
      check(isObject(pointer) && digest.test(pointer.release_id), 'Invalid archive release selection.');
      validHeader(choice,pointer.release_id);
      if (choice.scope==='legacy') {
        check(!Object.hasOwn(choice,'root'),'Unexpected lookup index on a legacy selection.');
        signal.throwIfAborted();
        legacy=true;
        root={release_id:pointer.release_id,entries:{},entityCounts:{}};
        return root;
      }
      if (choice.scope==='archive') {
        const published=await asset(choice.root,signal);
        records=openPublishedRecords(published,pointer.release_id,(sha256,size,signal)=>
          asset({sha256,size,path:'objects/'+sha256+'.json'},signal,16*1024*1024),restoreDocumentDates);
        root={release_id:pointer.release_id,entries:{},entityCounts:published.entityCounts};
        return root;
      }
      check(choice.scope === 'pilot', 'Invalid witness preview selection.');
      const selected = await asset(choice.root,signal);
      validHeader(selected,pointer.release_id);
      check(isObject(selected.entries) && isObject(selected.entityCounts) &&
        Number.isSafeInteger(selected.entityCounts.list) && selected.entityCounts.list >= 0 &&
        Object.values(selected.entityCounts).every(v=>typeof v==='number' && Number.isSafeInteger(v) && v>=0),
        'Invalid witness profile index.');
      signal.throwIfAborted();
      root = selected;
    }
    check(!expected || root!.release_id === expected,'The selected archive release changed. Reload this page.');
    return root!;
  }

  async function select(expected:string|undefined,signal:AbortSignal,pinRelease?: (id:string)=>void) {
    signal.throwIfAborted();
    if(selectorReleaseId!==undefined){
      // A document deep link can arrive before the workspace has selected its archive.
      expected??=root?.release_id??(await json(pointerUrl,signal))?.release_id;
      signal.throwIfAborted();
      check(typeof expected==='string'&&digest.test(expected),'Invalid archive release selection.');
      if(expected!==selectorReleaseId){
        pinRelease?.(expected);
        return null;
      }
    }
    const selected=await selectedRoot(expected,signal);
    signal.throwIfAborted();
    pinRelease?.(selected.release_id);
    return selected;
  }

  async function lookup(rawKey:string, expected:string|undefined, signal:AbortSignal, pinRelease?:(id:string)=>void):Promise<PilotProfile|null> {
    const selected=await select(expected,signal,pinRelease);
    if(!selected)return null;
    const key = canonicalWitnessPilotKey(rawKey);
    if (legacy) return null;
    if (records) return records.person(key,signal);
    if(archiveScope && !Object.hasOwn(selected.entries,key)) return null;
    check(Object.hasOwn(selected.entries,key),'The witness profile index is missing a scoped key.');
    let record = selected.entries[key];
    const releaseId = selected.release_id;
    const common = {releaseId,entityCounts:selected.entityCounts};
    const empty = {...common,committees:[],loadDocument:()=>undefined};
    let canonical = key;
    check(isObject(record),'Invalid witness key disposition.');
    if (record.status === 'redirected') {
      canonical = record.target;
      check(personKey.test(canonical) && Object.hasOwn(selected.entries,canonical), 'Missing witness successor.');
      record = selected.entries[canonical];
      check(record?.status === 'active','Invalid witness successor.');
    }
    if (record.status === 'unknown') return {...empty,person:null};
    if (record.status === 'unresolved' || record.status === 'ambiguous') {
      if (record.status === 'ambiguous') check(Array.isArray(record.candidates) && record.candidates.length>1 &&
        record.candidates.every(k=>personKey.test(k)), 'Invalid witness candidates.');
      return {...empty,person:{person_key:key,retired:{...record,key}}};
    }
    check(record.status === 'active','Unknown witness key disposition.');
    const profile = await asset(record.asset,signal);
    validHeader(profile,releaseId);
    const person = profile.person;
    check(isObject(person) && person.person_key === canonical && Array.isArray(person.appearances) &&
      Array.isArray(person.documents) && Array.isArray(profile.committees) && isObject(profile.document_assets),
      'Invalid witness profile.');
    const keys = new Map<string,number>();
    const rows = new Set<number>();
    for (const doc of person.documents) {
      check(isObject(doc) && Number.isSafeInteger(doc.list_row) && doc.list_row>=0 && typeof doc.link_key==='string' && docKey.test(doc.link_key) &&
        !keys.has(doc.link_key) && !rows.has(doc.list_row), 'Invalid witness document reference.');
      restoreDocumentDates(doc);
      keys.set(doc.link_key,doc.list_row);
      rows.add(doc.list_row);
    }
    check(Object.keys(profile.document_assets).every(k=>keys.has(k)), 'Unexpected witness document asset.');
    return {...common,committees:profile.committees,person:canonical===key?person:{...person,redirected_from:key},
      loadDocument(key,signal) {
        if (!Object.hasOwn(profile.document_assets,key)) return undefined;
        return asset(profile.document_assets[key],signal).then(value=>{
          validHeader(value,releaseId);
          const entry = value.detail?.entry;
          check(value.key===key && entry?.releaseId===releaseId && entry.detail?.link_key===key &&
            entry.document?.list_row===keys.get(key) && Array.isArray(entry.sources) && Array.isArray(entry.recoveries),
            'Invalid witness document details.');
          restoreDocumentDates(entry.document);
          return value.detail;
        });
      }};
  }
  const document=async (args:{key?:string;index?:number},expected:string|undefined,signal:AbortSignal,pinRelease?:(releaseId:string)=>void)=>{
    if(!await select(expected,signal,pinRelease))return null;
    return records ? records.document(args,signal):null;
  };
  const entity=async (operation:string,args:Record<string,any>,expected:string|undefined,signal:AbortSignal,pinRelease?:(id:string)=>void)=>{
    if(!await select(expected,signal,pinRelease))return null;
    return records ? records.entity(operation,args,signal):null;
  };
  return Object.assign(lookup,{document:Object.assign(document,{entity})});
}

export function createPublishedDocumentReader(selectorUrl:string,pointerUrl:string,fetcher:typeof fetch=fetch){
  return createWitnessPilotReader(selectorUrl,pointerUrl,fetcher).document;
}

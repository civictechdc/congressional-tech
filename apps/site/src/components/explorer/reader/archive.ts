import {ArchiveReleaseChangedError} from './cache.ts';
/** The release reader is shared by the worker, site and publish canary. */
import {parquetMetadataAsync, parquetReadObjects} from 'hyparquet';
import {parquetReadColumn} from 'hyparquet/src/read.js';
import {compressors} from 'hyparquet-compressors';
import readerLimits from '../../../../../../model/registries/reader-limits.json' with {type:'json'};
import {awaitShared, byteCache, retainedBytes} from './cache.ts';
import {withVerifiedBytes} from './startup.ts';
import {rangeFile, type ByteRange} from './range-file.ts';
import {yieldToMessages, scanBatchRows} from './cooperative.ts';
import {createArchiveEntities} from './archive-entities.ts';
import {kindSynonymSets,withKindSynonyms} from './kind-synonyms.ts';

const hex = (value: Uint8Array) => [...value].map(v=>v.toString(16).padStart(2,'0')).join('');
const digest = async (value: Uint8Array<ArrayBuffer>) => hex(new Uint8Array(await crypto.subtle.digest('SHA-256', value)));
const utf8 = new TextEncoder();
const date = (value: any) => value instanceof Date ? value.toISOString().slice(0,10) : value == null ? null : String(value).slice(0,10);
const fields = (metadata: any) => {
  const names: string[] = []; let cursor=1;
  const skip=()=>{const item=metadata.schema[cursor++];for(let i=0;i<(item.num_children??0);i++)skip();};
  for(let i=0;i<metadata.schema[0].num_children;i++){names.push(metadata.schema[cursor].name);skip();}
  return names;
};
export const facetFields = ['document_kind','document_family','committee_keys','chambers','congress','format','saved_kind','meeting_keys'] as const;
// Cold profile links and directory rows must resolve identities from the same verified release bytes.
const verifiedIdentityFiles = new Set(['people.parquet', 'person_aliases.parquet', 'witness_key_map.parquet']);
const arrayFields = new Set(['document_kind','document_family','committee_keys','chambers','meeting_keys','measure_keys','bioguide_ids','witness_keys','version_keys']);

export function lookupUrl(value: string): string {
  const validated = new URL(value);
  if (!/^https?:$/.test(validated.protocol) || validated.username || validated.password) throw new Error('Enter a public HTTP or HTTPS address.');
  // WHATWG URL resolves dot segments and punycodes hosts; the fixed release key does neither.
  const match = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\/([^/?#]*)([^?#]*)(\?[^#]*)?(?:#.*)?$/.exec(value);
  if (!match || !match[2]) throw new Error('Enter an absolute public address.');
  const scheme = match[1].toLowerCase();
  let host = match[2].toLowerCase().replace(/^www\./, '');
  if (scheme === 'http') host = host.replace(/:80$/, '');
  if (scheme === 'https') host = host.replace(/:443$/, '');
  return host + match[3].replace(/\/$/, '') + (match[4] ?? '');
}

export function lookupAlias(value: string): string {
  return lookupUrl(value).replace(/ /g, '%20').replace(/%[0-9a-fA-F]{2}/g, triplet=>triplet.toUpperCase());
}

/** Keep decoded list columns, never a retained catalog of row objects. */
function column(values: Awaited<ReturnType<typeof parquetReadColumn>>, isArray: boolean) {
  if (isArray || values.some(value => typeof value === 'string')) {
    const dictionary: any[] = [null], lookup = new Map<any, number>([[null, 0]]);
    const code = (value: any) => { value ??= null; let id = lookup.get(value); if (id === undefined) { id = dictionary.length; dictionary.push(value); lookup.set(value, id); } return id; };
    if (isArray) {
      const offsets = new Uint32Array(values.length + 1); let length = 0;
      for (let i = 0; i < values.length; i++) { offsets[i] = length; length += (values[i] ?? []).length; } offsets[values.length] = length;
      const codes = new Uint32Array(length); let cursor = 0;
      for (const row of values) for (const value of row ?? []) codes[cursor++] = code(value);lookup.clear();
      return { get: (i: number) => Array.from(codes.subarray(offsets[i], offsets[i + 1]), id => dictionary[id]),
        matches: (i: number, wanted: any[]) => { for (let j = offsets[i]; j < offsets[i + 1]; j++) if (wanted.includes(dictionary[codes[j]])) return true; return false; },
        bytes: codes.byteLength + offsets.byteLength + retainedBytes(dictionary) };
    }
    const codes = Uint32Array.from(values, code);lookup.clear();
    return { get: (i: number) => dictionary[codes[i]], matches: (i: number, wanted: any[]) => wanted.includes(dictionary[codes[i]]), bytes: codes.byteLength + retainedBytes(dictionary) };
  }
  if(values.every(value=>typeof value==='boolean')){const codes=Uint8Array.from(values,Number);return {get:(i: number)=>Boolean(codes[i]),matches:(i: number,wanted:any[])=>wanted.includes(Boolean(codes[i])),bytes:codes.byteLength};}
  const dates = values.some(value => value instanceof Date);
  const packed = Float64Array.from(values, value => value == null ? NaN : Number(value));
  const get = (i: number) => Number.isNaN(packed[i]) ? null : dates ? new Date(packed[i]) : packed[i];
  return { get, packed, matches: (i: number, wanted: any[]) => { const v = get(i); return v != null && (wanted.includes(v) || wanted.includes(String(v))); }, bytes: packed.byteLength };
}

export async function openArchive(pointerUrl: string, options: any = {}) {
  const fetcher=options.fetcher??fetch, heapBytes=options.heapBytes??256*1024*1024;
  options.signal?.throwIfAborted();
  const metrics={rangeRequests:0,rangeBytes:0,decodedBytes:0,decodedPeak:0,listColumns:0,detailColumns:0};
  const retained={entries:new Map<string,ByteRange>(),bytes:0,maxBytes:options.indexBytes??32*1024*1024};
  const compressed=byteCache<ByteRange>(options.cacheBytes??48*1024*1024,options.cacheBytes??48*1024*1024);
  const pointer=async()=>{
    const response=await fetcher(pointerUrl,{cache:'no-store', signal:options.signal});
    if(!response.ok)throw new Error('Could not read the archive pointer.');
    const value=await response.json();
    if(!/^[a-f0-9]{64}$/.test(value.release_id))throw new Error('Invalid archive release identity.');
    return value;
  };
  const selected=options.releaseId ? {release_id:options.releaseId} : await pointer(), releaseId=selected.release_id;
  if(!/^[a-f0-9]{64}$/.test(releaseId))throw new Error('Invalid archive candidate identity.');
  const base=new URL(`releases/${releaseId}/`,pointerUrl);
  let pointerCheck: ReturnType<typeof pointer> | undefined, releaseChanged=false;
  const checkedMissingFiles=new Map<string, ReturnType<typeof pointer>>();
  const staleError=()=>new ArchiveReleaseChangedError('Archive release changed; reload the archive.');
  const immutableFetch=async(url: string,init: any={})=>{
    if(releaseChanged)throw staleError();
    const response=await fetcher(url,{...init,signal:options.signal && init.signal ? AbortSignal.any([options.signal,init.signal]) : options.signal??init.signal});
    if(response.status===404){
      const key=new URL(url).pathname;
      if(!checkedMissingFiles.has(key)){
        pointerCheck??=pointer().then(latest=>{
          if(latest.release_id!==releaseId){releaseChanged=true;options.reload?.(latest.release_id);}
          return latest;
        }).finally(()=>{pointerCheck=undefined;});
        checkedMissingFiles.set(key,pointerCheck);
      }
      await checkedMissingFiles.get(key);
      if(releaseChanged)throw staleError();
      throw new Error('Archive file not found.');
    }
    return response;
  };
  const response=await immutableFetch(new URL('manifest.json',base).href);
  if(!response.ok)throw new Error('Could not read the archive manifest.');
  const manifest=await response.json();
  if(!Array.isArray(manifest.files))throw new Error('Invalid archive manifest.');
  // v1 is the first release format. v0 is accepted only with the same required
  // columns; future revisions must add an explicit previous-version decoder.
  if(![0,1].includes(manifest.schema_version))throw new Error('Unsupported archive schema version.');
  const files=new Map<string,any>();
  for(const item of manifest.files){
    // The server's text index shares release identity, but is never loaded by
    // the browser. Permit only its exact asset name, not arbitrary SQLite files.
    if(!/^(?:(?:[a-z_]+|(?:detail|sources)-[0-9]{5})\.(?:parquet|json)|search_index\.sqlite)$/.test(item.name)||files.has(item.name)||!Number.isSafeInteger(item.size)||item.size<0||!Number.isSafeInteger(item.rows)||item.rows<0||!/^[a-f0-9]{64}$/.test(item.sha256))throw new Error('Invalid archive file descriptor.');
    if(item.shard!=null){
      const range=item.row_range;
      if(!['detail','sources'].includes(item.shard)||!new RegExp('^'+item.shard+'-[0-9]{5}[.]parquet$').test(item.name)||!Array.isArray(range)||range.length!==2||!range.every(Number.isSafeInteger)||range[0]<0||range[1]<=range[0]||range[1]-range[0]!==item.rows)throw new Error('Invalid archive shard range.');
    }else if(item.row_range!=null||/-[0-9]{5}[.]parquet$/.test(item.name))throw new Error('Invalid archive shard descriptor.');
    files.set(item.name,item);
  }
  const shards=new Map<string,any[]>();
  for(const descriptor of files.values())if(descriptor.shard){const group=shards.get(descriptor.shard)??[];group.push(descriptor);shards.set(descriptor.shard,group);}
  for(const [name,group] of shards){
    group.sort((a,b)=>a.row_range[0]-b.row_range[0]);let end=0;
    if(files.has(name+'.parquet'))throw new Error('Ambiguous archive shards.');
    for(const item of group){if(item.row_range[0]!==end)throw new Error('Archive shard ranges contain a gap or overlap.');end=item.row_range[1];}
  }
  for(const name of ['list.parquet','detail.parquet','links.parquet','urls.parquet','sources.parquet','recoveries.parquet','url_state.parquet','schema.json','capture_scope.json'])if(!files.has(name)&&!shards.has(name.replace('.parquet','')))throw new Error(`Required archive file is missing: ${name}`);
  const identity=[manifest.schema_version,manifest.files.map((f: any)=>[f.name,f.sha256,f.size,f.rows])];
  if(manifest.release_id!==releaseId||await digest(utf8.encode(JSON.stringify(identity)))!==releaseId)throw new Error('Archive release identity failed verification.');
  const verified=async(name: string)=>{
    const descriptor=files.get(name);if(!descriptor)throw new Error(`Archive file not found: ${name}`);
    return withVerifiedBytes({deadlineMs:30_000,maxBytes:heapBytes},'Archive bytes',
      read=>read(immutableFetch,new URL(name,base).href,descriptor.sha256,descriptor.size,name));
  };
  const tables=new Map<string,Promise<any>>();
  const verifiedTables=new Map<string,Promise<any>>();
  async function table(name: string, whole=false){
    // A whole-file request must verify the file even when a prior projection cached its range reader.
    const cache=whole||verifiedTables.has(name)?verifiedTables:tables;
    if(!cache.has(name)){const pending=(async()=>{
      const descriptor=files.get(name);if(!descriptor)throw new Error(`Archive file not found: ${name}`);
      let file,transport;
      if(whole){const bytes=await verified(name);file={byteLength:bytes.byteLength,slice:async(start: number,end: number)=>bytes.slice(start,end).buffer};}
      else {transport=rangeFile(new URL(name,base).href,descriptor.size,immutableFetch,compressed,metrics,retained);file=transport.file();}
      const metadata=await parquetMetadataAsync(file);
      if(transport){
        const ranges:number[][]=[];
        for(const group of metadata.row_groups)for(const leaf of group.columns){
          for(const prefix of ['offset_index','column_index'])if(leaf[prefix+'_offset']!=null&&leaf[prefix+'_length'])ranges.push([Number(leaf[prefix+'_offset']),Number(leaf[prefix+'_offset'])+leaf[prefix+'_length']]);
          const column=leaf.meta_data;
          if(column?.dictionary_page_offset!=null)ranges.push([Number(column.dictionary_page_offset),Number(column.data_page_offset)]);
        }
        transport.retain(ranges);
      }
      if(Number(metadata.num_rows)!==descriptor.rows)throw new Error('Archive row count failed verification.');
      return {file,metadata,names:fields(metadata)};
    })();cache.set(name,pending);pending.catch(()=>{if(cache.get(name)===pending)cache.delete(name);});}
    return cache.get(name);
  }
  const columns=new Map<string,any>();
  const count=files.get('list.parquet').rows;
  if(!count)throw new Error('The archive is empty.');
  if(shards.has('detail')&&shards.get('detail')!.at(-1).row_range[1]!==count)throw new Error('Archive detail shards do not cover the list.');
  let maxPlausibleDateEpoch=computeMaxPlausibleDateEpoch();
  let pendingList:Promise<void>|undefined;
  function loadDocumentList(){
    return pendingList??=decodeList().catch(error=>{pendingList=undefined;throw error;});
  }
  async function decodeList(){
    const list=await table('list.parquet',true);
    const decoded=new Map<string,any>();
    let bytes=0,peak=0;
    try{
      for(const name of ['filename','title','hidden','format','document_date','first_captured','date_kind','saved_kind',...arrayFields])if(!list.names.includes(name))throw new Error(`Archive list is missing ${name}.`);
      for(const name of list.names){
        const values=await parquetReadColumn({...list,columns:[name],compressors});
        if(values.length!==count)throw new Error('Archive column row count failed verification.');
        const packed=column(values,arrayFields.has(name));
        peak=Math.max(peak,bytes+packed.bytes+retainedBytes(values));
        if(peak>heapBytes)throw new Error('Archive list exceeds the configured heap budget.');
        bytes+=packed.bytes;
        decoded.set(name,packed);
      }
      let maxCapturedEpoch=0;
      for(const epoch of decoded.get('first_captured')?.packed??[])if(epoch>maxCapturedEpoch)maxCapturedEpoch=epoch;
      maxPlausibleDateEpoch=computeMaxPlausibleDateEpoch(Date.now(),maxCapturedEpoch);
      for(const [name,packed] of decoded)columns.set(name,packed);
      Object.assign(metrics,{decodedBytes:bytes,decodedPeak:peak,listColumns:columns.size});
    }finally{verifiedTables.delete('list.parquet');}
  }
  if(!options.deferDocumentList)await loadDocumentList();
  const value=(name: string,i: number)=>columns.get(name)?.get(i);
  const row=(i: number)=>Object.fromEntries([...columns].map(([name,col])=>[name,col.get(i)]).concat([['list_row',i]]));
  // Newer detail files repeat every list column; the packed list already holds them.
  const projection=(name: string,input: any)=>{
    if(name!=='detail.parquet')return {};
    const selected=detailProjection(input.names,[...columns.keys()]);
    metrics.detailColumns=selected.length;
    return {columns:selected};
  };
  async function read(name: string,start?: number,end?: number,filter?: any,only?: string[]){
    const requested=(input: any)=>only?{columns:only.filter(name=>input.names.includes(name))}:projection(name,input);
    const group=shards.get(name.replace('.parquet',''));
    if(group){
      if(start===undefined||end===undefined||filter)throw new Error('Archive shards require a row range.');
      if(start<0||end<start||end>group.at(-1).row_range[1])throw new Error('Invalid archive shard row range.');
      const ranges=group.filter(item=>item.row_range[0]<end&&item.row_range[1]>start);
      return (await Promise.all(ranges.map(async item=>{const input=await table(item.name);return parquetReadObjects({...input,...requested(input),compressors,rowStart:Math.max(start!,item.row_range[0])-item.row_range[0],rowEnd:Math.min(end!,item.row_range[1])-item.row_range[0],useOffsetIndex:true});}))).flat();
    }
    const input=await table(name,verifiedIdentityFiles.has(name));
    if(start!==undefined&&(start<0||end===undefined||end<start||end>Number(input.metadata.num_rows)))throw new Error('Invalid archive row range.');
    return parquetReadObjects({...input,...requested(input),compressors,rowStart:start,rowEnd:end,filter,useOffsetIndex:true,usePageIndex:Boolean(filter)});
  }
  const entities=new Map<string,Promise<any[]>>();
  const entity=(name: string, only?: string[])=>{
    if(!files.has(name+'.parquet'))return Promise.resolve([]);
    if(only){
      if(entities.has(name))return entities.get(name)!;
      // Directory identity and scope require the release digest, even for a narrow projection.
      return (async()=>{
        const input=await table(name+'.parquet',true);
        return parquetReadObjects({...input,columns:only.filter(col=>input.names.includes(col)),compressors});
      })();
    }
    if(!entities.has(name)){const pending=(async()=>{const input=await table(name+'.parquet',true);try{return await parquetReadObjects({...input,compressors});}finally{verifiedTables.delete(name+'.parquet');}})();entities.set(name,pending);pending.catch(()=>{if(entities.get(name)===pending)entities.delete(name);});}
    return entities.get(name)!;
  };
  const checkedRow=(index: number)=>{if(!Number.isSafeInteger(index)||index<0||index>=count)throw new Error('Invalid archive list row.');return row(index);};
  const captures=(a: any,b: any)=>(date(b.first_captured)??'').localeCompare(date(a.first_captured)??'')||a.list_row-b.list_row;
  const parseSearchText=(raw: any)=>{
    const text=String(raw??'').normalize('NFKC').toLowerCase().trim();
    if(!text)return {text:'',billSuffix:'',billCongress:'',codeSearch:false};
    const billMatch=/^(?:(\d{2,3})[\s/-]+)?(h\.?\s*r\.?|s\.?|h\.?\s*res\.?|s\.?\s*res\.?|h\.?\s*j\.?\s*res\.?|s\.?\s*j\.?\s*res\.?|h\.?\s*con\.?\s*res\.?|s\.?\s*con\.?\s*res\.?|p\.?\s*n\.?)[\s.-]*([0-9-]+)$/i.exec(text);
    const billType=billMatch?billMatch[2].replace(/[^a-z]/gi,'').toLowerCase():'';
    const billSuffix=billMatch?`-${billType}-${billMatch[3]}`:'';
    const billCongress=billMatch?.[1]??'';
    const codeSearch=Boolean(billSuffix||(/^[0-9a-z_-]+$/.test(text)&&/\d/.test(text)));
    return {text,billSuffix,billCongress,codeSearch};
  };
  const matches=(i: number,query: any,parsed: ReturnType<typeof parseSearchText>,allowedRows: Set<number>|null=null)=>{
    if(allowedRows!==null&&!allowedRows.has(i))return false;
    if(!query.includeHidden&&value('hidden',i))return false;
    if(parsed.text){
      const inLabel=`${value('filename',i)??''} ${value('title',i)??''}`.normalize('NFKC').toLowerCase().includes(parsed.text);
      if(!inLabel){
        let inCodes=false;
        if(parsed.codeSearch){
          const measures:string[]=value('measure_keys',i)??[];
          if(parsed.billSuffix){
            const target=parsed.billCongress?`${parsed.billCongress}${parsed.billSuffix}`:parsed.billSuffix;
            inCodes=measures.some(m=>parsed.billCongress?String(m).toLowerCase()===target:String(m).toLowerCase().endsWith(target));
          }
          if(!inCodes){
            inCodes=measures.some(m=>String(m).toLowerCase().includes(parsed.text))
              ||(value('meeting_keys',i)??[]).some((m:any)=>String(m).toLowerCase()===parsed.text)
              ||(value('committee_keys',i)??[]).some((c:any)=>String(c).toLowerCase()===parsed.text)
              ||(value('bioguide_ids',i)??[]).some((b:any)=>String(b).toLowerCase()===parsed.text)
              ||(value('witness_keys',i)??[]).some((w:any)=>String(w).toLowerCase().includes(parsed.text));
          }
        }
        if(!inCodes)return false;
      }
    }
    for(const [name,wanted] of Object.entries(query) as [string,any][]){
      if(columns.has(name)&&Array.isArray(wanted)&&wanted.length&&!columns.get(name).matches(i,wanted))return false;
    }
    return true;
  };
  const dateRank=(packed: Float64Array,i: number)=>rankDocumentDateEpoch(packed[i],maxPlausibleDateEpoch);
  const entry=async(index: number,signal?: AbortSignal)=>{
    signal?.throwIfAborted();
    if(!Number.isSafeInteger(index)||index<0||index>=count)throw new Error('Archive document not found.');
    if(!shards.has('sources')&&files.has('sources.parquet'))void table('sources.parquet').catch(()=>{});
    const [detail]=await awaitShared(read('detail.parquet',index,index+1),signal);
    if(!detail)throw new Error('Archive detail not found.');
    for(const name of ['src_start','src_len','rec_start','rec_len'])if(!Number.isSafeInteger(detail[name])||detail[name]<0)throw new Error('Invalid archive attachment range.');
    const [sources,recoveries]=await awaitShared(Promise.all([
      detail.src_len?read('sources.parquet',detail.src_start,detail.src_start+detail.src_len):[],
      detail.rec_len?read('recoveries.parquet',detail.rec_start,detail.rec_start+detail.rec_len):[]]),signal);
    if(sources.some(item=>item.list_row!==index)||recoveries.some(item=>item.list_row!==index))throw new Error('Archive attachment row failed verification.');
    const detailGroup=shards.get('detail');
    const matchingShard=detailGroup?.find((item: any)=>item.row_range[0]<=index&&index<item.row_range[1]);
    const detailShard=matchingShard?{name:matchingShard.name,rowStart:matchingShard.row_range[0]}:{name:'detail.parquet',rowStart:0};
    return {document:row(index),detail,sources,recoveries,detailShard};
  };
  const resolve=async(key: string)=>{
    if(!/^[a-f0-9]{16}$/.test(key))throw new Error('Invalid archive link key.');
    const binary=Uint8Array.from(key.match(/../g)!,v=>parseInt(v,16));
    const rows=await read('links.parquet',undefined,undefined,{link_key:{$eq:binary}});
    if(rows.length>1)throw new Error('Archive link key is not unique.');
    if(rows.length)checkedRow(rows[0].list_row);return rows[0]?.list_row??null;
  };
  // Data model §8.2, Retired keys: a key this release no longer publishes redirects to
  // its successor or carries a removal notice. A never-published key stays "not found".
  const hex=(value: any)=>value==null?null:Array.from(value as Uint8Array,(b:number)=>b.toString(16).padStart(2,'0')).join('');
  const retired=async(key: string)=>{
    if(!/^[a-f0-9]{16}$/.test(key))throw new Error('Invalid archive link key.');
    if(!files.has('retired_links.parquet'))return null;
    const binary=Uint8Array.from(key.match(/../g)!,v=>parseInt(v,16));
    const rows=await read('retired_links.parquet',undefined,undefined,{link_key:{$eq:binary}});
    if(rows.length>1)throw new Error('Retired archive link key is not unique.');
    if(!rows.length)return null;
    const [item]=rows;
    // Other editions at the old addresses are listed with a notice, never swapped in silently.
    const versions:string[]=Array.isArray(item.address_versions)?item.address_versions.map(hex).filter((v:string|null):v is string=>Boolean(v)):[];
    const resolvedEntries=await Promise.all(versions.map(async(vKey:string)=>{
      const idx=vKey?await resolve(vKey).catch(()=>null):null;
      return {key:vKey,doc:idx!==null?row(idx):null};
    }));
    const versionItems=formatRetiredVersions(resolvedEntries);
    return {key,successor:hex(item.successor_key),lastRelease:String(item.last_release_id),lastFilename:item.last_filename??null,versions,versionItems};
  };
  // A witness key an earlier body or capture context produced (witness_key_map.parquet):
  // one successor, several candidates with none chosen, or none. A name never maps.
  const witnessKeyMap=async(key: string)=>{
    if(!/^[a-f0-9]{16}$/.test(key)||!files.has('witness_key_map.parquet'))return null;
    const rows=await read('witness_key_map.parquet',undefined,undefined,{old_key:{$eq:key}});
    if(rows.length>1)throw new Error('Witness key map entry is not unique.');
    if(!rows.length)return null;
    const [item]=rows;
    return {key,status:String(item.status),successor:item.witness_key??null,basis:item.basis??null,
      candidates:Array.isArray(item.candidate_keys)?item.candidate_keys.map(String):[]};
  };
  const normalizePersonKey=(key: string)=>{
    const clean=String(key??'').trim();
    if(/^[a-z][0-9]{6}$/i.test(clean))return clean.toUpperCase();
    if(/^[0-9a-f]{16}$/i.test(clean))return clean.toLowerCase();
    return clean;
  };
  const personRecord=async(key: string)=>{
    const norm=normalizePersonKey(key);
    if(!norm||!files.has('people.parquet'))return null;
    const rows=await read('people.parquet',undefined,undefined,{person_key:{$eq:norm}});
    if(rows.length>1)throw new Error('Person key is not unique.');
    return rows[0]??null;
  };
  const personAlias=async(key: string)=>{
    const norm=normalizePersonKey(key);
    if(!norm||!files.has('person_aliases.parquet'))return null;
    const rows=await read('person_aliases.parquet',undefined,undefined,{old_person_key:{$eq:norm}});
    if(rows.length>1)throw new Error('Person alias entry is not unique.');
    if(!rows.length)return null;
    const [item]=rows;
    return {key:norm,status:String(item.status),successor:item.person_key??null,kind:item.kind??null,
      decision_id:item.decision_id??null,last_release_id:item.last_release_id??null,
      candidates:Array.isArray(item.candidate_keys)?item.candidate_keys.map(String):[]};
  };
  const normalizeOrgId=(key: string)=>{
    const clean=String(key??'').trim();
    return /^[0-9a-f]{16}$/i.test(clean)?clean.toLowerCase():clean;
  };
  const orgRecord=async(key: string)=>{
    const norm=normalizeOrgId(key);
    if(!norm||!files.has('organizations.parquet'))return null;
    const rows=await read('organizations.parquet',undefined,undefined,{org_id:{$eq:norm}});
    if(rows.length>1)throw new Error('Organization key is not unique.');
    return rows[0]??null;
  };
  const orgRedirect=async(key: string)=>{
    const norm=normalizeOrgId(key);
    if(!norm||!files.has('organization_redirects.parquet'))return null;
    const rows=await read('organization_redirects.parquet',undefined,undefined,{old_org_id:{$eq:norm}});
    if(!rows.length)return null;
    rows.sort((a:any,b:any)=>String(b.release??'').localeCompare(String(a.release??'')));
    const [item]=rows;
    return {old_org_id:norm,org_id:item.org_id?normalizeOrgId(String(item.org_id)):null,
      event:item.event?String(item.event):null,release:item.release?String(item.release):null};
  };
  const orgChildren=async(parentId: string)=>{
    const norm=normalizeOrgId(parentId);
    if(!norm||!files.has('organizations.parquet'))return [];
    return read('organizations.parquet',undefined,undefined,{parent_org_id:{$eq:norm}});
  };
  const orgExternalIds=async(orgId: string)=>{
    const norm=normalizeOrgId(orgId);
    if(!norm||!files.has('organization_ids.parquet'))return [];
    return read('organization_ids.parquet',undefined,undefined,{org_id:{$eq:norm}});
  };
  const witnessOrgsByWitness=async(witnessKeys: string[])=>{
    if(!files.has('witness_organizations.parquet'))return [];
    const keys=[...new Set(witnessKeys.map(k=>String(k??'').trim().toLowerCase()).filter(Boolean))];
    if(!keys.length)return [];
    const filter=keys.length===1?{witness_key:{$eq:keys[0]}}:{witness_key:{$in:keys}};
    return read('witness_organizations.parquet',undefined,undefined,filter);
  };
  const witnessOrgsByOrg=async(orgId: string)=>{
    const norm=normalizeOrgId(orgId);
    if(!norm||!files.has('witness_organizations.parquet'))return [];
    return read('witness_organizations.parquet',undefined,undefined,{org_id:{$eq:norm}});
  };
  // One answer per public key: a live row, a redirect to the successor's row, a removal
  // notice, or null for a key this archive never published.
  const locate=async(key: string)=>{
    const index=await resolve(key);
    if(index!==null)return {index,redirectedFrom:null};
    const gone=await retired(key);
    if(!gone)return null;
    if(!gone.successor)return {removed:gone};
    const successor=await resolve(gone.successor);
    if(successor===null)throw new Error('Archive redirect target is not published.');
    return {index:successor,redirectedFrom:key};
  };
  const versions=async(index: number,signal?: AbortSignal)=>{
    checkedRow(index);const keys=value('version_keys',index)??[];if(!keys.length)return [];
    const indexes:number[]=[];
    for(let i=0;i<count;i++){if(i%scanBatchRows===0)await yieldToMessages(signal);if(columns.get('version_keys').matches(i,keys))indexes.push(i);}
    // One O(N) scan, then O(V log V) ordering of this address's versions.
    return indexes.map(row).sort(captures);
  };
  const meetingCoverage=(eventId: string)=>/^\d+$/.test(eventId)
    ?read('meeting_coverage.parquet',undefined,undefined,{event_id:{$eq:BigInt(eventId)}})
    :Promise.resolve([]);
  const videoDurations=async()=>{
    if(!files.has('videos.parquet'))return [];
    try{
      const rows=await read('videos.parquet',undefined,undefined,undefined,['video_key','duration_seconds']);
      return rows.filter(item=>item.video_key!=null).map(item=>({video_key:String(item.video_key),duration_seconds:item.duration_seconds??null}));
    }finally{tables.delete('videos.parquet');verifiedTables.delete('videos.parquet');}
  };
  const entityStore=createArchiveEntities({requireCompleteRelations:options.requireCompleteRelations,count,files,columns,value,row,entity,resolve,entry,versions,witnessKeyMap,personRecord,personAlias,orgRecord,orgRedirect,orgChildren,orgExternalIds,witnessOrgsByWitness,witnessOrgsByOrg,meetingCoverage,videoDurations,
    entityHasColumn:async(name,column)=>(await table(name+'.parquet',true)).names.includes(column)});

  const schema=async()=>JSON.parse(new TextDecoder().decode(await verified('schema.json')));
  // Kind words the release lists as one kind (ct-isnv): read once, retried after a failed read.
  let kindSets:Promise<string[][]>|undefined;
  const kindSynonyms=()=>kindSets??=schema().then(kindSynonymSets,()=>{kindSets=undefined;return [];});
  const prepareQuery=async(rawQuery: any)=>{
    const prepared=await entityStore.prepareQuery(rawQuery);
    const kinds=prepared.query.document_kind;
    if(Array.isArray(kinds)&&kinds.length)prepared.query.document_kind=withKindSynonyms(kinds,await kindSynonyms());
    return prepared;
  };

  const retiredLinksList=()=>entity('retired_links');
  const recoveriesList=()=>entity('recoveries');
  const cleanNote=(note: any)=>{
    const text=String(note??'').trim();
    if(!text)return null;
    if(/^Reconciled from pinned accepted mappings\s+[0-9a-f]{16,}(?:; receipt categories preserved)?$/i.test(text))return null;
    return text;
  };
  let accountabilityCache:Promise<{
    availability:{retiredLinks:'ready'|'missing';removedOn:'ready'|'missing';recoveries:'ready'|'missing'};
    items:any[];
    counts:{removedOn:number;hidden:number;retiredRedirected:number;retiredRemoved:number;recoveredOnly:number;withIdentityNote:number;multiEdition:number};
  }>|undefined;
  const loadAccountability=(signal?: AbortSignal)=>{
    signal?.throwIfAborted();
    if(!accountabilityCache){
      accountabilityCache=(async()=>{
        const hasRetired=files.has('retired_links.parquet');
        const hasRecoveries=files.has('recoveries.parquet');
        const detailInput=shards.has('detail')?await table(shards.get('detail')![0].name):await table('detail.parquet');
        const hasRemovedOn=detailInput.names.includes('removed_on');
        const [retiredRows,recoveryRows]=await Promise.all([
          hasRetired?retiredLinksList():Promise.resolve([]),
          hasRecoveries?recoveriesList():Promise.resolve([]),
        ]);
        const recoveriesByRow=new Map<number,any[]>();
        for(const r of recoveryRows){
          const lr=Number(r.list_row);
          if(!Number.isSafeInteger(lr))continue;
          const note=cleanNote(r.identity_note);
          const item={kind:r.kind??'recovered_document',identity_note:note,recovered_url:r.recovered_url??null,imported_at:r.imported_at?date(r.imported_at):null};
          let list=recoveriesByRow.get(lr);
          if(!list){list=[];recoveriesByRow.set(lr,list);}
          list.push(item);
        }
        const hasReviewNote=detailInput.names.includes('review_note');
        const hasReviewDecided=detailInput.names.includes('review_decided_at');
        const detailMetaMap=new Map<number,{removed_on:string|null;review_note:string|null;review_decided_at:string|null}>();
        if(hasRemovedOn||hasReviewNote||hasReviewDecided){
          const cols:string[]=[];
          if(hasRemovedOn)cols.push('removed_on');
          if(hasReviewNote)cols.push('review_note');
          if(hasReviewDecided)cols.push('review_decided_at');
          const chunkSize=16384;
          for(let start=0;start<count;start+=chunkSize){
            await yieldToMessages(signal);
            const end=Math.min(count,start+chunkSize);
            const chunk=await read('detail.parquet',start,end,undefined,cols);
            for(let j=0;j<chunk.length;j++){
              const idx=start+j;
              const d=chunk[j];
              if(d?.removed_on!=null||Boolean(value('hidden',idx))){
                detailMetaMap.set(idx,{
                  removed_on:d?.removed_on!=null?(date(d.removed_on)??String(d.removed_on)):null,
                  review_note:d?.review_note??null,
                  review_decided_at:d?.review_decided_at?date(d.review_decided_at):null,
                });
              }
            }
          }
        }
        const items:any[]=[];
        const counts={removedOn:0,hidden:0,retiredRedirected:0,retiredRemoved:0,recoveredOnly:0,withIdentityNote:0,multiEdition:0};
        for(let i=0;i<count;i++){
          if(i%scanBatchRows===0)await yieldToMessages(signal);
          const isHidden=Boolean(value('hidden',i));
          const meta=detailMetaMap.get(i);
          const rem=meta?.removed_on!=null?meta:undefined;
          const isRecovered=value('saved_kind',i)==='recovery';
          const vKeys:string[]=value('version_keys',i)??[];
          const recs=recoveriesByRow.get(i)??[];
          const hasNote=recs.some(r=>Boolean(r.identity_note));
          const isMulti=!isHidden&&vKeys.length>0;
          if(!isHidden&&!rem&&!isRecovered&&!isMulti&&!hasNote)continue;
          const doc=row(i);
          if(rem){
            counts.removedOn++;
            items.push({churn_kind:'removed_on',list_row:i,document:doc,removed_on:rem.removed_on,review_note:rem.review_note,review_decided_at:rem.review_decided_at,recoveries:recs,edition_count:vKeys.length});
          }else if(isHidden){
            counts.hidden++;
            items.push({churn_kind:'review_removed',list_row:i,document:doc,review_note:meta?.review_note??null,review_decided_at:meta?.review_decided_at??null,recoveries:recs,edition_count:vKeys.length});
          }
          if(isRecovered){
            counts.recoveredOnly++;
            if(hasNote)counts.withIdentityNote++;
            items.push({churn_kind:'recovered_only',list_row:i,document:doc,recoveries:recs,has_identity_note:hasNote,edition_count:vKeys.length});
          }else if(hasNote){
            counts.withIdentityNote++;
            items.push({churn_kind:'identity_note',list_row:i,document:doc,recoveries:recs,has_identity_note:true,edition_count:vKeys.length});
          }
          if(isMulti){
            counts.multiEdition++;
            items.push({churn_kind:'multi_edition',list_row:i,document:doc,version_keys:vKeys,edition_count:vKeys.length,recoveries:recs});
          }
        }
        for(const r of retiredRows){
          const lk=hex(r.link_key);
          const succ=hex(r.successor_key);
          const versions:string[]=Array.isArray(r.address_versions)?r.address_versions.map(hex).filter((v:string|null):v is string=>Boolean(v)):[];
          if(succ){
            counts.retiredRedirected++;
            items.push({churn_kind:'retired_redirected',link_key:lk,successor_key:succ,last_release_id:r.last_release_id??null,last_filename:r.last_filename??null,address_versions:versions});
          }else{
            counts.retiredRemoved++;
            items.push({churn_kind:'retired_removed',link_key:lk,successor_key:null,last_release_id:r.last_release_id??null,last_filename:r.last_filename??null,address_versions:versions});
          }
        }
        return {
          availability:{
            retiredLinks:hasRetired?'ready' as const:'missing' as const,
            removedOn:hasRemovedOn?'ready' as const:'missing' as const,
            recoveries:hasRecoveries?'ready' as const:'missing' as const,
          },
          items,
          counts,
        };
      })().catch(err=>{accountabilityCache=undefined;throw err;});
    }
    return awaitShared(accountabilityCache!,signal);
  };

  const reader={releaseId,manifest,metrics,count,loadDocumentList,
    has:(name: string)=>files.has(name+'.parquet')||shards.has(name),
    async search(rawQuery: any={},signal?: AbortSignal){
      signal?.throwIfAborted();const offset=rawQuery.offset??0,limit=rawQuery.limit??100;
      if(!Number.isSafeInteger(offset)||offset<0||!Number.isSafeInteger(limit)||limit<1||limit>1000)throw new Error('Invalid archive page.');
      const {query,allowedRows}=await prepareQuery(rawQuery);
      const selected:number[]=[];let total=0;
      const dateSorted=query.sort==='document_date'||query.sort==='first_captured';
      const filenameSorted=query.sort==='filename';
      const datePacked:Float64Array|undefined=dateSorted?columns.get(query.sort)?.packed:undefined;
      const targetCount=offset+limit;
      const alphaRows:Array<{i:number;key:string}>=[],punctRows:Array<{i:number;key:string}>=[],fallbackBlank:number[]=[];
      const parsed=parseSearchText(query.text);
      for(let i=0;i<count;i++){
        if(i%scanBatchRows===0)await yieldToMessages(signal);
        if(!matches(i,query,parsed,allowedRows))continue;
        total++;
        if(datePacked){
          const s=dateRank(datePacked,i);
          if(selected.length<targetCount||s>dateRank(datePacked,selected[selected.length-1])){
            let lo=0,hi=selected.length;
            while(lo<hi){const mid=(lo+hi)>>1;if(s>dateRank(datePacked,selected[mid]))hi=mid;else lo=mid+1;}
            selected.splice(lo,0,i);
            if(selected.length>targetCount)selected.pop();
          }
        }else if(filenameSorted){
          const fname=String(value('filename',i)??'').replace(/^[0-9a-f]{64}\./i,'').trim();
          const key=fname.toLowerCase();
          if(/^[a-z]/i.test(fname)){
            if(alphaRows.length<targetCount||key<alphaRows[alphaRows.length-1].key){
              let lo=0,hi=alphaRows.length;
              while(lo<hi){const mid=(lo+hi)>>1;if(key<alphaRows[mid].key)hi=mid;else lo=mid+1;}
              alphaRows.splice(lo,0,{i,key});
              if(alphaRows.length>targetCount)alphaRows.pop();
            }
          }else if(fname||value('title',i)){
            const tKey=key||String(value('title',i)??'').trim().toLowerCase();
            if(punctRows.length<targetCount)punctRows.push({i,key:tKey});
          }else if(fallbackBlank.length<targetCount){
            fallbackBlank.push(i);
          }
        }else if(total>offset&&selected.length<limit){
          selected.push(i);
        }
      }
      if(filenameSorted){
        for(const item of alphaRows){if(selected.length>=targetCount)break;selected.push(item.i);}
        if(selected.length<targetCount){
          punctRows.sort((a,b)=>a.key.localeCompare(b.key)||a.i-b.i);
          for(const item of punctRows){if(selected.length>=targetCount)break;selected.push(item.i);}
        }
        if(selected.length<targetCount){
          for(const idx of fallbackBlank){if(selected.length>=targetCount)break;selected.push(idx);}
        }
      }
      const pageRows=(dateSorted||filenameSorted)?selected.slice(offset,offset+limit):selected;
      return {total,rows:pageRows.map(row),offset,next:offset+limit<total?offset+limit:null};
    },
    async facets(rawQuery: any={},signal?: AbortSignal){
      const {query,allowedRows}=await prepareQuery(rawQuery);
      const result=Object.fromEntries(facetFields.map(name=>[name,Object.create(null)])) as Record<string,Record<string,number>>;
      const parsed=parseSearchText(query.text);
      for(let i=0;i<count;i++){
        if(i%scanBatchRows===0)await yieldToMessages(signal);
        if(!matches(i,query,parsed,allowedRows))continue;
        for(const name of facetFields){const current=value(name,i);for(const item of new Set(Array.isArray(current)?current:[current]))if(item!=null){const key=String(item);result[name][key]=(result[name][key]??0)+1;}}
      }
      return result;
    },
    entry,
    async pageMetadata(index: number, signal?: AbortSignal) {
      checkedRow(index);
      const [item] = await awaitShared(read('detail.parquet', index, index + 1, undefined, ['page_metadata']), signal);
      return item?.page_metadata ?? [];
    },
    async selectedText(index: number, signal?: AbortSignal) {
      checkedRow(index);
      const [item] = await awaitShared(read('detail.parquet', index, index + 1, undefined, ['selected_text', 'main_content']), signal);
      if (typeof item?.selected_text !== 'string') throw new Error('Selected text is unavailable for this document.');
      const bytes = utf8.encode(item.selected_text);
      if (bytes.length > 256 * 1024 || bytes.length !== item.main_content?.text_bytes ||
          await digest(bytes) !== item.main_content?.text_sha256) throw new Error('Selected text failed verification.');
      return item.selected_text as string;
    },
    resolve,
    async lookup(url: string){
      const spelling=lookupUrl(url);
      const keyed=async(value: string)=>{
        const binary=new Uint8Array(await crypto.subtle.digest('SHA-256',utf8.encode(value))).slice(0,8);
        return read('urls.parquet',undefined,undefined,{lookup_key:{$eq:binary}});
      };
      let rows=await keyed('lookup:'+spelling);
      // An exact hit owns its complete result set, including when filters later hide it.
      if(!rows.length && /[ ]|%[0-9a-fA-F]{2}/.test(spelling))
        rows=await keyed('lookup-alias:serialization-v1:'+lookupAlias(url));
      return rows.map(item=>checkedRow(item.list_row));
    },
    async lookupRows(url: string,rawQuery: any={},signal?: AbortSignal){
      signal?.throwIfAborted();const offset=rawQuery.offset??0,limit=rawQuery.limit??100;
      if(!Number.isSafeInteger(offset)||offset<0||!Number.isSafeInteger(limit)||limit<1||limit>1000)throw new Error('Invalid archive page.');
      const {query,allowedRows}=await prepareQuery(rawQuery);
      const emptyText=parseSearchText('');
      const found=(await reader.lookup(url)).filter(item=>matches(item.list_row,query,emptyText,allowedRows));
      if(query.sort==='document_date')found.sort((a,b)=>(date(b.document_date)??'').localeCompare(date(a.document_date)??'')||captures(a,b));else found.sort(captures);
      return {total:found.length,rows:found.slice(offset,offset+limit),offset,next:offset+limit<found.length?offset+limit:null};
    },
    async sourceRange(start: number,length: number,signal?: AbortSignal){if(!Number.isSafeInteger(start)||start<0||!Number.isSafeInteger(length)||length<0)throw new Error('Invalid source row range.');return awaitShared(read('sources.parquet',start,start+length),signal);},
    async recoveryRange(start: number,length: number,signal?: AbortSignal){if(!Number.isSafeInteger(start)||start<0||!Number.isSafeInteger(length)||length<0)throw new Error('Invalid recovery row range.');return awaitShared(read('recoveries.parquet',start,start+length),signal);},
    versions,
    meetings:()=>entity('meetings'),
    witnesses:()=>entity('witnesses'),
    people:()=>entity('people'),
    organizations:()=>entity('organizations'),
    recordings:()=>entity('recordings'),
    committees:()=>entity('committees'),
    members:()=>entity('members'),
    rosters:()=>entity('rosters'),
    bills:()=>entity('bills'),
    nominations:()=>entity('nominations'),
    urlState:()=>entity('url_state'),
    getMeeting:entityStore.getMeeting,
    getCommittee:entityStore.getCommittee,
    getWitness:entityStore.getWitness,
    getPerson:entityStore.getPerson,
    getOrganization:entityStore.getOrganization,
    getMember:entityStore.getMember,
    getBill:entityStore.getBill,
    getNomination:entityStore.getNomination,
    getSubject:entityStore.getSubject,
    listEntities:entityStore.listEntities,
    openDocument:entityStore.openDocument,
    topOrganizationsByTopic:entityStore.topOrganizationsByTopic,
    async accountability(options: any={},signal?: AbortSignal){
      signal?.throwIfAborted();
      const kind=String(options.kind||'all');
      const offset=Math.max(0,Number(options.offset)||0);
      const limit=Math.min(200,Math.max(1,Number(options.limit)||30));
      const q=String(options.q??'').trim().toLowerCase();
      const rawCong=options.congress;
      const congressFilter=rawCong!=null&&rawCong!==''&&rawCong!=='all'?Number(rawCong):null;
      const loaded=await loadAccountability(signal);
      const matchesKind=(item: any)=>{
        switch(kind){
          case 'removed': return item.churn_kind==='removed_on'||item.churn_kind==='review_removed'||item.churn_kind==='retired_removed';
          case 'retired': return item.churn_kind==='retired_redirected'||item.churn_kind==='retired_removed';
          case 'recovered': return item.churn_kind==='recovered_only';
          case 'identity_notes': return item.churn_kind==='identity_note'||(item.churn_kind==='recovered_only'&&Boolean(item.has_identity_note));
          case 'multi_edition': return item.churn_kind==='multi_edition';
          default: return true;
        }
      };
      const filtered=loaded.items.filter(item=>{
        if(!matchesKind(item))return false;
        if(congressFilter!=null){
          if(!item.document||Number(item.document.congress)!==congressFilter)return false;
        }
        if(q){
          const doc=item.document;
          const notes=(item.recoveries??[]).map((r:any)=>r.identity_note).filter(Boolean).join(' ');
          const hay=[doc?.title,doc?.filename,item.last_filename,item.link_key,item.successor_key,item.last_release_id,notes].filter(Boolean).join(' ').toLowerCase();
          if(!hay.includes(q))return false;
        }
        return true;
      });
      const page=filtered.slice(offset,offset+limit);
      return {
        releaseId,
        availability:loaded.availability,
        counts:loaded.counts,
        total:filtered.length,
        rows:page,
        offset,
        next:offset+limit<filtered.length?offset+limit:null,
      };
    },
    retired,
    witnessKeyMap,
    personAlias,
    locate,
    schema,
    kindSynonyms,
    openSaved:(detail:any)=>readSavedCopy(detail,options.rawBase??new URL('/',pointerUrl).href,fetcher)
  };
  return reader;
}

export function detailProjection(detailNames: string[],listNames: string[]){
  const held=new Set(listNames);
  return detailNames.filter(name=>name!=='selected_text'&&name!=='page_metadata'&&!held.has(name));
}

/** A content-addressed saved file can be opened independently of the archive indexes. */
export async function readSavedCopy(detail:any,rawBase:string,fetcher:typeof fetch=fetch) {
  const saved=savedCopy(detail,rawBase);
  if(saved.compressedDownload||detail.saved_suffix!=='.gz')return {...saved,blob:undefined};
  const response=await fetcher(saved.url);
  if(!response.ok||!response.body)throw new Error('Saved copy not found.');
  const alreadyDecoded=response.headers.get('Content-Encoding')?.toLowerCase()==='gzip';
  const stream=alreadyDecoded?response.body:response.body.pipeThrough(new DecompressionStream('gzip'));
  return {...saved,blob:await new Response(stream,{headers:{'Content-Type':detail.saved_media_type}}).blob()};
}

export function savedCopy(detail: any,rawBase: string){
  const body=typeof detail.saved_body==='string'?detail.saved_body:detail.saved_body instanceof Uint8Array?hex(detail.saved_body):'';
  if(!/^[a-f0-9]{64}$/.test(body)||!['','.gz','.pdf'].includes(detail.saved_suffix))throw new Error('Invalid saved copy identity.');
  return {url:new URL(`bodies/sha256/${body.slice(0,2)}/${body}${detail.saved_suffix}`,rawBase).href,
    compressedDownload:detail.saved_suffix==='.gz'&&detail.saved_bytes>readerLimits.max_unpacked_bytes,mediaType:detail.saved_media_type};
}
export function computeMaxPlausibleDateEpoch(nowEpoch: number=Date.now(),maxCapturedEpoch: number=0): number{
  const anchor=Math.max(Number.isFinite(nowEpoch)?nowEpoch:0,Number.isFinite(maxCapturedEpoch)?maxCapturedEpoch:0);
  return anchor+180*86_400_000;
}

export function rankDocumentDateEpoch(v: number,maxPlausibleDateEpoch: number): number{
  if(Number.isNaN(v))return -Infinity;
  return v<=maxPlausibleDateEpoch?v:-1e15+v*1e-6;
}

export function formatRetiredVersions(entries: Array<{key:string;doc?:any}>): Array<{key:string;label:string}>{
  const normalized=entries.map(entry=>{
    const doc=entry.doc;
    const rawFile=String(doc?.filename??'').trim().replace(/^[0-9a-f]{64}\./i,'');
    const rawTitle=String(doc?.title??'').trim().replace(/^[-–—]+\s+/,'');
    const captured=doc?.first_captured?date(doc.first_captured):null;
    const fmt=String(doc?.format??'').trim().toUpperCase();
    const base=rawFile||rawTitle||'';
    return {key:entry.key,base,captured,fmt};
  });
  const counts=new Map<string,number>();
  for(const item of normalized)if(item.base)counts.set(item.base,(counts.get(item.base)??0)+1);
  return normalized.map(item=>{
    if(!item.base)return {key:item.key,label:item.key};
    if((counts.get(item.base)??0)>1){
      const qual=[item.captured?`captured ${item.captured}`:null,item.fmt||null,item.key.slice(0,8)].filter(Boolean).join(', ');
      return {key:item.key,label:`${item.base} (${qual})`};
    }
    return {key:item.key,label:item.base};
  });
}

const dateSourceLabels:Record<string,string>={
  meeting:'hearing date',
  listed_on:'listing page',
  url:'URL',
  content:'document text',
  publisher:'publisher',
};

function isSuspectDocumentDate(document: any,detail: any,day: string|null,captured: string|null,rawSource: string): boolean{
  const explicitStatus=detail?.document_date_status??document?.document_date_status;
  if(explicitStatus==='suspect')return true;
  if(explicitStatus==='accepted')return false;
  if(rawSource&&rawSource!=='filename')return false;
  if(!day||!/^\d{4}-\d{2}-\d{2}$/.test(day))return false;
  const dayMs=Date.parse(`${day}T00:00:00Z`);
  if(!Number.isFinite(dayMs))return false;
  const capMs=captured&&/^\d{4}-\d{2}-\d{2}$/.test(captured)?Date.parse(`${captured}T00:00:00Z`):0;
  if(dayMs>computeMaxPlausibleDateEpoch(Date.now(),capMs))return true;
  const yr=Number(day.slice(0,4));
  const cong=document?.congress!=null&&Number.isFinite(Number(document.congress))?Number(document.congress):null;
  if(yr<1789)return true;
  if(yr<1950&&(cong===null||cong>=95))return true;
  return false;
}

export function dateLabels(document: any,detail: any){
  const captured=date(document.first_captured),imported=date(detail.in_archive_since),day=date(document.document_date);
  const rawSource=detail.document_date_source?String(detail.document_date_source).trim():'';
  const suspect=isSuspectDocumentDate(document,detail,day,captured,rawSource);
  const source=suspect?' (read from the filename; likely misread)':
    rawSource&&rawSource!=='filename'?` (${dateSourceLabels[rawSource]??rawSource})`:'';
  return {capture:document.date_kind==='captured'&&captured?`Captured ${captured}`:
    document.date_kind==='import_day'&&imported?`In our archive since ${imported} (original capture date not recorded)`:'Capture date not recorded',
    document:day?`${day}${source}`:null,
    removed:detail.removed_on?`Removed from the hearing page by the committee on ${date(detail.removed_on)}`:null};
}
export function recoveryLabel(kind: string){
  return ({recovered_document:'Recovered document',official_substitute:'Official substitute',
    requested_content_in_official_hearing:'Requested content in an official hearing',
    official_updated_revision_available:'Official updated revision available',
    official_introduced_bill_counterpart:'Official introduced bill counterpart',
    official_recorded_votes_available:'Official recorded votes available',
    requested_content_in_official_report:'Requested content in an official report',
    official_complete_statement_text_available:'Official complete statement text available',
    official_alternate_amendment_available:'Official alternate amendment available',
    requested_content_in_official_amendment_packet:'Requested content in an official amendment packet',
    same_article_publisher_text_available:'Publisher text of the same article available',
    official_public_statement_counterpart:'Official public statement counterpart',
    official_report_counterpart_available:'Official report counterpart available',
    related_final_report_available:'Related final report available',
    full_recording_recovered:'Full recording recovered',
    explicit_retained_download_wrapper:'Retained download wrapper'} as Record<string,string>)[kind]??kind;
}

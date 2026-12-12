import {compareDirectoryRows,foldName,summarize,type SearchGroup,type WitnessDirectoryRow} from './witness-directory.ts';
import type {DirectoryRef} from './directory-pages.ts';

export const witnessSearchBlockSize=24;
export const witnessSearchBlockIndexSize=128;
export const maximumPostingLength=8192;
export const maximumSearchBlocks=96;
type Reader=(ref:DirectoryRef)=>Promise<Uint8Array>;

function code(value:string,i:number) {
  return (value.charCodeAt(i)-97)*676+(value.charCodeAt(i+1)-97)*26+value.charCodeAt(i+2)-97;
}
export function asciiTrigrams(text:string) {
  const values=new Set<number>();
  for(const word of text.match(/[a-z]{3,}/g)??[])for(let i=0;i+2<word.length;i++)values.add(code(word,i));
  return values;
}
export function safeQueryTrigrams(text:string) {
  const literal=asciiTrigrams(text),folded=foldName(text);
  if(text===folded)return [...literal];
  // A native match can come from either spelling. Each filter must be necessary in both.
  return [...asciiTrigrams(folded)].filter(n=>literal.has(n));
}
export function termHash(text:string){
  let hash=2166136261;
  for(let i=0;i<text.length;i++)hash=Math.imul(hash^text.charCodeAt(i),16777619);
  return hash>>>0;
}
function decode(bytes:Uint8Array){return JSON.parse(new TextDecoder().decode(bytes));}
function unpack(input:string):number[]{
  const bytes=atob(input),ids:number[]=[];let delta=0,shift=0,id=0;
  for(let i=0;i<bytes.length;i++){
    const b=bytes.charCodeAt(i);delta+=(b&127)*2**shift;
    if(b&128)shift+=7;
    else {id+=delta;ids.push(id);shift=0;delta=0;}
  }
  if(shift)throw Error('Incomplete witness posting.');
  return ids;
}

export async function searchPublishedWitnesses(bytes:Uint8Array,text:string,offset:number,limit:number,read:Reader){
  const root=decode(bytes);
  if(root.schema!==1||!['people','records'].includes(root.mode)||root.counts.length!==17576)throw Error('Invalid witness search index.');
  const page=(rows:WitnessDirectoryRow[])=>({mode:root.mode,total:rows.length,rows:rows.slice(offset,offset+limit),offset,next:offset+limit<rows.length?offset+limit:null});
  const hash=termHash(text);
  if(root.commonHashes?.includes(hash)){
    const bucket=decode(await read(root.common[hash%128]));
    if(Object.hasOwn(bucket,text)){
      const found=decode(await read(bucket[text]));
      if(found.term!==text||!Number.isSafeInteger(found.total)||found.rows.length>found.total)throw Error('Invalid witness search answer.');
      const next=offset+limit<found.total?offset+limit:null;
      if(offset>=found.total||Math.min(offset+limit,found.total)<=found.rows.length)
        return {mode:root.mode,total:found.total,rows:found.rows.slice(offset,offset+limit),offset,next};
      if(found.ranks){
        const ranks=decode(await read(found.ranks));
        if(!Array.isArray(ranks)||ranks.length!==found.total)throw Error('Invalid witness page ranks.');
        const ids=ranks.slice(offset,offset+limit);
        const rows=await matchedRows(root,text,ids,read);
        if(!rows)return null;
        if(rows.length!==ids.length)throw Error('Published witness rank failed exact matching.');
        return {mode:root.mode,total:found.total,rows,offset,next};
      }
    }
  }
  const grams=safeQueryTrigrams(text).sort((a,b)=>root.counts[a]-root.counts[b]);
  if(!grams.length)return null;
  if(root.counts[grams[0]]===0)return page([]);
  // Retrieve the most selective necessary postings and let the native summarizer judge every candidate.
  const chosen=grams.filter(n=>root.counts[n]<=maximumPostingLength).slice(0,4);
  if(!chosen.length)return null;
  const parts=[...new Set(chosen.map(n=>Math.floor(n/26)))];
  const buckets=new Map(await Promise.all(parts.map(async n=>[n,decode(await read(root.postings[n]))] as const)));
  let candidates:number[]|undefined;
  for(const gram of chosen){
    const ids=unpack(buckets.get(Math.floor(gram/26))[gram%26]);
    if(ids.length!==root.counts[gram])throw Error('Witness search posting length mismatch.');
    if(!candidates)candidates=ids;
    else {const available=new Set(ids);candidates=candidates.filter(id=>available.has(id));}
  }
  if(!candidates?.length)return page([]);
  const rows=await matchedRows(root,text,candidates,read);
  return rows?page(rows):null;
}

async function matchedRows(root:any,text:string,candidates:number[],read:Reader) {
  const byBlock=new Map<number,number[]>();
  for(const id of candidates){
    if(!Number.isSafeInteger(id)||id<0||id>=root.total)throw Error('Invalid witness search row.');
    const n=Math.floor(id/witnessSearchBlockSize);
    if(!byBlock.has(n))byBlock.set(n,[]);
    byBlock.get(n)!.push(id%witnessSearchBlockSize);
  }
  if(byBlock.size>maximumSearchBlocks)return null;
  const indexes=[...new Set([...byBlock.keys()].map(n=>Math.floor(n/witnessSearchBlockIndexSize)))];
  const blockRefs=new Map(await Promise.all(indexes.map(async n=>[n,decode(await read(root.groups[n]))] as const)));
  const selected=[...byBlock].map(([n,ids])=>({ids,ref:blockRefs.get(Math.floor(n/witnessSearchBlockIndexSize))[n%witnessSearchBlockIndexSize] as DirectoryRef}));
  if(selected.reduce((sum,entry)=>sum+entry.ref.size,0)>2*1024*1024)return null;
  const folded=foldName(text),filters={text,congress:null,chamber:null,committee:null},nameQuery={folded,bounded:' '+folded+' '};
  const results:WitnessDirectoryRow[]=[];
  // Bound concurrent reads on large, scattered results.
  for(let i=0;i<selected.length;i+=8)await Promise.all(selected.slice(i,i+8).map(async({ids,ref})=>{
    const groups=decode(await read(ref)) as SearchGroup[];
    for(const id of ids){
      const row=summarize(groups[id],filters,nameQuery);if(row)results.push(row);
    }
  }));
  return results.sort(compareDirectoryRows);
}

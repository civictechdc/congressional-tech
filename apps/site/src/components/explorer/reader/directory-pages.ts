import {parse} from 'devalue';
import {browseKinds} from './browse-pages.ts';

export const directoryBlockRows=120;
export type DirectoryRef={sha256:string;size:number};
type Catalog={entries:Record<string,DirectoryRef>};
type Request={kind:string;offset:number;limit:number;text:string;ref:DirectoryRef;directory?:DirectoryRef};
type Descriptor={schema:1;kind:string;total:number;mode?:string;blocks:DirectoryRef[]};

export function directoryRequest(catalog:Catalog,operation:string,args:Record<string,any>):Request|null {
  if(operation!=='entities'||args.view!=='cards'||!browseKinds.some(kind=>kind===args.kind))return null;
  const {kind,offset=0,limit}=args;
  if(!Number.isSafeInteger(offset)||offset<0||!Number.isSafeInteger(limit)||limit<1||limit>1000)return null;
  for(const [name,value] of Object.entries(args)){
    if(value!==undefined && value!=='' && !['view','kind','offset','limit','q','text'].includes(name))return null;
  }
  const text=String(args.q??args.text??'').trim().toLowerCase();
  if(kind==='witness_directory'&&text&&!/[a-z]{3}/.test(text))return null;
  const ref=catalog.entries[(text?'directory-search/':'directory/')+kind];
  return ref?{kind,offset,limit,text,ref,directory:catalog.entries['directory/'+kind]}:null;
}

export function decodeDirectory(bytes:Uint8Array,kind:string):Descriptor {
  const d=JSON.parse(new TextDecoder().decode(bytes));
  if(d.schema!==1||d.kind!==kind||!Number.isSafeInteger(d.total)||d.total<0||
     !Array.isArray(d.blocks)||d.blocks.length!==Math.ceil(d.total/directoryBlockRows)||
     !d.blocks.every((b:DirectoryRef)=>b&&/^[0-9a-f]{64}$/.test(b.sha256)&&Number.isSafeInteger(b.size)&&b.size>0&&b.size<=4*1024*1024))
    throw Error('Invalid Explorer directory index.');
  return d;
}

function page(total:number,rows:any[],offset:number,limit:number,mode?:string) {
  return {...(mode===undefined?{}:{mode}),total,rows,offset,next:offset+limit<total?offset+limit:null};
}

export async function loadDirectoryPage(request:Request,read:(ref:DirectoryRef)=>Promise<Uint8Array>) {
  const {kind,offset,limit,text,ref}=request;
  const bytes=await read(ref);
  if(kind==='witness_directory'&&text){
    const {searchPublishedWitnesses}=await import('./witness-text-index.ts');
    return searchPublishedWitnesses(bytes,text,offset,limit,read);
  }
  if(text) {
    const {schema,kind:storedKind,rows,terms}=parse(new TextDecoder().decode(bytes));
    if(schema!==1||storedKind!==kind||!Array.isArray(terms)||(rows!==undefined&&(!Array.isArray(rows)||terms.length!==rows.length)))
      throw Error('Invalid Explorer directory search index.');
    const matches:number[]=[];
    let total=0;
    for(let i=0;i<terms.length;i++)if(terms[i].includes(text)){
      if(total>=offset&&matches.length<limit)matches.push(i);
      total++;
    }
    if(rows||!matches.length)return page(total,matches.map(i=>rows[i]),offset,limit);
    if(!request.directory)throw Error('Missing Explorer directory index.');
    const d=decodeDirectory(await read(request.directory),kind);
    if(d.total!==terms.length)throw Error('Explorer search index has an inconsistent row count.');
    const groups=[...new Set(matches.map(i=>Math.floor(i/directoryBlockRows)))];
    const selected=new Map<number,any[]>();
    await Promise.all(groups.map(async group=>selected.set(group,await readBlock(d,group,read))));
    return page(total,matches.map(i=>selected.get(Math.floor(i/directoryBlockRows))![i%directoryBlockRows]),offset,limit);
  }
  const d=decodeDirectory(bytes,kind);
  const end=Math.min(offset+limit,d.total);
  if(offset>=end)return page(d.total,[],offset,limit,d.mode);
  const first=Math.floor(offset/directoryBlockRows),last=Math.ceil(end/directoryBlockRows);
  const chunks=await Promise.all(d.blocks.slice(first,last).map((_,i)=>readBlock(d,first+i,read)));
  return page(d.total,chunks.flat().slice(offset%directoryBlockRows,offset%directoryBlockRows+end-offset),offset,limit,d.mode);
}

async function readBlock(d:Descriptor,index:number,read:(ref:DirectoryRef)=>Promise<Uint8Array>):Promise<any[]> {
  const rows=parse(new TextDecoder().decode(await read(d.blocks[index])));
  if(!Array.isArray(rows)||rows.length!==Math.min(directoryBlockRows,d.total-index*directoryBlockRows))throw Error('Invalid Explorer directory block.');
  return rows;
}

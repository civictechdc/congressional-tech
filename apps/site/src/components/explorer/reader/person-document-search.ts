import {parse} from 'devalue';
import {computeMaxPlausibleDateEpoch,rankDocumentDateEpoch} from './archive-display.ts';
import {normalizePersonKey} from './witness-labels.ts';

const emptyArrayFilters=new Set(['congress','committee_keys','document_kind','meeting_keys','format']);
const emptyEntityFilters=new Set(['subject','witness','org','member']);
export function supportsPersonSearch(args:Record<string,any>){
  if(typeof args.person!=='string'||!/^(?:[a-f0-9]{16}|[a-z][0-9]{6})$/i.test(args.person.trim()))return false;
  if(args.sort!=='document_date'||!Number.isSafeInteger(args.offset)||args.offset<0 ||
    !Number.isSafeInteger(args.limit)||args.limit<1||args.limit>1000)return false;
  return Object.entries(args).every(([key,v])=>{
    if(['person','sort','offset','limit'].includes(key))return true;
    if(key==='text')return typeof v==='string'&&!v.trim();
    if(emptyArrayFilters.has(key))return Array.isArray(v)&&v.length===0;
    return emptyEntityFilters.has(key)&&(v===undefined||v==='');
  });
}

export async function searchPublishedPerson(args:Record<string,any>,maxCaptured:number,count:number,read:(key:string)=>Promise<unknown>){
  if(!supportsPersonSearch(args))return null;
  if(!Number.isFinite(maxCaptured)||maxCaptured<0)throw new Error('Invalid archive date range.');
  const key=normalizePersonKey(args.person);
  const encoded=await read(key);
  if(encoded===null)return null;
  if(typeof encoded!=='string')throw new Error('Invalid person document index.');
  const rows=parse(encoded);
  if(!Array.isArray(rows)||!rows.every((r:any,i:number)=>r && Number.isSafeInteger(r.list_row)&&r.list_row>=0&&r.list_row<count&&
      !r.hidden && (i===0||rows[i-1].list_row<r.list_row) && (r.document_date==null||r.document_date instanceof Date||typeof r.document_date==='number'))){
    throw new Error('Invalid person document rows.');
  }
  const ceiling=computeMaxPlausibleDateEpoch(Date.now(),maxCaptured);
  const score=(r:any)=>rankDocumentDateEpoch(r.document_date==null?NaN:Number(r.document_date),ceiling,r.document_date_status,r.first_captured);
  rows.sort((a:any,b:any)=>score(b)-score(a)||a.list_row-b.list_row);
  const {offset,limit}=args;
  return {value:{total:rows.length,rows:rows.slice(offset,offset+limit),offset,next:offset+limit<rows.length?offset+limit:null}};
}

import readerLimits from '../../../../../../model/registries/reader-limits.json' with {type:'json'};

export const archiveHex = (value: Uint8Array) => [...value].map(v=>v.toString(16).padStart(2,'0')).join('');
export const archiveDay = (value: any) => value instanceof Date ? value.toISOString().slice(0,10) : value == null ? null : String(value).slice(0,10);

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
  const body=typeof detail.saved_body==='string'?detail.saved_body:detail.saved_body instanceof Uint8Array?archiveHex(detail.saved_body):'';
  if(!/^[a-f0-9]{64}$/.test(body)||!['','.gz','.pdf'].includes(detail.saved_suffix))throw new Error('Invalid saved copy identity.');
  return {url:new URL(`bodies/sha256/${body.slice(0,2)}/${body}${detail.saved_suffix}`,rawBase).href,
    compressedDownload:detail.saved_suffix==='.gz'&&detail.saved_bytes>readerLimits.max_unpacked_bytes,mediaType:detail.saved_media_type};
}
export function computeMaxPlausibleDateEpoch(nowEpoch: number=Date.now(),maxCapturedEpoch: number=0): number{
  const anchor=Math.max(Number.isFinite(nowEpoch)?nowEpoch:0,Number.isFinite(maxCapturedEpoch)?maxCapturedEpoch:0);
  return anchor+180*86_400_000;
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
  const captured=archiveDay(document.first_captured),imported=archiveDay(detail.in_archive_since),day=archiveDay(document.document_date);
  const rawSource=detail.document_date_source?String(detail.document_date_source).trim():'';
  const suspect=isSuspectDocumentDate(document,detail,day,captured,rawSource);
  const source=suspect?' (read from the filename; likely misread)':
    rawSource&&rawSource!=='filename'?` (${dateSourceLabels[rawSource]??rawSource})`:'';
  return {capture:document.date_kind==='captured'&&captured?`Captured ${captured}`:
    document.date_kind==='import_day'&&imported?`In our archive since ${imported} (original capture date not recorded)`:'Capture date not recorded',
    document:day?`${day}${source}`:null,
    removed:detail.removed_on?`Removed from the hearing page by the committee on ${archiveDay(detail.removed_on)}`:null};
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

// An explicit rejection of a filename date takes precedence over the rolling date window.
export function rankDocumentDateEpoch(v: number,maxPlausibleDateEpoch: number,status?: string|null,captured?: Date|number|string|null): number{
  if(status==='suspect')v=captured==null?NaN:typeof captured==='string'?Date.parse(captured):Number(captured);
  if(!Number.isFinite(v))return -Infinity;
  return v<=maxPlausibleDateEpoch?v:-1e15+v*1e-6;
}

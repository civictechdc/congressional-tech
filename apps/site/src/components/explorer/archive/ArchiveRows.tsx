import {witnessLabel, type RelationState} from '../reader/archive-entities.ts';
import {dateLabels} from '../reader/archive.ts';
import {validUrl} from '../browse/provenance.ts';
import {formatLabel} from './ArchiveFormats.tsx';
import {
  effectiveFormat,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';

export const day=(value:any)=>value instanceof Date?value.toISOString().slice(0,10):value?String(value).slice(0,10):'';

export const siteBase = () => {
  const raw = (import.meta.env as any)?.BASE_URL || (globalThis as any).__SITE_BASE_URL__ || '';
  return String(raw).replace(/\/+$/, '');
};

export function PublicLink({url,children,download}:{url:any;children?:any;download?:boolean}){
  const target=validUrl(url);return target?<a href={target.href} target="_blank" rel="noreferrer" download={download}>{children||target.href}</a>:null;
}

export function ArchiveRows({
  rows,
  committeesCatalog,
  sort,
  onSelect,
}:{
  rows:any[];
  committeesCatalog?:CommitteeCatalogInput;
  sort?:string;
  onSelect:(row:number)=>void;
}){
  return <ul className="archive-rows">{rows.map(row=>{
    const labels=dateLabels(row,row);
    const presented=presentDocument(row,undefined,undefined,undefined,committeesCatalog);
    const showCapturedFirst=sort==='first_captured'&&Boolean(row.first_captured);
    const rawFormat=String(row.format??'').trim().toLowerCase();
    const effFormat=effectiveFormat(row);
    const rowFormatLabel=rawFormat==='other'&&effFormat&&effFormat!=='other'
      ?`${formatLabel('other')} (${formatLabel(effFormat)})`
      :formatLabel(effFormat);
    const hasMultipleVersions=Array.isArray(row.version_keys)&&row.version_keys.length>0;
    return <li key={row.list_row}>
      <div className="archive-row-main">
        {presented.contextParts.length>0&&<span className="archive-row-context">{presented.contextParts.join(' · ')}</span>}
        <button type="button" className="archive-document" onClick={()=>onSelect(row.list_row)}>
          <strong>{presented.title}</strong>
          {presented.subtitle&&<span className="archive-document-subtitle">{presented.subtitle}</span>}
        </button>
      </div>
      <span className="archive-row-format">{rowFormatLabel}</span>
      <div className="archive-row-dates">
        {showCapturedFirst
          ?<span>Captured {day(row.first_captured)}</span>
          :(labels.document?<span>Document date: {labels.document}</span>:<span>{labels.capture}</span>)}
        {hasMultipleVersions&&<span className="archive-row-versions">Multiple versions</span>}
        {labels.removed&&<span className="archive-row-removed">Removed from hearing page</span>}
      </div>
    </li>;
  })}</ul>;
}

const COVERAGE_LABELS: Record<string,string> = {
  empty: 'The source lists an empty collection.',
  unknown: 'Coverage is unknown.',
  unresolved: 'Source evidence is unresolved.',
  not_stated: 'The source did not state this information.',
  confirmed_absent: 'The archive confirmed absence from the available evidence.',
  not_public: 'The recording is listed as not public.',
};

export function RelationNotice({label,state,coverage}:{
  label:string; state?:RelationState; coverage?:string;
}){
  const detail=state==='missing'?'This release does not include this information.'
    :state==='unavailable'?'This information could not be loaded.'
    :coverage?COVERAGE_LABELS[coverage]:null;
  return detail?<p className="archive-source-meta"><strong>{label}</strong> · {detail}</p>:null;
}

export function StatementDocuments({urls}: {urls?: string[]}) {
  if (!urls?.length) return null;
  return <p className="archive-source-meta">
    {[...new Set(urls)].map((url,index) => <span key={url}>
      {index>0&&' · '}<PublicLink url={url}>{index===0?'Publisher statement':'Additional statement link'}</PublicLink>
    </span>)}
  </p>;
}

export function DirectoryEvidence({cards,onWitness}: {cards?: any[];onWitness?:(key:string)=>void}) {
  if (!cards?.length) return null;
  return <details className="archive-entity-section">
    <summary>Senate Banking directory evidence</summary>
    <ul>{cards.map(card => <li key={card.witness_key}>
      <PublicLink url={card.page_url}>{witnessLabel(card)}</PublicLink>
      {card.retirement_status==='retired'&&<span> · Retired</span>}
      {card.source_locator && <span> · {card.source_locator}</span>}
      {card.directory_hearings?.map((hearing: any) => <span key={hearing.url}>
        {' · '}<PublicLink url={hearing.url}>{hearing.witness_key ? 'Matched hearing' : 'Listed hearing'}</PublicLink>
        {hearing.statement_witness_key&&onWitness&&<>
          {' · '}<button type="button" className="explorer-text-button" onClick={()=>onWitness(hearing.statement_witness_key)}>Member statement</button>
        </>}
      </span>)}
    </li>)}</ul>
  </details>;
}

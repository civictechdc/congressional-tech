import {witnessLabel, type RelationState} from '../reader/archive-entities.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {dateLabels} from '../reader/archive-display.ts';
import {validUrl} from '../browse/provenance.ts';
import {SPICYGOV_ORIGIN} from './search-config.ts';
import {formatLabel} from './ArchiveFormats.tsx';
import {
  effectiveFormat,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {
  classifyOutboundTarget,
  currentArchiveRouteTemplate,
  trackAction,
  trackResultClick,
} from '../telemetry.ts';

function rowItemId(row: any): string {
  const key = row?.link_key;
  if (typeof key === 'string' && key) return key;
  if (key instanceof Uint8Array && key.length > 0) {
    return [...key].map(v => v.toString(16).padStart(2, '0')).join('');
  }
  return row?.list_row != null ? `row:${row.list_row}` : '';
}

export function HearingLinks({keys=[]}:{keys?:readonly (string|number)[]|null}) {
  const events=[...new Set((keys??[]).map(k=>String(k??'').trim()).filter(Boolean))];
  if (!events.length) return null;
  const links=events.map(id=><ExplorerLink key={id} tab="hearings" field="hearing" value={id}>
    {events.length===1?'View hearing':'Hearing '+id}
  </ExplorerLink>);
  return events.length===1 ? links[0] : <details><summary>Hearings ({events.length})</summary>
    <ul>{links.map(link=><li key={link.key}>{link}</li>)}</ul>
  </details>;
}

export const day=(value:any)=>value instanceof Date?value.toISOString().slice(0,10):value?String(value).slice(0,10):'';

export const siteBase = () => {
  const raw = (import.meta.env as any)?.BASE_URL || (globalThis as any).__SITE_BASE_URL__ || '';
  return String(raw).replace(/\/+$/, '');
};

export function PublicLink({url,children,download,actionName,surface='archive'}:{
  url:any;
  children?:any;
  download?:boolean;
  actionName?:string;
  surface?:string;
}){
  const target=validUrl(url);
  if (!target) return null;
  const classified=classifyOutboundTarget(target.href);
  return <a className={target.origin===SPICYGOV_ORIGIN?'archive-measure-pill':undefined}
    href={target.href} target="_blank" rel="noreferrer" download={download}
    onClick={classified?()=>{
      trackAction({
        surface,
        route_template:currentArchiveRouteTemplate(),
        action_name:actionName||classified.action_name,
        item_id:classified.host,
      });
    }:undefined}>{children||target.href}</a>;
}

export function ArchiveRows({
  rows,
  committeesCatalog,
  sort,
  onSelect,
  searchId,
  offset=0,
  surface='archive',
}:{
  rows:any[];
  committeesCatalog?:CommitteeCatalogInput;
  sort?:string;
  onSelect:(row:number)=>void;
  searchId?:string;
  offset?:number;
  surface?:string;
}){
  return <ul className="archive-rows">{rows.map((row,index)=>{
    const labels=dateLabels(row,row);
    const presented=presentDocument(row,undefined,undefined,undefined,committeesCatalog);
    const showCapturedFirst=(sort==='first_captured'||row.document_date_status==='suspect')&&Boolean(row.first_captured)&&row.date_kind==='captured';
    const rawFormat=String(row.format??'').trim().toLowerCase();
    const effFormat=effectiveFormat(row);
    const rowFormatLabel=rawFormat==='other'&&effFormat&&effFormat!=='other'
      ?`${formatLabel('other')} (${formatLabel(effFormat)})`
      :formatLabel(effFormat);
    const witness=row.witnessLink;
    const context=[...new Set(presented.contextParts)].filter(part=>part!==presented.title &&
      !(presented.generatedTitle && presented.title.startsWith(part+' ')));
    const hasMultipleVersions=Array.isArray(row.version_keys)&&row.version_keys.length>0;
    return <li key={row.list_row}>
      <div className="archive-row-main">
        <button type="button" className="archive-document" onClick={()=>{
          trackResultClick({
            surface,
            route_template:'/archive/documents',
            result_kind:'document',
            item_id:rowItemId(row),
            rank:offset+index+1,
            search_id:searchId,
          });
          onSelect(row.list_row);
        }}>
          <strong>{presented.title}</strong>
        </button>
        {witness?.label && <ExplorerLink tab="witnesses" field={witness.person?'person':'witness'}
          value={witness.person || row.witness_keys[0]}>{witness.label}</ExplorerLink>}
        {context.length>0 && <span className="archive-row-context">{context.map((part,i)=>{
          // A shared short label cannot identify which profile to open.
          const committees=presented.committeeItems.filter(c=>c.shortLabel===part);
          const committee=committees.length===1 && committees[0];
          const subjects=presented.measures.filter((m:{label:string})=>m.label===part);
          const subject=subjects.length===1 && subjects[0];
          return <span key={part}>{i>0 && ' · '}{committee
            ? <ExplorerLink tab="committees" field="committee" value={committee.code}>{part}</ExplorerLink>
            : subject ? <ExplorerLink tab="subjects" field="subject" value={subject.key}>{part}</ExplorerLink> : part}</span>;
        })}</span>}
        {presented.generatedTitle && !witness && presented.subtitle && !/^(?:BILLS-|HHRG-.*-SD[0-9]+)/i.test(presented.subtitle) &&
          <span className="archive-document-subtitle">{presented.subtitle}</span>}
        <div className="archive-record-links">
          <HearingLinks keys={row.meeting_keys}/>
          {!witness && row.witness_keys?.length===1 && <ExplorerLink tab="witnesses" field="witness" value={row.witness_keys[0]}>View witness listing</ExplorerLink>}
        </div>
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

export function StatementDocuments({urls,reviews}: {
  urls?: string[];
  reviews?: {url:string;status:string;reason:string}[];
}) {
  if (!urls?.length) return null;
  const reviewByUrl=new Map(reviews?.map(review=>[review.url,review]));
  return <ul className="archive-entity-list">
    {[...new Set(urls)].map(url=>{
      const review=reviewByUrl.get(url);
      const corroborated=review?.status==='corroborated';
      const status=review?.status==='contradicted_hearing'?'Hearing discrepancy'
        :review?.status==='related_executive_session'?'Related executive session'
        :review?.status==='unverified_authorship'?'Author unverified'
        :review?.status==='unverified_hearing_date'?'Hearing unverified'
        :review?.status==='unverified_scanned'?'Scanned file unverified':'Link unreviewed';
      return <li key={url} className="archive-source-meta">
        <PublicLink url={url}>{corroborated?'Publisher statement':'Publisher-listed file'}</PublicLink>
        {!corroborated&&<span> · {status}{review?.reason&&` · ${review.reason}`}</span>}
      </li>;
    })}
  </ul>;
}

export function DirectoryEvidence({cards,onWitness}: {cards?: any[];onWitness?:(key:string)=>void}) {
  if (!cards?.length) return null;
  const notices=new Map<string,any>();
  const sources=new Map<string,any>();
  const references=new Map<string,any>();
  for (const card of cards) {
    if (card.witness_type==='postponed_listing') {
      notices.set(card.page_url || card.witness_key,card);
      continue;
    }
    if (card.page_url) sources.set(card.page_url,card);
    for (const item of card.directory_hearings ?? []) {
      // An already linked hearing has its own card. Retain statement links.
      if (item.url && (!item.witness_key || item.statement_witness_key)) {
        references.set(JSON.stringify([item.url,item.statement_witness_key]),item);
      }
    }
  }
  return <>
    {notices.size>0 && <section className="archive-entity-section">
      <h3>Postponed hearings</h3>
      <ul>{[...notices].map(([key,card])=><li key={key}>
        <PublicLink url={card.page_url}>{card.meeting_title || 'View postponement notice'}</PublicLink>
        {card.meeting_date && <> · {day(card.meeting_date)}</>}
      </li>)}</ul>
    </section>}
    {(sources.size>0 || references.size>0) && <details className="archive-entity-section">
      <summary>Senate Banking sources</summary>
      <ul>
        {[...sources].map(([url,card])=><li key={url}>
          <PublicLink url={url}>{witnessLabel(card)} · Committee directory</PublicLink>
          {card.retirement_status==='retired' && ' · Retired'}
        </li>)}
        {[...references].map(([key,hearing])=><li key={key}>
          <PublicLink url={hearing.url}>{hearing.title || 'Committee hearing page'}</PublicLink>
          {hearing.statement_witness_key && onWitness && <>
            {' · '}<button type="button" className="explorer-text-button" onClick={()=>onWitness(hearing.statement_witness_key)}>Member statement</button>
          </>}
        </li>)}
      </ul>
    </details>}
  </>;
}

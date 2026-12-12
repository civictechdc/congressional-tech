import {publishedHearingPackageId} from '../reader/archive-entities.ts';
import {day, PublicLink} from './ArchiveRows.tsx';
import {committeeLabel, presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {ProfileHearingList} from './ProfileHearingList.tsx';
import {hearingDateText} from './witness-hearing-presentation.ts';

type Hearing = {event_id?:string|number; meeting_key?:string; title?:string; meeting_date?:string; committee_keys?:string[]; name_matched?:boolean};
type Document = {list_row:number; filename?:string; meeting_keys?:string[]; document_kind?:string[]; document_date?:string; committee_keys?:string[]};
type Publication = {id:string; copies:Document[]};

// Older prepared profiles omit the publication ID from appearances. A member's
// documents are an independent source. Never pair them to appearances by order.
export function memberPublications(documents:Document[]) {
  const groups = new Map<string,Publication>();
  const otherDocuments:Document[] = [];
  for (const doc of documents) {
    const pkg = doc.document_kind?.includes('published-hearing') && publishedHearingPackageId(doc.filename);
    if (!pkg || !Number.isSafeInteger(doc.list_row)) {
      otherDocuments.push(doc);
      continue;
    }
    const id = 'CHRG-' + pkg.slice(5).toLowerCase();
    const group = groups.get(id) ?? {id, copies:[]};
    if (!group.copies.some(item=>item.list_row===doc.list_row)) group.copies.push(doc);
    groups.set(id,group);
  }
  const publications = [...groups.values()].sort((a,b)=>day(b.copies[0].document_date).localeCompare(day(a.copies[0].document_date)));
  return {publications,otherDocuments};
}

export function MemberHearings({hearings, publications, catalog, onCommittee, onSelect, onHearing}:{
  hearings:Hearing[]; publications:Publication[]; catalog?:CommitteeCatalogInput;
  onCommittee?:(code:string)=>void; onSelect?:(row:number)=>void; onHearing?:(id:string)=>void;
}) {
  const committeeLinks = (codes:string[], date:string) => [...new Set(codes)].map(code =>
    <ExplorerLink key={code} tab="committees" field="committee" value={code} onOpen={onCommittee}>{committeeLabel(code,catalog,date)}</ExplorerLink>);
  const eventKey = (h:Hearing)=>String(h.event_id||h.meeting_key||'').trim();
  const listings = hearings.filter(h=>eventKey(h) || h.title?.trim() || h.meeting_date);
  const unmatched = hearings.length - listings.length;
  const byEvent = new Map(listings.filter(eventKey).map(h=>[eventKey(h),h]));
  const linked = new Map<string,Hearing>();
  const covered = new Set<string>();
  for (const {id,copies} of publications) {
    const ids = new Set(copies.flatMap(doc=>doc.meeting_keys ?? []).map(String));
    if (ids.size !== 1) continue;
    const event = byEvent.get([...ids][0]);
    if (event) {
      linked.set(id,event);
      covered.add(eventKey(event));
    }
  }
  const events = listings.filter(h=>!covered.has(eventKey(h)));
  return <>
    {(unmatched>0 || hearings.some(h=>h.name_matched)) && <details className="archive-entity-section">
      <summary>How these hearing records were matched</summary>
      {hearings.some(h=>h.name_matched) && <p>A name match suggests a possible appearance. It does not confirm that the member testified.</p>}
      {unmatched>0 && <p>The archive also has {unmatched} {unmatched===1?'listing':'listings'} without a hearing title, date or event link. Published records are listed separately using their document titles.</p>}
    </details>}
    {publications.length>0 && <section className="archive-entity-section">
      <h3>Published hearings ({publications.length})</h3>
      <ProfileHearingList items={publications} label="published hearings" catalog={catalog} placeholder="Topic, committee or year"
        entries={({id,copies})=>[linked.get(id) ?? {title:presentDocument(copies[0],undefined,undefined,undefined,catalog).title,
          meeting_date:day(copies[0].document_date),committee_keys:copies[0].committee_keys}]}>{page=><ul className="archive-entity-list">
        {page.map(({id,copies})=>{
          const doc=copies[0], meeting=linked.get(id);
          const date=day(meeting?.meeting_date ?? doc.document_date);
          const title=meeting?.title?.trim() || presentDocument(doc,undefined,undefined,undefined,catalog).title;
          return <li key={id}>
            {date && <time className="archive-hearing-date" dateTime={date}>{hearingDateText(date)}</time>}
            <strong>{meeting
              ? <ExplorerLink tab="hearings" field="hearing" value={eventKey(meeting)} onOpen={onHearing}>{title}</ExplorerLink>
              : <PublicLink url={'https://www.govinfo.gov/app/details/'+id}>{title}</PublicLink>}</strong>
            {meeting?.name_matched && <span className="archive-source-meta"> · Possible appearance</span>}
            <div className="archive-hearing-context">
              {committeeLinks(meeting?.committee_keys?.length ? meeting.committee_keys : doc.committee_keys ?? [], date)}
              {meeting && <PublicLink url={'https://www.govinfo.gov/app/details/'+id}>GovInfo</PublicLink>}
              {onSelect && copies.map((copy,i)=><button key={copy.list_row} type="button" className="explorer-text-button"
                onClick={()=>onSelect(copy.list_row)}>Open archived copy{copies.length>1?' '+(i+1):''}</button>)}
            </div>
          </li>;
        })}
      </ul>}</ProfileHearingList>
    </section>}
    {events.length>0 && <section className="archive-entity-section">
      <h3>Hearing listings ({events.length})</h3>
      <ProfileHearingList items={events} pageSize={25} label="hearings" catalog={catalog}
        entries={h=>[h]} placeholder="Topic, committee or year">{page=><ul className="archive-entity-list">
        {page.map((h,i)=>{
          const ev=eventKey(h);
          const date=day(h.meeting_date);
          const title=h.title?.trim() || (date ? 'Hearing on '+hearingDateText(date) : 'Hearing '+ev);
          return <li key={ev||i}>
            {date && h.title?.trim() && <time className="archive-hearing-date" dateTime={date}>{hearingDateText(date)}</time>}
            {ev ? <ExplorerLink tab="hearings" field="hearing" value={ev} onOpen={onHearing}>{title}</ExplorerLink> : title}
            {h.name_matched && <span className="archive-source-meta"> · Possible appearance</span>}
            {!!h.committee_keys?.length && <div className="archive-hearing-context">{committeeLinks(h.committee_keys,date)}</div>}
          </li>;
        })}
      </ul>}</ProfileHearingList>
    </section>}
  </>;
}

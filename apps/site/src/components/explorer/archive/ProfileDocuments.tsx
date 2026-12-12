import {day} from './ArchiveRows.tsx';
import {ExplorerLink} from './ExplorerLink.tsx';
import {RecordPage} from './RecordPage.tsx';
import {presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {hearingDateText, hearingDocumentLabels} from './witness-hearing-presentation.ts';

type Group = {event?:string; documents:any[]};

// Keep multi-event records independent. Never assign a document by date or title.
function groupPage(page:any[]) {
  const groups = new Map<string,Group>();
  for (const doc of page) {
    const event = doc.meeting_keys?.length === 1 ? String(doc.meeting_keys[0]) : undefined;
    const key = event ? 'event:'+event : 'row:'+doc.list_row;
    if (!groups.has(key)) groups.set(key,{event,documents:[]});
    groups.get(key)!.documents.push(doc);
  }
  return groups;
}

export function ProfileDocuments({documents,hearings,catalog,onSelect,onHearing}:{
  documents:any[]; hearings:any[]; catalog?:CommitteeCatalogInput;
  onSelect:(row:number)=>void; onHearing?:(key:string)=>void;
}) {
  const byEvent = new Map(hearings.map(h=>[String(h.event_id ?? h.meeting_key),h]));
  return <RecordPage items={documents} limit={20} label="documents">{page=>
    <ul className="archive-entity-list">
      {Array.from(groupPage(page),([key,{event,documents:docs}])=>{
        const hearing = event && byEvent.get(event);
        const date = day(hearing?.meeting_date);
        const records = docs.map(doc=>presentDocument(doc,undefined,undefined,undefined,catalog));
        const titles = records.map(p=>p.title);
        const labels = hearingDocumentLabels(records.map((p,i)=>({
          title: p.subtitle && titles.indexOf(p.title)!==titles.lastIndexOf(p.title) ? p.title+' · '+p.subtitle : p.title,
          filename:docs[i].filename, kinds:docs[i].document_kind,
        })));
        return <li key={key} className="archive-hearing-card">
          {event && <div className="archive-hearing-context">
            {date && <time dateTime={date}>{hearingDateText(date)}</time>}
            <ExplorerLink tab="hearings" field="hearing" value={event} onOpen={onHearing}>
              {hearing?.title || 'Open hearing'}
            </ExplorerLink>
          </div>}
          <ul className="archive-hearing-documents">
            {docs.map((doc,i)=>{
              const documentDate=day(doc.document_date);
              const metadata=[documentDate && documentDate!==date && hearingDateText(documentDate),records[i].format].filter(Boolean);
              return <li key={doc.list_row}>
                <button type="button" className="explorer-text-button archive-hearing-document-link"
                  onClick={()=>onSelect(doc.list_row)}>{labels[i]}</button>
                {metadata.length>0 && <span className="archive-source-meta">{metadata.join(' · ')}</span>}
              </li>;
            })}
          </ul>
        </li>;
      })}
    </ul>
  }</RecordPage>;
}

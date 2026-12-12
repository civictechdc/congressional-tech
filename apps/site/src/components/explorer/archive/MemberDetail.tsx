import {serviceHistory} from './member-service.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {RecordPage} from './RecordPage.tsx';
import {
  congressGovMemberUrl,
  formatChamber,
  formatSubject,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {PublicLink, day} from './ArchiveRows.tsx';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
import {MemberCommitteeAssignments} from './MemberCommitteeAssignments.tsx';
import {identityInputs} from './identity-inputs.ts';

export function MemberDetail({
  member,
  committeesCatalog,
  compact,
  onSelect,
  onHearing,
  onCommittee,
  onSubject,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
}:{
  member:any;
  committeesCatalog?:CommitteeCatalogInput;
  compact?:boolean;
  onSelect?:(row:number)=>void;
  onHearing?:(key:string)=>void;
  onCommittee?:(key:string)=>void;
  onSubject?:(key:string)=>void;
  onFilterDocuments?:()=>void;
  onInspect?:()=>void;
  onClose?:()=>void;
  closeLabel?:string;
}){
  if(!member)return null;
  const bio=String(member.bioguide_id??'');
  const terms:any[]=Array.isArray(member.terms)?member.terms:[];
  const committees:any[]=Array.isArray(member.roster_entries)&&member.roster_entries.length
    ?member.roster_entries
    :Array.isArray(member.committees)?member.committees:[];
  const hearings:any[]=Array.isArray(member.hearings)?member.hearings:[];
  const sponsoredBills:any[]=Array.isArray(member.sponsored_bills)?member.sponsored_bills:[];
  const documents:any[]=Array.isArray(member.documents)?member.documents:[];
  const congressGovUrl=member.name ? congressGovMemberUrl(bio,member.name) : null;
  const metaParts=[
    member.party,
    member.state?(member.district!=null?`${member.state}-${member.district}`:member.state):null,
    formatChamber(member.chamber),
  ].filter(Boolean);

  return <section className="archive-entity-card" aria-label="Member details" data-archive-entity="member">
    <header className="archive-entity-header">
      <h2>{member.name||bio}</h2>
      <div className="archive-entity-header-top">
        <p className="archive-detail-context">{metaParts.join(' · ')||'Member of Congress'}</p>
        <div className="archive-pill-list">
          {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
          {onFilterDocuments&&<ExplorerLink tab="documents" field="member" value={bio} onOpen={onFilterDocuments} className="archive-measure-pill">Find related documents</ExplorerLink>}
          {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Clear member filter'}</button>}
        </div>
      </div>
      {(member.official_url||congressGovUrl)&&<p className="archive-entity-meta">
        {member.official_url&&<PublicLink url={member.official_url}>Official website</PublicLink>}
        {member.official_url&&congressGovUrl&&<span aria-hidden="true"> · </span>}
        {congressGovUrl&&<PublicLink url={congressGovUrl}>Congress.gov profile</PublicLink>}
      </p>}
      {bio&&<SpicyEntitiesCard {...identityInputs('member', member)} initialResult={member.preparedIdentity} />}
    </header>

    <MemberCommitteeAssignments roster={committees} history={member.preparedIdentity?.memberAssignments ?? []}
      catalog={committeesCatalog} compact={compact} onCommittee={onCommittee}/>

    {sponsoredBills.length>0&&<div className="archive-entity-section">
      <h3>{compact ? 'Selected sponsored legislation' : `Sponsored legislation (${sponsoredBills.length})`}</h3>
      <RecordPage key={bio} items={compact ? sponsoredBills.slice(0,3) : sponsoredBills} limit={25} label="bills">{page=><ul className="archive-entity-list">
        {page.map((b:any)=>{
          const sk=String(b.subject_key??b.bill_id??'');
          return <li key={sk}>
            {sk
              ?<ExplorerLink tab="subjects" field="subject" value={sk} onOpen={onSubject}>
                  <strong>{formatSubject(sk,b)}</strong>{b.short_title||b.title?` — ${b.short_title||b.title}`:''}
                </ExplorerLink>
              :<span><strong>{formatSubject(sk,b)}</strong>{b.short_title||b.title?` — ${b.short_title||b.title}`:''}</span>}
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}

    {!compact&&hearings.length>0&&<div className="archive-entity-section">
      <h3>Hearing Appearances ({hearings.length})</h3>
      <RecordPage key={bio} items={hearings} limit={25} label="hearings">{page=><ul className="archive-entity-list">
        {page.map((h:any,i:number)=>{
          const ev=String(h.event_id??h.meeting_key??'');
          return <li key={ev||i}>
            {ev
              ?<ExplorerLink tab="hearings" field="hearing" value={ev} onOpen={onHearing}>{h.title||`Hearing ${ev}`}</ExplorerLink>
              :<span>{h.title||`Hearing ${ev}`}</span>}
            {h.meeting_date&&<span className="archive-source-meta"> · {day(h.meeting_date)}</span>}
            {h.name_matched&&<span className="archive-source-meta"> · name-matched</span>}
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}

    {!compact&&documents.length>0&&onSelect&&<div className="archive-entity-section">
      <h3>Related Documents ({documents.length})</h3>
      <RecordPage key={bio} items={documents} limit={20} label="documents">{page=><ul className="archive-entity-list">
        {page.map((doc:any)=>{
          const pres=presentDocument(doc,undefined,undefined,undefined,committeesCatalog);
          return <li key={doc.list_row}>
            <button type="button" className="explorer-text-button" onClick={()=>onSelect(doc.list_row)}>{pres.title}</button>
            <span className="archive-source-meta">
              {doc.document_date?` · ${day(doc.document_date)}`:''}
              {pres.kinds[0]?` · ${pres.kinds[0]}`:''}
              {pres.format?` (${pres.format})`:''}
            </span>
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}
    {!compact&&terms.length>0&&<details className="archive-entity-section">
      <summary>Congressional service · {terms.length} {terms.length===1?'term':'terms'}</summary>
      <ul className="archive-entity-list">
        {serviceHistory(terms).map((period,i)=><li key={i}>
          <strong>{period.description || 'Congressional term'}</strong>
          <span className="archive-source-meta"> · {period.period}</span>
        </li>)}
      </ul>
    </details>}

  </section>;
}

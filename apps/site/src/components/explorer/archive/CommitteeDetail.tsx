import {ExplorerLink} from './ExplorerLink.tsx';
import {RecordPage} from './RecordPage.tsx';
import {ProfileSources} from './ProfileSources.tsx';
import {useRef,useState} from 'react';
import {
  committeeLabel,
  congressLabel,
  formatChamber,
  formatCommitteeType,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {PublicLink, day} from './ArchiveRows.tsx';

export function CommitteeDetail({
  committee,
  committeesCatalog,
  compact,
  onSelect,
  onCommittee,
  onHearing,
  onMember,
  onCongressChange,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
}:{
  committee:any;
  committeesCatalog?:CommitteeCatalogInput;
  compact?:boolean;
  onSelect?:(row:number)=>void;
  onCommittee?:(key:string)=>void;
  onHearing?:(key:string)=>void;
  onMember?:(bioguideId:string)=>void;
  onCongressChange?:(congress:string)=>void;
  onFilterDocuments?:()=>void;
  onInspect?:()=>void;
  onClose?:()=>void;
  closeLabel?:string;
}){
  if(!committee)return null;
  const code=String(committee.committee_key??committee.system_code??'').toLowerCase();
  const displayName=committee.resolved_name||committee.current_name||committee.name||committeeLabel(code,committeesCatalog);
  const subcommittees:any[]=Array.isArray(committee.subcommittees)?committee.subcommittees:[];
  const allRosters:any[]=Array.isArray(committee.all_rosters)?committee.all_rosters:Array.isArray(committee.roster)?committee.roster:[];
  const hearings:any[]=Array.isArray(committee.hearings)?committee.hearings:[];
  const namesHistory:any[]=Array.isArray(committee.names)?committee.names:[];
  const congresses:number[]=Array.isArray(committee.roster_congresses)?committee.roster_congresses:[];
  const documents:any[]=Array.isArray(committee.documents)?committee.documents:[];

  const hearingSection=useRef<HTMLElement>(null);
  const [expandedCommittee,setExpandedCommittee]=useState('');
  const previewHearings=compact && expandedCommittee!==code;
  function openHearings(){
    setExpandedCommittee(code);
    hearingSection.current?.focus({preventScroll:true});
    hearingSection.current?.scrollIntoView({block:'start'});
  }
  const [localCongress,setLocalCongress]=useState<string>(committee.active_congress!=null?String(committee.active_congress):(congresses[0]!=null?String(congresses[0]):''));
  const selectedCongress=onCongressChange?(committee.active_congress!=null?String(committee.active_congress):''):localCongress;
  const roster:any[]=Array.isArray(committee.all_rosters)&&selectedCongress
    ?allRosters.filter((r:any)=>Number(r.congress)===Number(selectedCongress))
    :(Array.isArray(committee.roster)?committee.roster:allRosters);

  return <section className="archive-entity-card" aria-label="Committee details" data-archive-entity="committee">
    <header className="archive-entity-header">
      <h2>{displayName}</h2>
      <div className="archive-entity-header-top">
        <p className="archive-detail-context">
          {[
            formatChamber(committee.chamber),
            formatCommitteeType(committee.type||committee.committee_type),
          ].filter(Boolean).join(' · ')}
        </p>
        <div className="archive-pill-list">
          {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
          {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Clear committee filter'}</button>}
        </div>
      </div>
      <p className="archive-entity-meta">
        <ExplorerLink tab="documents" field="committee" value={code} onOpen={onFilterDocuments}>{Number(committee.doc_count??0).toLocaleString()} documents</ExplorerLink>
        <span aria-hidden="true"> · </span>
        {hearings.length>0
          ? <ExplorerLink tab="committees" field="committee" value={code} onOpen={openHearings}>{hearings.length.toLocaleString()} {hearings.length===1?'hearing':'hearings'}</ExplorerLink>
          : <span>{Number(committee.hearing_count??0).toLocaleString()} hearings</span>}
        {committee.url&&<>
          <span aria-hidden="true"> · </span>
          <PublicLink url={committee.url}>Committee website</PublicLink>
        </>}
        {committee.minority_url&&<>
          <span aria-hidden="true"> · </span>
          <PublicLink url={committee.minority_url}>Minority website</PublicLink>
        </>}
      </p>
      {committee.parent_key&&<p className="archive-source-meta">
        Parent committee:{' '}
        <ExplorerLink tab="committees" field="committee" value={String(committee.parent_key)} onOpen={onCommittee}>
          {committee.parent?.current_name||committeeLabel(committee.parent_key,committeesCatalog)}
        </ExplorerLink>
      </p>}
      {code && <ProfileSources identifiers={[{scheme:'house_committee',value:code.toUpperCase()}]} />}
    </header>

    {committee.jurisdiction&&<div className="archive-entity-section">
      <h3>Jurisdiction</h3>
      <p>{committee.jurisdiction}</p>
    </div>}

    {hearings.length>0&&<section ref={hearingSection} tabIndex={-1} className="archive-entity-section archive-hearings-target" aria-label="Committee hearings">
      <h3>{previewHearings ? 'Selected hearings' : `Hearings (${hearings.length})`}</h3>
      <RecordPage key={code} items={previewHearings ? hearings.slice(0,3) : hearings} limit={10} label="hearings">{page=><ul className="archive-entity-list">
        {page.map((h:any)=>{
          const ev=String(h.event_id??h.meeting_key??'');
          return <li key={ev}>
            {ev
              ?<ExplorerLink tab="hearings" field="hearing" value={ev} onOpen={onHearing}>{h.title||`Hearing ${ev}`}</ExplorerLink>
              :<span>{h.title||`Hearing ${ev}`}</span>}
            {h.meeting_date&&<span className="archive-source-meta"> · {day(h.meeting_date)}</span>}
          </li>;
        })}
      </ul>}</RecordPage>
    </section>}

    {subcommittees.length>0&&<details className="archive-entity-section">
      <summary>Subcommittees ({subcommittees.length})</summary>
      <div className="archive-pill-list">
        {subcommittees.map((sub:any,i:number)=>{
          const subCode=String(typeof sub==='string'?sub:(sub.committee_key??sub.system_code??'')).toLowerCase();
          const subLabel=typeof sub==='object'&&(sub.current_name||sub.name)?(sub.current_name||sub.name):committeeLabel(subCode,committeesCatalog);
          return subCode
            ?<ExplorerLink key={subCode} tab="committees" field="committee" value={subCode} onOpen={onCommittee}>{subLabel}</ExplorerLink>
            :<span key={subCode||i} className="archive-measure-pill">{subLabel}</span>;
        })}
      </div>
    </details>}

    {!compact&&roster.length>0&&<div className="archive-entity-section">
      <div className="archive-entity-section-header">
        <h3>Roster {selectedCongress?`(${congressLabel(selectedCongress)})`:''}</h3>
        {congresses.length>1&&<label className="archive-inline-select">
          <span>Congress: </span>
          <select value={selectedCongress} onChange={e=>onCongressChange?onCongressChange(e.target.value):setLocalCongress(e.target.value)}>
            {congresses.map(c=><option key={c} value={c}>{congressLabel(c)}</option>)}
          </select>
        </label>}
      </div>
      <RecordPage key={code+selectedCongress} items={roster} limit={15} label="members">{page=><ul className="archive-roster-list">
        {page.map((member:any,i:number)=>{
          const meta=[member.party,member.state,member.role&&member.role!=='Member'?member.role:null].filter(Boolean).join(', ');
          return <li key={member.bioguide_id||i}>
            {member.bioguide_id
              ?<ExplorerLink tab="members" field="member" value={String(member.bioguide_id)} onOpen={onMember}><strong>{member.name||member.bioguide_id}</strong></ExplorerLink>
              :<strong>{member.name||member.bioguide_id}</strong>}
            {meta&&<span className="archive-source-meta"> ({meta})</span>}
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}

    {!compact&&documents.length>0&&onSelect&&<div className="archive-entity-section">
      <h3>Recent Committee Documents ({documents.length})</h3>
      <RecordPage key={code} items={documents} limit={20} label="documents">{page=><ul className="archive-entity-list">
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
    {!compact&&namesHistory.length>1&&<details className="archive-entity-section">
      <summary>Committee name history ({namesHistory.length})</summary>
      <ul className="archive-entity-list">
        {namesHistory.map((h:any,i:number)=><li key={i}>
          <strong>{h.name}</strong>
          {(h.start||h.end||h.congress)&&<span className="archive-source-meta">
            {' '}({h.congress?`${h.congress}th Congress`:`${h.start||'…'} to ${h.end||'present'}`})
          </span>}
        </li>)}
      </ul>
    </details>}

  </section>;
}

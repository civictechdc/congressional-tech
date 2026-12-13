import {ProfileHearings} from './ProfileHearings.tsx';
import {hearingTimeline} from './hearing-timeline.ts';
import {
  congressGovBillUrl,
  congressGovNominationUrl,
  congressLabel,
  formatAmendmentId,
  formatBillStage,
  formatChamber,
  formatSubject,
  gpoBillUrl,
  presentDocument,
  spicyGovBillUrl,
  spicyRegsUrl,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {PublicLink, day} from './ArchiveRows.tsx';
import {hasSpicyGovEstimate,hasSpicyGovVote} from './spicygov-coverage.ts';
import {spicyGovProfileUrl} from './entity-resolvers.ts';
import {govInfoBillFile} from './govinfo-bill-file.ts';
import {subjectHeadline,isNomination} from './hearing-resources.ts';
import {RecordPage} from './RecordPage.tsx';
import {SubjectCommittees} from './SubjectCommittees.tsx';
import {ExplorerLink} from './ExplorerLink.tsx';
import {BillRedlinePreview} from './BillRedlinePreview.tsx';

export function SubjectDetail({
  subject,
  committeesCatalog,
  compact,
  onSelect,
  onHearing,
  onCommittee,
  onMember,
  onSubject,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
}:{
  subject:any;
  committeesCatalog?:CommitteeCatalogInput;
  compact?:boolean;
  onSelect?:(row:number)=>void;
  onHearing?:(key:string)=>void;
  onCommittee?:(key:string)=>void;
  onMember?:(bioguideId:string)=>void;
  onSubject?:(key:string)=>void;
  onFilterDocuments?:()=>void;
  onInspect?:()=>void;
  onClose?:()=>void;
  closeLabel?:string;
}){
  if(!subject)return null;
  const isNom=isNomination(subject);
  const key=String(subject.subject_key??subject.bill_id??subject.nomination_id??'');
  const label=formatSubject(key,subject);
  const heading=subjectHeadline(subject)||label;
  const official=isNom?subject.description:subject.title;
  const congressUrl=isNom?congressGovNominationUrl(subject):congressGovBillUrl(subject);
  const gpoUrl=isNom?null:gpoBillUrl(subject);
  const regsUrl=isNom?null:spicyRegsUrl(label);
  const billId=isNom?'':String(subject.bill_id??key).trim().toLowerCase();
  const spicyGovUrl=isNom && subject.spicyGovRevision
    ? spicyGovProfileUrl('nominations',subject.spicyGovRevision)
    : spicyGovBillUrl(billId);
  const cboEstimates:any[]=Array.isArray(subject.cbo_estimates)?subject.cbo_estimates:[];
  const votes:any[]=Array.isArray(subject.votes)?subject.votes:Array.isArray(subject.floor_votes)?subject.floor_votes:[];
  const amendments:any[]=Array.isArray(subject.amendments)?subject.amendments:[];
  const relatedBills:any[]=Array.isArray(subject.related_bills)?subject.related_bills:[];
  const nominees:any[]=Array.isArray(subject.nominees)?subject.nominees:[];
  const {hearings,otherDocuments:documents}=hearingTimeline(subject.hearings??[],subject.documents??[]);
  const sponsorDisplay=subject.sponsor_name||subject.sponsor_bioguide_id||'';

  const contextParts=[
    congressLabel(subject.congress),
    isNom?'Presidential Nomination':'Legislation',
    formatBillStage(subject.status||subject.stage),
    subject.policy_area,
  ].filter(Boolean);

  const documentGroups = new Map<string,any[]>();
  for (const [index,doc] of documents.entries()) {
    // A GovInfo package identifies a published bill version. Keep each archive copy accessible.
    const groupKey = govInfoBillFile(doc.filename)?.packageId ?? (doc.list_row == null ? 'unknown:'+index : 'row:'+doc.list_row);
    const group = documentGroups.get(groupKey) ?? [];
    if (doc.list_row == null || !group.some(item=>item.list_row===doc.list_row)) group.push(doc);
    documentGroups.set(groupKey,group);
  }
  return <section className="archive-entity-card" aria-label={isNom?'Nomination details':'Legislation details'} data-archive-entity={isNom?'nomination':'bill'}>
    <header className="archive-entity-header">
      <p className="archive-detail-context">{contextParts.join(' · ')}</p>
      <h2>{label}{heading&&heading!==label?` — ${heading}`:''}</h2>
      {official&&official!==heading&&<details className="archive-source-meta">
        <summary>{isNom?'Full nomination text':'Full bill title'}</summary><p>{official}</p>
      </details>}
      <p className="archive-entity-meta">
        {(subject.introduced_date||subject.received_date)&&<span>
          <strong>{isNom?'Received:':'Introduced:'}</strong> {day(subject.introduced_date||subject.received_date)}
        </span>}
        {sponsorDisplay&&<span>
          {(subject.introduced_date||subject.received_date)&&<span aria-hidden="true"> · </span>}
          <strong>Sponsor:</strong>{' '}
          {subject.sponsor_bioguide_id
            ?<ExplorerLink tab="members" field="member" value={String(subject.sponsor_bioguide_id)} onOpen={onMember}>
                {sponsorDisplay}
              </ExplorerLink>
            :<span>{sponsorDisplay}</span>}
          {(subject.sponsor_party||subject.sponsor_state)&&` (${[subject.sponsor_party,subject.sponsor_state].filter(Boolean).join('-')})`}
        </span>}
        {subject.organization&&<span>
          {((subject.introduced_date||subject.received_date)||sponsorDisplay)&&<span aria-hidden="true"> · </span>}
          <strong>Organization:</strong> {subject.organization}
        </span>}
      </p>
      {(subject.latest_action_date||subject.latest_action_text)&&<p className="archive-source-meta">
        <strong>Latest action{subject.latest_action_date?` (${day(subject.latest_action_date)})`:''}:</strong> {subject.latest_action_text||'Recorded'}
      </p>}
      {subject.public_law_number!=null&&subject.public_law_number!==''&&<p className="archive-source-meta">
        <strong>Public Law:</strong> {subject.public_law_number}
      </p>}
      <div className="archive-pill-list">
        {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
        {onFilterDocuments&&<button type="button" className="archive-measure-pill" onClick={onFilterDocuments}>Find related documents</button>}
        {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Clear subject filter'}</button>}
      </div>
      {(congressUrl||gpoUrl||regsUrl||spicyGovUrl)&&<details className="archive-profile-sources"><summary>Sources</summary><div className="archive-pill-list">
        {congressUrl&&<a className="archive-measure-pill" href={congressUrl} target="_blank" rel="noreferrer">Congress.gov</a>}
        {gpoUrl&&<a className="archive-measure-pill" href={gpoUrl} target="_blank" rel="noreferrer">Bill text on GPO GovInfo</a>}
        {regsUrl&&<a className="archive-measure-pill" href={regsUrl} target="_blank" rel="noreferrer">Search regulations on spicy-regs</a>}
        {spicyGovUrl&&<a className="archive-measure-pill" href={spicyGovUrl} target="_blank" rel="noreferrer">Explore on SpicyGov →</a>}
      </div></details>}
    </header>

    {nominees.length>0?<div className="archive-entity-section">
      <h3>Nominees ({nominees.length})</h3>
      <ul className="archive-entity-list">
        {(compact?nominees.slice(0,5):nominees).map((nom:any,i:number)=><li key={i}>
          <strong>{nom.name||`Part ${nom.ordinal??i+1}`}</strong>
          <span className="archive-source-meta">
            {' '}{[nom.position_title,nom.organization,nom.state,nom.nominee_count?`${nom.nominee_count} nominees`:null].filter(Boolean).join(' — ')}
          </span>
        </li>)}
      </ul>
    </div>:isNom&&<details className="archive-source-meta">
      <summary>Nominee coverage</summary>
      <p>Individual nominee details are unavailable in this release.</p>
    </details>}

    <SubjectCommittees subject={subject} catalog={committeesCatalog} nomination={isNom} compact={compact} onCommittee={onCommittee}/>

    {cboEstimates.length>0&&<div className="archive-entity-section">
      <h3>CBO Cost Estimates ({cboEstimates.length})</h3>
      <ul className="archive-entity-list">
        {cboEstimates.map((cbo:any,i:number)=>{
          const cboUrl=cbo.url||(cbo.publication_id?`https://www.cbo.gov/publication/${cbo.publication_id}`:null);
          const cboLabel=cbo.description||cbo.title||`CBO Estimate ${i+1}`;
          const cboDate=day(cbo.pub_date||cbo.date||cbo.published_date);
          const publicationId=String(cbo.publication_id??'').trim();
          const estimateUrl=hasSpicyGovEstimate(billId,publicationId)
            ?spicyGovProfileUrl('cbo_cost_estimates',{bill_id:billId,publication_id:publicationId})
            :null;
          return <li key={i}>
            {cboUrl?<PublicLink url={cboUrl}>{cboLabel}</PublicLink>:<strong>{cboLabel}</strong>}
            {cboDate&&<span className="archive-source-meta"> · {cboDate}</span>}
            {estimateUrl&&estimateUrl!==cboUrl&&<span> · <PublicLink url={estimateUrl}>Estimate on SpicyGov</PublicLink></span>}
          </li>;
        })}
      </ul>
    </div>}

    {!compact&&votes.length>0&&<div className="archive-entity-section">
      <h3>Floor Votes ({votes.length})</h3>
      <ul className="archive-entity-list">
        {votes.map((v:any,i:number)=>{
          const voteId=String(v.vote_id??'').trim();
          const voteUrl=hasSpicyGovVote(voteId)
            ?spicyGovProfileUrl('roll_call_votes',{vote_id:voteId}):null;
          return <li key={voteId||i}>
            <strong>{[formatChamber(v.chamber)||v.chamber,v.roll_number!=null?`Roll #${v.roll_number}`:null,v.result].filter(Boolean).join(' · ')||`Vote ${i+1}`}</strong>
            {v.date&&<span className="archive-source-meta"> · {day(v.date)}</span>}
            {v.question&&<span className="archive-source-meta"> — {v.question}</span>}
            {(v.yea!=null||v.nay!=null)&&<span className="archive-source-meta"> ({v.yea??0}–{v.nay??0})</span>}
            {v.url&&<>
              <span aria-hidden="true"> · </span>
              <PublicLink url={v.url}>Roll call</PublicLink>
            </>}
            {voteUrl&&voteUrl!==v.url&&<span> · <PublicLink url={voteUrl}>Vote on SpicyGov</PublicLink></span>}
          </li>;
        })}
      </ul>
    </div>}

    {!compact&&(subject.amendment_count>0||amendments.length>0)&&<div className="archive-entity-section">
      <h3>Amendments ({subject.amendment_count||amendments.length})</h3>
      {amendments.length>0&&<RecordPage items={amendments} limit={15} label="amendments">{page=><ul className="archive-entity-list">
        {page.map((amdt:any,i:number)=>{
          const amdtLabel=amdt.amendment_id
            ?formatAmendmentId(amdt.amendment_id)
            :`${amdt.type||amdt.amendment_type||'Amdt.'} ${amdt.number||amdt.amendment_number||i+1}`;
          const amdtSponsor=amdt.sponsor_name||amdt.sponsor_bioguide_id||'';
          return <li key={amdt.amendment_id||amdt.number||i}>
            <strong>{amdtLabel}</strong>
            {amdtSponsor&&<span className="archive-source-meta">
              {' ('}
              {amdt.sponsor_bioguide_id
                ?<ExplorerLink tab="members" field="member" value={String(amdt.sponsor_bioguide_id)} onOpen={onMember}>{amdtSponsor}</ExplorerLink>
                :amdtSponsor}
              {')'}
            </span>}
            {(amdt.purpose||amdt.description)&&<span className="archive-source-meta"> — {amdt.purpose||amdt.description}</span>}
          </li>;
        })}
      </ul>}</RecordPage>}
    </div>}

    {/* Additive optional producer boundary: current bill SQL emits legislative metadata + amendments;
        `redline_preview` / `amendment_blocks` activates automatically once publications emit structured redline blocks. */}
    {!compact&&!isNom&&(subject.redline_preview||subject.amendment_blocks)&&<BillRedlinePreview
      payload={subject.redline_preview??subject.amendment_blocks}
    />}

    {relatedBills.length>0&&<div className="archive-entity-section">
      <h3>Related Legislation ({relatedBills.length})</h3>
      <div className="archive-pill-list">
        {relatedBills.map((rb:any,i:number)=>{
          const rbKey=String(rb.subject_key??rb.bill_id??'');
          const rbLabel=formatSubject(rbKey,rb);
          return rbKey
            ?<ExplorerLink key={rbKey} tab="subjects" field="subject" value={rbKey} className="archive-measure-pill" onOpen={onSubject}>
                {rbLabel}{rb.relationship||rb.type?` (${rb.relationship||rb.type})`:''}
              </ExplorerLink>
            :<span key={rbKey||i} className="archive-measure-pill">{rbLabel}</span>;
        })}
      </div>
    </div>}

    {hearings.length>0&&<section className="archive-entity-section">
      <ProfileHearings key={key} hearings={hearings} compact={compact} catalog={committeesCatalog}
        onSelect={onSelect} onHearing={onHearing} onCommittee={onCommittee}/>
    </section>}

    {!compact&&documents.length>0&&onSelect&&<div className="archive-entity-section">
      <h3>Archived Documents ({documentGroups.size})</h3>
      <RecordPage items={[...documentGroups.entries()]} limit={20} label="archived documents">{page=><ul className="archive-entity-list">
        {page.map(([groupKey,copies])=>{
          const doc = copies[0];
          const pres = presentDocument(doc,undefined,undefined,undefined,committeesCatalog);
          return <li key={groupKey}>
            {copies.length===1 ? <>
              {doc.list_row != null ? <button type="button" className="explorer-text-button" onClick={()=>onSelect(doc.list_row)}>{pres.title}</button> : pres.title}
              <span className="archive-source-meta">{[day(doc.document_date),pres.format].filter(Boolean).map(value=>' · '+value)}</span>
            </> : <>
              <strong>{pres.title}</strong>
              <ul>{copies.map((copy,i)=><li key={copy.list_row ?? i}>
                {copy.list_row != null ? <button type="button" className="explorer-text-button" title={copy.filename} onClick={()=>onSelect(copy.list_row)}>
                  {String(copy.format ?? 'File').toUpperCase()} copy {i+1}
                </button> : (copy.filename || 'File '+(i+1))}{copy.document_date && <span className="archive-source-meta"> · {day(copy.document_date)}</span>}
              </li>)}</ul>
            </>}
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}
  </section>;
}

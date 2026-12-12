import {
  committeeLabel,
  congressLabel,
  formatChamber,
  formatDuration,
  formatMeetingType,
  formatSubject,
  presentDocument,
  spicyGovHearingUrl,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {PublicLink, RelationNotice, StatementDocuments, day} from './ArchiveRows.tsx';
import {ExplorerLink} from './ExplorerLink.tsx';
import {CitableReceipt} from './CitableReceipt.tsx';
import {savedCopy} from '../reader/archive-display.ts';
import {transcriptSourceLabel, witnessLabel, witnessMember, witnessRecordEntryLabel} from '../reader/archive-entities.ts';

function savedCaptionUrl(track: any, rawBase?: string) {
  if (rawBase && track?.sha256) {
    try {
      return savedCopy({saved_body: track.sha256, saved_suffix: track.suffix}, rawBase).url;
    } catch {
      // The original link remains available if the saved identity is invalid.
    }
  }
}

function RecordingObservations({observations}:{observations:any[]}){
  return <ul className="archive-entity-list">
    {observations.map((obs:any)=>{
      const youtube=/^youtube:([a-zA-Z0-9_-]+)$/.exec(obs.video_key??'');
      const url=obs.url||(youtube?`https://www.youtube.com/watch?v=${youtube[1]}`:null);
      const scope=obs.meeting_link?.scope;
      const label=scope==='package_context'?'Related package recording evidence'
        :scope==='event'?'Recording evidence for this event':'Original recording observation';
      const describe=[obs.status,obs.decision,obs.recording_scope].filter(Boolean).map(v=>String(v).replaceAll('_',' ')).join(' · ');
      return <li key={obs.match_id}>
        {url?<PublicLink url={url}>{label}</PublicLink>:<strong>{label}</strong>}
        {describe&&<span className="archive-source-meta"> · {describe}</span>}
        {obs.package_id&&<p className="archive-source-meta"><PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(obs.package_id)}`}>{obs.package_id}</PublicLink></p>}
        {obs.note&&<p className="archive-source-meta">{obs.note}</p>}
        {obs.source_ref&&<p className="archive-source-meta">Source <code>{obs.source_ref}</code></p>}
      </li>;
    })}
  </ul>;
}

function unlistedText(item:any):string|null{
  if(item?.listing_status!=='no_longer_listed')return null;
  return item.unlisted_since
    ?`No longer listed by Congress.gov since ${day(item.unlisted_since)}`
    :'No longer listed by Congress.gov';
}

export function HearingDetail({
  meeting,
  committeesCatalog,
  rawBase,
  releaseId,
  compact,
  onSelect,
  onCommittee,
  onSubject,
  onWitness,
  onMember,
  onPerson,
  onOrganization,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
}:{
  meeting:any;
  committeesCatalog?:CommitteeCatalogInput;
  rawBase?:string;
  releaseId?:string;
  compact?:boolean;
  onSelect?:(row:number)=>void;
  onCommittee?:(key:string)=>void;
  onSubject?:(key:string)=>void;
  onWitness?:(key:string)=>void;
  onMember?:(bioguideId:string)=>void;
  onPerson?:(personKey:string)=>void;
  onOrganization?:(orgId:string)=>void;
  onFilterDocuments?:()=>void;
  onInspect?:()=>void;
  onClose?:()=>void;
  closeLabel?:string;
}){
  if(!meeting)return null;
  const eventId=String(meeting.event_id??meeting.meeting_key??'');
  const dateOrCongress=meeting.meeting_date||meeting.congress;
  const committeeItems:any[]=Array.isArray(meeting.committees)&&meeting.committees.length
    ?meeting.committees
    :(meeting.committee_keys??[]).map((code:string)=>({
        committee_key:code,
        system_code:code,
        name:committeeLabel(code,committeesCatalog,dateOrCongress),
      }));
  const unlistedSubjects:any[]=Array.isArray(meeting.unlisted_subjects)?meeting.unlisted_subjects:[];
  const unlistedBySubjectKey=new Map<string,any>(
    unlistedSubjects.filter(u=>u?.subject_key).map(u=>[String(u.subject_key).toLowerCase(),u]),
  );
  const rawSubjects:any[]=Array.isArray(meeting.subjects)&&meeting.subjects.length
    ?meeting.subjects
    :(meeting.subject_keys??[]).map((sk:string)=>({subject_key:sk}));
  const seenSubjectKeys=new Set<string>();
  const subjects:any[]=[
    ...rawSubjects.map((sub:any)=>{
      const key=String(sub.subject_key??sub.bill_id??sub.nomination_id??'');
      if(key)seenSubjectKeys.add(key.toLowerCase());
      const u=key?unlistedBySubjectKey.get(key.toLowerCase()):undefined;
      return u?{...sub,listing_status:'no_longer_listed',last_listed_on:sub.last_listed_on??u.last_listed_on,unlisted_since:sub.unlisted_since??u.unlisted_since}:sub;
    }),
    ...unlistedSubjects
      .filter(u=>u?.subject_key&&!seenSubjectKeys.has(String(u.subject_key).toLowerCase()))
      .map(u=>({...u,listing_status:'no_longer_listed'})),
  ];
  const recordings:any[]=Array.isArray(meeting.videos)&&meeting.videos.length
    ?meeting.videos
    :Array.isArray(meeting.recordings)?meeting.recordings:[];
  const observations:any[]=meeting.recording_observations??[];
  const transcripts:any[]=Array.isArray(meeting.transcripts)?meeting.transcripts:[];
  const sittings:any[]=Array.isArray(meeting.sittings)?meeting.sittings:[];
  const witnesses:any[]=Array.isArray(meeting.witnesses)?meeting.witnesses:[];
  const publisherDocuments:any[]=meeting.document_references??[];
  const documents:any[]=Array.isArray(meeting.documents)?meeting.documents:[];
  const contextParts=[
    congressLabel(meeting.congress),
    formatChamber(meeting.chamber),
    formatMeetingType(meeting.meeting_type),
  ].filter(Boolean);
  const statusParts=[
    (meeting.publisher_status??meeting.status)?`Publisher status: ${meeting.publisher_status??meeting.status}`:null,
    `Outcome: ${meeting.outcome??'evidence unavailable in this release'}`,
  ].filter(Boolean);
  const publisherStatuses:any[]=meeting.publisher_status_observations??[];
  const relation=meeting.relation_states??{};
  const coverage=meeting.coverage??{};
  const witnessCount=witnesses.filter(w=>!witnessRecordEntryLabel(w.witness_type)).length;
  const shownWitnesses=compact?witnesses.slice(0,6):witnesses;

  const linkedDocumentRows = new Set([
    ...shownWitnesses.flatMap(w => (w.documents ?? []).map((d:any) => d.list_row)),
    ...transcripts.map(t => t.list_row),
  ].filter(row => row != null).map(Number));
  const otherDocuments = documents.filter(doc => doc.list_row == null || !linkedDocumentRows.has(Number(doc.list_row)));
  const coverageNotes = [
    ['Recordings',coverage.recording],['Witnesses',coverage.witnesses],
    ['Hearing documents',coverage.documents],['Transcripts',coverage.transcript],
  ].filter(([,state])=>['empty','unknown','unresolved','not_stated','confirmed_absent','not_public'].includes(state));

  return <section className="archive-entity-card" aria-label="Hearing details" data-archive-entity="hearing">
    <header className="archive-entity-header">
      <p className="archive-detail-context">{contextParts.join(' · ')||'Congressional Hearing'}</p>
      <h2>{meeting.title||`Hearing ${eventId}`}</h2>
      {meeting.meeting_date && <p className="archive-entity-meta"><strong>Date:</strong> {day(meeting.meeting_date)}</p>}
      <p className="archive-source-meta">{statusParts.join(' · ')}</p>
      <div className="archive-pill-list">
        {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
        {onFilterDocuments&&<button type="button" className="archive-measure-pill" onClick={onFilterDocuments}>Find related documents</button>}
        {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Close hearing details'}</button>}
      </div>
      {(meeting.outcome_reason || meeting.outcome_basis || publisherStatuses.length>0) && <details>
        <summary>How the hearing status was established</summary>
        {meeting.outcome_reason&&<p>{meeting.outcome_reason}</p>}
        {meeting.outcome_basis&&<p>Outcome evidence: {meeting.outcome_basis.replaceAll('_',' ')}{meeting.outcome_source_reference?` · ${meeting.outcome_source_reference}`:''}</p>}
        {publisherStatuses.length>0&&<ul>{publisherStatuses.map((obs:any,i:number)=><li key={i}>{obs.source}: {obs.status} · {day(obs.meeting_date)}{obs.record_sha?` · source ${obs.record_sha}`:''}</li>)}</ul>}
      </details>}
      {eventId && <details className="archive-profile-sources"><summary>Sources</summary>
        {spicyGovHearingUrl(meeting)&&<a href={spicyGovHearingUrl(meeting)!} target="_blank" rel="noreferrer">Explore on SpicyGov →</a>}
        <p>Hearing event ID · {eventId}</p>
      </details>}
      {!compact&&eventId&&<CitableReceipt kind="hearing" releaseId={releaseId} rawBase={rawBase} eventId={eventId}/>}
    </header>

    <RelationNotice label="Committee details" state={relation.committees}/>
    <RelationNotice label="Bill details" state={relation.bills}/>
    <RelationNotice label="Nomination details" state={relation.nominations}/>
    <RelationNotice label="Coverage details" state={relation.coverage}/>
    <RelationNotice label="Recordings" state={relation.recordings}/>
    <RelationNotice label="Witnesses" state={relation.witnesses}/>


    {committeeItems.length>0&&<div className="archive-entity-section">
      <h3>Committees</h3>
      <div className="archive-pill-list">
        {committeeItems.map((c:any)=>{
          const code=String(c.committee_key??c.system_code??'').toLowerCase();
          const label=c.resolved_name||c.name||committeeLabel(code,committeesCatalog,dateOrCongress);
          return <span key={code} className="archive-pill-group">
            {code
              ?<ExplorerLink className="archive-measure-pill" tab="committees" field="committee" value={code} onOpen={onCommittee}>{label}</ExplorerLink>
              :<span className="archive-measure-pill">{label}</span>}
          </span>;
        })}
      </div>
    </div>}

    {sittings.length>0&&<div className="archive-entity-section">
      <h3>Sittings &amp; Location</h3>
      <ul className="archive-entity-list">
        {sittings.map((s:any,i:number)=>{
          const bldgRoom=[s.building,s.room].filter(Boolean).join(' ');
          const loc=s.place||[bldgRoom,s.location,s.address].filter(Boolean).join(', ');
          const when=s.datetime||s.date||s.start_time||s.start||'';
          return <li key={i}>
            {when&&<strong>{String(when)}</strong>}
            {when&&loc&&' — '}
            {loc&&<span>{loc}</span>}
          </li>;
        })}
      </ul>
    </div>}

    {subjects.length>0&&<div className="archive-entity-section">
      <h3>Subjects (Bills &amp; Nominations)</h3>
      <div className="archive-pill-list">
        {subjects.map((sub:any)=>{
          const key=String(sub.subject_key??sub.bill_id??sub.nomination_id??'');
          const label=formatSubject(key,sub);
          const title=sub.short_title||sub.title||sub.description||'';
          const subUnlisted=unlistedText(sub);
          return <span key={key} className="archive-subject-item">
            {key
              ?<ExplorerLink className="archive-measure-pill" tab="subjects" field="subject" value={key} onOpen={onSubject}>
                  {label}{title?` — ${title}`:''}
                </ExplorerLink>
              :<span className="archive-measure-pill">{label}{title?` — ${title}`:''}</span>}
            {subUnlisted&&<span className="archive-source-meta"> ({subUnlisted})</span>}
          </span>;
        })}
      </div>
    </div>}

    {recordings.length>0&&<div className="archive-entity-section">
      <h3>Video Recordings</h3>
      <ul className="archive-entity-list">
        {recordings.map((rec:any,i:number)=>{
          const duration=formatDuration(rec.duration_seconds);
          const label=rec.title||rec.source||rec.video_key||`Recording ${i+1}`;
          const rawTracks:any[]=Array.isArray(rec.tracks)?rec.tracks:Array.isArray(rec.transcripts)?rec.transcripts:[];
          const seenTracks=new Set<string>();
          const tracks=rawTracks.filter((t:any)=>{
            const k=String(typeof t==='string'?t:(t?.sha256||t?.url||[t?.label,t?.language,t?.format,t?.production].filter(Boolean).join(' · ')));
            if(!k||seenTracks.has(k))return false;
            seenTracks.add(k);
            return true;
          });
          const scopeTag=rec.recording_scope==='excerpt'?'excerpt':null;
          const metaParts=[rec.source,scopeTag,duration].filter(Boolean);
          return <li key={rec.video_key||rec.video_id||i} data-recording-key={rec.video_key||undefined}>
            {rec.url?<PublicLink url={rec.url}>{label}</PublicLink>:<strong>{label}</strong>}
            {metaParts.length>0&&<span className="archive-source-meta"> ({metaParts.join(', ')})</span>}
            {tracks.length>0&&<span className="archive-source-meta">
              <span aria-hidden="true"> · </span>
              Captions: {tracks.map((t:any,ti:number)=>{
                const tLabel=typeof t==='string'?t:([t.label,t.language,t.format,t.production].filter(Boolean).join(' · ')||'Captions');
                const savedUrl=savedCaptionUrl(t,rawBase);
                const url=savedUrl||t?.url;
                const savedPlaylist=savedUrl&&t?.format==='m3u8';
                return <span key={ti}>
                  {ti>0&&', '}
                  {url?<PublicLink url={url} download={Boolean(savedPlaylist)}>{savedPlaylist?'Download saved HLS playlist':tLabel}</PublicLink>:<span>{tLabel}</span>}
                  {savedPlaylist&&<span> ({tLabel}). Playback is unavailable here.</span>}
                </span>;
              })}
            </span>}
          </li>;
        })}
      </ul>
    </div>}

    <RelationNotice label="Recording associations" state={meeting.recording_associations_state}/>
    {observations.length>0&&<div className="archive-entity-section">
      <h3>Recording evidence</h3>
      <RecordingObservations observations={observations}/>
    </div>}

    {(meeting.original_package_observations??[]).map((group:any)=><details key={group.package_id} className="archive-entity-section">
      <summary>Original package observations for {group.package_id}</summary>
      <p className="archive-source-meta">These observations describe the package. Hearing associations are unavailable in this release.</p>
      <RecordingObservations observations={group.observations}/>
    </details>)}

    {transcripts.length>0&&<div className="archive-entity-section">
      <h3>Transcripts and captions</h3>
      <ul className="archive-entity-list">
        {transcripts.map((tr:any,i:number)=>{
          const sourceLabel=transcriptSourceLabel(tr);
          const label=tr.title||tr.jacket_number||tr.package_id||(tr.source==='captions'?tr.video_key:null)||`${sourceLabel} ${i+1}`;
          const sourceContext=[sourceLabel,...(tr.source==='captions'
            ?[tr.language,...(Array.isArray(tr.formats)?tr.formats:[]),tr.production]:[])].filter(Boolean).join(' · ');
          const hasRow=tr.list_row!=null&&Number.isSafeInteger(Number(tr.list_row));
          return <li key={tr.jacket_number||i}>
            {hasRow&&onSelect
              ?<button type="button" className="explorer-text-button" onClick={()=>onSelect(Number(tr.list_row))}>{label}</button>
              :tr.url?<PublicLink url={tr.url}>{label}</PublicLink>
                :tr.package_id?<PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(tr.package_id)}`}>{label}</PublicLink>:<span>{label}</span>}
            {tr.jacket_number&&tr.title&&<span className="archive-source-meta"> (Jacket {tr.jacket_number})</span>}
            <span className="archive-source-meta"> · {sourceContext}</span>
          </li>;
        })}
      </ul>
    </div>}

    {witnesses.length>0&&<div className="archive-entity-section">
      <h3>{witnessCount===witnesses.length?`Witnesses (${witnessCount})`:`Witnesses and record entries (${witnessCount} on the roster)`}</h3>
      <ul className="archive-witness-list">
        {shownWitnesses.map((w:any,i:number)=>{
          const wKey=w.witness_key||w.name_key||'';
          const recordLabel=witnessRecordEntryLabel(w.witness_type);
          const label=witnessLabel(w)||wKey;

          const docs:any[]=Array.isArray(w.documents)?w.documents:[];
          const named=witnessMember(w);
          const wUnlisted=unlistedText(w);
          const wOrgLinks:any[]=Array.isArray(w.org_links)?[...new Map(w.org_links.filter((l:any)=>l?.org_id).map((l:any)=>[String(l.org_id),l])).values()]:[];
          const linkedEmployer = wOrgLinks.some(link => [link.raw_text,link.display_name].includes(w.organization));
          const roleParts=[w.position,label===w.organization||linkedEmployer?null:w.organization,
            w.on_behalf_of?`on behalf of ${w.on_behalf_of}`:null].filter(Boolean);
          return <li key={`${wKey}-${i}`} className="archive-witness-item">
            <div className="archive-witness-header">
              {w.panel!=null&&<span className="archive-witness-panel">{recordLabel ? String(w.panel) : `Panel ${w.panel}`}: </span>}
              {wKey
                ?<ExplorerLink tab="witnesses" field="witness" value={String(wKey)} onOpen={onWitness}><strong>{label}</strong></ExplorerLink>
                :<strong>{label}</strong>}
              {w.person_key&&<>
                <span aria-hidden="true"> · </span>
                <ExplorerLink tab="witnesses" field="person" value={String(w.person_key)} onOpen={onPerson}>All appearances</ExplorerLink>
              </>}
              {wOrgLinks.length>0&&wOrgLinks.map((link:any)=><span key={link.org_id}>
                <span aria-hidden="true"> · </span>
                <ExplorerLink tab="organizations" field="org" value={String(link.org_id)} onOpen={onOrganization}>
                  {link.display_name||link.raw_text||link.org_id}
                </ExplorerLink>
              </span>)}
              {named&&<>
                <span aria-hidden="true"> · </span>
                <ExplorerLink tab="members" field="member" value={named.bioguide_id} onOpen={onMember}>
                  {named.name_matched?'View member profile (matched by name)':'View member profile'}</ExplorerLink>
              </>}
              {wUnlisted&&<span className="archive-source-meta"> · {wUnlisted}</span>}
            </div>
            {recordLabel&&w.name&&<p className="archive-source-meta">{recordLabel}</p>}
            <StatementDocuments urls={w.statement_document_urls} reviews={w.statement_document_reviews} />
            {roleParts.length>0&&<p className="archive-source-meta">{roleParts.join(' — ')}</p>}
            {docs.length>0&&onSelect&&<div className="archive-witness-docs">
              <span className="archive-source-meta">{w.witness_type==='member_statement'?'Archived member statements':'Submitted documents'}: </span>
              {docs.map((doc:any,di:number)=>{
                const pres=presentDocument(doc,undefined,undefined,undefined,committeesCatalog);
                return <span key={doc.list_row}>
                  {di>0&&<span aria-hidden="true"> · </span>}
                  <button type="button" className="explorer-text-button" onClick={()=>onSelect(doc.list_row)}>{pres.title}</button>
                </span>;
              })}
            </div>}
          </li>;
        })}
      </ul>
    </div>}

    {!compact&&publisherDocuments.length>0&&<div className="archive-entity-section">
      <h3>Documents listed by Congress.gov</h3>
      <ul className="archive-entity-list">
        {publisherDocuments.map((ref:any,i:number)=>{
          const refUnlisted=unlistedText(ref);
          const label=ref.name||ref.description||ref.url;
          return <li key={`${ref.collection}-${ref.listing_status??'listed'}-${ref.ordinal}-${ref.url??i}`}>
            {ref.url?<PublicLink url={ref.url}>{label}</PublicLink>:label&&<strong>{label}</strong>}
            <span className="archive-source-meta"> · {ref.collection==='witnessDocuments'?'Witness document':'Meeting document'}
              {ref.role&&` · ${ref.role}`}
              {ref.format&&` · Publisher format ${ref.format}`}
              {refUnlisted&&` · ${refUnlisted}`}
            </span>
            {ref.description&&ref.name&&<p className="archive-source-meta">{ref.description}</p>}
          </li>;
        })}
      </ul>
    </div>}

    {otherDocuments.length>0&&onSelect&&<div className="archive-entity-section">
      <h3>{otherDocuments.length < documents.length ? 'Other hearing documents' : 'Hearing Documents'} ({otherDocuments.length})</h3>
      <ul className="archive-entity-list">
        {otherDocuments.slice(0,compact?3:25).map((doc:any)=>{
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
      </ul>
    </div>}
    {(coverageNotes.length>0 || (meeting.recording_associations_state==='ready'&&!observations.length)) && <details className="archive-source-meta">
      <summary>What the hearing sources cover</summary>
      {coverageNotes.map(([label,state])=><RelationNotice key={label} label={label} coverage={state}/>)}
      {meeting.recording_associations_state==='ready'&&!observations.length && <p>The archive lists no supported recording associations for this hearing.</p>}
    </details>}
  </section>;
}

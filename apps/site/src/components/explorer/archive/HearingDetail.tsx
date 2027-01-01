import {PublicationLinks} from './HearingMaterials.tsx';
import {publicationId,publications,uniqueDocuments} from './hearing-timeline.ts';
import {
  committeeLabel,
  congressLabel,
  formatChamber,
  formatDuration,
  formatMeetingType,
  presentDocument,
  spicyGovHearingUrl,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {PublicLink, RelationNotice, StatementDocuments, day} from './ArchiveRows.tsx';
import {ExplorerLink} from './ExplorerLink.tsx';
import {CitableReceipt} from './CitableReceipt.tsx';
import {RecordPage} from './RecordPage.tsx';
import {hearingMedia, hearingDocuments, meetingStatusLabel, recordingUrl, subjectKey} from './hearing-resources.ts';
import {HearingSubjects} from './HearingSubjects.tsx';
import {WitnessDocumentList,appearanceListingNote as unlistedText} from './WitnessHearingSections.tsx';
import {hearingDateText} from './witness-hearing-presentation.ts';
import {savedCopy} from '../reader/archive-display.ts';
import {transcriptSourceLabel, witnessLabel, verifiedWitnessMember, witnessRecordEntryLabel} from '../reader/archive-entities.ts';
import {profileRole} from './profile-roles.ts';
import {normalizePersonKey} from '../reader/witness-labels.ts';

function savedCaptionUrl(track: any, rawBase?: string) {
  if (rawBase && track?.sha256) {
    try {
      return savedCopy({saved_body: track.sha256, saved_suffix: track.suffix}, rawBase).url;
    } catch {
      // The original link remains available if the saved identity is invalid.
    }
  }
}

function RecordingObservations({observations,linked}:{observations:any[];linked?:Set<string>}){
  return <ul className="archive-entity-list">
    {observations.map((obs:any)=>{
      const url=recordingUrl(obs);
      const scope=obs.meeting_link?.scope;
      const label=scope==='package_context'?'Related package recording evidence'
        :scope==='event'?'Recording evidence for this event':'Original recording observation';
      const describe=[obs.status,obs.decision,obs.recording_scope].filter(Boolean).map(v=>String(v).replaceAll('_',' ')).join(' · ');
      return <li key={obs.match_id}>
        {url && !linked?.has(url)?<PublicLink url={url}>{label}</PublicLink>:<strong>{label}</strong>}
        {describe&&<span className="archive-source-meta"> · {describe}</span>}
        {obs.package_id&&<p className="archive-source-meta"><PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(obs.package_id)}`}>{obs.package_id}</PublicLink></p>}
        {obs.note&&<p className="archive-source-meta">{obs.note}</p>}
        {obs.source_ref&&<p className="archive-source-meta">Source <code>{obs.source_ref}</code></p>}
      </li>;
    })}
  </ul>;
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
  const subjects:any[]=[];
  for (const sub of [...rawSubjects,...unlistedSubjects]) {
    const key=subjectKey(sub);
    if(key && seenSubjectKeys.has(key)) continue;
    seenSubjectKeys.add(key);
    const u=unlistedBySubjectKey.get(key);
    subjects.push(u?{...sub,listing_status:'no_longer_listed',last_listed_on:sub.last_listed_on??u.last_listed_on,unlisted_since:sub.unlisted_since??u.unlisted_since}:sub);
  }
  const {players:recordings,eventPages,unavailable}=hearingMedia(meeting);
  const observations:any[]=meeting.recording_observations??[];
  const allTranscripts:any[]=Array.isArray(meeting.transcripts)?meeting.transcripts:[];
  const spicyGovUrl=spicyGovHearingUrl(meeting);
  const transcripts=uniqueDocuments(allTranscripts.filter(t=>!publicationId(t)));
  const sittings=(meeting.sittings??[]).map((s:any)=>{
    const bldgRoom=[s.building,s.room].filter(Boolean).join(' ');
    const loc=s.place||[bldgRoom,s.location,s.address].filter(Boolean).join(', ');
    const when=s.datetime||s.date||s.start_time||s.start||'';
    return {loc,when:String(when)===day(meeting.meeting_date)?null:when};
  }).filter((s:any)=>s.when||s.loc);
  const witnesses:any[]=Array.isArray(meeting.witnesses)?meeting.witnesses:[];
  const documents=uniqueDocuments([...(meeting.documents??[]),...witnesses.flatMap(w=>w.documents??[])]);
  const prints=publications(documents,allTranscripts);
  const {citations,originals,remaining:publisherDocuments,unmatchedNominations}=hearingDocuments(meeting.document_references??[],subjects,documents);
  const status=meetingStatusLabel(meeting);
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
  // Join only resolved identities. Preserve distinct panels, roles and source listings.
  const roster = new Map<string,any[]>();
  for (const [index,w] of witnesses.entries()) {
    const identity=normalizePersonKey(w.person_key);
    const key=identity ? (witnessRecordEntryLabel(w.witness_type)??'witness')+':'+identity : 'row:'+index;
    const group=roster.get(key)??[];
    group.push(w);
    roster.set(key,group);
  }
  const groups=[...roster.values()];
  const witnessCount=groups.filter(([w])=>!witnessRecordEntryLabel(w.witness_type)).length;
  const shownWitnesses=compact?groups.slice(0,6):groups;
  const transcriptRows=new Set([...allTranscripts,...prints.flatMap(p=>p.copies)].map(t=>t.list_row).filter(Number.isSafeInteger));
  const owners=new Map<number,number>();
  for (const group of shownWitnesses) {
    for (const file of uniqueDocuments(group.flatMap(w=>w.documents??[]))) {
      owners.set(file.list_row,(owners.get(file.list_row)??0)+1);
    }
  }
  const otherDocuments=documents.filter(doc=>!transcriptRows.has(doc.list_row) && owners.get(doc.list_row)!==1);
  const coverageNotes = [
    ['Recordings',coverage.recording],['Witnesses',coverage.witnesses],
    ['Hearing documents',coverage.documents],['Transcripts',coverage.transcript],
  ].filter(([,state])=>['empty','unknown','unresolved','not_stated','confirmed_absent','not_public'].includes(state));

  return <section className="archive-entity-card" aria-label="Hearing details" data-archive-entity="hearing">
    <header className="archive-entity-header">
      <p className="archive-detail-context">{contextParts.join(' · ')||'Congressional Hearing'}</p>
      <h2>{meeting.title||`Hearing ${eventId}`}</h2>
      <p className="archive-entity-meta">{[meeting.meeting_date && hearingDateText(day(meeting.meeting_date)),status].filter(Boolean).join(' · ')}</p>
      <div className="archive-pill-list">
        {eventPages.map(item=><PublicLink key={item.url} url={item.url}>{item.label}</PublicLink>)}
        {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
        {onFilterDocuments&&<button type="button" className="archive-measure-pill" onClick={onFilterDocuments}>Find related documents</button>}
        {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Close hearing details'}</button>}
      </div>
      <details className="archive-profile-sources"><summary>Sources</summary>
        {spicyGovUrl&&<PublicLink url={spicyGovUrl}>Explore on SpicyGov →</PublicLink>}
        {eventId&&<p>Hearing event ID · {eventId}</p>}
        <p className="archive-source-meta">{statusParts.join(' · ')}</p>
        {meeting.outcome_reason&&<p>{meeting.outcome_reason}</p>}
        {meeting.outcome_basis&&<p>Outcome evidence · {meeting.outcome_basis.replaceAll('_',' ')}{meeting.outcome_source_reference?` · ${meeting.outcome_source_reference}`:''}</p>}
        {publisherStatuses.length>0&&<ul>{publisherStatuses.map((obs:any,i:number)=><li key={i}>{obs.source}: {obs.status} · {day(obs.meeting_date)}{obs.record_sha?` · source ${obs.record_sha}`:''}</li>)}</ul>}
        {originals.length>0 && <details><summary>Publisher links matching archived filenames ({originals.length})</summary>
          <ul>{originals.map((ref,i)=><li key={i}><PublicLink url={ref.url}>{ref.name||ref.description||ref.url.split('/').at(-1)}</PublicLink></li>)}</ul>
        </details>}
        {witnesses.some(w=>w.person_key&&w.witness_key)&&<details>
          <summary>Witness listings by source</summary>
          <ul>{witnesses.filter(w=>w.person_key&&w.witness_key).map((w,i)=><li key={i}>
            <ExplorerLink tab="witnesses" field="witness" value={w.witness_key} onOpen={onWitness}>
              {witnessLabel(w)} · {w.source==='congress_gov'?'Congress.gov':w.source==='house_xml'?'House committee':w.source||'Listing '+(i+1)}
            </ExplorerLink>
          </li>)}</ul>
        </details>}
        {unavailable.length>0&&<details>
          <summary>Recordings without a player or captions ({unavailable.length})</summary>
          <ul>{unavailable.map((r,i)=><li key={i}>{r.title||r.video_key||'Recording '+(i+1)} {formatDuration(r.duration_seconds)}</li>)}</ul>
        </details>}
        <RelationNotice label="Recording associations" state={meeting.recording_associations_state}/>
        {observations.length>0&&<div className="archive-entity-section">
          <h3>Recording evidence</h3>
          <RecordingObservations observations={observations} linked={new Set(recordings.map(r=>r.url))}/>
        </div>}

        {(meeting.original_package_observations??[]).map((group:any)=><details key={group.package_id} className="archive-entity-section">
          <summary>Original package observations for {group.package_id}</summary>
          <p className="archive-source-meta">These observations describe the package. Hearing associations are unavailable in this release.</p>
          <RecordingObservations observations={group.observations}/>
        </details>)}

      </details>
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
        {sittings.map(({when,loc}:any,i:number)=><li key={i}>
          {when&&<strong>{String(when)}</strong>}{when&&loc&&' — '}{loc&&<span>{loc}</span>}
        </li>)}
      </ul>
    </div>}

    <HearingSubjects subjects={subjects} citations={citations} onSubject={onSubject} compact={compact}/>

    {unmatchedNominations.length>0&&<details className="archive-entity-section">
      <summary>Nomination text from Congress.gov ({unmatchedNominations.length})</summary>
      <p>The meeting lists these names without enough information to verify which nomination record each belongs to.</p>
      <ul>{unmatchedNominations.map((r,i)=><li key={i}>{r.description||r.name}</li>)}</ul>
    </details>}

    {recordings.length>0&&<div className="archive-entity-section">
      <h3>Video Recordings</h3>
      <ul className="archive-entity-list">
        {recordings.map((rec:any,i:number)=>{
          const duration=formatDuration(rec.duration_seconds);
          const label=rec.label;
          const rawTracks:any[]=Array.isArray(rec.tracks)?rec.tracks:Array.isArray(rec.transcripts)?rec.transcripts:[];
          const seenTracks=new Set<string>();
          const tracks=rawTracks.filter((t:any)=>{
            const k=String(typeof t==='string'?t:(t?.sha256||t?.url||[t?.label,t?.language,t?.format,t?.production].filter(Boolean).join(' · ')));
            if(!k||seenTracks.has(k))return false;
            seenTracks.add(k);
            return true;
          });
          const scopeTag=rec.recording_scope==='excerpt'?'excerpt':null;
          const metaParts=[scopeTag,duration].filter(Boolean);
          return <li key={rec.video_key||rec.video_id||i} data-recording-key={rec.video_key||undefined}>
            {rec.url?<PublicLink url={rec.url} actionName="play_video"><span title={rec.title && rec.title!==meeting.title?rec.title:undefined}>{label}</span></PublicLink>:<strong>{label}</strong>}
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
                  {url?<PublicLink url={url} download={Boolean(savedPlaylist)} actionName={savedPlaylist?'download_captions':'open_captions'}>{savedPlaylist?'Download saved HLS playlist':tLabel}</PublicLink>:<span>{tLabel}</span>}
                  {savedPlaylist&&<span> ({tLabel}). Playback is unavailable here.</span>}
                </span>;
              })}
            </span>}
          </li>;
        })}
      </ul>
    </div>}

    {prints.length>0 && <section className="archive-entity-section">
      <h3>Published record{prints.length>1?'s':''}</h3>
      <PublicationLinks groups={prints} onSelect={onSelect}/>
    </section>}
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
              :tr.url?<PublicLink url={tr.url} actionName="open_transcript">{label}</PublicLink>
                :tr.package_id?<PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(tr.package_id)}`} actionName="open_transcript">{label}</PublicLink>:<span>{label}</span>}
            {tr.jacket_number&&tr.title&&<span className="archive-source-meta"> (Jacket {tr.jacket_number})</span>}
            <span className="archive-source-meta"> · {sourceContext}</span>
          </li>;
        })}
      </ul>
    </div>}

    {witnesses.length>0&&<div className="archive-entity-section">
      <h3>{witnessCount===groups.length?`Witnesses (${witnessCount})`:`Witnesses and record entries (${witnessCount} on the roster)`}</h3>
      <ul className="archive-witness-list">
        {shownWitnesses.map((listings,i)=>{
          const w=listings[0];
          const wKey=w.witness_key||w.name_key;
          const recordLabel=witnessRecordEntryLabel(w.witness_type);
          const label=w.name || w.organization || recordLabel ? witnessLabel(w) : 'Unnamed witness';
          const named=listings.map(verifiedWitnessMember).find(Boolean);
          const docs=new Map<number,any>();
          const roles=new Map<string,any>();
          for(const listing of listings){
            const signature=[listing.panel,profileRole(listing.position),listing.organization,listing.on_behalf_of,
              listing.listing_status,listing.unlisted_since,listing.org_links?.map((l:any)=>l.org_id)];
            roles.set(JSON.stringify(signature),listing);
            for(const doc of listing.documents??[]) if(owners.get(doc.list_row)===1 && !transcriptRows.has(doc.list_row))docs.set(doc.list_row,doc);
          }
          const files=[...docs.values()];
          return <li key={i} className="archive-witness-item">
            <div className="archive-witness-header">
              {w.person_key
                ?<ExplorerLink tab="witnesses" field="person" value={String(w.person_key)} onOpen={onPerson} title="All appearances"><strong>{label}</strong></ExplorerLink>
                :wKey?<ExplorerLink tab="witnesses" field="witness" value={String(wKey)} onOpen={onWitness}><strong>{label}</strong></ExplorerLink>
                  :<strong>{label}</strong>}
              {named&&<>
                <span aria-hidden="true"> · </span>
                <ExplorerLink tab="members" field="member" value={named.bioguide_id} onOpen={onMember}>
                  {named.name_matched?'Possible member match':'View member profile'}</ExplorerLink>
              </>}
            </div>
            {recordLabel&&w.name&&<p className="archive-source-meta">{recordLabel}</p>}
            {!recordLabel && w.testified===true && <p className="archive-source-meta">Testified</p>}
            {[...roles.values()].map((role,j)=>{
              const orgs:any[]=[...new Map((role.org_links??[]).filter((l:any)=>l.org_id).map((l:any)=>[l.org_id,l])).values()];
              const linked=(value:string)=>orgs.some(org=>[org.raw_text,org.display_name].includes(value));
              const parts=[role.panel!=null&&!recordLabel?'Panel '+role.panel:null,profileRole(role.position),
                !linked(role.organization)&&label!==role.organization&&role.organization,
                role.on_behalf_of&&!linked(role.on_behalf_of)&&'On behalf of '+role.on_behalf_of,unlistedText(role)].filter(Boolean);
              return (parts.length>0||orgs.length>0)&&<p key={j} className="archive-source-meta">
                {parts.join(' · ')}
                {orgs.map((link,k)=><span key={link.org_id}>
                  {(parts.length>0||k>0)&&' · '}{link.field==='on_behalf_of'&&'Representing '}
                  <ExplorerLink tab="organizations" field="org" value={String(link.org_id)} onOpen={onOrganization}>
                    {link.display_name||link.raw_text||'Organization profile'}
                  </ExplorerLink>
                </span>)}
              </p>;
            })}
            <StatementDocuments urls={listings.flatMap(r=>r.statement_document_urls??[])} reviews={listings.flatMap(r=>r.statement_document_reviews??[])} />
            {onSelect&&<WitnessDocumentList documents={files} label={'Documents for '+label} context={label}
              hearingDay={day(meeting.meeting_date)} committeesCatalog={committeesCatalog} onSelect={onSelect}/>}
          </li>;
        })}
      </ul>
    </div>}

    {!compact&&publisherDocuments.length>0&&<div className="archive-entity-section">
      <h3>Documents listed by Congress.gov</h3>
      <RecordPage items={publisherDocuments} limit={15} label="publisher documents">{page=><ul className="archive-entity-list">
        {page.map((ref:any,i:number)=>{
          const refUnlisted=unlistedText(ref);
          const label=ref.name||ref.description||ref.url?.split('/').at(-1)||ref.role;
          return <li key={`${ref.collection}-${ref.listing_status??'listed'}-${ref.ordinal}-${ref.url??i}`}>
            {ref.url?<PublicLink url={ref.url}>{label}</PublicLink>:label&&<strong>{label}</strong>}
            <span className="archive-source-meta"> · {ref.collection==='witnessDocuments'?'Witness document':'Meeting document'}
              {ref.role&&` · ${ref.role}`}
              {ref.format&&` · Publisher format ${ref.format}`}
              {refUnlisted&&` · ${refUnlisted}`}
            </span>
            {ref.description&&ref.name&&ref.description!==ref.name&&<p className="archive-source-meta">{ref.description}</p>}
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}

    {otherDocuments.length>0&&onSelect&&<div className="archive-entity-section">
      <h3>{otherDocuments.length < documents.length ? 'Other hearing documents' : 'Hearing Documents'} ({otherDocuments.length})</h3>
      <RecordPage items={otherDocuments} limit={compact?3:25} label="hearing documents">{page=><ul className="archive-entity-list">
        {page.map((doc:any)=>{
          const pres=presentDocument(doc,undefined,undefined,undefined,committeesCatalog);
          return <li key={doc.list_row}>
            <button type="button" className="explorer-text-button" onClick={()=>onSelect(doc.list_row)}>{pres.title}</button>
            <span className="archive-source-meta">
              {doc.document_date&&day(doc.document_date)!==day(meeting.meeting_date)?` · ${day(doc.document_date)}`:''}
              {pres.kinds[0]&&!pres.title.startsWith(pres.kinds[0])?` · ${pres.kinds[0]}`:''}
              {pres.format?` (${pres.format})`:''}
            </span>
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}
    {(coverageNotes.length>0 || (meeting.recording_associations_state==='ready'&&!observations.length)) && <details className="archive-source-meta">
      <summary>What the hearing sources cover</summary>
      {coverageNotes.map(([label,state])=><RelationNotice key={label} label={label} coverage={state}/>)}
      {meeting.recording_associations_state==='ready'&&!observations.length && <p>The archive lists no supported recording associations for this hearing.</p>}
    </details>}
  </section>;
}

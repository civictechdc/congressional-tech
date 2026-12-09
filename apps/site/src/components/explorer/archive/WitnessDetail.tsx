import {
  committeeLabel,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {DirectoryEvidence, PublicLink, StatementDocuments, day} from './ArchiveRows.tsx';
import {buildSpicyGovLinks} from './entity-resolvers.ts';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
import type {SpicyEntitiesLookupResponse} from './spicyentities-lookup.ts';
import {WitnessProfilesSections} from './WitnessProfilesSections.tsx';
import type {WitnessProfileData} from './witness-profiles-lookup.ts';
import {witnessLabel, witnessMember, witnessRecordEntryLabel} from '../reader/archive-entities.ts';

function unlistedText(item:any):string|null{
  if(item?.listing_status!=='no_longer_listed')return null;
  return item.unlisted_since
    ?`No longer listed by Congress.gov since ${day(item.unlisted_since)}`
    :'No longer listed by Congress.gov';
}

export function WitnessDetail({
  witness,
  committeesCatalog,
  compact,
  onSelect,
  onHearing,
  onWitness,
  onCommittee,
  onMember,
  onPerson,
  onOrganization,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
  witnessProfile,
  witnessProfilesUrl,
  spicyEntities,
  spicyEntitiesManifestUrl,
  spicyEntitiesPublicationUrl,
}:{
  witness:any;
  committeesCatalog?:CommitteeCatalogInput;
  compact?:boolean;
  onSelect?:(row:number)=>void;
  onHearing?:(key:string)=>void;
  onWitness?:(key:string)=>void;
  onCommittee?:(key:string)=>void;
  onMember?:(bioguideId:string)=>void;
  onPerson?:(personKey:string)=>void;
  onOrganization?:(orgId:string)=>void;
  onFilterDocuments?:()=>void;
  onInspect?:()=>void;
  onClose?:()=>void;
  closeLabel?:string;
  witnessProfile?:WitnessProfileData|null;
  witnessProfilesUrl?:string;
  spicyEntities?:SpicyEntitiesLookupResponse|null;
  spicyEntitiesManifestUrl?:string;
  spicyEntitiesPublicationUrl?:string;
}){
  if(!witness)return null;
  const organizations:string[]=Array.isArray(witness.organizations)?witness.organizations:witness.organization?[witness.organization]:[];
  const orgLinks:any[]=Array.isArray(witness.org_links)?witness.org_links:[];
  const uniqueOrgLinks=[...new Map(orgLinks.filter(l=>l?.org_id).map(l=>[String(l.org_id),l])).values()];
  const positions:string[]=Array.isArray(witness.positions)?witness.positions:witness.position?[witness.position]:[];
  const appearances:any[]=Array.isArray(witness.appearances)?witness.appearances:[];
  const documents:any[]=Array.isArray(witness.documents)?witness.documents:[];
  const shownAppearances=compact?appearances.slice(0,5):appearances;
  const recordLabel=witnessRecordEntryLabel(witness.witness_type);
  const named=witnessMember(witness);
  const witnessUnlisted=unlistedText(witness);
  const witnessKeys=[
    ...(witness.witness_key ? [String(witness.witness_key)] : []),
    ...appearances.map((a: any) => String(a?.witness_key ?? '').trim()).filter(Boolean),
  ];
  const hearingPageUrl=appearances.find((a:any)=>a?.page_url)?.page_url??witness.page_url??null;

  return <section className="archive-entity-card" aria-label={recordLabel||'Witness details'} data-archive-entity="witness">
    <header className="archive-entity-header">
      <div className="archive-entity-header-top">
        <p className="archive-detail-context">{recordLabel||'Congressional Witness'}</p>
        <div className="archive-pill-list">
          {witness.person_key&&onPerson&&<button type="button" className="archive-measure-pill" onClick={()=>onPerson(String(witness.person_key))}>Person page →</button>}
          {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
          {onFilterDocuments&&<button type="button" className="archive-measure-pill" onClick={onFilterDocuments}>Filter documents in Document Search</button>}
          {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Clear witness filter'}</button>}
        </div>
      </div>
      <h2>{witnessLabel(witness)}</h2>
      {witness.retirement_status==='retired'&&<p className="archive-source-meta">Retired</p>}
      {witnessUnlisted&&<p className="archive-source-meta">{witnessUnlisted}</p>}
      {witness.credentials&&<p className="archive-entity-meta"><strong>Credentials:</strong> {witness.credentials}</p>}
      {(uniqueOrgLinks.length>0||organizations.length>0)&&<p className="archive-entity-meta">
        <strong>Organizations:</strong>{' '}
        {uniqueOrgLinks.length>0&&onOrganization
          ?<span className="archive-pill-list">
              {uniqueOrgLinks.map((link:any)=><button key={link.org_id} type="button" className="archive-measure-pill" onClick={()=>onOrganization(String(link.org_id))}>
                {link.display_name||link.raw_text||link.org_id}
              </button>)}
            </span>
          :organizations.join(' · ')}
      </p>}
      {positions.length>0&&<p className="archive-entity-meta"><strong>Positions:</strong> {positions.join(' · ')}</p>}
      {named&&<p className="archive-entity-meta">
        <strong>Member of Congress:</strong>{' '}
        {onMember
          ?<button type="button" className="archive-measure-pill" onClick={()=>onMember(named.bioguide_id)}>
              View Member Profile ({named.name_matched?`${named.bioguide_id}, name-matched`:named.bioguide_id})
            </button>
          :<span>{named.name_matched?`${named.bioguide_id} (name-matched)`:named.bioguide_id}</span>}
        {(() => {
          const crossLinks = buildSpicyGovLinks([{scheme: 'bioguide', value: named.bioguide_id}]);
          return crossLinks.length > 0 ? <>{' '}<span className="archive-measure-pill"><PublicLink url={crossLinks[0].href}>{crossLinks[0].label}</PublicLink></span></> : null;
        })()}
      </p>}
      <SpicyEntitiesCard
        identifiers={named ? [{scheme: 'bioguide', value: named.bioguide_id}] : []}
        witnessKeys={witnessKeys}
        entityKind="person"
        manifestUrl={spicyEntitiesManifestUrl}
        publicationUrl={spicyEntitiesPublicationUrl}
        initialResult={spicyEntities}
        onWitness={onWitness}
      />
    </header>

    {witness.witness_type==='directory_evidence'&&<DirectoryEvidence cards={[witness]} onWitness={onWitness} />}
    <StatementDocuments urls={witness.statement_document_urls} reviews={witness.statement_document_reviews} />
    {appearances.length>0&&<div className="archive-entity-section">
      <h3>{recordLabel?'Related Hearings':'Hearing Appearances'} ({appearances.length})</h3>
      <ul className="archive-entity-list">
        {shownAppearances.map((app:any,i:number)=>{
          const ev=String(app.event_id??app.meeting_key??'').trim();
          const cleanTitle=String(app.meeting_title||app.title||'').trim().replace(/^[-–—]+\s+/,'').trim();
          const title=cleanTitle||(app.package_id?`Hearing Print ${app.package_id}`:(ev?`Hearing ${ev}`
            :app.page_url?'Committee hearing page':'Recorded Hearing Appearance'));
          const role=[app.position,app.organization,app.on_behalf_of?`on behalf of ${app.on_behalf_of}`:null].filter(Boolean).join(' — ');
          const appUnlisted=unlistedText(app);
          return <li key={ev||app.package_id||i}>
            {ev&&onHearing
              ?<button type="button" className="explorer-text-button" onClick={()=>onHearing(ev)}><strong>{title}</strong></button>
              :app.package_id
                ?<PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(String(app.package_id))}`}><strong>{title}</strong></PublicLink>
                :app.page_url
                  ?<PublicLink url={app.page_url}><strong>{title}</strong></PublicLink>
                  :<strong>{title}</strong>}
            {app.meeting_date&&<span className="archive-source-meta"> · {day(app.meeting_date)}</span>}
            {app.panel!=null&&<span className="archive-source-meta"> · {recordLabel ? String(app.panel) : `Panel ${app.panel}`}</span>}
            {appUnlisted&&<span className="archive-source-meta"> · {appUnlisted}</span>}
            {role&&<p className="archive-source-meta">{role}</p>}
            {Array.isArray(app.committee_keys)&&app.committee_keys.length>0&&<div className="archive-pill-list">
              {app.committee_keys.map((ck:string)=>onCommittee
                ?<button key={ck} type="button" className="archive-measure-pill" onClick={()=>onCommittee(ck)}>{committeeLabel(ck,committeesCatalog,app.meeting_date||app.congress)}</button>
                :<span key={ck} className="archive-measure-pill">{committeeLabel(ck,committeesCatalog,app.meeting_date||app.congress)}</span>)}
            </div>}
          </li>;
        })}
      </ul>
    </div>}

    <WitnessProfilesSections
      witnessKeys={witnessKeys}
      documents={documents}
      hearingPageUrl={hearingPageUrl}
      committeesCatalog={committeesCatalog}
      compact={compact}
      onSelect={onSelect}
      pointerUrl={witnessProfilesUrl}
      initialProfile={witnessProfile}
      spicyEntitiesManifestUrl={spicyEntitiesManifestUrl}
    />

    {!compact&&documents.length>0&&onSelect&&<div className="archive-entity-section">
      <h3>{witness.witness_type==='member_statement'?'Archived member statements':'Submitted Documents'} ({documents.length})</h3>
      <ul className="archive-entity-list">
        {documents.slice(0,20).map((doc:any)=>{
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
  </section>;
}

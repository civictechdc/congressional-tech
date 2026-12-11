import type {CommitteeCatalogInput} from './archive-metadata.ts';
import {appearanceListingNote, WitnessHearingSections} from './WitnessHearingSections.tsx';
import {DirectoryEvidence, PublicLink, StatementDocuments} from './ArchiveRows.tsx';
import {buildSpicyGovLinks} from './entity-resolvers.ts';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
import type {SpicyEntitiesLookupResponse} from './spicyentities-lookup.ts';
import {WitnessProfilesSections} from './WitnessProfilesSections.tsx';
import type {WitnessProfileData} from './witness-profiles-lookup.ts';
import {witnessLabel, witnessMember, witnessRecordEntryLabel} from '../reader/archive-entities.ts';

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
  const recordLabel=witnessRecordEntryLabel(witness.witness_type);
  const named=witnessMember(witness);
  const witnessUnlisted=appearanceListingNote(witness);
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
    <WitnessHearingSections
      appearances={appearances}
      documents={documents}
      heading={recordLabel ? 'Related Hearings' : 'Hearing Appearances'}
      witnessKey={witness.witness_key}
      recordLabel={recordLabel}
      compact={compact}
      committeesCatalog={committeesCatalog}
      onSelect={onSelect}
      onHearing={onHearing}
      onCommittee={onCommittee}
      otherHeading={witness.witness_type === 'member_statement' ? 'Other archived member statements' : 'Other documents'}
    />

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

  </section>;
}

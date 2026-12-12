import {ExplorerLink} from './ExplorerLink.tsx';
import {profileRoles} from './profile-roles.ts';
import {WitnessProfilesSections} from './WitnessProfilesSections.tsx';
import {disclosureWitnessKeys} from './witness-profiles-lookup.ts';
import release from '../../../../../explorer_mcp/server.json';
import type {CommitteeCatalogInput} from './archive-metadata.ts';
import {WitnessHearingSections} from './WitnessHearingSections.tsx';
import {DirectoryEvidence, day} from './ArchiveRows.tsx';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
import {identityInputs} from './identity-inputs.ts';
import {formatRankedName} from '../reader/archive-entities.ts';

const repository=release.repository.url;

function groupingExplanation(person:any):string{
  switch(person?.grouping_basis){
    case 'bioguide':
      return 'Appearances grouped by official Member of Congress Bioguide ID.';
    case 'name_organization':
      return 'Appearances grouped by exact normalized name and organization (with middle-initial and suffix guards).';
    case 'reviewed':
      return 'Appearances grouped or separated by a reviewed person-identity decision.';
    default:
      return 'Single witness appearance (not merged across hearings because organization or full name was unstated or ambiguous).';
  }
}

export function PersonDetail({
  person,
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
}:{
  person:any;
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
}){
  if(!person)return null;
  if(person.retired){
    const key=String(person.retired.key??person.person_key??'');
    const candidates:string[]=Array.isArray(person.retired.candidates)?person.retired.candidates:[];
    return <section className="archive-entity-card" aria-label="Person details" data-archive-entity="person">
      {person.retired.status==='ambiguous'&&candidates.length>0
        ?<p role="status" className="archive-removed-notice">
            The person link you followed ({key}) named a witness grouping that has since been split across multiple records:{' '}
            {candidates.map((cand:string,i:number)=><span key={cand}>
              {i>0&&', '}
              {onPerson
                ?<button type="button" className="explorer-text-button" onClick={()=>onPerson(cand)}>{cand}</button>
                :<code>{cand}</code>}
            </span>)}.
          </p>
        :<p role="status" className="archive-removed-notice">
            The person link you followed ({key}) named a witness grouping that is no longer active in this release.
          </p>}
    </section>;
  }

  const redirectedFrom:string|null=person.redirectedFrom??person.redirected_from??null;
  const displayName=formatRankedName(person.name,person.rank)||person.person_key;
  const nameVariants:string[]=Array.isArray(person.name_variants)?person.name_variants:[];
  const alternateNames=nameVariants.filter(n=>n&&n!==person.name&&n!==displayName);
  const ranks:string[]=Array.isArray(person.ranks)?person.ranks.map(String).filter(Boolean):(person.rank?[String(person.rank)]:[]);
  const organizations:string[]=Array.isArray(person.organizations)&&person.organizations.length
    ?person.organizations
    :person.organization?[String(person.organization)]:[];
  const orgLinks:any[]=Array.isArray(person.org_links)?[...new Map(person.org_links.filter((l:any)=>l?.org_id).map((l:any)=>[String(l.org_id),l])).values()]:[];
  const positions:string[]=profileRoles(Array.isArray(person.positions)?person.positions:[]);
  const singleAffiliation = positions.length === 1 && orgLinks.length === 1 && organizations.length <= 1;
  const hearingsId = 'person-hearings-'+person.person_key;
  const entries:any[]=Array.isArray(person.appearances)?person.appearances:[];
  const appearances=entries.filter(entry=>entry.witness_type!=='member_statement');
  const hasMemberStatements=entries.length>appearances.length;
  const documents:any[]=Array.isArray(person.documents)?person.documents:[];
  const issuesUrl=`${repository.replace(/\/+$/,'')}/issues`;

  return <section className="archive-entity-card" aria-label="Person details" data-archive-entity="person">
    {redirectedFrom&&<p role="status" className="archive-redirect-note">
      The person link you followed ({redirectedFrom}) now points to this person.
    </p>}
    <header className="archive-entity-header">
      <div className="archive-entity-header-top">
        <p className="archive-detail-context">Congressional witness</p>
        <div className="archive-pill-list">
          {onInspect&&<button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
          {onFilterDocuments&&<button type="button" className="archive-measure-pill" onClick={onFilterDocuments}>Find related documents</button>}
          {onClose&&<button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel||'Close person profile'}</button>}
        </div>
      </div>
      <h2>{displayName}</h2>

      {ranks.length>1&&<p className="archive-entity-meta"><strong>Recorded ranks:</strong> {ranks.join(' · ')}</p>}
      {person.credentials&&<p className="archive-entity-meta"><strong>Credentials:</strong> {person.credentials}</p>}
      {singleAffiliation && <p className="archive-entity-meta">Listed as {positions[0]} at{' '}
        <ExplorerLink tab="organizations" field="org" value={String(orgLinks[0].org_id)} onOpen={onOrganization}>{orgLinks[0].display_name || orgLinks[0].raw_text}</ExplorerLink>
      </p>}
      {!singleAffiliation && (orgLinks.length>0||organizations.length>0)&&<p className="archive-entity-meta">
        <strong>Organizations:</strong>{' '}
        {orgLinks.length>0
          ?<span className="archive-pill-list">
              {orgLinks.map((link:any)=><ExplorerLink key={link.org_id} tab="organizations" field="org" className="archive-measure-pill" value={String(link.org_id)} onOpen={onOrganization}>
                {link.display_name||link.raw_text||'Organization profile'}
              </ExplorerLink>)}
            </span>
          :organizations.join(' · ')}
      </p>}
      {!singleAffiliation && positions.length>0&&<p className="archive-entity-meta"><strong>{positions.length === 1 ? 'Role' : 'Roles'}:</strong> {positions.join(' · ')}</p>}
      {(person.first_seen_date||person.last_seen_date)&&<p className="archive-entity-meta">
        <strong>Appearances recorded:</strong>{' '}
        {person.first_seen_date&&person.last_seen_date&&day(person.first_seen_date)!==day(person.last_seen_date)
          ?`${day(person.first_seen_date)} to ${day(person.last_seen_date)}`
          :day(person.first_seen_date||person.last_seen_date)} in this profile
      </p>}
      {person.bioguide_id && onMember && <p className="archive-entity-meta">
        <button type="button" className="archive-measure-pill" onClick={()=>onMember(String(person.bioguide_id))}>View member profile</button>
      </p>}
      {entries.length > 0 && <button type="button" className="explorer-text-button" onClick={event => {
        const section = event.currentTarget.closest('[data-archive-entity="person"]')?.querySelector<HTMLElement>('.archive-hearings-target');
        section?.focus({preventScroll:true});
        section?.scrollIntoView({block:'start'});
      }}>Browse hearing appearances</button>}
      <SpicyEntitiesCard
        {...identityInputs('person', person)}
        initialResult={person.preparedIdentity}
      />
      <details className="archive-source-meta"><summary>About these appearances</summary>
        <p>{groupingExplanation(person)}</p>
        <p>Dates cover the witness records grouped here. Linked organizations can include earlier testimony from other records.</p>
        {person.positions?.length > positions.length && <p>Roles as recorded: {person.positions.join(' · ')}</p>}
        {alternateNames.length > 0 && <p>Recorded names: {alternateNames.join(' · ')}</p>}
      </details>
    </header>

    <DirectoryEvidence cards={person.directory_evidence} onWitness={onWitness} />
    <WitnessHearingSections
      sectionId={hearingsId}
      appearances={entries}
      documents={documents}
      heading={hasMemberStatements ? (appearances.length ? 'Hearing Appearances and Member Statements' : 'Member statements') : undefined}
      showMemberStatements={hasMemberStatements}
      compact={compact}
      committeesCatalog={committeesCatalog}
      personName={person.name}
      displayName={displayName}
      onSelect={onSelect}
      onHearing={onHearing}
      onOrganization={onOrganization}
      onWitness={onWitness}
      onCommittee={onCommittee}
    />

    <WitnessProfilesSections
      witnessKeys={disclosureWitnessKeys('person', person)}
      preparedDisclosures={person.preparedDisclosures}
      documents={documents}
      hearingPageUrl={entries.find(entry => entry?.page_url)?.page_url}
      committeesCatalog={committeesCatalog} compact={compact} onSelect={onSelect}
    />

    <footer className="archive-entity-section">
      <p className="archive-source-meta">
        Spot a wrong merge or split?{' '}
        <a href={issuesUrl} target="_blank" rel="noreferrer">Report a grouping correction on GitHub Issues</a>{' '}
        (reports are public).
      </p>
    </footer>
  </section>;
}

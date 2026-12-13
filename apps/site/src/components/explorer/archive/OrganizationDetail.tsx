import {HearingMaterials} from './HearingMaterials.tsx';
import {publicationId} from './hearing-timeline.ts';
import {organizationType} from './organization-type.ts';
import {ProfileHearingList} from './ProfileHearingList.tsx';
import {WitnessDocumentList} from './WitnessHearingSections.tsx';
import {profileRoles} from './profile-roles.ts';
import {RecordPage} from './RecordPage.tsx';
import {ExplorerLink} from './ExplorerLink.tsx';
import {appearanceListings, organizationHearings} from './organization-hearings.ts';
import {committeePageLabel, hearingDateText} from './witness-hearing-presentation.ts';
import taxonomy from '../../../../../../model/registries/ban-park-you-org-taxonomy.json';
import {
  committeeLabel,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {DirectoryEvidence, PublicLink, day} from './ArchiveRows.tsx';
import {CitableReceipt} from './CitableReceipt.tsx';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
import {identityInputs} from './identity-inputs.ts';

const parentLabels = new Map<string, string>(
  (taxonomy.parent_categories ?? []).map((p: any) => [String(p.id), String(p.label)]),
);
const categoryMeta = new Map<string, {label: string; parentLabel: string}>(
  (taxonomy.categories ?? []).map((c: any) => [
    String(c.id),
    {label: String(c.label), parentLabel: String(c.parent_label ?? '')},
  ]),
);

function formatTaxonomy(org: any): string | null {
  const catId = org?.taxonomy_category ? String(org.taxonomy_category) : '';
  const parentId = org?.taxonomy_parent ? String(org.taxonomy_parent) : '';
  const cat = catId ? categoryMeta.get(catId) : undefined;
  const parentLabel = (parentId ? parentLabels.get(parentId) : undefined) || cat?.parentLabel || parentId;
  const catLabel = cat?.label || catId;
  if (parentLabel && catLabel && parentLabel.toLowerCase() !== catLabel.toLowerCase()) {
    return `${parentLabel} — ${catLabel}`;
  }
  return catLabel || parentLabel || null;
}


const sources = new Map([
  ['house_xml','House committee'],['congress_gov','Congress.gov'],
  ['senate_page','Senate committee'],['mods','GovInfo'],
]);

export function OrganizationDetail({
  organization,
  committeesCatalog,
  rawBase,
  releaseId,
  compact,
  onSelect,
  onHearing,
  onWitness,
  onPerson,
  onCommittee,
  onOrganization,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
}: {
  organization: any;
  committeesCatalog?: CommitteeCatalogInput;
  rawBase?: string;
  releaseId?: string;
  compact?: boolean;
  onSelect?: (row: number) => void;
  onHearing?: (key: string) => void;
  onWitness?: (key: string) => void;
  onPerson?: (key: string) => void;
  onCommittee?: (key: string) => void;
  onOrganization?: (orgId: string) => void;
  onFilterDocuments?: () => void;
  onInspect?: () => void;
  onClose?: () => void;
  closeLabel?: string;
}) {
  if (!organization) return null;
  if (organization.retired) {
    const oldId = String(organization.retired.old_org_id ?? organization.org_id ?? '');
    return <section className="archive-entity-card" aria-label="Organization details" data-archive-entity="organization">
      <p role="status" className="archive-removed-notice">
        {organization.retired.event === 'unresolved'
          ? `The sources for organization ${oldId} do not identify a unique successor.`
          : `The organization link you followed (${oldId}) is no longer active in this release.`}
      </p>
    </section>;
  }

  const redirectedFrom: string | null = organization.redirectedFrom ?? organization.redirected_from ?? null;
  const childOrgs: any[] = Array.isArray(organization.child_orgs) ? organization.child_orgs : [];
  const appearances: any[] = Array.isArray(organization.appearances) ? organization.appearances : [];
  const documents: any[] = Array.isArray(organization.documents) ? organization.documents : [];
  const {hearings,docs,otherDocuments} = organizationHearings(appearances,documents);
  const hearingItems = compact ? hearings.slice(0,3) : hearings;
  const total = hearings.length.toLocaleString('en-US');
  const documentPage=(items:any[],label:string)=>(
    <RecordPage key={organization.org_id} items={items} limit={20} label={label}>{rows=><ul className="archive-entity-list">
        {rows.map((doc: any) => {
          const pres = presentDocument(doc, undefined, undefined, undefined, committeesCatalog);
          return <li key={doc.list_row}>
            <button type="button" className="explorer-text-button" onClick={() => onSelect?.(doc.list_row)}>{pres.title}</button>
            <span className="archive-source-meta">
              {doc.document_date ? ` · ${day(doc.document_date)}` : ''}
              {pres.kinds[0] ? ` · ${pres.kinds[0]}` : ''}
              {pres.format ? ` (${pres.format})` : ''}
            </span>
          </li>;
        })}
      </ul>}</RecordPage>
  );

  return <section className="archive-entity-card" aria-label="Organization details" data-archive-entity="organization">
    {redirectedFrom && <p role="status" className="archive-redirect-note">
      The organization link you followed ({redirectedFrom}) now points to this organization.
    </p>}
    <header className="archive-entity-header">
      <h2>{organization.display_name || organization.org_id}</h2>
      <div className="archive-entity-header-top">
        <p className="archive-detail-context">{organizationType(organization.kind) || 'Witness organization'}</p>
        <div className="archive-pill-list">
          {onInspect && <button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
          {onFilterDocuments && <ExplorerLink tab="documents" field="org" value={String(organization.org_id)} onOpen={onFilterDocuments} className="archive-measure-pill">Search indexed documents for this organization</ExplorerLink>}
          {onClose && <button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel || 'Close organization profile'}</button>}
        </div>
      </div>
      {organization.parent_org_id && <p className="archive-entity-meta">
        <strong>Parent organization:</strong>{' '}
        <ExplorerLink tab="organizations" field="org" value={String(organization.parent_org_id)} onOpen={onOrganization}>
          {organization.parent_org?.display_name || 'View parent organization'}
        </ExplorerLink>
      </p>}
      {childOrgs.length > 0 && <p className="archive-entity-meta">
        <strong>Sub-organizations:</strong>{' '}
        <span className="archive-pill-list">
          {childOrgs.map((child:any,i:number)=>child.org_id
            ? <ExplorerLink key={child.org_id} tab="organizations" field="org" value={String(child.org_id)} onOpen={onOrganization}>{child.display_name || 'View organization'}</ExplorerLink>
            : <span key={i}>{child.display_name}</span>)}
        </span>
      </p>}
      {docs.size>0 && onSelect && <details className="archive-entity-section">
        <summary>Find related documents ({docs.size.toLocaleString()})</summary>
        {documentPage([...docs.values()],'organization documents')}
      </details>}
      <SpicyEntitiesCard nativeSources
        {...identityInputs('organization', organization)}
        initialResult={organization.preparedIdentity}
      />
    </header>

    <DirectoryEvidence cards={organization.directory_evidence} onWitness={onWitness} />
    {hearings.length > 0 && <section className="archive-entity-section">
      <h3>Hearings ({total})</h3>
      {compact && hearings.length>hearingItems.length && <p className="archive-source-meta">Showing the first {hearingItems.length}.</p>}
      <ProfileHearingList key={organization.org_id} items={hearingItems} compact={compact} organization
        entries={hearing=>hearing.appearances} catalog={committeesCatalog}>
        {page=><ul className="archive-entity-list archive-hearing-cards" aria-label="Witness appearances">
          {page.map(hearing=>{
            const lead = hearing.appearances.find(a=>a.event_id) ?? hearing.appearances[0];
            const pageUrl = hearing.key.startsWith('page:') ? lead.page_url : null;
            const title = String(lead.meeting_title || lead.title || '').replace(/^[-–—]+\s+/, '').trim()
              || (pageUrl ? committeePageLabel(pageUrl) : hearing.packageId ? 'Published hearing' : hearing.event ? 'Open hearing' : 'Witness listing');
            const committees = [...new Set<string>(hearing.appearances.flatMap(a=>a.committee_keys ?? []))];
            const related = [...hearing.documents].map(row=>docs.get(row)!);
            const files = related.filter(doc=>!publicationId(doc));
            const date = day(lead.meeting_date);
            const groups = appearanceListings(hearing.appearances);
            const govInfo = /^CHRG-[a-z0-9-]+$/i.test(hearing.packageId)
              ? 'https://www.govinfo.gov/app/details/'+encodeURIComponent(hearing.packageId) : null;
            return <li key={hearing.key} className="archive-hearing-card">
              {date && <time className="archive-hearing-date" dateTime={date}>{hearingDateText(date)}</time>}
              <h4 className="archive-hearing-title">
                {hearing.event ? <ExplorerLink tab="hearings" field="hearing" value={hearing.event} onOpen={onHearing}>{title}</ExplorerLink>
                  : govInfo || pageUrl ? <PublicLink url={govInfo || pageUrl}>{title}</PublicLink> : title}
              </h4>
              {committees.length>0 && <div className="archive-hearing-context">{committees.map(code=>
                <ExplorerLink key={code} tab="committees" field="committee" value={code} onOpen={onCommittee}>{committeeLabel(code,committeesCatalog,lead.meeting_date || lead.congress)}</ExplorerLink>
              )}</div>}
              {groups.map((group,i)=>{
                const app = group[0];
                const name = app.witness_name || 'Witness record';
                const roles = profileRoles(group.map(a=>a.position));
                const employers = group.filter(a=>a.field==='on_behalf_of' && a.organization!==a.raw_text).map(a=>a.organization);
                const statement = group.every(a=>a.witness_type==='written_statement') && 'Written statement only';
                const context = [...new Set([statement,...roles,...employers].filter(Boolean))].join(' · ');
                return <div key={i} className="archive-org-witness">
                  {app.person_key ? <ExplorerLink tab="witnesses" field="person" value={app.person_key} onOpen={onPerson}>{name}</ExplorerLink>
                    : app.witness_key ? <ExplorerLink tab="witnesses" field="witness" value={app.witness_key} onOpen={onWitness}>{name}</ExplorerLink>
                    : <strong>{name}</strong>}
                  {context && <span className="archive-source-meta"> · {context}</span>}
                </div>;
              })}
              {files.length>0 && onSelect && <WitnessDocumentList documents={files} label="Hearing documents"
                context={title} hearingDay={date} committeesCatalog={committeesCatalog} onSelect={onSelect}/>}
              <HearingMaterials event={hearing.event} listing={lead} documents={related} onSelect={onSelect}
                linkedPackage={!hearing.event ? publicationId({package_id:hearing.packageId}) : undefined}/>
              <details className="archive-source-meta">
                <summary>Witness sources</summary>
                <ul>{hearing.appearances.map((a,i)=>{
                  const label = [sources.get(a.source) || 'Source listing',a.witness_name].filter(Boolean).join(' · ');
                  const details = [a.position,a.field==='on_behalf_of' && a.raw_text ? 'Representing '+a.raw_text : a.raw_text].filter(Boolean).join(' · ');
                  return <li key={i}>{a.witness_key
                    ? <ExplorerLink tab="witnesses" field="witness" value={a.witness_key} onOpen={onWitness}>{label}</ExplorerLink>
                    : label}{details && ' · '+details}</li>;
                })}</ul>
              </details>
            </li>;
          })}
        </ul>}
      </ProfileHearingList>
    </section>}

    {!compact && otherDocuments.length > 0 && onSelect && <div className="archive-entity-section">
      <h3>Other documents ({otherDocuments.length})</h3>
      {documentPage(otherDocuments,'other documents')}
    </div>}
    {!compact && organization.org_id && <div className="archive-entity-section">
      <CitableReceipt kind="organization" classification={formatTaxonomy(organization)} releaseId={releaseId} rawBase={rawBase} orgId={String(organization.org_id)} />
    </div>}
  </section>;
}

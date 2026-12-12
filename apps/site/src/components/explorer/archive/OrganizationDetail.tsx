import {RecordPage} from './RecordPage.tsx';
import {ExplorerLink} from './ExplorerLink.tsx';
import {appearanceListings, organizationHearings} from './organization-hearings.ts';
import {hearingDateText, hearingDocumentLabels} from './witness-hearing-presentation.ts';
import taxonomy from '../../../../../../model/registries/ban-park-you-org-taxonomy.json';
import {
  committeeLabel,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {DirectoryEvidence, day} from './ArchiveRows.tsx';
import {CitableReceipt} from './CitableReceipt.tsx';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
import {identityInputs} from './identity-inputs.ts';
import type {SpicyEntitiesLookupResponse} from './spicyentities-lookup.ts';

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


export function OrganizationDetail({
  organization,
  committeesCatalog,
  rawBase,
  releaseId,
  compact,
  onSelect,
  onHearing,
  onWitness,
  onCommittee,
  onOrganization,
  onFilterDocuments,
  onInspect,
  onClose,
  closeLabel,
  spicyEntities,
  spicyEntitiesManifestUrl,
  spicyEntitiesPublicationUrl,
}: {
  organization: any;
  committeesCatalog?: CommitteeCatalogInput;
  rawBase?: string;
  releaseId?: string;
  compact?: boolean;
  onSelect?: (row: number) => void;
  onHearing?: (key: string) => void;
  onWitness?: (key: string) => void;
  onCommittee?: (key: string) => void;
  onOrganization?: (orgId: string) => void;
  onFilterDocuments?: () => void;
  onInspect?: () => void;
  onClose?: () => void;
  closeLabel?: string;
  spicyEntities?: SpicyEntitiesLookupResponse | null;
  spicyEntitiesManifestUrl?: string;
  spicyEntitiesPublicationUrl?: string;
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
  const category = formatTaxonomy(organization);
  const kind = String(organization.kind || '').replaceAll('_',' ');
  const classification = category?.toLowerCase() === kind.toLowerCase() ? category : [category,kind].filter(Boolean).join(' · ');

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
        <p className="archive-detail-context">{classification || 'Witness organization'}</p>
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
      <SpicyEntitiesCard
        {...identityInputs('organization', organization)}
        manifestUrl={spicyEntitiesManifestUrl}
        publicationUrl={spicyEntitiesPublicationUrl}
        initialResult={spicyEntities ?? organization.preparedIdentity}
      />
    </header>

    <DirectoryEvidence cards={organization.directory_evidence} onWitness={onWitness} />
    {hearings.length > 0 && <section className="archive-entity-section">
      <h3>Hearings and appearances ({hearings.length})</h3>
      {compact && hearings.length>hearingItems.length && <p className="archive-source-meta">Showing the first {hearingItems.length}.</p>}
      <RecordPage key={organization.org_id} items={hearingItems} limit={10} label="appearances">{page=><ul className="archive-entity-list archive-hearing-cards" aria-label="Witness appearances">
        {page.map(hearing=>{
          const lead = hearing.appearances[0];
          const title = String(lead.meeting_title || lead.title || '').replace(/^[-–—]+\s+/, '').trim() || 'Witness appearance';
          const committees = [...new Set<string>(hearing.appearances.flatMap(a=>a.committee_keys ?? []))];
          const related = [...hearing.documents].map(row=>docs.get(row)!);
          const presentations = related.map(doc=>presentDocument(doc,undefined,undefined,undefined,committeesCatalog));
          const labels = hearingDocumentLabels(related.map((doc,i)=>({title:presentations[i].title,filename:doc.filename,kinds:doc.document_kind})));
          const date = day(lead.meeting_date);
          return <li key={hearing.key} className="archive-hearing-card">
            <h4 className="archive-hearing-title">
              {date && <time className="archive-hearing-date" dateTime={date}>{hearingDateText(date)}</time>}
              {hearing.event ? <ExplorerLink tab="hearings" field="hearing" value={hearing.event} onOpen={onHearing}>{title}</ExplorerLink> : title}
            </h4>
            {committees.length>0 && <div className="archive-hearing-context">{committees.map(code=>
              <ExplorerLink key={code} tab="committees" field="committee" value={code} onOpen={onCommittee}>{committeeLabel(code,committeesCatalog,lead.meeting_date || lead.congress)}</ExplorerLink>
            )}</div>}
            {appearanceListings(hearing.appearances).map((group,i)=>{
              const app = group[0], keys = [...new Set<string>(group.map(entry=>entry.witness_key).filter(Boolean))];
              const name = app.witness_name || 'Witness record';
              const behalf = app.field === 'on_behalf_of';
              const affiliation = behalf ? 'Representing '+(app.raw_text || organization.display_name) :
                app.raw_text && app.raw_text !== organization.display_name ? 'Listed as '+app.raw_text : null;
              const context = [app.position,behalf && app.organization !== app.raw_text ? app.organization : null,affiliation].filter(Boolean).join(' · ');
              return <div key={i}>
                {keys.length===1 ? <ExplorerLink tab="witnesses" field="witness" value={keys[0]} onOpen={onWitness}>{name}</ExplorerLink> : <strong>{name}</strong>}
                {context && <span className="archive-source-meta"> · {context}</span>}
                {keys.length>1 && <details><summary>{keys.length} witness listings</summary>
                  <ul>{keys.map((key,j)=><li key={key}><ExplorerLink tab="witnesses" field="witness" value={key} onOpen={onWitness}>{name} · source listing {j+1}</ExplorerLink></li>)}</ul>
                </details>}
              </div>;
            })}
            {related.length>0 && onSelect && <details><summary>{related.length===1?'1 hearing document':related.length+' hearing documents'}</summary>
              <ul>{related.map((doc,i)=><li key={doc.list_row}><button type="button" className="explorer-text-button" onClick={()=>onSelect(doc.list_row)}>{labels[i]}</button></li>)}</ul>
            </details>}
          </li>;
        })}
      </ul>}</RecordPage>
    </section>}

    {!compact && otherDocuments.length > 0 && onSelect && <div className="archive-entity-section">
      <h3>Other documents ({otherDocuments.length})</h3>
      {documentPage(otherDocuments,'other documents')}
    </div>}
    {!compact && organization.org_id && <div className="archive-entity-section">
      <CitableReceipt kind="organization" releaseId={releaseId} rawBase={rawBase} orgId={String(organization.org_id)} />
    </div>}
  </section>;
}

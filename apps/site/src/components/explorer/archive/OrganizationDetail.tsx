import {useState,type ReactNode} from 'react';
import taxonomy from '../../../../../../model/registries/ban-park-you-org-taxonomy.json';
import {
  committeeLabel,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {DirectoryEvidence, PublicLink, day} from './ArchiveRows.tsx';
import {CitableReceipt} from './CitableReceipt.tsx';
import {buildSpicyGovLinks, externalEntityIdUrl} from './entity-resolvers.ts';
import {SpicyEntitiesCard} from './SpicyEntitiesCard.tsx';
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

function externalIdUrl(scheme: string, value: string): string | null {
  return externalEntityIdUrl(scheme, value);
}

function RecordPage({items,limit,label,children}:{items:any[];limit:number;label:string;children:(rows:any[])=>ReactNode}) {
  const [page,setPage]=useState(0);
  const last=Math.max(0,Math.ceil(items.length/limit)-1);
  const current=Math.min(page,last),start=current*limit;
  return <>
    {children(items.slice(start,start+limit))}
    {last>0 && <nav className="explorer-pagination" aria-label={label+' pages'}>
      <button type="button" className="explorer-button" aria-label={'Previous '+label} disabled={!current} onClick={()=>setPage(current-1)}>Previous</button>
      <span aria-live="polite">{start+1}–{Math.min(start+limit,items.length)} of {items.length}</span>
      <button type="button" className="explorer-button" aria-label={'Next '+label} disabled={current===last} onClick={()=>setPage(current+1)}>Next</button>
    </nav>}
  </>;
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
  const externalIds: any[] = Array.isArray(organization.organization_ids) ? organization.organization_ids : [];
  const childOrgs: any[] = Array.isArray(organization.child_orgs) ? organization.child_orgs : [];
  const appearances: any[] = Array.isArray(organization.appearances) ? organization.appearances : [];
  const documents: any[] = Array.isArray(organization.documents) ? organization.documents : [];
  const appearanceItems = compact ? appearances.slice(0, 5) : appearances;
  const taxonomyLabel = formatTaxonomy(organization);

  return <section className="archive-entity-card" aria-label="Organization details" data-archive-entity="organization">
    {redirectedFrom && <p role="status" className="archive-redirect-note">
      The organization link you followed ({redirectedFrom}) now points to this organization.
    </p>}
    <header className="archive-entity-header">
      <div className="archive-entity-header-top">
        <p className="archive-detail-context">Witness Organization Profile</p>
        <div className="archive-pill-list">
          {onInspect && <button type="button" className="archive-measure-pill" onClick={onInspect}>Open full profile →</button>}
          {onFilterDocuments && <button type="button" className="archive-measure-pill" onClick={onFilterDocuments}>Filter documents in Document Search</button>}
          {onClose && <button type="button" className="archive-measure-pill" onClick={onClose}>{closeLabel || 'Close organization profile'}</button>}
        </div>
      </div>
      <h2>{organization.display_name || organization.org_id}</h2>
      {taxonomyLabel && <p className="archive-entity-meta"><strong>Category (Ban–Park–You):</strong> {taxonomyLabel}</p>}
      {organization.kind && <p className="archive-entity-meta"><strong>Kind:</strong> {String(organization.kind)}</p>}
      {organization.parent_org_id && <p className="archive-entity-meta">
        <strong>Parent organization:</strong>{' '}
        {onOrganization
          ? <button type="button" className="archive-measure-pill" onClick={() => onOrganization(String(organization.parent_org_id))}>
              {organization.parent_org?.display_name || organization.parent_org_id}
            </button>
          : <span>{organization.parent_org?.display_name || organization.parent_org_id}</span>}
      </p>}
      {childOrgs.length > 0 && <p className="archive-entity-meta">
        <strong>Sub-organizations:</strong>{' '}
        <span className="archive-pill-list">
          {childOrgs.map((child: any) => onOrganization
            ? <button key={child.org_id} type="button" className="archive-measure-pill" onClick={() => onOrganization(String(child.org_id))}>
                {child.display_name || child.org_id}
              </button>
            : <span key={child.org_id} className="archive-measure-pill">{child.display_name || child.org_id}</span>)}
        </span>
      </p>}
      {externalIds.length > 0 && <div className="archive-entity-meta">
        <strong>External identifiers:</strong>{' '}
        <RecordPage key={organization.org_id} items={externalIds} limit={20} label="identifiers">{rows=><span className="archive-pill-list">
          {rows.map((id: any, idx: number) => {
            const scheme = String(id.scheme ?? id.id_scheme ?? '').trim();
            const value = String(id.value ?? id.id_value ?? '').trim();
            const href = externalIdUrl(scheme, value);
            const text = scheme ? `${scheme}: ${value}` : value;
            return href
              ? <span key={`${scheme}:${value}:${idx}`} className="archive-measure-pill"><PublicLink url={href}>{text}</PublicLink></span>
              : <span key={`${scheme}:${value}:${idx}`} className="archive-measure-pill">{text}</span>;
          })}
        </span>}</RecordPage>
      </div>}
      {(() => {
        const crossLinks = buildSpicyGovLinks(
          externalIds.map((id: any) => ({
            scheme: String(id.scheme ?? id.id_scheme ?? '').trim(),
            value: String(id.value ?? id.id_value ?? '').trim(),
          })),
        );
        return crossLinks.length > 0 ? <div className="archive-entity-meta" data-spicyentities-cross-links="true">
          <strong>Also in SpicyGov:</strong>{' '}
          <span className="archive-pill-list">
            {crossLinks.map((link) => (
              <span key={link.href} className="archive-measure-pill"><PublicLink url={link.href}>{link.label}</PublicLink></span>
            ))}
          </span>
        </div> : null;
      })()}
      <SpicyEntitiesCard
        identifiers={externalIds.map((id: any) => ({
          scheme: String(id.scheme ?? id.id_scheme ?? '').trim(),
          value: String(id.value ?? id.id_value ?? '').trim(),
        }))}
        entityKind="organization"
        manifestUrl={spicyEntitiesManifestUrl}
        publicationUrl={spicyEntitiesPublicationUrl}
        initialResult={spicyEntities}
        onWitness={onWitness}
      />
      <p className="archive-source-meta">
        Organization ID: <code>{organization.org_id}</code> · {Number(organization.appearance_count ?? appearances.length)} linked witness {Number(organization.appearance_count ?? appearances.length) === 1 ? 'appearance' : 'appearances'}
      </p>
      {!compact && organization.org_id && <CitableReceipt kind="organization" releaseId={releaseId} rawBase={rawBase} orgId={String(organization.org_id)} />}
    </header>

    <DirectoryEvidence cards={organization.directory_evidence} onWitness={onWitness} />
    {appearances.length > 0 && <div className="archive-entity-section">
      <h3>Witness Appearances ({appearances.length})</h3>
      <RecordPage key={organization.org_id} items={appearanceItems} limit={20} label="appearances">{rows=><ul className="archive-entity-list" aria-label="Witness appearances">
        {rows.map((app: any, i: number) => {
          const ev = String(app.event_id ?? '').trim();
          const cleanTitle = String(app.meeting_title || app.title || '').trim().replace(/^[-–—]+\s+/, '').trim();
          const title = cleanTitle || (ev ? `Hearing ${ev}` : 'Recorded Witness Appearance');
          return <li key={`${app.witness_key}:${ev}:${app.field ?? ''}:${i}`}>
            {ev && onHearing
              ? <button type="button" className="explorer-text-button" onClick={() => onHearing(ev)}><strong>{title}</strong></button>
              : <strong>{title}</strong>}
            {app.meeting_date && <span className="archive-source-meta"> · {day(app.meeting_date)}</span>}
            {app.witness_key && <>
              <span aria-hidden="true"> · </span>
              {onWitness
                ? <button type="button" className="archive-measure-pill" onClick={() => onWitness(String(app.witness_key))}>{app.witness_name || app.witness_key}</button>
                : <span>{app.witness_name || app.witness_key}</span>}
            </>}
            {(app.position || app.raw_text || app.field) && <p className="archive-source-meta">
              {[app.position, app.raw_text ? `Listed as "${app.raw_text}"` : null, app.field ? `(${app.field})` : null].filter(Boolean).join(' · ')}
            </p>}
            {Array.isArray(app.committee_keys) && app.committee_keys.length > 0 && <div className="archive-pill-list">
              {app.committee_keys.map((ck: string) => onCommittee
                ? <button key={ck} type="button" className="archive-measure-pill" onClick={() => onCommittee(ck)}>{committeeLabel(ck, committeesCatalog, app.meeting_date || app.congress)}</button>
                : <span key={ck} className="archive-measure-pill">{committeeLabel(ck, committeesCatalog, app.meeting_date || app.congress)}</span>)}
            </div>}
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}

    {!compact && documents.length > 0 && onSelect && <div className="archive-entity-section">
      <h3>Submitted Documents ({documents.length})</h3>
      <RecordPage key={organization.org_id} items={documents} limit={20} label="documents">{rows=><ul className="archive-entity-list">
        {rows.map((doc: any) => {
          const pres = presentDocument(doc, undefined, undefined, undefined, committeesCatalog);
          return <li key={doc.list_row}>
            <button type="button" className="explorer-text-button" onClick={() => onSelect(doc.list_row)}>{pres.title}</button>
            <span className="archive-source-meta">
              {doc.document_date ? ` · ${day(doc.document_date)}` : ''}
              {pres.kinds[0] ? ` · ${pres.kinds[0]}` : ''}
              {pres.format ? ` (${pres.format})` : ''}
            </span>
          </li>;
        })}
      </ul>}</RecordPage>
    </div>}
  </section>;
}

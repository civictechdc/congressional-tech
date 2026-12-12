import {useEffect, useMemo, useRef, useState} from 'react';
import {preparedDisclosureProfile,type DisclosureProfile,type PreparedDisclosureSummary,type PreparedOrganizationBadge} from './prepared-disclosures.ts';
import {presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {PublicLink, day} from './ArchiveRows.tsx';
import {RequestMessage,useRequest} from '../view/request-state.tsx';
import {
  lookupSpicyEntities,
  type ResolvedSpicyEntity,
} from './spicyentities-lookup.ts';
import {
  claimTypeLabel,
  disclosureTypeLabel,
  formatClaimYearSpan,
  formatDisclosureAmount,
  formatUsd,
  grantOrContractTypeLabel,
  lookupWitnessProfile,
  normalizeWitnessKeys,
  orgMatchTierLabel,
  summarizeGrants,
  type WitnessCareerClaim,
  type WitnessGrantDisclosure,
  type WitnessProfileData,
} from './witness-profiles-lookup.ts';

function toHexSha(value: unknown): string | null {
  if (typeof value === 'string') {
    const clean = value.trim().toLowerCase();
    return /^[a-f0-9]{64}$/.test(clean) ? clean : null;
  }
  if (value instanceof Uint8Array && value.length === 32) {
    return Array.from(value, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  return null;
}

function matchSourceDocument(
  bodySha: string,
  documents: readonly any[],
): any | null {
  if (!bodySha || !documents.length) return null;
  for (const doc of documents) {
    const sha =
      toHexSha(doc?.saved_body_sha256) ??
      toHexSha(doc?.body_sha) ??
      toHexSha(doc?.saved_body);
    if (sha && sha === bodySha) return doc;
  }
  return null;
}

function formatClaimHeading(claim: WitnessCareerClaim): {
  readonly primary: string;
  readonly secondary: string | null;
} {
  const org = claim.normalized_organization || claim.organization;
  const parent = claim.normalized_parent_body || claim.parent_body;
  const orgLabel =
    parent && org && parent.toLowerCase() !== org.toLowerCase()
      ? `${parent} — ${org}`
      : org || parent;

  if (claim.claim_type === 'education') {
    const degree = [claim.degree_level, claim.field_of_study].filter(Boolean).join(' in ');
    return {
      primary: orgLabel || degree || 'Education',
      secondary: orgLabel && degree ? degree : claim.role,
    };
  }

  return {
    primary: orgLabel || claim.role || claimTypeLabel(claim.claim_type),
    secondary: orgLabel && claim.role ? claim.role : null,
  };
}

function SpicyEntitiesOrgBadge({
  orgId,
  matchTier,
  prepared,
  manifestUrl,
  onSpicyEntityOrg,
}: {
  orgId: string | null | undefined;
  matchTier?: string | null;
  prepared?:PreparedOrganizationBadge;
  manifestUrl?: string;
  onSpicyEntityOrg?: (orgId: string) => void;
}) {
  const [lookupState, setLookupState] = useState<
    | {status: 'idle'}
    | {status: 'loading'}
    | {status: 'done'; entity: ResolvedSpicyEntity | null}
    | {status: 'error'}
  >({status: 'idle'});
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setLookupState({status: 'idle'});
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [orgId,prepared]);

  const cleanId = orgId?.trim() || '';
  if (!cleanId) return null;

  const tierText = orgMatchTierLabel(matchTier);

  async function handleInspect() {
    if (onSpicyEntityOrg) {
      onSpicyEntityOrg(cleanId);
      return;
    }
    if (lookupState.status === 'done') {
      setLookupState({status: 'idle'});
      return;
    }
    if(prepared){
      setLookupState(prepared.available?{status:'done',entity:prepared.entity}:{status:'error'});
      return;
    }
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLookupState({status: 'loading'});
    try {
      const resp = await lookupSpicyEntities([{scheme: 'entity_id', value: cleanId}], {
        entityKind: 'organization',
        includeRelationships: false,
        ...(manifestUrl ? {manifestUrl} : {}),
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      setLookupState({status: 'done', entity: resp.entities[0] ?? null});
    } catch {
      if (controller.signal.aborted) return;
      setLookupState({status: 'error'});
    }
  }

  return (
    <span className="archive-spicyentities-org-badge-wrap">
      <button
        type="button"
        className="archive-measure-pill archive-spicyentities-org-badge"
        data-spicyentities-org-id={cleanId}
        data-spicyentities-match-tier={matchTier ?? undefined}
        title={tierText ? `SpicyEntities canonical org (${tierText})` : 'SpicyEntities canonical org'}
        onClick={handleInspect}
      >
        SpicyEntities: <code>{cleanId}</code>
      </button>
      {lookupState.status === 'loading' && (
        <span className="archive-source-meta"> Resolving…</span>
      )}
      {lookupState.status === 'error' && (
        <span className="archive-source-meta"> Registry lookup unavailable.</span>
      )}
      {lookupState.status==='done' && !lookupState.entity && <span className="archive-source-meta"> No matching organization in the registry.</span>}
      {lookupState.status === 'done' && lookupState.entity && (
        <span className="archive-source-meta archive-spicyentities-org-inline">
          {' '}
          <strong>{lookupState.entity.canonical_name}</strong>
          {lookupState.entity.kind_detail ? ` (${lookupState.entity.kind_detail})` : ''}
          {lookupState.entity.identifiers
            .filter((id) => Boolean(id.externalUrl))
            .slice(0, 3)
            .map((id) => (
              <span key={`${id.source_system}:${id.source_identifier}`}>
                {' '}
                ·{' '}
                <PublicLink url={id.externalUrl!}>
                  {id.source_system}: {id.source_identifier}
                </PublicLink>
              </span>
            ))}
          {lookupState.entity.spicyGovLinks.slice(0, 2).map((link) => (
            <span key={link.href}>
              {' '}
              · <PublicLink url={link.href}>{link.label}</PublicLink>
            </span>
          ))}
        </span>
      )}
    </span>
  );
}

function SourceProvenanceRow({
  bodySha,
  byteStart,
  byteEnd,
  onOcrPage,
  ocrRepaired,
  sourceDoc,
  hearingPageUrl,
  committeesCatalog,
  onSelect,
}: {
  bodySha: string;
  byteStart: number | null;
  byteEnd: number | null;
  onOcrPage: boolean;
  ocrRepaired: boolean;
  sourceDoc: any | null;
  hearingPageUrl?: string | null;
  committeesCatalog?: CommitteeCatalogInput;
  onSelect?: (row: number) => void;
}) {
  const docLabel = sourceDoc
    ? presentDocument(sourceDoc, undefined, undefined, undefined, committeesCatalog).title ||
      sourceDoc.filename ||
      'Source document'
    : null;
  const hasByteSpan = byteStart != null && byteEnd != null && byteEnd > byteStart;

  return (
    <div className="archive-pill-list archive-disclosure-provenance">
      {sourceDoc && typeof sourceDoc.link_key==='string' && /^[a-f0-9]{16}$/.test(sourceDoc.link_key) ? (
        <a className="archive-measure-pill" href={'?key='+sourceDoc.link_key}
          onClick={onSelect ? event=>{
            if(event.button!==0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)return;
            event.preventDefault();onSelect(sourceDoc.list_row);
          }:undefined}>Open source: {docLabel}</a>
      ) : sourceDoc && typeof sourceDoc.list_row === 'number' && onSelect && (
        <button
          type="button"
          className="archive-measure-pill"
          onClick={() => onSelect(sourceDoc.list_row)}
        >
          Open source: {docLabel}
        </button>
      )}
      {!sourceDoc && hearingPageUrl && (
        <span className="archive-measure-pill">
          <PublicLink url={hearingPageUrl}>Committee hearing page</PublicLink>
        </span>
      )}
      {bodySha && (
        <span className="archive-source-meta">
          Document SHA-256 <code>{bodySha.slice(0, 12)}</code>
          {hasByteSpan ? ` · bytes ${byteStart}–${byteEnd}` : ''}
          {onOcrPage ? (ocrRepaired ? ' · OCR (repaired)' : ' · OCR page') : ''}
        </span>
      )}
    </div>
  );
}

export function WitnessProfilesSections({
  witnessKeys,
  documents = [],
  hearingPageUrl,
  committeesCatalog,
  compact,
  onSelect,
  pointerUrl,
  initialProfile,
  preparedDisclosures,
  spicyEntitiesManifestUrl,
  onSpicyEntityOrg,
}: {
  witnessKeys: readonly (string | null | undefined)[];
  documents?: readonly any[];
  hearingPageUrl?: string | null;
  committeesCatalog?: CommitteeCatalogInput;
  compact?: boolean;
  onSelect?: (row: number) => void;
  pointerUrl?: string;
  initialProfile?: WitnessProfileData | null;
  preparedDisclosures?:PreparedDisclosureSummary|null;
  spicyEntitiesManifestUrl?: string;
  onSpicyEntityOrg?: (orgId: string) => void;
}) {
  const normalizedKeys = useMemo(() => normalizeWitnessKeys(witnessKeys), [witnessKeys]);
  const keysSignature = normalizedKeys.join(',');
  const sourceKey=JSON.stringify([pointerUrl,keysSignature,preparedDisclosures]);
  const [requested,setRequested]=useState('');
  const [showAllGrants, setShowAllGrants] = useState(false);
  const [showAllCareer, setShowAllCareer] = useState(false);
  const needsLookup=initialProfile===undefined && Boolean(keysSignature);
  const [reading,retry]=useRequest<DisclosureProfile>(async signal=>{
    if(preparedDisclosures)return preparedDisclosureProfile(preparedDisclosures,normalizedKeys,signal);
    const result=await lookupWitnessProfile(normalizedKeys,{pointerUrl,signal});
    if(!result.available)throw new Error('The witness disclosure publication is unavailable.');
    return result;
  },[sourceKey],needsLookup && requested===sourceKey);
  useEffect(() => {
    setShowAllGrants(false);
    setShowAllCareer(false);
  }, [keysSignature]);

  if(needsLookup){
    if(requested!==sourceKey)return <button type="button" className="explorer-button" onClick={()=>setRequested(sourceKey)}>
      Show funding disclosures and career background
    </button>;
    if(reading.status!=='ready')return <RequestMessage state={reading} retry={retry} noun="witness disclosures"/>;
    if(!reading.value.grants.length && !reading.value.careerClaims.length){
      return <p role="status">The disclosure publication has no funding or career records for this witness.</p>;
    }
  }
  const profile:DisclosureProfile|null=initialProfile ?? (reading.status==='ready' ? reading.value : null);
  if (!profile || (!profile.grants.length && !profile.careerClaims.length)) {
    return null;
  }

  const grants = profile.grants;
  const careerClaims = profile.careerClaims;
  const grantSummary = summarizeGrants(grants);
  const grantLimit = compact ? 3 : 10;
  const careerLimit = compact ? 4 : 10;
  const shownGrants = showAllGrants ? grants : grants.slice(0, grantLimit);
  const shownCareer = showAllCareer ? careerClaims : careerClaims.slice(0, careerLimit);

  return (
    <>
      {grants.length > 0 && (
        <div className="archive-entity-section" data-witness-profiles-section="grants">
          <div className="archive-entity-section-header">
            <h3>Federal Grants &amp; Foreign Funding Disclosures (House Rule XI) ({grants.length})</h3>
            {grantSummary.pricedCount > 0 && (
              <span className="archive-source-meta">
                Disclosed total: <strong>{formatUsd(grantSummary.totalUsd)}</strong>
                {grantSummary.federalCount > 0 ? ` · ${grantSummary.federalCount} federal` : ''}
                {grantSummary.foreignCount > 0 ? ` · ${grantSummary.foreignCount} foreign gov` : ''}
              </span>
            )}
          </div>
          <ul className="archive-entity-list">
            {shownGrants.map((grant: WitnessGrantDisclosure) => {
              const isForeign = grant.disclosure_type === 'foreign_gov_payment';
              const funder =
                grant.normalized_funding_source ||
                grant.funding_source ||
                grant.foreign_entity ||
                'Unspecified funding source';
              const subtype = grantOrContractTypeLabel(grant.grant_or_contract_type);
              const amount = formatDisclosureAmount(grant);
              const showSeparateForeign =
                grant.foreign_entity &&
                grant.foreign_entity.toLowerCase() !== funder.toLowerCase();
              const sourceDoc = matchSourceDocument(grant.body_sha, documents) ?? profile.sources?.[grant.body_sha];

              return (
                <li key={grant.claim_id} data-disclosure-type={grant.disclosure_type}>
                  <div className="archive-disclosure-header">
                    <span
                      className={`archive-measure-pill archive-disclosure-badge ${
                        isForeign ? 'archive-disclosure-foreign' : 'archive-disclosure-federal'
                      }`}
                    >
                      {disclosureTypeLabel(grant.disclosure_type)}
                    </span>
                    {subtype && <span className="archive-measure-pill">{subtype}</span>}
                    <strong>{funder}</strong>
                    {amount && <span className="archive-disclosure-amount">{amount}</span>}
                  </div>
                  {(grant.recipient_entity ||
                    grant.spicyentities_org_id ||
                    showSeparateForeign ||
                    grant.fiscal_years ||
                    grant.signature_date_iso) && (
                    <p className="archive-source-meta">
                      {[
                        grant.recipient_entity ? `Recipient: ${grant.recipient_entity}` : null,
                        showSeparateForeign ? `Foreign entity: ${grant.foreign_entity}` : null,
                        grant.fiscal_years ? `Fiscal years: ${grant.fiscal_years}` : null,
                        grant.signature_date_iso
                          ? `Signed: ${day(grant.signature_date_iso)}`
                          : null,
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                      {grant.spicyentities_org_id && (
                        <>
                          {' '}
                          <SpicyEntitiesOrgBadge
                            orgId={grant.spicyentities_org_id}
                            prepared={profile.organizationBadges?.[grant.spicyentities_org_id]}
                            matchTier={grant.spicyentities_org_match_tier}
                            manifestUrl={spicyEntitiesManifestUrl}
                            onSpicyEntityOrg={onSpicyEntityOrg}
                          />
                        </>
                      )}
                    </p>
                  )}
                  <blockquote className="archive-evidence-quote">{grant.evidence_quote}</blockquote>
                  <SourceProvenanceRow
                    bodySha={grant.body_sha}
                    byteStart={grant.byte_start}
                    byteEnd={grant.byte_end}
                    onOcrPage={grant.on_ocr_page}
                    ocrRepaired={grant.ocr_repaired}
                    sourceDoc={sourceDoc??null}
                    hearingPageUrl={hearingPageUrl}
                    committeesCatalog={committeesCatalog}
                    onSelect={onSelect}
                  />
                </li>
              );
            })}
          </ul>
          {grants.length > grantLimit && (
            <div className="archive-pill-list" style={{marginTop: '0.45rem'}}>
              <button
                type="button"
                className="archive-measure-pill"
                onClick={() => setShowAllGrants((v) => !v)}
              >
                {showAllGrants
                  ? 'Show fewer disclosures'
                  : `Show all ${grants.length} disclosures`}
              </button>
            </div>
          )}
        </div>
      )}

      {careerClaims.length > 0 && (
        <div className="archive-entity-section" data-witness-profiles-section="career">
          <h3>Career &amp; Fiduciary Background ({careerClaims.length})</h3>
          <ul className="archive-entity-list">
            {shownCareer.map((claim: WitnessCareerClaim) => {
              const heading = formatClaimHeading(claim);
              const yearSpan = formatClaimYearSpan(claim);
              const sourceDoc = matchSourceDocument(claim.body_sha, documents) ?? profile.sources?.[claim.body_sha];

              return (
                <li key={claim.claim_id} data-claim-type={claim.claim_type}>
                  <div className="archive-disclosure-header">
                    <span className="archive-measure-pill archive-claim-badge">
                      {claimTypeLabel(claim.claim_type)}
                    </span>
                    <strong>{heading.primary}</strong>
                    {heading.secondary && <span> — {heading.secondary}</span>}
                    {yearSpan && <span className="archive-source-meta">({yearSpan})</span>}
                    {claim.spicyentities_org_id && (
                      <SpicyEntitiesOrgBadge
                        orgId={claim.spicyentities_org_id}
                        prepared={profile.organizationBadges?.[claim.spicyentities_org_id]}
                        matchTier={claim.spicyentities_org_match_tier}
                        manifestUrl={spicyEntitiesManifestUrl}
                        onSpicyEntityOrg={onSpicyEntityOrg}
                      />
                    )}
                  </div>
                  <blockquote className="archive-evidence-quote">{claim.evidence_quote}</blockquote>
                  <SourceProvenanceRow
                    bodySha={claim.body_sha}
                    byteStart={claim.byte_start}
                    byteEnd={claim.byte_end}
                    onOcrPage={claim.on_ocr_page}
                    ocrRepaired={claim.ocr_repaired}
                    sourceDoc={sourceDoc??null}
                    hearingPageUrl={hearingPageUrl}
                    committeesCatalog={committeesCatalog}
                    onSelect={onSelect}
                  />
                </li>
              );
            })}
          </ul>
          {careerClaims.length > careerLimit && (
            <div className="archive-pill-list" style={{marginTop: '0.45rem'}}>
              <button
                type="button"
                className="archive-measure-pill"
                onClick={() => setShowAllCareer((v) => !v)}
              >
                {showAllCareer
                  ? 'Show fewer career items'
                  : `Show all ${careerClaims.length} career items`}
              </button>
            </div>
          )}
        </div>
      )}
    </>
  );
}

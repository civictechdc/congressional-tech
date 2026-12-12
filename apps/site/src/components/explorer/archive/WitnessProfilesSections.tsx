import {useEffect, useMemo, useRef, useState} from 'react';
import {preparedDisclosureProfile,type DisclosureProfile,type PreparedDisclosureSummary,type PreparedOrganizationBadge} from './prepared-disclosures.ts';
import {presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {careerBackground} from './career-background.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {OrganizationSourceLinks} from './ProfileSources.tsx';
import {PublicLink, day} from './ArchiveRows.tsx';
import {RequestMessage,useRequest} from '../view/request-state.tsx';
import {
  lookupSpicyEntities,
  type ResolvedSpicyEntity,
} from './spicyentities-lookup.ts';
import {
  claimTypeLabel,
  disclosureTypeLabel,
  formatDisclosureAmount,
  grantOrContractTypeLabel,
  lookupWitnessProfile,
  normalizeWitnessKeys,
  orgMatchTierLabel,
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
        {onSpicyEntityOrg ? 'View organization' : 'Organization sources'}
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
          <OrganizationSourceLinks entity={lookupState.entity} />
        </span>
      )}
    </span>
  );
}

type DisclosureClaim = WitnessCareerClaim | WitnessGrantDisclosure;

function DisclosureEvidence({claims, documents, sources, hearingPageUrl, committeesCatalog, onSelect}: {
  claims: readonly DisclosureClaim[];
  documents: readonly any[];
  sources?: DisclosureProfile['sources'];
  hearingPageUrl?: string | null;
  committeesCatalog?: CommitteeCatalogInput;
  onSelect?: (row: number) => void;
}) {
  const bySource = new Map<string,DisclosureClaim[]>();
  for (const claim of claims) {
    const key = claim.body_sha || claim.claim_id;
    const group = bySource.get(key);
    if (group) group.push(claim);
    else bySource.set(key,[claim]);
  }
  return <details className="archive-disclosure-provenance">
    <summary>Source evidence{claims.length > 1 && ' ('+claims.length+' excerpts)'}</summary>
    {[...bySource.entries()].map(([key,excerpts])=>{
      const sha = excerpts[0].body_sha;
      const doc = matchSourceDocument(sha,documents) ?? sources?.[sha];
      const title = doc && presentDocument(doc,undefined,undefined,undefined,committeesCatalog).title;
      const linkLabel = title && title !== doc?.filename ? 'Open source: '+title : 'Open source document';
      const select = doc && Number.isSafeInteger(doc.list_row) && onSelect ? ()=>onSelect(doc.list_row) : undefined;
      return <div key={key}>
        {doc?.link_key && typeof doc.link_key === 'string' && /^[0-9a-f]{16}$/i.test(doc.link_key)
          ? <ExplorerLink tab="documents" field="key" value={doc.link_key} onOpen={select}>{linkLabel}</ExplorerLink>
          : select ? <button type="button" className="explorer-text-button" onClick={select}>{linkLabel}</button>
          : hearingPageUrl && <PublicLink url={hearingPageUrl}>Committee hearing page</PublicLink>}
        {excerpts.map((row,i)=><div key={row.claim_id+':'+i}>
          {row.evidence_quote && <blockquote className="archive-evidence-quote">{row.evidence_quote}</blockquote>}
          <span className="archive-source-meta">{[
            row.byte_start != null && row.byte_end != null && row.byte_end > row.byte_start && 'Bytes '+row.byte_start+'–'+row.byte_end,
            row.on_ocr_page && (row.ocr_repaired ? 'OCR (repaired)' : 'OCR page'),
          ].filter(Boolean).join(' · ')}</span>
        </div>)}
        {sha && <details><summary>Document fingerprint</summary><code style={{overflowWrap:'anywhere'}}>{sha}</code></details>}
      </div>;
    })}
  </details>;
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
  const career = careerBackground(profile.careerClaims);
  const evidence = {documents,sources:profile.sources,hearingPageUrl,committeesCatalog,onSelect};
  const grantLimit = compact ? 3 : 10;
  const careerLimit = compact ? 4 : 10;
  const shownGrants = showAllGrants ? grants : grants.slice(0, grantLimit);
  const shownCareer = showAllCareer ? career : career.slice(0, careerLimit);

  return (
    <>
      {grants.length > 0 && (
        <div className="archive-entity-section" data-witness-profiles-section="grants">
          <div className="archive-entity-section-header">
            <h3>Federal Grants &amp; Foreign Funding Disclosures (House Rule XI) ({grants.length})</h3>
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
                  <DisclosureEvidence claims={[grant]} {...evidence}/>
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

      {career.length > 0 && (
        <div className="archive-entity-section" data-witness-profiles-section="career">
          <h3>Career &amp; Fiduciary Background</h3>
          <ul className="archive-entity-list">
            {shownCareer.map(group=>{
              const first = group.claims[0];
              const id = first.spicyentities_org_id;
              const badge = id ? profile.organizationBadges?.[id] : undefined;
              return <li key={first.claim_id} data-claim-type={first.claim_type}>
                <strong>{badge?.entity?.canonical_name || group.label}</strong>
                <span className="archive-source-meta"> · {claimTypeLabel(first.claim_type)}</span>
                <ul>{[...group.roles.entries()].map(([key,role])=>(role.label || role.period) &&
                  <li key={key}>{[role.label,role.period].filter(Boolean).join(' · ')}</li>)}</ul>
                {id && <SpicyEntitiesOrgBadge orgId={id} prepared={badge}
                  matchTier={first.spicyentities_org_match_tier} manifestUrl={spicyEntitiesManifestUrl} onSpicyEntityOrg={onSpicyEntityOrg}/>}
                <DisclosureEvidence claims={group.claims} {...evidence}/>
              </li>;
            })}
          </ul>
          {career.length > careerLimit && <button type="button" className="explorer-text-button"
            onClick={()=>setShowAllCareer(value=>!value)}>
            {showAllCareer ? 'Show fewer career entries' : 'Show all '+career.length+' career entries'}
          </button>}
        </div>
      )}
    </>
  );
}

import {useState} from 'react';
import {preparedDisclosureProfile,type DisclosureProfile,type PreparedDisclosureSummary,type PreparedOrganizationBadge} from './prepared-disclosures.ts';
import {presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {careerBackground} from './career-background.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {OrganizationSourceLinks} from './ProfileSources.tsx';
import {day} from './ArchiveRows.tsx';
import {RequestMessage,useRequest} from '../view/request-state.tsx';
import type {SpicyEntitiesLookupResponse} from './spicyentities-lookup.ts';
import {
  claimTypeLabel,
  disclosureTypeLabel,
  formatDisclosureAmount,
  grantOrContractTypeLabel,
  normalizeWitnessKeys,
  orgMatchTierLabel,
  type WitnessCareerClaim,
  type WitnessGrantDisclosure,
} from './witness-profiles-lookup.ts';

function SpicyEntitiesOrgBadge({orgId,matchTier,prepared}: {
  orgId: string;
  matchTier?: string | null;
  prepared?: PreparedOrganizationBadge;
}) {
  const [expanded,setExpanded] = useState(false);
  const entity = prepared?.entity;
  if (!prepared?.available || !entity || entity.entity_id !== orgId) return null;
  return <span className="archive-spicyentities-org-badge-wrap">
    <button type="button" aria-expanded={expanded}
      className="archive-measure-pill archive-spicyentities-org-badge"
      data-spicyentities-org-id={orgId} data-spicyentities-match-tier={matchTier ?? undefined}
      title={orgMatchTierLabel(matchTier) || undefined}
      onClick={()=>setExpanded(value=>!value)}>Organization sources</button>
    {expanded && <span className="archive-source-meta archive-spicyentities-org-inline">
      {' '}<strong>{entity.canonical_name}</strong>
      {entity.kind_detail ? ' ('+entity.kind_detail+')' : ''}
      <OrganizationSourceLinks entity={entity} />
    </span>}
  </span>;
}

type DisclosureClaim = WitnessCareerClaim | WitnessGrantDisclosure;

function DisclosureEvidence({claims, sources, committeesCatalog, onSelect}: {
  claims: readonly DisclosureClaim[];
  sources?: DisclosureProfile['sources'];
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
      const doc = sources?.[sha];
      if (!doc) return null;
      const title = doc && presentDocument(doc,undefined,undefined,undefined,committeesCatalog).title;
      const linkLabel = title && title !== doc?.filename ? 'Open source: '+title : 'Open source document';
      const select = doc && Number.isSafeInteger(doc.list_row) && onSelect ? ()=>onSelect(doc.list_row) : undefined;
      return <div key={key}>
        <ExplorerLink tab="documents" field="key" value={doc.link_key} onOpen={select}>{linkLabel}</ExplorerLink>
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

type DisclosureOptions = {
  committeesCatalog?: CommitteeCatalogInput;
  compact?: boolean;
  onSelect?: (row: number) => void;
};

export function WitnessProfilesSections({witnessKeys,preparedDisclosures:summary,attribution,appearance,...options}: DisclosureOptions & {
  witnessKeys: readonly (string | null | undefined)[];
  preparedDisclosures?: PreparedDisclosureSummary | null;
  attribution?: SpicyEntitiesLookupResponse['attribution'];
  appearance?: boolean;
}) {
  const keys = normalizeWitnessKeys(witnessKeys);
  const sourceKey = JSON.stringify([keys,summary,attribution,appearance]);
  const [requested,setRequested] = useState('');
  const available = attribution && summary?.available && (summary.status === 'verified' || summary.status === 'partial') &&
    (attribution === 'held' ? appearance && summary.appearanceOnly : !summary.appearanceOnly);
  const [reading,retry] = useRequest<DisclosureProfile>(
    signal=>preparedDisclosureProfile(summary!,keys,signal),[sourceKey],!!available && requested===sourceKey);

  if (!keys.length) return null;
  if (attribution === 'held' && !appearance)
    return <p className="archive-source-meta">Open an appearance to check disclosures for that hearing.</p>;
  if (!available) return <p className="archive-source-meta">We couldn’t verify disclosures for this record.</p>;
  if (requested !== sourceKey) return <button type="button" className="explorer-button" onClick={()=>setRequested(sourceKey)}>
    Show funding disclosures and career background
  </button>;
  if (reading.status !== 'ready') return <RequestMessage state={reading} retry={retry} noun="witness disclosures"/>;
  if (!reading.value.grants.length && !reading.value.careerClaims.length)
    return <p role="status">The disclosure publication has no funding or career records for these appearances.</p>;
  return <>
    {summary.appearanceOnly && <p>These disclosures apply only to this appearance.</p>}
    {summary.status === 'partial' && <p>Some disclosures could not be verified. Only those with a clear source are shown.</p>}
    <DisclosureDetails key={sourceKey} profile={reading.value} {...options} />
  </>;
}

export function DisclosureDetails({profile,committeesCatalog,compact,onSelect}: DisclosureOptions & {profile: DisclosureProfile}) {
  const [showAllGrants, setShowAllGrants] = useState(false);
  const [showAllCareer, setShowAllCareer] = useState(false);
  const grants = profile.grants;
  const career = careerBackground(profile.careerClaims);
  const evidence = {sources:profile.sources,committeesCatalog,onSelect};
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
                <strong>{group.label}</strong>
                <span className="archive-source-meta"> · {claimTypeLabel(first.claim_type)}</span>
                <ul>{[...group.roles.entries()].map(([key,role])=>(role.label || role.period) &&
                  <li key={key}>{[role.label,role.period].filter(Boolean).join(' · ')}</li>)}</ul>
                {id && <SpicyEntitiesOrgBadge orgId={id} prepared={badge}
                  matchTier={first.spicyentities_org_match_tier}/>}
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

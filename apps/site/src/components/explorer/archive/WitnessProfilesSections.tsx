import {useEffect, useMemo, useState} from 'react';
import {presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {PublicLink, day} from './ArchiveRows.tsx';
import {
  claimTypeLabel,
  disclosureTypeLabel,
  formatClaimYearSpan,
  formatDisclosureAmount,
  formatUsd,
  grantOrContractTypeLabel,
  lookupWitnessProfile,
  normalizeWitnessKeys,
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

function docText(doc: any): string {
  const kinds = Array.isArray(doc?.document_kind)
    ? doc.document_kind.join(' ')
    : String(doc?.document_kind ?? '');
  return `${kinds} ${String(doc?.title ?? '')} ${String(doc?.filename ?? '')}`.toLowerCase();
}

function matchSourceDocument(
  bodySha: string,
  documents: readonly any[],
  section: 'grants' | 'career',
): any | null {
  if (!documents.length) return null;
  if (bodySha) {
    for (const doc of documents) {
      const sha =
        toHexSha(doc?.saved_body_sha256) ??
        toHexSha(doc?.body_sha) ??
        toHexSha(doc?.saved_body);
      if (sha && sha === bodySha) return doc;
    }
  }
  const grantPattern = /\b(truth[-_\s]?in[-_\s]?testimony|disclosure|tnt|ttd)\b/i;
  const bioPattern = /\b(biograph|bio|curriculum\s*vitae|resume|\bcv\b)\b/i;
  if (section === 'grants') {
    const tnt = documents.find((doc) => grantPattern.test(docText(doc)));
    if (tnt) return tnt;
  } else {
    const bio = documents.find((doc) => bioPattern.test(docText(doc)));
    if (bio) return bio;
    const tnt = documents.find((doc) => grantPattern.test(docText(doc)));
    if (tnt) return tnt;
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
      {sourceDoc && typeof sourceDoc.list_row === 'number' && onSelect && (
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
}: {
  witnessKeys: readonly (string | null | undefined)[];
  documents?: readonly any[];
  hearingPageUrl?: string | null;
  committeesCatalog?: CommitteeCatalogInput;
  compact?: boolean;
  onSelect?: (row: number) => void;
  pointerUrl?: string;
  initialProfile?: WitnessProfileData | null;
}) {
  const normalizedKeys = useMemo(() => normalizeWitnessKeys(witnessKeys), [witnessKeys]);
  const keysSignature = normalizedKeys.join(',');
  const [profile, setProfile] = useState<WitnessProfileData | null>(initialProfile ?? null);
  const [showAllGrants, setShowAllGrants] = useState(false);
  const [showAllCareer, setShowAllCareer] = useState(false);

  useEffect(() => {
    if (initialProfile !== undefined) {
      setProfile(initialProfile);
      return;
    }
    if (!keysSignature) {
      setProfile(null);
      return;
    }
    const controller = new AbortController();
    let active = true;
    void lookupWitnessProfile(normalizedKeys, {
      ...(pointerUrl ? {pointerUrl} : {}),
      signal: controller.signal,
    }).then((result) => {
      if (!active) return;
      setProfile(result.available ? result : null);
    });
    return () => {
      active = false;
      controller.abort();
    };
  }, [initialProfile, keysSignature, pointerUrl]);

  useEffect(() => {
    setShowAllGrants(false);
    setShowAllCareer(false);
  }, [keysSignature]);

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
              const sourceDoc = matchSourceDocument(grant.body_sha, documents, 'grants');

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
                    </p>
                  )}
                  <blockquote className="archive-evidence-quote">{grant.evidence_quote}</blockquote>
                  <SourceProvenanceRow
                    bodySha={grant.body_sha}
                    byteStart={grant.byte_start}
                    byteEnd={grant.byte_end}
                    onOcrPage={grant.on_ocr_page}
                    ocrRepaired={grant.ocr_repaired}
                    sourceDoc={sourceDoc}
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
              const sourceDoc = matchSourceDocument(claim.body_sha, documents, 'career');

              return (
                <li key={claim.claim_id} data-claim-type={claim.claim_type}>
                  <div className="archive-disclosure-header">
                    <span className="archive-measure-pill archive-claim-badge">
                      {claimTypeLabel(claim.claim_type)}
                    </span>
                    <strong>{heading.primary}</strong>
                    {heading.secondary && <span> — {heading.secondary}</span>}
                    {yearSpan && <span className="archive-source-meta">({yearSpan})</span>}
                  </div>
                  <blockquote className="archive-evidence-quote">{claim.evidence_quote}</blockquote>
                  <SourceProvenanceRow
                    bodySha={claim.body_sha}
                    byteStart={claim.byte_start}
                    byteEnd={claim.byte_end}
                    onOcrPage={claim.on_ocr_page}
                    ocrRepaired={claim.ocr_repaired}
                    sourceDoc={sourceDoc}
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

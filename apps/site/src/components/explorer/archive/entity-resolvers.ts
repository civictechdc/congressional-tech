/**
 * RefSpec / SpicyEntities cross-stack identifier resolver and link builder
 * for Congressional Tech entity profiles (OrganizationDetail, PersonDetail,
 * MemberDetail, WitnessDetail).
 *
 * Keeps external URL templates, multiplicity semantics (REF-082), and
 * SpicyGov Explorer deep links in one maintained place so UI components
 * never hardcode partial URL maps or invent unverified cross-stack links.
 */

export interface EntitySchemeInfo {
  readonly label: string;
  readonly concept: string;
  readonly multiplicity: 'once_per_entity' | 'multiple';
  readonly resolver?: string;
  readonly spicygovDataset?: string;
  readonly spicygovColumn?: string;
}

export const SPICYGOV_EXPLORER_ORIGIN = 'https://spicygov.ai';

export const ENTITY_SCHEMES: Readonly<Record<string, EntitySchemeInfo>> = {
  bioguide: {
    label: 'Bioguide ID',
    concept: 'urn:ddk:legislative:concept:bioguide-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://bioguide.congress.gov/search/bio/$1',
    spicygovDataset: 'members',
    spicygovColumn: 'bioguide_id',
  },
  fec_candidate: {
    label: 'FEC Candidate ID',
    concept: 'urn:ddk:fec:concept:candidate-id',
    multiplicity: 'multiple',
    resolver: 'https://www.fec.gov/data/candidate/$1/',
    spicygovDataset: 'fec_candidate_history',
    spicygovColumn: 'candidate_id',
  },
  fec_committee: {
    label: 'FEC Committee ID',
    concept: 'urn:ddk:fec:concept:committee-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.fec.gov/data/committee/$1/',
    spicygovDataset: 'fec_committees',
    spicygovColumn: 'committee_id',
  },
  sam: {
    label: 'SAM.gov UEI',
    concept: 'urn:ddk:entity:concept:uei',
    multiplicity: 'once_per_entity',
    resolver: 'https://sam.gov/search/?index=ei&q=$1',
    spicygovDataset: 'sam_entities',
    spicygovColumn: 'uei',
  },
  sec: {
    label: 'SEC CIK',
    concept: 'urn:ddk:corporate:concept:sec-cik',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=$1',
    spicygovDataset: 'sec_companies',
    spicygovColumn: 'cik',
  },
  ein: {
    label: 'IRS EIN',
    concept: 'urn:ddk:entity:concept:ein',
    multiplicity: 'multiple',
    spicygovDataset: 'irs_990_filings',
    spicygovColumn: 'ein',
  },
  lei: {
    label: 'GLEIF LEI',
    concept: 'urn:ddk:corporate:concept:lei',
    multiplicity: 'once_per_entity',
    resolver: 'https://search.gleif.org/#/record/$1',
  },
  fdic_cert: {
    label: 'FDIC Cert',
    concept: 'urn:ddk:corporate:concept:fdic-cert',
    multiplicity: 'once_per_entity',
    resolver: 'https://banks.data.fdic.gov/bankfind-suite/bankfind/details/$1',
  },
  nppes: {
    label: 'CMS NPI',
    concept: 'urn:ddk:healthcare:concept:npi',
    multiplicity: 'once_per_entity',
    resolver: 'https://npiregistry.cms.hhs.gov/provider-view/$1',
  },
  lda_lobbyist: {
    label: 'LDA Lobbyist ID',
    concept: 'urn:ddk:lobbying:concept:lda-lobbyist-id',
    multiplicity: 'multiple',
    spicygovDataset: 'lobbying_filings',
    spicygovColumn: 'lobbyist_id',
  },
  lda_registrant: {
    label: 'LDA Registrant ID',
    concept: 'urn:ddk:lobbying:concept:lda-registrant-id',
    multiplicity: 'multiple',
    spicygovDataset: 'lobbying_filings',
    spicygovColumn: 'registrant_id',
  },
  lda_client: {
    label: 'LDA Client ID',
    concept: 'urn:ddk:lobbying:concept:lda-client-id',
    multiplicity: 'multiple',
    spicygovDataset: 'lobbying_filings',
    spicygovColumn: 'client_id',
  },
  federal_register_agency: {
    label: 'Federal Register Agency',
    concept: 'urn:ddk:regulatory:concept:federal-register-agency-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.federalregister.gov/agencies/$1',
    spicygovDataset: 'federal_register',
    spicygovColumn: 'agency_ids',
  },
  regulations_gov_agency: {
    label: 'Regulations.gov Agency',
    concept: 'urn:ddk:regulatory:concept:agency-code',
    multiplicity: 'multiple',
    resolver: 'https://www.regulations.gov/search?filter=$1',
    spicygovDataset: 'dockets',
    spicygovColumn: 'agency_id',
  },
  house_committee: {
    label: 'Committee Code',
    concept: 'urn:ddk:legislative:concept:committee-code',
    multiplicity: 'once_per_entity',
    spicygovDataset: 'committee_rosters',
    spicygovColumn: 'committee_code',
  },
  wikidata: {
    label: 'Wikidata',
    concept: 'urn:ddk:entity:concept:wikidata-qid',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.wikidata.org/wiki/$1',
  },
  wikidata_org: {
    label: 'Wikidata',
    concept: 'urn:ddk:entity:concept:wikidata-qid',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.wikidata.org/wiki/$1',
  },
  ror: {
    label: 'ROR',
    concept: 'urn:ddk:education:concept:ror-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://ror.org/$1',
  },
  lcnaf: {
    label: 'Library of Congress NAF',
    concept: 'urn:ddk:entity:concept:lcnaf-id',
    multiplicity: 'multiple',
    resolver: 'https://id.loc.gov/authorities/names/$1.html',
  },
  govtrack: {
    label: 'GovTrack',
    concept: 'urn:ddk:legislative:concept:govtrack-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.govtrack.us/congress/members/$1',
  },
  icpsr: {
    label: 'Voteview ICPSR',
    concept: 'urn:ddk:legislative:concept:icpsr-id',
    multiplicity: 'multiple',
    resolver: 'https://voteview.com/person/$1',
  },
  opensecrets: {
    label: 'OpenSecrets',
    concept: 'urn:ddk:campaign-finance:concept:opensecrets-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.opensecrets.org/members-of-congress/summary?cid=$1',
  },
  cspan: {
    label: 'C-SPAN',
    concept: 'urn:ddk:legislative:concept:cspan-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.c-span.org/person/?$1',
  },
  wikipedia: {
    label: 'Wikipedia',
    concept: 'urn:ddk:entity:concept:wikipedia-title',
    multiplicity: 'multiple',
    resolver: 'https://en.wikipedia.org/wiki/$1',
  },
  ballotpedia: {
    label: 'Ballotpedia',
    concept: 'urn:ddk:campaign-finance:concept:ballotpedia-title',
    multiplicity: 'multiple',
    resolver: 'https://ballotpedia.org/$1',
  },
  ipeds_unitid: {
    label: 'IPEDS Unit ID',
    concept: 'urn:ddk:education:concept:ipeds-unitid',
    multiplicity: 'once_per_entity',
    resolver: 'https://nces.ed.gov/collegenavigator/?id=$1',
  },
  fjc: {
    label: 'FJC Judge NID',
    concept: 'urn:ddk:judicial:concept:fjc-nid',
    multiplicity: 'once_per_entity',
    spicygovDataset: 'fjc_judges',
    spicygovColumn: 'nid',
  },
};

const SCHEME_ALIASES: Readonly<Record<string, string>> = {
  uei: 'sam',
  sam_uei: 'sam',
  cik: 'sec',
  sec_cik: 'sec',
  npi: 'nppes',
  bioguide_id: 'bioguide',
  fr_agency: 'federal_register_agency',
  fr_id: 'federal_register_agency',
  federal_register: 'federal_register_agency',
  regulations_gov: 'regulations_gov_agency',
  agency_code: 'regulations_gov_agency',
  fec: 'fec_candidate',
  committee_id: 'fec_committee',
  lobbyist_id: 'lda_lobbyist',
  registrant_id: 'lda_registrant',
  client_id: 'lda_client',
};

export function normalizeEntityScheme(scheme: string): string {
  const key = scheme.trim().toLowerCase().replace(/-/g, '_');
  return SCHEME_ALIASES[key] ?? key;
}

export function externalEntityIdUrl(scheme: string, value: string): string | null {
  const norm = normalizeEntityScheme(scheme);
  const v = value.trim();
  if (!v) return null;
  if (norm === 'wikidata' || norm === 'wikidata_org') {
    return /^Q\d+$/i.test(v)
      ? `https://www.wikidata.org/wiki/${encodeURIComponent(v.toUpperCase())}`
      : null;
  }
  if (norm === 'ror') {
    return v.startsWith('http://') || v.startsWith('https://')
      ? v
      : `https://ror.org/${encodeURIComponent(v)}`;
  }
  const info = ENTITY_SCHEMES[norm];
  if (!info?.resolver) return null;
  return info.resolver.replace('$1', encodeURIComponent(v));
}

export interface SpicyGovDeepLink {
  readonly label: string;
  readonly dataset: string;
  readonly column: string;
  readonly value: string;
  readonly href: string;
}

export function buildSpicyGovLinks(
  identifiers: ReadonlyArray<{ scheme: string; value: string }>,
  origin: string = SPICYGOV_EXPLORER_ORIGIN,
): SpicyGovDeepLink[] {
  const seen = new Set<string>();
  const out: SpicyGovDeepLink[] = [];
  const base = origin.replace(/\/+$/, '');
  for (const item of identifiers) {
    const norm = normalizeEntityScheme(item.scheme);
    const val = item.value.trim();
    const info = ENTITY_SCHEMES[norm];
    if (!val || !info?.spicygovDataset || !info.spicygovColumn) continue;
    const dedup = `${info.spicygovDataset}:${info.spicygovColumn}:${val}`;
    if (seen.has(dedup)) continue;
    seen.add(dedup);
    const filter = `${info.spicygovColumn}:${val}`;
    const href = `${base}/?dataset=${encodeURIComponent(info.spicygovDataset)}&filter=${encodeURIComponent(filter)}`;
    out.push({
      label: `${info.label} in SpicyGov (${info.spicygovDataset})`,
      dataset: info.spicygovDataset,
      column: info.spicygovColumn,
      value: val,
      href,
    });
  }
  return out;
}

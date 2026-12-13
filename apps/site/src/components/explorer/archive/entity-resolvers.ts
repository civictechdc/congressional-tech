/**
 * RefSpec / SpicyEntities cross-stack identifier resolver and link builder
 * for Congressional Tech entity profiles (OrganizationDetail, PersonDetail,
 * MemberDetail, WitnessDetail).
 *
 * Keeps external URL templates, multiplicity semantics (REF-082), and
 * SpicyGov Explorer deep links in one maintained place so UI components
 * never hardcode partial URL maps or invent unverified cross-stack links.
 */

import {hasSpicyGovCommittee} from './spicygov-coverage.ts';
import {SPICYGOV_ORIGIN} from './search-config.ts';

export interface EntitySchemeInfo {
  readonly label: string;
  readonly concept: string;
  readonly multiplicity: 'once_per_entity' | 'multiple';
  readonly resolver?: string;
  readonly dashboard?: {table: string; column: string; label: string; format: RegExp; collection?: boolean};
}

// SpicyGov's collection routes accept a single grouping key. Every other
// dashboard needs the complete record identity in declared column order.
export function spicyGovProfileUrl(
  table: string, key: Record<string, string>, view: 'profile' | 'collection' = 'profile',
): string {
  const where = Object.entries(key).map(([column, value]) => ({column, value}));
  return `${SPICYGOV_ORIGIN}/?${new URLSearchParams({table, where: JSON.stringify(where), view})}`;
}

export const ENTITY_SCHEMES: Readonly<Record<string, EntitySchemeInfo>> = {
  bioguide: {
    dashboard: {table: 'members', column: 'bioguide_id', label: 'Member profile', format: /^[A-Z][0-9]{6}$/},
    label: 'Bioguide ID',
    concept: 'urn:ddk:legislative:concept:bioguide-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://bioguide.congress.gov/search/bio/$1',
  },
  fec_candidate: {
    dashboard: {table: 'fec_candidate_history', column: 'candidate_id', label: 'Election history', format: /^[A-Z][A-Z0-9]{8}$/, collection: true},
    label: 'FEC Candidate ID',
    concept: 'urn:ddk:fec:concept:candidate-id',
    multiplicity: 'multiple',
    resolver: 'https://www.fec.gov/data/candidate/$1/',
  },
  fec_committee: {
    dashboard: {table: 'fec_committees', column: 'committee_id', label: 'Campaign committee', format: /^C[0-9]{8}$/},
    label: 'FEC Committee ID',
    concept: 'urn:ddk:fec:concept:committee-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.fec.gov/data/committee/$1/',
  },
  sam: {
    dashboard: {table: 'sam_entities', column: 'uei', label: 'Federal registrations', format: /^[A-Z0-9]{12}$/, collection: true},
    label: 'SAM.gov UEI',
    concept: 'urn:ddk:entity:concept:uei',
    multiplicity: 'once_per_entity',
    resolver: 'https://sam.gov/search/?index=ei&q=$1',
  },
  sec: {
    label: 'SEC CIK',
    concept: 'urn:ddk:corporate:concept:sec-cik',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=$1',
  },
  ein: {
    label: 'IRS EIN',
    concept: 'urn:ddk:entity:concept:ein',
    multiplicity: 'multiple',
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
  },
  lda_registrant: {
    dashboard: {table: 'lobbying_registrants', column: 'registrant_id', label: 'Lobbying registrant', format: /^[0-9]+$/},
    label: 'LDA Registrant ID',
    concept: 'urn:ddk:lobbying:concept:lda-registrant-id',
    multiplicity: 'multiple',
  },
  lda_client: {
    dashboard: {table: 'lobbying_clients', column: 'client_id', label: 'Lobbying client', format: /^[0-9]+$/},
    label: 'LDA Client ID',
    concept: 'urn:ddk:lobbying:concept:lda-client-id',
    multiplicity: 'multiple',
  },
  federal_register_agency: {
    label: 'Federal Register Agency',
    concept: 'urn:ddk:regulatory:concept:federal-register-agency-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.federalregister.gov/agencies/$1',
  },
  regulations_gov_agency: {
    dashboard: {table: 'agency_stats', column: 'agency_code', label: 'Agency rulemaking', format: /^[A-Z0-9-]+$/},
    label: 'Regulations.gov Agency',
    concept: 'urn:ddk:regulatory:concept:agency-code',
    multiplicity: 'multiple',
    resolver: 'https://www.regulations.gov/search?filter=$1',
  },
  house_committee: {
    dashboard: {table: 'committees', column: 'system_code', label: 'Committee profile', format: /^[a-z]{4}[a-z0-9]{2}$/},
    label: 'Committee Code',
    concept: 'urn:ddk:legislative:concept:committee-code',
    multiplicity: 'once_per_entity',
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

export type DashboardCoverage = {
  fec_candidate: (id: string) => boolean;
  regulations_gov_agency: (code: string) => boolean;
};

export function buildSpicyGovLinks(
  identifiers: ReadonlyArray<{ scheme: string; value: string }>,
  coverage?: DashboardCoverage,
): SpicyGovDeepLink[] {
  const links = new Map<string, SpicyGovDeepLink>();
  for (const item of identifiers) {
    const scheme = normalizeEntityScheme(item.scheme);
    const route = ENTITY_SCHEMES[scheme]?.dashboard;
    if (!route) continue;
    const value = scheme === 'house_committee' ? item.value.trim().toLowerCase() : item.value.trim();
    if (!route.format.test(value) || (scheme === 'house_committee' && !hasSpicyGovCommittee(value))) continue;
    // An issuer can assign an ID even when SpicyGov has no corresponding rows.
    if ((scheme === 'fec_candidate' || scheme === 'regulations_gov_agency') && !coverage?.[scheme](value)) continue;
    const {table, column, label, collection} = route;
    const href = spicyGovProfileUrl(table, {[column]: value}, collection ? 'collection' : 'profile');
    links.set(href, {label: `${label} on SpicyGov`, dataset: table, column, value, href});
  }
  return [...links.values()];
}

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

type Archetype =
  | 'member-of-congress' | 'congressional-committee' | 'federal-agency'
  | 'corporate-family' | 'pac-committee' | 'federal-judge' | 'healthcare-provider'
  | 'nonprofit' | 'nonprofit-527' | 'hospital-research' | 'lobbyist-witness'
  | 'hearing-video' | 'bill-diff' | 'nomination' | 'roll-call-vote';

export interface EntitySchemeInfo {
  readonly label: string;
  readonly concept: string;
  readonly multiplicity: 'once_per_entity' | 'multiple';
  readonly resolver?: string;
  readonly dashboard?: {
    archetype: Archetype;
    label: string;
    format: RegExp;
    key?: (value: string) => string;
  };
}

export function spicyGovProfileUrl(archetype: Archetype, key: string): string {
  return `${SPICYGOV_ORIGIN}/#/entity/${archetype}/${encodeURIComponent(key)}`;
}

export const ENTITY_SCHEMES: Readonly<Record<string, EntitySchemeInfo>> = {
  bioguide: {
    dashboard: {archetype: 'member-of-congress', label: 'Member profile', format: /^[A-Z][0-9]{6}$/},
    label: 'Bioguide ID',
    concept: 'urn:ddk:legislative:concept:bioguide-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://bioguide.congress.gov/search/bio/$1',
  },
  fec_candidate: {
    label: 'FEC Candidate ID',
    concept: 'urn:ddk:fec:concept:candidate-id',
    multiplicity: 'multiple',
    resolver: 'https://www.fec.gov/data/candidate/$1/',
  },
  fec_committee: {
    dashboard: {archetype: 'pac-committee', label: 'Campaign committee', format: /^C[0-9]{8}$/},
    label: 'FEC Committee ID',
    concept: 'urn:ddk:fec:concept:committee-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.fec.gov/data/committee/$1/',
  },
  sam: {
    dashboard: {archetype: 'corporate-family', label: 'Company profile', format: /^[A-Z0-9]{12}$/},
    label: 'SAM.gov UEI',
    concept: 'urn:ddk:entity:concept:uei',
    multiplicity: 'once_per_entity',
    resolver: 'https://sam.gov/search/?index=ei&q=$1',
  },
  sec: {
    dashboard: {archetype: 'corporate-family', label: 'Company profile', format: /^(?!0+$)[0-9]{1,10}$/,
      key: value => value.padStart(10, '0')},
    label: 'SEC CIK',
    concept: 'urn:ddk:corporate:concept:sec-cik',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=$1',
  },
  ein: {
    dashboard: {archetype: 'corporate-family', label: 'Company profile', format: /^(?!00-?0{7}$)[0-9]{2}-?[0-9]{7}$/,
      key: value => value.replace('-', '')},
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
    dashboard: {archetype: 'healthcare-provider', label: 'Provider profile', format: /^[12][0-9]{9}$/},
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
    label: 'LDA Registrant ID',
    concept: 'urn:ddk:lobbying:concept:lda-registrant-id',
    multiplicity: 'multiple',
  },
  lda_client: {
    label: 'LDA Client ID',
    concept: 'urn:ddk:lobbying:concept:lda-client-id',
    multiplicity: 'multiple',
  },
  federal_register_agency: {
    dashboard: {archetype: 'federal-agency', label: 'Agency profile', format: /^[1-9][0-9]*$/,
      key: value => `urn:ref:federal-register-agency:${value}`},
    label: 'Federal Register Agency',
    concept: 'urn:ddk:regulatory:concept:federal-register-agency-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.federalregister.gov/agencies/$1',
  },
  regulations_gov_agency: {
    dashboard: {archetype: 'federal-agency', label: 'Agency profile', format: /^[A-Z][A-Z0-9-]*$/},
    label: 'Regulations.gov Agency',
    concept: 'urn:ddk:regulatory:concept:agency-code',
    multiplicity: 'multiple',
    resolver: 'https://www.regulations.gov/search?filter=$1',
  },
  house_committee: {
    dashboard: {archetype: 'congressional-committee', label: 'Committee profile', format: /^[a-z]{4}[a-z0-9]{2}$/},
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
    dashboard: {archetype: 'federal-judge', label: 'Judge profile', format: /^[1-9][0-9]*$/},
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
  fjc_nid: 'fjc',
  committee_code: 'house_committee',
  senate_committee: 'house_committee',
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
  readonly value: string;
  readonly href: string;
}

export type DashboardCoverage = {
  regulations_gov_agency: (code: string) => boolean;
};

type DirectoryIdentity = {entity_id: string | null; kind_detail?: string | null};

// UEIs and EINs identify organizations across several SpicyGov record types.
function orgRoute(scheme: 'sam' | 'ein', kind?: string | null) {
  // Public bodies need an agency or committee key, or their directory entry.
  if (kind?.startsWith('federal_agency') || kind === 'federal_government_registration' ||
      kind === 'court' || kind === 'congressional_committee') return null;
  // A standalone Form 990 filing has only an EIN. Directory records use nonprofit-527.
  if (scheme === 'ein' && kind === 'nonprofit') {
    return {archetype: 'nonprofit', label: 'Nonprofit profile'} as const;
  }
  switch (kind) {
    case 'irs_exempt_organization':
      return {archetype: 'nonprofit-527', label: 'Nonprofit profile'} as const;
    case 'political_committee':
    case 'fec_noncommittee_filer':
      return {archetype: 'pac-committee', label: 'Campaign committee'} as const;
    case 'postsecondary_institution':
    case 'postsecondary_system':
    case 'education_organization':
    case 'healthcare_organization':
      return {archetype: 'hospital-research', label: 'Institution profile'} as const;
    default:
      return ENTITY_SCHEMES[scheme].dashboard;
  }
}

export function buildSpicyGovLinks(
  identifiers: ReadonlyArray<{ scheme: string; value: string }>,
  coverage?: DashboardCoverage,
  identity?: DirectoryIdentity,
): SpicyGovDeepLink[] {
  const links = new Map<string, SpicyGovDeepLink>();
  const id = identity?.entity_id;
  const entityId = id && /^(?:org|person|gov_unit|ref_org|ref_person):[A-Za-z0-9._-]{1,64}$/.test(id) ? id : null;
  let needsDirectory = false;
  for (const item of identifiers) {
    const scheme = normalizeEntityScheme(item.scheme);
    const info = ENTITY_SCHEMES[scheme];
    const value = scheme === 'house_committee' ? item.value.trim().toLowerCase() : item.value.trim();
    if (!value || !info) continue;
    const route = info.dashboard;
    if (!route) {
      // The lobbyist page accepts a resolved person ID, not the numeric filing ID.
      if (scheme === 'lda_lobbyist' && entityId?.startsWith('person:')) {
        const href = spicyGovProfileUrl('lobbyist-witness', entityId);
        links.set(href, {label: 'Lobbyist profile on SpicyGov', value, href});
      }
      needsDirectory = true;
      continue;
    }
    if (!route.format.test(value)) continue;
    if (scheme === 'house_committee' && !hasSpicyGovCommittee(value)) continue;
    if (scheme === 'regulations_gov_agency' && coverage && !coverage[scheme](value)) continue;
    const destination = scheme === 'sam' || scheme === 'ein' ? orgRoute(scheme, identity?.kind_detail) : route;
    if (!destination) {
      needsDirectory = true;
      continue;
    }
    const href = spicyGovProfileUrl(destination.archetype, route.key?.(value) ?? value);
    links.set(href, {label: `${destination.label} on SpicyGov`, value, href});
  }
  // Only a resolved public crosswalk row can supply this ID. Multiple unsupported
  // identifiers for the same entity still lead to a single directory entry.
  if (!links.size && needsDirectory && entityId) {
    const href = `${SPICYGOV_ORIGIN}/entities/?id=${encodeURIComponent(entityId)}`;
    links.set(href, {label: 'Entity profile on SpicyGov', value: entityId, href});
  }
  return [...links.values()];
}

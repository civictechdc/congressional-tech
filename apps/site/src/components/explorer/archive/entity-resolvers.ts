/**
 * RefSpec / SpicyEntities cross-stack identifier resolver and link builder
 * for Congressional Tech entity profiles (OrganizationDetail, PersonDetail,
 * MemberDetail, WitnessDetail).
 *
 * Keeps external URL templates, multiplicity semantics (REF-082), and
 * SpicyGov Explorer deep links in one maintained place so UI components
 * never hardcode partial URL maps or invent unverified cross-stack links.
 */

import profiles from '../../../../../explorer_mcp/src/congressional_explorer_mcp/spicygov_profiles.json' with {type: 'json'};
import {hasSpicyGovCommittee} from './spicygov-coverage.ts';
import {SPICYGOV_ORIGIN} from './search-config.ts';

const profileLabels = {
  'member-of-congress': 'Member profile',
  'federal-agency': 'Agency profile',
  'corporate-family': 'Company profile',
  'pac-committee': 'Campaign committee',
  'federal-judge': 'Judge profile',
  'healthcare-provider': 'Provider profile',
  'nonprofit': 'Nonprofit profile',
  'nonprofit-527': 'Nonprofit profile',
  'hospital-research': 'Institution profile',
};
type Archetype = keyof typeof profileLabels | 'congressional-committee' | 'lobbyist-witness'
  | 'hearing-video' | 'bill-diff' | 'nomination' | 'roll-call-vote';

const entityIdPattern = new RegExp(profiles.entityId);
const publicBody = new RegExp(profiles.publicBody);
const organizationKinds = new Map(Object.entries(profiles.organizationKinds));

function profile(archetype: string) {
  if (!Object.hasOwn(profileLabels, archetype)) throw new Error(`Unknown SpicyGov profile: ${archetype}`);
  const key = archetype as keyof typeof profileLabels;
  return {archetype: key, label: profileLabels[key]};
}

function dashboard(scheme: keyof typeof profiles.schemes) {
  const rule = profiles.schemes[scheme];
  return {
    ...profile(rule.archetype),
    format: new RegExp(rule.pattern),
    key(value: string) {
      const key = 'remove' in rule ? value.replace(rule.remove, '') : value;
      return ('prefix' in rule ? rule.prefix : '') + ('pad' in rule ? key.padStart(rule.pad, '0') : key);
    },
  };
}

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
    dashboard: dashboard('bioguide'),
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
    dashboard: dashboard('fec_committee'),
    label: 'FEC Committee ID',
    concept: 'urn:ddk:fec:concept:committee-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.fec.gov/data/committee/$1/',
  },
  sam: {
    dashboard: dashboard('sam'),
    label: 'SAM.gov UEI',
    concept: 'urn:ddk:entity:concept:uei',
    multiplicity: 'once_per_entity',
    resolver: 'https://sam.gov/search/?index=ei&q=$1',
  },
  sec: {
    dashboard: dashboard('sec'),
    label: 'SEC CIK',
    concept: 'urn:ddk:corporate:concept:sec-cik',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=$1',
  },
  ein: {
    dashboard: dashboard('ein'),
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
    dashboard: dashboard('nppes'),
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
    dashboard: dashboard('federal_register_agency'),
    label: 'Federal Register Agency',
    concept: 'urn:ddk:regulatory:concept:federal-register-agency-id',
    multiplicity: 'once_per_entity',
    resolver: 'https://www.federalregister.gov/agencies/$1',
  },
  regulations_gov_agency: {
    dashboard: dashboard('regulations_gov_agency'),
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
    dashboard: dashboard('fjc'),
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
  if (kind && publicBody.test(kind)) return null;
  if (scheme === 'ein' && kind === 'nonprofit') return profile('nonprofit');
  const archetype = kind && organizationKinds.get(kind);
  return archetype ? profile(archetype) : ENTITY_SCHEMES[scheme].dashboard;
}

export function buildSpicyGovLinks(
  identifiers: ReadonlyArray<{ scheme: string; value: string }>,
  coverage?: DashboardCoverage,
  identity?: DirectoryIdentity,
): SpicyGovDeepLink[] {
  const links = new Map<string, SpicyGovDeepLink>();
  const id = identity?.entity_id;
  const entityId = id && entityIdPattern.test(id) ? id : null;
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

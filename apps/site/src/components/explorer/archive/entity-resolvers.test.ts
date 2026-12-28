import assert from 'node:assert/strict';
import {readdirSync, readFileSync} from 'node:fs';
import test from 'node:test';
import {
  buildSpicyGovLinks,
  ENTITY_SCHEMES,
  externalEntityIdUrl,
  normalizeEntityScheme,
} from './entity-resolvers.ts';

test('normalizeEntityScheme maps RefSpec and SpicyEntities aliases', () => {
  assert.equal(normalizeEntityScheme('fr_agency'), 'federal_register_agency');
  assert.equal(normalizeEntityScheme('UEI'), 'sam');
  assert.equal(normalizeEntityScheme('sec-cik'), 'sec');
  assert.equal(normalizeEntityScheme('agency_code'), 'regulations_gov_agency');
});

test('externalEntityIdUrl resolves Wikidata, ROR, SEC, LEI, Bioguide, FR Agency, and LCNAF', () => {
  assert.equal(externalEntityIdUrl('wikidata', 'q48340'), 'https://www.wikidata.org/wiki/Q48340');
  assert.equal(externalEntityIdUrl('wikidata', 'not-a-qid'), null);
  assert.equal(externalEntityIdUrl('ror', '03yrm5c26'), 'https://ror.org/03yrm5c26');
  assert.equal(externalEntityIdUrl('sec', '0000320193'), 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0000320193');
  assert.equal(externalEntityIdUrl('lei', '5493006KMX1VFTPYPW14'), 'https://search.gleif.org/#/record/5493006KMX1VFTPYPW14');
  assert.equal(externalEntityIdUrl('bioguide', 'S000148'), 'https://bioguide.congress.gov/search/bio/S000148');
  assert.equal(externalEntityIdUrl('fr_agency', '145'), 'https://www.federalregister.gov/agencies/145');
  assert.equal(externalEntityIdUrl('lcnaf', 'n79079597'), 'https://id.loc.gov/authorities/names/n79079597.html');
});

test('every scheme uses its exact dossier key or a resolved directory ID', () => {
  const routes: Record<string, [string, string]> = {
    bioguide: ['S000033', 'member-of-congress/S000033'],
    house_committee: ['HSAG00', 'congressional-committee/hsag00'],
    federal_register_agency: ['145', 'federal-agency/urn%3Aref%3Afederal-register-agency%3A145'],
    regulations_gov_agency: ['EPA', 'federal-agency/EPA'],
    sam: ['ZFN2JJXBLZT3', 'corporate-family/ZFN2JJXBLZT3'],
    sec: ['320193', 'corporate-family/0000320193'],
    ein: ['94-2404110', 'corporate-family/942404110'],
    fec_committee: ['C00401224', 'pac-committee/C00401224'],
    fjc: ['1388686', 'federal-judge/1388686'],
    nppes: ['1992903769', 'healthcare-provider/1992903769'],
  };
  const needsIdentity = [
    'fec_candidate', 'lei', 'fdic_cert', 'lda_lobbyist', 'lda_registrant', 'lda_client',
    'wikidata', 'wikidata_org', 'ror', 'lcnaf', 'govtrack', 'icpsr', 'opensecrets',
    'cspan', 'wikipedia', 'ballotpedia', 'ipeds_unitid',
  ];
  assert.deepEqual([...Object.keys(routes), ...needsIdentity].sort(), Object.keys(ENTITY_SCHEMES).sort());
  const identity = {entity_id: 'org:face5354dc0d455e'};
  for (const [scheme, [value, route]] of Object.entries(routes)) {
    const links = buildSpicyGovLinks([{scheme, value}, {scheme:'lei', value:'other'}], undefined, identity);
    assert.deepEqual(links.map(link => link.href), ['https://spicygov.ai/#/entity/' + route], scheme);
  }
  for (const scheme of needsIdentity) {
    const identifiers = [{scheme, value:'external-id'}];
    assert.deepEqual(buildSpicyGovLinks(identifiers), [], scheme);
    assert.deepEqual(buildSpicyGovLinks(identifiers, undefined, {entity_id:'external-id'}), [], scheme);
    assert.deepEqual(buildSpicyGovLinks(identifiers, undefined, identity).map(link => link.href),
      ['https://spicygov.ai/entities/?id=org%3Aface5354dc0d455e'], scheme);
  }
});

test('UEIs follow the resolved organization kind, including SAM aliases', () => {
  const uei = 'AB12CD34EF56';
  for (const [kind_detail, archetype] of Object.entries({
    postsecondary_institution: 'hospital-research',
    postsecondary_system: 'hospital-research',
    education_organization: 'hospital-research',
    healthcare_organization: 'hospital-research',
    irs_exempt_organization: 'nonprofit-527',
    political_committee: 'pac-committee',
    fec_noncommittee_filer: 'pac-committee',
    sam_registrant: 'corporate-family',
  })) {
    const links = buildSpicyGovLinks([{scheme:'sam', value:uei}, {scheme:'uei', value:uei}],
      undefined, {entity_id:null, kind_detail});
    assert.deepEqual(links.map(link => link.href), [`https://spicygov.ai/#/entity/${archetype}/${uei}`], kind_detail);
  }
});

test('government UEIs defer to an official identifier or one resolved directory entry', () => {
  const sam = {scheme:'sam', value:'AB12CD34EF56'};
  const hrefs = (kind_detail: string, ids = [sam], entity_id: string | null = 'gov_unit:example') =>
    buildSpicyGovLinks(ids, undefined, {entity_id, kind_detail}).map(link => link.href);
  for (const kind of ['federal_agency', 'federal_agency_unit', 'federal_agency_registration',
    'federal_government_registration', 'court', 'congressional_committee']) {
    assert.deepEqual(hrefs(kind), ['https://spicygov.ai/entities/?id=gov_unit%3Aexample'], kind);
    assert.deepEqual(hrefs(kind, [sam], null), [], kind);
  }
  assert.deepEqual(hrefs('federal_agency', [sam, {scheme:'federal_register_agency', value:'145'}]),
    ['https://spicygov.ai/#/entity/federal-agency/urn%3Aref%3Afederal-register-agency%3A145']);
  assert.deepEqual(hrefs('congressional_committee', [{scheme:'house_committee', value:'HSAG00'}, sam]),
    ['https://spicygov.ai/#/entity/congressional-committee/hsag00']);
});

test('resolved institution, tax-exempt and lobbyist records use their own archetypes', () => {
  const route = (scheme: string, value: string, kind_detail: string, entity_id: string | null = null) =>
    buildSpicyGovLinks([{scheme, value}], undefined, {entity_id, kind_detail})[0].href;
  assert.equal(route('ein', '042103580', 'postsecondary_institution'),
    'https://spicygov.ai/#/entity/hospital-research/042103580');
  assert.equal(route('ein', '42-0179650', 'irs_exempt_organization', 'org:d74b96dfb30d3ef2'),
    'https://spicygov.ai/#/entity/nonprofit-527/420179650');
  assert.equal(route('ein', '53-0196605', 'nonprofit'),
    'https://spicygov.ai/#/entity/nonprofit/530196605');
  assert.equal(route('lda_lobbyist', '100', 'lobbyist', 'person:b66e5c6090ed706b'),
    'https://spicygov.ai/#/entity/lobbyist-witness/person%3Ab66e5c6090ed706b');
});

test('SpicyGov deduplicates aliases and refuses unknown committees, malformed keys and uncovered agencies', () => {
  const links = buildSpicyGovLinks([
    {scheme:'bioguide',value:'P000034'}, {scheme:'bioguide_id',value:'P000034'},
    {scheme:'house_committee',value:'HSAG00'}, {scheme:'house_committee',value:'hszz00'},
    {scheme:'house_committee',value:'n2005025889'}, {scheme:'sec',value:'123/45'},
    {scheme:'bioguide',value:'P000O34'}, {scheme:'fjc',value:'1?x=1'},
    {scheme:'ein',value:'000000000'}, {scheme:'sam',value:''},
    {scheme:'agency_code',value:'EPA'}, {scheme:'agency_code',value:'NNCO'},
    {scheme:'cik',value:'320193'}, {scheme:'sec',value:'0000320193'},
  ], {regulations_gov_agency: code => code === 'EPA'});
  assert.deepEqual(links.map(link => new URL(link.href).hash), [
    '#/entity/member-of-congress/P000034', '#/entity/congressional-committee/hsag00',
    '#/entity/federal-agency/EPA', '#/entity/corporate-family/0000320193',
  ]);
});

test('archive sources contain no legacy SpicyGov dataset or table links', () => {
  const dir = new URL('.', import.meta.url);
  for (const file of readdirSync(dir, {recursive:true})) {
    if (!/\.tsx?$/.test(file) || file.endsWith('.test.ts')) continue;
    assert.doesNotMatch(readFileSync(new URL(file, dir), 'utf8'), /[?&](?:dataset|table)=/, file);
  }
});

test('nomination profiles require the matching Congress.gov revision', async () => {
  const {spicyGovNominationKey} = await import('./spicygov-nomination-keys.ts');
  const id = '119-pn-1272-3';
  const updated = '2026-11-21T12:00:41Z';
  const revision = spicyGovNominationKey(id, updated);
  assert(revision);
  assert.equal(revision.congress, '119');
  assert.equal(revision.citation, 'PN1272-3');
  assert.equal(revision.update_date, updated);
  assert.match(revision.source_revision_sha256, /^sha256:[a-f0-9]{64}$/);
  assert.equal(spicyGovNominationKey(id, '2026-11-21T12:00:40Z'), null);
  assert.equal(spicyGovNominationKey('119-pn-1272', updated), null);
});

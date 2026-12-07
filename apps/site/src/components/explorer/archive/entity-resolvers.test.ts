import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildSpicyGovLinks,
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

test('buildSpicyGovLinks produces deduplicated cross-stack Explorer links', () => {
  const links = buildSpicyGovLinks([
    { scheme: 'bioguide', value: 'S000148' },
    { scheme: 'bioguide_id', value: 'S000148' },
    { scheme: 'regulations_gov_agency', value: 'EPA' },
    { scheme: 'uei', value: 'ZQGGHJH74DW7' },
    { scheme: 'wikidata', value: 'Q48340' },
  ]);
  assert.equal(links.length, 3);
  assert.equal(links[0]?.href, 'https://spicygov.ai/?dataset=members&filter=bioguide_id%3AS000148');
  assert.equal(links[1]?.href, 'https://spicygov.ai/?dataset=dockets&filter=agency_id%3AEPA');
  assert.equal(links[2]?.href, 'https://spicygov.ai/?dataset=sam_entities&filter=uei%3AZQGGHJH74DW7');
});

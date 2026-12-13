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

test('SpicyGov dashboards use exact keys, including supported collections, and dedupe aliases', () => {
  const links = buildSpicyGovLinks([
    {scheme:'bioguide',value:'P000034'}, {scheme:'bioguide_id',value:'P000034'},
    {scheme:'house_committee',value:'HSAG00'}, {scheme:'sam',value:'ZQGGHJH74DW7'},
    {scheme:'fec_candidate',value:'H8NJ03073'}, {scheme:'fec_committee',value:'C00000001'},
    {scheme:'house_committee',value:'n2005025889'}, {scheme:'sec',value:'123'},
    {scheme:'bioguide',value:'P000O34'}, {scheme:'lda_lobbyist',value:'100'},
    {scheme:'ein',value:'000000000'}, {scheme:'sam',value:''},
    {scheme:'fec_candidate',value:'H9PA12018'},
    {scheme:'agency_code',value:'EPA'}, {scheme:'agency_code',value:'NNCO'},
  ], {fec_candidate: id => id === 'H8NJ03073', regulations_gov_agency: code => code === 'EPA'});
  assert.deepEqual(links.map(link => {
    const url = new URL(link.href);
    assert.equal(url.origin, 'https://spicygov.ai');
    const params = url.searchParams;
    assert.deepEqual(JSON.parse(params.get('where')!), [{column:link.column, value:link.value}]);
    return [params.get('table'), link.column, link.value, params.get('view')];
  }), [
    ['members','bioguide_id','P000034','profile'],
    ['committees','system_code','hsag00','profile'],
    ['sam_entities','uei','ZQGGHJH74DW7','collection'],
    ['fec_candidate_history','candidate_id','H8NJ03073','collection'],
    ['fec_committees','committee_id','C00000001','profile'],
    ['agency_stats','agency_code','EPA','profile'],
  ]);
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

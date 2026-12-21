import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {
  clearSpicyEntitiesPackCache,
  formatRelationshipDates,
  lookupSpicyEntityRelationships,
  normalizeProjectedRelationshipRow,
  relationshipTypeLabel,
  summarizeStandingRelationships,
  validateSpicyEntitiesUrl,
} from './spicyentities-lookup.ts';

function sha256(bytes: Uint8Array): string {
  return createHash('sha256').update(bytes).digest('hex');
}

function makeFakePublication(options?: {
  relBytes?: Uint8Array;
  relSha?: string;
  relLength?: number;
  relUrl?: string;
  relPath?: string;
  relAudience?: string;
  privacyPassed?: boolean;
  schemaVersion?: string;
}) {
  const relBytes = options?.relBytes ?? new TextEncoder().encode('PAR1-relationships-fixture');
  return {
    relBytes,
    manifest: {
      schemaVersion: options?.schemaVersion ?? 'spicyentities.publication.v1',
      releaseId: 'urn:spicyentities:release:seed-v41:test',
      publishedAt: '2026-12-09T14:00:00Z',
      lockSha256: 'a'.repeat(64),
      privacyAudit: {
        passed: options?.privacyPassed ?? true,
        publishableRelationships: 4,
      },
      tables: {
        projected_relationships: {
          audience: options?.relAudience ?? 'publishable',
          bytes: options?.relLength ?? relBytes.byteLength,
          sha256: options?.relSha ?? sha256(relBytes),
          ...(options?.relUrl ? {url: options.relUrl} : {}),
          ...(options?.relPath
            ? {path: options.relPath}
            : options?.relUrl
              ? {}
              : {path: 'releases/seed-v41/projected_relationships.parquet'}),
        },
      },
    },
  };
}

function makeResponse(body: Uint8Array | string, status = 200, url = ''): Response {
  const resp = new Response(body, {status});
  if (url) {
    Object.defineProperty(resp, 'url', {value: url, configurable: true});
  }
  return resp;
}

test('validateSpicyEntitiesUrl enforces HTTPS, host allowlist, and rejects traversal/query/fragment/backslashes', () => {
  assert.equal(
    validateSpicyEntitiesUrl('https://data.spicygov.ai/spicyentities/publication.v1.json').hostname,
    'data.spicygov.ai',
  );
  assert.equal(
    validateSpicyEntitiesUrl('http://127.0.0.1:8787/spicyentities/publication.v1.json').hostname,
    '127.0.0.1',
  );
  for (const bad of [
    'http://data.spicygov.ai/spicyentities/publication.v1.json',
    'https://evil.example.test/spicyentities/publication.v1.json',
    'https://user:pass@data.spicygov.ai/spicyentities/publication.v1.json',
    'https://data.spicygov.ai/spicyentities/publication.v1.json?token=1',
    'https://data.spicygov.ai/spicyentities/publication.v1.json#frag',
    'https://data.spicygov.ai/spicyentities/../secret.parquet',
    'https://data.spicygov.ai/spicyentities/%2e%2e/secret.parquet',
    'https://data.spicygov.ai/spicyentities/%252e%252e/secret.parquet',
    'https://data.spicygov.ai/spicyentities\\secret.parquet',
  ]) {
    assert.throws(() => validateSpicyEntitiesUrl(bad), `Expected rejection for ${bad}`);
  }
});

test('lookupSpicyEntityRelationships verifies SHA-256, filters strictly publishable rows, and indexes both directions', async () => {
  clearSpicyEntitiesPackCache();
  const {relBytes, manifest} = makeFakePublication();
  const pubUrl = 'https://data.spicygov.ai/spicyentities/publication.v1.json';
  const relUrl = 'https://data.spicygov.ai/spicyentities/releases/seed-v41/projected_relationships.parquet';

  const fetchImpl = (async (input: string | URL | Request) => {
    const url = String(input);
    if (url === pubUrl) return makeResponse(JSON.stringify(manifest), 200, pubUrl);
    if (url === relUrl) return makeResponse(relBytes, 200, relUrl);
    return makeResponse('not found', 404, url);
  }) as typeof fetch;

  const decodeParquet = async () => [
    {
      relationship_key: 'k_campaign',
      relationship_type: 'principal_campaign_committee',
      subject_kind: 'person',
      subject_system: 'fec_candidate',
      subject_identifier: 'H0VA01001',
      subject_entity_id: 'person:1111111111111111',
      object_kind: 'organization',
      object_system: 'fec_committee',
      object_identifier: 'C00123456',
      object_entity_id: 'org:9999999999999999',
      role_detail: null,
      valid_from: '2022-01-01',
      valid_through: '2024-12-31',
      is_current: false,
      assumed_open: false,
      asserted_by: 'fec:candidate-master',
      episode_count: 1n,
      conflict: false,
      audience: 'publishable',
    },
    {
      relationship_key: 'k_testified',
      relationship_type: 'testified_representing',
      subject_kind: 'person',
      subject_system: 'ct_witness_appearance',
      subject_identifier: '00be09eb149a8f02',
      subject_entity_id: 'person:1111111111111111',
      object_kind: 'organization',
      object_system: 'federal_agencies',
      object_identifier: 'energy-department',
      object_entity_id: 'org:2222222222222222',
      role_detail: 'Deputy Secretary',
      date_precision: 'exact_day',
      valid_from: new Date('2024-03-10T00:00:00Z'),
      valid_through: new Date('2024-03-10T00:00:00Z'),
      is_current: false,
      assumed_open: false,
      asserted_by: 'congressional-tech:witness-appearances',
      episode_count: 2n,
      conflict: false,
      audience: 'publishable',
    },
    {
      relationship_key: 'k_former',
      relationship_type: 'former_official_of',
      subject_kind: 'person',
      subject_system: 'lda_lobbyist',
      subject_identifier: '12345',
      subject_entity_id: 'person:1111111111111111',
      object_kind: 'organization',
      object_system: 'federal_agencies',
      object_identifier: 'energy-department',
      object_entity_id: 'org:2222222222222222',
      role_detail: 'Chief of Staff',
      valid_from: '2018-01-01',
      valid_through: '2021-01-20',
      is_current: false,
      assumed_open: false,
      asserted_by: 'lda:covered-positions',
      episode_count: 1n,
      conflict: false,
      audience: 'publishable',
    },
    {
      relationship_key: 'k_parent',
      relationship_type: 'ultimate_parent',
      subject_kind: 'organization',
      subject_system: 'sam',
      subject_identifier: 'SUB1',
      subject_entity_id: 'org:3333333333333333',
      object_kind: 'organization',
      object_system: 'sam',
      object_identifier: 'PAR1',
      object_entity_id: 'org:2222222222222222',
      role_detail: null,
      valid_from: '2021-06-01',
      valid_through: null,
      is_current: true,
      assumed_open: true,
      asserted_by: 'usaspending:prime-transaction-parent',
      episode_count: 1n,
      conflict: false,
      audience: 'publishable',
    },
    {
      // Non-publishable row MUST be filtered out fail-closed!
      relationship_key: 'k_internal_secret',
      relationship_type: 'former_official_of',
      subject_kind: 'person',
      subject_system: 'internal',
      subject_identifier: 'x',
      subject_entity_id: 'person:1111111111111111',
      object_kind: 'organization',
      object_system: 'federal_agencies',
      object_identifier: 'energy-department',
      object_entity_id: 'org:2222222222222222',
      role_detail: 'SECRET',
      valid_from: '2025-01-01',
      valid_through: null,
      is_current: true,
      assumed_open: false,
      asserted_by: 'internal:test',
      episode_count: 1n,
      conflict: false,
      audience: 'internal_evidence_only',
    },
  ];

  const result = await lookupSpicyEntityRelationships(
    ['person:1111111111111111', 'org:2222222222222222'],
    {publicationUrl: pubUrl, fetchImpl, decodeParquet},
  );
  assert.equal(result.available, true);
  assert.equal(result.releaseId, 'urn:spicyentities:release:seed-v41:test');

  const personRels = result.byEntityId.get('person:1111111111111111') ?? [];
  assert.deepEqual(
    personRels.map((r) => r.relationship_type),
    ['testified_representing', 'former_official_of', 'principal_campaign_committee'],
  );
  assert.equal(personRels[0].direction, 'outgoing');
  assert.equal(personRels[0].counterparty_entity_id, 'org:2222222222222222');
  assert.equal(personRels[0].valid_from, '2024-03-10');
  assert.equal(personRels[0].episode_count, 2);

  const orgRels = result.byEntityId.get('org:2222222222222222') ?? [];
  assert.deepEqual(
    orgRels.map((r) => r.relationship_type),
    ['testified_representing', 'former_official_of', 'ultimate_parent'],
  );
  assert.equal(orgRels.every((r) => r.direction === 'incoming'), true);
  const summary = summarizeStandingRelationships(orgRels);
  assert.equal(summary.total, 3);
  assert.equal(summary.incomingCount, 3);
  assert.equal(summary.outgoingCount, 0);
});

test('lookupSpicyEntityRelationships degrades fail-closed on SHA, privacy, audience, redirect, prefix, and size violations', async () => {
  const pubUrl = 'https://data.spicygov.ai/spicyentities/publication.v1.json';
  const relUrl = 'https://data.spicygov.ai/spicyentities/releases/seed-v41/projected_relationships.parquet';

  const cases = [
    {name: 'bad SHA-256', pub: makeFakePublication({relSha: '0'.repeat(64)})},
    {name: 'bad byte length', pub: makeFakePublication({relLength: 99999})},
    {name: 'privacyAudit false', pub: makeFakePublication({privacyPassed: false})},
    {name: 'non-publishable audience', pub: makeFakePublication({relAudience: 'internal_evidence_only'})},
    {name: 'wrong schemaVersion', pub: makeFakePublication({schemaVersion: 'spicyentities.publication.v99'})},
    {name: 'cross-origin url', pub: makeFakePublication({relUrl: 'https://evil.example.test/spicyentities/projected_relationships.parquet'})},
    {name: 'prefix escape path', pub: makeFakePublication({relPath: '../other/projected_relationships.parquet'})},
  ];

  for (const tc of cases) {
    clearSpicyEntitiesPackCache();
    const fetchImpl = (async (input: string | URL | Request) => {
      const url = String(input);
      if (url === pubUrl) return makeResponse(JSON.stringify(tc.pub.manifest), 200, pubUrl);
      if (url === relUrl) return makeResponse(tc.pub.relBytes, 200, relUrl);
      return makeResponse('not found', 404, url);
    }) as typeof fetch;

    const res = await lookupSpicyEntityRelationships(['person:1111111111111111'], {
      publicationUrl: pubUrl,
      fetchImpl,
      decodeParquet: async () => {
        throw new Error(`decodeParquet must not execute for ${tc.name}`);
      },
    });
    assert.equal(res.available, false, tc.name);
    assert.equal(res.byEntityId.size, 0, tc.name);
  }

  // Post-redirect cross-origin response URL must also fail closed
  clearSpicyEntitiesPackCache();
  const good = makeFakePublication();
  const redirectFetch = (async (input: string | URL | Request) => {
    const url = String(input);
    if (url === pubUrl) return makeResponse(JSON.stringify(good.manifest), 200, 'https://evil.example.test/spicyentities/publication.v1.json');
    return makeResponse(good.relBytes, 200, relUrl);
  }) as typeof fetch;
  const redirRes = await lookupSpicyEntityRelationships(['person:1111111111111111'], {
    publicationUrl: pubUrl,
    fetchImpl: redirectFetch,
    decodeParquet: async () => [],
  });
  assert.equal(redirRes.available, false);
});

test('StrictMode safety: aborting one caller signal never aborts or poisons the shared relationships cache', async () => {
  clearSpicyEntitiesPackCache();
  const good = makeFakePublication();
  const pubUrl = 'https://data.spicygov.ai/spicyentities/publication.v1.json';
  const relUrl = 'https://data.spicygov.ai/spicyentities/releases/seed-v41/projected_relationships.parquet';

  let fetchCalls = 0;
  let releaseGate!: () => void;
  const gate = new Promise<void>((resolve) => {
    releaseGate = resolve;
  });

  const prevFetch = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request) => {
    fetchCalls += 1;
    const url = String(input);
    if (url === pubUrl) {
      await gate;
      return makeResponse(JSON.stringify(good.manifest), 200, pubUrl);
    }
    if (url === relUrl) return makeResponse(good.relBytes, 200, relUrl);
    return makeResponse('not found', 404, url);
  }) as typeof fetch;

  try {
    const c1 = new AbortController();
    const p1 = lookupSpicyEntityRelationships(['person:1111111111111111'], {
      publicationUrl: pubUrl,
      signal: c1.signal,
    });
    const p2 = lookupSpicyEntityRelationships(['person:1111111111111111'], {
      publicationUrl: pubUrl,
    });

    // Abort caller 1 immediately (simulating React 19 StrictMode double-mount cleanup)
    c1.abort();
    const r1 = await p1;
    assert.equal(r1.available, false);

    // Release network response — caller 2 finishes cleanly without re-fetching manifest
    releaseGate();
    await p2;
    assert.equal(fetchCalls, 2); // 1 manifest + 1 parquet, never poisoned or retried due to caller 1 abort
  } finally {
    globalThis.fetch = prevFetch;
    clearSpicyEntitiesPackCache();
  }
});

test('a hearing is a single occurrence and only a confirmed day supplies a date', () => {
  const appearance = {
    audience: 'publishable',
    relationship_key: 'appearance',
    relationship_type: 'testified_representing',
    subject_entity_id: 'person:witness',
    object_entity_id: 'org:represented',
    valid_from: '2015-01-01',
    valid_through: '2015-01-01',
    is_current: true,
    assumed_open: true,
  };
  for (const precision of [undefined, 'unknown', 'year']) {
    const row = normalizeProjectedRelationshipRow({...appearance, date_precision: precision});
    assert.ok(row);
    assert.equal(row.valid_from, null);
    assert.equal(row.valid_through, null);
    assert.equal(formatRelationshipDates(row), null);
    assert.equal(row.is_current, false);
    assert.equal(row.assumed_open, false);
  }
  const exact = normalizeProjectedRelationshipRow({...appearance, date_precision: 'exact_day'});
  assert.ok(exact);
  assert.equal(exact.valid_from, '2015-01-01');
  assert.equal(exact.valid_through, '2015-01-01');
  assert.equal(exact.is_current, false);
  assert.equal(exact.assumed_open, false);

  const role = normalizeProjectedRelationshipRow({
    ...appearance, relationship_type: 'ultimate_parent', valid_through: null,
  });
  assert.ok(role);
  assert.equal(role.valid_from, '2015-01-01');
  assert.equal(role.is_current, true);
  assert.equal(role.assumed_open, true);
});

test('relationshipTypeLabel and formatRelationshipDates render clear human labels for witnesses and organizations', () => {
  assert.equal(relationshipTypeLabel('testified_representing', 'outgoing', 'person'), 'Testified Representing');
  assert.equal(relationshipTypeLabel('former_official_of', 'outgoing', 'person'), 'Former Official Of');
  assert.equal(relationshipTypeLabel('appointed_to', 'outgoing', 'person'), 'Appointed To');
  assert.equal(relationshipTypeLabel('former_official_of', 'incoming', 'organization'), 'Former Official');
  assert.equal(relationshipTypeLabel('appointed_to', 'incoming', 'organization'), 'Appointee');
  assert.equal(relationshipTypeLabel('ultimate_parent', 'outgoing', 'organization'), 'Ultimate Parent');
  assert.equal(relationshipTypeLabel('ultimate_parent', 'incoming', 'organization'), 'Subsidiary');
  assert.equal(relationshipTypeLabel('connected_organization', 'outgoing', 'organization'), 'Connected Organization');

  assert.equal(
    formatRelationshipDates({valid_from: '2021-01-01', valid_through: '2024-12-31', is_current: false, assumed_open: false}),
    '2021–2024',
  );
  assert.equal(
    formatRelationshipDates({valid_from: '2025-07-22', valid_through: null, is_current: true, assumed_open: false}),
    '2025–present',
  );
  assert.equal(
    formatRelationshipDates({valid_from: '2015-01-01', valid_through: '2015-01-01', is_current: false, assumed_open: false}),
    '2015',
  );
});

test('prepared and interactive profiles use the same archive identifiers and key limits', async () => {
  const {identityInputs} = await import('./identity-inputs.ts');
  const {identityLookupKeys} = await import('./spicyentities-lookup.ts');
  const rows = Array.from({length: 12}, (_, i) => ({witness_key: 'W'+i}));
  const record = {
    bioguide_id:'older', matched_bioguide_id:'named', witness_key:'W1',
    appearances:[{witness_type:'member_statement',witness_key:'STATEMENT'}, ...rows],
  };
  const witness = identityInputs('witness', record);
  assert.deepEqual(witness.identifiers, [{scheme:'bioguide',value:'named'}]);
  const plan = identityLookupKeys(witness.identifiers, witness.witnessKeys, witness.entityKind);
  assert.equal(plan.witnessKeys.length, 10);
  assert.deepEqual(plan.lookupPairs.filter(p => p.scheme === 'ct_witness_appearance').map(p => p.value),
    ['w1','statement','w0','w2','w3']);
  assert.deepEqual(identityInputs('person', record).witnessKeys, rows.map(row => row.witness_key));
  const org = identityInputs('organization', {organization_ids:[
    {id_scheme:'wikidata',id_value:' Q12 '},{scheme:'agency_code',value:'ABC'},{scheme:'',value:'ignored'},
  ]});
  assert.deepEqual(identityLookupKeys(org.identifiers, [], org.entityKind, {agency_code:'regulations_gov_agency'}).lookupPairs,
    [{scheme:'wikidata_org',value:'Q12'},{scheme:'regulations_gov_agency',value:'ABC'}]);
});

test('member committee history includes only memberships asserted for that member', async () => {
  const {isMemberCommitteeAssignment} = await import('./identity-inputs.ts');
  const row = {direction:'outgoing',relationship_type:'committee_member',asserted_by:'congress:committee-assignments',
    subject_system:'bioguide',subject_identifier:'P000034'};
  assert.equal(isMemberCommitteeAssignment('member','P000034',row),true);
  for (const changes of [{direction:'incoming'},{asserted_by:'other source'},{subject_identifier:'OTHER'},
    {relationship_type:'testified_representing'},{relationship_type:'principal_campaign_committee'},
    {subject_system:'other'}]) {
    assert.equal(isMemberCommitteeAssignment('member','P000034',{...row,...changes}),false);
  }
  for (const kind of ['person','organization','witness'] as const) {
    assert.equal(isMemberCommitteeAssignment(kind,'P000034',row),false);
  }
});

import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import test from 'node:test';
import {
  DEFAULT_WITNESS_PROFILES_URL,
  claimTypeLabel,
  clearWitnessProfilesCache,
  disclosureTypeLabel,
  formatClaimYearSpan,
  formatDisclosureAmount,
  lookupWitnessProfile,
  orgMatchTierLabel,
  summarizeGrants,
  validateWitnessProfilesUrl,
} from './witness-profiles-lookup.ts';

function sha256(buf: Buffer): string {
  return createHash('sha256').update(buf).digest('hex');
}

// Real 1-row ZSTD-compressed Parquet fixtures for offline hyparquet + shared-cache testing.
const REAL_GRANTS_PARQUET = Buffer.from(
  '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AAAAQI9AGAgAAAAAAECPQAAZLBUEFQAVAgAVABUQFQIAPCkGGSYAAgAAACYAHBUMGTUABhAZGA5ldmlkZW5jZV9xdW90ZRUMFgIWpAEWyAEmjgwmxAscNgAoCk5TRiAkMSwwMDAYCk5TRiAkMSwwMDAAGSwVBBUAFQIAFQAVEBUCADwWFBkGGSYAAgAAACYAHBUMGTUABhAZGAhhdWRpZW5jZRUMFgIWjAEWsAEmzg0mjA0cNgAoBnB1YmxpYxgGcHVibGljABksFQQVABUCABUAFRAVAgA8FgwZBhkmAAIAAAAWhg0WAiYIFrQOABkcGAxBUlJPVzpzY2hlbWEYjAUvLy8vLytBQkFBQVFBQUFBQUFBS0FBd0FCZ0FGQUFnQUNnQUFBQUFCQkFBTUFBQUFDQUFJQUFBQUJBQUlBQUFBQkFBQUFBZ0FBQUI4QVFBQVBBRUFBQXdCQUFEWUFBQUFwQUFBQUdnQUFBQTBBQUFBQkFBQUFMVCsvLzhBQUFFRkVBQUFBQndBQUFBRUFBQUFBQUFBQUFnQUFBQmhkV1JwWlc1alpRQUFBQUNrL3YvLzRQNy8vd0FBQVFVUUFBQUFJQUFBQUFRQUFBQUFBQUFBRGdBQUFHVjJhV1JsYm1ObFgzRjFiM1JsQUFEVS92Ly9FUC8vL3dBQUFRTVFBQUFBSkFBQUFBUUFBQUFBQUFBQUNnQUFBR0Z0YjNWdWRGOTFjMlFBQUFBQUJnQUlBQVlBQmdBQUFBQUFBZ0JJLy8vL0FBQUJCUkFBQUFBZ0FBQUFCQUFBQUFBQUFBQU9BQUFBWm5WdVpHbHVaMTl6YjNWeVkyVUFBRHovLy85NC8vLy9BQUFCQlJBQUFBQWdBQUFBQkFBQUFBQUFBQUFQQUFBQVpHbHpZMnh2YzNWeVpWOTBlWEJsQUd6Ly8vK28vLy8vQUFBQkJSQUFBQUFjQUFBQUJBQUFBQUFBQUFBSUFBQUFZbTlrZVY5emFHRUFBQUFBbVAvLy85VC8vLzhBQUFFRkVBQUFBQndBQUFBRUFBQUFBQUFBQUFzQUFBQjNhWFJ1WlhOelgydGxlUURFLy8vL0VBQVVBQWdBQmdBSEFBd0FBQUFRQUJBQUFBQUFBQUVGRUFBQUFDQUFBQUFFQUFBQUFBQUFBQWdBQUFCamJHRnBiVjlwWkFBQUFBQUVBQVFBQkFBQUFBQUFBQUE9ABggcGFycXVldC1jcHAtYXJyb3cgdmVyc2lvbiAyMS4wLjAZjBwAABwAABwAABwAABwAABwAABwAABwAAAA1BwAAUEFSMQ==',
  'base64',
);

const REAL_CAREER_PARQUET = Buffer.from(
  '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d0FCZ0FGQUFnQUNnQUFBQUFCQkFBTUFBQUFDQUFJQUFBQUJBQUlBQUFBQkFBQUFBY0FBQUE4QVFBQS9BQUFBTXdBQUFDY0FBQUFhQUFBQURRQUFBQUVBQUFBOFA3Ly93QUFBUVVRQUFBQUhBQUFBQVFBQUFBQUFBQUFDQUFBQUdGMVpHbGxibU5sQUFBQUFPRCsvLzhjLy8vL0FBQUJCUkFBQUFBZ0FBQUFCQUFBQUFBQUFBQU9BQUFBWlhacFpHVnVZMlZmY1hWdmRHVUFBQkQvLy85TS8vLy9BQUFCQlJBQUFBQWdBQUFBQkFBQUFBQUFBQUFNQUFBQWIzSm5ZVzVwZW1GMGFXOXVBQUFBQUVELy8vOTgvLy8vQUFBQkJSQUFBQUFjQUFBQUJBQUFBQUFBQUFBS0FBQUFZMnhoYVcxZmRIbHdaUUFBYlAvLy82ai8vLzhBQUFFRkVBQUFBQndBQUFBRUFBQUFBQUFBQUFnQUFBQmliMlI1WDNOb1lRQUFBQUNZLy8vLzFQLy8vd0FBQVFVUUFBQUFIQUFBQUFRQUFBQUFBQUFBQ3dBQUFIZHBkRzVsYzNOZmEyVjVBTVQvLy84UUFCUUFDQUFHQUFjQURBQUFBQkFBRUFBQUFBQUFBUVVRQUFBQUlBQUFBQVFBQUFBQUFBQUFDQUFBQUdOc1lXbHRYMmxrQUFBQUFBUUFCQUFFQUFBQUFBQUFBQT09ABggcGFycXVldC1jcHAtYXJyb3cgdmVyc2lvbiAyMS4wLjAZfBwAABwAABwAABwAABwAABwAABwAAABHBgAAUEFSMQ==',
  'base64',
);

function buildMockRelease(options?: {
  pointerOverrides?: Record<string, unknown>;
  grantsBytes?: Buffer;
  careerBytes?: Buffer;
  includeInternalFile?: boolean;
}) {
  const grantsBuf = options?.grantsBytes ?? Buffer.from('PAR1-grants-fixture');
  const careerBuf = options?.careerBytes ?? Buffer.from('PAR1-career-fixture');
  const baseUrl = 'https://data.spicygov.ai/congressional-tech/witness-profiles/releases/test-rel/';
  const pointer = {
    schema_version: 'witness-profiles-release@1',
    dataset: 'congressional-tech-witness-profiles',
    release_id: 'test-rel',
    published_at_utc: '2026-12-08T22:52:15Z',
    audience: 'public',
    base_url: baseUrl,
    pii_audit: {passed: true, pii_leaks_total: 0},
    files: {
      'witness_grant_disclosures.parquet': {
        bytes: grantsBuf.byteLength,
        rows: 3,
        sha256: sha256(grantsBuf),
      },
      'witness_career_claims.parquet': {
        bytes: careerBuf.byteLength,
        rows: 3,
        sha256: sha256(careerBuf),
      },
      ...(options?.includeInternalFile
        ? {
            'internal_dedupe_signals.parquet': {
              bytes: 16,
              rows: 1,
              sha256: 'a'.repeat(64),
            },
          }
        : {}),
    },
    ...(options?.pointerOverrides ?? {}),
  };

  const fetchedUrls: string[] = [];
  const fetchImpl = (async (input: string | URL | Request): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    fetchedUrls.push(url);
    if (url === DEFAULT_WITNESS_PROFILES_URL) {
      return new Response(JSON.stringify(pointer), {
        status: 200,
        headers: {'content-type': 'application/json'},
      });
    }
    if (url === `${baseUrl}witness_grant_disclosures.parquet`) {
      return new Response(new Uint8Array(grantsBuf), {status: 200});
    }
    if (url === `${baseUrl}witness_career_claims.parquet`) {
      return new Response(new Uint8Array(careerBuf), {status: 200});
    }
    return new Response('not found', {status: 404});
  }) as typeof fetch;

  return {pointer, fetchImpl, fetchedUrls};
}

const SAMPLE_GRANT_ROWS: Record<string, unknown>[] = [
  {
    claim_id: 'wgd_fed_1',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    disclosure_type: 'federal_grant_contract',
    funding_source: 'Department of Commerce',
    normalized_funding_source: 'Department of Commerce',
    recipient_entity: 'SentinelOne',
    foreign_entity: null,
    grant_or_contract_type: 'contract',
    amount_raw: '$11,242,139',
    amount_usd: 11242139,
    fiscal_years: 'FY2023-FY2025',
    signature_date_iso: '2025-01-22',
    evidence_quote: 'Department of Commerce $11,242,139',
    byte_start: 4210n,
    byte_end: 4244n,
    on_ocr_page: false,
    ocr_repaired: false,
    attachment_status: 'accepted_at_appearance',
    audience: 'public',
  },
  {
    claim_id: 'wgd_foreign_1',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    disclosure_type: 'foreign_gov_payment',
    funding_source: 'European Space Agency',
    normalized_funding_source: 'European Space Agency',
    recipient_entity: 'SentinelOne',
    foreign_entity: 'European Space Agency',
    grant_or_contract_type: 'contract',
    amount_raw: '$1.59M',
    amount_usd: 1590000,
    fiscal_years: 'awarded in 2022',
    signature_date_iso: '2025-01-22',
    evidence_quote: 'Payload delivery contract with European Space Agency: $1.59M',
    byte_start: 5494n,
    byte_end: 5729n,
    on_ocr_page: true,
    ocr_repaired: false,
    attachment_status: 'accepted_at_appearance',
    audience: 'public',
  },
  {
    claim_id: 'wgd_other_witness',
    witness_key: '01164ed752763caa',
    body_sha: 'aa'.repeat(32),
    disclosure_type: 'federal_grant_contract',
    funding_source: 'Indian Health Service',
    normalized_funding_source: 'Indian Health Service',
    recipient_entity: null,
    foreign_entity: null,
    grant_or_contract_type: 'grant',
    amount_raw: '$837,000/year',
    amount_usd: 837000,
    fiscal_years: null,
    signature_date_iso: '2023-03-03',
    evidence_quote: 'Awarding Agency: Indian Health Service',
    byte_start: 100n,
    byte_end: 200n,
    on_ocr_page: false,
    ocr_repaired: false,
    attachment_status: 'accepted_at_appearance',
    audience: 'public',
  },
  {
    claim_id: 'wgd_internal_should_skip',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    disclosure_type: 'federal_grant_contract',
    funding_source: 'Internal Only',
    normalized_funding_source: 'Internal Only',
    evidence_quote: 'Should never be returned',
    audience: 'internal',
  },
  {
    claim_id: 'wgd_null_audience_should_skip',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    disclosure_type: 'federal_grant_contract',
    funding_source: 'Missing Audience',
    normalized_funding_source: 'Missing Audience',
    evidence_quote: 'Null audience must be skipped fail-closed',
    audience: null,
  },
];

const SAMPLE_CAREER_ROWS: Record<string, unknown>[] = [
  {
    claim_id: 'wcc_fid_1',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    claim_type: 'fiduciary',
    organization: 'Scientific Advisory Committee',
    normalized_organization: 'Scientific Advisory Committee',
    parent_body: 'Face the Fight',
    normalized_parent_body: 'Face the Fight',
    role: 'Co-Chair',
    degree_level: null,
    field_of_study: null,
    start_year: 2023,
    end_year: null,
    date_scope: 'role_exact',
    as_of_date: '2025-01-22',
    evidence_quote: '2023-Pres. Face the Fight, Scientific Advisory Committee Co-Chair',
    byte_start: 1319n,
    byte_end: 1384n,
    on_ocr_page: false,
    ocr_repaired: false,
    attachment_status: 'accepted_at_appearance',
    audience: 'public',
  },
  {
    claim_id: 'wcc_emp_1',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    claim_type: 'employment',
    organization: 'SentinelOne',
    normalized_organization: 'SentinelOne',
    parent_body: null,
    normalized_parent_body: null,
    role: 'Vice President for Cybersecurity Strategy',
    degree_level: null,
    field_of_study: null,
    start_year: 2020,
    end_year: 2025,
    date_scope: 'role_exact',
    as_of_date: '2025-01-22',
    evidence_quote: 'Position/Title: Vice President for Cybersecurity Strategy, SentinelOne',
    byte_start: 5047n,
    byte_end: 5117n,
    on_ocr_page: false,
    ocr_repaired: false,
    attachment_status: 'accepted_at_appearance',
    audience: 'public',
  },
  {
    claim_id: 'wcc_missing_audience_should_skip',
    witness_key: '00be09eb149a8f02',
    body_sha: '88'.repeat(32),
    claim_type: 'employment',
    organization: 'Unlabeled Corp',
    evidence_quote: 'Omitted audience must be skipped fail-closed',
  },
  {
    claim_id: 'wcc_other',
    witness_key: 'ffffffffffffffff',
    body_sha: 'bb'.repeat(32),
    claim_type: 'education',
    organization: 'State University',
    normalized_organization: 'State University',
    role: null,
    degree_level: 'doctorate',
    field_of_study: 'Public Policy',
    start_year: null,
    end_year: 2012,
    date_scope: null,
    as_of_date: null,
    evidence_quote: 'Ph.D. in Public Policy, State University (2012)',
    byte_start: 10n,
    byte_end: 55n,
    on_ocr_page: false,
    ocr_repaired: false,
    attachment_status: 'accepted_at_appearance',
    audience: 'public',
  },
];

async function mockDecodeParquet(_bytes: ArrayBuffer, fileName: string): Promise<Record<string, unknown>[]> {
  if (fileName === 'witness_grant_disclosures.parquet') return SAMPLE_GRANT_ROWS;
  if (fileName === 'witness_career_claims.parquet') return SAMPLE_CAREER_ROWS;
  throw new Error(`Unexpected file decoded: ${fileName}`);
}

test('validateWitnessProfilesUrl enforces HTTPS, host allowlist, and rejects traversal/query/fragment/backslashes', () => {
  assert.equal(validateWitnessProfilesUrl(DEFAULT_WITNESS_PROFILES_URL).hostname, 'data.spicygov.ai');
  assert.equal(validateWitnessProfilesUrl('http://127.0.0.1:8787/current.json').hostname, '127.0.0.1');
  assert.throws(() => validateWitnessProfilesUrl('http://data.spicygov.ai/current.json'), /Disallowed.*protocol/);
  assert.throws(() => validateWitnessProfilesUrl('https://evil.example/current.json'), /Disallowed.*host/);
  assert.throws(() => validateWitnessProfilesUrl('file:///etc/passwd'), /Disallowed.*protocol/);
  assert.throws(
    () => validateWitnessProfilesUrl('https://user:pass@data.spicygov.ai/current.json'),
    /credentials/,
  );
  // P1-3: reject raw & percent-encoded traversal, backslashes, queries, and fragments.
  assert.throws(
    () => validateWitnessProfilesUrl('https://data.spicygov.ai/congressional-tech/witness-profiles/../secret/current.json'),
    /traversal/,
  );
  assert.throws(
    () => validateWitnessProfilesUrl('https://data.spicygov.ai/congressional-tech/%2e%2e/secret/current.json'),
    /traversal/,
  );
  assert.throws(
    () => validateWitnessProfilesUrl('https://data.spicygov.ai/congressional-tech\\secret/current.json'),
    /backslash/,
  );
  assert.throws(
    () => validateWitnessProfilesUrl('https://data.spicygov.ai/congressional-tech/%5csecret/current.json'),
    /backslash/,
  );
  assert.throws(
    () => validateWitnessProfilesUrl('https://data.spicygov.ai/congressional-tech/current.json?x=1'),
    /query or fragment/,
  );
  assert.throws(
    () => validateWitnessProfilesUrl('https://data.spicygov.ai/congressional-tech/current.json#frag'),
    /query or fragment/,
  );
});

test('lookupWitnessProfile verifies SHA-256, requires row audience==="public", ignores internal files, and sorts results', async () => {
  clearWitnessProfilesCache();
  const {fetchImpl, fetchedUrls} = buildMockRelease({includeInternalFile: true});

  const result = await lookupWitnessProfile(['00BE09EB149A8F02', '00be09eb149a8f02'], {
    fetchImpl,
    decodeParquet: mockDecodeParquet,
  });

  assert.equal(result.available, true);
  assert.equal(result.releaseId, 'test-rel');
  assert.equal(result.publishedAt, '2026-12-08T22:52:15Z');
  assert.deepEqual(result.witnessKeys, ['00be09eb149a8f02']);

  // Strictly reads public tables only; never touches internal_dedupe_signals.parquet.
  assert.equal(fetchedUrls.some((u) => u.includes('internal_dedupe_signals')), false);
  assert.equal(fetchedUrls.length, 3);

  // Filters strictly to requested witness_key AND explicit row.audience === 'public' (null/omitted/internal dropped).
  assert.deepEqual(
    result.grants.map((g) => g.claim_id),
    ['wgd_fed_1', 'wgd_foreign_1'],
  );
  assert.equal(result.grants[0]?.byte_start, 4210);

  // Career claims sorted with employment before fiduciary; missing-audience row dropped.
  assert.deepEqual(
    result.careerClaims.map((c) => c.claim_id),
    ['wcc_emp_1', 'wcc_fid_1'],
  );

  // Non-matching witness key yields empty arrays with available=true.
  const empty = await lookupWitnessProfile(['9999999999999999'], {
    fetchImpl,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(empty.available, true);
  assert.deepEqual(empty.grants, []);
  assert.deepEqual(empty.careerClaims, []);
});

test('lookupWitnessProfile degrades fail-closed on HTTP/network/PII/bytes/prefix/traversal/SHA/crypto failures', async () => {
  clearWitnessProfilesCache();

  // 1. Non-200 HTTP response
  const http500 = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: (async () => new Response('down', {status: 503})) as typeof fetch,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(http500.available, false);

  // 2. Network throw
  const offline = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: (async () => {
      throw new TypeError('Failed to fetch');
    }) as typeof fetch,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(offline.available, false);

  // 3. Non-public audience rejected
  const nonPublic = buildMockRelease({pointerOverrides: {audience: 'internal'}});
  assert.equal(
    (await lookupWitnessProfile(['00be09eb149a8f02'], {fetchImpl: nonPublic.fetchImpl, decodeParquet: mockDecodeParquet}))
      .available,
    false,
  );

  // 4. Failed pii_audit OR omitted/null pii_leaks_total rejected (P2-2)
  for (const pii_audit of [
    {passed: false, pii_leaks_total: 2},
    {passed: true},
    {passed: true, pii_leaks_total: null},
    {passed: true, pii_leaks_total: 1},
  ]) {
    const badPii = buildMockRelease({pointerOverrides: {pii_audit}});
    const res = await lookupWitnessProfile(['00be09eb149a8f02'], {
      fetchImpl: badPii.fetchImpl,
      decodeParquet: mockDecodeParquet,
    });
    assert.equal(res.available, false, `Expected pii_audit=${JSON.stringify(pii_audit)} to be rejected`);
  }

  // 5. bytes === 0 rejected unconditionally (P2-1)
  const zeroBytes = buildMockRelease();
  (zeroBytes.pointer.files['witness_grant_disclosures.parquet'] as {bytes: number}).bytes = 0;
  assert.equal(
    (await lookupWitnessProfile(['00be09eb149a8f02'], {fetchImpl: zeroBytes.fetchImpl, decodeParquet: mockDecodeParquet}))
      .available,
    false,
  );

  // 6. Cross-origin, prefix-escaping, traversal, or query base_url rejected (P1-3)
  for (const badBase of [
    'https://evil.example/releases/test-rel/',
    'https://data.spicygov.ai/other-dataset/releases/test-rel/',
    'https://data.spicygov.ai/congressional-tech/witness-profiles/../other/',
    'https://data.spicygov.ai/congressional-tech/witness-profiles/%2e%2e/other/',
    'https://data.spicygov.ai/congressional-tech/witness-profiles/releases/test-rel/?x=1',
  ]) {
    const badRel = buildMockRelease({pointerOverrides: {base_url: badBase}});
    const res = await lookupWitnessProfile(['00be09eb149a8f02'], {
      fetchImpl: badRel.fetchImpl,
      decodeParquet: mockDecodeParquet,
    });
    assert.equal(res.available, false, `Expected base_url=${badBase} to be rejected`);
  }

  // 7. SHA-256 mismatch rejected
  const badHash = buildMockRelease();
  const tamperedFetch = (async (input: string | URL | Request): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith('witness_grant_disclosures.parquet')) {
      return new Response(new Uint8Array(Buffer.from('TAMPERED-grant-data')), {status: 200});
    }
    return badHash.fetchImpl(input);
  }) as typeof fetch;
  assert.equal(
    (await lookupWitnessProfile(['00be09eb149a8f02'], {fetchImpl: tamperedFetch, decodeParquet: mockDecodeParquet}))
      .available,
    false,
  );

  // 8. Missing globalThis.crypto.subtle fails closed instead of skipping SHA-256 verification (P1-3)
  const validRel = buildMockRelease();
  const cryptoDesc = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
  Object.defineProperty(globalThis, 'crypto', {value: {}, configurable: true, writable: true});
  try {
    const noSubtle = await lookupWitnessProfile(['00be09eb149a8f02'], {
      fetchImpl: validRel.fetchImpl,
      decodeParquet: mockDecodeParquet,
    });
    assert.equal(noSubtle.available, false);
  } finally {
    if (cryptoDesc) {
      Object.defineProperty(globalThis, 'crypto', cryptoDesc);
    }
  }

  // 9. Disallowed pointer host rejected without calling fetch
  let called = false;
  const resBadHost = await lookupWitnessProfile(['00be09eb149a8f02'], {
    pointerUrl: 'https://untrusted.example/current.json',
    fetchImpl: (async () => {
      called = true;
      return new Response('{}');
    }) as typeof fetch,
  });
  assert.equal(resBadHost.available, false);
  assert.equal(called, false);
});

test('P1-4: aborting one caller signal never aborts or poisons the shared cached fetch', async () => {
  clearWitnessProfilesCache();
  const {pointer} = buildMockRelease({
    grantsBytes: REAL_GRANTS_PARQUET,
    careerBytes: REAL_CAREER_PARQUET,
  });
  const baseUrl = pointer.base_url;

  let releasePointerFetch!: () => void;
  const pointerGate = new Promise<void>((resolve) => {
    releasePointerFetch = resolve;
  });

  let pointerFetchCount = 0;
  let internalSignalAborted = false;
  const origFetch = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url === DEFAULT_WITNESS_PROFILES_URL) {
      pointerFetchCount += 1;
      await pointerGate;
      internalSignalAborted = Boolean(init?.signal?.aborted);
      return new Response(JSON.stringify(pointer), {
        status: 200,
        headers: {'content-type': 'application/json'},
      });
    }
    if (url === `${baseUrl}witness_grant_disclosures.parquet`) {
      return new Response(new Uint8Array(REAL_GRANTS_PARQUET), {status: 200});
    }
    if (url === `${baseUrl}witness_career_claims.parquet`) {
      return new Response(new Uint8Array(REAL_CAREER_PARQUET), {status: 200});
    }
    return new Response('not found', {status: 404});
  }) as typeof fetch;

  try {
    const c1 = new AbortController();
    const first = lookupWitnessProfile(['00be09eb149a8f02'], {signal: c1.signal});
    // Simulate React 19 StrictMode unmount immediately aborting caller 1.
    c1.abort();
    const res1 = await first;
    assert.equal(res1.available, false);

    // Caller 2 mounts and joins the SAME shared cached fetch without hitting failedUntil!
    const second = lookupWitnessProfile(['00be09eb149a8f02']);
    releasePointerFetch();
    const res2 = await second;

    assert.equal(pointerFetchCount, 1);
    assert.equal(internalSignalAborted, false);
    assert.equal(res2.available, true);
    assert.equal(res2.grants.length, 1);
    assert.equal(res2.grants[0]?.funding_source, 'NSF');
    assert.equal(res2.careerClaims.length, 1);
    assert.equal(res2.careerClaims[0]?.claim_type, 'orcid');
  } finally {
    globalThis.fetch = origFetch;
    clearWitnessProfilesCache();
  }
});

test('witness-profiles formatters render USD amounts, year spans, and labels clearly', () => {
  assert.equal(disclosureTypeLabel('federal_grant_contract'), 'Federal Grant/Contract');
  assert.equal(disclosureTypeLabel('foreign_gov_payment'), 'Foreign Gov Payment');
  assert.equal(claimTypeLabel('represented_entity'), 'Represented Entity');
  assert.equal(claimTypeLabel('bar_admission'), 'Bar Admission');
  assert.equal(claimTypeLabel('military_rank'), 'Military Rank');
  assert.equal(claimTypeLabel('orcid'), 'ORCID');

  assert.equal(formatDisclosureAmount({amount_usd: 11242139, amount_raw: '$11,242,139'}), '$11,242,139');
  assert.equal(
    formatDisclosureAmount({amount_usd: 837000, amount_raw: '$837,000/year'}),
    '$837,000 ($837,000/year)',
  );
  assert.equal(formatDisclosureAmount({amount_usd: null, amount_raw: '5,500,000.00'}), '5,500,000.00');
  assert.equal(formatDisclosureAmount({amount_usd: null, amount_raw: null}), null);

  assert.equal(formatClaimYearSpan({start_year: 2020, end_year: 2025, as_of_date: null}), '2020–2025');
  assert.equal(formatClaimYearSpan({start_year: 2023, end_year: null, as_of_date: '2025-01-22'}), '2023–present');
  assert.equal(formatClaimYearSpan({start_year: null, end_year: 2012, as_of_date: null}), 'through 2012');
  assert.equal(formatClaimYearSpan({start_year: null, end_year: null, as_of_date: '2025-01-22'}), 'as of 2025-01-22');

  const summary = summarizeGrants([
    {
      claim_id: '1',
      witness_key: '00be09eb149a8f02',
      body_sha: 'a'.repeat(64),
      disclosure_type: 'federal_grant_contract',
      funding_source: 'DOE',
      normalized_funding_source: 'Department of Energy',
      recipient_entity: null,
      foreign_entity: null,
      grant_or_contract_type: 'grant',
      amount_raw: '$500,000',
      amount_usd: 500000,
      fiscal_years: null,
      signature_date_iso: null,
      evidence_quote: 'DOE $500,000',
      byte_start: 0,
      byte_end: 12,
      on_ocr_page: false,
      ocr_repaired: false,
      attachment_status: 'accepted_at_appearance',
    },
    {
      claim_id: '2',
      witness_key: '00be09eb149a8f02',
      body_sha: 'a'.repeat(64),
      disclosure_type: 'foreign_gov_payment',
      funding_source: 'ESA',
      normalized_funding_source: 'European Space Agency',
      recipient_entity: null,
      foreign_entity: 'European Space Agency',
      grant_or_contract_type: 'contract',
      amount_raw: '$1.59M',
      amount_usd: 1590000,
      fiscal_years: null,
      signature_date_iso: null,
      evidence_quote: 'ESA $1.59M',
      byte_start: 13,
      byte_end: 23,
      on_ocr_page: false,
      ocr_repaired: false,
      attachment_status: 'accepted_at_appearance',
    },
  ]);
  assert.deepEqual(summary, {totalUsd: 2090000, pricedCount: 2, federalCount: 1, foreignCount: 1});
  assert.equal(orgMatchTierLabel('federal_agency_exact'), 'Federal agency exact match');
  assert.equal(orgMatchTierLabel('authoritative_unique_loc_stripped'), 'Canonical registry match (location stripped)');
  assert.equal(orgMatchTierLabel(null), null);
});

test('lookupWitnessProfile preserves nullable J0-3 spicyentities_org_id and match tier when present and defaults to null when absent', async () => {
  clearWitnessProfilesCache();
  const grantsBytes = new TextEncoder().encode('PAR1-j03-grants');
  const careerBytes = new TextEncoder().encode('PAR1-j03-career');
  const pointer = {
    schema_version: 'witness-profiles-release@1',
    release_id: 'j03-test',
    published_at_utc: '2026-12-09T15:00:00Z',
    audience: 'public',
    base_url: 'https://data.spicygov.ai/congressional-tech/witness-profiles/releases/j03-test/',
    pii_audit: {passed: true, pii_leaks_total: 0},
    files: {
      'witness_grant_disclosures.parquet': {
        bytes: grantsBytes.byteLength,
        rows: 2,
        sha256: sha256(grantsBytes),
      },
      'witness_career_claims.parquet': {
        bytes: careerBytes.byteLength,
        rows: 2,
        sha256: sha256(careerBytes),
      },
    },
  };
  const pointerUrl = 'https://data.spicygov.ai/congressional-tech/witness-profiles/current.json';
  const fetchImpl = (async (input: string | URL | Request) => {
    const url = String(input);
    if (url === pointerUrl) return new Response(JSON.stringify(pointer), {status: 200});
    if (url.endsWith('witness_grant_disclosures.parquet')) return new Response(grantsBytes, {status: 200});
    if (url.endsWith('witness_career_claims.parquet')) return new Response(careerBytes, {status: 200});
    return new Response('not found', {status: 404});
  }) as typeof fetch;

  const decodeParquet = async (_bytes: ArrayBuffer, fileName: string) => {
    if (fileName === 'witness_grant_disclosures.parquet') {
      return [
        {
          claim_id: 'wgd_linked',
          witness_key: '00be09eb149a8f02',
          body_sha: '88'.repeat(32),
          disclosure_type: 'federal_grant_contract',
          funding_source: 'NSF',
          normalized_funding_source: 'NSF',
          recipient_entity: 'Georgetown University',
          foreign_entity: null,
          grant_or_contract_type: 'grant',
          amount_raw: '$250,000',
          amount_usd: 250000,
          fiscal_years: 'FY2024',
          signature_date_iso: '2025-01-10',
          evidence_quote: 'NSF $250,000 to Georgetown University',
          byte_start: 1,
          byte_end: 40,
          on_ocr_page: false,
          ocr_repaired: false,
          attachment_status: 'accepted_at_appearance',
          spicyentities_org_id: 'org:d96dad9ec8acc521',
          spicyentities_org_match_tier: 'authoritative_unique_exact',
          audience: 'public',
        },
        {
          claim_id: 'wgd_unlinked',
          witness_key: '00be09eb149a8f02',
          body_sha: '88'.repeat(32),
          disclosure_type: 'federal_grant_contract',
          funding_source: 'DOD',
          normalized_funding_source: 'DOD',
          recipient_entity: 'Wing',
          foreign_entity: null,
          grant_or_contract_type: 'contract',
          amount_raw: '$100,000',
          amount_usd: 100000,
          fiscal_years: 'FY2024',
          signature_date_iso: '2025-01-10',
          evidence_quote: 'DOD $100,000 to Wing',
          byte_start: 50,
          byte_end: 70,
          on_ocr_page: false,
          ocr_repaired: false,
          attachment_status: 'accepted_at_appearance',
          audience: 'public',
        },
      ];
    }
    return [
      {
        claim_id: 'wcc_linked',
        witness_key: '00be09eb149a8f02',
        body_sha: '88'.repeat(32),
        claim_type: 'employment',
        organization: 'Department of Energy',
        normalized_organization: 'Department of Energy',
        parent_body: null,
        normalized_parent_body: null,
        role: 'Deputy Secretary',
        degree_level: null,
        field_of_study: null,
        start_year: 2021,
        end_year: 2024,
        date_scope: 'role_exact',
        as_of_date: '2025-01-10',
        evidence_quote: 'Deputy Secretary at Department of Energy',
        byte_start: 1,
        byte_end: 41,
        on_ocr_page: false,
        ocr_repaired: false,
        attachment_status: 'accepted_at_appearance',
        spicyentities_org_id: 'org:0f82a504e59893b4',
        spicyentities_org_match_tier: 'federal_agency_exact',
        audience: 'public',
      },
    ];
  };

  const profile = await lookupWitnessProfile(['00be09eb149a8f02'], {
    pointerUrl,
    fetchImpl,
    decodeParquet,
  });
  assert.equal(profile.available, true);
  assert.equal(profile.grants[0].spicyentities_org_id, 'org:d96dad9ec8acc521');
  assert.equal(profile.grants[0].spicyentities_org_match_tier, 'authoritative_unique_exact');
  assert.equal(profile.grants[1].spicyentities_org_id, null);
  assert.equal(profile.grants[1].spicyentities_org_match_tier, null);
  assert.equal(profile.careerClaims[0].spicyentities_org_id, 'org:0f82a504e59893b4');
  assert.equal(profile.careerClaims[0].spicyentities_org_match_tier, 'federal_agency_exact');
});

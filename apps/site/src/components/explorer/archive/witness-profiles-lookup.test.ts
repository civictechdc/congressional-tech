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
  summarizeGrants,
  validateWitnessProfilesUrl,
} from './witness-profiles-lookup.ts';

function sha256(buf: Buffer): string {
  return createHash('sha256').update(buf).digest('hex');
}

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

test('validateWitnessProfilesUrl enforces HTTPS and strict host allowlist', () => {
  assert.equal(validateWitnessProfilesUrl(DEFAULT_WITNESS_PROFILES_URL).hostname, 'data.spicygov.ai');
  assert.equal(validateWitnessProfilesUrl('http://127.0.0.1:8787/current.json').hostname, '127.0.0.1');
  assert.throws(() => validateWitnessProfilesUrl('http://data.spicygov.ai/current.json'), /Disallowed.*protocol/);
  assert.throws(() => validateWitnessProfilesUrl('https://evil.example/current.json'), /Disallowed.*host/);
  assert.throws(() => validateWitnessProfilesUrl('file:///etc/passwd'), /Disallowed.*protocol/);
  assert.throws(
    () => validateWitnessProfilesUrl('https://user:pass@data.spicygov.ai/current.json'),
    /credentials/,
  );
});

test('lookupWitnessProfile verifies SHA-256, filters by witness_key, ignores internal files, and sorts results', async () => {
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

  // Filters strictly to requested witness_key AND public row audience.
  assert.equal(result.grants.length, 2);
  assert.equal(result.grants[0]?.claim_id, 'wgd_fed_1');
  assert.equal(result.grants[0]?.byte_start, 4210);
  assert.equal(result.grants[1]?.claim_id, 'wgd_foreign_1');

  // Career claims sorted with employment before fiduciary.
  assert.equal(result.careerClaims.length, 2);
  assert.equal(result.careerClaims[0]?.claim_type, 'employment');
  assert.equal(result.careerClaims[1]?.claim_type, 'fiduciary');

  // Non-matching witness key yields empty arrays with available=true.
  const empty = await lookupWitnessProfile(['9999999999999999'], {
    fetchImpl,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(empty.available, true);
  assert.deepEqual(empty.grants, []);
  assert.deepEqual(empty.careerClaims, []);
});

test('lookupWitnessProfile degrades gracefully on HTTP errors, network failures, bad audience/PII, cross-origin, and SHA mismatch', async () => {
  clearWitnessProfilesCache();

  // 1. Non-200 HTTP response
  const http500 = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: (async () => new Response('down', {status: 503})) as typeof fetch,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(http500.available, false);
  assert.deepEqual(http500.grants, []);
  assert.deepEqual(http500.careerClaims, []);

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
  const resNonPublic = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: nonPublic.fetchImpl,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(resNonPublic.available, false);

  // 4. Failed pii_audit rejected
  const badPii = buildMockRelease({
    pointerOverrides: {pii_audit: {passed: false, pii_leaks_total: 2}},
  });
  const resBadPii = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: badPii.fetchImpl,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(resBadPii.available, false);

  // 5. Cross-origin base_url rejected
  const crossOrigin = buildMockRelease({
    pointerOverrides: {base_url: 'https://evil.example/releases/test-rel/'},
  });
  const resCrossOrigin = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: crossOrigin.fetchImpl,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(resCrossOrigin.available, false);

  // 6. SHA-256 mismatch rejected
  const badHash = buildMockRelease();
  const tamperedFetch = (async (input: string | URL | Request): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith('witness_grant_disclosures.parquet')) {
      return new Response(new Uint8Array(Buffer.from('TAMPERED-grant-data')), {status: 200});
    }
    return badHash.fetchImpl(input);
  }) as typeof fetch;
  const resBadHash = await lookupWitnessProfile(['00be09eb149a8f02'], {
    fetchImpl: tamperedFetch,
    decodeParquet: mockDecodeParquet,
  });
  assert.equal(resBadHash.available, false);

  // 7. Disallowed pointer host rejected without calling fetch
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

test('witness-profiles formatters render USD amounts, year spans, and labels clearly', () => {
  assert.equal(disclosureTypeLabel('federal_grant_contract'), 'Federal Grant/Contract');
  assert.equal(disclosureTypeLabel('foreign_gov_payment'), 'Foreign Gov Payment');
  assert.equal(claimTypeLabel('represented_entity'), 'Represented Entity');
  assert.equal(claimTypeLabel('bar_admission'), 'Bar Admission');
  assert.equal(claimTypeLabel('military_rank'), 'Military Rank');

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
});

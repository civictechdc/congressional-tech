/**
 * Cached browser loader for the published public Congressional Tech witness-profiles
 * dataset (`https://data.spicygov.ai/congressional-tech/witness-profiles/current.json`).
 *
 * Strictly enforces `audience === "public"`, `pii_audit.passed === true`, host/origin
 * validation, and SHA-256 verification on the two public Parquet tables
 * (`witness_grant_disclosures.parquet` and `witness_career_claims.parquet`).
 * Never reads `internal_dedupe_signals.parquet` and degrades gracefully to empty
 * results whenever the upstream endpoint is unreachable, slow, or invalid.
 */

export const DEFAULT_WITNESS_PROFILES_URL =
  'https://data.spicygov.ai/congressional-tech/witness-profiles/current.json';

export const ALLOWED_WITNESS_PROFILES_HOSTS: ReadonlySet<string> = new Set([
  'data.spicygov.ai',
  'localhost',
  '127.0.0.1',
  '[::1]',
]);

const LOOPBACK_HOSTS: ReadonlySet<string> = new Set(['localhost', '127.0.0.1', '[::1]']);

const PUBLIC_TABLE_FILES = {
  grants: 'witness_grant_disclosures.parquet',
  career: 'witness_career_claims.parquet',
} as const;

const MAX_PARQUET_BYTES = 64 * 1024 * 1024;
const DEFAULT_TIMEOUT_MS = 8_000;
const FAILURE_COOLDOWN_MS = 60_000;
const SHA256_RE = /^[a-f0-9]{64}$/;

export interface WitnessProfilesFileMeta {
  readonly bytes: number;
  readonly rows: number;
  readonly sha256: string;
}

export interface WitnessProfilesPointer {
  readonly schema_version: string;
  readonly dataset?: string;
  readonly release_id?: string;
  readonly published_at_utc?: string;
  readonly audience: string;
  readonly base_url?: string;
  readonly pointer_url?: string;
  readonly pii_audit?: {
    readonly passed?: boolean;
    readonly pii_leaks_total?: number;
  };
  readonly files: Readonly<Record<string, WitnessProfilesFileMeta | undefined>>;
}

export interface WitnessGrantDisclosure {
  readonly claim_id: string;
  readonly witness_key: string;
  readonly body_sha: string;
  readonly disclosure_type: 'federal_grant_contract' | 'foreign_gov_payment' | string;
  readonly funding_source: string | null;
  readonly normalized_funding_source: string | null;
  readonly recipient_entity: string | null;
  readonly foreign_entity: string | null;
  readonly grant_or_contract_type: string | null;
  readonly amount_raw: string | null;
  readonly amount_usd: number | null;
  readonly fiscal_years: string | null;
  readonly signature_date_iso: string | null;
  readonly evidence_quote: string;
  readonly byte_start: number | null;
  readonly byte_end: number | null;
  readonly on_ocr_page: boolean;
  readonly ocr_repaired: boolean;
  readonly attachment_status: string;
}

export interface WitnessCareerClaim {
  readonly claim_id: string;
  readonly witness_key: string;
  readonly body_sha: string;
  readonly claim_type:
    | 'employment'
    | 'fiduciary'
    | 'represented_entity'
    | 'education'
    | 'military_rank'
    | 'bar_admission'
    | string;
  readonly organization: string | null;
  readonly normalized_organization: string | null;
  readonly parent_body: string | null;
  readonly normalized_parent_body: string | null;
  readonly role: string | null;
  readonly degree_level: string | null;
  readonly field_of_study: string | null;
  readonly start_year: number | null;
  readonly end_year: number | null;
  readonly date_scope: string | null;
  readonly as_of_date: string | null;
  readonly evidence_quote: string;
  readonly byte_start: number | null;
  readonly byte_end: number | null;
  readonly on_ocr_page: boolean;
  readonly ocr_repaired: boolean;
  readonly attachment_status: string;
}

export interface WitnessProfileData {
  readonly available: boolean;
  readonly releaseId: string | null;
  readonly publishedAt: string | null;
  readonly witnessKeys: readonly string[];
  readonly grants: readonly WitnessGrantDisclosure[];
  readonly careerClaims: readonly WitnessCareerClaim[];
}

export interface LookupWitnessProfileOptions {
  readonly pointerUrl?: string;
  readonly fetchImpl?: typeof fetch;
  readonly allowedHosts?: ReadonlySet<string>;
  readonly timeoutMs?: number;
  readonly signal?: AbortSignal;
  readonly decodeParquet?: (
    bytes: ArrayBuffer,
    fileName: string,
  ) => Promise<Record<string, unknown>[]>;
}

interface IndexedWitnessProfiles {
  readonly releaseId: string | null;
  readonly publishedAt: string | null;
  readonly grantsByWitness: ReadonlyMap<string, readonly WitnessGrantDisclosure[]>;
  readonly careerByWitness: ReadonlyMap<string, readonly WitnessCareerClaim[]>;
}

interface CacheEntry {
  promise: Promise<IndexedWitnessProfiles | null> | null;
  failedUntil: number;
}

const profilesCache = new Map<string, CacheEntry>();

export function configuredWitnessProfilesUrl(): string {
  const envUrl = (import.meta.env as Record<string, unknown> | undefined)
    ?.PUBLIC_WITNESS_PROFILES_URL;
  const globalUrl = (globalThis as Record<string, unknown>).__WITNESS_PROFILES_URL__;
  const candidate =
    typeof envUrl === 'string' && envUrl.trim()
      ? envUrl.trim()
      : typeof globalUrl === 'string' && globalUrl.trim()
        ? globalUrl.trim()
        : '';
  return candidate || DEFAULT_WITNESS_PROFILES_URL;
}

export function normalizeWitnessKeys(keys: readonly (string | null | undefined)[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const raw of keys) {
    const clean = String(raw ?? '').trim().toLowerCase();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push(clean);
  }
  return out;
}

export function validateWitnessProfilesUrl(
  rawUrl: string,
  allowedHosts: ReadonlySet<string> = ALLOWED_WITNESS_PROFILES_HOSTS,
): URL {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error(`Invalid witness-profiles URL: ${rawUrl}`);
  }
  if (parsed.username || parsed.password) {
    throw new Error('Witness-profiles URL must not contain embedded credentials');
  }
  const host = parsed.hostname.toLowerCase();
  const isLoopback = LOOPBACK_HOSTS.has(host);
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isLoopback)) {
    throw new Error(`Disallowed witness-profiles protocol: ${parsed.protocol}`);
  }
  if (!allowedHosts.has(host)) {
    throw new Error(`Disallowed witness-profiles host: ${host}`);
  }
  return parsed;
}

function resolvePublicTableUrl(
  pointerUrl: URL,
  pointer: WitnessProfilesPointer,
  fileName: typeof PUBLIC_TABLE_FILES.grants | typeof PUBLIC_TABLE_FILES.career,
  allowedHosts: ReadonlySet<string>,
): URL {
  const rawBase =
    typeof pointer.base_url === 'string' && pointer.base_url.trim()
      ? pointer.base_url.trim().replace(/\/?$/, '/')
      : new URL('./', pointerUrl).toString();
  const baseUrl = validateWitnessProfilesUrl(rawBase, allowedHosts);
  if (baseUrl.origin !== pointerUrl.origin) {
    throw new Error(`Cross-origin witness-profiles base_url rejected: ${baseUrl.origin}`);
  }
  const tableUrl = validateWitnessProfilesUrl(new URL(fileName, baseUrl).toString(), allowedHosts);
  if (tableUrl.origin !== pointerUrl.origin) {
    throw new Error(`Cross-origin witness-profiles table URL rejected: ${tableUrl.origin}`);
  }
  return tableUrl;
}

function validatePointer(raw: unknown): WitnessProfilesPointer {
  if (!raw || typeof raw !== 'object') {
    throw new Error('Witness-profiles pointer must be a JSON object');
  }
  const pointer = raw as WitnessProfilesPointer;
  if (pointer.schema_version !== 'witness-profiles-release@1') {
    throw new Error(`Unsupported witness-profiles schema_version: ${String(pointer.schema_version)}`);
  }
  if (pointer.audience !== 'public') {
    throw new Error(`Refusing non-public witness-profiles audience: ${String(pointer.audience)}`);
  }
  if (pointer.pii_audit?.passed !== true) {
    throw new Error('Refusing witness-profiles release without passed pii_audit');
  }
  if (
    pointer.pii_audit?.pii_leaks_total != null &&
    pointer.pii_audit.pii_leaks_total !== 0
  ) {
    throw new Error(`Refusing witness-profiles release with pii_leaks_total=${pointer.pii_audit.pii_leaks_total}`);
  }
  if (!pointer.files || typeof pointer.files !== 'object') {
    throw new Error('Witness-profiles pointer missing files manifest');
  }
  for (const fileName of [PUBLIC_TABLE_FILES.grants, PUBLIC_TABLE_FILES.career]) {
    const meta = pointer.files[fileName];
    if (!meta || typeof meta !== 'object') {
      throw new Error(`Witness-profiles pointer missing ${fileName}`);
    }
    if (typeof meta.sha256 !== 'string' || !SHA256_RE.test(meta.sha256)) {
      throw new Error(`Invalid sha256 for ${fileName}`);
    }
    if (
      typeof meta.bytes !== 'number' ||
      !Number.isInteger(meta.bytes) ||
      meta.bytes < 0 ||
      meta.bytes > MAX_PARQUET_BYTES
    ) {
      throw new Error(`Invalid byte length for ${fileName}`);
    }
  }
  return pointer;
}

async function sha256Hex(buffer: ArrayBuffer): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return null;
  const digest = await subtle.digest('SHA-256', buffer);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

async function fetchWithTimeout(
  url: string,
  fetchImpl: typeof fetch,
  timeoutMs: number,
  externalSignal?: AbortSignal,
): Promise<Response> {
  const controller = new AbortController();
  const onExternalAbort = () => controller.abort(externalSignal?.reason);
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort(externalSignal.reason);
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }
  const timer = setTimeout(() => controller.abort(new Error('Witness-profiles request timed out')), timeoutMs);
  try {
    return await fetchImpl(url, { signal: controller.signal });
  } finally {
    clearTimeout(timer);
    externalSignal?.removeEventListener('abort', onExternalAbort);
  }
}

async function defaultDecodeParquet(bytes: ArrayBuffer): Promise<Record<string, unknown>[]> {
  const [{ parquetReadObjects }, { compressors }] = await Promise.all([
    import('hyparquet'),
    import('hyparquet-compressors'),
  ]);
  const file = {
    byteLength: bytes.byteLength,
    slice(start: number, end?: number): ArrayBuffer {
      return bytes.slice(start, end);
    },
  };
  return (await parquetReadObjects({
    file: file as never,
    compressors,
  })) as Record<string, unknown>[];
}

function cleanString(value: unknown): string | null {
  if (value == null) return null;
  const text = String(value).trim();
  return text ? text : null;
}

function toFiniteNumber(value: unknown): number | null {
  if (value == null) return null;
  if (typeof value === 'bigint') {
    const num = Number(value);
    return Number.isFinite(num) ? num : null;
  }
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value === 'string' && value.trim()) {
    const num = Number(value.trim());
    return Number.isFinite(num) ? num : null;
  }
  return null;
}

function toInteger(value: unknown): number | null {
  const num = toFiniteNumber(value);
  return num != null && Number.isInteger(num) ? num : null;
}

function normalizeGrantRow(row: Record<string, unknown>): WitnessGrantDisclosure | null {
  if (row.audience != null && String(row.audience) !== 'public') return null;
  const witness_key = cleanString(row.witness_key)?.toLowerCase();
  const claim_id = cleanString(row.claim_id);
  const evidence_quote = cleanString(row.evidence_quote);
  if (!witness_key || !claim_id || !evidence_quote) return null;
  return {
    claim_id,
    witness_key,
    body_sha: cleanString(row.body_sha)?.toLowerCase() ?? '',
    disclosure_type: cleanString(row.disclosure_type) ?? 'federal_grant_contract',
    funding_source: cleanString(row.funding_source),
    normalized_funding_source: cleanString(row.normalized_funding_source),
    recipient_entity: cleanString(row.recipient_entity),
    foreign_entity: cleanString(row.foreign_entity),
    grant_or_contract_type: cleanString(row.grant_or_contract_type),
    amount_raw: cleanString(row.amount_raw),
    amount_usd: toFiniteNumber(row.amount_usd),
    fiscal_years: cleanString(row.fiscal_years),
    signature_date_iso: cleanString(row.signature_date_iso),
    evidence_quote,
    byte_start: toInteger(row.byte_start),
    byte_end: toInteger(row.byte_end),
    on_ocr_page: Boolean(row.on_ocr_page),
    ocr_repaired: Boolean(row.ocr_repaired),
    attachment_status: cleanString(row.attachment_status) ?? 'accepted_at_appearance',
  };
}

function normalizeCareerRow(row: Record<string, unknown>): WitnessCareerClaim | null {
  if (row.audience != null && String(row.audience) !== 'public') return null;
  const witness_key = cleanString(row.witness_key)?.toLowerCase();
  const claim_id = cleanString(row.claim_id);
  const evidence_quote = cleanString(row.evidence_quote);
  if (!witness_key || !claim_id || !evidence_quote) return null;
  return {
    claim_id,
    witness_key,
    body_sha: cleanString(row.body_sha)?.toLowerCase() ?? '',
    claim_type: cleanString(row.claim_type) ?? 'employment',
    organization: cleanString(row.organization),
    normalized_organization: cleanString(row.normalized_organization),
    parent_body: cleanString(row.parent_body),
    normalized_parent_body: cleanString(row.normalized_parent_body),
    role: cleanString(row.role),
    degree_level: cleanString(row.degree_level),
    field_of_study: cleanString(row.field_of_study),
    start_year: toInteger(row.start_year),
    end_year: toInteger(row.end_year),
    date_scope: cleanString(row.date_scope),
    as_of_date: cleanString(row.as_of_date),
    evidence_quote,
    byte_start: toInteger(row.byte_start),
    byte_end: toInteger(row.byte_end),
    on_ocr_page: Boolean(row.on_ocr_page),
    ocr_repaired: Boolean(row.ocr_repaired),
    attachment_status: cleanString(row.attachment_status) ?? 'accepted_at_appearance',
  };
}

async function fetchVerifiedParquet(
  url: URL,
  meta: WitnessProfilesFileMeta,
  fetchImpl: typeof fetch,
  timeoutMs: number,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const resp = await fetchWithTimeout(url.toString(), fetchImpl, timeoutMs, signal);
  if (!resp.ok) {
    throw new Error(`Witness-profiles table HTTP ${resp.status}: ${url.pathname}`);
  }
  if (resp.url) {
    const finalUrl = new URL(resp.url);
    if (finalUrl.origin !== url.origin) {
      throw new Error(`Witness-profiles table redirected across origin: ${finalUrl.origin}`);
    }
  }
  const bytes = await resp.arrayBuffer();
  if (bytes.byteLength > MAX_PARQUET_BYTES) {
    throw new Error(`Witness-profiles table exceeds max size: ${bytes.byteLength}`);
  }
  if (meta.bytes > 0 && bytes.byteLength !== meta.bytes) {
    throw new Error(
      `Witness-profiles table size mismatch for ${url.pathname}: expected ${meta.bytes}, got ${bytes.byteLength}`,
    );
  }
  const actualHash = await sha256Hex(bytes);
  if (actualHash && actualHash !== meta.sha256) {
    throw new Error(`Witness-profiles SHA-256 mismatch for ${url.pathname}`);
  }
  return bytes;
}

async function loadProfilesIndex(
  rawPointerUrl: string,
  options: LookupWitnessProfileOptions,
): Promise<IndexedWitnessProfiles | null> {
  const allowedHosts = options.allowedHosts ?? ALLOWED_WITNESS_PROFILES_HOSTS;
  const fetchImpl = options.fetchImpl ?? fetch;
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const decodeParquet = options.decodeParquet ?? defaultDecodeParquet;

  const useCache = !options.fetchImpl && !options.decodeParquet;
  const cacheKey = rawPointerUrl;
  if (useCache) {
    const existing = profilesCache.get(cacheKey);
    if (existing?.promise) return existing.promise;
    if (existing && existing.failedUntil > Date.now()) return null;
  }

  const loader = (async (): Promise<IndexedWitnessProfiles | null> => {
    try {
      const pointerUrl = validateWitnessProfilesUrl(rawPointerUrl, allowedHosts);
      const pointerResp = await fetchWithTimeout(
        pointerUrl.toString(),
        fetchImpl,
        timeoutMs,
        options.signal,
      );
      if (!pointerResp.ok) {
        throw new Error(`Witness-profiles pointer HTTP ${pointerResp.status}`);
      }
      if (pointerResp.url) {
        const finalUrl = new URL(pointerResp.url);
        if (finalUrl.origin !== pointerUrl.origin) {
          throw new Error(`Witness-profiles pointer redirected across origin: ${finalUrl.origin}`);
        }
      }
      const pointer = validatePointer(await pointerResp.json());
      const grantsMeta = pointer.files[PUBLIC_TABLE_FILES.grants]!;
      const careerMeta = pointer.files[PUBLIC_TABLE_FILES.career]!;
      const grantsUrl = resolvePublicTableUrl(pointerUrl, pointer, PUBLIC_TABLE_FILES.grants, allowedHosts);
      const careerUrl = resolvePublicTableUrl(pointerUrl, pointer, PUBLIC_TABLE_FILES.career, allowedHosts);

      const [grantsBuf, careerBuf] = await Promise.all([
        fetchVerifiedParquet(grantsUrl, grantsMeta, fetchImpl, timeoutMs, options.signal),
        fetchVerifiedParquet(careerUrl, careerMeta, fetchImpl, timeoutMs, options.signal),
      ]);

      const [rawGrants, rawCareer] = await Promise.all([
        decodeParquet(grantsBuf, PUBLIC_TABLE_FILES.grants),
        decodeParquet(careerBuf, PUBLIC_TABLE_FILES.career),
      ]);

      const grantsByWitness = new Map<string, WitnessGrantDisclosure[]>();
      for (const row of rawGrants) {
        const item = normalizeGrantRow(row);
        if (!item) continue;
        let bucket = grantsByWitness.get(item.witness_key);
        if (!bucket) {
          bucket = [];
          grantsByWitness.set(item.witness_key, bucket);
        }
        bucket.push(item);
      }
      for (const [k, items] of grantsByWitness) {
        grantsByWitness.set(k, sortGrantDisclosures(items));
      }

      const careerByWitness = new Map<string, WitnessCareerClaim[]>();
      for (const row of rawCareer) {
        const item = normalizeCareerRow(row);
        if (!item) continue;
        let bucket = careerByWitness.get(item.witness_key);
        if (!bucket) {
          bucket = [];
          careerByWitness.set(item.witness_key, bucket);
        }
        bucket.push(item);
      }
      for (const [k, items] of careerByWitness) {
        careerByWitness.set(k, sortCareerClaims(items));
      }

      return {
        releaseId: cleanString(pointer.release_id),
        publishedAt: cleanString(pointer.published_at_utc),
        grantsByWitness,
        careerByWitness,
      };
    } catch {
      if (useCache) {
        profilesCache.set(cacheKey, {
          promise: null,
          failedUntil: Date.now() + FAILURE_COOLDOWN_MS,
        });
      }
      return null;
    }
  })();

  if (useCache) {
    profilesCache.set(cacheKey, { promise: loader, failedUntil: 0 });
  }
  return loader;
}

export function sortGrantDisclosures(
  grants: readonly WitnessGrantDisclosure[],
): WitnessGrantDisclosure[] {
  return [...grants].sort((a, b) => {
    const aAmt = a.amount_usd ?? -1;
    const bAmt = b.amount_usd ?? -1;
    if (bAmt !== aAmt) return bAmt - aAmt;
    const aForeign = a.disclosure_type === 'foreign_gov_payment' ? 0 : 1;
    const bForeign = b.disclosure_type === 'foreign_gov_payment' ? 0 : 1;
    if (aForeign !== bForeign) return aForeign - bForeign;
    const aFunder = (a.normalized_funding_source ?? a.funding_source ?? a.foreign_entity ?? '').toLowerCase();
    const bFunder = (b.normalized_funding_source ?? b.funding_source ?? b.foreign_entity ?? '').toLowerCase();
    return aFunder.localeCompare(bFunder) || a.claim_id.localeCompare(b.claim_id);
  });
}

const CLAIM_TYPE_ORDER: Readonly<Record<string, number>> = {
  employment: 0,
  fiduciary: 1,
  represented_entity: 2,
  military_rank: 3,
  bar_admission: 4,
  education: 5,
};

export function sortCareerClaims(claims: readonly WitnessCareerClaim[]): WitnessCareerClaim[] {
  return [...claims].sort((a, b) => {
    const aRank = CLAIM_TYPE_ORDER[a.claim_type] ?? 99;
    const bRank = CLAIM_TYPE_ORDER[b.claim_type] ?? 99;
    if (aRank !== bRank) return aRank - bRank;
    const aYear = a.end_year ?? a.start_year ?? -1;
    const bYear = b.end_year ?? b.start_year ?? -1;
    if (bYear !== aYear) return bYear - aYear;
    const aOrg = (a.normalized_organization ?? a.organization ?? '').toLowerCase();
    const bOrg = (b.normalized_organization ?? b.organization ?? '').toLowerCase();
    return aOrg.localeCompare(bOrg) || a.claim_id.localeCompare(b.claim_id);
  });
}

export function disclosureTypeLabel(type: string): string {
  if (type === 'federal_grant_contract') return 'Federal Grant/Contract';
  if (type === 'foreign_gov_payment') return 'Foreign Gov Payment';
  return type
    .split('_')
    .filter(Boolean)
    .map((part) => part[0].toUpperCase() + part.slice(1))
    .join(' ');
}

export function grantOrContractTypeLabel(type: string | null): string | null {
  if (!type) return null;
  const labels: Readonly<Record<string, string>> = {
    grant: 'Grant',
    contract: 'Contract',
    subgrant: 'Subgrant',
    subcontract: 'Subcontract',
    cooperative_agreement: 'Cooperative Agreement',
    payment: 'Payment',
    other: 'Other',
  };
  return labels[type] ?? type.replace(/_/g, ' ');
}

export function claimTypeLabel(type: string): string {
  const labels: Readonly<Record<string, string>> = {
    employment: 'Employment',
    fiduciary: 'Fiduciary',
    represented_entity: 'Represented Entity',
    education: 'Education',
    military_rank: 'Military Rank',
    bar_admission: 'Bar Admission',
  };
  return (
    labels[type] ??
    type
      .split('_')
      .filter(Boolean)
      .map((part) => part[0].toUpperCase() + part.slice(1))
      .join(' ')
  );
}

const USD_WHOLE = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  maximumFractionDigits: 0,
});

const USD_CENTS = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function formatUsd(amount: number): string {
  return Number.isInteger(amount) ? USD_WHOLE.format(amount) : USD_CENTS.format(amount);
}

export function formatDisclosureAmount(
  grant: Pick<WitnessGrantDisclosure, 'amount_usd' | 'amount_raw'>,
): string | null {
  if (grant.amount_usd != null && Number.isFinite(grant.amount_usd)) {
    const formatted = formatUsd(grant.amount_usd);
    const raw = grant.amount_raw?.trim() ?? '';
    if (raw && /\/|per\s|yr|year|annual|approx|est|plus|\+/i.test(raw)) {
      return `${formatted} (${raw})`;
    }
    return formatted;
  }
  return grant.amount_raw?.trim() || null;
}

export function formatClaimYearSpan(
  claim: Pick<WitnessCareerClaim, 'start_year' | 'end_year' | 'as_of_date'>,
): string | null {
  if (claim.start_year != null && claim.end_year != null) {
    return claim.start_year === claim.end_year
      ? String(claim.start_year)
      : `${claim.start_year}–${claim.end_year}`;
  }
  if (claim.start_year != null) {
    return `${claim.start_year}–present`;
  }
  if (claim.end_year != null) {
    return `through ${claim.end_year}`;
  }
  if (claim.as_of_date) {
    return `as of ${claim.as_of_date.slice(0, 10)}`;
  }
  return null;
}

export function summarizeGrants(grants: readonly WitnessGrantDisclosure[]): {
  readonly totalUsd: number;
  readonly pricedCount: number;
  readonly federalCount: number;
  readonly foreignCount: number;
} {
  let totalUsd = 0;
  let pricedCount = 0;
  let federalCount = 0;
  let foreignCount = 0;
  for (const grant of grants) {
    if (grant.disclosure_type === 'foreign_gov_payment') foreignCount += 1;
    else federalCount += 1;
    if (grant.amount_usd != null && Number.isFinite(grant.amount_usd)) {
      totalUsd += grant.amount_usd;
      pricedCount += 1;
    }
  }
  return { totalUsd, pricedCount, federalCount, foreignCount };
}

export async function lookupWitnessProfile(
  rawWitnessKeys: readonly (string | null | undefined)[],
  options: LookupWitnessProfileOptions = {},
): Promise<WitnessProfileData> {
  const witnessKeys = normalizeWitnessKeys(rawWitnessKeys);
  if (witnessKeys.length === 0) {
    return {
      available: false,
      releaseId: null,
      publishedAt: null,
      witnessKeys: [],
      grants: [],
      careerClaims: [],
    };
  }

  const pointerUrl = options.pointerUrl ?? configuredWitnessProfilesUrl();
  const index = await loadProfilesIndex(pointerUrl, options);
  if (!index) {
    return {
      available: false,
      releaseId: null,
      publishedAt: null,
      witnessKeys,
      grants: [],
      careerClaims: [],
    };
  }

  const seenGrantIds = new Set<string>();
  const grants: WitnessGrantDisclosure[] = [];
  const seenCareerIds = new Set<string>();
  const careerClaims: WitnessCareerClaim[] = [];

  for (const wk of witnessKeys) {
    for (const item of index.grantsByWitness.get(wk) ?? []) {
      if (seenGrantIds.has(item.claim_id)) continue;
      seenGrantIds.add(item.claim_id);
      grants.push(item);
    }
    for (const item of index.careerByWitness.get(wk) ?? []) {
      if (seenCareerIds.has(item.claim_id)) continue;
      seenCareerIds.add(item.claim_id);
      careerClaims.push(item);
    }
  }

  return {
    available: true,
    releaseId: index.releaseId,
    publishedAt: index.publishedAt,
    witnessKeys,
    grants: sortGrantDisclosures(grants),
    careerClaims: sortCareerClaims(careerClaims),
  };
}

export function clearWitnessProfilesCache(): void {
  profilesCache.clear();
}

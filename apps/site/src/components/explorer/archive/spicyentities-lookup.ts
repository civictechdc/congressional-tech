/**
 * Zero-server browser lookup against:
 * 1. The published SpicyEntities public lookup pack
 *    (`https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json`) via `hyparquet`
 *    HTTP Range requests with row-group statistics pruning (~150–250 KB per point lookup).
 * 2. The published SpicyEntities standing relationships table (`projected_relationships.parquet`)
 *    discovered via `https://data.spicygov.ai/spicyentities/publication.v1.json`, enforcing
 *    host/origin/path-prefix confinement, `privacyAudit.passed === true`,
 *    `audience === "publishable"`, exact byte-size + Web Crypto SHA-256 verification,
 *    StrictMode-safe caller AbortSignal isolation, and graceful degradation.
 */

import {
  buildSpicyGovLinks,
  externalEntityIdUrl,
  normalizeEntityScheme,
  type DashboardCoverage,
  type SpicyGovDeepLink,
} from './entity-resolvers.ts';

export const DEFAULT_SPICYENTITIES_PACK_URL =
  'https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json';

export const DEFAULT_SPICYENTITIES_PUBLICATION_URL =
  'https://data.spicygov.ai/spicyentities/publication.v1.json';

export const ALLOWED_SPICYENTITIES_HOSTS: ReadonlySet<string> = new Set([
  'data.spicygov.ai',
  'localhost',
  '127.0.0.1',
  '[::1]',
]);

const LOOPBACK_HOSTS: ReadonlySet<string> = new Set(['localhost', '127.0.0.1', '[::1]']);
const MAX_RELATIONSHIPS_BYTES = 64 * 1024 * 1024;
const DEFAULT_TIMEOUT_MS = 10_000;
const FAILURE_COOLDOWN_MS = 60_000;
const SHA256_RE = /^[a-f0-9]{64}$/;
const RAW_TRAVERSAL_RE = /(?:^|\/|%2f)(?:\.|%2e){2}(?:$|\/|%2f)/i;

export interface LookupPackFileMeta {
  readonly path: string;
  readonly byteSize: number;
  readonly rows: number;
  readonly rowGroups?: number;
  readonly sha256: string;
}

export interface LookupPackManifest {
  readonly format: string;
  readonly audience: string;
  readonly asOf?: string;
  readonly releaseId?: string;
  readonly sourceLockSha256: string;
  readonly baseUrl?: string;
  readonly schemeAliases?: Readonly<Record<string, string>>;
  readonly files: {
    readonly entities: LookupPackFileMeta;
    readonly identifiers: LookupPackFileMeta;
    readonly witness_decisions?: LookupPackFileMeta;
  };
}

export interface PublicationTableMeta {
  readonly audience: string;
  readonly bytes: number;
  readonly path?: string;
  readonly url?: string;
  readonly rows?: number;
  readonly sha256: string;
}

export interface SpicyEntitiesPublicationManifest {
  readonly schemaVersion: string;
  readonly releaseId?: string;
  readonly publishedAt?: string;
  readonly lockSha256?: string;
  readonly baseUrl?: string;
  readonly privacyAudit?: {
    readonly passed?: boolean;
    readonly publishableRelationships?: number;
  };
  readonly tables?: Readonly<Record<string, PublicationTableMeta | undefined>>;
}

export interface ResolvedCrossIdentifier {
  readonly source_system: string;
  readonly source_identifier: string;
  readonly is_primary: boolean;
  readonly externalUrl: string | null;
}

export interface EntityBrief {
  readonly entity_id: string;
  readonly entity_kind: string;
  readonly canonical_name: string;
  readonly kind_detail: string | null;
}

export interface TestimonyEvidence {
  readonly witnessKey: string;
  readonly personKey?: string;
  readonly title?: string;
  readonly date?: string;
  readonly eventId?: string;
  readonly packageId?: string;
  readonly documentKey?: string;
  readonly hearingUrl?: string;
  readonly organizations: readonly {id: string; name: string}[];
}

export interface ResolvedStandingRelationship {
  readonly testimony?: TestimonyEvidence;
  readonly relationship_key: string;
  readonly relationship_type: string;
  readonly direction: 'outgoing' | 'incoming';
  readonly subject_entity_id: string;
  readonly subject_kind: string;
  readonly subject_system: string;
  readonly subject_identifier: string;
  readonly object_entity_id: string;
  readonly object_kind: string;
  readonly object_system: string;
  readonly object_identifier: string;
  readonly counterparty_entity_id: string;
  readonly counterparty_kind: string;
  readonly counterparty_name: string | null;
  readonly counterparty_kind_detail: string | null;
  readonly role_detail: string | null;
  readonly valid_from: string | null;
  readonly valid_through: string | null;
  readonly is_current: boolean;
  readonly assumed_open: boolean;
  readonly asserted_by: string | null;
  readonly episode_count: number;
  readonly conflict: boolean;
}

export interface StandingRelationshipsSummary {
  readonly total: number;
  readonly outgoingCount: number;
  readonly incomingCount: number;
  readonly byType: Readonly<Record<string, number>>;
}

export interface ResolvedSpicyEntity {
  readonly entity_id: string;
  readonly entity_kind: string;
  readonly canonical_name: string;
  readonly kind_detail: string | null;
  readonly status: string | null;
  readonly resolution_status: string | null;
  readonly current_entity_id: string | null;
  readonly current_successor_entity_ids: readonly string[];
  readonly identifier_count: number;
  readonly identifiers: readonly ResolvedCrossIdentifier[];
  readonly spicyGovLinks: readonly SpicyGovDeepLink[];
  readonly relationships: readonly ResolvedStandingRelationship[];
  readonly scopeHash?: string;
  readonly relationshipsRef?: readonly [string, number];
  readonly relationshipsSummary: StandingRelationshipsSummary;
}

export interface WitnessDecisionRecord {
  readonly witness_key: string;
  readonly lda_lobbyist_id: string | null;
  readonly decision: string;
  readonly rule: string | null;
  readonly chamber: string | null;
  readonly disposition: string | null;
  readonly ruling: string | null;
}

export interface MemberAssignmentHistory {
  readonly committeeCode: string | null;
  readonly entityId: string;
  readonly name: string | null;
  readonly relationshipKey: string;
  readonly source: string;
  readonly role: string | null;
  readonly from: string | null;
  readonly through: string | null;
  readonly current: boolean;
  readonly episodes: number;
  readonly conflict: boolean;
  readonly assumedOpen: boolean;
}

export interface SpicyEntitiesLookupResponse {
  readonly attribution?: 'held' | 'partial' | 'verified' | 'unmapped' | 'registry';
  readonly publisherMember?: string;
  readonly memberAssignments?: readonly MemberAssignmentHistory[];
  readonly lookupReleaseId?: string;
  readonly resolved: boolean;
  readonly asOf?: string;
  readonly sourceLockSha256?: string;
  readonly entities: readonly ResolvedSpicyEntity[];
  readonly witnessDecisions: readonly WitnessDecisionRecord[];
  readonly relationshipsAvailable: boolean;
  readonly relationshipsReleaseId?: string | null;
}

export interface LookupSpicyEntitiesOptions {
  readonly witnessKeys?: readonly string[];
  readonly entityKind?: 'person' | 'organization';
  readonly manifestUrl?: string;
  readonly publicationUrl?: string;
  readonly includeRelationships?: boolean;
  readonly maxRelationshipsPerEntity?: number;
  readonly fetchImpl?: typeof fetch;
  readonly decodeParquet?: (
    bytes: ArrayBuffer,
    fileName: string,
  ) => Promise<Record<string, unknown>[]>;
  readonly allowedHosts?: ReadonlySet<string>;
  readonly timeoutMs?: number;
  readonly signal?: AbortSignal;
}

interface ParquetFileHandle {
  readonly file: unknown;
  readonly metadata: unknown;
}

interface CachedPack {
  readonly manifest: LookupPackManifest;
  readonly baseUrl: string;
  readonly handles: Map<string, Promise<ParquetFileHandle>>;
  readonly entityBriefs: Map<string, EntityBrief>;
}

interface RawProjectedRelationship {
  readonly relationship_key: string;
  readonly relationship_type: string;
  readonly subject_entity_id: string;
  readonly subject_kind: string;
  readonly subject_system: string;
  readonly subject_identifier: string;
  readonly object_entity_id: string;
  readonly object_kind: string;
  readonly object_system: string;
  readonly object_identifier: string;
  readonly role_detail: string | null;
  readonly valid_from: string | null;
  readonly valid_through: string | null;
  readonly is_current: boolean;
  readonly assumed_open: boolean;
  readonly asserted_by: string | null;
  readonly episode_count: number;
  readonly conflict: boolean;
}

interface IndexedRelationships {
  readonly releaseId: string | null;
  readonly publishedAt: string | null;
  readonly bySubject: ReadonlyMap<string, readonly RawProjectedRelationship[]>;
  readonly byObject: ReadonlyMap<string, readonly RawProjectedRelationship[]>;
}

interface RelationshipsCacheEntry {
  promise: Promise<IndexedRelationships | null> | null;
  failedUntil: number;
}

const packCache = new Map<string, Promise<CachedPack>>();
const relationshipsCache = new Map<string, RelationshipsCacheEntry>();

function cleanString(value: unknown): string | null {
  if (value == null) return null;
  const text = String(value).trim();
  return text ? text : null;
}

function toIsoDate(value: unknown): string | null {
  if (value == null) return null;
  if (value instanceof Date) {
    if (Number.isNaN(value.getTime())) return null;
    return value.toISOString().slice(0, 10);
  }
  const text = String(value).trim();
  if (!text) return null;
  const m = /^(\d{4}-\d{2}-\d{2})/.exec(text);
  return m ? m[1] : text;
}

function toPositiveInt(value: unknown, fallback = 1): number {
  if (typeof value === 'bigint') {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? Math.trunc(n) : fallback;
  }
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
    return Math.trunc(value);
  }
  return fallback;
}

function assertSafeRawPath(rawUrl: string): void {
  if (rawUrl.includes('\\') || /%5c/i.test(rawUrl)) {
    throw new Error(`Disallowed backslash in SpicyEntities URL: ${rawUrl}`);
  }
  const schemeSep = rawUrl.indexOf('://');
  if (schemeSep < 0) {
    throw new Error(`Invalid SpicyEntities URL: ${rawUrl}`);
  }
  const afterScheme = rawUrl.slice(schemeSep + 3);
  const queryIdx = afterScheme.search(/[?#]/);
  if (queryIdx >= 0) {
    throw new Error(`Disallowed query or fragment in SpicyEntities URL: ${rawUrl}`);
  }
  const pathStart = afterScheme.indexOf('/');
  const rawPath = pathStart >= 0 ? afterScheme.slice(pathStart) : '/';
  if (RAW_TRAVERSAL_RE.test(rawPath)) {
    throw new Error(`Disallowed path traversal in SpicyEntities URL: ${rawUrl}`);
  }
  let decoded: string;
  let decodedTwice: string;
  try {
    decoded = decodeURIComponent(rawPath);
    decodedTwice = decodeURIComponent(decoded);
  } catch {
    throw new Error(`Malformed percent-encoding in SpicyEntities URL: ${rawUrl}`);
  }
  for (const candidate of [rawPath, decoded, decodedTwice]) {
    if (candidate.includes('\\')) {
      throw new Error(`Disallowed backslash in SpicyEntities URL: ${rawUrl}`);
    }
    if (candidate.split('/').includes('..')) {
      throw new Error(`Disallowed path traversal in SpicyEntities URL: ${rawUrl}`);
    }
  }
}

function pointerParentPrefix(pointerUrl: URL): string {
  const pathname = pointerUrl.pathname || '/';
  if (pathname.endsWith('/')) return pathname;
  const slash = pathname.lastIndexOf('/');
  return slash >= 0 ? pathname.slice(0, slash + 1) : '/';
}

export function validateSpicyEntitiesUrl(
  rawUrl: string,
  allowedHosts: ReadonlySet<string> = ALLOWED_SPICYENTITIES_HOSTS,
): URL {
  const cleaned = rawUrl.trim();
  assertSafeRawPath(cleaned);
  let parsed: URL;
  try {
    parsed = new URL(cleaned);
  } catch {
    throw new Error(`Invalid SpicyEntities URL: ${rawUrl}`);
  }
  if (parsed.username || parsed.password) {
    throw new Error('SpicyEntities URL must not contain embedded credentials');
  }
  if (parsed.search || parsed.hash) {
    throw new Error('SpicyEntities URL must not contain query or fragment');
  }
  const host = parsed.hostname.toLowerCase();
  const isLoopback = LOOPBACK_HOSTS.has(host);
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isLoopback)) {
    throw new Error(`Disallowed SpicyEntities protocol: ${parsed.protocol}`);
  }
  if (!allowedHosts.has(host)) {
    throw new Error(`Disallowed SpicyEntities host: ${host}`);
  }
  return parsed;
}

async function sha256Hex(buffer: ArrayBuffer): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) {
    throw new Error('Web Crypto SHA-256 unavailable; refusing unverified SpicyEntities table');
  }
  const digest = await subtle.digest('SHA-256', buffer);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

async function fetchWithTimeout(
  url: string,
  fetchImpl: typeof fetch,
  timeoutMs: number,
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(new Error('SpicyEntities request timed out')),
    timeoutMs,
  );
  try {
    return await fetchImpl(url, {signal: controller.signal});
  } finally {
    clearTimeout(timer);
  }
}

async function defaultDecodeParquet(bytes: ArrayBuffer): Promise<Record<string, unknown>[]> {
  const [{parquetReadObjects}, {compressors}] = await Promise.all([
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

function awaitWithCallerSignal<T>(
  promise: Promise<T>,
  signal?: AbortSignal,
): Promise<{readonly aborted: true} | {readonly aborted: false; readonly value: T}> {
  if (!signal) {
    return promise.then((value) => ({aborted: false as const, value}));
  }
  if (signal.aborted) {
    return Promise.resolve({aborted: true as const});
  }
  return new Promise((resolve) => {
    const onAbort = () => resolve({aborted: true as const});
    signal.addEventListener('abort', onAbort, {once: true});
    promise.then(
      (value) => {
        signal.removeEventListener('abort', onAbort);
        resolve({aborted: false as const, value});
      },
      () => {
        signal.removeEventListener('abort', onAbort);
        resolve({aborted: true as const});
      },
    );
  });
}

function resolveBaseUrl(manifestUrl: string, manifest: LookupPackManifest): string {
  if (manifest.baseUrl && manifest.baseUrl.trim()) {
    return manifest.baseUrl.endsWith('/') ? manifest.baseUrl : `${manifest.baseUrl}/`;
  }
  return new URL('./', manifestUrl).toString();
}

export function parseSuccessorIds(raw: unknown): string[] {
  if (typeof raw !== 'string') return [];
  const trimmed = raw.trim();
  if (!trimmed) return [];
  return trimmed.split(/[\s,|]+/).filter(Boolean);
}

export function parseEmbeddedIdentifiersTsv(raw: unknown): ResolvedCrossIdentifier[] {
  if (typeof raw !== 'string' || !raw.trim()) return [];
  return raw
    .split('\n')
    .filter(Boolean)
    .map((line) => {
      const [source_system = '', source_identifier = '', p = '0'] = line.split('\t');
      return {
        source_system,
        source_identifier,
        is_primary: p === '1',
        externalUrl: externalEntityIdUrl(source_system, source_identifier),
      };
    })
    .filter((item) => item.source_system && item.source_identifier)
    .sort(
      (a, b) =>
        Number(b.is_primary) - Number(a.is_primary) ||
        a.source_system.localeCompare(b.source_system) ||
        a.source_identifier.localeCompare(b.source_identifier),
    );
}

export function parseEmbeddedIdentifiers(raw: unknown): ResolvedCrossIdentifier[] {
  if (typeof raw !== 'string' || !raw.trim()) return [];
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .map((entry) => {
        const source_system = String((entry as Record<string, unknown>)?.s ?? '');
        const source_identifier = String((entry as Record<string, unknown>)?.v ?? '');
        return {
          source_system,
          source_identifier,
          is_primary: Boolean((entry as Record<string, unknown>)?.p),
          externalUrl: externalEntityIdUrl(source_system, source_identifier),
        };
      })
      .filter((p) => p.source_system && p.source_identifier);
  } catch {
    return [];
  }
}

async function loadPack(
  manifestUrl: string,
  fetchImpl: typeof fetch,
  allowedHosts: ReadonlySet<string>,
  useCache: boolean,
): Promise<CachedPack> {
  if (useCache) {
    const existing = packCache.get(manifestUrl);
    if (existing) return existing;
  }
  const promise = (async (): Promise<CachedPack> => {
    const parsedManifestUrl = validateSpicyEntitiesUrl(manifestUrl, allowedHosts);
    const parentPrefix = pointerParentPrefix(parsedManifestUrl);
    const resp = await fetchImpl(parsedManifestUrl.toString());
    if (!resp.ok) {
      throw new Error(`SpicyEntities lookup pack HTTP ${resp.status}`);
    }
    if (resp.url) {
      const finalUrl = validateSpicyEntitiesUrl(resp.url, allowedHosts);
      if (finalUrl.protocol !== parsedManifestUrl.protocol || finalUrl.origin !== parsedManifestUrl.origin) {
        throw new Error(`SpicyEntities lookup pack redirected across origin: ${finalUrl.origin}`);
      }
      if (!finalUrl.pathname.startsWith(parentPrefix)) {
        throw new Error(`SpicyEntities lookup pack redirected outside prefix: ${finalUrl.pathname}`);
      }
    }
    const manifest = (await resp.json()) as LookupPackManifest;
    if (manifest.format !== 'spicyentities-public-lookup-pack/1') {
      throw new Error(`Unsupported SpicyEntities lookup pack format: ${String(manifest.format)}`);
    }
    if (manifest.audience !== 'publishable') {
      throw new Error(`Refusing non-publishable lookup pack audience: ${String(manifest.audience)}`);
    }
    const baseUrl = resolveBaseUrl(parsedManifestUrl.toString(), manifest);
    const validatedBase = validateSpicyEntitiesUrl(baseUrl, allowedHosts);
    if (validatedBase.protocol !== parsedManifestUrl.protocol || validatedBase.origin !== parsedManifestUrl.origin) {
      throw new Error(`Cross-origin SpicyEntities lookup pack baseUrl rejected: ${validatedBase.origin}`);
    }
    return {
      manifest,
      baseUrl: validatedBase.toString().endsWith('/') ? validatedBase.toString() : `${validatedBase.toString()}/`,
      handles: new Map(),
      entityBriefs: new Map(),
    };
  })().catch((err) => {
    if (useCache) packCache.delete(manifestUrl);
    throw err;
  });
  if (useCache) {
    packCache.set(manifestUrl, promise);
  }
  return promise;
}

async function openParquet(
  pack: CachedPack,
  meta: LookupPackFileMeta,
  fetchImpl?: typeof fetch,
): Promise<ParquetFileHandle> {
  const url = new URL(meta.path, pack.baseUrl).toString();
  const cached = pack.handles.get(url);
  if (cached) return cached;
  const promise = (async () => {
    const {asyncBufferFromUrl, parquetMetadataAsync} = await import('hyparquet');
    const file = await asyncBufferFromUrl({
      url,
      byteLength: meta.byteSize,
      ...(fetchImpl ? {fetch: fetchImpl} : {}),
    });
    const metadata = await parquetMetadataAsync(file);
    return {file, metadata};
  })().catch((err) => {
    pack.handles.delete(url);
    throw err;
  });
  pack.handles.set(url, promise);
  return promise;
}

export function validatePublicationManifest(raw: unknown): {
  readonly manifest: SpicyEntitiesPublicationManifest;
  readonly relMeta: PublicationTableMeta;
} {
  if (!raw || typeof raw !== 'object') {
    throw new Error('SpicyEntities publication manifest must be a JSON object');
  }
  const manifest = raw as SpicyEntitiesPublicationManifest;
  if (manifest.schemaVersion !== 'spicyentities.publication.v1') {
    throw new Error(`Unsupported SpicyEntities publication schemaVersion: ${String(manifest.schemaVersion)}`);
  }
  if (manifest.privacyAudit?.passed !== true) {
    throw new Error('Refusing SpicyEntities publication without passed privacyAudit');
  }
  const relMeta = manifest.tables?.projected_relationships;
  if (!relMeta || typeof relMeta !== 'object') {
    throw new Error('SpicyEntities publication missing projected_relationships table');
  }
  if (relMeta.audience !== 'publishable') {
    throw new Error(`Refusing non-publishable projected_relationships audience: ${String(relMeta.audience)}`);
  }
  if (typeof relMeta.sha256 !== 'string' || !SHA256_RE.test(relMeta.sha256)) {
    throw new Error('Invalid sha256 for projected_relationships');
  }
  if (
    typeof relMeta.bytes !== 'number' ||
    !Number.isInteger(relMeta.bytes) ||
    relMeta.bytes <= 0 ||
    relMeta.bytes > MAX_RELATIONSHIPS_BYTES
  ) {
    throw new Error(`Invalid byte length for projected_relationships: ${String(relMeta.bytes)}`);
  }
  return {manifest, relMeta};
}

function resolvePublicationTableUrl(
  manifestUrl: URL,
  manifest: SpicyEntitiesPublicationManifest,
  relMeta: PublicationTableMeta,
  allowedHosts: ReadonlySet<string>,
): {readonly url: URL; readonly parentPrefix: string} {
  const parentPrefix = pointerParentPrefix(manifestUrl);
  let rawTarget: string;
  if (typeof relMeta.url === 'string' && relMeta.url.trim()) {
    rawTarget = relMeta.url.trim();
  } else if (typeof relMeta.path === 'string' && relMeta.path.trim()) {
    const cleanRelPath = relMeta.path.trim();
    if (cleanRelPath.includes('\\') || /%5c/i.test(cleanRelPath) || RAW_TRAVERSAL_RE.test(cleanRelPath)) {
      throw new Error(`Disallowed path in projected_relationships: ${cleanRelPath}`);
    }
    const base =
      typeof manifest.baseUrl === 'string' && manifest.baseUrl.trim()
        ? validateSpicyEntitiesUrl(manifest.baseUrl, allowedHosts).toString().replace(/\/?$/, '/')
        : new URL(parentPrefix, manifestUrl.origin).toString();
    rawTarget = new URL(cleanRelPath.replace(/^\/+/, ''), base).toString();
  } else {
    throw new Error('projected_relationships entry missing url and path');
  }

  const targetUrl = validateSpicyEntitiesUrl(rawTarget, allowedHosts);
  if (targetUrl.protocol !== manifestUrl.protocol || targetUrl.origin !== manifestUrl.origin) {
    throw new Error(`Cross-origin projected_relationships URL rejected: ${targetUrl.origin}`);
  }
  if (!targetUrl.pathname.startsWith(parentPrefix)) {
    throw new Error(
      `projected_relationships URL ${targetUrl.pathname} escapes publication prefix ${parentPrefix}`,
    );
  }
  return {url: targetUrl, parentPrefix};
}

export function normalizeProjectedRelationshipRow(
  row: Record<string, unknown>,
): RawProjectedRelationship | null {
  if (String(row.audience ?? '') !== 'publishable') return null;
  const relationship_key = cleanString(row.relationship_key);
  const relationship_type = cleanString(row.relationship_type);
  const subject_entity_id = cleanString(row.subject_entity_id);
  const object_entity_id = cleanString(row.object_entity_id);
  if (!relationship_key || !relationship_type || !subject_entity_id || !object_entity_id) {
    return null;
  }
  // A hearing does not establish an ongoing role. Registry bounds can encode
  // a Congress or snapshot date, including on releases without precision.
  const hearing = relationship_type === 'testified_representing';
  const showDates = !hearing || row.date_precision === 'exact_day';
  return {
    relationship_key,
    relationship_type,
    subject_entity_id,
    subject_kind: cleanString(row.subject_kind) ?? (subject_entity_id.startsWith('person:') ? 'person' : 'organization'),
    subject_system: cleanString(row.subject_system) ?? '',
    subject_identifier: cleanString(row.subject_identifier) ?? '',
    object_entity_id,
    object_kind: cleanString(row.object_kind) ?? (object_entity_id.startsWith('person:') ? 'person' : 'organization'),
    object_system: cleanString(row.object_system) ?? '',
    object_identifier: cleanString(row.object_identifier) ?? '',
    role_detail: cleanString(row.role_detail),
    valid_from: showDates ? toIsoDate(row.valid_from) : null,
    valid_through: showDates ? toIsoDate(row.valid_through) : null,
    is_current: !hearing && Boolean(row.is_current),
    assumed_open: !hearing && Boolean(row.assumed_open),
    asserted_by: cleanString(row.asserted_by),
    episode_count: toPositiveInt(row.episode_count, 1),
    conflict: Boolean(row.conflict),
  };
}

async function loadRelationshipsIndex(
  rawPublicationUrl: string,
  options: Pick<
    LookupSpicyEntitiesOptions,
    'fetchImpl' | 'decodeParquet' | 'allowedHosts' | 'timeoutMs'
  >,
): Promise<IndexedRelationships | null> {
  const allowedHosts = options.allowedHosts ?? ALLOWED_SPICYENTITIES_HOSTS;
  const fetchImpl = options.fetchImpl ?? fetch;
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const decodeParquet = options.decodeParquet ?? defaultDecodeParquet;

  const useCache = !options.fetchImpl && !options.decodeParquet;
  const cacheKey = rawPublicationUrl;
  if (useCache) {
    const existing = relationshipsCache.get(cacheKey);
    if (existing?.promise) return existing.promise;
    if (existing && existing.failedUntil > Date.now()) return null;
  }

  // Never pass caller AbortSignal into the shared cached fetch (React 19 StrictMode safety).
  const loader = (async (): Promise<IndexedRelationships | null> => {
    try {
      const pubUrl = validateSpicyEntitiesUrl(rawPublicationUrl, allowedHosts);
      const pubPrefix = pointerParentPrefix(pubUrl);
      const pubResp = await fetchWithTimeout(pubUrl.toString(), fetchImpl, timeoutMs);
      if (!pubResp.ok) {
        throw new Error(`SpicyEntities publication HTTP ${pubResp.status}`);
      }
      if (pubResp.url) {
        const finalPub = validateSpicyEntitiesUrl(pubResp.url, allowedHosts);
        if (finalPub.protocol !== pubUrl.protocol || finalPub.origin !== pubUrl.origin) {
          throw new Error(`SpicyEntities publication redirected across origin: ${finalPub.origin}`);
        }
        if (!finalPub.pathname.startsWith(pubPrefix)) {
          throw new Error(`SpicyEntities publication redirected outside prefix: ${finalPub.pathname}`);
        }
      }

      const {manifest, relMeta} = validatePublicationManifest(await pubResp.json());
      const target = resolvePublicationTableUrl(pubUrl, manifest, relMeta, allowedHosts);

      const relResp = await fetchWithTimeout(target.url.toString(), fetchImpl, timeoutMs);
      if (!relResp.ok) {
        throw new Error(`projected_relationships HTTP ${relResp.status}`);
      }
      if (relResp.url) {
        const finalRel = validateSpicyEntitiesUrl(relResp.url, allowedHosts);
        if (finalRel.protocol !== target.url.protocol || finalRel.origin !== target.url.origin) {
          throw new Error(`projected_relationships redirected across origin: ${finalRel.origin}`);
        }
        if (!finalRel.pathname.startsWith(target.parentPrefix)) {
          throw new Error(`projected_relationships redirected outside prefix: ${finalRel.pathname}`);
        }
      }

      const bytes = await relResp.arrayBuffer();
      if (bytes.byteLength > MAX_RELATIONSHIPS_BYTES || bytes.byteLength !== relMeta.bytes) {
        throw new Error(
          `projected_relationships byte size mismatch: expected ${relMeta.bytes}, got ${bytes.byteLength}`,
        );
      }
      const actualHash = await sha256Hex(bytes);
      if (actualHash !== relMeta.sha256) {
        throw new Error('projected_relationships SHA-256 mismatch');
      }

      const rawRows = await decodeParquet(bytes, 'projected_relationships.parquet');
      const bySubject = new Map<string, RawProjectedRelationship[]>();
      const byObject = new Map<string, RawProjectedRelationship[]>();

      for (const rawRow of rawRows) {
        const item = normalizeProjectedRelationshipRow(rawRow);
        if (!item) continue;
        let sb = bySubject.get(item.subject_entity_id);
        if (!sb) {
          sb = [];
          bySubject.set(item.subject_entity_id, sb);
        }
        sb.push(item);
        let ob = byObject.get(item.object_entity_id);
        if (!ob) {
          ob = [];
          byObject.set(item.object_entity_id, ob);
        }
        ob.push(item);
      }

      return {
        releaseId: cleanString(manifest.releaseId),
        publishedAt: cleanString(manifest.publishedAt),
        bySubject,
        byObject,
      };
    } catch {
      if (useCache) {
        relationshipsCache.set(cacheKey, {
          promise: null,
          failedUntil: Date.now() + FAILURE_COOLDOWN_MS,
        });
      }
      return null;
    }
  })();

  if (useCache) {
    relationshipsCache.set(cacheKey, {promise: loader, failedUntil: 0});
  }
  return loader;
}

const RELATIONSHIP_TYPE_ORDER: Readonly<Record<string, number>> = {
  testified_representing: 0,
  former_official_of: 1,
  appointed_to: 2,
  committee_member: 3,
  ultimate_parent: 4,
  connected_organization: 5,
  officer_of: 6,
  director_of: 7,
  ten_percent_owner_of: 8,
  principal_campaign_committee: 9,
  leadership_pac_sponsor: 10,
  authorized_committee: 11,
  linked_candidate_committee: 12,
  joint_fundraising_participant: 13,
};

export function sortStandingRelationships(
  relationships: readonly ResolvedStandingRelationship[],
): ResolvedStandingRelationship[] {
  return [...relationships].sort((a, b) => {
    const aRank = RELATIONSHIP_TYPE_ORDER[a.relationship_type] ?? 50;
    const bRank = RELATIONSHIP_TYPE_ORDER[b.relationship_type] ?? 50;
    if (aRank !== bRank) return aRank - bRank;
    if (a.is_current !== b.is_current) return a.is_current ? -1 : 1;
    const aDate = a.valid_from ?? '';
    const bDate = b.valid_from ?? '';
    if (bDate !== aDate) return bDate.localeCompare(aDate);
    return a.relationship_key.localeCompare(b.relationship_key);
  });
}

export function summarizeStandingRelationships(
  relationships: readonly Pick<ResolvedStandingRelationship, 'relationship_type' | 'direction'>[],
): StandingRelationshipsSummary {
  const byType: Record<string, number> = {};
  let outgoingCount = 0;
  let incomingCount = 0;
  for (const rel of relationships) {
    byType[rel.relationship_type] = (byType[rel.relationship_type] ?? 0) + 1;
    if (rel.direction === 'outgoing') outgoingCount += 1;
    else incomingCount += 1;
  }
  return {
    total: relationships.length,
    outgoingCount,
    incomingCount,
    byType,
  };
}

export function relationshipTypeLabel(
  type: string,
  direction: 'outgoing' | 'incoming',
  entityKind?: string,
): string {
  const isOrg = entityKind === 'organization';
  switch (type) {
    case 'testified_representing':
      return isOrg && direction === 'incoming' ? 'Witness Represented' : 'Testified Representing';
    case 'former_official_of':
      return direction === 'incoming' ? 'Former Official' : 'Former Official Of';
    case 'appointed_to':
      return direction === 'incoming' ? 'Appointee' : 'Appointed To';
    case 'committee_member':
      return 'Committee Member';
    case 'ultimate_parent':
      return direction === 'incoming' ? 'Subsidiary' : 'Ultimate Parent';
    case 'connected_organization':
      return direction === 'incoming' ? 'Connected Committee / Org' : 'Connected Organization';
    case 'officer_of':
      return direction === 'incoming' ? 'Officer' : 'Officer Of';
    case 'director_of':
      return direction === 'incoming' ? 'Director' : 'Director Of';
    case 'ten_percent_owner_of':
      return direction === 'incoming' ? '10%+ Owner' : '10%+ Owner Of';
    case 'principal_campaign_committee':
      return direction === 'incoming' ? 'Principal Candidate' : 'Principal Campaign Committee';
    case 'authorized_committee':
      return direction === 'incoming' ? 'Authorized Candidate' : 'Authorized Committee';
    case 'linked_candidate_committee':
      return direction === 'incoming' ? 'Linked Candidate' : 'Linked Candidate Committee';
    case 'joint_fundraising_participant':
      return 'Joint Fundraising';
    case 'leadership_pac_sponsor':
      return direction === 'incoming' ? 'Leadership PAC Sponsor' : 'Leadership PAC';
    default:
      return type
        .split('_')
        .filter(Boolean)
        .map((part) => part[0].toUpperCase() + part.slice(1))
        .join(' ');
  }
}

export function formatRelationshipDates(
  rel: Pick<ResolvedStandingRelationship, 'valid_from' | 'valid_through' | 'is_current' | 'assumed_open'>,
): string | null {
  const fromYear = rel.valid_from ? rel.valid_from.slice(0, 4) : null;
  const toYear = rel.valid_through ? rel.valid_through.slice(0, 4) : null;
  if (fromYear && toYear) {
    if (fromYear === toYear) {
      return rel.is_current && !rel.assumed_open ? `${fromYear}–present` : fromYear;
    }
    return `${fromYear}–${toYear}`;
  }
  if (fromYear) {
    return rel.is_current ? `${fromYear}–present` : `from ${fromYear}`;
  }
  if (toYear) {
    return `through ${toYear}`;
  }
  return rel.is_current ? 'current' : null;
}

export async function lookupSpicyEntityRelationships(
  entityIds: readonly string[],
  options: Pick<
    LookupSpicyEntitiesOptions,
    'publicationUrl' | 'fetchImpl' | 'decodeParquet' | 'allowedHosts' | 'timeoutMs' | 'signal'
  > = {},
): Promise<{
  readonly available: boolean;
  readonly releaseId: string | null;
  readonly byEntityId: ReadonlyMap<string, readonly ResolvedStandingRelationship[]>;
}> {
  const pubUrl = options.publicationUrl ?? DEFAULT_SPICYENTITIES_PUBLICATION_URL;
  const settled = await awaitWithCallerSignal(loadRelationshipsIndex(pubUrl, options), options.signal);
  if (settled.aborted || !settled.value) {
    return {available: false, releaseId: null, byEntityId: new Map()};
  }
  const index = settled.value;
  const byEntityId = new Map<string, ResolvedStandingRelationship[]>();
  for (const rawId of entityIds) {
    const eid = rawId.trim();
    if (!eid) continue;
    const combined: ResolvedStandingRelationship[] = [];
    const seen = new Set<string>();
    for (const r of index.bySubject.get(eid) ?? []) {
      const dedup = `out:${r.relationship_key}`;
      if (seen.has(dedup)) continue;
      seen.add(dedup);
      combined.push({
        ...r,
        direction: 'outgoing',
        counterparty_entity_id: r.object_entity_id,
        counterparty_kind: r.object_kind,
        counterparty_name: null,
        counterparty_kind_detail: null,
      });
    }
    for (const r of index.byObject.get(eid) ?? []) {
      const dedup = `in:${r.relationship_key}`;
      if (seen.has(dedup)) continue;
      seen.add(dedup);
      combined.push({
        ...r,
        direction: 'incoming',
        counterparty_entity_id: r.subject_entity_id,
        counterparty_kind: r.subject_kind,
        counterparty_name: null,
        counterparty_kind_detail: null,
      });
    }
    byEntityId.set(eid, sortStandingRelationships(combined));
  }
  return {
    available: true,
    releaseId: index.releaseId,
    byEntityId,
  };
}

async function resolveCounterpartyBriefs(
  pack: CachedPack,
  entHandle: ParquetFileHandle,
  counterpartyIds: readonly string[],
): Promise<void> {
  const missing = [...new Set(counterpartyIds.filter((id) => id && !pack.entityBriefs.has(id)))].slice(0, 40);
  if (missing.length === 0) return;
  try {
    const [{parquetReadObjects}, {compressors}] = await Promise.all([
      import('hyparquet'),
      import('hyparquet-compressors'),
    ]);
    const rows = (await parquetReadObjects({
      file: entHandle.file as never,
      metadata: entHandle.metadata as never,
      compressors,
      columns: ['entity_id', 'entity_kind', 'canonical_name', 'kind_detail'],
      filter: {entity_id: {$in: missing}},
    })) as Record<string, unknown>[];
    for (const row of rows) {
      const eid = cleanString(row.entity_id);
      if (!eid) continue;
      pack.entityBriefs.set(eid, {
        entity_id: eid,
        entity_kind: cleanString(row.entity_kind) ?? (eid.startsWith('person:') ? 'person' : 'organization'),
        canonical_name: cleanString(row.canonical_name) ?? eid,
        kind_detail: cleanString(row.kind_detail),
      });
    }
  } catch {
    // Graceful degradation: leave unresolved counterparty names null rather than failing the lookup.
  }
}

export function resolvedIdentity(
  row: Record<string, unknown>,
  crossIds: ResolvedCrossIdentifier[],
  enrichedRels: ResolvedStandingRelationship[],
  summary: StandingRelationshipsSummary,
  coverage?: DashboardCoverage,
): ResolvedSpicyEntity {
  // Apply the preview limit after attribution. Internal appearance references
  // must never crowd a public source out of the profile.
  const identifiers = crossIds.filter(id => id.source_system !== 'ct_witness_appearance').slice(0, 25);
  return {
    entity_id: String(row.entity_id),
    entity_kind: String(row.entity_kind ?? ''),
    canonical_name: String(row.canonical_name ?? row.entity_id),
    kind_detail: row.kind_detail != null ? String(row.kind_detail) : null,
    status: row.status != null ? String(row.status) : null,
    resolution_status: row.resolution_status != null ? String(row.resolution_status) : null,
    current_entity_id: row.current_entity_id != null ? String(row.current_entity_id) : null,
    current_successor_entity_ids: parseSuccessorIds(row.current_successor_entity_ids),
    identifier_count: Number(row.identifier_count ?? crossIds.length),
    identifiers,
    spicyGovLinks: buildSpicyGovLinks(
      identifiers.map((c) => ({scheme: c.source_system, value: c.source_identifier})),
      coverage,
      {entity_id: cleanString(row.entity_id), kind_detail: cleanString(row.kind_detail)},
    ),
    relationships: enrichedRels,
    relationshipsSummary: summary,
  };
}

export function identityLookupKeys(
  identifiers: readonly {readonly scheme: string; readonly value: string}[],
  rawKeys: readonly string[] | undefined,
  entityKind: LookupSpicyEntitiesOptions['entityKind'],
  schemeAliases?: Readonly<Record<string, string>>,
) {
  const entityIds = new Set<string>();
  const lookupPairs: {scheme: string; value: string}[] = [];

  for (const item of identifiers) {
    const scheme = item.scheme.trim();
    const val = item.value.trim();
    if (!scheme || !val) continue;
    const norm = normalizeEntityScheme(scheme);
    if (norm === 'entity_id') {
      entityIds.add(val);
      continue;
    }
    const sys = schemeAliases?.[norm] ?? norm;
    if (sys === 'wikidata' && entityKind === 'organization') {
      lookupPairs.push({scheme: 'wikidata_org', value: val});
    } else if (sys === 'wikidata' && !entityKind) {
      lookupPairs.push({scheme: 'wikidata', value: val});
      lookupPairs.push({scheme: 'wikidata_org', value: val});
    } else {
      lookupPairs.push({scheme: sys, value: val});
    }
  }

  const witnessKeys = [
    ...new Set((rawKeys ?? []).map((k) => k.trim().toLowerCase()).filter(Boolean)),
  ].slice(0, 10);

  // Also resolve witness appearance keys via ct_witness_appearance in identifiers.parquet!
  for (const wk of witnessKeys.slice(0, 5)) {
    lookupPairs.push({scheme: 'ct_witness_appearance', value: wk});
  }

  return {entityIds, lookupPairs, witnessKeys};
}

export async function lookupSpicyEntities(
  identifiers: readonly {readonly scheme: string; readonly value: string}[],
  options?: LookupSpicyEntitiesOptions,
): Promise<SpicyEntitiesLookupResponse> {
  const manifestUrl = options?.manifestUrl ?? DEFAULT_SPICYENTITIES_PACK_URL;
  const fetchImpl = options?.fetchImpl ?? fetch;
  const allowedHosts = options?.allowedHosts ?? ALLOWED_SPICYENTITIES_HOSTS;
  const useCache = !options?.fetchImpl && !options?.decodeParquet;
  const includeRelationships = options?.includeRelationships !== false;
  const maxRelPerEntity = Math.max(1, Math.min(options?.maxRelationshipsPerEntity ?? 60, 200));

  const pack = await loadPack(manifestUrl, fetchImpl, allowedHosts, useCache);
  const [{parquetReadObjects}, {compressors}] = await Promise.all([
    import('hyparquet'),
    import('hyparquet-compressors'),
  ]);

  const {entityIds, lookupPairs, witnessKeys} = identityLookupKeys(
    identifiers, options?.witnessKeys, options?.entityKind, pack.manifest.schemeAliases,
  );
  let idHandle: ParquetFileHandle | null = null;
  if (lookupPairs.length > 0 && entityIds.size < 3) {
    idHandle = await openParquet(pack, pack.manifest.files.identifiers, options?.fetchImpl);
    for (const {scheme, value} of lookupPairs) {
      const rows = (await parquetReadObjects({
        file: idHandle.file as never,
        metadata: idHandle.metadata as never,
        compressors,
        filter: {source_system: {$eq: scheme}, source_identifier: {$eq: value}},
      })) as Record<string, unknown>[];
      for (const r of rows) {
        const eid = cleanString(r.entity_id);
        if (eid) entityIds.add(eid);
      }
      if (entityIds.size >= 3) break;
    }
  }

  const witnessDecisions: WitnessDecisionRecord[] = [];
  if (witnessKeys.length > 0 && pack.manifest.files.witness_decisions) {
    const wHandle = await openParquet(pack, pack.manifest.files.witness_decisions, options?.fetchImpl);
    for (const wk of witnessKeys) {
      const wRows = (await parquetReadObjects({
        file: wHandle.file as never,
        metadata: wHandle.metadata as never,
        compressors,
        filter: {witness_key: {$eq: wk}},
      })) as Record<string, unknown>[];
      for (const r of wRows) {
        witnessDecisions.push({
          witness_key: String(r.witness_key ?? wk),
          lda_lobbyist_id: r.lda_lobbyist_id != null ? String(r.lda_lobbyist_id) : null,
          decision: String(r.decision ?? ''),
          rule: r.rule != null ? String(r.rule) : null,
          chamber: r.chamber != null ? String(r.chamber) : null,
          disposition: r.disposition != null ? String(r.disposition) : null,
          ruling: r.ruling != null ? String(r.ruling) : null,
        });
      }
    }
  }

  const targetIds = [...entityIds].slice(0, 3);
  const entities: ResolvedSpicyEntity[] = [];
  let relationshipsAvailable = false;
  let relationshipsReleaseId: string | null = null;

  if (targetIds.length > 0) {
    const entHandle = await openParquet(pack, pack.manifest.files.entities, options?.fetchImpl);

    // Kick off relationships fetch in parallel while resolving entity rows!
    const relPromise = includeRelationships
      ? lookupSpicyEntityRelationships(targetIds, {
          publicationUrl: options?.publicationUrl,
          fetchImpl: options?.fetchImpl,
          decodeParquet: options?.decodeParquet,
          allowedHosts,
          timeoutMs: options?.timeoutMs,
          signal: options?.signal,
        })
      : Promise.resolve({available: false, releaseId: null, byEntityId: new Map<string, readonly ResolvedStandingRelationship[]>()});

    const entityRowsById = new Map<string, Record<string, unknown>>();
    for (const eid of targetIds) {
      const entRows = (await parquetReadObjects({
        file: entHandle.file as never,
        metadata: entHandle.metadata as never,
        compressors,
        filter: {entity_id: {$eq: eid}},
      })) as Record<string, unknown>[];
      if (entRows[0]) {
        entityRowsById.set(eid, entRows[0]);
        pack.entityBriefs.set(eid, {
          entity_id: eid,
          entity_kind: cleanString(entRows[0].entity_kind) ?? '',
          canonical_name: cleanString(entRows[0].canonical_name) ?? eid,
          kind_detail: cleanString(entRows[0].kind_detail),
        });
      }
    }

    const relData = await relPromise;
    relationshipsAvailable = relData.available;
    relationshipsReleaseId = relData.releaseId;

    // Collect top counterparty entity IDs across all matched entities for batched canonical name resolution
    if (relData.available) {
      const counterparties: string[] = [];
      for (const eid of targetIds) {
        const rels = (relData.byEntityId.get(eid) ?? []).slice(0, maxRelPerEntity);
        for (const rel of rels) {
          counterparties.push(rel.counterparty_entity_id);
        }
      }
      await resolveCounterpartyBriefs(pack, entHandle, counterparties);
    }

    for (const eid of targetIds) {
      const row = entityRowsById.get(eid);
      if (!row) continue;

      let crossIds: ResolvedCrossIdentifier[];
      if (typeof row.identifiers_tsv === 'string') {
        crossIds = parseEmbeddedIdentifiersTsv(row.identifiers_tsv);
      } else if (typeof row.identifiers_json === 'string') {
        crossIds = parseEmbeddedIdentifiers(row.identifiers_json);
      } else {
        idHandle = idHandle ?? (await openParquet(pack, pack.manifest.files.identifiers, options?.fetchImpl));
        const peerRows = (await parquetReadObjects({
          file: idHandle.file as never,
          metadata: idHandle.metadata as never,
          compressors,
          filter: {entity_id: {$eq: eid}},
        })) as Record<string, unknown>[];
        crossIds = peerRows
          .map((p) => {
            const source_system = String(p.source_system ?? '');
            const source_identifier = String(p.source_identifier ?? '');
            return {
              source_system,
              source_identifier,
              is_primary: Boolean(p.is_primary),
              externalUrl: externalEntityIdUrl(source_system, source_identifier),
            };
          })
          .filter((p) => p.source_system && p.source_identifier);
      }

      const allRels = relData.byEntityId.get(eid) ?? [];
      const summary = summarizeStandingRelationships(allRels);
      const enrichedRels: ResolvedStandingRelationship[] = allRels.slice(0, maxRelPerEntity).map((rel) => {
        const brief = pack.entityBriefs.get(rel.counterparty_entity_id);
        return {
          ...rel,
          counterparty_name: brief?.canonical_name ?? rel.counterparty_name,
          counterparty_kind_detail: brief?.kind_detail ?? rel.counterparty_kind_detail,
        };
      });

      entities.push(resolvedIdentity(row, crossIds, enrichedRels, summary));
    }
  }

  return {
    resolved: entities.length > 0 || witnessDecisions.length > 0,
    asOf: pack.manifest.asOf,
    sourceLockSha256: pack.manifest.sourceLockSha256,
    entities,
    witnessDecisions,
    relationshipsAvailable,
    relationshipsReleaseId,
  };
}

export function clearSpicyEntitiesPackCache(): void {
  packCache.clear();
  relationshipsCache.clear();
}

/**
 * Cookie-free, main-thread-only product telemetry client for Congressional Tech Explorer.
 *
 * Posts compact JSON beacons via `navigator.sendBeacon` to `https://spicygov.ai/api/e`
 * (`spicygov-events` Worker -> Cloudflare Workers Analytics Engine `civic_product_events`).
 *
 * Safety & runtime invariants:
 * - Zero Web Workers (archive-heap-browser asserts `workerIsolates === 1`).
 * - Zero cookies, localStorage, sessionStorage, indexedDB, or persistent user IDs.
 * - Strict production origin/path gate (`civictechdc.github.io` + `/congressional-tech`).
 * - Silent fail-safe delivery (never throws, never logs to console).
 * - Defense-in-depth scrubbing of URLs (hostname-only), ZIP codes, emails, phones, SSNs, and street addresses.
 */

export const TELEMETRY_ENDPOINT = 'https://spicygov.ai/api/e';
export const PROD_HOSTNAME = 'civictechdc.github.io';
export const PROD_PATH_PREFIX = '/congressional-tech';

export type TelemetryEventName =
  | 'view_open'
  | 'search'
  | 'result_click'
  | 'action'
  | 'data_perf'
  | 'client_error';

export interface TelemetryEventPayload {
  event: TelemetryEventName;
  surface?: string;
  route_template?: string;
  item_id?: string;
  query_norm?: string;
  engine_path?: string;
  result_kind?: string;
  action_name?: string;
  status?: string;
  search_id?: string;
  filters?: string;
  referrer_kind?: string;
  latency_ms?: number;
  result_count?: number;
  rank?: number;
  bytes?: number;
  http_status?: number;
}

export interface TelemetryLocationLike {
  hostname?: string | null;
  pathname?: string | null;
  search?: string | null;
}

export interface TelemetryDeps {
  endpoint?: string;
  location?: TelemetryLocationLike | null;
  sendBeacon?: ((url: string, data: string) => boolean) | null;
}

export interface TelemetryClient {
  isEnabled(): boolean;
  emit(payload: TelemetryEventPayload): boolean;
  trackViewOpen(params: Omit<TelemetryEventPayload, 'event'>): boolean;
  trackSearch(params: Omit<TelemetryEventPayload, 'event'>): boolean;
  trackResultClick(params: Omit<TelemetryEventPayload, 'event'>): boolean;
  trackAction(params: Omit<TelemetryEventPayload, 'event'>): boolean;
  trackDataPerf(params: Omit<TelemetryEventPayload, 'event'>): boolean;
  trackClientError(params: Omit<TelemetryEventPayload, 'event'>): boolean;
}

const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]+/g;
const URL_IN_TEXT_RE = /https?:\/\/\S+/i;
const STANDALONE_ZIP_RE = /^(\d{3})\d{2}(?:[-\s]\d{4})?$/;
const KEYED_ZIP_RE = /\b(zip(?:code)?[=:\s]+)(\d{3})\d{2}(?:[-\s]?\d{4})?\b/g;
const EMBEDDED_ZIP4_RE = /\b(\d{3})\d{2}-\d{4}\b/g;
const EMAIL_RE = /(?<![a-z0-9._%+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+/g;
const SSN_DASH_RE = /\b\d{3}-\d{2}-\d{4}\b/g;
const SSN_PLAIN_RE = /\b\d{9}\b/g;
const PHONE_RE =
  /(?<!\d)(?:\+?1[-.\s]?)?(?:\([2-9]\d{2}\)[-.\s]?|[2-9]\d{2}[-.\s]?)[2-9]\d{2}[-.\s]?\d{4}(?!\d)/g;
const STREET_ADDR_RE =
  /\b(\d{1,5})((?:\s+[a-z0-9.'-]+){1,4})\s+(st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|ln|lane|ct|court|way|pl|place|pkwy|parkway|cir|circle|ter|terrace|trl|trail)\b\.?/g;
const IPV4_HOST_RE = /^\d+(?:\.\d+){3}$/;
const BARE_SSN_RE = /^(?:\d{9}|\d{3}-\d{2}-\d{4})$/;
const ITEM_EMAIL_RE = /(?<![a-z0-9._%+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+/i;
const ITEM_PHONE_RE =
  /^(?:\+?1[-.\s]?)?(?:\([2-9]\d{2}\)[-.\s]?|[2-9]\d{2}[-.\s]?)[2-9]\d{2}[-.\s]?\d{4}$/;

function trimTrailingDots(value: string): string {
  let end = value.length;
  while (end > 0 && value.charCodeAt(end - 1) === 46) end -= 1;
  return end === value.length ? value : value.slice(0, end);
}

function isIpv6Literal(value: string): boolean {
  const unwrapped =
    value.startsWith('[') && value.endsWith(']') ? value.slice(1, -1) : value;
  if (!unwrapped) return false;
  let colons = 0;
  for (let i = 0; i < unwrapped.length; i += 1) {
    const ch = unwrapped.charCodeAt(i);
    if (ch === 58) {
      colons += 1;
    } else if (
      !(
        (ch >= 48 && ch <= 57) || // 0-9
        (ch >= 65 && ch <= 70) || // A-F
        (ch >= 97 && ch <= 102) || // a-f
        ch === 46 // '.'
      )
    ) {
      return false;
    }
  }
  return colons >= 2;
}

const AMBIGUOUS_STREET_SUFFIXES = new Set(['place', 'court', 'drive', 'way', 'trail']);
const CIVIC_NON_STREET_WORDS = new Set([
  'polling',
  'voting',
  'election',
  'elections',
  'supreme',
  'district',
  'federal',
  'appeals',
  'circuit',
  'tax',
  'bankruptcy',
  'claims',
  'military',
  'municipal',
  'superior',
  'appellate',
  'registration',
  'voter',
  'voters',
  'ballot',
  'paper',
  'audit',
  'budget',
  'rights',
  'reform',
  'bill',
  'act',
  'hearing',
  'hearings',
  'congress',
  'senate',
  'house',
]);

const ESTATE_SIBLING_HOSTS = new Set([
  'spicygov.ai',
  'ddk.spicygov.ai',
  'congress.spicygov.ai',
  'search.spicygov.ai',
  'vote.civictechdc.org',
  'ref.formspec.org',
]);

const SEARCH_REFERER_HOSTS = new Set([
  'bing.com',
  'www.bing.com',
  'duckduckgo.com',
  'search.yahoo.com',
  'search.brave.com',
  'www.ecosia.org',
  'kagi.com',
  'www.perplexity.ai',
  'perplexity.ai',
]);

const SOCIAL_REFERER_HOSTS = new Set([
  'x.com',
  'twitter.com',
  't.co',
  'bsky.app',
  'reddit.com',
  'www.reddit.com',
  'old.reddit.com',
  'linkedin.com',
  'www.linkedin.com',
  'facebook.com',
  'www.facebook.com',
  'l.facebook.com',
  'news.ycombinator.com',
  'mastodon.social',
]);

let fallbackSeq = 0;

/** Monotonic millisecond clock safe in both browser and Node runtimes. */
export function nowMs(): number {
  if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
    return performance.now();
  }
  return Date.now();
}

/** Strict production gate: only civictechdc.github.io under /congressional-tech. */
export function isTelemetryAllowedLocation(loc: TelemetryLocationLike | null | undefined): boolean {
  if (!loc || typeof loc.hostname !== 'string' || typeof loc.pathname !== 'string') return false;
  return (
    loc.hostname === PROD_HOSTNAME &&
    (loc.pathname === PROD_PATH_PREFIX || loc.pathname.startsWith(`${PROD_PATH_PREFIX}/`))
  );
}

/** Extract a safe lowercase hostname from an HTTP(S) URL, rejecting IPs and dropping creds/path/query. */
export function extractUrlHost(raw: string): string {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  let host = '';
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
    host = parsed.hostname.toLowerCase();
  } catch {
    const schemeIdx = trimmed.indexOf('://');
    if (schemeIdx === -1) return '';
    const scheme = trimmed.slice(0, schemeIdx).toLowerCase();
    if (scheme !== 'http' && scheme !== 'https') return '';
    const afterScheme = trimmed.slice(schemeIdx + 3);
    let authorityEnd = afterScheme.length;
    for (let i = 0; i < afterScheme.length; i += 1) {
      const ch = afterScheme.charCodeAt(i);
      if (ch === 47 || ch === 63 || ch === 35) {
        authorityEnd = i;
        break;
      }
    }
    const authority = afterScheme.slice(0, authorityEnd);
    const atIdx = authority.lastIndexOf('@');
    const hostPort = atIdx !== -1 ? authority.slice(atIdx + 1) : authority;
    const colonIdx = hostPort.lastIndexOf(':');
    const portPart = colonIdx !== -1 ? hostPort.slice(colonIdx + 1) : '';
    host = (colonIdx !== -1 && /^\d+$/.test(portPart) ? hostPort.slice(0, colonIdx) : hostPort).toLowerCase();
  }
  if (!host || host.includes(':') || IPV4_HOST_RE.test(host)) return '';
  const cleanHost = trimTrailingDots(host.replace(/[^a-z0-9.-]/g, ''));
  if (
    !cleanHost ||
    cleanHost.startsWith('.') ||
    cleanHost.includes('..') ||
    !/[a-z0-9]/.test(cleanHost) ||
    IPV4_HOST_RE.test(cleanHost)
  ) {
    return '';
  }
  return cleanHost.slice(0, 96);
}

function redactStreetAddress(match: string, _houseNum: string, middleTokens: string, suffix: string): string {
  if (AMBIGUOUS_STREET_SUFFIXES.has(suffix)) {
    const words = middleTokens.trim().split(/\s+/);
    if (words.some(word => CIVIC_NON_STREET_WORDS.has(word))) {
      return match;
    }
  }
  return '[redacted]';
}

/**
 * Defense-in-depth query & filter scrubber.
 * - Reduces any http(s):// URL input to `url:<hostname>` (never paths, query params, tokens, or IPs).
 * - Reduces standalone 5-digit or delimited 9-digit ZIPs to `zip:<3>xx` and scrubs keyed/ZIP+4 values.
 * - Redacts emails, SSNs, phone numbers, and street addresses while preserving civic queries
 *   (`2024 supreme court`, `hr 7866`, `42 u.s.c. 7401`, `2024 polling place`, `118001`).
 * - Caps output at 120 characters.
 */
export function scrubArchiveQuery(raw: string): string {
  if (typeof raw !== 'string') return '';
  let text = raw.replace(CONTROL_CHARS_RE, ' ').trim().replace(/\s+/g, ' ').toLowerCase();
  if (!text) return '';

  const urlMatch = URL_IN_TEXT_RE.exec(text);
  if (urlMatch) {
    const host = extractUrlHost(urlMatch[0]);
    return host ? `url:${host}`.slice(0, 120) : '[redacted]';
  }

  const zipMatch = STANDALONE_ZIP_RE.exec(text);
  if (zipMatch) {
    return `zip:${zipMatch[1]}xx`;
  }

  text = text.replace(KEYED_ZIP_RE, '$1$2xx').replace(EMBEDDED_ZIP4_RE, 'zip:$1xx');
  if (text.includes('@')) {
    text = text.replace(EMAIL_RE, '[redacted]');
  }
  text = text
    .replace(SSN_DASH_RE, '[redacted]')
    .replace(SSN_PLAIN_RE, '[redacted]')
    .replace(PHONE_RE, '[redacted]')
    .replace(STREET_ADDR_RE, redactStreetAddress)
    .replace(/\s+/g, ' ')
    .trim();

  return text.slice(0, 120).trimEnd();
}

/** Generate an ephemeral 12-char alphanumeric correlation ID linking `search` and `result_click`. */
export function newSearchId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
      const bytes = new Uint8Array(6);
      crypto.getRandomValues(bytes);
      let hex = '';
      for (const byte of bytes) hex += byte.toString(16).padStart(2, '0');
      return hex;
    }
  } catch {
    // Fallback below when Web Crypto is unavailable.
  }
  fallbackSeq = (fallbackSeq + 1) % 1679616;
  const rand = Math.random().toString(36).slice(2, 10).padEnd(8, '0');
  return `${rand}${fallbackSeq.toString(36).padStart(4, '0')}`.slice(0, 12);
}

/** Classify whether an outbound host belongs to a sibling Civic Tech DC / SpicyGov web property. */
export function isEstateCrossSiteHost(host: string): boolean {
  const clean = trimTrailingDots(String(host ?? '').trim().toLowerCase());
  if (!clean) return false;
  return ESTATE_SIBLING_HOSTS.has(clean) || /^spicyengine\./.test(clean);
}

/** Classify an outbound URL into `cross_site` or `outbound_source` with hostname-only item_id. */
export function classifyOutboundTarget(
  url: string,
): { action_name: 'cross_site' | 'outbound_source'; host: string } | null {
  const host = extractUrlHost(url);
  if (!host) return null;
  return {
    action_name: isEstateCrossSiteHost(host) ? 'cross_site' : 'outbound_source',
    host,
  };
}

/** Classify `document.referrer` into a coarse, low-cardinality referrer category (never full URLs). */
export function classifyReferrer(rawReferrer?: string): string {
  const input =
    typeof rawReferrer === 'string'
      ? rawReferrer
      : typeof document !== 'undefined' && typeof document.referrer === 'string'
        ? document.referrer
        : '';
  const trimmed = input.trim();
  if (!trimmed) return 'direct';
  const host = extractUrlHost(trimmed);
  if (!host) return 'external';
  if (host === PROD_HOSTNAME) return 'internal';
  if (ESTATE_SIBLING_HOSTS.has(host)) return `estate:${host}`.slice(0, 64);
  if (host === 'github.com' || host.endsWith('.github.com')) return 'github';
  if (SEARCH_REFERER_HOSTS.has(host) || /(?:^|\.)google\.[a-z.]+$/.test(host)) return 'search';
  if (SOCIAL_REFERER_HOSTS.has(host)) return 'social';
  if (host.endsWith('.gov') || host.endsWith('.mil')) return 'gov';
  return 'external';
}

/** Extract a safe bounded HTTP status integer (0..999) from an error or message, or 0 if absent. */
export function extractHttpStatus(error: unknown): number {
  if (error && typeof error === 'object') {
    const status = (error as { status?: unknown; httpStatus?: unknown }).status ??
      (error as { httpStatus?: unknown }).httpStatus;
    if (typeof status === 'number' && Number.isFinite(status) && status >= 100 && status <= 599) {
      return Math.trunc(status);
    }
  }
  const message = error instanceof Error ? error.message : typeof error === 'string' ? error : '';
  const match = /\bHTTP\s+([1-5]\d{2})\b/i.exec(message);
  return match ? Number(match[1]) : 0;
}

/** Classify client errors into a bounded status slug (never shipping raw error messages/URLs). */
export function classifyErrorStatus(error: unknown): string {
  if (extractHttpStatus(error) > 0) return 'http_error';
  const name = error instanceof Error ? error.name : '';
  const msg = (error instanceof Error ? error.message : typeof error === 'string' ? error : '').toLowerCase();
  if (name === 'TimeoutError' || msg.includes('timeout') || msg.includes('timed out')) return 'timeout';
  if (msg.includes('release changed') || msg.includes('different archive release')) return 'release_changed';
  if (msg.includes('stopped loading')) return 'worker_error';
  if (
    name === 'TypeError' ||
    msg.includes('failed to fetch') ||
    msg.includes('network') ||
    msg.includes('cors') ||
    msg.includes('unavailable')
  ) {
    return 'network_error';
  }
  return 'error';
}

/** Derive a safe route template from the current browser location without leaking query params. */
export function currentArchiveRouteTemplate(loc?: TelemetryLocationLike | null): string {
  const target = loc !== undefined ? loc : typeof window !== 'undefined' ? window.location : null;
  const pathname = typeof target?.pathname === 'string' ? target.pathname : '';
  if (pathname.includes('/archive/search')) return '/archive/search';
  const search = typeof target?.search === 'string' ? target.search : '';
  if (search) {
    try {
      const q = new URLSearchParams(search);
      if (q.get('key')) return '/archive/document';
      const tab = (q.get('tab') || 'documents').toLowerCase();
      if (tab === 'hearings' && (q.get('hearing') || q.get('meeting') || q.get('event_id'))) return '/archive/hearing';
      if (tab === 'committees' && (q.get('committee') || q.get('committee_key'))) return '/archive/committee';
      if (tab === 'witnesses' && (q.get('person') || q.get('person_key') || q.get('witness') || q.get('witness_key'))) {
        return '/archive/witness';
      }
      if (tab === 'organizations' && (q.get('org') || q.get('org_id') || q.get('organization'))) {
        return '/archive/organization';
      }
      if (tab === 'members' && (q.get('member') || q.get('bioguide_id'))) return '/archive/member';
      if (tab === 'subjects' && (q.get('subject') || q.get('bill') || q.get('nomination') || q.get('measure'))) {
        return '/archive/subject';
      }
      if (['documents', 'hearings', 'committees', 'witnesses', 'organizations', 'members', 'subjects', 'accountability'].includes(tab)) {
        return `/archive/${tab}`;
      }
    } catch {
      // Fall through to default route template.
    }
  }
  return '/archive';
}

function cleanText(raw: string | undefined, maxLen: number): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const cleaned = raw.replace(CONTROL_CHARS_RE, ' ').trim().replace(/\s+/g, ' ').slice(0, maxLen).trimEnd();
  return cleaned || undefined;
}

function cleanRouteTemplate(raw: string | undefined): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const trimmed = raw.replace(CONTROL_CHARS_RE, '').trim();
  if (!trimmed) return undefined;
  const queryIdx = trimmed.indexOf('?');
  const hashIdx = trimmed.indexOf('#');
  const cut =
    queryIdx !== -1 && hashIdx !== -1
      ? Math.min(queryIdx, hashIdx)
      : queryIdx !== -1
        ? queryIdx
        : hashIdx;
  const safe = (cut !== -1 ? trimmed.slice(0, cut) : trimmed).slice(0, 96);
  return safe || undefined;
}

function cleanSearchId(raw: string | undefined): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const safe = raw.replace(/[^A-Za-z0-9-]/g, '').slice(0, 16);
  return safe || undefined;
}

function cleanNonNegativeNumber(value: number | undefined): number | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return undefined;
  return Math.round(value);
}

function cleanNonNegativeInt(value: number | undefined, max = Number.MAX_SAFE_INTEGER): number | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return undefined;
  return Math.min(Math.trunc(value), max);
}

function cleanItemId(raw: string | undefined): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const normalized = raw.replace(CONTROL_CHARS_RE, ' ').trim().replace(/\s+/g, ' ');
  if (!normalized) return undefined;
  const urlMatch = URL_IN_TEXT_RE.exec(normalized);
  if (urlMatch) {
    return extractUrlHost(urlMatch[0]) || undefined;
  }
  if (
    IPV4_HOST_RE.test(normalized) ||
    isIpv6Literal(normalized) ||
    BARE_SSN_RE.test(normalized) ||
    ITEM_PHONE_RE.test(normalized) ||
    ITEM_EMAIL_RE.test(normalized)
  ) {
    return undefined;
  }
  const capped = normalized.slice(0, 96).trimEnd();
  return capped || undefined;
}

function sanitizePayload(payload: TelemetryEventPayload): TelemetryEventPayload {
  const out: TelemetryEventPayload = { event: payload.event };
  const surface = cleanText(payload.surface, 48);
  if (surface) out.surface = surface;
  const routeTemplate = cleanRouteTemplate(payload.route_template);
  if (routeTemplate) out.route_template = routeTemplate;
  const itemId = cleanItemId(payload.item_id);
  if (itemId) out.item_id = itemId;
  if (payload.event === 'search' && typeof payload.query_norm === 'string') {
    const queryNorm = scrubArchiveQuery(payload.query_norm);
    if (queryNorm) out.query_norm = queryNorm;
  }
  const enginePath = cleanText(payload.engine_path, 40);
  if (enginePath) out.engine_path = enginePath;
  const resultKind = cleanText(payload.result_kind, 32);
  if (resultKind) out.result_kind = resultKind;
  const actionName = cleanText(payload.action_name, 40);
  if (actionName) out.action_name = actionName;
  const status = cleanText(payload.status, 32);
  if (status) out.status = status;
  const searchId = cleanSearchId(payload.search_id);
  if (searchId) out.search_id = searchId;
  if (typeof payload.filters === 'string') {
    const filters = scrubArchiveQuery(payload.filters);
    if (filters) out.filters = filters;
  }
  const referrerKind = cleanText(payload.referrer_kind, 64);
  if (referrerKind) out.referrer_kind = referrerKind;

  const latencyMs = cleanNonNegativeNumber(payload.latency_ms);
  if (latencyMs !== undefined) out.latency_ms = latencyMs;
  if (payload.event === 'search' || payload.event === 'action') {
    const resultCount = cleanNonNegativeInt(payload.result_count);
    if (resultCount !== undefined) out.result_count = resultCount;
  }
  const rank = cleanNonNegativeInt(payload.rank);
  if (rank !== undefined && rank > 0) out.rank = rank;
  const bytes = cleanNonNegativeNumber(payload.bytes);
  if (bytes !== undefined && bytes > 0) out.bytes = bytes;
  const httpStatus = cleanNonNegativeInt(payload.http_status, 999);
  if (httpStatus !== undefined && httpStatus > 0) out.http_status = httpStatus;

  return out;
}

/** Create a DI-friendly main-thread telemetry client. */
export function createTelemetry(deps: TelemetryDeps = {}): TelemetryClient {
  const endpoint = deps.endpoint ?? TELEMETRY_ENDPOINT;
  const hasLocationOverride = Object.prototype.hasOwnProperty.call(deps, 'location');
  const hasBeaconOverride = Object.prototype.hasOwnProperty.call(deps, 'sendBeacon');

  function getLocation(): TelemetryLocationLike | null {
    if (hasLocationOverride) return deps.location ?? null;
    if (typeof window === 'undefined' || !window.location) return null;
    return window.location;
  }

  function getSendBeacon(): ((url: string, data: string) => boolean) | null {
    if (hasBeaconOverride) return typeof deps.sendBeacon === 'function' ? deps.sendBeacon : null;
    if (typeof navigator === 'undefined' || typeof navigator.sendBeacon !== 'function') return null;
    return (url: string, data: string) => navigator.sendBeacon(url, data);
  }

  function isEnabled(): boolean {
    return isTelemetryAllowedLocation(getLocation()) && getSendBeacon() !== null;
  }

  function emit(payload: TelemetryEventPayload): boolean {
    const beacon = getSendBeacon();
    if (!isTelemetryAllowedLocation(getLocation()) || !beacon) return false;
    try {
      const clean = sanitizePayload(payload);
      return Boolean(beacon(endpoint, JSON.stringify(clean)));
    } catch {
      return false;
    }
  }

  return {
    isEnabled,
    emit,
    trackViewOpen: params => emit({ ...params, event: 'view_open' }),
    trackSearch: params => emit({ ...params, event: 'search' }),
    trackResultClick: params => emit({ ...params, event: 'result_click' }),
    trackAction: params => emit({ ...params, event: 'action' }),
    trackDataPerf: params => emit({ ...params, event: 'data_perf' }),
    trackClientError: params => emit({ ...params, event: 'client_error' }),
  };
}

const defaultTelemetry = createTelemetry();

export const trackViewOpen: TelemetryClient['trackViewOpen'] = params => defaultTelemetry.trackViewOpen(params);
export const trackSearch: TelemetryClient['trackSearch'] = params => defaultTelemetry.trackSearch(params);
export const trackResultClick: TelemetryClient['trackResultClick'] = params => defaultTelemetry.trackResultClick(params);
export const trackAction: TelemetryClient['trackAction'] = params => defaultTelemetry.trackAction(params);
export const trackDataPerf: TelemetryClient['trackDataPerf'] = params => defaultTelemetry.trackDataPerf(params);
export const trackClientError: TelemetryClient['trackClientError'] = params => defaultTelemetry.trackClientError(params);

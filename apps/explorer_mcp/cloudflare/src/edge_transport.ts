/**
 * Shared R2-Range transport, strict JSON, hashing, and hard edge bounds for
 * Congressional Explorer's Tier-2 Cloudflare Worker runtime.
 *
 * ZERO paid quota: no Workers AI binding, no external REST APIs, native R2
 * binding `.get(key, { range })` only.
 */

export const MAX_SUBREQUESTS = 45;
export const MAX_ISOLATE_MEMORY_BYTES = 64 * 1024 * 1024;
export const MAX_RANGE_BYTES = 16 * 1024 * 1024;
export const MAX_BRIDGE_BYTES = 2 * 1024 * 1024;
export const MAX_HUB_DEGREE = 64;
export const MAX_PATHS_HOPS = 6;
export const MAX_PATHS_FRONTIER = 32;
export const MAX_GRAPH_LIMIT = 100;
export const MAX_RESOLVE_LIMIT = 50;
export const MAX_SEARCH_LIMIT = 25;

export const EDGE_SOURCE_HEADER = "X-Congress-Edge-Source";
export const EDGE_FALLBACK_REASON_HEADER = "X-Congress-Edge-Fallback-Reason";
export const EDGE_RELEASE_HEADER = "X-Congress-Release-Id";
export const EDGE_SUBREQUESTS_HEADER = "X-Congress-Subrequests";
export const EDGE_MEMORY_HEADER = "X-Congress-Memory-Bytes";

const RELEASE_ID_RE = /^[0-9a-f]{64}$/;
const STRONG_ETAG_RE = /^"[^"]+"$/;
const FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);
const UTF8_ENCODER = new TextEncoder();
const UTF8_DECODER_FATAL = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false });

// Complete Unicode 15.1.0 casefold delta subset matching Python `str.casefold()` for
// ASCII/Latin/Greek/German sharp-s exact-key parity (`exact_fsek2_shards.mjs`).
const CASEFOLD_MAP = new Map<string, string>([
  ["\u00b5", "\u03bc"], ["\u00df", "ss"], ["\u0149", "\u02bcn"], ["\u017f", "s"],
  ["\u03c2", "\u03c3"], ["\u1e9e", "ss"], ["\ufb00", "ff"], ["\ufb01", "fi"],
  ["\ufb02", "fl"], ["\ufb03", "ffi"], ["\ufb04", "ffl"], ["\ufb05", "st"], ["\ufb06", "st"],
]);

export class EdgeHttpError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "EdgeHttpError";
  }
}

export class MissingEdgeObjectError extends Error {
  constructor(readonly key: string) {
    super(`Missing edge R2 object: ${key}`);
    this.name = "MissingEdgeObjectError";
  }
}

export class EdgeBudgetError extends EdgeHttpError {
  constructor(code: string, message: string) {
    super(503, code, message);
    this.name = "EdgeBudgetError";
  }
}

export class EdgeBadRequestError extends EdgeHttpError {
  constructor(code: string, message: string) {
    super(400, code, message);
    this.name = "EdgeBadRequestError";
  }
}

export class EdgeDisclosureError extends EdgeHttpError {
  constructor(message: string) {
    super(403, "disclosure_refused", message);
    this.name = "EdgeDisclosureError";
  }
}

export class EdgeReleaseMismatchError extends EdgeHttpError {
  constructor(message: string) {
    super(409, "release_mismatch", message);
    this.name = "EdgeReleaseMismatchError";
  }
}

export class EdgeIntegrityError extends EdgeHttpError {
  constructor(message: string) {
    super(503, "edge_integrity_error", message);
    this.name = "EdgeIntegrityError";
  }
}

export interface ByteRange {
  readonly start: number;
  readonly end: number;
}

export interface EdgeTransportOptions {
  readonly maxSubrequests?: number;
  readonly maxMemoryBytes?: number;
  readonly maxRangeBytes?: number;
  readonly maxBridgeBytes?: number;
}

const CRC32C_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let i = 0; i < 256; i += 1) {
    let c = i;
    for (let k = 0; k < 8; k += 1) {
      c = (c & 1) !== 0 ? (0x82f63b78 ^ (c >>> 1)) : (c >>> 1);
    }
    table[i] = c >>> 0;
  }
  return table;
})();

/** Unsigned 32-bit Castagnoli CRC-32C (`crc32c("123456789") === 0xe3069283`). */
export function crc32c(bytes: Uint8Array, init = 0): number {
  let crc = ((init >>> 0) ^ 0xffffffff) >>> 0;
  for (let i = 0; i < bytes.byteLength; i += 1) {
    crc = CRC32C_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

export function bytesToHex(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.byteLength; i += 1) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const copy = new Uint8Array(bytes);
  const digest = await crypto.subtle.digest("SHA-256", copy);
  return bytesToHex(new Uint8Array(digest));
}

export function decodeUtf8Strict(bytes: Uint8Array, label: string): string {
  try {
    return UTF8_DECODER_FATAL.decode(bytes);
  } catch {
    throw new EdgeIntegrityError(`Invalid UTF-8 in ${label}`);
  }
}

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** Reject duplicate object keys, prototype-pollution keys, and non-finite JSON tokens. */
export function parseStrictJson(text: string, label: string): unknown {
  scanDuplicateJsonKeys(text, label);
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new EdgeBadRequestError("invalid_json", `Invalid JSON in ${label}`);
  }
  assertNoForbiddenKeysDeep(parsed, label);
  return parsed;
}

function assertNoForbiddenKeysDeep(value: unknown, label: string): void {
  if (Array.isArray(value)) {
    for (const item of value) assertNoForbiddenKeysDeep(item, label);
    return;
  }
  if (!isPlainObject(value)) return;
  for (const key of Object.keys(value)) {
    if (FORBIDDEN_KEYS.has(key)) {
      throw new EdgeBadRequestError("forbidden_json_key", `Forbidden key '${key}' in ${label}`);
    }
    assertNoForbiddenKeysDeep(value[key], label);
  }
}

function scanDuplicateJsonKeys(text: string, label: string): void {
  const stack: Array<Set<string> | null> = [];
  let i = 0;
  const n = text.length;
  let expectingKey = false;
  while (i < n) {
    const ch = text[i];
    if (ch === " " || ch === "\t" || ch === "\r" || ch === "\n") {
      i += 1;
      continue;
    }
    if (ch === "{") {
      stack.push(new Set<string>());
      expectingKey = true;
      i += 1;
      continue;
    }
    if (ch === "[") {
      stack.push(null);
      expectingKey = false;
      i += 1;
      continue;
    }
    if (ch === "}" || ch === "]") {
      stack.pop();
      expectingKey = false;
      i += 1;
      continue;
    }
    if (ch === ",") {
      expectingKey = stack.length > 0 && stack[stack.length - 1] !== null;
      i += 1;
      continue;
    }
    if (ch === ":") {
      expectingKey = false;
      i += 1;
      continue;
    }
    if (ch === '"') {
      const start = i;
      i += 1;
      while (i < n) {
        if (text[i] === "\\") {
          i += 2;
          continue;
        }
        if (text[i] === '"') {
          i += 1;
          break;
        }
        i += 1;
      }
      if (expectingKey && stack.length > 0) {
        const keys = stack[stack.length - 1];
        if (keys !== null) {
          let key: string;
          try {
            key = JSON.parse(text.slice(start, i)) as string;
          } catch {
            throw new EdgeBadRequestError("invalid_json", `Invalid JSON key in ${label}`);
          }
          if (FORBIDDEN_KEYS.has(key)) {
            throw new EdgeBadRequestError("forbidden_json_key", `Forbidden key '${key}' in ${label}`);
          }
          if (keys.has(key)) {
            throw new EdgeBadRequestError("duplicate_json_key", `Duplicate JSON key '${key}' in ${label}`);
          }
          keys.add(key);
        }
      }
      continue;
    }
    i += 1;
  }
}

export function compactExactKey(text: string): string {
  const nfkc = String(text ?? "").normalize("NFKC");
  let folded = "";
  for (const ch of nfkc) {
    const mapped = CASEFOLD_MAP.get(ch);
    if (mapped !== undefined) {
      folded += mapped;
      continue;
    }
    const cp = ch.codePointAt(0) ?? 0;
    if (cp >= 0x13a0 && cp <= 0x13f5) folded += ch;
    else if (cp >= 0x13f8 && cp <= 0x13fd) folded += String.fromCodePoint(cp - 8);
    else if (cp >= 0xab70 && cp <= 0xabbf) folded += String.fromCodePoint(cp - 0x97d0);
    else folded += ch.toLowerCase();
  }
  return folded.replace(/[^\p{L}\p{N}]+/gu, "");
}

export async function exactKeyShardId(compactKey: string, shardCount: number): Promise<number> {
  if (
    !Number.isSafeInteger(shardCount) ||
    shardCount < 1 ||
    shardCount > 65_536 ||
    (shardCount & (shardCount - 1)) !== 0
  ) {
    throw new EdgeIntegrityError(`Invalid exact-key shardCount=${String(shardCount)}`);
  }
  const digest = await crypto.subtle.digest("SHA-256", UTF8_ENCODER.encode(compactKey));
  const dv = new DataView(digest);
  return dv.getUint32(0, false) % shardCount;
}

/** Merge sorted byte ranges while respecting strict `maxBridgeBytes` and `maxRangeBytes`. */
export function coalesceRanges(
  ranges: readonly ByteRange[],
  options: { maxBridgeBytes?: number; maxRangeBytes?: number } = {},
): ByteRange[] {
  const maxBridge = options.maxBridgeBytes ?? MAX_BRIDGE_BYTES;
  const maxRange = options.maxRangeBytes ?? MAX_RANGE_BYTES;
  if (maxBridge > MAX_BRIDGE_BYTES) {
    throw new EdgeBudgetError("bridge_cap_exceeded", `maxBridgeBytes=${maxBridge} exceeds ${MAX_BRIDGE_BYTES}`);
  }
  if (maxRange > MAX_RANGE_BYTES) {
    throw new EdgeBudgetError("range_cap_exceeded", `maxRangeBytes=${maxRange} exceeds ${MAX_RANGE_BYTES}`);
  }
  const clean = ranges
    .filter((r) => Number.isSafeInteger(r.start) && Number.isSafeInteger(r.end) && r.start >= 0 && r.end > r.start)
    .map((r) => ({ start: r.start, end: r.end }))
    .sort((a, b) => a.start - b.start || a.end - b.end);
  if (clean.length === 0) return [];
  const merged: Array<{ start: number; end: number }> = [clean[0]];
  for (let i = 1; i < clean.length; i += 1) {
    const prev = merged[merged.length - 1];
    const next = clean[i];
    const span = Math.max(prev.end, next.end) - prev.start;
    const gap = Math.max(0, next.start - prev.end);
    if (gap <= maxBridge && span <= maxRange) {
      prev.end = Math.max(prev.end, next.end);
    } else {
      merged.push(next);
    }
  }
  for (const r of merged) {
    if (r.end - r.start > maxRange) {
      throw new EdgeBudgetError("range_cap_exceeded", `Range length ${r.end - r.start} exceeds ${maxRange} B`);
    }
  }
  return merged;
}

export function assertSafeRelativeKey(raw: string, label: string): string {
  if (
    typeof raw !== "string" ||
    !raw ||
    raw.startsWith("/") ||
    raw.endsWith("/") ||
    raw.includes("\\") ||
    raw.includes("\0") ||
    raw.includes("://") ||
    raw.split("/").some((seg) => !seg || seg === "." || seg === "..")
  ) {
    throw new EdgeIntegrityError(`Unsafe R2 asset path in ${label}`);
  }
  return raw;
}

export function assertValidReleaseId(releaseId: string | null): string {
  if (!releaseId || !RELEASE_ID_RE.test(releaseId)) {
    throw new EdgeIntegrityError("Selected archive publication has no valid 64-hex release_id");
  }
  return releaseId;
}

export function assertReleaseIdMatches(requested: unknown, selectedReleaseId: string): boolean {
  if (requested === undefined || requested === null) return false;
  if (typeof requested !== "string" || !RELEASE_ID_RE.test(requested)) {
    throw new EdgeBadRequestError("invalid_release_id", "release_id must be a 64-character lowercase hex digest");
  }
  if (requested !== selectedReleaseId) {
    throw new EdgeReleaseMismatchError(
      `Requested release_id ${requested} does not match active release ${selectedReleaseId}`,
    );
  }
  return true;
}

export function releasePinnedHeaders(
  releaseId: string,
  etagSeed: string,
  pinnedByCaller: boolean,
  stats: { subrequests: number; memoryBytes: number },
): Headers {
  const etag = STRONG_ETAG_RE.test(etagSeed) ? etagSeed : `"${releaseId}:${etagSeed}"`;
  return new Headers({
    "Cache-Control": pinnedByCaller ? "public, max-age=300, immutable" : "public, max-age=60, must-revalidate",
    ETag: etag,
    [EDGE_SOURCE_HEADER]: "r2-range",
    [EDGE_RELEASE_HEADER]: releaseId,
    [EDGE_SUBREQUESTS_HEADER]: String(stats.subrequests),
    [EDGE_MEMORY_HEADER]: String(stats.memoryBytes),
  });
}

/** Minimal R2 bucket contract (compatible with Cloudflare `R2Bucket` and test fakes). */
export interface EdgeR2BucketLike {
  get(key: string, options?: { range?: { offset: number; length: number } }): Promise<{
    arrayBuffer(): Promise<ArrayBuffer>;
    readonly size?: number;
    readonly etag?: string;
    readonly httpMetadata?: { readonly contentEncoding?: string };
  } | null>;
}

/**
 * Request-scoped R2-Range transport enforcing strict edge ceilings:
 *   - `subrequests <= 45`
 *   - `memoryBytes <= 64 MiB`
 *   - `maxRangeBytes <= 16 MiB`
 *   - `maxBridgeBytes <= 2 MiB`
 *   - identity `Content-Encoding` only
 */
export class EdgeR2Transport {
  readonly maxSubrequests: number;
  readonly maxMemoryBytes: number;
  readonly maxRangeBytes: number;
  readonly maxBridgeBytes: number;
  subrequests = 0;
  memoryBytes = 0;
  rangeGets = 0;
  private readonly pinnedEtags = new Map<string, string>();

  constructor(
    private readonly bucket: EdgeR2BucketLike,
    options: EdgeTransportOptions = {},
  ) {
    this.maxSubrequests = options.maxSubrequests ?? MAX_SUBREQUESTS;
    this.maxMemoryBytes = options.maxMemoryBytes ?? MAX_ISOLATE_MEMORY_BYTES;
    this.maxRangeBytes = options.maxRangeBytes ?? MAX_RANGE_BYTES;
    this.maxBridgeBytes = options.maxBridgeBytes ?? MAX_BRIDGE_BYTES;
    if (this.maxSubrequests > MAX_SUBREQUESTS || this.maxSubrequests < 1) {
      throw new EdgeBudgetError("subrequest_cap_exceeded", `maxSubrequests must be in 1..=${MAX_SUBREQUESTS}`);
    }
    if (this.maxMemoryBytes > MAX_ISOLATE_MEMORY_BYTES || this.maxMemoryBytes < 1024) {
      throw new EdgeBudgetError("memory_cap_exceeded", `maxMemoryBytes must be in 1024..=${MAX_ISOLATE_MEMORY_BYTES}`);
    }
    if (this.maxRangeBytes > MAX_RANGE_BYTES || this.maxRangeBytes < 1) {
      throw new EdgeBudgetError("range_cap_exceeded", `maxRangeBytes must be in 1..=${MAX_RANGE_BYTES}`);
    }
    if (this.maxBridgeBytes > MAX_BRIDGE_BYTES || this.maxBridgeBytes < 0) {
      throw new EdgeBudgetError("bridge_cap_exceeded", `maxBridgeBytes must be in 0..=${MAX_BRIDGE_BYTES}`);
    }
  }

  private chargeSubrequest(label: string): void {
    if (this.subrequests >= this.maxSubrequests) {
      throw new EdgeBudgetError(
        "subrequest_budget_exhausted",
        `Exceeded ${this.maxSubrequests} subrequests before ${label}`,
      );
    }
    this.subrequests += 1;
  }

  private chargeMemory(bytes: number, label: string): void {
    if (this.memoryBytes + bytes > this.maxMemoryBytes) {
      throw new EdgeBudgetError(
        "isolate_memory_budget_exceeded",
        `Reading ${bytes} B for ${label} would exceed ${this.maxMemoryBytes} B isolate memory guard`,
      );
    }
    this.memoryBytes += bytes;
  }

  private validateObjectMeta(
    key: string,
    obj: { readonly etag?: string; readonly httpMetadata?: { readonly contentEncoding?: string } },
  ): string | null {
    const enc = obj.httpMetadata?.contentEncoding;
    if (typeof enc === "string" && enc.trim() !== "" && enc.trim().toLowerCase() !== "identity") {
      throw new EdgeIntegrityError(`R2 object '${key}' has non-identity Content-Encoding='${enc}'`);
    }
    const rawEtag = obj.etag?.trim();
    if (!rawEtag) return null;
    if (/^W\//i.test(rawEtag)) {
      throw new EdgeIntegrityError(`R2 object '${key}' returned a weak ETag '${rawEtag}'`);
    }
    const normalized = rawEtag.startsWith('"') && rawEtag.endsWith('"') ? rawEtag : `"${rawEtag}"`;
    const pinned = this.pinnedEtags.get(key);
    if (pinned && pinned !== normalized) {
      throw new EdgeIntegrityError(`R2 object '${key}' ETag changed mid-request (${pinned} -> ${normalized})`);
    }
    this.pinnedEtags.set(key, normalized);
    return normalized;
  }

  async getWholeBytes(key: string): Promise<{ bytes: Uint8Array; etag: string | null }> {
    this.chargeSubrequest(`GET ${key}`);
    const obj = await this.bucket.get(key);
    if (!obj) throw new MissingEdgeObjectError(key);
    if (typeof obj.size === "number") {
      if (obj.size > this.maxRangeBytes) {
        throw new EdgeBudgetError("range_cap_exceeded", `Whole GET '${key}' (${obj.size} B) exceeds ${this.maxRangeBytes} B`);
      }
      if (this.memoryBytes + obj.size > this.maxMemoryBytes) {
        throw new EdgeBudgetError("isolate_memory_budget_exceeded", `Whole GET '${key}' (${obj.size} B) exceeds memory guard`);
      }
    }
    const etag = this.validateObjectMeta(key, obj);
    const bytes = new Uint8Array(await obj.arrayBuffer());
    if (bytes.byteLength > this.maxRangeBytes) {
      throw new EdgeBudgetError("range_cap_exceeded", `Whole GET '${key}' (${bytes.byteLength} B) exceeds ${this.maxRangeBytes} B`);
    }
    this.chargeMemory(bytes.byteLength, key);
    return { bytes, etag };
  }

  async getRangeBytes(
    key: string,
    offset: number,
    length: number,
  ): Promise<{ bytes: Uint8Array; totalSize: number | null; etag: string | null }> {
    if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(length) || length <= 0) {
      throw new EdgeIntegrityError(`Invalid Range [${offset}, +${length}) for '${key}'`);
    }
    if (length > this.maxRangeBytes) {
      throw new EdgeBudgetError(
        "range_cap_exceeded",
        `Range GET '${key}' (${length} B) exceeds maxRangeBytes=${this.maxRangeBytes}`,
      );
    }
    if (this.memoryBytes + length > this.maxMemoryBytes) {
      throw new EdgeBudgetError(
        "isolate_memory_budget_exceeded",
        `Range GET '${key}' (${length} B) exceeds maxMemoryBytes=${this.maxMemoryBytes}`,
      );
    }
    this.chargeSubrequest(`RANGE ${key}[${offset}..${offset + length})`);
    this.rangeGets += 1;
    const obj = await this.bucket.get(key, { range: { offset, length } });
    if (!obj) throw new MissingEdgeObjectError(key);
    const etag = this.validateObjectMeta(key, obj);
    const bytes = new Uint8Array(await obj.arrayBuffer());
    if (bytes.byteLength > length) {
      throw new EdgeIntegrityError(`Range GET '${key}' returned ${bytes.byteLength} B > requested ${length} B`);
    }
    this.chargeMemory(bytes.byteLength, `${key}[${offset}..${offset + length})`);
    return { bytes, totalSize: typeof obj.size === "number" ? obj.size : null, etag };
  }

  async getJson(key: string): Promise<{ value: Record<string, unknown>; etag: string | null }> {
    const { bytes, etag } = await this.getWholeBytes(key);
    const parsed = parseStrictJson(decodeUtf8Strict(bytes, key), key);
    if (!isPlainObject(parsed)) {
      throw new EdgeIntegrityError(`Expected JSON object in '${key}'`);
    }
    return { value: parsed, etag };
  }
}

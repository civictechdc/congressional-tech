/**
 * `$0` lexical `FSHI0001` R2-Range reader for `ct_metadata` (`497k` rows).
 *
 * ZERO paid quota: paid Workers AI embeddings / semantic / hybrid vector queries
 * are explicitly rejected with HTTP 400 (`semantic_search_disabled`).
 */

import {
  EdgeBadRequestError,
  EdgeDisclosureError,
  EdgeIntegrityError,
  EdgeR2Transport,
  EdgeReleaseMismatchError,
  MAX_SEARCH_LIMIT,
  assertSafeRelativeKey,
  crc32c,
  decodeUtf8Strict,
  isPlainObject,
  parseStrictJson,
} from "./edge_transport.ts";

const FSHI_MAGIC = "FSHI0001";
const C2HB_HEADER_SIZE = 16;
const C2HB_SLOT_SIZE = 14;
const C2HB_EXT_PTR_FLAG = 0x8000;
const C2HB_OFFSET_MASK = 0x7fff;
const SIP_MASK64 = 0xffffffffffffffffn;
const FSHI_SIP_V0 = 0x736f6d6570736575n;
const FSHI_SIP_V1 = 0x646f72616e646f6dn;
const FSHI_H1_KEY_MIX = 0x9e3779b97f4a7c15n;
const FSHI_H2_KEY_MIX = 0xbf58476d1ce4e5b9n;
const U64_HEX_RE = /^0x[0-9a-fA-F]{16}$/;
const UTF8_ENCODER = new TextEncoder();
const TOKEN_RE = /[\p{L}\p{N}]+/gu;

function rotl64(x: bigint, b: bigint): bigint {
  return ((x << b) | (x >> (64n - b))) & SIP_MASK64;
}

export function siphash24_64(k0: bigint, k1: bigint, bytes: Uint8Array): bigint {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let v0 = (0x736f6d6570736575n ^ k0) & SIP_MASK64;
  let v1 = (0x646f72616e646f6dn ^ k1) & SIP_MASK64;
  let v2 = (0x6c7967656e657261n ^ k0) & SIP_MASK64;
  let v3 = (0x7465646279746573n ^ k1) & SIP_MASK64;
  const round = () => {
    v0 = (v0 + v1) & SIP_MASK64;
    v1 = rotl64(v1, 13n) ^ v0;
    v0 = rotl64(v0, 32n);
    v2 = (v2 + v3) & SIP_MASK64;
    v3 = rotl64(v3, 16n) ^ v2;
    v0 = (v0 + v3) & SIP_MASK64;
    v3 = rotl64(v3, 21n) ^ v0;
    v2 = (v2 + v1) & SIP_MASK64;
    v1 = rotl64(v1, 17n) ^ v2;
    v2 = rotl64(v2, 32n);
  };
  const n = bytes.byteLength;
  const n8 = n - (n % 8);
  for (let off = 0; off < n8; off += 8) {
    const m = BigInt(view.getUint32(off, true)) | (BigInt(view.getUint32(off + 4, true)) << 32n);
    v3 ^= m;
    round();
    round();
    v0 ^= m;
  }
  let last = BigInt(n & 0xff) << 56n;
  for (let i = n - 1; i >= n8; i -= 1) {
    last |= BigInt(bytes[i]) << BigInt((i - n8) * 8);
  }
  v3 ^= last;
  round();
  round();
  v0 ^= last;
  v2 ^= 0xffn;
  round();
  round();
  round();
  round();
  return (v0 ^ v1 ^ v2 ^ v3) & SIP_MASK64;
}

function splitmix64(x: bigint): bigint {
  let v = (x + 0x9e3779b97f4a7c15n) & SIP_MASK64;
  v = ((v ^ (v >> 30n)) * 0xbf58476d1ce4e5b9n) & SIP_MASK64;
  v = ((v ^ (v >> 27n)) * 0x94d049bb133111ebn) & SIP_MASK64;
  return (v ^ (v >> 31n)) & SIP_MASK64;
}

export function deriveFshiKeys(seed: bigint): { k0: bigint; k1: bigint } {
  const s = seed & SIP_MASK64;
  return { k0: (s ^ FSHI_SIP_V0) & SIP_MASK64, k1: (splitmix64(s) ^ FSHI_SIP_V1) & SIP_MASK64 };
}

export function hashFshiTerm(seed: bigint, term: string, numBuckets: number): { fp64: bigint; b1: number; b2: number } {
  const bytes = UTF8_ENCODER.encode(term);
  const { k0, k1 } = deriveFshiKeys(seed);
  const rawFp = siphash24_64(k0, k1, bytes);
  const fp64 = rawFp === 0n ? 1n : rawFp;
  const nb = BigInt(numBuckets);
  const h1 = siphash24_64(k0 ^ 1n, k1 ^ FSHI_H1_KEY_MIX, bytes);
  const b1 = h1 % nb;
  if (numBuckets <= 1) return { fp64, b1: Number(b1), b2: Number(b1) };
  const h2 = siphash24_64(k0 ^ 2n, k1 ^ FSHI_H2_KEY_MIX, bytes);
  let b2 = h2 % nb;
  if (b2 === b1) b2 = (b1 + 1n + ((h2 / nb) % (nb - 1n))) % nb;
  return { fp64, b1: Number(b1), b2: Number(b2) };
}

function decodeVarint(bytes: Uint8Array, pos: { i: number }): number {
  let result = 0;
  let shift = 0;
  while (pos.i < bytes.byteLength) {
    const b = bytes[pos.i];
    pos.i += 1;
    result |= (b & 0x7f) << shift;
    if ((b & 0x80) === 0) return result >>> 0;
    shift += 7;
    if (shift > 35) throw new EdgeIntegrityError("Varint overflow in FSHI0001 posting block");
  }
  throw new EdgeIntegrityError("Truncated varint in FSHI0001 posting block");
}

function decodeFp16NonNeg(bits: number): number {
  const exp = (bits >>> 10) & 0x1f;
  const frac = bits & 0x3ff;
  if ((bits & 0x8000) !== 0 || exp === 0x1f) {
    throw new EdgeIntegrityError(`Invalid non-negative fp16 bits=0x${bits.toString(16)}`);
  }
  if (exp === 0) return (frac / 1024) * 2 ** -14;
  return (1 + frac / 1024) * 2 ** (exp - 15);
}

interface C2hbHit {
  readonly isExtPtr: boolean;
  readonly idf: number;
  readonly payload: Uint8Array;
}

export function lookupC2hbBucket(bucket: Uint8Array, fp64: bigint, expectedBucketBytes: number): C2hbHit | null {
  if (bucket.byteLength !== expectedBucketBytes || bucket.byteLength < C2HB_HEADER_SIZE) {
    throw new EdgeIntegrityError(`Invalid C2HB bucket byteLength=${bucket.byteLength}`);
  }
  if (bucket[0] !== 0x43 || bucket[1] !== 0x32 || bucket[2] !== 0x48 || bucket[3] !== 0x42) {
    throw new EdgeIntegrityError("Invalid C2HB bucket magic");
  }
  const dv = new DataView(bucket.buffer, bucket.byteOffset, bucket.byteLength);
  const nSlots = dv.getUint16(4, true);
  const usedBytes = dv.getUint16(6, true);
  const storedCrc = dv.getUint32(12, true);
  const dirEnd = C2HB_HEADER_SIZE + nSlots * C2HB_SLOT_SIZE;
  if (usedBytes < dirEnd || usedBytes > bucket.byteLength) {
    throw new EdgeIntegrityError("Corrupt C2HB usedBytes");
  }
  const calcCrc = crc32c(bucket.subarray(16), crc32c(bucket.subarray(0, 12)));
  if (calcCrc !== storedCrc) {
    throw new EdgeIntegrityError("C2HB bucket CRC32C mismatch");
  }
  let lo = 0;
  let hi = nSlots;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    const off = C2HB_HEADER_SIZE + mid * C2HB_SLOT_SIZE;
    const slotFp = BigInt(dv.getUint32(off, true)) | (BigInt(dv.getUint32(off + 4, true)) << 32n);
    if (slotFp < fp64) lo = mid + 1;
    else if (slotFp > fp64) hi = mid;
    else {
      const offFlag = dv.getUint16(off + 8, true);
      const plen = dv.getUint16(off + 10, true);
      const idf = decodeFp16NonNeg(dv.getUint16(off + 12, true));
      const isExtPtr = (offFlag & C2HB_EXT_PTR_FLAG) !== 0;
      const poff = offFlag & C2HB_OFFSET_MASK;
      if (poff < dirEnd || poff + plen > bucket.byteLength) {
        throw new EdgeIntegrityError("Corrupt C2HB slot payload bounds");
      }
      return { isExtPtr, idf, payload: bucket.subarray(poff, poff + plen) };
    }
  }
  return null;
}

function parseFshiHeader(bytes: Uint8Array): {
  bucketBytes: number;
  numBuckets: number;
  hashSeed: bigint;
  valCodec: "impact_global_u8" | "impact_perterm_u4";
} {
  if (bytes.byteLength < 16) throw new EdgeIntegrityError("Truncated FSHI0001 meta header");
  const magic = String.fromCharCode(...bytes.subarray(0, 8));
  if (magic !== FSHI_MAGIC) throw new EdgeIntegrityError(`Invalid FSHI0001 magic '${magic}'`);
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const hdrLen = Number(dv.getBigUint64(8, true));
  if (hdrLen <= 0 || 16 + hdrLen > bytes.byteLength) {
    throw new EdgeIntegrityError("Truncated FSHI0001 JSON header");
  }
  const hdr = parseStrictJson(decodeUtf8Strict(bytes.subarray(16, 16 + hdrLen), "FSHI0001 header"), "FSHI0001 header");
  if (!isPlainObject(hdr) || String(hdr.schemaVersion ?? "") !== "1") {
    throw new EdgeIntegrityError("Unsupported FSHI0001 schemaVersion");
  }
  if (hdr.audienceScope === "enclave_private") {
    throw new EdgeDisclosureError("FSHI0001 audienceScope=enclave_private refused");
  }
  const bucketBytes = Number(hdr.bucketBytes);
  if (bucketBytes !== 4096 && bucketBytes !== 8192) {
    throw new EdgeIntegrityError(`Invalid FSHI0001 bucketBytes=${bucketBytes}`);
  }
  const numBuckets = Number(hdr.numBuckets);
  if (!Number.isSafeInteger(numBuckets) || numBuckets < 1) {
    throw new EdgeIntegrityError(`Invalid FSHI0001 numBuckets=${numBuckets}`);
  }
  const seedRaw = String(hdr.hashSeed ?? "");
  if (!U64_HEX_RE.test(seedRaw)) {
    throw new EdgeIntegrityError("Invalid FSHI0001 hashSeed");
  }
  const valCodec = hdr.valCodec;
  if (valCodec !== "impact_global_u8" && valCodec !== "impact_perterm_u4") {
    throw new EdgeIntegrityError(`Unsupported FSHI0001 valCodec='${String(valCodec)}'`);
  }
  return { bucketBytes, numBuckets, hashSeed: BigInt(seedRaw), valCodec };
}

function decodeInlinePostings(
  payload: Uint8Array,
  valCodec: "impact_global_u8" | "impact_perterm_u4",
): Array<{ docId: number; impact: number }> {
  const hdrSize = valCodec === "impact_perterm_u4" ? 6 : 4;
  if (payload.byteLength < hdrSize) throw new EdgeIntegrityError("Truncated inline FSHI0001 posting header");
  const dv = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
  const df = dv.getUint32(0, true);
  const pos = { i: hdrSize };
  const out: Array<{ docId: number; impact: number }> = [];
  let docId = 0;
  for (let idx = 0; idx < df && pos.i < payload.byteLength; idx += 1) {
    docId += decodeVarint(payload, pos);
    if (pos.i >= payload.byteLength) throw new EdgeIntegrityError("Truncated FSHI0001 impact byte");
    const impact = payload[pos.i];
    pos.i += 1;
    out.push({ docId, impact });
  }
  return out;
}

export async function handleLexicalMetadataSearch(
  transport: EdgeR2Transport,
  prefix: string,
  releaseId: string,
  body: Record<string, unknown>,
): Promise<{ result: Record<string, unknown>; etag: string | null }> {
  // Enforce $0 lexical-only policy — NEVER invoke paid Workers AI or vector embeddings!
  const mode = body.mode === undefined ? "lexical" : body.mode;
  if (mode !== "lexical" && mode !== "keyword") {
    throw new EdgeBadRequestError(
      "semantic_search_disabled",
      "Edge search supports $0 lexical FSHI0001 only; paid Workers AI embeddings and semantic/hybrid modes are disabled.",
    );
  }
  if (body.autoEmbed === true || body.queryVector !== undefined || body.queryVectors !== undefined) {
    throw new EdgeBadRequestError(
      "semantic_search_disabled",
      "autoEmbed and vector embeddings are disabled on the $0 edge Worker.",
    );
  }
  const query = body.query;
  if (typeof query !== "string" || !query.trim() || query.length > 1000) {
    throw new EdgeBadRequestError("invalid_query", "query must be a string of 1 to 1000 characters");
  }
  const limit = body.limit === undefined ? 10 : body.limit;
  if (typeof limit !== "number" || !Number.isSafeInteger(limit) || limit < 1 || limit > MAX_SEARCH_LIMIT) {
    throw new EdgeBadRequestError("invalid_limit", `limit must be an integer in 1..=${MAX_SEARCH_LIMIT}`);
  }

  const manifestKey = `${prefix}/ct_metadata/edge_search_manifest.json`;
  const { value: manifest, etag } = await transport.getJson(manifestKey);
  if (manifest.release_id !== releaseId) {
    throw new EdgeReleaseMismatchError(
      `ct_metadata search manifest serves ${String(manifest.release_id)}, expected ${releaseId}`,
    );
  }
  if (manifest.format !== "FSHI0001") {
    throw new EdgeIntegrityError(`Unsupported ct_metadata edge format '${String(manifest.format)}'`);
  }
  const metaFile = assertSafeRelativeKey(String(manifest.metaUrl ?? ""), "ct_metadata.metaUrl");
  const bucketsFile = assertSafeRelativeKey(String(manifest.bucketsUrl ?? ""), "ct_metadata.bucketsUrl");
  const extFile = typeof manifest.extUrl === "string" ? assertSafeRelativeKey(manifest.extUrl, "ct_metadata.extUrl") : null;
  const metaKey = `${prefix}/ct_metadata/${metaFile}`;
  const bucketsKey = `${prefix}/ct_metadata/${bucketsFile}`;

  const { bytes: metaBytes } = await transport.getWholeBytes(metaKey);
  const fshi = parseFshiHeader(metaBytes);
  const rawTerms = query.toLowerCase().match(TOKEN_RE) ?? [];
  const terms = [...new Set(rawTerms)].slice(0, 16);
  const scores = new Map<number, number>();
  let degraded = false;

  for (const term of terms) {
    const { fp64, b1, b2 } = hashFshiTerm(fshi.hashSeed, term, fshi.numBuckets);
    let hit: C2hbHit | null = null;
    for (const bucketIdx of b1 === b2 ? [b1] : [b1, b2]) {
      const { bytes: bucket } = await transport.getRangeBytes(
        bucketsKey,
        bucketIdx * fshi.bucketBytes,
        fshi.bucketBytes,
      );
      hit = lookupC2hbBucket(bucket, fp64, fshi.bucketBytes);
      if (hit) break;
    }
    if (!hit) continue;
    let postings: Array<{ docId: number; impact: number }>;
    if (!hit.isExtPtr) {
      postings = decodeInlinePostings(hit.payload, fshi.valCodec);
    } else if (extFile && hit.payload.byteLength >= 16) {
      const pdv = new DataView(hit.payload.buffer, hit.payload.byteOffset, hit.payload.byteLength);
      const extOff = Number(pdv.getBigUint64(0, true));
      const extLen = pdv.getUint32(8, true);
      const { bytes: extBytes } = await transport.getRangeBytes(
        `${prefix}/ct_metadata/${extFile}`,
        extOff,
        extLen,
      );
      postings = decodeInlinePostings(extBytes, fshi.valCodec);
    } else {
      degraded = true;
      continue;
    }
    for (const { docId, impact } of postings) {
      scores.set(docId, (scores.get(docId) ?? 0) + hit.idf * (impact / 255));
    }
  }

  const hits = [...scores.entries()]
    .sort((a, b) => b[1] - a[1] || a[0] - b[0])
    .slice(0, limit)
    .map(([docId, score]) => ({ docId, score: Number(score.toFixed(6)) }));

  return {
    result: {
      release_id: releaseId,
      collection: "ct_metadata",
      mode: "lexical",
      indexFormat: "FSHI0001",
      costTier: "$0",
      paidQuotaUsed: false,
      terms,
      hits,
      degraded,
      subrequests: transport.subrequests,
    },
    etag,
  };
}

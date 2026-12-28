/**
 * `$0` lexical `FSHI0001` R2-Range reader for `ct_metadata` (`497k` rows) matching
 * `fast-search` `sparse_hash_inline.py` / `container.js` bit-for-bit:
 *   - Binary search `H = 65,536` hot head sections in `sparse_hi.meta.bin`
 *     (`numBuckets === 0` allowed when `vocabSize <= hotHeadSize`)
 *   - `C2HB` 2-choice (`b1`, `b2`) + `overflow_hint_u32` linear probing
 *   - 128-doc block-interleaved `[tiered_doc_block(m) || raw_impacts(m)]`
 *     (`VByte` `doc-prev-1` gaps for `m < 16`, `EF128`/`OptPFD128` otherwise,
 *     `impact_global_u8` or packed `impact_perterm_u4` + `impact_max_f16`)
 *   - `extPostingsBaseOffset` and raw `blocks_b` in `ext.bin` (NO `df` prefix)
 *   - Optional `doc_id_perm_u32` external doc-ID mapping
 *
 * ZERO paid quota: Workers AI embeddings / semantic / hybrid queries fail closed `400`.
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
  if (numBuckets <= 0) return { fp64, b1: 0, b2: 0 };
  const nb = BigInt(numBuckets);
  const h1 = siphash24_64(k0 ^ 1n, k1 ^ FSHI_H1_KEY_MIX, bytes);
  const b1 = h1 % nb;
  if (numBuckets === 1) return { fp64, b1: Number(b1), b2: Number(b1) };
  const h2 = siphash24_64(k0 ^ 2n, k1 ^ FSHI_H2_KEY_MIX, bytes);
  let b2 = h2 % nb;
  if (b2 === b1) b2 = (b1 + 1n + ((h2 / nb) % (nb - 1n))) % nb;
  return { fp64, b1: Number(b1), b2: Number(b2) };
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

function decodeVbyteInto(buf: Uint8Array, count: number, offset: number, out: Uint32Array): number {
  let pos = offset;
  for (let i = 0; i < count; i += 1) {
    let val = 0;
    let shift = 0;
    while (true) {
      if (pos >= buf.byteLength) throw new EdgeIntegrityError("Truncated VByte stream in FSHI0001");
      const b = buf[pos];
      pos += 1;
      val = (val | ((b & 0x7f) << shift)) >>> 0;
      if ((b & 0x80) === 0) break;
      shift += 7;
      if (shift > 35) throw new EdgeIntegrityError("Corrupt VByte stream (>35-bit shift)");
    }
    out[i] = val;
  }
  return pos;
}

function unpackFixedBitsLeInto(
  buf: Uint8Array,
  count: number,
  bitwidth: number,
  offset: number,
  out: Uint32Array,
): number {
  if (bitwidth > 32) throw new EdgeIntegrityError(`Invalid bitwidth=${bitwidth}`);
  if (count === 0 || bitwidth === 0) {
    out.fill(0, 0, count);
    return offset;
  }
  const nBytes = Math.ceil((count * bitwidth) / 8);
  const end = offset + nBytes;
  if (end > buf.byteLength) throw new EdgeIntegrityError("Truncated bit-packed posting block");
  if (bitwidth === 8) {
    for (let i = 0; i < count; i += 1) out[i] = buf[offset + i];
    return end;
  }
  if (bitwidth === 16) {
    const dv = new DataView(buf.buffer, buf.byteOffset + offset, nBytes);
    for (let i = 0; i < count; i += 1) out[i] = dv.getUint16(i * 2, true);
    return end;
  }
  if (bitwidth === 32) {
    const dv = new DataView(buf.buffer, buf.byteOffset + offset, nBytes);
    for (let i = 0; i < count; i += 1) out[i] = dv.getUint32(i * 4, true);
    return end;
  }
  if (bitwidth === 4 && (count & 1) === 0) {
    const pairs = count >>> 1;
    for (let i = 0; i < pairs; i += 1) {
      const b = buf[offset + i];
      out[i * 2] = b & 0x0f;
      out[i * 2 + 1] = b >>> 4;
    }
    return end;
  }
  const bwBig = BigInt(bitwidth);
  const mask = (1n << bwBig) - 1n;
  let bitBuf = 0n;
  let bitCnt = 0n;
  let byteIdx = offset;
  for (let i = 0; i < count; i += 1) {
    while (bitCnt < bwBig) {
      bitBuf |= BigInt(buf[byteIdx]) << bitCnt;
      byteIdx += 1;
      bitCnt += 8n;
    }
    out[i] = Number(bitBuf & mask) >>> 0;
    bitBuf >>= bwBig;
    bitCnt -= bwBig;
  }
  return end;
}

function decodeOptPfdBlockInto(buf: Uint8Array, count: number, offset: number, out: Uint32Array): number {
  if (offset + 2 > buf.byteLength) throw new EdgeIntegrityError("Truncated OptPFD header");
  const b0 = buf[offset];
  const nExc = buf[offset + 1];
  if ((b0 & 0x80) !== 0) throw new EdgeIntegrityError("Invalid OptPFD header");
  const hiCode = (b0 >>> 5) & 0x03;
  const b = b0 & 0x1f;
  let pos = offset + 2;
  if (b === 31 && hiCode === 3 && nExc === 0) {
    return unpackFixedBitsLeInto(buf, count, 32, pos, out);
  }
  pos = unpackFixedBitsLeInto(buf, count, b, pos, out);
  if (nExc > 0) {
    const hiBytes = hiCode + 1;
    if (pos + nExc * (1 + hiBytes) > buf.byteLength) throw new EdgeIntegrityError("Truncated OptPFD exceptions");
    const posBase = pos;
    pos += nExc;
    for (let e = 0; e < nExc; e += 1) {
      const slot = buf[posBase + e];
      if (slot >= count) throw new EdgeIntegrityError("OptPFD exception slot out of range");
      let hv = 0;
      for (let k = 0; k < hiBytes; k += 1) hv = (hv | (buf[pos + k] << (8 * k))) >>> 0;
      pos += hiBytes;
      out[slot] = (out[slot] | ((hv << b) >>> 0)) >>> 0;
    }
  }
  return pos;
}

function decodeEf128BlockInto(buf: Uint8Array, count: number, base: number, offset: number, out: Uint32Array): number {
  if (count > 128 || offset + 2 > buf.byteLength) throw new EdgeIntegrityError("Invalid EF128 header");
  const b0 = buf[offset];
  if ((b0 & 0x80) === 0) throw new EdgeIntegrityError("Invalid EF128 magic bit");
  const loB = b0 & 0x3f;
  const hiNbytes = buf[offset + 1];
  const hiStart = offset + 2;
  const hiEnd = hiStart + hiNbytes;
  if (loB > 32 || hiEnd > buf.byteLength) throw new EdgeIntegrityError("Truncated EF128 bitmap");
  const loVals = new Uint32Array(count);
  const endPos = unpackFixedBitsLeInto(buf, count, loB, hiEnd, loVals);
  let k = 0;
  const baseBig = BigInt(base >>> 0);
  const loBBig = BigInt(loB);
  for (let byteIdx = 0; byteIdx < hiNbytes; byteIdx += 1) {
    let byteVal = buf[hiStart + byteIdx];
    while (byteVal !== 0) {
      const lsb = byteVal & -byteVal;
      const bitPos = (byteIdx << 3) + (31 - Math.clz32(lsb));
      const docVal = baseBig + ((BigInt(bitPos - k) << loBBig) | BigInt(loVals[k]));
      if (docVal > 0xffffffffn) throw new EdgeIntegrityError("EF128 docID overflow");
      out[k] = Number(docVal) >>> 0;
      k += 1;
      if (k === count) return endPos;
      byteVal &= byteVal - 1;
    }
  }
  throw new EdgeIntegrityError("Corrupt EF128 block: insufficient unary 1-bits");
}

function decodeTieredDocBlock(
  buf: Uint8Array,
  count: number,
  base: number,
  blockSize: number,
  offset: number,
  out: Uint32Array,
): number {
  if (count === 0) return offset;
  if (count < 16) {
    const gaps = new Uint32Array(count);
    const next = decodeVbyteInto(buf, count, offset, gaps);
    let cur = (base >>> 0) + gaps[0];
    out[0] = cur >>> 0;
    for (let i = 1; i < count; i += 1) {
      cur += 1 + gaps[i];
      out[i] = cur >>> 0;
    }
    return next;
  }
  if (offset >= buf.byteLength) throw new EdgeIntegrityError("Truncated tiered doc block");
  if (count === blockSize && (buf[offset] & 0x80) !== 0) {
    return decodeEf128BlockInto(buf, count, base, offset, out);
  }
  const gaps = new Uint32Array(count);
  const next = decodeOptPfdBlockInto(buf, count, offset, gaps);
  let cur = (base >>> 0) + gaps[0];
  out[0] = cur >>> 0;
  for (let i = 1; i < count; i += 1) {
    cur += 1 + gaps[i];
    out[i] = cur >>> 0;
  }
  return next;
}

interface C2hbHit {
  readonly isExtPtr: boolean;
  readonly idf: number;
  readonly overflowHint: number;
  readonly payload: Uint8Array;
}

export function lookupC2hbBucket(
  bucket: Uint8Array,
  fp64: bigint,
  expectedBucketBytes: number,
): { overflowHint: number; hit: C2hbHit | null } {
  if (bucket.byteLength !== expectedBucketBytes || bucket.byteLength < C2HB_HEADER_SIZE) {
    throw new EdgeIntegrityError(`Invalid C2HB bucket byteLength=${bucket.byteLength}`);
  }
  if (bucket[0] !== 0x43 || bucket[1] !== 0x32 || bucket[2] !== 0x48 || bucket[3] !== 0x42) {
    throw new EdgeIntegrityError("Invalid C2HB bucket magic");
  }
  const dv = new DataView(bucket.buffer, bucket.byteOffset, bucket.byteLength);
  const nSlots = dv.getUint16(4, true);
  const usedBytes = dv.getUint16(6, true);
  const overflowHint = dv.getUint32(8, true);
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
      return { overflowHint, hit: { isExtPtr, idf, overflowHint, payload: bucket.subarray(poff, poff + plen) } };
    }
  }
  return { overflowHint, hit: null };
}

interface ParsedFshiMeta {
  readonly numDocs: number;
  readonly vocabSize: number;
  readonly hotHeadSize: number;
  readonly numBuckets: number;
  readonly bucketBytes: number;
  readonly blockSize: number;
  readonly extBaseOffset: number;
  readonly extPostingsBytes: number;
  readonly k1: number;
  readonly hashSeed: bigint;
  readonly valCodec: "impact_global_u8" | "impact_perterm_u4";
  readonly hotFp64: BigUint64Array;
  readonly hotExtOffset: BigUint64Array;
  readonly hotExtLen: Uint32Array;
  readonly hotDf: Uint32Array;
  readonly hotIdfF32: Float32Array;
  readonly hotImpactMaxBits: Uint16Array | null;
  readonly docIdPerm: Uint32Array | null;
}

function copyTyped<T extends ArrayBufferView>(
  bytes: Uint8Array,
  sections: Record<string, { offset: number; nbytes: number }>,
  name: string,
  Ctor: { new (buffer: ArrayBuffer, byteOffset: number, length: number): T; readonly BYTES_PER_ELEMENT: number },
  expectedCount: number,
  headerEnd: number,
): T {
  const sec = sections[name];
  if (!sec) throw new EdgeIntegrityError(`FSHI0001 missing section '${name}'`);
  const wantBytes = expectedCount * Ctor.BYTES_PER_ELEMENT;
  if (sec.offset < headerEnd || sec.nbytes !== wantBytes || sec.offset + sec.nbytes > bytes.byteLength) {
    throw new EdgeIntegrityError(`FSHI0001 section '${name}' bounds/length mismatch`);
  }
  const copy = new Uint8Array(sec.nbytes);
  copy.set(bytes.subarray(sec.offset, sec.offset + sec.nbytes));
  return new Ctor(copy.buffer, 0, expectedCount);
}

function parseFshiMeta(bytes: Uint8Array): ParsedFshiMeta {
  if (bytes.byteLength < 16) throw new EdgeIntegrityError("Truncated FSHI0001 meta header");
  if (String.fromCharCode(...bytes.subarray(0, 8)) !== FSHI_MAGIC) {
    throw new EdgeIntegrityError("Invalid FSHI0001 magic");
  }
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const hdrLen = Number(dv.getBigUint64(8, true));
  const headerEnd = 16 + hdrLen;
  if (hdrLen <= 0 || headerEnd > bytes.byteLength) throw new EdgeIntegrityError("Truncated FSHI0001 JSON header");
  const hdr = parseStrictJson(decodeUtf8Strict(bytes.subarray(16, headerEnd), "FSHI0001 header"), "FSHI0001 header");
  if (!isPlainObject(hdr) || String(hdr.schemaVersion ?? "") !== "1") {
    throw new EdgeIntegrityError("Unsupported FSHI0001 schemaVersion");
  }
  if (hdr.audienceScope === "enclave_private") {
    throw new EdgeDisclosureError("FSHI0001 audienceScope=enclave_private refused");
  }
  if (hdr.tokenizer !== undefined && hdr.tokenizer !== "plain") {
    throw new EdgeIntegrityError(`Unsupported FSHI0001 tokenizer='${String(hdr.tokenizer)}' (edge supports 'plain' only)`);
  }
  const numDocs = Number(hdr.numDocs);
  const vocabSize = Number(hdr.vocabSize);
  const hotHeadSize = Number(hdr.hotHeadSize ?? 0);
  const numBuckets = Number(hdr.numBuckets);
  const bucketBytes = Number(hdr.bucketBytes);
  const blockSize = hdr.blockSize === undefined ? 128 : Number(hdr.blockSize);
  const extBaseOffset = hdr.extPostingsBaseOffset === undefined ? 0 : Number(hdr.extPostingsBaseOffset);
  const extPostingsBytes = Number(hdr.extPostingsBytes ?? 0);
  const k1 = Number(hdr.k1 ?? 1.2);
  if (bucketBytes !== 4096 && bucketBytes !== 8192) throw new EdgeIntegrityError(`Invalid FSHI0001 bucketBytes=${bucketBytes}`);
  if (!Number.isSafeInteger(numDocs) || numDocs < 0 || !Number.isSafeInteger(vocabSize) || vocabSize < 0) {
    throw new EdgeIntegrityError("Invalid FSHI0001 numDocs/vocabSize");
  }
  if (!Number.isSafeInteger(hotHeadSize) || hotHeadSize < 0 || hotHeadSize > vocabSize) {
    throw new EdgeIntegrityError("Invalid FSHI0001 hotHeadSize");
  }
  // Allow numBuckets === 0 when all vocab terms live in the hot head!
  if (!Number.isSafeInteger(numBuckets) || numBuckets < 0 || (vocabSize > hotHeadSize && numBuckets < 1)) {
    throw new EdgeIntegrityError(`Invalid FSHI0001 numBuckets=${numBuckets} for vocabSize=${vocabSize}, hotHeadSize=${hotHeadSize}`);
  }
  if (!Number.isSafeInteger(blockSize) || blockSize < 16 || blockSize > 128 || (blockSize & 1) !== 0) {
    throw new EdgeIntegrityError(`Invalid FSHI0001 blockSize=${blockSize}`);
  }
  if (!U64_HEX_RE.test(String(hdr.hashSeed ?? ""))) throw new EdgeIntegrityError("Invalid FSHI0001 hashSeed");
  const valCodec = hdr.valCodec;
  if (valCodec !== "impact_global_u8" && valCodec !== "impact_perterm_u4") {
    throw new EdgeIntegrityError(`Unsupported FSHI0001 valCodec='${String(valCodec)}'`);
  }
  const rawSecs = isPlainObject(hdr.sections) ? hdr.sections : {};
  const sections: Record<string, { offset: number; nbytes: number }> = {};
  for (const [k, v] of Object.entries(rawSecs)) {
    if (!isPlainObject(v)) throw new EdgeIntegrityError(`Corrupt FSHI0001 section '${k}'`);
    sections[k] = { offset: Number(v.offset), nbytes: Number(v.nbytes) };
  }
  const hotFp64 = copyTyped(bytes, sections, "hot_fp64_u64", BigUint64Array, hotHeadSize, headerEnd);
  const hotExtOffset = copyTyped(bytes, sections, "hot_ext_offset_u64", BigUint64Array, hotHeadSize, headerEnd);
  const hotExtLen = copyTyped(bytes, sections, "hot_ext_len_u32", Uint32Array, hotHeadSize, headerEnd);
  const hotDf = copyTyped(bytes, sections, "hot_df_u32", Uint32Array, hotHeadSize, headerEnd);
  const hotIdfBits = copyTyped(bytes, sections, "hot_idf_f16", Uint16Array, hotHeadSize, headerEnd);
  const hotIdfF32 = new Float32Array(hotHeadSize);
  for (let i = 0; i < hotHeadSize; i += 1) hotIdfF32[i] = decodeFp16NonNeg(hotIdfBits[i]);
  const hotImpactMaxBits = valCodec === "impact_perterm_u4"
    ? copyTyped(bytes, sections, "hot_impact_max_f16", Uint16Array, hotHeadSize, headerEnd)
    : null;
  const docIdPerm = sections.doc_id_perm_u32 && sections.doc_id_perm_u32.nbytes > 0
    ? copyTyped(bytes, sections, "doc_id_perm_u32", Uint32Array, numDocs, headerEnd)
    : null;
  return {
    numDocs,
    vocabSize,
    hotHeadSize,
    numBuckets,
    bucketBytes,
    blockSize,
    extBaseOffset,
    extPostingsBytes,
    k1,
    hashSeed: BigInt(String(hdr.hashSeed)),
    valCodec,
    hotFp64,
    hotExtOffset,
    hotExtLen,
    hotDf,
    hotIdfF32,
    hotImpactMaxBits,
    docIdPerm,
  };
}

function lookupHotHead(hotFp64: BigUint64Array, fp64: bigint): number {
  let lo = 0;
  let hi = hotFp64.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    const v = hotFp64[mid];
    if (v < fp64) lo = mid + 1;
    else if (v > fp64) hi = mid;
    else return mid;
  }
  return -1;
}

function accumulateInterleavedBlocks(
  blocksBuf: Uint8Array,
  df: number,
  meta: ParsedFshiMeta,
  idfF32: number,
  impactMaxF16Bits: number,
  scores: Map<number, number>,
): void {
  if (df === 0) return;
  if (df > meta.numDocs) throw new EdgeIntegrityError(`FSHI0001 df=${df} > numDocs=${meta.numDocs}`);
  const docsBuf = new Uint32Array(Math.min(meta.blockSize, 128));
  const scale = meta.valCodec === "impact_global_u8"
    ? Math.fround(Math.fround(meta.k1 + 1) / 255)
    : Math.fround(decodeFp16NonNeg(impactMaxF16Bits) / 15);
  let pos = 0;
  let base = 0;
  let rem = df;
  while (rem > 0) {
    const m = Math.min(meta.blockSize, rem);
    pos = decodeTieredDocBlock(blocksBuf, m, base, meta.blockSize, pos, docsBuf);
    if (meta.valCodec === "impact_global_u8") {
      if (pos + m > blocksBuf.byteLength) throw new EdgeIntegrityError("Truncated impact_global_u8 block");
      for (let i = 0; i < m; i += 1) {
        const intDoc = docsBuf[i];
        if (intDoc >= meta.numDocs) throw new EdgeIntegrityError(`Decoded docID ${intDoc} >= numDocs`);
        const extDoc = meta.docIdPerm ? meta.docIdPerm[intDoc] : intDoc;
        const sc = Math.fround(idfF32 * Math.fround(blocksBuf[pos + i] * scale));
        scores.set(extDoc, Math.fround((scores.get(extDoc) ?? 0) + sc));
      }
      pos += m;
    } else {
      const nBytes = (m + 1) >>> 1;
      if (pos + nBytes > blocksBuf.byteLength) throw new EdgeIntegrityError("Truncated impact_perterm_u4 block");
      for (let i = 0; i < m; i += 1) {
        const intDoc = docsBuf[i];
        if (intDoc >= meta.numDocs) throw new EdgeIntegrityError(`Decoded docID ${intDoc} >= numDocs`);
        const extDoc = meta.docIdPerm ? meta.docIdPerm[intDoc] : intDoc;
        const byteVal = blocksBuf[pos + (i >>> 1)];
        const q = (i & 1) === 0 ? (byteVal & 0x0f) : (byteVal >>> 4);
        const sc = Math.fround(idfF32 * Math.fround(q * scale));
        scores.set(extDoc, Math.fround((scores.get(extDoc) ?? 0) + sc));
      }
      pos += nBytes;
    }
    base = (docsBuf[m - 1] + 1) >>> 0;
    rem -= m;
  }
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
  if (manifest.audienceScope === "enclave_private" || manifest.audience_scope === "enclave_private") {
    throw new EdgeDisclosureError("ct_metadata search manifest audienceScope=enclave_private refused");
  }
  if (manifest.format !== "FSHI0001") {
    throw new EdgeIntegrityError(`Unsupported ct_metadata edge format '${String(manifest.format)}'`);
  }
  const metaFile = assertSafeRelativeKey(String(manifest.metaUrl ?? ""), "ct_metadata.metaUrl");
  const bucketsFile = manifest.bucketsUrl ? assertSafeRelativeKey(String(manifest.bucketsUrl), "ct_metadata.bucketsUrl") : null;
  const extFile = typeof manifest.extUrl === "string" ? assertSafeRelativeKey(manifest.extUrl, "ct_metadata.extUrl") : null;
  const metaKey = `${prefix}/ct_metadata/${metaFile}`;
  const bucketsKey = bucketsFile ? `${prefix}/ct_metadata/${bucketsFile}` : null;
  const extKey = extFile ? `${prefix}/ct_metadata/${extFile}` : null;

  const { bytes: metaBytes } = await transport.getWholeBytes(metaKey);
  const fshi = parseFshiMeta(metaBytes);
  const rawTerms = query.toLowerCase().match(TOKEN_RE) ?? [];
  const terms = [...new Set(rawTerms)].slice(0, 16);
  const scores = new Map<number, number>();
  let degraded = false;

  for (const term of terms) {
    const { fp64, b1, b2 } = hashFshiTerm(fshi.hashSeed, term, fshi.numBuckets);
    // 1. Check H=65,536 hot head first (works even when numBuckets === 0).
    const hotIdx = lookupHotHead(fshi.hotFp64, fp64);
    if (hotIdx >= 0) {
      if (!extKey) {
        degraded = true;
        continue;
      }
      const extOff = fshi.extBaseOffset + Number(fshi.hotExtOffset[hotIdx]);
      const extLen = fshi.hotExtLen[hotIdx];
      const { bytes: extBytes } = await transport.getRangeBytes(extKey, extOff, extLen);
      const maxBits = fshi.hotImpactMaxBits ? fshi.hotImpactMaxBits[hotIdx] : 0;
      accumulateInterleavedBlocks(extBytes, fshi.hotDf[hotIdx], fshi, fshi.hotIdfF32[hotIdx], maxBits, scores);
      continue;
    }

    // 2. Fall back to C2HB 2-choice (`b1`, `b2`) + `overflow_hint_u32` linear probing.
    if (fshi.numBuckets === 0 || !bucketsKey) continue;
    const readBucket = async (bid: number) => {
      const { bytes } = await transport.getRangeBytes(bucketsKey, bid * fshi.bucketBytes, fshi.bucketBytes);
      return lookupC2hbBucket(bytes, fp64, fshi.bucketBytes);
    };
    const r1 = await readBucket(b1);
    if (r1.overflowHint >= fshi.numBuckets) {
      throw new EdgeIntegrityError(`Corrupt C2HB overflow_hint=${r1.overflowHint} >= numBuckets=${fshi.numBuckets}`);
    }
    let matched = r1.hit;
    if (!matched && fshi.numBuckets > 1 && b2 !== b1) {
      matched = (await readBucket(b2)).hit;
    }
    if (!matched && r1.overflowHint > 0) {
      for (let step = 1; step <= r1.overflowHint; step += 1) {
        const cand = (b1 + step) % fshi.numBuckets;
        if (cand === b2) continue;
        matched = (await readBucket(cand)).hit;
        if (matched) break;
      }
    }
    if (!matched) continue;

    if (!matched.isExtPtr) {
      const hdrSize = fshi.valCodec === "impact_perterm_u4" ? 6 : 4;
      if (matched.payload.byteLength < hdrSize) throw new EdgeIntegrityError("Truncated inline C2HB posting header");
      const pdv = new DataView(matched.payload.buffer, matched.payload.byteOffset, matched.payload.byteLength);
      const df = pdv.getUint32(0, true);
      const maxBits = fshi.valCodec === "impact_perterm_u4" ? pdv.getUint16(4, true) : 0;
      accumulateInterleavedBlocks(matched.payload.subarray(hdrSize), df, fshi, matched.idf, maxBits, scores);
    } else if (extKey) {
      const needLen = fshi.valCodec === "impact_perterm_u4" ? 18 : 16;
      if (matched.payload.byteLength !== needLen) throw new EdgeIntegrityError(`Corrupt C2HB ext ptr len=${matched.payload.byteLength}`);
      const pdv = new DataView(matched.payload.buffer, matched.payload.byteOffset, matched.payload.byteLength);
      const extOff = fshi.extBaseOffset + Number(pdv.getBigUint64(0, true));
      const extLen = pdv.getUint32(8, true);
      const df = pdv.getUint32(12, true);
      const maxBits = fshi.valCodec === "impact_perterm_u4" ? pdv.getUint16(16, true) : 0;
      const { bytes: extBytes } = await transport.getRangeBytes(extKey, extOff, extLen);
      accumulateInterleavedBlocks(extBytes, df, fshi, matched.idf, maxBits, scores);
    } else {
      degraded = true;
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

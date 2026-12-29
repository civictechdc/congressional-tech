/**
 * Pure TypeScript R2-Range readers for CT's `csr-v2`, `FSGX0001`, `FSMA0001` (`0 B` WASM),
 * and sharded `FSEK0002` exact-key manifests produced by `archive_edge_graph.py`.
 */

import { deriveFshiKeys, siphash24_64 } from "./edge_fshi.ts";
import {
  EdgeBadRequestError,
  EdgeDisclosureError,
  EdgeIntegrityError,
  EdgeR2Transport,
  EdgeReleaseMismatchError,
  MAX_GRAPH_LIMIT,
  MAX_HUB_DEGREE,
  MAX_PATHS_FRONTIER,
  MAX_PATHS_HOPS,
  MAX_RESOLVE_LIMIT,
  assertPublicScope,
  assertSafeRelativeKey,
  compactExactKey,
  crc32c,
  decodeUtf8Strict,
  exactKeyShardId,
  isPlainObject,
  parseStrictJson,
} from "./edge_transport.ts";

export const CSR_V2_DIR_ENTRY_BYTES = 16;
export const CSR_RECORD_BYTES = 33;
export const OPEN_ENDED_YEAR_SENTINEL = 0xffff;
export const EDGE_FLAG_REPRINT_LINK = 1 << 0;
export const CONDUIT_NONE = 0;
export const CONDUIT_STATE = 1;
export const CONDUIT_CHAMBER = 2;

const ATTR_PRED_MASK = 0x0fffn;
const ATTR_CURRENT = 1n << 12n;
const ATTR_ASSERTED = 1n << 13n;
const ATTR_CONFLICT = 1n << 14n;
const ATTR_INVERSE = 1n << 15n;
const Q16_DENOM = 65_535.0;

const FSGX_PREFIX_BYTES = 16;
const FSGX_MAX_HEADER_BYTES = 16 * 1024 * 1024;
const FSMA_HDR_BYTES = 24;
const FSMA_SUPERNODE_BYTES = 64;
const FSMA_SUPER_EDGE_U16_BYTES = 12;
const FSMA_SUPER_EDGE_U32_BYTES = 16;
const FSMA_FLAG_ZLIB = 1;
const FSMA_MAX_DECOMPRESS_BYTES = 16 * 1024 * 1024;

function align64(n: number): number {
  const rem = n % 64;
  return rem === 0 ? n : n + (64 - rem);
}

function splitmix64Finalize(z: bigint): bigint {
  let v = z & FSEK2_MASK64;
  v = ((v ^ (v >> 30n)) * 0xbf58476d1ce4e5b9n) & FSEK2_MASK64;
  v = ((v ^ (v >> 27n)) * 0x94d049bb133111ebn) & FSEK2_MASK64;
  return (v ^ (v >> 31n)) & FSEK2_MASK64;
}

function decodeVarint(bytes: Uint8Array, pos: { i: number }, end: number): number {
  let result = 0;
  let shift = 0;
  while (pos.i < end) {
    const b = bytes[pos.i];
    pos.i += 1;
    result |= (b & 0x7f) << shift;
    if ((b & 0x80) === 0) return result >>> 0;
    shift += 7;
    if (shift > 35) throw new EdgeIntegrityError("Varint overflow in FSEK0002 record");
  }
  throw new EdgeIntegrityError("Truncated varint in FSEK0002 record");
}

const FSGX_VALID_SECTIONS = new Set([
  "node_hub_class_u8",
  "edge_flags_u8",
  "edge_time_precision_u8",
  "edge_weight_f32",
  "edge_sentinel_i8",
]);
const SHA256_HEX_RE = /^[0-9a-f]{64}$/;
const FSEK2_PAGE_BYTES = 4096;
const FSEK2_PAGE_HDR_SIZE = 12;
const FSEK2_PART_SIZE = 32;
const FSEK2_FP12_MASK = 0x0fffn;
const FSEK2_MASK64 = 0xffffffffffffffffn;
const FSEK2_SALT_PART = 0xd6e8feb86659fd93n;
const FSEK2_SALT_BUCKET = 0xa0761d6478bd642fn;
const FSEK2_SALT_SLOT = 0xe7037ed1a0b428dbn;
const FSEK2_SALT_FP12 = 0x8ebc6af09c88c6e3n;
const FSEK2_PILOT_MUL = 0x9e3779b97f4a7c15n;
const UTF8_ENCODER = new TextEncoder();

export interface EdgeGraphManifest {
  readonly releaseId: string;
  readonly nodes: number;
  readonly edges: number;
  readonly halfEdges: number;
  readonly graphKey: string | null;
  readonly graphFwdKey: string;
  readonly graphInvKey: string;
  readonly graphSplitHalves: boolean;
  readonly graphMetaKey: string;
  readonly fsgxKey: string | null;
  readonly fsmaKey: string | null;
  readonly exactKeysManifestKey: string | null;
  readonly predicatesById: ReadonlyMap<number, string>;
  readonly predicateProvenance: ReadonlyMap<string, string>;
  readonly audienceScope: "public" | "enclave_private";
}

interface FsgxHeader {
  readonly nodes: number;
  readonly halfEdges: number;
  readonly audienceScope: "public" | "enclave_private";
  readonly sections: Readonly<Record<string, { offset: number; byteLength: number; crc32c: number }>>;
}

const FSMA_FLAG_U32 = 2;

export async function loadEdgeGraphManifest(
  transport: EdgeR2Transport,
  prefix: string,
  expectedReleaseId: string,
): Promise<{ manifest: EdgeGraphManifest; etag: string | null }> {
  const manifestKey = `${prefix}/edge_graph_manifest.json`;
  const { value, etag } = await transport.getJson(manifestKey);
  if (value.release_id !== expectedReleaseId) {
    throw new EdgeReleaseMismatchError(
      `edge_graph_manifest.json serves ${String(value.release_id)}, expected ${expectedReleaseId}`,
    );
  }
  assertPublicScope(value, "edge_graph_manifest.json");
  const audienceScope = "public" as const;
  const assets = isPlainObject(value.assets) ? value.assets : {};
  const assetKey = (name: string): string | null => {
    const entry = assets[name];
    if (entry === undefined) return null;
    if (!isPlainObject(entry)) {
      throw new EdgeIntegrityError(`edge_graph_manifest.json has malformed assets.${name} entry`);
    }
    assertPublicScope(entry, name, true);
    if (typeof entry.url !== "string") {
      throw new EdgeIntegrityError(`edge_graph_manifest.json is missing string url for assets.${name}`);
    }
    return `${prefix}/${assertSafeRelativeKey(entry.url, `assets.${name}.url`)}`;
  };
  const graphKey = assetKey("graph");
  const graphFwdRaw = assetKey("graphFwd");
  const graphInvRaw = assetKey("graphInv");
  const graphMetaKey = assetKey("graphMeta");
  if ((graphFwdRaw !== null) !== (graphInvRaw !== null)) {
    throw new EdgeIntegrityError("edge_graph_manifest.json must provide both graphFwd and graphInv assets");
  }
  if (graphKey !== null && graphFwdRaw !== null) {
    throw new EdgeIntegrityError("edge_graph_manifest.json cannot specify both graph and graphFwd/graphInv assets");
  }
  if (graphFwdRaw !== null && graphFwdRaw === graphInvRaw) {
    throw new EdgeIntegrityError("edge_graph_manifest.json graphFwd and graphInv assets must reference distinct files");
  }
  if ((!graphKey && !graphFwdRaw) || !graphMetaKey) {
    throw new EdgeIntegrityError("edge_graph_manifest.json is missing graph or graphMeta asset");
  }
  const graphSplitHalves = graphFwdRaw !== null;
  const graphFwdKey = graphSplitHalves ? graphFwdRaw : graphKey!;
  const graphInvKey = graphSplitHalves ? graphInvRaw! : graphKey!;
  const metaJson = (await transport.getJson(graphMetaKey)).value;
  assertPublicScope(metaJson, "graph.meta.json");
  if (metaJson.release_id !== undefined && metaJson.release_id !== expectedReleaseId) {
    throw new EdgeReleaseMismatchError("Graph metadata and manifest releases differ");
  }
  if (metaJson.format !== "csr-v2") {
    throw new EdgeIntegrityError(`Unsupported graph format '${String(metaJson.format)}' (expected csr-v2)`);
  }
  const predicatesById = new Map<number, string>();
  if (isPlainObject(metaJson.predicates)) {
    for (const [name, id] of Object.entries(metaJson.predicates)) {
      if (typeof id === "number" && Number.isSafeInteger(id)) predicatesById.set(id, name);
    }
  }
  const predicateProvenance = new Map<string, string>();
  if (isPlainObject(metaJson.predicateProvenance)) {
    for (const [name, prov] of Object.entries(metaJson.predicateProvenance)) {
      if (typeof prov === "string") predicateProvenance.set(name, prov);
    }
  }
  const nodes = Number(value.nodes);
  const edges = Number(value.edges);
  const halfEdges = Number(value.halfEdges);
  if (
    !Number.isSafeInteger(nodes) || nodes < 0 ||
    !Number.isSafeInteger(edges) || edges < 0 ||
    halfEdges !== 2 * edges
  ) {
    throw new EdgeIntegrityError("Invalid node/edge geometry in edge_graph_manifest.json");
  }
  return {
    manifest: {
      releaseId: expectedReleaseId,
      nodes,
      edges,
      halfEdges,
      graphKey,
      graphFwdKey,
      graphInvKey,
      graphSplitHalves,
      graphMetaKey,
      fsgxKey: assetKey("graphExtMeta"),
      fsmaKey: assetKey("macroAtlas"),
      exactKeysManifestKey: assetKey("exactKeysManifest"),
      predicatesById,
      predicateProvenance,
      audienceScope,
    },
    etag,
  };
}

function readFsgxPrefix(bytes: Uint8Array): { headerLen: number; headerCrc: number } {
  if (bytes.byteLength < FSGX_PREFIX_BYTES) {
    throw new EdgeIntegrityError("Truncated FSGX0001 16-byte prefix");
  }
  const magic = String.fromCharCode(...bytes.subarray(0, 8));
  if (magic !== "FSGX0001") throw new EdgeIntegrityError(`Invalid FSGX0001 magic '${magic}'`);
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const headerLen = dv.getUint32(8, true);
  const headerCrc = dv.getUint32(12, true);
  if (headerLen <= 0 || headerLen > FSGX_MAX_HEADER_BYTES) {
    throw new EdgeIntegrityError(`Invalid FSGX0001 headerLen=${headerLen}`);
  }
  return { headerLen, headerCrc };
}

async function loadFsgxHeader(
  transport: EdgeR2Transport,
  key: string,
  manifest: EdgeGraphManifest,
): Promise<FsgxHeader> {
  const { bytes: prefix } = await transport.getRangeBytes(key, 0, FSGX_PREFIX_BYTES);
  const { headerLen, headerCrc } = readFsgxPrefix(prefix);
  const { bytes: hdrBytes } = await transport.getRangeBytes(key, FSGX_PREFIX_BYTES, headerLen);
  if (crc32c(hdrBytes) !== headerCrc) {
    throw new EdgeIntegrityError("FSGX0001 header CRC32C mismatch");
  }
  const parsed = parseStrictJson(decodeUtf8Strict(hdrBytes, key), "FSGX0001 header");
  if (!isPlainObject(parsed) || parsed.format !== "graph_ext_meta_v1" || parsed.schemaVersion !== 1) {
    throw new EdgeIntegrityError("Unsupported FSGX0001 format or schemaVersion");
  }
  assertPublicScope(parsed, "FSGX0001");
  const graphSha = parsed.graphSha256 === undefined ? "" : parsed.graphSha256;
  if (typeof graphSha !== "string" || (graphSha !== "" && !SHA256_HEX_RE.test(graphSha))) {
    throw new EdgeIntegrityError("Invalid FSGX0001 graphSha256");
  }
  if (!isPlainObject(parsed.sections)) {
    throw new EdgeIntegrityError("FSGX0001 header missing sections object");
  }
  const firstFloor = align64(FSGX_PREFIX_BYTES + headerLen);
  const sections: Record<string, { offset: number; byteLength: number; crc32c: number }> = {};
  const spans: Array<{ name: string; start: number; end: number }> = [];
  for (const [name, raw] of Object.entries(parsed.sections)) {
    if (!FSGX_VALID_SECTIONS.has(name)) {
      throw new EdgeIntegrityError(`Unknown FSGX0001 section '${name}'`);
    }
    if (!isPlainObject(raw)) throw new EdgeIntegrityError(`Invalid FSGX0001 section '${name}'`);
    const offset = raw.offset;
    const byteLength = raw.byteLength;
    const secCrc = raw.crc32c;
    if (
      typeof offset !== "number" || !Number.isSafeInteger(offset) || offset < firstFloor || offset % 64 !== 0 ||
      typeof byteLength !== "number" || !Number.isSafeInteger(byteLength) || byteLength < 0 ||
      typeof secCrc !== "number" || !Number.isSafeInteger(secCrc) || secCrc < 0 || secCrc > 0xffffffff
    ) {
      throw new EdgeIntegrityError(`Corrupt metadata in FSGX0001 section '${name}'`);
    }
    sections[name] = { offset, byteLength, crc32c: secCrc >>> 0 };
    spans.push({ name, start: offset, end: offset + byteLength });
  }
  spans.sort((a, b) => a.start - b.start || a.end - b.end);
  for (let i = 1; i < spans.length; i += 1) {
    if (spans[i].start < spans[i - 1].end) {
      throw new EdgeIntegrityError(`Overlapping FSGX0001 sections '${spans[i - 1].name}' and '${spans[i].name}'`);
    }
  }
  const parsedNodes = Number(parsed.nodes);
  const parsedHalfEdges = Number(parsed.halfEdges);
  if (parsedNodes !== manifest.nodes || parsedHalfEdges !== manifest.halfEdges) {
    throw new EdgeIntegrityError("FSGX0001 node/halfEdge geometry does not match csr-v2 manifest");
  }
  if (sections.edge_flags_u8 && sections.edge_flags_u8.byteLength !== parsedHalfEdges) {
    throw new EdgeIntegrityError("FSGX0001 edge_flags_u8 byteLength mismatch");
  }
  if (sections.node_hub_class_u8 && sections.node_hub_class_u8.byteLength !== parsedNodes) {
    throw new EdgeIntegrityError("FSGX0001 node_hub_class_u8 byteLength mismatch");
  }
  return {
    nodes: parsedNodes,
    halfEdges: parsedHalfEdges,
    audienceScope: "public",
    sections,
  };
}

export interface NeighborRecord {
  readonly target: number;
  readonly predicateId: number;
  readonly predicate: string;
  readonly direction: "forward" | "inverse";
  readonly asserted: boolean;
  readonly provenance: string;
  readonly current: boolean;
  readonly conflict: boolean;
  readonly quarantined: boolean;
  readonly startYear: number;
  readonly endYear: number | null;
  readonly weight: number;
  readonly edgeFlags: number;
  readonly reprint: boolean;
  readonly halfEdgeIdx: number;
}

async function readHalfNeighbors(
  transport: EdgeR2Transport,
  manifest: EdgeGraphManifest,
  fsgx: FsgxHeader | null,
  nodeId: number,
  inverse: boolean,
  options: {
    maxHubDegree: number;
    includeQuarantined: boolean;
    excludeReprints: boolean;
  },
): Promise<{ items: NeighborRecord[]; totalDegree: number; truncated: boolean }> {
  const dirBytes = (manifest.nodes + 1) * CSR_V2_DIR_ENTRY_BYTES;
  const stride = dirBytes + manifest.edges * CSR_RECORD_BYTES;
  const halfKey = inverse ? manifest.graphInvKey : manifest.graphFwdKey;
  const halfBase = manifest.graphSplitHalves ? 0 : (inverse ? stride : 0);
  // Wave 1: 32-byte `(entry, next_entry)` directory-pair Range GET (`0 B` pinned directory).
  const { bytes: pairBytes } = await transport.getRangeBytes(
    halfKey,
    halfBase + nodeId * CSR_V2_DIR_ENTRY_BYTES,
    CSR_V2_DIR_ENTRY_BYTES * 2,
  );
  if (pairBytes.byteLength !== CSR_V2_DIR_ENTRY_BYTES * 2) {
    throw new EdgeIntegrityError(`Short csr-v2 dir pair read (${pairBytes.byteLength} B != 32 B)`);
  }
  const pdv = new DataView(pairBytes.buffer, pairBytes.byteOffset, pairBytes.byteLength);
  const offset = Number(pdv.getBigUint64(0, true));
  const currentCount = pdv.getUint32(8, true);
  const degree = pdv.getUint32(12, true);
  const nextOffset = Number(pdv.getBigUint64(16, true));
  if (offset + degree !== nextOffset || currentCount > degree) {
    throw new EdgeIntegrityError(`Corrupt csr-v2 directory pair for node ${nodeId}`);
  }
  if (degree === 0) return { items: [], totalDegree: 0, truncated: false };

  const scanCount = Math.min(degree, options.maxHubDegree);
  const truncatedByHub = degree > options.maxHubDegree;
  // Wave 2: bounded adjacency slice Range GET (`scanCount * 33 B`).
  const sliceOffset = halfBase + dirBytes + offset * CSR_RECORD_BYTES;
  const needSliceBytes = scanCount * CSR_RECORD_BYTES;
  const { bytes: sliceBytes } = await transport.getRangeBytes(
    halfKey,
    sliceOffset,
    needSliceBytes,
  );
  if (sliceBytes.byteLength !== needSliceBytes) {
    throw new EdgeIntegrityError(`Short csr-v2 slice read (${sliceBytes.byteLength} B != ${needSliceBytes} B)`);
  }
  const heBase = (inverse ? manifest.edges : 0) + offset;
  let flagsBytes: Uint8Array | null = null;
  if (fsgx?.sections.edge_flags_u8) {
    const sec = fsgx.sections.edge_flags_u8;
    const { bytes } = await transport.getRangeBytes(manifest.fsgxKey!, sec.offset + heBase, scanCount);
    if (bytes.byteLength !== scanCount) {
      throw new EdgeIntegrityError(`Short FSGX0001 edge_flags_u8 read (${bytes.byteLength} B != ${scanCount} B)`);
    }
    flagsBytes = bytes;
  }

  const rdv = new DataView(sliceBytes.buffer, sliceBytes.byteOffset, sliceBytes.byteLength);
  const items: NeighborRecord[] = [];
  for (let i = 0; i < scanCount; i += 1) {
    const pos = i * CSR_RECORD_BYTES;
    const target = rdv.getUint32(pos, true);
    const attrs = rdv.getBigUint64(pos + 4, true);
    const quarantinedByte = rdv.getUint8(pos + 32);
    if (quarantinedByte > 1 || target >= manifest.nodes) {
      throw new EdgeIntegrityError(`Corrupt csr-v2 record at node ${nodeId}, index ${i}`);
    }
    const predicateId = Number(attrs & ATTR_PRED_MASK);
    const current = (attrs & ATTR_CURRENT) !== 0n;
    const asserted = (attrs & ATTR_ASSERTED) !== 0n;
    const conflict = (attrs & ATTR_CONFLICT) !== 0n;
    const recInverse = (attrs & ATTR_INVERSE) !== 0n;
    const startYear = Number((attrs >> 16n) & 0xffffn);
    const endYearRaw = Number((attrs >> 32n) & 0xffffn);
    const weightQ16 = Number((attrs >> 48n) & 0xffffn);
    if (recInverse !== inverse || (inverse && asserted)) {
      throw new EdgeIntegrityError("csr-v2 direction or inverse asserted bit violation");
    }
    const quarantined = quarantinedByte === 1;
    if (quarantined && !options.includeQuarantined) continue;
    const edgeFlags = flagsBytes ? flagsBytes[i] : 0;
    const reprint = (edgeFlags & EDGE_FLAG_REPRINT_LINK) !== 0;
    if (reprint && options.excludeReprints) continue;
    const predicate = manifest.predicatesById.get(predicateId) ?? `PRED_${predicateId}`;
    const provenance = manifest.predicateProvenance.get(predicate) ?? (asserted ? "ASSERTED" : "DERIVED");
    items.push({
      target,
      predicateId,
      predicate,
      direction: inverse ? "inverse" : "forward",
      asserted: inverse ? false : asserted,
      provenance,
      current,
      conflict,
      quarantined,
      startYear,
      endYear: endYearRaw === OPEN_ENDED_YEAR_SENTINEL ? null : endYearRaw,
      weight: weightQ16 / Q16_DENOM,
      edgeFlags,
      reprint,
      halfEdgeIdx: heBase + i,
    });
  }
  return { items, totalDegree: degree, truncated: truncatedByHub };
}

async function lookupFsek2BinaryShard(
  transport: EdgeR2Transport,
  metaKey: string,
  pagesKey: string,
  extKey: string | null,
  compact: string,
  limit: number,
): Promise<{ hits: Array<Record<string, unknown>>; pageId: number | null }> {
  const { bytes: meta } = await transport.getWholeBytes(metaKey);
  if (meta.byteLength < 16 || String.fromCharCode(...meta.subarray(0, 8)) !== "FSEK0002") {
    throw new EdgeIntegrityError("Invalid FSEK0002 shard metadata magic");
  }
  const mdv = new DataView(meta.buffer, meta.byteOffset, meta.byteLength);
  const hdrLen = Number(mdv.getBigUint64(8, true));
  const hdrEnd = 16 + hdrLen;
  if (hdrLen <= 0 || hdrEnd > meta.byteLength) throw new EdgeIntegrityError("Truncated FSEK0002 header");
  const hdr = parseStrictJson(decodeUtf8Strict(meta.subarray(16, hdrEnd), metaKey), "FSEK0002 header");
  if (!isPlainObject(hdr) || hdr.schemaVersion !== "2" || !isPlainObject(hdr.sections)) {
    throw new EdgeIntegrityError("Unsupported FSEK0002 schemaVersion or missing sections");
  }
  assertPublicScope(hdr, "FSEK0002 header", true);
  const numParts = Number(hdr.numPartitions);
  const numPages = Number(hdr.numPages);
  const slotBytes = Number(hdr.slotBytes);
  const hashSeed = BigInt(String(hdr.hashSeed ?? ""));
  if (numParts === 0 || numPages === 0) return { hits: [], pageId: null };
  if (slotBytes !== 6 && slotBytes !== 8) throw new EdgeIntegrityError(`Invalid FSEK0002 slotBytes=${slotBytes}`);

  const secOff = (name: string): { offset: number; nbytes: number } => {
    const s = hdr.sections && isPlainObject(hdr.sections) ? hdr.sections[name] : null;
    if (!isPlainObject(s)) throw new EdgeIntegrityError(`FSEK0002 missing section '${name}'`);
    const offset = Number(s.offset);
    const nbytes = Number(s.nbytes);
    if (offset < hdrEnd || offset + nbytes > meta.byteLength) {
      throw new EdgeIntegrityError(`FSEK0002 section '${name}' out of bounds`);
    }
    return { offset, nbytes };
  };
  const partsSec = secOff("partitions_bin");
  const pilotsSec = secOff("pilots_u8");
  const slotsSec = secOff("slots_bin");

  const { k0, k1 } = deriveFshiKeys(hashSeed);
  const keyBytes = UTF8_ENCODER.encode(compact);
  const dkey = new Uint8Array(2 + keyBytes.byteLength);
  dkey[0] = 0x43; // 'C'
  dkey[1] = 0x00;
  dkey.set(keyBytes, 2);
  const h = siphash24_64(k0, k1, dkey);
  const hPart = splitmix64Finalize(h ^ FSEK2_SALT_PART);
  const hBkt = splitmix64Finalize(h ^ FSEK2_SALT_BUCKET);
  const hSlot = splitmix64Finalize(h ^ FSEK2_SALT_SLOT);
  const fp12 = splitmix64Finalize(h ^ FSEK2_SALT_FP12) & FSEK2_FP12_MASK;

  const pIdx = Number((hPart * BigInt(numParts)) >> 64n);
  const pOff = partsSec.offset + pIdx * FSEK2_PART_SIZE;
  const partSeed = mdv.getBigUint64(pOff, true);
  const pilotOff = Number(mdv.getBigUint64(pOff + 8, true));
  const nBkt = mdv.getUint32(pOff + 16, true);
  const slotOff = mdv.getUint32(pOff + 20, true);
  const nSlt = mdv.getUint32(pOff + 24, true);
  if (nBkt === 0 || nSlt === 0) return { hits: [], pageId: null };

  const baseZeroSeed = splitmix64Finalize(
    (hashSeed ^ ((BigInt(pIdx) * 0x9e3779b97f4a7c15n) & FSEK2_MASK64)) & FSEK2_MASK64,
  );
  const hb = partSeed === baseZeroSeed ? hBkt : splitmix64Finalize(hBkt ^ partSeed);
  const hs = partSeed === baseZeroSeed ? hSlot : splitmix64Finalize(hSlot ^ partSeed);
  const bi = Number((hb * BigInt(nBkt)) >> 64n);
  const pilot = BigInt(meta[pilotsSec.offset + pilotOff + bi]);
  const pm = splitmix64Finalize(((pilot * FSEK2_PILOT_MUL) ^ partSeed) & FSEK2_MASK64);
  const sRel = Number(((hs ^ pm) * BigInt(nSlt)) >> 64n);

  const sOff = slotsSec.offset + (slotOff + sRel) * slotBytes;
  let slotVal = 0n;
  for (let i = 0; i < slotBytes; i += 1) {
    slotVal |= BigInt(meta[sOff + i]) << BigInt(i * 8);
  }
  if (slotVal === 0n) return { hits: [], pageId: null };
  const storedFp12 = slotVal & FSEK2_FP12_MASK;
  const slotIdx = Number((slotVal >> 12n) & 0x03ffn);
  const pageIdP1 = Number(slotVal >> 22n);
  if (pageIdP1 === 0 || storedFp12 !== fp12) return { hits: [], pageId: null };
  const pageId = pageIdP1 - 1;

  // Single 4096 B Range GET on `exactKeysV2Pages` (never downloads full shard!).
  const { bytes: page } = await transport.getRangeBytes(pagesKey, pageId * FSEK2_PAGE_BYTES, FSEK2_PAGE_BYTES);
  if (page.byteLength !== FSEK2_PAGE_BYTES || String.fromCharCode(...page.subarray(0, 4)) !== "FSP2") {
    throw new EdgeIntegrityError("Invalid FSP2 slotted page");
  }
  const pgdv = new DataView(page.buffer, page.byteOffset, page.byteLength);
  const slotCount = pgdv.getUint16(4, true);
  const storedCrc = pgdv.getUint32(8, true);
  const crcCheck = crc32c(page.subarray(12), crc32c(new Uint8Array(4), crc32c(page.subarray(0, 8))));
  if (crcCheck !== storedCrc) throw new EdgeIntegrityError("FSP2 page CRC32C mismatch");
  if (slotIdx >= slotCount) throw new EdgeIntegrityError("FSP2 slotIdx out of bounds");
  const rStart = pgdv.getUint16(FSEK2_PAGE_HDR_SIZE + slotIdx * 2, true);
  const rEnd = slotIdx === 0 ? FSEK2_PAGE_BYTES : pgdv.getUint16(FSEK2_PAGE_HDR_SIZE + (slotIdx - 1) * 2, true);
  if (rStart < FSEK2_PAGE_HDR_SIZE + slotCount * 2 || rStart >= rEnd || rEnd > FSEK2_PAGE_BYTES) {
    throw new EdgeIntegrityError("Corrupt FSP2 record slice bounds");
  }
  let rec = page.subarray(rStart, rEnd);
  if (rec[0] === 0x80) {
    if (!extKey || rec.byteLength !== 13) throw new EdgeIntegrityError("Missing FSEK0002 ext.bin for overflow record");
    const edv = new DataView(rec.buffer, rec.byteOffset, rec.byteLength);
    const eOff = Number(edv.getBigUint64(1, true));
    const eLen = edv.getUint32(9, true);
    rec = (await transport.getRangeBytes(extKey, eOff, eLen)).bytes;
    if (rec.byteLength !== eLen) {
      throw new EdgeIntegrityError(`Short FSEK0002 ext.bin read (${rec.byteLength} B != ${eLen} B)`);
    }
  }
  const flags = rec[0];
  const pos = { i: 1 };
  const klen = decodeVarint(rec, pos, rec.byteLength);
  const recKeyBytes = rec.subarray(pos.i, pos.i + klen);
  pos.i += klen;
  const recKeyStr = decodeUtf8Strict(recKeyBytes, "FSEK0002 record key");
  const both = (flags & 0x04) !== 0;
  const isComp = (flags & 0x01) !== 0;
  const compDeriv = (flags & 0x08) !== 0;
  const matchedKey =
    (isComp || both)
      ? recKeyStr === compact
      : compDeriv
        ? !compact.includes("-") && recKeyStr.replace(/-/g, "") === compact
        : false;
  if (!matchedKey) return { hits: [], pageId };

  const hits: Array<Record<string, unknown>> = [];
  if ((flags & 0x02) !== 0) {
    const docIdx = decodeVarint(rec, pos, rec.byteLength);
    hits.push({ nodeId: docIdx, nodeKey: recKeyStr, lookupKey: recKeyStr });
    return { hits: hits.slice(0, limit), pageId };
  }
  const nEnt = decodeVarint(rec, pos, rec.byteLength);
  for (let i = 0; i < nEnt && hits.length < limit; i += 1) {
    const ef = rec[pos.i];
    pos.i += 1;
    const docIdx = decodeVarint(rec, pos, rec.byteLength);
    if ((ef & 0x02) !== 0) decodeVarint(rec, pos, rec.byteLength);
    let orig = recKeyStr;
    if ((ef & 0x04) === 0) {
      const oLen = decodeVarint(rec, pos, rec.byteLength);
      orig = decodeUtf8Strict(rec.subarray(pos.i, pos.i + oLen), "FSEK0002 orig key");
      pos.i += oLen;
    }
    hits.push({ nodeId: docIdx, nodeKey: orig, lookupKey: orig });
  }
  return { hits, pageId };
}

const KEY_SCHEME_DATASETS = new Map([
  ["bioguide", "members"],
  ["member", "members"],
  ["committee", "committees"],
  ["bill", "bills"],
  ["meeting", "meetings"],
  ["hearing", "meetings"],
  ["person", "people"],
  ["org", "organizations"],
  ["organization", "organizations"],
  ["witness", "witnesses"],
  ["nomination", "nominations"],
  ["vote", "roll_call_votes"],
  ["document", "detail"],
]);

function resolveLookupKey(dataset: string | null, key: string): string {
  const separator = key.indexOf(":");
  if (separator > 0) {
    const prefix = key.slice(0, separator).trim().toLowerCase();
    if (prefix === dataset) return dataset + key.slice(separator);
    const table = KEY_SCHEME_DATASETS.get(prefix);
    if (table && (!dataset || dataset === table)) return table + key.slice(separator);
  }
  // A different explicit dataset owns the entire identifier, including nested schemes.
  return dataset ? `${dataset}:${key}` : key;
}

export async function handleResolve(
  transport: EdgeR2Transport,
  prefix: string,
  manifest: EdgeGraphManifest,
  body: Record<string, unknown>,
  requiredLookup?: { table: string; field: string },
): Promise<Record<string, unknown>> {
  const key = body.key;
  if (typeof key !== "string" || !key.trim()) {
    throw new EdgeBadRequestError("invalid_key", "key must be a non-empty string");
  }
  const rawDataset = body.dataset ?? null;
  if (rawDataset !== null && typeof rawDataset !== "string") {
    throw new EdgeBadRequestError("invalid_dataset", "dataset must be a string or null");
  }
  const dataset = rawDataset?.toLowerCase() ?? null;
  const limitRaw = body.limit === undefined ? 10 : body.limit;
  if (typeof limitRaw !== "number" || !Number.isSafeInteger(limitRaw) || limitRaw < 1 || limitRaw > MAX_RESOLVE_LIMIT) {
    throw new EdgeBadRequestError("invalid_limit", `limit must be an integer in 1..=${MAX_RESOLVE_LIMIT}`);
  }
  if (!manifest.exactKeysManifestKey) {
    throw new EdgeIntegrityError("exactKeysManifest is missing from edge_graph_manifest.json");
  }
  const ekManifest = (await transport.getJson(manifest.exactKeysManifestKey)).value;
  assertPublicScope(ekManifest, "exact_keys_manifest.json", true);
  if (ekManifest.release_id !== manifest.releaseId) {
    throw new EdgeReleaseMismatchError(
      `exact_keys_manifest.json serves ${String(ekManifest.release_id)}, expected ${manifest.releaseId}`,
    );
  }
  if (ekManifest.hashAlgorithm !== "sha256_compact_be_u32_mod") {
    throw new EdgeIntegrityError(`Unsupported exact-key hashAlgorithm '${String(ekManifest.hashAlgorithm)}'`);
  }
  // The MCP record reader requires a declared one-to-one lookup for its
  // primary field. A graph node alone can be an unresolvable reference.
  if (requiredLookup && (!Array.isArray(ekManifest.lookupKeys) || !ekManifest.lookupKeys.some((lookup) =>
    isPlainObject(lookup) && lookup.dataset === requiredLookup.table && lookup.cardinality === "one-to-one" &&
    Array.isArray(lookup.fields) && lookup.fields.length === 1 && lookup.fields[0] === requiredLookup.field
  ))) return { hits: [] };
  const shardCount = Number(ekManifest.shardCount);
  const compact = compactExactKey(resolveLookupKey(dataset, key));
  if (compact.length < 2) {
    return { release_id: manifest.releaseId, key, compactKey: compact, hits: [], shardId: null };
  }
  const shardId = await exactKeyShardId(compact, shardCount);
  const shards = Array.isArray(ekManifest.shards) ? ekManifest.shards : [];
  const shardEntry = shards.find((s) => isPlainObject(s) && s.shardId === shardId);
  if (!isPlainObject(shardEntry) || !isPlainObject(shardEntry.assets)) {
    return { release_id: manifest.releaseId, key, compactKey: compact, shardId, hits: [] };
  }
  assertPublicScope(shardEntry, "exact-key shard", true);
  for (const asset of Object.values(shardEntry.assets)) {
    if (isPlainObject(asset)) assertPublicScope(asset, "exact-key asset", true);
  }
  const metaAsset = shardEntry.assets.exactKeysV2Meta;
  const pagesAsset = shardEntry.assets.exactKeysV2Pages;
  const extAsset = shardEntry.assets.exactKeysV2Ext;
  if (!isPlainObject(metaAsset) || typeof metaAsset.url !== "string" || !isPlainObject(pagesAsset) || typeof pagesAsset.url !== "string") {
    throw new EdgeIntegrityError("FSEK0002 shard entry missing exactKeysV2Meta or exactKeysV2Pages");
  }
  const metaKey = `${prefix}/${assertSafeRelativeKey(metaAsset.url, "exactKeysV2Meta.url")}`;
  const pagesKey = `${prefix}/${assertSafeRelativeKey(pagesAsset.url, "exactKeysV2Pages.url")}`;
  const extKey = isPlainObject(extAsset) && typeof extAsset.url === "string"
    ? `${prefix}/${assertSafeRelativeKey(extAsset.url, "exactKeysV2Ext.url")}`
    : null;
  const { hits, pageId } = await lookupFsek2BinaryShard(transport, metaKey, pagesKey, extKey, compact, limitRaw);
  const filtered = dataset
    ? hits.filter((h) => typeof h.nodeKey === "string" && (h.nodeKey.startsWith(`${dataset}:`) || dataset === "organization_ids"))
    : hits;
  return { release_id: manifest.releaseId, key, compactKey: compact, shardId, pageId, hits: filtered.slice(0, limitRaw) };
}

function parseNodeId(raw: unknown, maxNodes: number, label: string): number {
  if (typeof raw !== "number" || !Number.isSafeInteger(raw) || raw < 0 || raw >= maxNodes) {
    throw new EdgeBadRequestError("invalid_node_id", `${label} must be an integer in 0..${Math.max(0, maxNodes - 1)}`);
  }
  return raw;
}

function parseMaxHubDegree(raw: unknown): number {
  if (raw === undefined) return MAX_HUB_DEGREE;
  if (typeof raw !== "number" || !Number.isSafeInteger(raw) || raw < 1 || raw > MAX_HUB_DEGREE) {
    throw new EdgeBadRequestError("invalid_max_hub_degree", `maxHubDegree must be an integer in 1..=${MAX_HUB_DEGREE}`);
  }
  return raw;
}

export async function handleGraphNeighbors(
  transport: EdgeR2Transport,
  manifest: EdgeGraphManifest,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const nodeId = parseNodeId(body.nodeId, manifest.nodes, "nodeId");
  const direction = body.direction === undefined ? "both" : body.direction;
  if (direction !== "forward" && direction !== "inverse" && direction !== "both") {
    throw new EdgeBadRequestError("invalid_direction", "direction must be 'forward', 'inverse', or 'both'");
  }
  const limitRaw = body.limit === undefined ? MAX_HUB_DEGREE : body.limit;
  if (typeof limitRaw !== "number" || !Number.isSafeInteger(limitRaw) || limitRaw < 1 || limitRaw > MAX_GRAPH_LIMIT) {
    throw new EdgeBadRequestError("invalid_limit", `limit must be an integer in 1..=${MAX_GRAPH_LIMIT}`);
  }
  const maxHubDegree = parseMaxHubDegree(body.maxHubDegree);
  const includeQuarantined = body.includeQuarantined === true;
  const excludeReprints = body.excludeReprints === true;
  const fsgx = manifest.fsgxKey ? await loadFsgxHeader(transport, manifest.fsgxKey, manifest) : null;

  const neighbors: NeighborRecord[] = [];
  let totalDegree = 0;
  let truncated = false;
  if (direction === "both") {
    const halfCap = Math.max(1, Math.min(maxHubDegree, Math.ceil(limitRaw / 2)));
    const fwd = await readHalfNeighbors(transport, manifest, fsgx, nodeId, false, {
      maxHubDegree: halfCap,
      includeQuarantined,
      excludeReprints,
    });
    const inv = await readHalfNeighbors(transport, manifest, fsgx, nodeId, true, {
      maxHubDegree: halfCap,
      includeQuarantined,
      excludeReprints,
    });
    totalDegree = fwd.totalDegree + inv.totalDegree;
    truncated = fwd.truncated || inv.truncated;
    const maxLen = Math.max(fwd.items.length, inv.items.length);
    for (let i = 0; i < maxLen; i += 1) {
      if (i < fwd.items.length) neighbors.push(fwd.items[i]);
      if (i < inv.items.length) neighbors.push(inv.items[i]);
    }
  } else {
    const res = await readHalfNeighbors(transport, manifest, fsgx, nodeId, direction === "inverse", {
      maxHubDegree: Math.min(maxHubDegree, limitRaw),
      includeQuarantined,
      excludeReprints,
    });
    neighbors.push(...res.items);
    totalDegree = res.totalDegree;
    truncated = res.truncated;
  }
  const capped = neighbors.slice(0, Math.min(limitRaw, maxHubDegree));
  if (neighbors.length > capped.length) truncated = true;
  return {
    release_id: manifest.releaseId,
    nodeId,
    direction,
    neighbors: capped,
    totalDegree,
    returnedCount: capped.length,
    maxHubDegree,
    truncated,
  };
}

export async function handleGraphPaths(
  transport: EdgeR2Transport,
  manifest: EdgeGraphManifest,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  if (manifest.nodes === 0) {
    throw new EdgeBadRequestError("invalid_node_id", "Graph has 0 nodes");
  }
  const startId = parseNodeId(body.startId, manifest.nodes, "startId");
  const targetId = parseNodeId(body.targetId, manifest.nodes, "targetId");
  const maxHopsRaw = body.maxHops === undefined ? 3 : body.maxHops;
  if (typeof maxHopsRaw !== "number" || !Number.isSafeInteger(maxHopsRaw) || maxHopsRaw < 1 || maxHopsRaw > MAX_PATHS_HOPS) {
    throw new EdgeBadRequestError("invalid_max_hops", `maxHops must be an integer in 1..=${MAX_PATHS_HOPS}`);
  }
  const maxHubDegree = parseMaxHubDegree(body.maxHubDegree);
  const blockConduitTransit = body.blockConduitTransit !== false;
  const excludeReprints = body.excludeReprints === true;
  if (startId === targetId) {
    return {
      release_id: manifest.releaseId,
      paths: [[startId]],
      truncated: false,
      conduitBlocked: 0,
      visitedCount: 1,
    };
  }
  const fsgx = manifest.fsgxKey ? await loadFsgxHeader(transport, manifest.fsgxKey, manifest) : null;
  const hubCache = new Map<number, number>();
  const getHubClass = async (nid: number): Promise<number> => {
    const cached = hubCache.get(nid);
    if (cached !== undefined) return cached;
    if (!fsgx?.sections.node_hub_class_u8) return CONDUIT_NONE;
    const sec = fsgx.sections.node_hub_class_u8;
    const { bytes } = await transport.getRangeBytes(manifest.fsgxKey!, sec.offset + nid, 1);
    if (bytes.byteLength !== 1) throw new EdgeIntegrityError("Short FSGX0001 node_hub_class_u8 read");
    hubCache.set(nid, bytes[0]);
    return bytes[0];
  };

  const perStepReserve = fsgx?.sections.edge_flags_u8 ? 6 : 4;
  const visited = new Set<number>([startId]);
  const queue: Array<{ node: number; path: number[] }> = [{ node: startId, path: [startId] }];
  const paths: number[][] = [];
  let truncated = false;
  let conduitBlocked = 0;

  while (queue.length > 0 && paths.length < 16) {
    const item = queue.shift()!;
    if (item.path.length - 1 >= maxHopsRaw) continue;
    // Leave reserve subrequests so budget exhaustion degrades cleanly with truncated=true.
    if (transport.subrequests + perStepReserve > transport.maxSubrequests) {
      truncated = true;
      break;
    }
    const fwd = await readHalfNeighbors(transport, manifest, fsgx, item.node, false, {
      maxHubDegree,
      includeQuarantined: false,
      excludeReprints,
    });
    const inv = await readHalfNeighbors(transport, manifest, fsgx, item.node, true, {
      maxHubDegree,
      includeQuarantined: false,
      excludeReprints,
    });
    if (fwd.truncated || inv.truncated) truncated = true;
    for (const nbr of [...fwd.items, ...inv.items]) {
      const next = nbr.target;
      if (next === targetId) {
        if (paths.length >= 16) {
          truncated = true;
          break;
        }
        paths.push([...item.path, next]);
        continue;
      }
      if (blockConduitTransit && fsgx?.sections.node_hub_class_u8) {
        if (transport.subrequests + 1 > transport.maxSubrequests && !hubCache.has(next)) {
          truncated = true;
          continue;
        }
        if ((await getHubClass(next)) !== CONDUIT_NONE) {
          conduitBlocked += 1;
          continue;
        }
      }
      if (visited.has(next)) continue;
      if (queue.length >= MAX_PATHS_FRONTIER) {
        truncated = true;
        continue;
      }
      visited.add(next);
      queue.push({ node: next, path: [...item.path, next] });
    }
  }
  return {
    release_id: manifest.releaseId,
    paths,
    truncated,
    conduitBlocked,
    visitedCount: visited.size,
    maxHubDegree,
  };
}

async function inflateZlibCapped(compressed: Uint8Array, maxBytes: number): Promise<Uint8Array> {
  const stream = new Blob([new Uint8Array(compressed)]).stream().pipeThrough(new DecompressionStream("deflate"));
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        throw new EdgeIntegrityError(`FSMA0001 decompressed body exceeds ${maxBytes} B`);
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const out = new Uint8Array(total);
  let off = 0;
  for (const chunk of chunks) {
    out.set(chunk, off);
    off += chunk.byteLength;
  }
  return out;
}

export async function handleGraphMacro(
  transport: EdgeR2Transport,
  manifest: EdgeGraphManifest,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  if (!manifest.fsmaKey) {
    throw new EdgeIntegrityError("macroAtlas is missing from edge_graph_manifest.json");
  }
  const topKRaw = body.top_k === undefined ? 20 : body.top_k;
  if (typeof topKRaw !== "number" || !Number.isSafeInteger(topKRaw) || topKRaw < 1 || topKRaw > 256) {
    throw new EdgeBadRequestError("invalid_top_k", "top_k must be an integer in 1..=256");
  }
  const { bytes } = await transport.getWholeBytes(manifest.fsmaKey);
  if (bytes.byteLength < FSMA_HDR_BYTES) {
    throw new EdgeIntegrityError("Truncated FSMA0001 header");
  }
  const magic = String.fromCharCode(...bytes.subarray(0, 8));
  if (magic !== "FSMA0001") {
    throw new EdgeIntegrityError(`Invalid FSMA0001 magic '${magic}'`);
  }
  const hdv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const schemaVer = hdv.getUint16(8, true);
  const flags = hdv.getUint16(10, true);
  const metaLen = hdv.getUint32(12, true);
  const nSuper = hdv.getUint32(16, true);
  const nSuperEdges = hdv.getUint32(20, true);
  if (schemaVer !== 1) throw new EdgeIntegrityError(`Unsupported FSMA0001 schemaVersion=${schemaVer}`);
  const rawBody = (flags & FSMA_FLAG_ZLIB) !== 0
    ? await inflateZlibCapped(bytes.subarray(FSMA_HDR_BYTES), FSMA_MAX_DECOMPRESS_BYTES)
    : bytes.subarray(FSMA_HDR_BYTES);
  if (metaLen === 0 || metaLen > rawBody.byteLength) {
    throw new EdgeIntegrityError("Corrupt FSMA0001 metaLen");
  }
  const metaParsed = parseStrictJson(decodeUtf8Strict(rawBody.subarray(0, metaLen), "FSMA0001 meta"), "FSMA0001 meta");
  if (!isPlainObject(metaParsed)) throw new EdgeIntegrityError("FSMA0001 metadata must be an object");
  const params = isPlainObject(metaParsed.params) ? metaParsed.params : {};
  const snakeScope = params.audience_scope;
  const camelScope = params.audienceScope;
  if (snakeScope !== undefined && camelScope !== undefined && snakeScope !== camelScope) {
    throw new EdgeDisclosureError("Conflicting audience_scope/audienceScope in FSMA0001 metadata");
  }
  assertPublicScope({ audienceScope: snakeScope ?? camelScope }, "FSMA0001 metadata");
  const useU32 = (flags & FSMA_FLAG_U32) !== 0;
  const seBytes = useU32 ? FSMA_SUPER_EDGE_U32_BYTES : FSMA_SUPER_EDGE_U16_BYTES;
  const snOff = metaLen;
  const seOff = snOff + nSuper * FSMA_SUPERNODE_BYTES;
  const n2cOff = seOff + nSuperEdges * seBytes;
  const nNodes = Number(metaParsed.nodes);
  const expectedLen = n2cOff + nNodes * (useU32 ? 4 : 2);
  if (expectedLen !== rawBody.byteLength) {
    throw new EdgeIntegrityError(`FSMA0001 body size mismatch (${rawBody.byteLength} != ${expectedLen})`);
  }
  const bdv = new DataView(rawBody.buffer, rawBody.byteOffset, rawBody.byteLength);
  const labels = Array.isArray(params.community_labels) ? params.community_labels : [];
  const supernodes: Array<Record<string, unknown>> = [];
  for (let i = 0; i < nSuper; i += 1) {
    const o = snOff + i * FSMA_SUPERNODE_BYTES;
    supernodes.push({
      commId: bdv.getUint32(o, true),
      label: typeof labels[i] === "string" ? labels[i] : null,
      nodeCount: bdv.getUint32(o + 4, true),
      internalEdges: bdv.getUint32(o + 8, true),
      cutEdges: bdv.getUint32(o + 12, true),
      extSuperNeighbors: bdv.getUint32(o + 16, true),
      conflictEdges: bdv.getUint32(o + 24, true),
      conflictDensity: bdv.getFloat32(o + 56, true),
      surpriseScore: bdv.getFloat32(o + 60, true),
    });
  }
  supernodes.sort((a, b) => Number(b.surpriseScore) - Number(a.surpriseScore) || Number(a.commId) - Number(b.commId));
  const superEdges: Array<Record<string, unknown>> = [];
  for (let i = 0; i < Math.min(nSuperEdges, 200); i += 1) {
    const o = seOff + i * seBytes;
    const srcComm = useU32 ? bdv.getUint32(o, true) : bdv.getUint16(o, true);
    const dstComm = useU32 ? bdv.getUint32(o + 4, true) : bdv.getUint16(o + 2, true);
    const edgeCount = bdv.getUint32(o + (useU32 ? 8 : 4), true);
    const predDiversity = bdv.getUint16(o + (useU32 ? 12 : 8), true);
    superEdges.push({ srcComm, dstComm, edgeCount, predDiversity });
  }
  return {
    release_id: manifest.releaseId,
    wasmBytes: 0,
    nodes: nNodes,
    edges: Number(metaParsed.edges),
    supernodeCount: nSuper,
    supernodes: supernodes.slice(0, topKRaw),
    superEdges,
    stpgc: metaParsed.stpgc ?? null,
    compressed: (flags & FSMA_FLAG_ZLIB) !== 0,
  };
}

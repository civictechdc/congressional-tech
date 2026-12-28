/**
 * Pure TypeScript R2-Range readers for CT's `csr-v2`, `FSGX0001`, `FSMA0001` (`0 B` WASM),
 * and sharded `FSEK0002` exact-key manifests produced by `archive_edge_graph.py`.
 */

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
const FSMA_FLAG_U32 = 2;
const FSMA_MAX_DECOMPRESS_BYTES = 16 * 1024 * 1024;

export interface EdgeGraphManifest {
  readonly releaseId: string;
  readonly nodes: number;
  readonly edges: number;
  readonly halfEdges: number;
  readonly graphKey: string;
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
  const audienceScope = value.audienceScope === "enclave_private" ? "enclave_private" : "public";
  if (value.audienceScope !== "public" && value.audienceScope !== "enclave_private") {
    throw new EdgeIntegrityError("edge_graph_manifest.json has invalid audienceScope");
  }
  const assets = isPlainObject(value.assets) ? value.assets : {};
  const assetKey = (name: string): string | null => {
    const entry = assets[name];
    if (!isPlainObject(entry) || typeof entry.url !== "string") return null;
    if (entry.audienceScope === "enclave_private") {
      throw new EdgeDisclosureError(`Asset '${name}' is marked enclave_private`);
    }
    return `${prefix}/${assertSafeRelativeKey(entry.url, `assets.${name}.url`)}`;
  };
  const graphKey = assetKey("graph");
  const graphMetaKey = assetKey("graphMeta");
  if (!graphKey || !graphMetaKey) {
    throw new EdgeIntegrityError("edge_graph_manifest.json is missing graph or graphMeta asset");
  }
  const metaJson = (await transport.getJson(graphMetaKey)).value;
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
  if (parsed.audienceScope === "enclave_private") {
    throw new EdgeDisclosureError("FSGX0001 audienceScope=enclave_private refused in public edge runtime");
  }
  if (parsed.audienceScope !== "public") {
    throw new EdgeIntegrityError(`Invalid FSGX0001 audienceScope='${String(parsed.audienceScope)}'`);
  }
  if (!isPlainObject(parsed.sections)) {
    throw new EdgeIntegrityError("FSGX0001 header missing sections object");
  }
  const sections: Record<string, { offset: number; byteLength: number; crc32c: number }> = {};
  for (const [name, raw] of Object.entries(parsed.sections)) {
    if (!isPlainObject(raw)) throw new EdgeIntegrityError(`Invalid FSGX0001 section '${name}'`);
    const offset = raw.offset;
    const byteLength = raw.byteLength;
    const secCrc = raw.crc32c;
    if (
      typeof offset !== "number" || !Number.isSafeInteger(offset) || offset % 64 !== 0 ||
      typeof byteLength !== "number" || !Number.isSafeInteger(byteLength) || byteLength < 0 ||
      typeof secCrc !== "number" || !Number.isSafeInteger(secCrc)
    ) {
      throw new EdgeIntegrityError(`Corrupt metadata in FSGX0001 section '${name}'`);
    }
    sections[name] = { offset, byteLength, crc32c: secCrc >>> 0 };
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
  const halfBase = inverse ? stride : 0;
  // Wave 1: 32-byte `(entry, next_entry)` directory-pair Range GET (`0 B` pinned directory).
  const { bytes: pairBytes } = await transport.getRangeBytes(
    manifest.graphKey,
    halfBase + nodeId * CSR_V2_DIR_ENTRY_BYTES,
    CSR_V2_DIR_ENTRY_BYTES * 2,
  );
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
  const { bytes: sliceBytes } = await transport.getRangeBytes(
    manifest.graphKey,
    sliceOffset,
    scanCount * CSR_RECORD_BYTES,
  );
  const heBase = (inverse ? manifest.edges : 0) + offset;
  let flagsBytes: Uint8Array | null = null;
  if (fsgx?.sections.edge_flags_u8) {
    const sec = fsgx.sections.edge_flags_u8;
    const { bytes } = await transport.getRangeBytes(manifest.fsgxKey!, sec.offset + heBase, scanCount);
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

export async function handleResolve(
  transport: EdgeR2Transport,
  prefix: string,
  manifest: EdgeGraphManifest,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const key = body.key;
  if (typeof key !== "string" || !key.trim()) {
    throw new EdgeBadRequestError("invalid_key", "key must be a non-empty string");
  }
  const dataset = body.dataset === undefined ? null : String(body.dataset);
  const limitRaw = body.limit === undefined ? 10 : body.limit;
  if (typeof limitRaw !== "number" || !Number.isSafeInteger(limitRaw) || limitRaw < 1 || limitRaw > MAX_RESOLVE_LIMIT) {
    throw new EdgeBadRequestError("invalid_limit", `limit must be an integer in 1..=${MAX_RESOLVE_LIMIT}`);
  }
  if (!manifest.exactKeysManifestKey) {
    throw new EdgeIntegrityError("exactKeysManifest is missing from edge_graph_manifest.json");
  }
  const ekManifest = (await transport.getJson(manifest.exactKeysManifestKey)).value;
  if (ekManifest.release_id !== manifest.releaseId) {
    throw new EdgeReleaseMismatchError(
      `exact_keys_manifest.json serves ${String(ekManifest.release_id)}, expected ${manifest.releaseId}`,
    );
  }
  if (ekManifest.hashAlgorithm !== "sha256_compact_be_u32_mod") {
    throw new EdgeIntegrityError(`Unsupported exact-key hashAlgorithm '${String(ekManifest.hashAlgorithm)}'`);
  }
  const shardCount = Number(ekManifest.shardCount);
  const lookupCandidate = dataset && !key.includes(":") ? `${dataset}:${key}` : key;
  const compact = compactExactKey(lookupCandidate);
  if (compact.length < 2) {
    return { release_id: manifest.releaseId, key, compactKey: compact, hits: [], shardId: null };
  }
  const shardId = await exactKeyShardId(compact, shardCount);
  const shards = Array.isArray(ekManifest.shards) ? ekManifest.shards : [];
  const shardEntry = shards.find((s) => isPlainObject(s) && s.shardId === shardId);
  if (!isPlainObject(shardEntry) || typeof shardEntry.entriesUrl !== "string") {
    return { release_id: manifest.releaseId, key, compactKey: compact, shardId, hits: [] };
  }
  const shardKey = `${prefix}/${assertSafeRelativeKey(shardEntry.entriesUrl, "exact_keys shard")}`;
  const { bytes } = await transport.getWholeBytes(shardKey);
  const lines = decodeUtf8Strict(bytes, shardKey).split("\n");
  const hits: Array<Record<string, unknown>> = [];
  for (const line of lines) {
    if (!line.trim()) continue;
    const row = parseStrictJson(line, shardKey);
    if (!isPlainObject(row)) continue;
    if (dataset && row.dataset !== dataset) continue;
    if (row.compact_key === compact) {
      hits.push({
        lookupKey: row.lookup_key,
        dataset: row.dataset,
        nodeKey: row.node_key,
        nodeId: Number(row.node_id),
      });
      if (hits.length >= limitRaw) break;
    }
  }
  return { release_id: manifest.releaseId, key, compactKey: compact, shardId, hits };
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
  if (direction === "forward" || direction === "both") {
    const res = await readHalfNeighbors(transport, manifest, fsgx, nodeId, false, {
      maxHubDegree,
      includeQuarantined,
      excludeReprints,
    });
    neighbors.push(...res.items);
    totalDegree += res.totalDegree;
    truncated = truncated || res.truncated;
  }
  if (direction === "inverse" || direction === "both") {
    const res = await readHalfNeighbors(transport, manifest, fsgx, nodeId, true, {
      maxHubDegree,
      includeQuarantined,
      excludeReprints,
    });
    neighbors.push(...res.items);
    totalDegree += res.totalDegree;
    truncated = truncated || res.truncated;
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
  let hubClasses: Uint8Array | null = null;
  if (blockConduitTransit && fsgx?.sections.node_hub_class_u8) {
    const sec = fsgx.sections.node_hub_class_u8;
    const { bytes } = await transport.getRangeBytes(manifest.fsgxKey!, sec.offset, sec.byteLength);
    hubClasses = bytes;
  }

  const visited = new Set<number>([startId]);
  const queue: Array<{ node: number; path: number[] }> = [{ node: startId, path: [startId] }];
  const paths: number[][] = [];
  let truncated = false;
  let conduitBlocked = 0;

  while (queue.length > 0 && paths.length < 16) {
    const item = queue.shift()!;
    if (item.path.length - 1 >= maxHopsRaw) continue;
    // Leave reserve subrequests so budget exhaustion degrades cleanly with truncated=true.
    if (transport.subrequests + 4 > transport.maxSubrequests) {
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
        paths.push([...item.path, next]);
        continue;
      }
      if (blockConduitTransit && hubClasses && hubClasses[next] !== CONDUIT_NONE) {
        conduitBlocked += 1;
        continue;
      }
      if (visited.has(next)) continue;
      if (queue.length >= MAX_PATHS_FRONTIER) {
        truncated = true;
        break;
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
  if (params.audience_scope === "enclave_private" || params.audienceScope === "enclave_private") {
    throw new EdgeDisclosureError("FSMA0001 audience_scope=enclave_private refused in public edge runtime");
  }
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

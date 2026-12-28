import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { hashFshiTerm } from "../src/edge_fshi.ts";
import { handleEdgeRequest } from "../src/edge_router.ts";
import {
  EdgeBudgetError,
  EdgeR2Transport,
  MAX_BRIDGE_BYTES,
  MAX_ISOLATE_MEMORY_BYTES,
  MAX_RANGE_BYTES,
  MAX_SUBREQUESTS,
  coalesceRanges,
  compactExactKey,
  crc32c,
  exactKeyShardId,
  type EdgeR2BucketLike,
} from "../src/edge_transport.ts";

const RELEASE_ID = "a".repeat(64);
const OTHER_RELEASE = "b".repeat(64);
const PUB_URL = `https://congressional-data.spicygov.ai/viewer-publications/releases/${RELEASE_ID}/manifest.json`;
const RELEASE_PREFIX = `viewer-publications/releases/${RELEASE_ID}`;

interface StoredObject {
  bytes: Uint8Array;
  etag?: string;
  contentEncoding?: string;
}

class FakeR2Bucket implements EdgeR2BucketLike {
  readonly objects = new Map<string, StoredObject>();
  gets = 0;

  put(key: string, data: Uint8Array | string, meta: { etag?: string; contentEncoding?: string } = {}): void {
    const bytes = typeof data === "string" ? new TextEncoder().encode(data) : new Uint8Array(data);
    this.objects.set(key, { bytes, etag: meta.etag ?? `"etag-${key}"`, contentEncoding: meta.contentEncoding });
  }

  async get(key: string, options?: { range?: { offset: number; length: number } }) {
    this.gets += 1;
    const entry = this.objects.get(key);
    if (!entry) return null;
    const slice = options?.range
      ? entry.bytes.subarray(options.range.offset, options.range.offset + options.range.length)
      : entry.bytes;
    return {
      size: entry.bytes.byteLength,
      etag: entry.etag,
      httpMetadata: entry.contentEncoding ? { contentEncoding: entry.contentEncoding } : undefined,
      arrayBuffer: async () => slice.slice().buffer,
    };
  }
}

function buildPythonEdgeFixture(): { bucket: FakeR2Bucket; nodeIds: Record<string, number> } {
  const dir = mkdtempSync(path.join(tmpdir(), "ct-edge-fixture-"));
  try {
    const repoRoot = path.resolve(import.meta.dirname, "../../../..");
    const pythonBin = path.join(repoRoot, ".venv/bin/python");
    const script = `
import json, sys
from pathlib import Path
from viewer_publication.archive_edge_graph import build_edge_graph, export_edge_graph
out = Path(sys.argv[1])
tables = {
    'members': [
        {'bioguide_id': 'M000001', 'terms': [{'state': 'CA'}]},
        {'bioguide_id': 'M000002', 'terms': [{'state': 'CA'}]},
    ],
    'people': [{'person_key': 'p1', 'bioguide_id': 'M000001'}],
    'witnesses': [{'witness_key': 'w1', 'event_id': '118001', 'person_key': 'p1', 'last_listed_on': '2024-03-01'}],
    'organizations': [
        {'org_id': 'orgA', 'parent_org_id': 'orgB'},
        {'org_id': 'orgB', 'parent_org_id': 'orgA'},
    ],
    'organization_ids': [{'org_id': 'orgA', 'scheme': 'EIN', 'value': '12-3456789'}],
    'meetings': [{'event_id': '118001', 'chamber': 'House', 'committees': [{'system_code': 'hsag00'}], 'subject_keys': ['118-hr-1']}],
    'bills': [{'bill_id': '118-hr-1', 'sponsor_bioguide_id': 'M000001', 'committees': ['hsag00']}],
    'nominations': [{'nomination_id': '118-pn-1', 'committees': ['hsag00']}],
    'committees': [{'system_code': 'hsag00', 'chamber': 'House'}],
    'rosters': [{'congress': 118, 'system_code': 'hsag00', 'bioguide_id': 'M000001'}],
    'roll_call_votes': [{'vote_id': '118-h-1', 'chamber': 'House', 'bill_id': '118-hr-1'}],
    'member_votes': [{'vote_id': '118-h-1', 'member_key': 'M000001', 'bioguide_id': 'M000001', 'state': 'CA'}],
    'detail': [
        {'link_key': 'd1', 'package_id': 'CHRG-118hhrg1', 'version_keys': ['v1'], 'meeting_keys': ['118001'], 'cited_reference': ['public_law:117-58']},
        {'link_key': 'd2', 'package_id': 'CHRG-118hhrg1', 'version_keys': ['v1'], 'meeting_keys': ['118001']},
    ],
}
g = build_edge_graph(tables, release_id='${RELEASE_ID}')
export_edge_graph(g, out, shard_count=4)
print(json.dumps({k: i for i, k in enumerate(g.node_keys)}))
`;
    const stdout = execFileSync(pythonBin, ["-c", script, dir], { encoding: "utf8" });
    const nodeIds = JSON.parse(stdout.trim()) as Record<string, number>;
    const bucket = new FakeR2Bucket();
    const walk = (cur: string) => {
      for (const entry of readdirSync(cur)) {
        const full = path.join(cur, entry);
        if (statSync(full).isDirectory()) walk(full);
        else {
          const rel = path.relative(dir, full).split(path.sep).join("/");
          bucket.put(`${RELEASE_PREFIX}/${rel}`, new Uint8Array(readFileSync(full)));
        }
      }
    };
    walk(dir);
    return { bucket, nodeIds };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

function encodeVarint(n: number): number[] {
  const out: number[] = [];
  let v = n >>> 0;
  while (v >= 0x80) {
    out.push((v & 0x7f) | 0x80);
    v >>>= 7;
  }
  out.push(v);
  return out;
}

function buildFshiMetadataFixture(bucket: FakeR2Bucket, seed: bigint, term: string, postings: Array<[number, number]>): void {
  const bucketBytes = 4096;
  const numBuckets = 4;
  const { fp64, b1 } = hashFshiTerm(seed, term, numBuckets);

  // Build inline posting payload: df (u32 LE) + varint doc delta + u8 impact.
  const pBytes: number[] = [0, 0, 0, 0];
  let prev = 0;
  for (const [docId, impact] of postings) {
    pBytes.push(...encodeVarint(docId - prev), impact);
    prev = docId;
  }
  const payload = new Uint8Array(pBytes);
  new DataView(payload.buffer).setUint32(0, postings.length, true);

  // Build valid C2HB bucket containing one sorted 14-byte slot.
  const rawBucket = new Uint8Array(bucketBytes);
  rawBucket.set([0x43, 0x32, 0x48, 0x42], 0); // "C2HB"
  const bdv = new DataView(rawBucket.buffer);
  const dataOff = 16 + 14;
  bdv.setUint16(4, 1, true); // nSlots
  bdv.setUint16(6, dataOff + payload.byteLength, true); // usedBytes
  bdv.setUint32(8, 0, true); // overflowHint
  bdv.setUint32(16, Number(fp64 & 0xffffffffn), true);
  bdv.setUint32(20, Number((fp64 >> 32n) & 0xffffffffn), true);
  bdv.setUint16(24, dataOff, true); // offset (inline, flag=0)
  bdv.setUint16(26, payload.byteLength, true);
  bdv.setUint16(28, 0x4000, true); // fp16(2.0)
  rawBucket.set(payload, dataOff);
  const calcCrc = crc32c(rawBucket.subarray(16), crc32c(rawBucket.subarray(0, 12)));
  bdv.setUint32(12, calcCrc, true);

  const bucketsFile = new Uint8Array(bucketBytes * numBuckets);
  bucketsFile.set(rawBucket, b1 * bucketBytes);

  const headerJson = new TextEncoder().encode(JSON.stringify({
    schemaVersion: 1,
    audienceScope: "public",
    bucketBytes,
    numBuckets,
    valCodec: "impact_global_u8",
    hashSeed: `0x${seed.toString(16).padStart(16, "0")}`,
  }));
  const metaFile = new Uint8Array(16 + headerJson.byteLength);
  metaFile.set(new TextEncoder().encode("FSHI0001"), 0);
  new DataView(metaFile.buffer).setBigUint64(8, BigInt(headerJson.byteLength), true);
  metaFile.set(headerJson, 16);

  bucket.put(`${RELEASE_PREFIX}/ct_metadata/edge_search_manifest.json`, JSON.stringify({
    release_id: RELEASE_ID,
    format: "FSHI0001",
    metaUrl: "sparse_hi.meta.bin",
    bucketsUrl: "sparse_hi.buckets.bin",
  }));
  bucket.put(`${RELEASE_PREFIX}/ct_metadata/sparse_hi.meta.bin`, metaFile);
  bucket.put(`${RELEASE_PREFIX}/ct_metadata/sparse_hi.buckets.bin`, bucketsFile);
}

test("cross-language Python -> Worker parity for /v1/resolve, /v1/graph/{neighbors,paths,macro}", async () => {
  const { bucket, nodeIds } = buildPythonEdgeFixture();
  const env = { EDGE_BUCKET: bucket, publication: async () => PUB_URL };
  const noFallback = async (): Promise<Response> => {
    throw new Error("Container fallback must not run when R2 edge objects are present");
  };

  // Parity check for CRC32C & exact-key shard ID
  assert.equal(crc32c(new TextEncoder().encode("123456789")), 0xe3069283);
  assert.equal(compactExactKey("Straße"), "strasse");
  assert.ok((await exactKeyShardId("membersm000001", 4)) < 4);

  // /v1/resolve
  const resResolve = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, dataset: "members", key: "M000001" }),
    }),
    env,
    noFallback,
  );
  assert.equal(resResolve.status, 200);
  assert.equal(resResolve.headers.get("X-Congress-Edge-Source"), "r2-range");
  assert.equal(resResolve.headers.get("Cache-Control"), "public, max-age=300, immutable");
  assert.ok(resResolve.headers.get("ETag"));
  const resolveBody = await resResolve.json() as { hits: Array<{ nodeId: number; nodeKey: string }> };
  assert.equal(resolveBody.hits[0].nodeId, nodeIds["members:M000001"]);

  // /v1/graph/neighbors with inverse polarity & hub cap truncation indicator
  const resNbr = await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/neighbors", {
      method: "POST",
      body: JSON.stringify({
        release_id: RELEASE_ID,
        nodeId: nodeIds["members:M000001"],
        direction: "inverse",
        maxHubDegree: 1,
      }),
    }),
    env,
    noFallback,
  );
  assert.equal(resNbr.status, 200);
  const nbrBody = await resNbr.json() as {
    truncated: boolean;
    totalDegree: number;
    returnedCount: number;
    neighbors: Array<{ direction: string; asserted: boolean }>;
  };
  assert.equal(nbrBody.truncated, true);
  assert.ok(nbrBody.totalDegree > 1);
  assert.equal(nbrBody.returnedCount, 1);
  assert.equal(nbrBody.neighbors[0].direction, "inverse");
  assert.equal(nbrBody.neighbors[0].asserted, false);

  // /v1/graph/neighbors reprint flagging & excludeReprints filter
  const d1WithRep = await (await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/neighbors", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, nodeId: nodeIds["detail:d1"], direction: "forward" }),
    }),
    env,
    noFallback,
  )).json() as { neighbors: Array<{ reprint: boolean; target: number }> };
  assert.ok(d1WithRep.neighbors.some((n) => n.reprint && n.target === nodeIds["detail:d2"]));
  const d1NoRep = await (await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/neighbors", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, nodeId: nodeIds["detail:d1"], direction: "forward", excludeReprints: true }),
    }),
    env,
    noFallback,
  )).json() as { neighbors: Array<{ reprint: boolean }> };
  assert.ok(d1NoRep.neighbors.every((n) => !n.reprint));

  // /v1/graph/paths cycle termination & conduit transit blocking
  const pathsBlocked = await (await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/paths", {
      method: "POST",
      body: JSON.stringify({
        release_id: RELEASE_ID,
        startId: nodeIds["members:M000001"],
        targetId: nodeIds["members:M000002"],
        maxHops: 2,
        blockConduitTransit: true,
      }),
    }),
    env,
    noFallback,
  )).json() as { paths: number[][]; conduitBlocked: number };
  assert.deepEqual(pathsBlocked.paths, []);
  assert.ok(pathsBlocked.conduitBlocked >= 1);

  const pathsOpen = await (await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/paths", {
      method: "POST",
      body: JSON.stringify({
        release_id: RELEASE_ID,
        startId: nodeIds["members:M000001"],
        targetId: nodeIds["members:M000002"],
        maxHops: 2,
        blockConduitTransit: false,
      }),
    }),
    env,
    noFallback,
  )).json() as { paths: number[][] };
  assert.ok(pathsOpen.paths.some((p) => p.includes(nodeIds["state:CA"])));

  // /v1/graph/macro (0 B WASM FSMA0001)
  const macroRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/macro", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, top_k: 5 }),
    }),
    env,
    noFallback,
  );
  assert.equal(macroRes.status, 200);
  const macroBody = await macroRes.json() as { wasmBytes: number; supernodeCount: number };
  assert.equal(macroBody.wasmBytes, 0);
  assert.ok(macroBody.supernodeCount >= 10);
});

test("$0 lexical FSHI0001 search succeeds and rejects paid semantic/hybrid/autoEmbed requests", async () => {
  const bucket = new FakeR2Bucket();
  buildFshiMetadataFixture(bucket, 0x0102030405060708n, "hearing", [[12, 200], [42, 100]]);
  const env = { EDGE_BUCKET: bucket, publication: async () => PUB_URL };
  const noFallback = async (): Promise<Response> => {
    throw new Error("Container fallback must not run");
  };

  const ok = await handleEdgeRequest(
    new Request("https://edge.example/v1/search", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, query: "hearing", limit: 5 }),
    }),
    env,
    noFallback,
  );
  assert.equal(ok.status, 200);
  const body = await ok.json() as {
    mode: string;
    indexFormat: string;
    costTier: string;
    paidQuotaUsed: boolean;
    hits: Array<{ docId: number; score: number }>;
  };
  assert.equal(body.mode, "lexical");
  assert.equal(body.indexFormat, "FSHI0001");
  assert.equal(body.costTier, "$0");
  assert.equal(body.paidQuotaUsed, false);
  assert.equal(body.hits[0].docId, 12);
  assert.equal(body.hits[1].docId, 42);

  for (const bad of [
    { query: "hearing", mode: "semantic" },
    { query: "hearing", mode: "hybrid" },
    { query: "hearing", autoEmbed: true },
    { query: "hearing", queryVector: [0.1, 0.2] },
  ]) {
    const refused = await handleEdgeRequest(
      new Request("https://edge.example/v1/search", { method: "POST", body: JSON.stringify(bad) }),
      env,
      noFallback,
    );
    assert.equal(refused.status, 400);
    assert.equal(((await refused.json()) as { error: string }).error, "semantic_search_disabled");
  }
});

test("enforces release mismatch 409, missing R2 clean container fallback, Content-Encoding refusal, and hard caps", async () => {
  const emptyBucket = new FakeR2Bucket();
  let fallbacks = 0;
  const fallback = async () => {
    fallbacks += 1;
    return Response.json({ servedBy: "container" });
  };

  // Missing R2 object cleanly falls back to container
  const fbRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/search", {
      method: "POST",
      body: JSON.stringify({ query: "hearing" }),
    }),
    { EDGE_BUCKET: emptyBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(fallbacks, 1);
  assert.equal(fbRes.headers.get("X-Congress-Edge-Source"), "container-fallback");
  assert.equal(fbRes.headers.get("X-Congress-Edge-Fallback-Reason"), "r2_object_missing");
  assert.equal(fbRes.headers.get("Cache-Control"), "no-store");

  // Unbound EDGE_BUCKET cleanly falls back to container
  const unboundRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", {
      method: "POST",
      body: JSON.stringify({ key: "members:M1" }),
    }),
    { publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(fallbacks, 2);
  assert.equal(unboundRes.headers.get("X-Congress-Edge-Fallback-Reason"), "bucket_unbound");

  // Release mismatch fails closed with 409 (never falls back to hide mismatch)
  const mismatch = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", {
      method: "POST",
      body: JSON.stringify({ release_id: OTHER_RELEASE, key: "members:M1" }),
    }),
    { EDGE_BUCKET: emptyBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(mismatch.status, 409);
  assert.equal(fallbacks, 2);

  // Hard edge ceiling guards
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxSubrequests: MAX_SUBREQUESTS + 1 }), EdgeBudgetError);
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxMemoryBytes: MAX_ISOLATE_MEMORY_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxRangeBytes: MAX_RANGE_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxBridgeBytes: MAX_BRIDGE_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => coalesceRanges([{ start: 0, end: 100 }], { maxBridgeBytes: MAX_BRIDGE_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => coalesceRanges([{ start: 0, end: MAX_RANGE_BYTES + 1 }]), EdgeBudgetError);

  // Subrequest cap & non-identity Content-Encoding refusal
  const tinyBucket = new FakeR2Bucket();
  tinyBucket.put("obj", new Uint8Array(64), { contentEncoding: "gzip" });
  const gzipTransport = new EdgeR2Transport(tinyBucket);
  await assert.rejects(() => gzipTransport.getWholeBytes("obj"), /Content-Encoding/);

  tinyBucket.put("ok", new Uint8Array(32));
  const subTransport = new EdgeR2Transport(tinyBucket, { maxSubrequests: 1 });
  await subTransport.getWholeBytes("ok");
  await assert.rejects(() => subTransport.getWholeBytes("ok"), EdgeBudgetError);

  // enclave_private FSMA0001 refusal returns 403
  const privBucket = new FakeR2Bucket();
  const privMeta = new TextEncoder().encode(JSON.stringify({ nodes: 0, edges: 0, params: { audience_scope: "enclave_private" } }));
  const privFsma = new Uint8Array(24 + privMeta.byteLength);
  privFsma.set(new TextEncoder().encode("FSMA0001"), 0);
  const pdv = new DataView(privFsma.buffer);
  pdv.setUint16(8, 1, true);
  pdv.setUint32(12, privMeta.byteLength, true);
  privFsma.set(privMeta, 24);
  privBucket.put(`${RELEASE_PREFIX}/edge_graph_manifest.json`, JSON.stringify({
    release_id: RELEASE_ID,
    audienceScope: "public",
    nodes: 0,
    edges: 0,
    halfEdges: 0,
    assets: {
      graph: { url: "graph.bin" },
      graphMeta: { url: "graph.meta.json" },
      macroAtlas: { url: "graph.fsma" },
    },
  }));
  privBucket.put(`${RELEASE_PREFIX}/graph.meta.json`, JSON.stringify({ format: "csr-v2", nodes: 0, edges: 0 }));
  privBucket.put(`${RELEASE_PREFIX}/graph.bin`, new Uint8Array(32));
  privBucket.put(`${RELEASE_PREFIX}/graph.fsma`, privFsma);
  const privRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/macro", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID }),
    }),
    { EDGE_BUCKET: privBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(privRes.status, 403);
  assert.equal(((await privRes.json()) as { error: string }).error, "disclosure_refused");
  assert.equal(fallbacks, 2);
});

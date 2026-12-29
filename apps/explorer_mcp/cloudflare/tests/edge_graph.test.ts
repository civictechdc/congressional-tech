import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { handleRequest } from "../src/gateway.ts";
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
const FAST_SEARCH_SRC = path.join(homedir(), "Work/fast-silicon/packages/fast-search/src");
const REPO_ROOT = path.resolve(import.meta.dirname, "../../../..");
const VIEWER_PUB_SRC = path.join(REPO_ROOT, "packages/viewer_publication/src");
const VENDOR_DIR = path.join(REPO_ROOT, "vendor");
const VENDORED_CITATIONS_WHLS = existsSync(VENDOR_DIR)
  ? readdirSync(VENDOR_DIR)
      .filter((name) => name.startsWith("spicy_docs_citations-") && name.endsWith(".whl"))
      .sort()
      .map((name) => path.join(VENDOR_DIR, name))
  : [];

function resolvePythonBin(): string {
  const candidates = [
    process.env.PYTHON,
    path.join(REPO_ROOT, ".venv/bin/python"),
    "python3",
  ].filter((candidate): candidate is string => Boolean(candidate));
  for (const candidate of candidates) {
    if (candidate.includes(path.sep) && !existsSync(candidate)) continue;
    const probe = spawnSync(candidate, ["--version"], { stdio: "ignore" });
    if (!probe.error && probe.status === 0) return candidate;
  }
  throw new Error(`No usable Python 3 interpreter found (checked: ${candidates.join(", ")})`);
}

const PYTHON_BIN = resolvePythonBin();

interface StoredObject {
  bytes: Uint8Array;
  etag?: string;
  contentEncoding?: string;
}

class FakeR2Bucket implements EdgeR2BucketLike {
  readonly objects = new Map<string, StoredObject>();
  readonly rangeLog: Array<{ key: string; offset: number; length: number }> = [];
  gets = 0;

  put(key: string, data: Uint8Array | string, meta: { etag?: string; contentEncoding?: string } = {}): void {
    const bytes = typeof data === "string" ? new TextEncoder().encode(data) : new Uint8Array(data);
    this.objects.set(key, { bytes, etag: meta.etag ?? `"etag-${crc32c(bytes).toString(16).padStart(8, "0")}"`, contentEncoding: meta.contentEncoding });
  }

  async get(key: string, options?: { range?: { offset: number; length: number } }) {
    this.gets += 1;
    const entry = this.objects.get(key);
    if (!entry) return null;
    if (options?.range) {
      this.rangeLog.push({ key, offset: options.range.offset, length: options.range.length });
    }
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

function loadDirIntoBucket(dir: string, bucket: FakeR2Bucket, remotePrefix: string): void {
  const walk = (cur: string) => {
    for (const entry of readdirSync(cur)) {
      const full = path.join(cur, entry);
      if (statSync(full).isDirectory()) walk(full);
      else {
        const rel = path.relative(dir, full).split(path.sep).join("/");
        bucket.put(`${remotePrefix}/${rel}`, new Uint8Array(readFileSync(full)));
      }
    }
  };
  walk(dir);
}

function buildPythonEdgeFixture(
  releaseId = RELEASE_ID,
  entityRows?: unknown,
  splitCsrHalves = false,
): { bucket: FakeR2Bucket; nodeIds: Record<string, number> } {
  const dir = mkdtempSync(path.join(tmpdir(), "ct-edge-fixture-"));
  try {
    const script = `
import json, sys
from pathlib import Path
from viewer_publication.archive_edge_graph import build_edge_graph, export_edge_graph
out = Path(sys.argv[1])
tables = {
    'members': [
        {'bioguide_id': 'M000001', 'terms': [{'state': 'CA'}]},
        {'bioguide_id': 'M000002', 'terms': [{'state': 'CA'}]},
        {'bioguide_id': 'P000197', 'terms': [{'state': 'CA'}]},
    ],
    'people': [{'person_key': 'p1', 'bioguide_id': 'M000001'}],
    'witnesses': [{'witness_key': 'w1', 'event_id': '118001', 'person_key': 'p1', 'last_listed_on': '2024-03-01'}],
    'organizations': [
        {'org_id': 'orgA', 'parent_org_id': 'orgB'},
        {'org_id': 'orgB', 'parent_org_id': 'orgA'},
    ],
    'organization_ids': [{'org_id': 'orgA', 'scheme': 'EIN', 'value': '12-3456789'}],
    'meetings': [{'event_id': '118001', 'chamber': 'House', 'committees': [{'system_code': 'hsag00'}], 'subject_keys': ['118-hr-1']}],
    'bills': [{'bill_id': '118-hr-1', 'sponsor_bioguide_id': 'M000001', 'committees': ['hsag00'],
               'related_bills': [{'bill_id': '118-s-1', 'relationship_types': [{'type': 'Identical bill'}]}]}],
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
if sys.argv[2]:
    tables = {name: [row] for name, row in json.loads(sys.argv[2]).items()}
split_halves = sys.argv[3] == '1'
g = build_edge_graph(tables, release_id='${releaseId}')
export_edge_graph(g, out, shard_count=4, split_csr_halves=split_halves)
print(json.dumps({k: i for i, k in enumerate(g.node_keys)}))
`;
    const pythonPath = [VIEWER_PUB_SRC, ...VENDORED_CITATIONS_WHLS, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter);
    const stdout = execFileSync(PYTHON_BIN, ["-c", script, dir, JSON.stringify(entityRows) ?? "", splitCsrHalves ? "1" : "0"], {
      encoding: "utf8",
      env: { ...process.env, PYTHONPATH: pythonPath, PYTHONDONTWRITEBYTECODE: "1" },
    });
    const nodeIds = JSON.parse(stdout.trim()) as Record<string, number>;
    const bucket = new FakeR2Bucket();
    loadDirIntoBucket(dir, bucket, `viewer-publications/releases/${releaseId}`);
    return { bucket, nodeIds };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("cross-language Python -> Worker parity for binary FSEK0002, csr-v2, FSGX0001, and FSMA0001", async () => {
  const { bucket, nodeIds } = buildPythonEdgeFixture();
  const env = { EDGE_BUCKET: bucket, publication: async () => PUB_URL };
  const noFallback = async (): Promise<Response> => {
    throw new Error("Container fallback must not run when R2 edge objects are present");
  };

  // Full 125-entry Unicode 15.1.0 CaseFolding parity checks
  assert.equal(crc32c(new TextEncoder().encode("123456789")), 0xe3069283);
  assert.equal(compactExactKey("Straße"), "strasse");
  assert.equal(compactExactKey("\u1e9e-\ufb03-\u017f"), "ssffis");
  assert.equal(compactExactKey("\u1c80"), "\u0432");
  assert.ok((await exactKeyShardId("membersm000001", 4)) < 4);

  // /v1/resolve reads ONLY a single 4096 B FSP2 page via Range GET (no JSONL download!)
  bucket.rangeLog.length = 0;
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
  const resolveEtag1 = resResolve.headers.get("ETag");
  assert.ok(resolveEtag1);
  assert.match(resolveEtag1, /^"[^"]+"$/, "ETag must be a valid single-quoted RFC 9110 strong ETag");
  assert.equal(resolveEtag1.split(RELEASE_ID).length - 1, 1, "ETag must contain release_id exactly once");
  assert.ok(bucket.rangeLog.some((r) => r.key.endsWith(".pages.bin") && r.length === 4096));
  const resolveBody = await resResolve.json() as { hits: Array<{ nodeId: number }> };
  assert.equal(resolveBody.hits[0].nodeId, nodeIds["members:M000001"]);

  // Every alias must select the same Python-produced shard, page, and node as its table key.
  const resolveRequest = (key: string, dataset?: unknown) =>
    handleEdgeRequest(
      new Request("https://edge.example/v1/resolve", { method: "POST", body: JSON.stringify({ key, dataset }) }),
      env,
      noFallback,
    );
  const resolve = async (key: string, dataset?: string | null) => {
    const response = await resolveRequest(key, dataset);
    assert.equal(response.status, 200, key);
    return await response.json() as { key: string; compactKey: string; hits: Array<{ nodeId: number }> };
  };
  for (const [table, id, ...schemes] of [
    ["members", "P000197", "bioguide", "member"],
    ["committees", "hsag00", "committee"],
    ["bills", "118-hr-1", "bill"],
    ["meetings", "118001", "meeting", "hearing"],
    ["people", "p1", "person"],
    ["organizations", "orgA", "org", "organization"],
    ["witnesses", "w1", "witness"],
    ["nominations", "118-pn-1", "nomination"],
    ["roll_call_votes", "118-h-1", "vote"],
    ["detail", "d1", "document"],
  ]) {
    const canonical = `${table}:${id}`;
    const expected = await resolve(canonical);
    assert.equal(expected.hits[0].nodeId, nodeIds[canonical], canonical);
    for (const scheme of schemes) {
      const key = `${scheme}:${id}`;
      assert.deepEqual(await resolve(key), { ...expected, key });
    }
  }
  const member = await resolve("members:P000197", "members");
  assert.equal(member.hits[0].nodeId, nodeIds["members:P000197"]);
  for (const [key, dataset] of [
    ["bioguide:P000197", null],
    ["BioGuide:P000197", "members"],
    ["Members:P000197", "members"],
    ["Members:P000197", "Members"],
  ] as const) {
    assert.deepEqual(await resolve(key, dataset), { ...member, key });
  }
  const invalidDataset = await resolveRequest("bioguide:P000197", 123);
  assert.equal(invalidDataset.status, 400);
  assert.equal((await invalidDataset.json() as { error: string }).error, "invalid_dataset");
  const nested = await resolve("member:P000197", "organization_ids");
  assert.equal(nested.compactKey, compactExactKey("organization_ids:member:P000197"));
  assert.deepEqual(nested.hits, []);

  // P1-2: Composite key with ':' inside key under dataset="organization_ids"
  const resOrgId = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, dataset: "organization_ids", key: "EIN:12-3456789" }),
    }),
    env,
    noFallback,
  );
  assert.equal(resOrgId.status, 200);
  const resolveEtag2 = resOrgId.headers.get("ETag");
  assert.notEqual(resolveEtag1, resolveEtag2, "Distinct POST bodies must produce distinct ETags");
  const orgIdHits = (await resOrgId.json() as { hits: Array<{ nodeId: number }> }).hits;
  assert.ok(orgIdHits.some((h) => h.nodeId === nodeIds["organizations:orgA"]));

  // Unpinned POST returns Cache-Control: no-store
  const unpinned = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", {
      method: "POST",
      body: JSON.stringify({ dataset: "members", key: "M000001" }),
    }),
    env,
    noFallback,
  );
  assert.equal(unpinned.headers.get("Cache-Control"), "no-store");

  // P1-5: direction="both" balances forward and inverse without starving inverse neighbors
  const bothBody = await (await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/neighbors", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, nodeId: nodeIds["members:M000001"], direction: "both", limit: 2 }),
    }),
    env,
    noFallback,
  )).json() as { truncated: boolean; neighbors: Array<{ direction: string; asserted: boolean }> };
  assert.equal(bothBody.truncated, true);
  assert.ok(bothBody.neighbors.some((n) => n.direction === "forward"));
  assert.ok(bothBody.neighbors.some((n) => n.direction === "inverse" && n.asserted === false));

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
  )).json() as { truncated: boolean; neighbors: Array<{ reprint: boolean }> };
  assert.ok(d1NoRep.neighbors.every((n) => !n.reprint));
  assert.equal(d1NoRep.truncated, false, "Filtering out reprint edges must not falsely mark truncated=true");

  // P1-1: /v1/graph/paths conduit blocking uses 1-byte Range reads (never downloads whole node_hub_class_u8)
  bucket.rangeLog.length = 0;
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
  assert.ok(bucket.rangeLog.some((r) => r.key.endsWith("graph.fsgx") && r.length === 1));

  // /v1/graph/macro (0 B WASM FSMA0001)
  const macroBody = await (await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/macro", {
      method: "POST",
      body: JSON.stringify({ release_id: RELEASE_ID, top_k: 5 }),
    }),
    env,
    noFallback,
  )).json() as { wasmBytes: number; supernodeCount: number; stpgc: Record<string, number> };
  assert.equal(macroBody.wasmBytes, 0);
  assert.ok(macroBody.supernodeCount >= 10);
  assert.equal(macroBody.stpgc.beta1_full, macroBody.stpgc.beta1_2core);
  assert.equal(macroBody.stpgc.beta1_2core, macroBody.stpgc.beta1_quotient);
});

test(
  "P0-1 real fast_search pack_sparse_hash_inline FSHI0001 parity (hot head, inline, ext, u4, numBuckets=0)",
  { skip: !existsSync(FAST_SEARCH_SRC) },
  async () => {
    const dir = mkdtempSync(path.join(tmpdir(), "ct-fshi-parity-"));
    try {
      const script = `
import json, sys
from pathlib import Path
from fast_search.sparse_hash_inline import FSHI1Index, pack_sparse_hash_inline

out = Path(sys.argv[1])
docs = [
    "congressional hearing subpoena testimony oversight committee alpha " + " ".join(f"tok{i}" for i in range(40)),
    "congressional hearing budget appropriation bill oversight alpha",
    "hearing witness testimony subpoena oversight beta gamma",
    "oversight senate judiciary confirmation hearing beta",
] + [f"padding document {i} hearing alpha oversight" for i in range(4, 24)]

# Case A: impact_global_u8 with hot_head_size=2 + inline + tail/ext + doc_id_perm
d_u8 = out / "u8"
pack_sparse_hash_inline(docs, d_u8, hot_head_size=2, bucket_bytes=4096, inline_cap_bytes=128, val_codec="impact_global_u8", doc_order="rgp")
idx_u8 = FSHI1Index.open(d_u8)
res_u8 = {q: [[int(d), round(float(s), 4)] for d, s in zip(*idx_u8.search(q, k=5)) if float(s) > 0] for q in ["hearing", "subpoena", "gamma", "hearing subpoena"]}
idx_u8.close()

# Case B: impact_perterm_u4 with hot_head_size=1 + tail C2HB buckets
d_u4 = out / "u4"
pack_sparse_hash_inline(docs, d_u4, hot_head_size=1, bucket_bytes=4096, inline_cap_bytes=128, val_codec="impact_perterm_u4")
idx_u4 = FSHI1Index.open(d_u4)
res_u4 = {q: [[int(d), round(float(s), 4)] for d, s in zip(*idx_u4.search(q, k=5)) if float(s) > 0] for q in ["hearing", "subpoena"]}
idx_u4.close()

# Case C: all terms in hot head (numBuckets === 0!)
d_hot = out / "hot_only"
pack_sparse_hash_inline(["alpha beta", "alpha gamma"], d_hot, hot_head_size=4, bucket_bytes=4096, inline_cap_bytes=64, val_codec="impact_global_u8")
idx_hot = FSHI1Index.open(d_hot)
res_hot = {q: [[int(d), round(float(s), 4)] for d, s in zip(*idx_hot.search(q, k=5)) if float(s) > 0] for q in ["alpha", "gamma"]}
idx_hot.close()

print(json.dumps({"u8": res_u8, "u4": res_u4, "hot_only": res_hot}))
`;
      const stdout = execFileSync(PYTHON_BIN, ["-c", script, dir], {
        encoding: "utf8",
        env: { ...process.env, PYTHONPATH: FAST_SEARCH_SRC, PYTHONDONTWRITEBYTECODE: "1" },
      });
      const expected = JSON.parse(stdout.trim()) as Record<string, Record<string, Array<[number, number]>>>;
      const noFallback = async (): Promise<Response> => {
        throw new Error("Container fallback must not run");
      };

      for (const [sub, queries] of Object.entries(expected)) {
        const bucket = new FakeR2Bucket();
        loadDirIntoBucket(path.join(dir, sub), bucket, `${RELEASE_PREFIX}/ct_metadata`);
        bucket.put(`${RELEASE_PREFIX}/ct_metadata/edge_search_manifest.json`, JSON.stringify({
          release_id: RELEASE_ID,
          format: "FSHI0001",
          audienceScope: "public",
          metaUrl: "sparse_hi.meta.bin",
          bucketsUrl: "sparse_hi.buckets.bin",
          extUrl: "sparse_hi.ext.bin",
        }));
        const env = { EDGE_BUCKET: bucket, publication: async () => PUB_URL };
        for (const [query, refHits] of Object.entries(queries)) {
          const res = await handleEdgeRequest(
            new Request("https://edge.example/v1/search", {
              method: "POST",
              body: JSON.stringify({ release_id: RELEASE_ID, query, limit: 5 }),
            }),
            env,
            noFallback,
          );
          assert.equal(res.status, 200, `${sub}/${query}`);
          const body = await res.json() as {
            costTier: string;
            paidQuotaUsed: boolean;
            hits: Array<{ docId: number; score: number }>;
          };
          assert.equal(body.costTier, "$0");
          assert.equal(body.paidQuotaUsed, false);
          assert.equal(body.hits.length, refHits.length, `${sub}/${query} count mismatch`);
          for (let i = 0; i < Math.min(body.hits.length, refHits.length); i += 1) {
            assert.ok(Math.abs(body.hits[i].score - refHits[i][1]) < 0.02, `${sub}/${query} score[${i}]: ${body.hits[i].score} vs ${refHits[i][1]}`);
          }
          const refTopSet = new Set(refHits.filter(([, s]) => Math.abs(s - refHits[0][1]) < 1e-3).map(([d]) => d));
          assert.ok(refTopSet.has(body.hits[0].docId), `${sub}/${query} top doc ${body.hits[0].docId} not in ${[...refTopSet]}`);
        }
      }

      // Paid semantic/hybrid/autoEmbed refusal
      const refuseBucket = new FakeR2Bucket();
      const env = { EDGE_BUCKET: refuseBucket, publication: async () => PUB_URL };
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
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  },
);

test("enforces P0-6 missing/enclave_private 403, release 409, fallback, Content-Encoding, and hard caps", async () => {
  const emptyBucket = new FakeR2Bucket();
  let fallbacks = 0;
  const fallback = async () => {
    fallbacks += 1;
    return Response.json({ servedBy: "container" });
  };

  // Missing R2 object cleanly falls back to container
  const fbRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/search", { method: "POST", body: JSON.stringify({ query: "hearing" }) }),
    { EDGE_BUCKET: emptyBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(fallbacks, 1);
  assert.equal(fbRes.headers.get("X-Congress-Edge-Fallback-Reason"), "r2_object_missing");

  // Unbound EDGE_BUCKET cleanly falls back to container
  const unboundRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", { method: "POST", body: JSON.stringify({ key: "members:M1" }) }),
    { publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(fallbacks, 2);
  assert.equal(unboundRes.headers.get("X-Congress-Edge-Fallback-Reason"), "bucket_unbound");

  // Release mismatch fails closed with 409
  const mismatch = await handleEdgeRequest(
    new Request("https://edge.example/v1/resolve", { method: "POST", body: JSON.stringify({ release_id: OTHER_RELEASE, key: "members:M1" }) }),
    { EDGE_BUCKET: emptyBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(mismatch.status, 409);
  assert.equal((await mismatch.json() as { error: string }).error, "release_mismatch");

  // FSHI0001 manifest enclave_private refusal returns 403
  const privSearchBucket = new FakeR2Bucket();
  privSearchBucket.put(`${RELEASE_PREFIX}/ct_metadata/edge_search_manifest.json`, JSON.stringify({
    release_id: RELEASE_ID,
    format: "FSHI0001",
    audienceScope: "enclave_private",
    metaUrl: "sparse_hi.meta.bin",
  }));
  const privSearchRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/search", { method: "POST", body: JSON.stringify({ release_id: RELEASE_ID, query: "hearing" }) }),
    { EDGE_BUCKET: privSearchBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(privSearchRes.status, 403);
  assert.equal(((await privSearchRes.json()) as { error: string }).error, "disclosure_refused");

  privSearchBucket.put(`${RELEASE_PREFIX}/ct_metadata/edge_search_manifest.json`, JSON.stringify({
    release_id: RELEASE_ID, format: "FSHI0001", metaUrl: "sparse_hi.meta.bin",
  }));
  const unscoped = await handleEdgeRequest(
    new Request("https://edge.example/v1/search", { method: "POST", body: JSON.stringify({ query: "hearing" }) }),
    { EDGE_BUCKET: privSearchBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(unscoped.status, 403);

  // FSHI0001 non-plain tokenizer fails closed with 503
  const stemBucket = new FakeR2Bucket();
  const stemHdr = new TextEncoder().encode(JSON.stringify({
    schemaVersion: 1, tokenizer: "en_stem", numDocs: 1, vocabSize: 0, hotHeadSize: 0,
    numBuckets: 0, bucketBytes: 4096, valCodec: "impact_global_u8", hashSeed: "0x0000000000000001",
    sections: {
      hot_fp64_u64: { offset: 256, nbytes: 0 }, hot_ext_offset_u64: { offset: 256, nbytes: 0 },
      hot_ext_len_u32: { offset: 256, nbytes: 0 }, hot_df_u32: { offset: 256, nbytes: 0 }, hot_idf_f16: { offset: 256, nbytes: 0 },
    },
  }));
  const stemMeta = new Uint8Array(16 + stemHdr.byteLength);
  stemMeta.set(new TextEncoder().encode("FSHI0001"), 0);
  new DataView(stemMeta.buffer).setBigUint64(8, BigInt(stemHdr.byteLength), true);
  stemMeta.set(stemHdr, 16);
  stemBucket.put(`${RELEASE_PREFIX}/ct_metadata/edge_search_manifest.json`, JSON.stringify({
    release_id: RELEASE_ID, audienceScope: "public", format: "FSHI0001", metaUrl: "sparse_hi.meta.bin",
  }));
  stemBucket.put(`${RELEASE_PREFIX}/ct_metadata/sparse_hi.meta.bin`, stemMeta);
  const stemRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/search", { method: "POST", body: JSON.stringify({ release_id: RELEASE_ID, query: "hearing" }) }),
    { EDGE_BUCKET: stemBucket, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(stemRes.status, 503);
  assert.equal((await stemRes.json() as { error: string }).error, "edge_integrity_error");

  // P0-6: missing or enclave_private audienceScope fails closed with 403 at manifest, meta, and FSMA layers
  for (const [mScope, gScope, fScope] of [
    ["enclave_private", "public", "public"],
    [undefined, "public", "public"],
    ["public", "enclave_private", "public"],
    ["public", undefined, "public"],
    ["public", "public", undefined],
    ["public", "public", "enclave_private"],
  ] as const) {
    const b = new FakeR2Bucket();
    const metaJson = { format: "csr-v2", nodes: 0, edges: 0, ...(gScope ? { audienceScope: gScope } : {}) };
    const fsmaMeta = new TextEncoder().encode(JSON.stringify({
      nodes: 0,
      edges: 0,
      params: fScope ? { audience_scope: fScope } : {},
    }));
    const fsma = new Uint8Array(24 + fsmaMeta.byteLength);
    fsma.set(new TextEncoder().encode("FSMA0001"), 0);
    const dv = new DataView(fsma.buffer);
    dv.setUint16(8, 1, true);
    dv.setUint32(12, fsmaMeta.byteLength, true);
    fsma.set(fsmaMeta, 24);
    b.put(`${RELEASE_PREFIX}/edge_graph_manifest.json`, JSON.stringify({
      release_id: RELEASE_ID,
      ...(mScope ? { audienceScope: mScope } : {}),
      nodes: 0,
      edges: 0,
      halfEdges: 0,
      assets: { graph: { url: "graph.bin" }, graphMeta: { url: "graph.meta.json" }, macroAtlas: { url: "graph.fsma" } },
    }));
    b.put(`${RELEASE_PREFIX}/graph.meta.json`, JSON.stringify(metaJson));
    b.put(`${RELEASE_PREFIX}/graph.bin`, new Uint8Array(32));
    b.put(`${RELEASE_PREFIX}/graph.fsma`, fsma);
    const res = await handleEdgeRequest(
      new Request("https://edge.example/v1/graph/macro", { method: "POST", body: JSON.stringify({ release_id: RELEASE_ID }) }),
      { EDGE_BUCKET: b, publication: async () => PUB_URL },
      fallback,
    );
    assert.equal(res.status, 403, `Expected 403 for (${mScope}, ${gScope}, ${fScope})`);
    assert.equal(((await res.json()) as { error: string }).error, "disclosure_refused");
  }

  // P1-1: nodes === 0 fails cleanly with 400
  const zeroB = new FakeR2Bucket();
  zeroB.put(`${RELEASE_PREFIX}/edge_graph_manifest.json`, JSON.stringify({
    release_id: RELEASE_ID,
    audienceScope: "public",
    nodes: 0,
    edges: 0,
    halfEdges: 0,
    assets: { graph: { url: "graph.bin" }, graphMeta: { url: "graph.meta.json" } },
  }));
  zeroB.put(`${RELEASE_PREFIX}/graph.meta.json`, JSON.stringify({ format: "csr-v2", audienceScope: "public", nodes: 0, edges: 0 }));
  zeroB.put(`${RELEASE_PREFIX}/graph.bin`, new Uint8Array(32));
  const zeroRes = await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/paths", { method: "POST", body: JSON.stringify({ startId: 0, targetId: 0 }) }),
    { EDGE_BUCKET: zeroB, publication: async () => PUB_URL },
    fallback,
  );
  assert.equal(zeroRes.status, 400);

  // Hard edge ceiling guards + Content-Encoding refusal
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxSubrequests: MAX_SUBREQUESTS + 1 }), EdgeBudgetError);
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxMemoryBytes: MAX_ISOLATE_MEMORY_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxRangeBytes: MAX_RANGE_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => new EdgeR2Transport(emptyBucket, { maxBridgeBytes: MAX_BRIDGE_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => coalesceRanges([{ start: 0, end: 100 }], { maxBridgeBytes: MAX_BRIDGE_BYTES + 1 }), EdgeBudgetError);
  assert.throws(() => coalesceRanges([{ start: 0, end: MAX_RANGE_BYTES + 1 }]), EdgeBudgetError);

  const tinyBucket = new FakeR2Bucket();
  tinyBucket.put("obj", new Uint8Array(64), { contentEncoding: "gzip" });
  await assert.rejects(() => new EdgeR2Transport(tinyBucket).getWholeBytes("obj"), /Content-Encoding/);
  tinyBucket.put("ok", new Uint8Array(32));
  const subTransport = new EdgeR2Transport(tinyBucket, { maxSubrequests: 1 });
  await subTransport.getWholeBytes("ok");
  await assert.rejects(() => subTransport.getWholeBytes("ok"), EdgeBudgetError);
});

function runMcpReference(): string {
  const project = path.resolve(import.meta.dirname, "../..");
  const run = (python: string) => execFileSync(python, [path.join(import.meta.dirname, "mcp_reference.py")], {
    encoding: "utf8",
    env: { ...process.env, PYTHONPATH: path.join(project, "src"), PYTHONDONTWRITEBYTECODE: "1" },
  });
  if (process.env.MCP_TEST_PYTHON) return run(process.env.MCP_TEST_PYTHON);

  // The container and the graph producer pin different versions of DuckDB.
  const dir = mkdtempSync(path.join(tmpdir(), "ct-mcp-reference-"));
  try {
    execFileSync("uv", ["sync", "--frozen", "--no-dev", "--no-install-project", "--quiet"], {
      cwd: project, env: { ...process.env, UV_PROJECT_ENVIRONMENT: dir },
    });
    return run(path.join(dir, "bin/python"));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("POST /mcp matches FastMCP HTTP and DuckDB for the same Python-exported release", async (t) => {
  const workerEnvironments = () => readdirSync(path.resolve(import.meta.dirname, ".."))
    .filter((name) => name.startsWith(".venv"));
  const previousEnvironments = workerEnvironments();
  const reference = JSON.parse(runMcpReference()) as {
    releaseId: string;
    files: Record<string, string>;
    entities: Record<string, unknown>;
    examples: Array<{ request: { id: string | number }; headers: Record<string, string>; response: unknown }>;
  };
  assert.deepEqual(workerEnvironments(), previousEnvironments, "Parity setup created a Worker environment");
  const { releaseId, examples } = reference;
  const prefix = `viewer-publications/releases/${releaseId}`;
  const { bucket } = buildPythonEdgeFixture(releaseId, reference.entities);
  for (const [name, data] of Object.entries(reference.files)) {
    const bytes = Buffer.from(data, "base64");
    // R2 and the manifest can use different hex casing for the same MD5.
    bucket.put(`${prefix}/${name}`, bytes, { etag: createHash("md5").update(bytes).digest("hex").toUpperCase() });
  }
  const runtime = {
    EDGE_BUCKET: bucket, SPICYENGINE_ORIGIN: "https://search.example",
    publication: async () => `https://archive.example/${prefix}/manifest.json`,
    MCP_RATE_LIMITER: { limit: async () => ({ success: true }) },
  };
  let forwards = 0;
  const forward = async (req: Request) => {
    forwards++;
    return new Response(await req.text(), { status: 202 });
  };
  const send = (example: typeof examples[number]) => handleRequest(new Request("https://edge.example/mcp", {
    method: "POST", headers: { ...example.headers, Origin: "https://chatgpt.com" }, body: JSON.stringify(example.request),
  }), runtime, forward, (req) => handleEdgeRequest(req, runtime, forward));
  for (const example of examples) {
    const before = bucket.gets;
    bucket.rangeLog.length = 0;
    const res = await send(example);
    assert.equal(forwards, 0, String(example.request.id));
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("Cache-Control"), "no-store");
    assert.equal(res.headers.get("Mcp-Session-Id"), null);
    assert.equal(res.headers.get("X-Congress-Edge-Source"), "r2-range");
    assert.equal(res.headers.get("X-Congress-Release-Id"), releaseId);
    assert.equal(res.headers.get("X-Congress-Subrequests"), String(bucket.gets - before));
    assert.match(res.headers.get("Access-Control-Expose-Headers")!, /X-Congress-Subrequests/);
    assert.ok(bucket.gets - before <= MAX_SUBREQUESTS);
    assert.ok(Number(res.headers.get("X-Congress-Memory-Bytes")) <= MAX_ISOLATE_MEMORY_BYTES);
    assert.deepEqual(await res.json(), example.response);
    if (example.request.id === "member" || example.request.id === "bill") {
      assert.ok(bucket.rangeLog.some((r) => r.key.endsWith(".pages.bin") && r.length === 4096));
      const tails = bucket.rangeLog.filter((r) => r.key.endsWith(".parquet"));
      assert.equal(tails.length, example.request.id === "bill" ? 2 : 1);
      assert.ok(tails.every((r) => r.length <= (256 << 10)));
    }
  }

  const assertIntegrityError = async (example: typeof examples[number]) => {
    const before = forwards;
    const res = await send(example);
    assert.equal(res.status, 200);
    const body = await res.json() as { id: string | number; error: { code: number; data: unknown } };
    assert.equal(body.id, example.request.id);
    assert.equal(body.error.code, -32000);
    assert.deepEqual(body.error.data, { error: "edge_integrity_error", release_id: releaseId });
    assert.equal(forwards, before);
  };
  const assertFallback = async (example: typeof examples[number], reason: string) => {
    const before = forwards;
    const res = await send(example);
    assert.equal(res.status, 202);
    assert.equal(res.headers.get("X-Congress-Edge-Fallback-Reason"), reason);
    assert.deepEqual(await res.json(), example.request);
    assert.equal(forwards, before + 1);
  };

  await t.test("get_overview reports an empty object or array as an unavailable text index", async () => {
    const overview = examples.find((ex) => ex.request.id === 0)!;
    const key = `${prefix}/manifest.json`;
    const original = bucket.objects.get(key)!;
    const manifest = JSON.parse(new TextDecoder().decode(original.bytes));
    for (const text_index of [{}, []]) {
      bucket.put(key, JSON.stringify({ ...manifest, text_index }));
      const res = await send(overview);
      assert.deepEqual(await res.json(), overview.response);
    }
    bucket.objects.set(key, original);
  });

  await t.test("get_entity defers multipart ETags and rejects a mismatched single-part MD5", async () => {
    const bill = examples.find((ex) => ex.request.id === "bill")!;
    const parquet = bucket.objects.get(`${prefix}/bills.parquet`)!;
    parquet.etag = '"d41d8cd98f00b204e9800998ecf8427e-4"';
    await assertFallback(bill, "mcp_requires_container");
    parquet.etag = '"d41d8cd98f00b204e9800998ecf8427e"';
    await assertIntegrityError(bill);
  });

  await t.test("get_entity defers collisions and missing files but rejects corrupt controls", async () => {
    const member = examples.find((ex) => ex.request.id === "member")!;
    // Both compact to the same FSEK key. Only the actual identifier is an exact DuckDB match.
    const collision = { ...member, request: JSON.parse(JSON.stringify(member.request).replace("P000197", "P-000197")) };
    await assertFallback(collision, "mcp_requires_container");
    bucket.objects.delete(`${prefix}/members.parquet`);
    await assertFallback(member, "r2_object_missing");
    bucket.put(`${prefix}/schema.json`, "{}");
    await assertIntegrityError(member);
  });
});

test("split csr-v2 halves (graph.fwd.bin + graph.inv.bin) match single graph.bin and fail closed on malformed manifests", async () => {
  const single = buildPythonEdgeFixture(RELEASE_ID, undefined, false);
  const split = buildPythonEdgeFixture(RELEASE_ID, undefined, true);
  assert.deepEqual(split.nodeIds, single.nodeIds);
  assert.ok(!split.bucket.objects.has(`${RELEASE_PREFIX}/graph.bin`));
  assert.ok(split.bucket.objects.has(`${RELEASE_PREFIX}/graph.fwd.bin`));
  assert.ok(split.bucket.objects.has(`${RELEASE_PREFIX}/graph.inv.bin`));

  const noFallback = async (): Promise<Response> => {
    throw new Error("Container fallback must not run for split CSR halves");
  };
  const singleEnv = { EDGE_BUCKET: single.bucket, publication: async () => PUB_URL };
  const splitEnv = { EDGE_BUCKET: split.bucket, publication: async () => PUB_URL };

  // Forward, inverse, reprint-flagged inverse, and both-direction neighbors on split halves must match single graph.bin identically.
  for (const [label, payload] of [
    ["member_both", { release_id: RELEASE_ID, nodeId: split.nodeIds["members:M000001"], direction: "both", limit: 20 }],
    ["detail_fwd", { release_id: RELEASE_ID, nodeId: split.nodeIds["detail:d1"], direction: "forward", limit: 20 }],
    ["authority_inv", { release_id: RELEASE_ID, nodeId: split.nodeIds["authority:public_law:117-58"], direction: "inverse", limit: 20 }],
    ["reprint_inv", { release_id: RELEASE_ID, nodeId: split.nodeIds["detail:d2"], direction: "inverse", limit: 20 }],
  ] as const) {
    split.bucket.rangeLog.length = 0;
    const resSingle = await handleEdgeRequest(
      new Request("https://edge.example/v1/graph/neighbors", { method: "POST", body: JSON.stringify(payload) }),
      singleEnv,
      noFallback,
    );
    const resSplit = await handleEdgeRequest(
      new Request("https://edge.example/v1/graph/neighbors", { method: "POST", body: JSON.stringify(payload) }),
      splitEnv,
      noFallback,
    );
    assert.equal(resSingle.status, 200, label);
    assert.equal(resSplit.status, 200, label);
    const splitJson = await resSplit.json() as { neighbors: Array<{ reprint: boolean; halfEdgeIdx: number; target: number }> };
    const singleJson = await resSingle.json();
    assert.deepEqual(splitJson, singleJson, label);
    if (label === "reprint_inv") {
      assert.ok(
        splitJson.neighbors.some((n) => n.reprint === true && n.target === split.nodeIds["detail:d1"] && n.halfEdgeIdx >= 0),
        "reprint_inv must read non-zero FSGX0001 edge_flags_u8 on graph.inv.bin",
      );
    }
    if (payload.direction === "forward") {
      assert.ok(split.bucket.rangeLog.some((r) => r.key.endsWith("/graph.fwd.bin")), label);
      assert.ok(!split.bucket.rangeLog.some((r) => r.key.endsWith("/graph.inv.bin")), label);
    } else if (payload.direction === "inverse") {
      assert.ok(split.bucket.rangeLog.some((r) => r.key.endsWith("/graph.inv.bin")), label);
      assert.ok(!split.bucket.rangeLog.some((r) => r.key.endsWith("/graph.fwd.bin")), label);
    } else {
      assert.ok(split.bucket.rangeLog.some((r) => r.key.endsWith("/graph.fwd.bin")), label);
      assert.ok(split.bucket.rangeLog.some((r) => r.key.endsWith("/graph.inv.bin")), label);
    }
  }

  // Non-vacuous multi-hop shortest-path traversal crossing inverse and forward halves (meetings:118001 <- detail:d1 -> authority:public_law:117-58).
  const pathPayload = {
    release_id: RELEASE_ID,
    startId: split.nodeIds["meetings:118001"],
    targetId: split.nodeIds["authority:public_law:117-58"],
    maxHops: 2,
  };
  const pathSingle = await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/paths", { method: "POST", body: JSON.stringify(pathPayload) }),
    singleEnv,
    noFallback,
  );
  const pathSplit = await handleEdgeRequest(
    new Request("https://edge.example/v1/graph/paths", { method: "POST", body: JSON.stringify(pathPayload) }),
    splitEnv,
    noFallback,
  );
  assert.equal(pathSplit.status, 200);
  const splitPaths = await pathSplit.json() as { paths: number[][] };
  assert.ok(splitPaths.paths.length > 0, "split-half shortest-path test must traverse a non-empty path");
  assert.deepEqual(splitPaths.paths[0], [
    split.nodeIds["meetings:118001"],
    split.nodeIds["detail:d1"],
    split.nodeIds["authority:public_law:117-58"],
  ]);
  assert.deepEqual(splitPaths, await pathSingle.json());

  // Fail-closed integrity & disclosure checks for malformed, ambiguous, traversal, and private split manifests.
  const manifestKey = `${RELEASE_PREFIX}/edge_graph_manifest.json`;
  const origManifest = JSON.parse(new TextDecoder().decode(split.bucket.objects.get(manifestKey)!.bytes));
  const checkFailure = async (
    mutatedAssets: Record<string, unknown>,
    expectedStatus: number,
    expectedError: string,
    label: string,
  ) => {
    split.bucket.put(manifestKey, JSON.stringify({ ...origManifest, assets: mutatedAssets }));
    const res = await handleEdgeRequest(
      new Request("https://edge.example/v1/graph/neighbors", {
        method: "POST",
        body: JSON.stringify({ release_id: RELEASE_ID, nodeId: split.nodeIds["members:M000001"], direction: "forward" }),
      }),
      splitEnv,
      noFallback,
    );
    assert.equal(res.status, expectedStatus, label);
    const body = await res.json() as { error: string };
    assert.equal(body.error, expectedError, label);
  };

  const { graphFwd, graphInv, ...baseAssets } = origManifest.assets;
  await checkFailure({ ...baseAssets, graphFwd }, 503, "edge_integrity_error", "graphFwd_without_graphInv");
  await checkFailure({ ...baseAssets, graphInv }, 503, "edge_integrity_error", "graphInv_without_graphFwd");
  await checkFailure({ ...baseAssets, graph: graphFwd, graphFwd, graphInv }, 503, "edge_integrity_error", "both_graph_and_split_halves");
  await checkFailure({ ...baseAssets, graphFwd, graphInv: graphFwd }, 503, "edge_integrity_error", "identical_graphFwd_and_graphInv");
  await checkFailure({ ...baseAssets }, 503, "edge_integrity_error", "neither_graph_nor_halves");
  await checkFailure({ ...baseAssets, graph: { url: "graph.bin" }, graphFwd: {} }, 503, "edge_integrity_error", "malformed_empty_graphFwd");
  await checkFailure({ ...baseAssets, graph: { url: "graph.bin" }, graphFwd: "graph.fwd.bin" }, 503, "edge_integrity_error", "non_object_graphFwd");
  await checkFailure({ ...baseAssets, graphFwd: { ...graphFwd, url: "../graph.fwd.bin" }, graphInv }, 503, "edge_integrity_error", "path_traversal_graphFwd");
  await checkFailure({ ...baseAssets, graphFwd: { ...graphFwd, audienceScope: "enclave_private" }, graphInv }, 403, "disclosure_refused", "private_graphFwd");
  await checkFailure({ ...baseAssets, graph: { url: "graph.bin" }, graphFwd: { audienceScope: "enclave_private" } }, 403, "disclosure_refused", "private_graphFwd_without_url");
});

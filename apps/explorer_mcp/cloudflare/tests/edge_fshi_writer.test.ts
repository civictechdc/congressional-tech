import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import { handleEdgeRequest } from "../src/edge_router.ts";
import type { EdgeR2BucketLike } from "../src/edge_transport.ts";

const RELEASE_ID = "f".repeat(64);
const RELEASE_PREFIX = `viewer-publications/releases/${RELEASE_ID}`;
const PUB_URL = `https://edge.example/${RELEASE_PREFIX}/manifest.json`;
const REPO_ROOT = path.resolve(import.meta.dirname, "../../../..");
const VP_SRC = path.join(REPO_ROOT, "packages/viewer_publication/src");

function resolvePythonBin(): string {
  const candidates = [
    process.env.PYTHON_BIN,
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

class FakeR2Bucket implements EdgeR2BucketLike {
  readonly objects = new Map<string, Uint8Array>();

  put(key: string, value: Uint8Array | string): void {
    this.objects.set(key, typeof value === "string" ? new TextEncoder().encode(value) : new Uint8Array(value));
  }

  async get(
    key: string,
    options?: { range?: { offset: number; length?: number } },
  ) {
    const raw = this.objects.get(key);
    if (!raw) return null;
    let slice = raw;
    if (options?.range) {
      const start = options.range.offset;
      const end = options.range.length === undefined ? raw.byteLength : start + options.range.length;
      slice = raw.subarray(start, end);
    }
    const copy = new Uint8Array(slice);
    return {
      size: raw.byteLength,
      etag: `"etag-${raw.byteLength}"`,
      async arrayBuffer(): Promise<ArrayBuffer> {
        return copy.buffer.slice(copy.byteOffset, copy.byteOffset + copy.byteLength);
      },
    };
  }
}

function loadDir(dir: string, bucket: FakeR2Bucket, prefix: string): void {
  for (const name of readdirSync(dir)) {
    bucket.put(`${prefix}/${name}`, new Uint8Array(readFileSync(path.join(dir, name))));
  }
}

test("pure-Python fshi_writer FSHI0001 packs serve directly in edge_fshi.ts without fast_search", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "ct-pure-fshi-"));
  try {
    const script = `
import json, math, struct, sys
from pathlib import Path
from viewer_publication.fshi_writer import pack_sparse_hash_inline_streaming

# Confirm zero fast_search dependency in this runtime.
assert "fast_search" not in sys.modules

out = Path(sys.argv[1])
docs = [
    "congressional hearing subpoena testimony oversight committee alpha " + " ".join(f"tok{i}" for i in range(40)),
    "congressional hearing budget appropriation bill oversight alpha",
    "hearing witness testimony subpoena oversight beta gamma",
    "oversight senate judiciary confirmation hearing beta",
] + [
    f"padding document {i} hearing alpha oversight" + (" midterm" if i % 2 == 0 else "") + (f" extword{i}" if i < 20 else "")
    for i in range(4, 150)
]

def ref_scores(corpus, codec, k1=1.5, b=0.75):
    import re
    tok_re = re.compile(r"[^\\W_]+", re.UNICODE)
    doc_toks = [tok_re.findall(d.lower()) for d in corpus]
    n = len(doc_toks)
    avgdl = sum(len(t) for t in doc_toks) / n
    out_q = {}
    for q in ["hearing", "subpoena", "gamma", "hearing subpoena", "midterm"]:
        q_terms = list(dict.fromkeys(tok_re.findall(q.lower())))
        scores = {}
        for qt in q_terms:
            tfs = [dt.count(qt) for dt in doc_toks]
            df = sum(1 for c in tfs if c > 0)
            if df == 0:
                continue
            idf_f32 = struct.unpack("<f", struct.pack("<f", struct.unpack("<e", struct.pack("<e", math.log1p((n - df + 0.5) / (df + 0.5))))[0]))[0]
            tf_norms = []
            for d, tf in enumerate(tfs):
                if tf <= 0:
                    continue
                dl_norm = (1.0 - b) + b * (len(doc_toks[d]) / avgdl)
                tf_norms.append((d, tf * (k1 + 1.0) / (tf + k1 * dl_norm)))
            if codec == "impact_global_u8":
                sc_q = 255.0 / (k1 + 1.0)
                inv = (k1 + 1.0) / 255.0
                for d, tn in tf_norms:
                    q8 = min(255, max(0, round(tn * sc_q)))
                    scores[d] = scores.get(d, 0.0) + idf_f32 * (q8 * inv)
            else:
                mx = struct.unpack("<f", struct.pack("<f", struct.unpack("<e", struct.pack("<e", max(tn for _, tn in tf_norms)))[0]))[0]
                inv = mx / 15.0
                for d, tn in tf_norms:
                    q4 = min(15, max(0, round(tn * (15.0 / mx))))
                    scores[d] = scores.get(d, 0.0) + idf_f32 * (q4 * inv)
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        out_q[q] = [[d, round(s, 6)] for d, s in ranked]
    return out_q

# Case 1: u8 with hot head + inline + ext + EF128/OptPFD128/VByte
pack_sparse_hash_inline_streaming(docs, out / "u8", hot_head_size=2, bucket_bytes=4096, inline_cap_bytes=128, val_codec="impact_global_u8")
# Case 2: u4 with hot head + tail C2HB buckets
pack_sparse_hash_inline_streaming(docs, out / "u4", hot_head_size=1, bucket_bytes=4096, inline_cap_bytes=64, val_codec="impact_perterm_u4")
# Case 3: hot-only (numBuckets === 0)
hot_docs = ["alpha beta", "alpha gamma"]
pack_sparse_hash_inline_streaming(hot_docs, out / "hot_only", hot_head_size=10, bucket_bytes=4096, inline_cap_bytes=64, val_codec="impact_global_u8")
# Case 4: forced C2HB overflow chain (tight bucket count via tiny inline_cap_bytes)
ov_docs = [f"alpha doc{i} " + " ".join(f"w{i}k{j}" for j in range(18)) for i in range(60)]
stats_ov = pack_sparse_hash_inline_streaming(ov_docs, out / "overflow", hot_head_size=0, bucket_bytes=4096, inline_cap_bytes=64, val_codec="impact_global_u8")

print(json.dumps({
    "u8": ref_scores(docs, "impact_global_u8"),
    "u4": ref_scores(docs, "impact_perterm_u4"),
    "hot_only": {k: v for k, v in ref_scores(hot_docs, "impact_global_u8").items() if k in ("gamma",)},
    "overflow_stats": {"overflowPlaced": stats_ov.overflow_placed, "maxOverflowHint": stats_ov.max_overflow_hint},
}))
`;
    const stdout = execFileSync(PYTHON_BIN, ["-c", script, dir], {
      encoding: "utf8",
      env: { ...process.env, PYTHONPATH: VP_SRC, PYTHONDONTWRITEBYTECODE: "1" },
    });
    const expected = JSON.parse(stdout.trim()) as {
      u8: Record<string, Array<[number, number]>>;
      u4: Record<string, Array<[number, number]>>;
      hot_only: Record<string, Array<[number, number]>>;
      overflow_stats: { overflowPlaced: number; maxOverflowHint: number };
    };
    const noFallback = async (): Promise<Response> => {
      throw new Error("Container fallback must not run");
    };

    for (const [sub, queries] of Object.entries({ u8: expected.u8, u4: expected.u4, hot_only: expected.hot_only })) {
      const bucket = new FakeR2Bucket();
      loadDir(path.join(dir, sub), bucket, `${RELEASE_PREFIX}/ct_metadata`);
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
        for (let i = 0; i < refHits.length; i += 1) {
          assert.ok(
            Math.abs(body.hits[i].score - refHits[i][1]) < 1e-4,
            `${sub}/${query} score[${i}]: ${body.hits[i].score} vs ${refHits[i][1]}`,
          );
        }
        const topSet = new Set(refHits.filter(([, s]) => Math.abs(s - refHits[0][1]) < 1e-5).map(([d]) => d));
        assert.ok(topSet.has(body.hits[0].docId), `${sub}/${query} top doc mismatch`);
      }
    }

    // Verify overflow pack serves tail terms accurately with $0 lexical path.
    const ovBucket = new FakeR2Bucket();
    loadDir(path.join(dir, "overflow"), ovBucket, `${RELEASE_PREFIX}/ct_metadata`);
    ovBucket.put(`${RELEASE_PREFIX}/ct_metadata/edge_search_manifest.json`, JSON.stringify({
      release_id: RELEASE_ID,
      format: "FSHI0001",
      audienceScope: "public",
      metaUrl: "sparse_hi.meta.bin",
      bucketsUrl: "sparse_hi.buckets.bin",
      extUrl: "sparse_hi.ext.bin",
    }));
    const ovRes = await handleEdgeRequest(
      new Request("https://edge.example/v1/search", {
        method: "POST",
        body: JSON.stringify({ release_id: RELEASE_ID, query: "w59k17", limit: 5 }),
      }),
      { EDGE_BUCKET: ovBucket, publication: async () => PUB_URL },
      noFallback,
    );
    assert.equal(ovRes.status, 200);
    const ovBody = await ovRes.json() as { hits: Array<{ docId: number; score: number }> };
    assert.equal(ovBody.hits.length, 1);
    assert.equal(ovBody.hits[0].docId, 59);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

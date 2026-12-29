import assert from "node:assert/strict";
import { test } from "node:test";
import { handleEdgeRequest } from "../src/edge_router.ts";
import type { EdgeTransportOptions } from "../src/edge_transport.ts";
import { handleRequest } from "../src/gateway.ts";

const release = "a".repeat(64);
const other = "b".repeat(64);
const publication = async () => `https://archive.example/releases/${release}/manifest.json`;
const headers = { "Content-Type": "application/json", Accept: "application/json, text/event-stream" };
const rpc = (name: string, args: unknown = {}) => ({
  jsonrpc: "2.0", id: "request-1", method: "tools/call", params: { name, arguments: args },
});
const member = { table: "members", id: "P000197", fields: ["bioguide_id"] };

function modernRpc(call: ReturnType<typeof rpc>, extraClientInfo: Record<string, unknown> = {}) {
  const version = "2026-07-28";
  const _meta = {
    "io.modelcontextprotocol/protocolVersion": version,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": { name: "test", version: "1", ...extraClientInfo },
  };
  return [
    { ...call, params: { ...call.params, _meta } },
    { "Mcp-Protocol-Version": version, "Mcp-Method": call.method, "Mcp-Name": call.params.name },
  ] as const;
}

async function assertRpcError(res: Response, status: number, code: number, reason: string) {
  assert.equal(res.status, status);
  const body = await res.json() as { id: string; error: { code: number; data: unknown } };
  assert.equal(body.id, "request-1");
  assert.equal(body.error.code, code);
  assert.deepEqual(body.error.data, { error: reason, release_id: release });
}

function harness(objects: Record<string, unknown> = {}, options: EdgeTransportOptions = {}) {
  const reads: string[] = [];
  const forwarded: Request[] = [];
  const env = {
    publication, MCP_RATE_LIMITER: { limit: async () => ({ success: true }) },
    EDGE_BUCKET: {
      async get(key: string) {
        reads.push(key);
        const object = objects[key.split("/").at(-1)!];
        if (!object) return null;
        const bytes = new TextEncoder().encode(JSON.stringify(object));
        return { size: bytes.length, arrayBuffer: async () => bytes.slice().buffer };
      },
    },
  };
  const fallback = async (req: Request) => {
    forwarded.push(req);
    return new Response("data: original\n\n", { status: 202, headers: {
      "Content-Type": "text/event-stream", "Mcp-Session-Id": "container-session",
    } });
  };
  const send = (body: unknown, extra: Record<string, string> = {}) => handleRequest(
    new Request("https://edge.example/mcp", {
      method: "POST", body: typeof body === "string" ? body : JSON.stringify(body),
      headers: { ...headers, ...extra, Authorization: "secret", Cookie: "private", "X-Forwarded-For": "forged" },
    }), env, fallback, (req) => handleEdgeRequest(req, env, fallback, options),
  );
  return { reads, forwarded, send };
}

test("protocol, sessions and unsupported arguments reach the container exactly once without R2", async () => {
  const overview = rpc("get_overview");
  const cases: [unknown, Record<string, string>?][] = [
    [{ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }],
    [{ jsonrpc: "2.0", id: 2, method: "tools/list" }],
    [{ jsonrpc: "2.0", method: "notifications/initialized" }],
    [{ ...overview, id: undefined }], [{ ...overview, id: null }], [{ ...overview, id: 2 ** 54 }],
    [{ ...overview, jsonrpc: "1.0" }], [[overview]], ["{"], [rpc("get_overview", [])],
    [overview, { "Mcp-Session-Id": "stateful" }], [overview, { Accept: "text/event-stream" }],
    [overview, { "Content-Type": "text/plain" }], [overview, { "Mcp-Protocol-Version": "unknown" }],
    [overview, { "Mcp-Protocol-Version": "2026-07-28" }],
    [...modernRpc(overview, { extra: true })],
    [{ ...overview, params: { ...overview.params, _meta: { progressToken: false } } }],
    [{ ...overview, params: { ...overview.params, task: { ttl: 500 } } }],
    [JSON.stringify(overview).replace('"request-1"', "1.0")],
    [JSON.stringify(rpc("get_entity", { query: { ...member, limit: 123 } })).replace("123", "1e0")],
    [rpc("query_sql", { query: { sql: "SELECT 1" } })], [rpc("get_transcript", { event_id: 1 })],
    [rpc("get_document", { query: { section: "text", release_id: release, link_key: "1".repeat(16) } })],
    [rpc("get_dataset_status")], [rpc("get_dataset_info")], [rpc("get_dataset_info", { table: "members" })],
    [rpc("get_dataset_info", { table: "schema", recipe: "member_ids" })],
    [rpc("resolve_entity", { query: { system: "bioguide", identifier: "P000197" } })],
    [rpc("get_entity_relationships", { query: { entity_id: "person:1" } })],
    [rpc("pivot_graph", { nodeId: 1 })], [rpc("search_docs", { query: "hearing" })],
    [rpc("search_entities", { query: { table: "members", filters: { bioguide_id: "P000197" } } })],
    [rpc("search_entities", { query: { table: "members", mode: "summary" } })],
    ...[
      { fields: ["name"] }, { fields: undefined }, { section: "documents" }, { cursor: "next" },
      { limit: false }, { filters: { name: "x" } }, { table: "witnesses", fields: ["witness_key"] },
      { table: "people", fields: ["person_key"] }, { table: "bills", fields: ["bill_id"] },
    ].map((change): [unknown] => [rpc("get_entity", { query: { ...member, ...change } })]),
  ];
  for (const [body, extra] of cases) {
    const { send, reads, forwarded } = harness();
    const raw = typeof body === "string" ? body : JSON.stringify(body, null, 2);
    const res = await send(raw, extra);
    assert.equal(res.status, 202, raw);
    assert.equal(res.headers.get("Mcp-Session-Id"), "container-session");
    assert.equal(res.headers.get("X-Congress-Edge-Source"), "container-fallback");
    assert.equal(res.headers.get("X-Congress-Release-Id"), release);
    assert.equal(res.headers.get("X-Congress-Subrequests"), "0");
    assert.equal(await res.text(), "data: original\n\n");
    assert.equal(forwarded.length, 1);
    assert.equal(await forwarded[0].text(), raw);
    for (const [key, value] of Object.entries(extra ?? {})) assert.equal(forwarded[0].headers.get(key), value);
    for (const key of ["Authorization", "Cookie", "X-Forwarded-For"]) assert.equal(forwarded[0].headers.get(key), null);
    assert.deepEqual(reads, []);
  }
});

const graph = {
  release_id: release, audienceScope: "public", nodes: 1, edges: 0, halfEdges: 0,
  assets: { graph: { url: "graph.bin" }, graphMeta: { url: "graph.meta.json" } },
};
const meta = { format: "csr-v2", audienceScope: "public", release_id: release };

test("JSON media types ignore case and parameters when selecting MCP calls", async () => {
  const { send, reads } = harness();
  const res = await send(rpc("get_overview"), {
    "Content-Type": "Application/JSON; charset=utf-8", Accept: "text/event-stream, Application/Json;q=0.9",
  });
  assert.equal(res.headers.get("X-Congress-Edge-Fallback-Reason"), "r2_object_missing");
  assert.equal(reads.length, 1);
});

test("missing objects preserve the original MCP request and count attempted R2 reads", async () => {
  const { reads, forwarded, send } = harness({ "edge_graph_manifest.json": graph, "graph.meta.json": meta });
  const raw = JSON.stringify(rpc("get_overview"), null, 2);
  const res = await send(raw);
  assert.equal(res.status, 202);
  assert.equal(res.headers.get("X-Congress-Edge-Fallback-Reason"), "r2_object_missing");
  assert.equal(res.headers.get("X-Congress-Subrequests"), "3");
  assert.equal(forwarded.length, 1);
  assert.equal(await forwarded[0].text(), raw);
  assert.ok(reads.every((key) => key.startsWith(`viewer-publications/releases/${release}/`)));
});

test("public scope, release and resource limits fail closed without container retry", async () => {
  for (const [manifest, metadata, options, reason] of [
    [{ ...graph, audienceScope: undefined }, meta, {}, "disclosure_refused"],
    [{ ...graph, audienceScope: "enclave_private" }, meta, {}, "disclosure_refused"],
    [graph, { ...meta, audienceScope: undefined }, {}, "disclosure_refused"],
    [graph, { ...meta, audienceScope: "enclave_private" }, {}, "disclosure_refused"],
    [{ ...graph, release_id: other }, meta, {}, "release_mismatch"],
    [graph, { ...meta, release_id: other }, {}, "release_mismatch"],
    [graph, meta, { maxSubrequests: 1 }, "subrequest_budget_exhausted"],
    [graph, meta, { maxRangeBytes: 32 }, "range_cap_exceeded"],
    [graph, { ...meta, padding: "x".repeat(1000) }, { maxMemoryBytes: 1024 }, "isolate_memory_budget_exceeded"],
  ] as const) {
    const { send, reads, forwarded } = harness({ "edge_graph_manifest.json": manifest, "graph.meta.json": metadata }, options);
    const res = await send(rpc("get_overview"));
    await assertRpcError(res, 200, -32000, reason);
    assert.equal(res.headers.get("X-Congress-Release-Id"), release);
    assert.equal(res.headers.get("X-Congress-Subrequests"), String(reads.length));
    assert.deepEqual(forwarded, []);
  }
});

test("paid search modes, private requests and stale edge pins are refused before any R2 read", async () => {
  const { send, reads, forwarded } = harness();
  for (const [call, code, reason] of [
    [rpc("search_data", { query: "votes", mode: "semantic" }), -32602, "semantic_search_disabled"],
    [rpc("search_data", { query: "votes", mode: "summary" }), -32602, "semantic_search_disabled"],
    [rpc("search_documents", { query: { text: "votes", mode: "hybrid" } }), -32602, "semantic_search_disabled"],
    [rpc("search_entities", { query: { table: "members", mode: "semantic" } }), -32602, "semantic_search_disabled"],
    [rpc("search_entities", { query: { autoEmbed: true } }), -32602, "semantic_search_disabled"],
    [rpc("get_entity", { query: { ...member, queryVectors: [[0.1, 0.2]] } }), -32602, "semantic_search_disabled"],
    [rpc("search_data", { query: "votes", queryVector: [0.1] }), -32602, "semantic_search_disabled"],
    [rpc("get_overview", { audienceScope: "enclave_private" }), -32000, "disclosure_refused"],
    [rpc("get_entity", { query: { ...member, release_id: other } }), -32000, "release_mismatch"],
    [rpc("resolve_entity", { release_id: other }), -32000, "release_mismatch"],
  ] as const) {
    const res = await send(call, { "Mcp-Protocol-Version": "2025-06-18" });
    await assertRpcError(res, 200, code, reason);
    assert.equal(res.headers.get("X-Congress-Subrequests"), "0");
    const modern = await send(...modernRpc(call));
    await assertRpcError(modern, code === -32602 ? 400 : 200, code, reason);
    assert.equal(modern.headers.get("X-Congress-Subrequests"), "0");
  }
  assert.deepEqual(reads, []);
  assert.deepEqual(forwarded, []);
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { GATEWAY_ROUTE_SURFACE, handleRequest } from "../src/gateway.ts";

const publication = "https://congressional-data.spicygov.ai/viewer-publications/releases/6ac86c21b3732b4c546df1c282cff8e228062355152a4ef0e5252ab86fae5d2e/manifest.json";
const env = {
  publication: async () => publication, MCP_RATE_LIMITER: { limit: async () => ({ success: true }) },
};
const endpoint = "https://congress.example/mcp";
const mustNotForward = async (): Promise<Response> => { throw new Error("Unexpected container request"); };

test("forwards the MCP payload and response while discarding caller credentials", async () => {
  const payload = JSON.stringify({ jsonrpc: "2.0", id: 7, method: "tools/call", params: {
    name: "query_sql", arguments: { query: { sql: "SELECT ? AS value", parameters: ["quoted ' value"] } },
  } });
  const response = await handleRequest(new Request(endpoint, {
    method: "POST", body: payload, headers: {
      "Content-Type": "application/json", Accept: "application/json, text/event-stream",
      "Mcp-Protocol-Version": "2025-06-18", Origin: "https://chatgpt.com",
      Authorization: "Bearer should-not-reach-container", Cookie: "private=value", "X-Forwarded-For": "forged",
    },
  }), env, async (request) => {
    assert.equal(request.url, endpoint);
    assert.equal(await request.text(), payload);
    assert.equal(request.headers.get("Mcp-Protocol-Version"), "2025-06-18");
    for (const header of ["Authorization", "Cookie", "X-Forwarded-For"]) assert.equal(request.headers.get(header), null);
    return Response.json({ jsonrpc: "2.0", id: 7, result: { content: [] } });
  });
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Access-Control-Allow-Origin"), "https://chatgpt.com");
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await response.json(), { jsonrpc: "2.0", id: 7, result: { content: [] } });
});

test("rejects oversized requests without relying on Content-Length", async () => {
  const response = await handleRequest(new Request(endpoint, { method: "POST", body: "x".repeat(65537) }), env, mustNotForward);
  assert.equal(response.status, 413);
});

test("rate limiting uses the Cloudflare client IP and does not start a container", async () => {
  const response = await handleRequest(new Request(endpoint, { method: "POST", headers: { "CF-Connecting-IP": "192.0.2.3" } }), {
    ...env,
    MCP_RATE_LIMITER: { limit: async ({ key }) => { assert.equal(key, "192.0.2.3"); return { success: false }; } },
  }, mustNotForward);
  assert.equal(response.status, 429);
  assert.equal(response.headers.get("Retry-After"), "60");
});

test("checks origins, paths, and methods before touching the container", async () => {
  for (const [request, expected] of [
    [new Request(endpoint, { method: "POST", headers: { Origin: "https://chatgpt.com.attacker.example" } }), 403],
    [new Request("https://congress.example/admin", { method: "POST" }), 404],
    [new Request(endpoint, { method: "PUT" }), 405],
    [new Request(endpoint, { method: "OPTIONS", headers: { Origin: "https://chatgpt.com" } }), 204],
  ] as const) {
    assert.equal((await handleRequest(request, env, mustNotForward)).status, expected);
  }
  const root = await handleRequest(new Request("https://congress.example/"), env, mustNotForward);
  assert.deepEqual(await root.json(), { name: "Congress Explorer", mcp: "/mcp", publication });
  const unread = await handleRequest(new Request("https://congress.example/"),
    { ...env, publication: async () => { throw new Error("pointer unread"); } }, mustNotForward);
  assert.deepEqual(await unread.json(), { name: "Congress Explorer", mcp: "/mcp", publication: null });
});

test("preserves MCP errors and streams responses", async () => {
  const response = await handleRequest(new Request(endpoint, { method: "POST", body: "{}" }), env,
    async () => new Response("data: {\"error\":\"invalid request\"}\n\n", {
      status: 400, headers: { "Content-Type": "text/event-stream" },
    }));
  assert.equal(response.status, 400);
  assert.equal(response.headers.get("Content-Type"), "text/event-stream");
  assert.equal(await response.text(), 'data: {"error":"invalid request"}\n\n');
});

test("readiness reaches the selected container and preserves a starting response", async () => {
  const response = await handleRequest(new Request("https://congress.example/ready"), env,
    async request => {
      assert.equal(new URL(request.url).pathname, "/ready");
      return Response.json({ status: "unavailable" }, { status: 503 });
    });
  assert.equal(response.status, 503);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.equal((await handleRequest(new Request("https://congress.example/ready", { method: "POST" }), env, mustNotForward)).status, 405);
});

test("a failed container produces a retryable error without exposing its exception", async () => {
  const response = await handleRequest(new Request(endpoint, { method: "POST", body: "{}" }), env,
    async () => { throw new Error("internal container details"); });
  assert.equal(response.status, 503);
  assert.equal(response.headers.get("Retry-After"), "10");
  assert.doesNotMatch(await response.text(), /internal container details/);
});

test("gateway route matrix drives from single GATEWAY_ROUTE_SURFACE table and verifies forwarding outcomes", async () => {
  const methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"] as const;
  const declaredPaths = [...new Set(GATEWAY_ROUTE_SURFACE.map((entry) => entry.path))];
  const probePaths = [...new Set([...declaredPaths, "/admin", "/v1/health", "/status/live", "/metrics"])];
  const acceptedLocal: string[] = [];
  const forwardedToContainer: string[] = [];
  for (const path of probePaths) {
    for (const method of methods) {
      let forwarded = 0;
      const response = await handleRequest(
        new Request(`https://congress.example${path}`, {
          method,
          headers: method === "OPTIONS" ? { Origin: "https://chatgpt.com" } : undefined,
        }),
        env,
        async () => {
          forwarded += 1;
          return Response.json({ ok: true });
        },
      );
      if (response.status === 404 || response.status === 405) {
        assert.equal(forwarded, 0, `Rejected ${method} ${path} must never reach container`);
        continue;
      }
      if (forwarded > 0) {
        assert.equal(forwarded, 1);
        forwardedToContainer.push(`${method} ${path}`);
      } else {
        acceptedLocal.push(`${method} ${path}`);
      }
    }
  }
  const expectedLocal = GATEWAY_ROUTE_SURFACE
    .filter((entry) => entry.action === "discovery" || entry.action === "preflight")
    .map((entry) => `${entry.method} ${entry.path}`)
    .sort();
  const expectedForwarded = GATEWAY_ROUTE_SURFACE
    .filter((entry) => entry.action === "forward" || entry.action === "edge")
    .map((entry) => `${entry.method} ${entry.path}`)
    .sort();
  assert.deepEqual(acceptedLocal.sort(), expectedLocal);
  assert.deepEqual(acceptedLocal.sort(), [
    "GET /",
    "OPTIONS /mcp",
    "OPTIONS /v1/graph/macro",
    "OPTIONS /v1/graph/neighbors",
    "OPTIONS /v1/graph/paths",
    "OPTIONS /v1/resolve",
    "OPTIONS /v1/search",
  ]);
  assert.deepEqual(forwardedToContainer.sort(), expectedForwarded);
  assert.deepEqual(forwardedToContainer.sort(), [
    "DELETE /mcp",
    "GET /mcp",
    "GET /ready",
    "POST /mcp",
    "POST /v1/graph/macro",
    "POST /v1/graph/neighbors",
    "POST /v1/graph/paths",
    "POST /v1/resolve",
    "POST /v1/search",
  ]);
  // Verify edge routes dispatch to edgeHandler (not container) when wired and preserve immutable Cache-Control.
  let containerCalls = 0;
  const edgeRes = await handleRequest(
    new Request("https://congress.example/v1/resolve", { method: "POST", body: JSON.stringify({ key: "members:M1" }) }),
    env,
    async () => {
      containerCalls += 1;
      return Response.json({ source: "container" });
    },
    async () =>
      Response.json({ source: "edge" }, { headers: { "Cache-Control": "public, max-age=300, immutable" } }),
  );
  assert.equal(containerCalls, 0);
  assert.equal(edgeRes.headers.get("Cache-Control"), "public, max-age=300, immutable");
  assert.deepEqual(await edgeRes.json(), { source: "edge" });
  // Verify exact rejection statuses and Allow / preflight headers derived from GATEWAY_ROUTE_SURFACE.
  const rootPost = await handleRequest(new Request("https://congress.example/", { method: "POST" }), env, mustNotForward);
  assert.equal(rootPost.status, 405);
  assert.equal(rootPost.headers.get("Allow"), "GET");
  const mcpPut = await handleRequest(new Request("https://congress.example/mcp", { method: "PUT" }), env, mustNotForward);
  assert.equal(mcpPut.status, 405);
  assert.equal(mcpPut.headers.get("Allow"), "POST, GET, DELETE, OPTIONS");
  const mcpPreflight = await handleRequest(
    new Request("https://congress.example/mcp", { method: "OPTIONS", headers: { Origin: "https://chatgpt.com" } }),
    env,
    mustNotForward,
  );
  assert.equal(mcpPreflight.status, 204);
  assert.equal(mcpPreflight.headers.get("Access-Control-Allow-Methods"), "POST, GET, DELETE, OPTIONS");
  assert.match(mcpPreflight.headers.get("Access-Control-Allow-Headers")!, /Mcp-Method, Mcp-Name/);
  const unknownGet = await handleRequest(new Request("https://congress.example/admin", { method: "GET" }), env, mustNotForward);
  assert.equal(unknownGet.status, 404);
});

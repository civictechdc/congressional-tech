const MAX_REQUEST_BYTES = 64 * 1024;
const BROWSER_ORIGINS = new Set(["https://chatgpt.com", "https://platform.openai.com"]);

export type GatewayRouteAction = "discovery" | "preflight" | "forward" | "edge";

export interface GatewayRouteEntry {
  readonly method: string;
  readonly path: string;
  readonly action: GatewayRouteAction;
}

export const GATEWAY_ROUTE_SURFACE: readonly GatewayRouteEntry[] = [
  { method: "GET", path: "/", action: "discovery" },
  { method: "POST", path: "/mcp", action: "forward" },
  { method: "GET", path: "/mcp", action: "forward" },
  { method: "DELETE", path: "/mcp", action: "forward" },
  { method: "OPTIONS", path: "/mcp", action: "preflight" },
  { method: "GET", path: "/ready", action: "forward" },
  { method: "POST", path: "/v1/resolve", action: "edge" },
  { method: "OPTIONS", path: "/v1/resolve", action: "preflight" },
  { method: "POST", path: "/v1/graph/neighbors", action: "edge" },
  { method: "OPTIONS", path: "/v1/graph/neighbors", action: "preflight" },
  { method: "POST", path: "/v1/graph/paths", action: "edge" },
  { method: "OPTIONS", path: "/v1/graph/paths", action: "preflight" },
  { method: "POST", path: "/v1/graph/macro", action: "edge" },
  { method: "OPTIONS", path: "/v1/graph/macro", action: "preflight" },
  { method: "POST", path: "/v1/search", action: "edge" },
  { method: "OPTIONS", path: "/v1/search", action: "preflight" },
] as const;

export function allowedMethodsForPath(pathname: string): readonly string[] {
  return GATEWAY_ROUTE_SURFACE.filter((entry) => entry.path === pathname).map((entry) => entry.method);
}

export type GatewayDispatchResult =
  | { readonly kind: "matched"; readonly entry: GatewayRouteEntry }
  | { readonly kind: "method_not_allowed"; readonly allow: string }
  | { readonly kind: "not_found" };

export function dispatchGatewayRoute(method: string, pathname: string): GatewayDispatchResult {
  const allowed = allowedMethodsForPath(pathname);
  if (allowed.length === 0) return { kind: "not_found" };
  const entry = GATEWAY_ROUTE_SURFACE.find((item) => item.path === pathname && item.method === method);
  if (entry) return { kind: "matched", entry };
  return { kind: "method_not_allowed", allow: allowed.join(", ") };
}

export async function handleRequest(
  request: Request,
  env: Pick<Env, "MCP_RATE_LIMITER"> & { publication: () => Promise<string> },
  forward: (request: Request) => Promise<Response>,
  edgeHandler?: (request: Request) => Promise<Response>,
): Promise<Response> {
  const url = new URL(request.url);
  const origin = request.headers.get("Origin");
  if (origin && origin !== url.origin && !BROWSER_ORIGINS.has(origin)) {
    return new Response("Origin is not allowed", { status: 403 });
  }
  const headers = new Headers({ "Cache-Control": "no-store" });
  if (origin) {
    headers.set("Access-Control-Allow-Origin", origin);
    headers.set("Vary", "Origin");
    headers.set(
      "Access-Control-Expose-Headers",
      "Mcp-Session-Id, Mcp-Protocol-Version, Retry-After, ETag, X-Congress-Edge-Source, X-Congress-Release-Id, X-Congress-Subrequests",
    );
  }
  const reply = (message: string, status: number) => new Response(message, { status, headers });
  const dispatch = dispatchGatewayRoute(request.method, url.pathname);
  if (dispatch.kind === "not_found") return reply("Not found", 404);
  if (dispatch.kind === "method_not_allowed") {
    headers.set("Allow", dispatch.allow);
    return reply("Method not allowed", 405);
  }
  if (dispatch.entry.action === "discovery") {
    const publication = await env.publication().catch(() => null);
    return Response.json({ name: "Congress Explorer", mcp: "/mcp", publication }, { headers });
  }
  if (dispatch.entry.action === "preflight") {
    headers.set("Access-Control-Allow-Methods", allowedMethodsForPath(dispatch.entry.path).join(", "));
    const allowed = "Content-Type, Accept, Mcp-Protocol-Version, Mcp-Session-Id";
    headers.set("Access-Control-Allow-Headers", dispatch.entry.path === "/mcp" ? `${allowed}, Mcp-Method, Mcp-Name` : allowed);
    return new Response(null, { status: 204, headers });
  }
  const { success } = await env.MCP_RATE_LIMITER.limit({
    key: request.headers.get("CF-Connecting-IP") ?? "unknown",
  });
  if (!success) {
    headers.set("Retry-After", "60");
    return reply("Request limit reached; retry later", 429);
  }
  // Enforce the bound while reading, including chunked requests with no length.
  const chunks: Uint8Array[] = [];
  let size = 0;
  if (request.body) {
    const reader = request.body.getReader();
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > MAX_REQUEST_BYTES) {
          await reader.cancel();
          return reply("MCP request exceeds 64 KiB", 413);
        }
        chunks.push(value);
      }
    } finally {
      reader.releaseLock();
    }
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  const upstreamHeaders = new Headers(request.headers);
  upstreamHeaders.delete("Content-Length");
  // Never forward caller-provided proxy credentials or forwarding identities.
  upstreamHeaders.delete("Authorization");
  upstreamHeaders.delete("Cookie");
  upstreamHeaders.delete("X-Forwarded-For");
  try {
    const dispatchRequest = new Request(request.url, {
      method: request.method,
      headers: upstreamHeaders,
      body: size ? body : undefined,
      redirect: "manual",
      signal: request.signal,
    });
    const isEdge = dispatch.entry.action === "edge" && edgeHandler !== undefined;
    const mcpPost = dispatch.entry.path === "/mcp" && dispatch.entry.method === "POST";
    const response = edgeHandler && (isEdge || mcpPost)
      ? await edgeHandler(dispatchRequest)
      : await forward(dispatchRequest);
    const responseHeaders = new Headers(response.headers);
    headers.forEach((value, key) => {
      if (isEdge && key.toLowerCase() === "cache-control" && responseHeaders.has("Cache-Control")) {
        return;
      }
      responseHeaders.set(key, value);
    });
    return new Response(response.body, { status: response.status, headers: responseHeaders });
  } catch (error) {
    console.error(JSON.stringify({ event: "congress_mcp_upstream_failed", message: String(error) }));
    headers.set("Retry-After", "10");
    return reply("Congress Explorer is starting or temporarily unavailable; retry shortly", 503);
  }
}

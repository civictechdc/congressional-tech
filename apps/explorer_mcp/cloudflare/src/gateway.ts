const MAX_REQUEST_BYTES = 64 * 1024;
const BROWSER_ORIGINS = new Set(["https://chatgpt.com", "https://platform.openai.com"]);

export type GatewayRouteAction = "discovery" | "preflight" | "forward";

export interface GatewayRouteEntry {
  readonly method: string;
  readonly path: string;
  readonly action: GatewayRouteAction;
  readonly allowHeader?: string;
}

export const GATEWAY_ROUTE_SURFACE: readonly GatewayRouteEntry[] = [
  { method: "GET", path: "/", action: "discovery", allowHeader: "GET" },
  { method: "OPTIONS", path: "/mcp", action: "preflight", allowHeader: "POST, GET, DELETE, OPTIONS" },
  { method: "POST", path: "/mcp", action: "forward", allowHeader: "POST, GET, DELETE, OPTIONS" },
  { method: "GET", path: "/mcp", action: "forward", allowHeader: "POST, GET, DELETE, OPTIONS" },
  { method: "DELETE", path: "/mcp", action: "forward", allowHeader: "POST, GET, DELETE, OPTIONS" },
  { method: "GET", path: "/ready", action: "forward", allowHeader: "GET" },
] as const;

export type GatewayDispatchResult =
  | { readonly kind: "matched"; readonly entry: GatewayRouteEntry }
  | { readonly kind: "method_not_allowed"; readonly allow?: string }
  | { readonly kind: "not_found" };

export function dispatchGatewayRoute(method: string, pathname: string): GatewayDispatchResult {
  let pathKnown = false;
  let allowHeader: string | undefined;
  for (const entry of GATEWAY_ROUTE_SURFACE) {
    if (entry.path !== pathname) continue;
    pathKnown = true;
    if (entry.allowHeader) allowHeader = entry.allowHeader;
    if (entry.method === method) return { kind: "matched", entry };
  }
  return pathKnown ? { kind: "method_not_allowed", allow: allowHeader } : { kind: "not_found" };
}

export async function handleRequest(
  request: Request,
  env: Pick<Env, "MCP_RATE_LIMITER"> & { publication: () => Promise<string> },
  forward: (request: Request) => Promise<Response>,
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
    headers.set("Access-Control-Expose-Headers", "Mcp-Session-Id, Mcp-Protocol-Version, Retry-After");
  }
  const reply = (message: string, status: number) => new Response(message, { status, headers });
  const dispatch = dispatchGatewayRoute(request.method, url.pathname);
  if (dispatch.kind === "not_found") return reply("Not found", 404);
  if (dispatch.kind === "method_not_allowed") {
    if (dispatch.allow) headers.set("Allow", dispatch.allow);
    return reply("Method not allowed", 405);
  }
  if (dispatch.entry.action === "discovery") {
    const publication = await env.publication().catch(() => null);
    return Response.json({ name: "Congress Explorer", mcp: "/mcp", publication }, { headers });
  }
  if (dispatch.entry.action === "preflight") {
    headers.set("Access-Control-Allow-Methods", "POST, GET, DELETE, OPTIONS");
    headers.set("Access-Control-Allow-Headers", "Content-Type, Accept, Mcp-Protocol-Version, Mcp-Session-Id");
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
    const response = await forward(new Request(request.url, {
      method: request.method,
      headers: upstreamHeaders,
      body: size ? body : undefined,
      redirect: "manual",
      signal: request.signal,
    }));
    const responseHeaders = new Headers(response.headers);
    headers.forEach((value, key) => responseHeaders.set(key, value));
    return new Response(response.body, { status: response.status, headers: responseHeaders });
  } catch (error) {
    console.error(JSON.stringify({ event: "congress_mcp_upstream_failed", message: String(error) }));
    headers.set("Retry-After", "10");
    return reply("Congress Explorer is starting or temporarily unavailable; retry shortly", 503);
  }
}

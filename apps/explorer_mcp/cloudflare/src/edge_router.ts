/**
 * Edge-first R2-Range router bypassing the 11.01 s Cloudflare Container cold start
 * for eligible MCP tools, `/v1/resolve`, `/v1/graph/{neighbors,paths,macro}`, and `$0` lexical `/v1/search`.
 */

import { readEdgeTool } from "./edge_catalog.ts";
import { mcpError, mcpResponse, readMcpCall, selectEdgeTool, type McpCall } from "./edge_mcp.ts";
import { handleLexicalMetadataSearch } from "./edge_fshi.ts";
import {
  handleGraphMacro,
  handleGraphNeighbors,
  handleGraphPaths,
  handleResolve,
  loadEdgeGraphManifest,
} from "./edge_graph.ts";
import {
  EDGE_FALLBACK_REASON_HEADER,
  EDGE_RELEASE_HEADER,
  EDGE_SOURCE_HEADER,
  EDGE_SUBREQUESTS_HEADER,
  EDGE_MEMORY_HEADER,
  EdgeHttpError,
  EdgeR2Transport,
  MissingEdgeObjectError,
  assertReleaseIdMatches,
  assertValidReleaseId,
  decodeUtf8Strict,
  isPlainObject,
  parseStrictJson,
  releasePinnedHeaders,
  sha256Hex,
  type EdgeR2BucketLike,
  type EdgeTransportOptions,
} from "./edge_transport.ts";
import { releaseIdFromPublication } from "./publication.ts";

export interface EdgeHandlerEnv {
  readonly EDGE_BUCKET?: EdgeR2BucketLike;
  readonly EDGE_RELEASE_PREFIX?: string;
  readonly SPICYENGINE_ORIGIN?: string;
  readonly publication: () => Promise<string>;
}

const DEFAULT_EDGE_RELEASE_PREFIX = "viewer-publications/releases";

function edgeHeaders(releaseId: string | null, transport?: EdgeR2Transport): Headers {
  const headers = new Headers({
    "Cache-Control": "no-store",
    [EDGE_SOURCE_HEADER]: "r2-range",
    [EDGE_SUBREQUESTS_HEADER]: String(transport?.subrequests ?? 0),
    [EDGE_MEMORY_HEADER]: String(transport?.memoryBytes ?? 0),
  });
  if (releaseId) headers.set(EDGE_RELEASE_HEADER, releaseId);
  return headers;
}

function jsonError(error: EdgeHttpError, releaseId: string | null, call?: McpCall, transport?: EdgeR2Transport): Response {
  const headers = edgeHeaders(releaseId, transport);
  if (call) return mcpError(call, error, releaseId, headers);
  return Response.json({ error: error.code, message: error.message, release_id: releaseId }, { status: error.status, headers });
}

async function fallbackResponse(
  request: Request,
  fallback: (req: Request) => Promise<Response>,
  reason: string,
  releaseId: string | null,
  transport?: EdgeR2Transport,
): Promise<Response> {
  const res = await fallback(request);
  const headers = new Headers(res.headers);
  headers.set(EDGE_SOURCE_HEADER, "container-fallback");
  headers.set(EDGE_FALLBACK_REASON_HEADER, reason);
  headers.set("Cache-Control", "no-store");
  // A SpicyEngine mismatch may have refreshed the pointer on the retry.
  if (releaseId && !headers.has(EDGE_RELEASE_HEADER)) headers.set(EDGE_RELEASE_HEADER, releaseId);
  headers.set(EDGE_SUBREQUESTS_HEADER, String(transport?.subrequests ?? 0));
  return new Response(res.body, { status: res.status, headers });
}

export async function handleEdgeRequest(
  request: Request,
  env: EdgeHandlerEnv,
  fallback: (req: Request) => Promise<Response>,
  transportOptions: EdgeTransportOptions = {},
): Promise<Response> {
  const pathname = new URL(request.url).pathname;
  let releaseId: string | null = null;
  try {
    const pub = await env.publication();
    releaseId = assertValidReleaseId(releaseIdFromPublication(pub));
  } catch {
    return fallbackResponse(request, fallback, "pointer_unavailable", null);
  }
  const mcp = pathname === "/mcp";
  let call: McpCall | undefined;
  let bodyObj: Record<string, unknown>;
  let text: string;
  try {
    const raw = new Uint8Array(await request.clone().arrayBuffer());
    text = decodeUtf8Strict(raw, "request body");
    const parsed = raw.byteLength === 0 ? {} : parseStrictJson(text, "request body");
    if (mcp) {
      call = request.method === "POST" ? readMcpCall(request.headers, parsed) ?? undefined : undefined;
      if (!call) return fallbackResponse(request, fallback, "mcp_passthrough", releaseId);
    }
    if (!isPlainObject(parsed)) {
      return Response.json({ error: "invalid_body", message: "Expected a JSON object" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    bodyObj = parsed;
  } catch (error) {
    if (mcp) return fallbackResponse(request, fallback, "mcp_passthrough", releaseId);
    if (error instanceof EdgeHttpError) return jsonError(error, releaseId);
    return Response.json({ error: "invalid_body", message: "Invalid request JSON" }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }

  const basePrefix = (env.EDGE_RELEASE_PREFIX ?? DEFAULT_EDGE_RELEASE_PREFIX).replace(/^\/+|\/+$/g, "");
  const releasePrefix = `${basePrefix}/${releaseId}`;
  let transport: EdgeR2Transport | undefined;
  try {
    const tool = call && selectEdgeTool(call, releaseId, text);
    if (call && !tool) return fallbackResponse(request, fallback, "mcp_passthrough", releaseId);
    const pinnedByCaller = assertReleaseIdMatches(bodyObj.release_id, releaseId);
    if (!env.EDGE_BUCKET) return fallbackResponse(request, fallback, "bucket_unbound", releaseId);
    transport = new EdgeR2Transport(env.EDGE_BUCKET, transportOptions);
    if (call && tool) {
      const { manifest } = await loadEdgeGraphManifest(transport, releasePrefix, releaseId);
      const result = await readEdgeTool(transport, releasePrefix, manifest, tool, Boolean(env.SPICYENGINE_ORIGIN));
      if (!result) return fallbackResponse(request, fallback, "mcp_requires_container", releaseId, transport);
      return mcpResponse(call, result, edgeHeaders(releaseId, transport));
    }

    const canonicalBody = (value: unknown): string => {
      if (Array.isArray(value)) return `[${value.map(canonicalBody).join(",")}]`;
      if (isPlainObject(value)) {
        return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canonicalBody(value[k])}`).join(",")}}`;
      }
      return JSON.stringify(value);
    };
    const bodyHash = (await sha256Hex(new TextEncoder().encode(`${pathname}\0${canonicalBody(bodyObj)}`))).slice(0, 16);

    if (pathname === "/v1/search") {
      const { result, etag } = await handleLexicalMetadataSearch(transport, releasePrefix, releaseId, bodyObj);
      const headers = releasePinnedHeaders(
        releaseId,
        `${bodyHash}:${(etag ?? "ct_metadata").replace(/"/g, "")}`,
        pinnedByCaller,
        transport,
      );
      return Response.json(result, { status: 200, headers });
    }

    const { manifest, etag } = await loadEdgeGraphManifest(transport, releasePrefix, releaseId);
    let payload: Record<string, unknown>;
    if (pathname === "/v1/resolve") {
      payload = await handleResolve(transport, releasePrefix, manifest, bodyObj);
    } else if (pathname === "/v1/graph/neighbors") {
      payload = await handleGraphNeighbors(transport, manifest, bodyObj);
    } else if (pathname === "/v1/graph/paths") {
      payload = await handleGraphPaths(transport, manifest, bodyObj);
    } else if (pathname === "/v1/graph/macro") {
      payload = await handleGraphMacro(transport, manifest, bodyObj);
    } else {
      return Response.json({ error: "not_found" }, { status: 404, headers: { "Cache-Control": "no-store" } });
    }
    const headers = releasePinnedHeaders(
      releaseId,
      `${bodyHash}:${(etag ?? pathname).replace(/"/g, "")}`,
      pinnedByCaller,
      transport,
    );
    return Response.json(payload, { status: 200, headers });
  } catch (error) {
    if (error instanceof MissingEdgeObjectError) {
      return fallbackResponse(request, fallback, "r2_object_missing", releaseId, transport);
    }
    if (error instanceof EdgeHttpError) {
      return jsonError(error, releaseId, call, transport);
    }
    console.error(JSON.stringify({ event: "congress_edge_handler_failed", pathname, message: String(error) }));
    return jsonError(new EdgeHttpError(503, "edge_unavailable", "Edge R2-Range lookup temporarily unavailable"), releaseId, call, transport);
  }
}

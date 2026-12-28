/**
 * Edge-first R2-Range router bypassing the 11.01 s Cloudflare Container cold start
 * for `/v1/resolve`, `/v1/graph/{neighbors,paths,macro}`, and `$0` lexical `/v1/search`.
 */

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
  readonly publication: () => Promise<string>;
}

const DEFAULT_EDGE_RELEASE_PREFIX = "viewer-publications/releases";

function jsonError(error: EdgeHttpError, releaseId: string | null): Response {
  const headers = new Headers({
    "Cache-Control": "no-store",
    [EDGE_SOURCE_HEADER]: "r2-range",
  });
  if (releaseId) headers.set(EDGE_RELEASE_HEADER, releaseId);
  return Response.json({ error: error.code, message: error.message, release_id: releaseId }, { status: error.status, headers });
}

async function fallbackResponse(
  request: Request,
  fallback: (req: Request) => Promise<Response>,
  reason: string,
  releaseId: string | null,
): Promise<Response> {
  const res = await fallback(request);
  const headers = new Headers(res.headers);
  headers.set(EDGE_SOURCE_HEADER, "container-fallback");
  headers.set(EDGE_FALLBACK_REASON_HEADER, reason);
  headers.set("Cache-Control", "no-store");
  if (releaseId) headers.set(EDGE_RELEASE_HEADER, releaseId);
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
  if (!env.EDGE_BUCKET) {
    return fallbackResponse(request, fallback, "bucket_unbound", releaseId);
  }

  let bodyObj: Record<string, unknown>;
  try {
    const raw = new Uint8Array(await request.clone().arrayBuffer());
    const parsed = raw.byteLength === 0 ? {} : parseStrictJson(decodeUtf8Strict(raw, "request body"), "request body");
    if (!isPlainObject(parsed)) {
      return Response.json({ error: "invalid_body", message: "Expected a JSON object" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    bodyObj = parsed;
  } catch (error) {
    if (error instanceof EdgeHttpError) return jsonError(error, releaseId);
    return Response.json({ error: "invalid_body", message: "Invalid request JSON" }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }

  let pinnedByCaller = false;
  try {
    pinnedByCaller = assertReleaseIdMatches(bodyObj.release_id, releaseId);
  } catch (error) {
    if (error instanceof EdgeHttpError) return jsonError(error, releaseId);
    throw error;
  }

  const basePrefix = (env.EDGE_RELEASE_PREFIX ?? DEFAULT_EDGE_RELEASE_PREFIX).replace(/^\/+|\/+$/g, "");
  const releasePrefix = `${basePrefix}/${releaseId}`;
  const transport = new EdgeR2Transport(env.EDGE_BUCKET, transportOptions);

  const canonicalBody = (value: unknown): string => {
    if (Array.isArray(value)) return `[${value.map(canonicalBody).join(",")}]`;
    if (isPlainObject(value)) {
      return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canonicalBody(value[k])}`).join(",")}}`;
    }
    return JSON.stringify(value);
  };
  const bodyHash = (await sha256Hex(new TextEncoder().encode(`${pathname}\0${canonicalBody(bodyObj)}`))).slice(0, 16);

  try {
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
      return fallbackResponse(request, fallback, "r2_object_missing", releaseId);
    }
    if (error instanceof EdgeHttpError) {
      return jsonError(error, releaseId);
    }
    console.error(JSON.stringify({ event: "congress_edge_handler_failed", pathname, message: String(error) }));
    return jsonError(new EdgeHttpError(503, "edge_unavailable", "Edge R2-Range lookup temporarily unavailable"), releaseId);
  }
}

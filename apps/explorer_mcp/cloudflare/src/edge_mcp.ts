/** Only handle stateless JSON calls whose complete FastMCP result we can reproduce. */
import { assertLexicalSearch } from "./edge_fshi.ts";
import { assertPublicScope, assertReleaseIdMatches, isPlainObject, type EdgeHttpError } from "./edge_transport.ts";

type JsonObject = Record<string, unknown>;
const MODERN_PROTOCOL = "2026-07-28";
const HANDSHAKE_VERSIONS = new Set([null, "2025-03-26", "2025-06-18", "2025-11-25"]);
const PROTOCOL = "io.modelcontextprotocol/protocolVersion";
const CAPABILITIES = "io.modelcontextprotocol/clientCapabilities";
const CLIENT = "io.modelcontextprotocol/clientInfo";
const LOG_LEVEL = "io.modelcontextprotocol/logLevel";

export interface McpCall {
  id: string | number;
  name: string;
  args: JsonObject;
  modern: boolean;
}

function only(value: JsonObject, ...names: string[]): boolean {
  return Object.keys(value).every((name) => names.includes(name));
}

function validId(value: unknown): value is string | number {
  return typeof value === "string" || (typeof value === "number" && Number.isSafeInteger(value));
}

function isJsonMediaType(type: string): boolean {
  return type.split(";", 1)[0].trim().toLowerCase() === "application/json";
}

export function readMcpCall(headers: Headers, body: unknown): McpCall | null {
  // cli.serve uses stateless_http=True and json_response=True. Leave sessions,
  // negotiation, tasks and protocol extensions with FastMCP.
  if (headers.has("Mcp-Session-Id") || headers.has("Last-Event-ID") || headers.has("Content-Encoding") ||
      !isJsonMediaType(headers.get("Content-Type") ?? "") ||
      !headers.get("Accept")?.split(",").some(isJsonMediaType)) return null;
  if (!isPlainObject(body) || body.jsonrpc !== "2.0" || body.method !== "tools/call" ||
      !validId(body.id) ||
      !only(body, "jsonrpc", "id", "method", "params")) return null;
  const params = body.params;
  if (!isPlainObject(params) || typeof params.name !== "string" || !only(params, "name", "arguments", "_meta")) return null;
  const args = params.arguments === undefined ? {} : params.arguments;
  if (!isPlainObject(args)) return null;
  const version = headers.get("Mcp-Protocol-Version");
  const meta = params._meta;
  // FastMCP's default Client requests optional progress even for these
  // synchronous reads. Neither handler sends intermediate notifications.
  if (meta !== undefined && (!isPlainObject(meta) || (meta.progressToken !== undefined && !validId(meta.progressToken)))) return null;
  const modern = version === MODERN_PROTOCOL;
  if (modern) {
    if (headers.get("Mcp-Method") !== body.method || headers.get("Mcp-Name") !== params.name ||
        !isPlainObject(meta) || !only(meta, PROTOCOL, CAPABILITIES, CLIENT, LOG_LEVEL, "progressToken") ||
        meta[PROTOCOL] !== version || !isPlainObject(meta[CAPABILITIES]) || !only(meta[CAPABILITIES]) ||
        (meta[CLIENT] !== undefined && (!isPlainObject(meta[CLIENT]) || !only(meta[CLIENT], "name", "version") ||
          typeof meta[CLIENT].name !== "string" || typeof meta[CLIENT].version !== "string")) ||
        (meta[LOG_LEVEL] !== undefined && meta[LOG_LEVEL] !== "debug")) return null;
  } else if (!HANDSHAKE_VERSIONS.has(version) || (meta !== undefined && !only(meta, "progressToken"))) {
    return null;
  }
  return { id: body.id, name: params.name, args, modern };
}

export type EdgeTool =
  | { name: "get_overview" }
  | { name: "get_dataset_info"; selector: "relationship" | "recipe" | "table"; value: string }
  | { name: "get_entity"; table: string; field: string; id: string | number };

// Skip witnesses (supersession) and people (Bioguide secondary keys and
// aliases). A bill's secondary sponsor key is never a canonical bill ID.
const PRIMARY_KEYS = new Map([
  ["members", "bioguide_id"], ["committees", "system_code"], ["bills", "bill_id"],
  ["meetings", "event_id"], ["nominations", "nomination_id"], ["roll_call_votes", "vote_id"],
  ["organizations", "org_id"],
]);

function entityLookup(query: JsonObject): EdgeTool | null {
  const { table, fields, section, mode, limit, cursor } = query;
  if (!only(query, "table", "id", "fields", "section", "mode", "limit", "cursor") ||
      typeof table !== "string" || (section !== undefined && section !== "record") ||
      (mode !== undefined && mode !== "summary" && mode !== "detail") || cursor != null ||
      (limit !== undefined && (typeof limit !== "number" || !Number.isSafeInteger(limit) || limit < 1 || limit > 100))) return null;
  const field = PRIMARY_KEYS.get(table);
  if (!field || !Array.isArray(fields) || fields.length !== 1 || fields[0] !== field) return null;
  if (typeof query.id !== "string" && typeof query.id !== "number") return null;
  let id = query.id;
  if (table === "meetings") {
    if (typeof id === "string" && /^\d+$/.test(id.trim())) id = Number(id);
    if (typeof id !== "number" || !Number.isSafeInteger(id) || id < 1) return null;
  } else {
    if (typeof id !== "string" || !/^[a-zA-Z0-9_-]{1,128}$/.test(id.trim())) return null;
    if (table === "members") id = id.trim().toUpperCase();
    else if (table !== "roll_call_votes") id = id.trim().toLowerCase();
    if (table === "bills" && !/^\d+-[a-z]+-\d+$/.test(id)) return null;
  }
  return { name: "get_entity", table, field, id };
}

export function selectEdgeTool({ name, args }: McpCall, releaseId: string, raw: string): EdgeTool | null {
  // These guards also apply to unsupported search options. Never downgrade a
  // paid request to a keyword lookup or forward it to an embedding provider.
  for (const value of [args, args.query]) {
    if (!isPlainObject(value)) continue;
    if ((name === "search_data" && value.mode !== undefined) || value.mode === "semantic" || value.mode === "hybrid" ||
        value.autoEmbed === true || value.queryVector !== undefined || value.queryVectors !== undefined) {
      assertLexicalSearch(value);
    }
    assertPublicScope(value, "MCP tool arguments", true);
    if (["get_overview", "get_dataset_info", "get_entity", "resolve_entity", "pivot_graph", "get_entity_relationships",
      "search_data", "search_documents", "search_entities", "search_docs"].includes(name)) {
      assertReleaseIdMatches(value.release_id, releaseId);
    }
  }
  // JSON.parse erases the distinction between 1 and 1.0/1e0 that StrictInt
  // requires. Defer ambiguous inputs only after refusing paid vector options.
  if (/[:,\[]\s*-?\d+[.eE]/.test(raw)) return null;
  if (name === "get_overview" && only(args)) return { name };
  if (name === "get_dataset_info" && Object.keys(args).length === 1) {
    for (const selector of ["relationship", "recipe", "table"] as const) {
      const value = args[selector];
      if (typeof value !== "string" || !value) continue;
      if (selector === "table" && !["capture_scope", "capture_profile", "schema"].includes(value)) return null;
      return { name, selector, value };
    }
  }
  if (name === "get_entity" && only(args, "query") && isPlainObject(args.query)) return entityLookup(args.query);
  // resolve_entity and get_entity_relationships return SpicyEntities registry
  // records. Neither graph neighbors nor FSHI doc IDs are those records.
  return null;
}

export function mcpResponse(call: McpCall, data: JsonObject, headers: Headers): Response {
  const result = {
    content: [{ text: JSON.stringify(data), type: "text" }],
    isError: false,
    structuredContent: data,
    ...(call.modern && {
      resultType: "complete",
      // The HTTP parity test checks this against create_server's version.
      _meta: { "io.modelcontextprotocol/serverInfo": { name: "Congress Explorer", version: "0.6.7" } },
    }),
  };
  return Response.json({ jsonrpc: "2.0", id: call.id, result }, { headers });
}

export function mcpError(call: McpCall, error: EdgeHttpError, releaseId: string | null, headers: Headers): Response {
  const code = error.status === 400 ? -32602 : -32000;
  // Only modern FastMCP maps invalid parameters to an HTTP error after dispatch.
  const status = call.modern && code === -32602 ? 400 : 200;
  return Response.json({
    jsonrpc: "2.0", id: call.id,
    error: { code, message: error.message, data: { error: error.code, release_id: releaseId } },
  }, { status, headers });
}

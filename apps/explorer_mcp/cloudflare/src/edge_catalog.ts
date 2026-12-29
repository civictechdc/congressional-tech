/** Read only the published metadata needed by the selected Congress Explorer tool. */
import { parquetMetadata, parquetSchema } from "hyparquet/src/metadata.js";
import { handleResolve, type EdgeGraphManifest } from "./edge_graph.ts";
import type { EdgeTool } from "./edge_mcp.ts";
import {
  EdgeIntegrityError, EdgeReleaseMismatchError, assertPublicScope, decodeUtf8Strict, isPlainObject,
  MissingEdgeObjectError, parseStrictJson, sha256Hex, type EdgeR2Transport,
} from "./edge_transport.ts";

type JsonObject = Record<string, unknown>;
const MAX_RESULT = 128 << 10; // models.MAX_BYTES
const MAX_FOOTER = 256 << 10;
const encoder = new TextEncoder();

interface FileEntry {
  name: string;
  size: number;
  rows: number;
  sha256: string;
  md5?: string;
}

interface Catalog {
  releaseId: string;
  files: Map<string, FileEntry>;
  tables: Set<string>;
  textIndex: unknown;
}

async function catalog(transport: EdgeR2Transport, prefix: string, releaseId: string): Promise<Catalog | null> {
  const { value } = await transport.getJson(`${prefix}/manifest.json`);
  assertPublicScope(value, "archive manifest", true);
  if (value.release_id !== releaseId) throw new EdgeReleaseMismatchError("Archive and graph releases differ");
  if (value.schema_version !== 1 || !Array.isArray(value.files)) return null;
  const files = new Map<string, FileEntry>();
  const tables = new Set<string>();
  const identity: [string, string, number, number][] = [];
  for (const item of value.files) {
    if (!isPlainObject(item)) return null;
    assertPublicScope(item, "archive file", true);
    const { name, sha256, size, rows, md5 } = item;
    if (typeof name !== "string" || files.has(name) || !/^(?:[a-z_]+\.(?:json|parquet)|search_index\.sqlite)$/.test(name) ||
        item.shard != null || item.row_range != null || name === "documents.parquet" ||
        typeof sha256 !== "string" || !/^[a-f0-9]{64}$/.test(sha256) ||
        typeof size !== "number" || !Number.isSafeInteger(size) || size < 0 ||
        typeof rows !== "number" || !Number.isSafeInteger(rows) || rows < 0) return null;
    files.set(name, { name, sha256, size, rows, md5: typeof md5 === "string" ? md5 : undefined });
    if (name.endsWith(".parquet")) tables.add(name.slice(0, -8));
    identity.push([name, sha256, size, rows]);
  }
  // Match release.resolve's ordered file identity. Let Python validate other
  // layouts (including multi-file tables) instead of guessing table names.
  if (await sha256Hex(encoder.encode(JSON.stringify([1, identity]))) !== releaseId) {
    throw new EdgeReleaseMismatchError("Archive file list does not match the selected release");
  }
  if (!["list", "detail", "links", "urls", "sources", "recoveries", "url_state"].every((name) => tables.has(name)) ||
      !files.has("schema.json") || !files.has("capture_scope.json") ||
      files.get("list.parquet")?.rows !== files.get("detail.parquet")?.rows) return null;
  const index = value.text_index;
  const emptyIndex = Array.isArray(index) ? index.length === 0 : isPlainObject(index) && Object.keys(index).length === 0;
  return { releaseId, files, tables, textIndex: emptyIndex ? null : index };
}

function overview(data: Catalog, archiveSearch: boolean): JsonObject {
  // Reader.overview plus server.get_overview's configured hosted search profile.
  return {
    release_id: data.releaseId,
    tables: [...data.tables].sort(),
    capabilities: [
      "metadata_search", "entity_lookup", "document_metadata", "verified_document_text",
      "batch_documents", "read_only_sql", "published_relationships_and_recipes",
      ...(archiveSearch ? ["archive_document_search"] : []),
    ],
    corpus_text_index: data.textIndex || "unavailable in this release",
    discovery: {
      status: "get_dataset_status()", table: "get_dataset_info(table=...)",
      relationship: "get_dataset_info(relationship=...)", recipe: "get_dataset_info(recipe=...)",
      all: "get_dataset_info()", ...(archiveSearch && { archive_search: "docs_health()" }),
    },
    limits: { response_bytes: MAX_RESULT, batch_items: 10 },
    notes: [
      "Availability and coverage describe the selected release; missing data is unavailable.",
      "Document search reads metadata. Body text uses verified archived files.",
      "Entity mode=summary omits nested fields; fields selects exact published columns.",
    ],
  };
}

function datasetInfo(data: Catalog, schema: JsonObject, selector: "relationship" | "recipe", id: string): JsonObject | null {
  const entries = schema[`${selector}s`];
  if (schema.relationships_version !== 1 || !Array.isArray(entries)) return null;
  const entry = entries.find((item) => isPlainObject(item) && item.id === id);
  if (!isPlainObject(entry) || "release_id" in entry || "relationships_version" in entry) return null;
  let required = entry.requires;
  if (selector === "relationship") {
    if (!isPlainObject(entry.source) || !isPlainObject(entry.target)) return null;
    required = [entry.source, entry.target].filter((endpoint) => "table" in endpoint).map((endpoint) => endpoint.table);
  }
  if (!Array.isArray(required) || !required.every((name) => typeof name === "string")) return null;
  const missing = [...new Set(required.filter((name) => !data.tables.has(name)))].sort();
  return { release_id: data.releaseId, relationships_version: 1, ...entry, available: !missing.length, missing_tables: missing };
}

async function controlFile(transport: EdgeR2Transport, prefix: string, data: Catalog, name: string): Promise<JsonObject | null> {
  const file = data.files.get(`${name}.json`);
  if (!file || file.size > (2 << 20)) return null;
  const { bytes } = await transport.getWholeBytes(`${prefix}/${file.name}`);
  if (bytes.length !== file.size || await sha256Hex(bytes) !== file.sha256) {
    throw new EdgeIntegrityError("Published control checksum or size mismatch");
  }
  const value = parseStrictJson(decodeUtf8Strict(bytes, name), name);
  if (!isPlainObject(value)) return null;
  assertPublicScope(value, name, true);
  return value;
}

type EntityLookup = Extract<EdgeTool, { name: "get_entity" }>;

async function omittedFields(
  transport: EdgeR2Transport, prefix: string, releaseId: string, { table, field, id }: EntityLookup,
): Promise<string[] | null> {
  const data = await catalog(transport, prefix, releaseId);
  if (!data) return null;
  const file = data.files.get(`${table}.parquet`);
  if (!file || !file.rows || file.size < 12) return null;
  const schema = await controlFile(transport, prefix, data, "schema");
  if (!schema || !Array.isArray(schema.files)) return null;
  const entry = schema.files.find((item) => isPlainObject(item) && item.name === file.name);
  const identity = entry?.identity;
  if (identity?.kind !== "primary_key" || identity.scope !== "published identifier" ||
      !Array.isArray(identity.fields) || identity.fields.length !== 1 || identity.fields[0] !== field) return null;

  // Reader reports physical column order, which can differ from schema.json.
  // Most footers fit in 8 KiB. Fetch a larger tail only when the trailer requires it.
  const tail = async (length: number) => {
    const { bytes, totalSize, etag } = await transport.getRangeBytes(`${prefix}/${file.name}`, file.size - length, length);
    if (bytes.length !== length || totalSize !== file.size) throw new EdgeIntegrityError("Unexpected Parquet tail size");
    if (length === file.size) {
      if (await sha256Hex(bytes) !== file.sha256) throw new EdgeIntegrityError("Parquet file checksum mismatch");
    } else {
      // Only a single-part ETag can verify the whole-file MD5. Multipart
      // ETags encode a digest of part digests and the part count.
      if (!file.md5 || !etag || !/^"[0-9a-f]{32}"$/i.test(etag)) return null;
      if (etag.toLowerCase() !== `"${file.md5.toLowerCase()}"`) {
        throw new EdgeIntegrityError("Parquet object differs from the selected release");
      }
    }
    return bytes;
  };
  let bytes = await tail(Math.min(8192, file.size));
  if (!bytes) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
  const length = view.getUint32(bytes.length - 8, true) + 8;
  if (length > MAX_FOOTER || length > file.size - 4) return null;
  if (length > bytes.length) bytes = await tail(length);
  if (!bytes) return null;
  const footer = parquetMetadata(bytes, { geoparquet: false });
  if (footer.num_rows !== BigInt(file.rows)) throw new EdgeIntegrityError("Parquet row count differs from the release");
  const columns = parquetSchema(footer).children.map(({ element }) => element);
  const primary = columns.find((column) => column.name === field);
  if (!primary || (typeof id === "number" ? primary.type !== "INT64" :
    primary.converted_type !== "UTF8" && primary.logical_type?.type !== "STRING")) return null;
  return columns.map((c) => c.name).filter((name) => name !== field);
}

async function record(
  transport: EdgeR2Transport, prefix: string, graph: EdgeGraphManifest, tool: EntityLookup,
): Promise<JsonObject | null> {
  if (!graph.exactKeysManifestKey) return null;
  const { table, id, field } = tool;
  const key = `${table}:${id}`;
  // The exact index and archive metadata are independent after public graph
  // admission. Wait for both so a missing file cannot mask a refusal.
  const [lookup, omitted] = await Promise.allSettled([
    handleResolve(transport, prefix, graph, { key, limit: 2 }, tool),
    omittedFields(transport, prefix, graph.releaseId, tool),
  ]);
  for (const result of [lookup, omitted]) {
    if (result.status === "rejected" && !(result.reason instanceof MissingEdgeObjectError)) throw result.reason;
  }
  if (lookup.status === "rejected") throw lookup.reason;
  if (omitted.status === "rejected") throw omitted.reason;
  const { hits } = lookup.value;
  // Compaction folds punctuation/case. A miss, collision or secondary-key hit
  // cannot establish a unique published row. Python owns redirects and errors.
  if (!omitted.value || !Array.isArray(hits) || hits.length !== 1 || hits[0].lookupKey !== key ||
      hits[0].nodeId >= graph.nodes) return null;
  return {
    rows: [{ [field]: id }], has_more: false, release_id: graph.releaseId,
    omitted_fields: omitted.value,
    detail_access: "Use mode=detail, fields=[...], or query_sql to slice large nested lists.",
  };
}

export async function readEdgeTool(
  transport: EdgeR2Transport, prefix: string, graph: EdgeGraphManifest, tool: EdgeTool, archiveSearch: boolean,
): Promise<JsonObject | null> {
  let result: JsonObject | null;
  let limit = MAX_RESULT;
  if (tool.name === "get_entity") {
    result = await record(transport, prefix, graph, tool);
  } else {
    const data = await catalog(transport, prefix, graph.releaseId);
    if (!data) return null;
    if (tool.name === "get_overview") {
      result = overview(data, archiveSearch);
    } else if (tool.selector === "table") {
      limit -= 4096; // Reader.dataset_info reserves space for control responses.
      result = await controlFile(transport, prefix, data, tool.value);
    } else {
      const schema = await controlFile(transport, prefix, data, "schema");
      result = schema && datasetInfo(data, schema, tool.selector, tool.value);
    }
  }
  return result && encoder.encode(JSON.stringify(result)).length <= limit ? result : null;
}

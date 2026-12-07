/**
 * Zero-server browser lookup against the published SpicyEntities public lookup pack
 * (`https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json`).
 *
 * Uses `hyparquet` HTTP Range requests with row-group statistics pruning so a point
 * lookup transfers only the matching row group (~150-250 KB) on demand.
 */

import {
  buildSpicyGovLinks,
  externalEntityIdUrl,
  normalizeEntityScheme,
  type SpicyGovDeepLink,
} from './entity-resolvers.ts';

export const DEFAULT_SPICYENTITIES_PACK_URL =
  'https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json';

export interface LookupPackFileMeta {
  readonly path: string;
  readonly byteSize: number;
  readonly rows: number;
  readonly rowGroups?: number;
  readonly sha256: string;
}

export interface LookupPackManifest {
  readonly format: string;
  readonly audience: string;
  readonly asOf?: string;
  readonly releaseId?: string;
  readonly sourceLockSha256: string;
  readonly baseUrl?: string;
  readonly schemeAliases?: Readonly<Record<string, string>>;
  readonly files: {
    readonly entities: LookupPackFileMeta;
    readonly identifiers: LookupPackFileMeta;
    readonly witness_decisions?: LookupPackFileMeta;
  };
}

export interface ResolvedCrossIdentifier {
  readonly source_system: string;
  readonly source_identifier: string;
  readonly is_primary: boolean;
  readonly externalUrl: string | null;
}

export interface ResolvedSpicyEntity {
  readonly entity_id: string;
  readonly entity_kind: string;
  readonly canonical_name: string;
  readonly kind_detail: string | null;
  readonly status: string | null;
  readonly resolution_status: string | null;
  readonly current_entity_id: string | null;
  readonly current_successor_entity_ids: readonly string[];
  readonly identifier_count: number;
  readonly identifiers: readonly ResolvedCrossIdentifier[];
  readonly spicyGovLinks: readonly SpicyGovDeepLink[];
}

export interface WitnessDecisionRecord {
  readonly witness_key: string;
  readonly lda_lobbyist_id: string | null;
  readonly decision: string;
  readonly rule: string | null;
  readonly chamber: string | null;
  readonly disposition: string | null;
  readonly ruling: string | null;
}

export interface SpicyEntitiesLookupResponse {
  readonly resolved: boolean;
  readonly asOf?: string;
  readonly sourceLockSha256?: string;
  readonly entities: readonly ResolvedSpicyEntity[];
  readonly witnessDecisions: readonly WitnessDecisionRecord[];
}

interface ParquetFileHandle {
  readonly file: unknown;
  readonly metadata: unknown;
}

interface CachedPack {
  readonly manifest: LookupPackManifest;
  readonly baseUrl: string;
  readonly handles: Map<string, Promise<ParquetFileHandle>>;
}

const packCache = new Map<string, Promise<CachedPack>>();

function resolveBaseUrl(manifestUrl: string, manifest: LookupPackManifest): string {
  if (manifest.baseUrl && manifest.baseUrl.trim()) {
    return manifest.baseUrl.endsWith('/') ? manifest.baseUrl : `${manifest.baseUrl}/`;
  }
  return new URL('./', manifestUrl).toString();
}

function parseSuccessorIds(raw: unknown): string[] {
  if (typeof raw !== 'string') return [];
  const trimmed = raw.trim();
  if (!trimmed) return [];
  return trimmed.split(/[\s,|]+/).filter(Boolean);
}

function parseEmbeddedIdentifiersTsv(raw: unknown): ResolvedCrossIdentifier[] {
  if (typeof raw !== 'string' || !raw.trim()) return [];
  return raw
    .split('\n')
    .filter(Boolean)
    .map((line) => {
      const [source_system = '', source_identifier = '', p = '0'] = line.split('\t');
      return {
        source_system,
        source_identifier,
        is_primary: p === '1',
        externalUrl: externalEntityIdUrl(source_system, source_identifier),
      };
    })
    .filter((item) => item.source_system && item.source_identifier)
    .sort(
      (a, b) =>
        Number(b.is_primary) - Number(a.is_primary) ||
        a.source_system.localeCompare(b.source_system) ||
        a.source_identifier.localeCompare(b.source_identifier),
    )
    .slice(0, 25);
}

function parseEmbeddedIdentifiers(raw: unknown): ResolvedCrossIdentifier[] {
  if (typeof raw !== 'string' || !raw.trim()) return [];
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .slice(0, 25)
      .map((entry) => {
        const source_system = String((entry as Record<string, unknown>)?.s ?? '');
        const source_identifier = String((entry as Record<string, unknown>)?.v ?? '');
        return {
          source_system,
          source_identifier,
          is_primary: Boolean((entry as Record<string, unknown>)?.p),
          externalUrl: externalEntityIdUrl(source_system, source_identifier),
        };
      })
      .filter((p) => p.source_system && p.source_identifier);
  } catch {
    return [];
  }
}

async function loadPack(manifestUrl: string, fetchImpl: typeof fetch = fetch): Promise<CachedPack> {
  const existing = packCache.get(manifestUrl);
  if (existing) return existing;
  const promise = (async (): Promise<CachedPack> => {
    const resp = await fetchImpl(manifestUrl);
    if (!resp.ok) {
      throw new Error(`SpicyEntities lookup pack HTTP ${resp.status}`);
    }
    const manifest = (await resp.json()) as LookupPackManifest;
    if (manifest.format !== 'spicyentities-public-lookup-pack/1') {
      throw new Error(`Unsupported SpicyEntities lookup pack format: ${String(manifest.format)}`);
    }
    if (manifest.audience !== 'publishable') {
      throw new Error(`Refusing non-publishable lookup pack audience: ${String(manifest.audience)}`);
    }
    return {
      manifest,
      baseUrl: resolveBaseUrl(manifestUrl, manifest),
      handles: new Map(),
    };
  })().catch((err) => {
    packCache.delete(manifestUrl);
    throw err;
  });
  packCache.set(manifestUrl, promise);
  return promise;
}

async function openParquet(
  pack: CachedPack,
  meta: LookupPackFileMeta,
  fetchImpl?: typeof fetch,
): Promise<ParquetFileHandle> {
  const url = new URL(meta.path, pack.baseUrl).toString();
  const cached = pack.handles.get(url);
  if (cached) return cached;
  const promise = (async () => {
    const { asyncBufferFromUrl, parquetMetadataAsync } = await import('hyparquet');
    const file = await asyncBufferFromUrl({
      url,
      byteLength: meta.byteSize,
      ...(fetchImpl ? { fetch: fetchImpl } : {}),
    });
    const metadata = await parquetMetadataAsync(file);
    return { file, metadata };
  })().catch((err) => {
    pack.handles.delete(url);
    throw err;
  });
  pack.handles.set(url, promise);
  return promise;
}

export async function lookupSpicyEntities(
  identifiers: readonly { readonly scheme: string; readonly value: string }[],
  options?: {
    readonly witnessKeys?: readonly string[];
    readonly manifestUrl?: string;
    readonly fetchImpl?: typeof fetch;
  },
): Promise<SpicyEntitiesLookupResponse> {
  const manifestUrl = options?.manifestUrl ?? DEFAULT_SPICYENTITIES_PACK_URL;
  const fetchImpl = options?.fetchImpl ?? fetch;
  const pack = await loadPack(manifestUrl, fetchImpl);
  const [{ parquetReadObjects }, { compressors }] = await Promise.all([
    import('hyparquet'),
    import('hyparquet-compressors'),
  ]);

  const idHandle = await openParquet(pack, pack.manifest.files.identifiers, options?.fetchImpl);
  const entityIds = new Set<string>();

  for (const { scheme, value } of identifiers) {
    const val = value.trim();
    if (!scheme.trim() || !val) continue;
    const norm = normalizeEntityScheme(scheme);
    const sys = pack.manifest.schemeAliases?.[norm] ?? norm;
    const rows = (await parquetReadObjects({
      file: idHandle.file as never,
      metadata: idHandle.metadata as never,
      compressors,
      filter: { source_system: { $eq: sys }, source_identifier: { $eq: val } },
    })) as Record<string, unknown>[];
    for (const r of rows) {
      const eid = String(r.entity_id ?? '').trim();
      if (eid) entityIds.add(eid);
    }
    if (entityIds.size >= 3) break;
  }

  const witnessDecisions: WitnessDecisionRecord[] = [];
  const witnessKeys = [...new Set((options?.witnessKeys ?? []).map((k) => k.trim()).filter(Boolean))].slice(0, 10);
  if (witnessKeys.length > 0 && pack.manifest.files.witness_decisions) {
    const wHandle = await openParquet(pack, pack.manifest.files.witness_decisions, options?.fetchImpl);
    for (const wk of witnessKeys) {
      const wRows = (await parquetReadObjects({
        file: wHandle.file as never,
        metadata: wHandle.metadata as never,
        compressors,
        filter: { witness_key: { $eq: wk } },
      })) as Record<string, unknown>[];
      for (const r of wRows) {
        witnessDecisions.push({
          witness_key: String(r.witness_key ?? wk),
          lda_lobbyist_id: r.lda_lobbyist_id != null ? String(r.lda_lobbyist_id) : null,
          decision: String(r.decision ?? ''),
          rule: r.rule != null ? String(r.rule) : null,
          chamber: r.chamber != null ? String(r.chamber) : null,
          disposition: r.disposition != null ? String(r.disposition) : null,
          ruling: r.ruling != null ? String(r.ruling) : null,
        });
      }
    }
  }

  const entities: ResolvedSpicyEntity[] = [];
  if (entityIds.size > 0) {
    const entHandle = await openParquet(pack, pack.manifest.files.entities, options?.fetchImpl);
    for (const eid of [...entityIds].slice(0, 3)) {
      const entRows = (await parquetReadObjects({
        file: entHandle.file as never,
        metadata: entHandle.metadata as never,
        compressors,
        filter: { entity_id: { $eq: eid } },
      })) as Record<string, unknown>[];
      const row = entRows[0];
      if (!row) continue;

      let crossIds: ResolvedCrossIdentifier[];
      if (typeof row.identifiers_tsv === 'string') {
        crossIds = parseEmbeddedIdentifiersTsv(row.identifiers_tsv);
      } else if (typeof row.identifiers_json === 'string') {
        crossIds = parseEmbeddedIdentifiers(row.identifiers_json);
      } else {
        const peerRows = (await parquetReadObjects({
          file: idHandle.file as never,
          metadata: idHandle.metadata as never,
          compressors,
          filter: { entity_id: { $eq: eid } },
        })) as Record<string, unknown>[];
        crossIds = peerRows
          .slice(0, 25)
          .map((p) => {
            const source_system = String(p.source_system ?? '');
            const source_identifier = String(p.source_identifier ?? '');
            return {
              source_system,
              source_identifier,
              is_primary: Boolean(p.is_primary),
              externalUrl: externalEntityIdUrl(source_system, source_identifier),
            };
          })
          .filter((p) => p.source_system && p.source_identifier);
      }

      entities.push({
        entity_id: String(row.entity_id),
        entity_kind: String(row.entity_kind ?? ''),
        canonical_name: String(row.canonical_name ?? row.entity_id),
        kind_detail: row.kind_detail != null ? String(row.kind_detail) : null,
        status: row.status != null ? String(row.status) : null,
        resolution_status: row.resolution_status != null ? String(row.resolution_status) : null,
        current_entity_id: row.current_entity_id != null ? String(row.current_entity_id) : null,
        current_successor_entity_ids: parseSuccessorIds(row.current_successor_entity_ids),
        identifier_count: Number(row.identifier_count ?? crossIds.length),
        identifiers: crossIds,
        spicyGovLinks: buildSpicyGovLinks(
          crossIds.map((c) => ({ scheme: c.source_system, value: c.source_identifier })),
        ),
      });
    }
  }

  return {
    resolved: entities.length > 0 || witnessDecisions.length > 0,
    asOf: pack.manifest.asOf,
    sourceLockSha256: pack.manifest.sourceLockSha256,
    entities,
    witnessDecisions,
  };
}

export function clearSpicyEntitiesPackCache(): void {
  packCache.clear();
}

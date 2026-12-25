/** Finds and reads the published tables of a DDK catalog. */
import { createHash } from 'node:crypto';
import { createWriteStream, existsSync, mkdirSync, renameSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { asyncBufferFromFile, parquetMetadataAsync, parquetReadObjects } from 'hyparquet';
import { compressors } from 'hyparquet-compressors';

export const POINTERS = {
  'SpicyGov': 'https://data.spicygov.ai/ddk-catalogs/spicy-regs/current.json',
  'Congressional Tech': 'https://congressional-data.spicygov.ai/ddk-catalogs/congressional-tech/current.json',
} as const;
export type CatalogName = keyof typeof POINTERS;

export type Row = Record<string, unknown>;
type Filter = NonNullable<Parameters<typeof parquetReadObjects>[0]['filter']>;
interface Member { url: string; sha256: string; rows: number; size: number; }

const AGENT = { 'user-agent': 'spicygov-congress-site/1.0' };
const RETRIES = 4;

async function retry<T>(what: string, run: () => Promise<T>): Promise<T> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await run();
    } catch (error) {
      if (attempt === RETRIES) throw new Error(`Could not read ${what}`, { cause: error });
      await new Promise((resolve) => setTimeout(resolve, 1000 * 2 ** attempt));
    }
  }
}

async function get(url: string): Promise<Response> {
  const response = await fetch(url, { headers: AGENT, signal: AbortSignal.timeout(600_000) });
  if (!response.ok || !response.body) throw new Error(`HTTP ${response.status} from ${url}`);
  return response;
}

const sha256 = (bytes: Uint8Array): string => createHash('sha256').update(bytes).digest('hex');

/** One release of one catalog. Everything read through it comes from that release. */
export class Catalog {
  readonly name: CatalogName;
  readonly releaseId: string;
  readonly #tables: ReadonlyMap<string, Member[]>;
  readonly #cache: string;

  private constructor(name: CatalogName, releaseId: string, tables: ReadonlyMap<string, Member[]>, cache: string) {
    this.name = name;
    this.releaseId = releaseId;
    this.#tables = tables;
    this.#cache = cache;
  }

  static async open(name: CatalogName, cache: string): Promise<Catalog> {
    const pointerUrl = POINTERS[name];
    const pointer = await retry(pointerUrl, async () => (await get(pointerUrl)).json() as Promise<{ release_id: string; release_manifest: { remote_key: string; sha256: string } }>);
    const manifestUrl = new URL(`/${pointer.release_manifest.remote_key}`, pointerUrl).href;
    const manifest = await retry(manifestUrl, async () => {
      const bytes = new Uint8Array(await (await get(manifestUrl)).arrayBuffer());
      if (sha256(bytes) !== pointer.release_manifest.sha256) throw new Error('The manifest does not match its checksum');
      return JSON.parse(new TextDecoder().decode(bytes)) as { logical_tables: { table_name: string; members: Member[] }[] };
    });
    return new Catalog(name, pointer.release_id, new Map(manifest.logical_tables.map((t) => [t.table_name, t.members])), cache);
  }

  #members(table: string): Member[] {
    const members = this.#tables.get(table);
    if (!members?.length) throw new Error(`${this.name} has no table named ${table}`);
    return members;
  }

  /** Changes only when the table's contents change. */
  version(table: string): string {
    return sha256(new TextEncoder().encode(this.#members(table).map((m) => m.sha256).join()));
  }

  async #file(member: Member): Promise<string> {
    mkdirSync(this.#cache, { recursive: true });
    const path = join(this.#cache, `${member.sha256}.parquet`);
    if (existsSync(path)) return path;
    await retry(member.url, async () => {
      const partial = `${path}.${process.pid}.part`;
      const hash = createHash('sha256');
      try {
        const body = Readable.fromWeb((await get(member.url)).body as Parameters<typeof Readable.fromWeb>[0]);
        await pipeline(body, new Transform({ transform(chunk, _encoding, done) { hash.update(chunk); done(null, chunk); } }), createWriteStream(partial));
        if (hash.digest('hex') !== member.sha256) throw new Error('The file does not match its checksum');
        renameSync(partial, path);
      } finally {
        rmSync(partial, { force: true });
      }
    });
    return path;
  }

  /** Reads one stretch of rows at a time, so a large table never sits in memory whole. */
  async *batches(table: string, columns: string[], filter?: Filter): AsyncGenerator<Row[]> {
    for (const member of this.#members(table)) {
      const file = await asyncBufferFromFile(await this.#file(member));
      const metadata = await parquetMetadataAsync(file);
      const present = new Set(metadata.schema.map((s) => s.name));
      const missing = columns.filter((c) => !present.has(c));
      if (missing.length) throw new Error(`${this.name} table ${table} no longer has: ${missing.join(', ')}`);
      let rowStart = 0;
      for (const group of metadata.row_groups) {
        const rowEnd = rowStart + Number(group.num_rows);
        yield await parquetReadObjects({ file, metadata, columns, compressors, rowStart, rowEnd, ...(filter ? { filter } : {}) });
        rowStart = rowEnd;
      }
    }
  }

  async rows(table: string, columns: string[], filter?: Filter): Promise<Row[]> {
    const all: Row[] = [];
    for await (const batch of this.batches(table, columns, filter)) for (const row of batch) all.push(row);
    return all;
  }
}

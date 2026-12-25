/** Reads the live tables and writes the whole site to dist/. */
import { join } from 'node:path';
import { loadRecords } from './load.ts';
import { writeSite } from './write.ts';

const root = join(import.meta.dirname, '..');
/** The next Congress starts on January 3, 2027. Its pages need this number raised. */
const CONGRESS = 119;
const started = Date.now();
const log = (line: string): void => console.log(`${((Date.now() - started) / 1000).toFixed(0)}s ${line}`);

const records = await loadRecords({ congress: CONGRESS, today: new Date().toISOString().slice(0, 10), cache: process.env.DDK_CACHE ?? join(root, '.cache'), log });
/** A half-empty release must never replace a good site. */
const least: [string, number, number][] = [['bills', records.bills.length, 15_000], ['votes', records.votes.length, 1_000], ['meetings', records.hearings.length, 2_000]];
for (const [name, found, floor] of least) if (found < floor) throw new Error(`Only ${found} ${name}. Expected at least ${floor}.`);

const out = join(root, 'dist');
const { pages, bytes } = writeSite(records, { out, base: process.env.SITE_BASE ?? '/', ...(process.env.SITE_ORIGIN ? { origin: process.env.SITE_ORIGIN } : {}) });
log(`${pages} pages, ${(bytes / 1e6).toFixed(0)} MB, records as of ${records.asOf}`);

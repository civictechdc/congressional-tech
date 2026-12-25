/** Which groups reported lobbying on which bill, read from the words of their filings. */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Catalog, Row } from './ddk.ts';
import type { Lobbying } from './model.ts';

const BILL = /(?<![A-Za-z0-9.])(H\.?\s?R\.?|S\.?|H\.?\s?J\.?\s?Res\.?|S\.?\s?J\.?\s?Res\.?|H\.?\s?Con\.?\s?Res\.?|S\.?\s?Con\.?\s?Res\.?|H\.?\s?Res\.?|S\.?\s?Res\.?)\s*(?:No\.?\s*)?(\d{1,5})\b(?!\s*(?:million|billion|%))/gi;
/** Bill numbers start again with every Congress, and filings often name the one they mean. */
const CONGRESS = /\b(1[01]\d)(?:th|st|nd|rd)\b/i;

/** The bills a filing's text names, leaving out any it places in another Congress. */
export function billsNamed(text: string, congress: number): string[] {
  const found = new Set<string>();
  for (const m of text.matchAll(BILL)) {
    const after = text.slice(m.index + m[0].length, m.index + m[0].length + 60).split(/[;\n]/)[0]!;
    const stated = CONGRESS.exec(after);
    if (stated && Number(stated[1]) !== congress) continue;
    found.add(`${congress}-${m[1]!.toLowerCase().replace(/[^a-z]/g, '')}-${Number(m[2])}`);
  }
  return [...found];
}

const PLAIN_WORDS = new Set(['act', 'the', 'of', 'and', 'for', 'to', 'in', 'a', 'an', 'on', 'by', 'with', 'our', 'america', 'american', 'national', 'federal']);
const wordsOf = (title: string): string[] => title.toLowerCase().match(/[a-z]{2,}/g)?.filter((w) => !PLAIN_WORDS.has(w)) ?? [];

/** True when the filing gives this number a title that shares no word with any the bill has had. */
export function namesAnother(description: string, bill: string, titles: readonly string[]): boolean {
  const flat = description.replace(/\s+/g, ' ');
  const [, type, number] = bill.split('-');
  const known = new Set(titles.flatMap(wordsOf));
  let other = false;
  for (const m of flat.matchAll(BILL)) {
    if (m[1]!.toLowerCase().replace(/[^a-z]/g, '') !== type || String(Number(m[2])) !== number) continue;
    const title = /^[\s,:\-–—("“]*((?:the )?[A-Z][A-Za-z'’&,\- ]{3,100}? Act)\b/.exec(flat.slice(m.index + m[0].length))?.[1];
    // Some filings put the name first: "CIRCUIT Act HR 4128".
    const before = / Act[\s,(–—-]*$/.test(flat.slice(0, m.index)) ? wordsOf(flat.slice(Math.max(0, m.index - 80), m.index).split(/[;.]/).at(-1)!) : [];
    if (before.some((w) => known.has(w))) return false;
    const words = title ? wordsOf(title) : [];
    if (!words.length || words.some((w) => known.has(w))) return false;
    other = true;
  }
  return other;
}

interface Filing { client: string; posted: string; url: string; period: string; }
export type LobbyingByBill = Record<string, { groups: number; list: Lobbying[] }>;

/** The most filings first. A page lists this many groups and states the total. */
export const GROUPS_LISTED = 60;
/** Raise this when the rules above change, so saved results are worked out again. */
const RULES = 3;

const text = (v: unknown): string => String(v ?? '').trim();
/** Filings give most client names in capitals. They are shown as filed. */
const clientKey = (name: string): string => name.toLowerCase().replace(/[^a-z0-9]+/g, ' ').replace(/\b(?:the|inc|llc|corp|corporation|ltd|co|company)\b/g, '').replace(/\s+/g, ' ').trim();

export async function lobbyingByBill(gov: Catalog, congress: number, years: number[], bills: ReadonlyMap<string, { introduced: string; titles: string[] }>, cache: string): Promise<LobbyingByBill> {
  const key = [RULES, congress, gov.version('lobbying_filings').slice(0, 16), gov.version('lobbying_activities').slice(0, 16), gov.version('congress_bills').slice(0, 16)].join('-');
  const saved = join(cache, `lobbying-${key}.json`);
  if (existsSync(saved)) return JSON.parse(readFileSync(saved, 'utf8')) as LobbyingByBill;

  // An amended filing repeats the one it replaces, so keep only the newest for each quarter.
  const newest = new Map<string, { id: string; filing: Filing }>();
  const columns = ['filing_uuid', 'filing_year', 'filing_period', 'dt_posted', 'registrant_id', 'client_id', 'client_name', 'url'];
  for await (const batch of gov.batches('lobbying_filings', columns)) {
    for (const row of batch) {
      if (!years.includes(Number(row.filing_year))) continue;
      const posted = row.dt_posted instanceof Date ? row.dt_posted.toISOString() : text(row.dt_posted);
      const quarter = [row.registrant_id, row.client_id, row.filing_year, row.filing_period].map(text).join('|');
      const known = newest.get(quarter);
      if (!known || known.filing.posted < posted) {
        newest.set(quarter, { id: text(row.filing_uuid), filing: { client: text(row.client_name), posted, url: text(row.url), period: quarter } });
      }
    }
  }
  const filings = new Map([...newest.values()].map(({ id, filing }) => [id, filing]));

  const groups = new Map<string, Map<string, { client: string; ids: Set<string>; latest: string; text: string; url: string }>>();
  for await (const batch of gov.batches('lobbying_activities', ['filing_uuid', 'description'])) {
    for (const row of batch as Row[]) {
      const id = text(row.filing_uuid);
      const filing = filings.get(id);
      if (!filing) continue;
      const description = text(row.description);
      for (const bill of billsNamed(description, congress)) {
        const known = bills.get(bill);
        // A filing cannot be about a bill that did not exist yet.
        if (!known || filing.posted.slice(0, 10) < known.introduced || namesAnother(description, bill, known.titles)) continue;
        let clients = groups.get(bill);
        if (!clients) groups.set(bill, clients = new Map());
        const clientId = clientKey(filing.client);
        const seen = clients.get(clientId);
        if (!seen) clients.set(clientId, { client: filing.client, ids: new Set([id]), latest: filing.posted, text: description, url: filing.url });
        else {
          seen.ids.add(id);
          if (filing.posted > seen.latest) Object.assign(seen, { client: filing.client, latest: filing.posted, text: description, url: filing.url });
        }
      }
    }
  }
  const result: LobbyingByBill = {};
  for (const [bill, clients] of groups) {
    const list = [...clients.values()]
      .map((c): Lobbying => ({ client: c.client, filings: c.ids.size, latest: c.latest.slice(0, 10), text: around(c.text, bill), url: c.url }))
      .sort((a, b) => b.filings - a.filings || b.latest.localeCompare(a.latest) || a.client.localeCompare(b.client));
    result[bill] = { groups: list.length, list: list.slice(0, GROUPS_LISTED) };
  }
  mkdirSync(cache, { recursive: true });
  writeFileSync(saved, JSON.stringify(result));
  return result;
}

/** The part of a long filing that names the bill. */
export function around(description: string, bill: string, size = 240): string {
  const flat = description.replace(/\s+/g, ' ');
  if (flat.length <= size) return flat;
  const [, type, number] = bill.split('-');
  const at = [...flat.matchAll(BILL)].find((m) => m[1]!.toLowerCase().replace(/[^a-z]/g, '') === type && m[2] === number)?.index ?? 0;
  const from = Math.max(0, Math.min(at - 80, flat.length - size));
  return `${from ? '…' : ''}${flat.slice(from, from + size).replace(from ? /^\S*\s/ : /^/, '')}${from + size < flat.length ? '…' : ''}`;
}

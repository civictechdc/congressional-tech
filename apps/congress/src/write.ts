/** Writes the whole site to a folder. Reads nothing from the network. */
import { createHash } from 'node:crypto';
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Records } from './model.ts';
import { billPage } from './pages/bill.ts';
import { hearingPage } from './pages/hearing.ts';
import { homePage } from './pages/home.ts';
import type { Site } from './pages/layout.ts';
import { billIndex, billsPage, hearingIndex, hearingsPage, notFoundPage, searchPage, votesPage } from './pages/lists.ts';
import { viewOf } from './view.ts';

const here = dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
/** Latin and Latin Extended cover every name in the records. */
const FONTS: [pkg: string, css: string][] = [
  ['@fontsource-variable/source-serif-4', 'index.css'], ['@fontsource-variable/inter', 'index.css'], ['@fontsource/ibm-plex-mono', '500.css'],
];

function fontCss(out: string): string {
  mkdirSync(join(out, 'assets/fonts'), { recursive: true });
  return FONTS.map(([pkg, file]) => {
    const root = dirname(require.resolve(`${pkg}/package.json`));
    const faces = readFileSync(join(root, file), 'utf8').match(/@font-face\s*{[^}]+}/g) ?? [];
    return faces.filter((face) => /latin(?:-ext)?-/.test(face)).map((face) => {
      const name = /url\(\.\/files\/([^)]+\.woff2)\)/.exec(face)?.[1];
      if (!name) throw new Error(`No woff2 file in ${pkg}`);
      cpSync(join(root, 'files', name), join(out, 'assets/fonts', name));
      return face.replace(/src:[^;]+;/, `src:url(fonts/${name}) format('woff2');`);
    }).join('\n');
  }).join('\n');
}

export interface WriteOptions { out: string; base?: string; origin?: string; }

export function writeSite(records: Records, { out, base = '/', origin = 'https://congress.spicygov.ai' }: WriteOptions): { pages: number; bytes: number } {
  rmSync(out, { recursive: true, force: true });
  mkdirSync(join(out, 'assets'), { recursive: true });
  cpSync(join(here, '../public'), out, { recursive: true });
  let [pages, bytes] = [0, 0];
  const put = (path: string, text: string): void => {
    const file = join(out, path);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, text);
    bytes += Buffer.byteLength(text);
    if (path.endsWith('.html')) pages += 1;
  };
  const asset = (name: string, ext: string, text: string): string => {
    const path = `assets/${name}-${createHash('sha256').update(text).digest('hex').slice(0, 10)}.${ext}`;
    put(path, text);
    return path;
  };
  const site: Site = {
    base, origin, asOf: records.asOf, releases: records.releases,
    assets: {
      css: asset('site', 'css', `${fontCss(out)}\n${readFileSync(join(here, 'site.css'), 'utf8')}`),
      js: asset('client', 'js', readFileSync(join(here, 'client.js'), 'utf8')),
    },
  };
  const view = viewOf(records);
  const [bills, hearings] = [billIndex(view), hearingIndex(view)];
  put('index.html', homePage(site, view));
  put('bills/index.html', billsPage(site, bills));
  put('hearings/index.html', hearingsPage(site, hearings));
  put('votes/index.html', votesPage(site, view));
  put('search/index.html', searchPage(site));
  put('404.html', notFoundPage(site));
  put('data/bills.json', JSON.stringify(bills));
  put('data/hearings.json', JSON.stringify(hearings));
  for (const bill of records.bills) put(`bills/${bill.congress}/${bill.type}${bill.number}/index.html`, billPage(site, view, bill));
  for (const hearing of records.hearings) put(`hearings/${hearing.id}/index.html`, hearingPage(site, view, hearing));
  const paths = ['', 'bills/', 'hearings/', 'votes/', ...bills.map((b) => b[0]), ...hearings.map((h) => h[0])];
  put('sitemap.txt', paths.map((p) => `${origin}${base}${p}`).join('\n') + '\n');
  put('robots.txt', `User-agent: *\nAllow: /\nSitemap: ${origin}${base}sitemap.txt\n`);
  return { pages, bytes };
}

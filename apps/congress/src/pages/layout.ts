import { html, raw, safeUrl, type Html } from '../html.ts';
import type { Standing } from '../facts.ts';
import { longDate } from '../facts.ts';
import type { Vote } from '../model.ts';
import { tieBroken, votesNeeded } from '../facts.ts';

export interface Site {
  /** The path the site is served under, with a slash at each end. */
  base: string;
  /** The site's public address, for links other sites and search engines keep. */
  origin: string;
  asOf: string;
  releases: { catalog: string; id: string }[];
  assets: { css: string; js: string };
}

export type NavName = 'Home' | 'Bills' | 'Hearings' | 'Votes';

export interface PageInfo { title: string; description: string; path: string; nav?: NavName; body: Html; scripts?: Html; }

const MARK = raw('<svg width="17" height="17" viewBox="6 5 20 22" aria-hidden="true"><path d="M16 7v18M8.2 11.5l15.6 9M8.2 20.5l15.6-9" stroke="#F3C75F" stroke-width="2.6" stroke-linecap="round"/></svg>');
const NAV: [NavName, string][] = [['Home', ''], ['Bills', 'bills/'], ['Hearings', 'hearings/'], ['Votes', 'votes/']];

export function page(site: Site, info: PageInfo): string {
  const url = `${site.origin}${site.base}${info.path}`;
  return `<!doctype html>\n${html`<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${info.title}</title>
<meta name="description" content="${info.description}">
<link rel="canonical" href="${url}">
<meta property="og:title" content="${info.title}">
<meta property="og:description" content="${info.description}">
<meta property="og:url" content="${url}">
<meta property="og:type" content="website">
<link rel="icon" href="${site.base}icon.svg" type="image/svg+xml">
<link rel="stylesheet" href="${site.base}${site.assets.css}">
</head>
<body>
<a class="skip" href="#main">Skip to the page</a>
<header class="mast"><div class="k"><a class="logo" href="${site.base}" aria-label="SpicyGov Congress, home"><span class="wordmark">SpicyGov</span>${MARK}<span class="section">Congress</span></a><nav aria-label="Main">${NAV.map(([name, path]) => html`<a href="${site.base}${path}"${name === info.nav ? raw(' aria-current="page"') : ''}>${name}</a>`)}</nav></div></header>
<main id="main">${info.body}</main>
<footer class="foot"><div class="k"><p>Records as of ${longDate(site.asOf)}. Bills, votes and lobbying come from SpicyGov’s tables, and hearings from the Congressional Tech archive. Not run by Congress or the U.S. government.</p><p>${site.releases.map((r) => html`${r.catalog} release <span class="num">${r.id.slice(0, 12)}</span> `)}</p></div></footer>
${info.scripts ?? ''}
<script type="module" src="${site.base}${site.assets.js}"></script>
</body>
</html>`.text}\n`;
}

/** A link to an outside record, or nothing when the record holds no usable address. */
export function out(url: string | undefined, label: string, className = 'lk'): Html | undefined {
  const safe = safeUrl(url);
  return safe ? html`<a class="${className}" href="${safe}">${label}</a>` : undefined;
}

export const rows = (...pairs: ([string, Html | string] | false | undefined)[]): Html =>
  html`<dl class="rows">${pairs.map((p) => p && html`<div><dt>${p[0]}</dt><dd>${p[1]}</dd></div>`)}</dl>`;

export function bar(vote: Pick<Vote, 'chamber' | 'required' | 'result' | 'yes' | 'no'>): Html {
  const cast = vote.yes + vote.no;
  if (!cast) return html``;
  const tied = tieBroken(vote);
  const need = tied ? undefined : votesNeeded(vote);
  const share = (n: number): string => ((n / cast) * 100).toFixed(2);
  return html`<div class="bar" role="img" aria-label="${vote.yes} yes, ${vote.no} no.${need ? ` ${need} needed.` : ''}"><i style="width:${share(vote.yes)}%"></i>${need && html`<u style="left:${Math.min(Number(share(need)), 99)}%"></u>`}</div>${tied ? html`<small>The vice president broke the tie</small>` : need && html`<small>${need} yes votes needed</small>`}`;
}

const STEP_CLASS = { done: 'y', waiting: 'n', stopped: 'n', ahead: '' } as const;
export function steps(standing: Standing, voteById: ReadonlyMap<string, Vote>): Html {
  return html`<ol class="steps${standing.steps.length > 3 ? ' four' : ''}">${standing.steps.map((s) => {
    const vote = s.voteId ? voteById.get(s.voteId) : undefined;
    return html`<li class="${STEP_CLASS[s.state]}"><small>${s.name}</small><b>${s.text}</b>${s.detail && html`<small>${s.detail}</small>`}${vote && bar(vote)}</li>`;
  })}</ol>`;
}
export const BAR_KEY = html`<p class="s">In each bar, green is yes, gray is no, and the gold line marks the votes needed.</p>`;

export const crumb = (site: Site, section: string, path: string, here: string): Html =>
  html`<nav class="crumb" aria-label="Where you are"><a href="${site.base}">Home</a><span>/</span><a href="${site.base}${path}">${section}</a><span>/</span><span>${here}</span></nav>`;

/** The first few items, with the rest one click away and still in the page for search and print. */
export function folded<T>(items: readonly T[], shown: number, label: string, wrap: (items: readonly T[]) => Html): Html {
  if (items.length <= shown + 2) return wrap(items);
  return html`${wrap(items.slice(0, shown))}<details class="more"><summary>${label}</summary>${wrap(items.slice(shown))}</details>`;
}
export const plural = (n: number, one: string, many = `${one}s`): string => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`;

/** The pages that list every bill, meeting and vote. The first rows are in the page, and the script loads the rest. */
import { billLabel, billPath, hearingPath, shortDate, wasHeld, type Standing } from '../facts.ts';
import { html, type Html } from '../html.ts';
import type { View } from '../view.ts';
import { page, plural, type Site } from './layout.ts';
import { VOTE_HEAD, voteRows } from './home.ts';

/** One line of the search index: path, title, detail, date, group, extra words to match. */
export type IndexRow = [path: string, title: string, detail: string, date: string, group: string, words: string];

export const BILL_GROUPS: [Standing['group'], string][] = [
  ['law', 'Law'], ['president', 'With the president'], ['both', 'Passed both chambers'], ['one', 'Passed one chamber'],
  ['floor', 'Out of committee'], ['stopped', 'Failed or vetoed'], ['committee', 'In committee'],
];

export function billIndex(view: View): IndexRow[] {
  return view.records.bills
    .map((b): IndexRow => {
      const s = view.standings.get(b.id)!;
      return [billPath(b), b.title, `${s.label}. ${billLabel(b)}`, s.since, s.group, [`${b.type}${b.number}`, b.sponsor?.name, b.policyArea].filter(Boolean).join(' ')];
    })
    .sort((a, b) => b[3].localeCompare(a[3]) || a[0].localeCompare(b[0]));
}

export function hearingIndex(view: View): IndexRow[] {
  return view.records.hearings
    .map((h): IndexRow => [hearingPath(h), h.title, [wasHeld(h) ? '' : h.status, h.committees.join(' and '), h.witnesses.length ? plural(h.witnesses.length, 'witness', 'witnesses') : ''].filter(Boolean).join('. '), h.date, h.type, h.witnesses.map((w) => [w.name, w.organization].filter(Boolean).join(', ')).join(' | ')])
    .sort((a, b) => b[3].localeCompare(a[3]) || a[0].localeCompare(b[0]));
}

const FIRST = 50;
const recordRows = (site: Site, index: readonly IndexRow[]): Html =>
  html`${index.slice(0, FIRST).map(([path, title, detail, date]) => html`<li><span class="s">${date && shortDate(date)}</span><a href="${site.base}${path}">${title}</a><span class="s">${detail}</span></li>`)}`;

function listPage(site: Site, info: { kind: 'bills' | 'hearings'; nav: 'Bills' | 'Hearings'; title: string; lead: string; label: string; groupLabel: string; groups: [string, string][]; index: IndexRow[] }): string {
  const body = html`<div class="k band"><h1>${info.title}</h1><p class="lead">${info.lead}</p>
<form class="filters" data-list="${info.kind}"><div><label for="find">${info.label}</label><input id="find" type="search" autocomplete="off"></div><div><label for="group">${info.groupLabel}</label><select id="group"><option value="">All</option>${info.groups.map(([k, t]) => html`<option value="${k}">${t}</option>`)}</select></div></form>
<p class="s" data-count aria-live="polite">${info.index.length.toLocaleString('en-US')} on record. The newest ${Math.min(FIRST, info.index.length)} are shown.</p>
<ul class="reclist" data-rows>${recordRows(site, info.index)}</ul><button type="button" class="btn o after" data-next hidden>Show more</button></div>`;
  return page(site, { title: `${info.title} | SpicyGov Congress`, description: info.lead, path: `${info.kind}/`, nav: info.nav, body });
}

export const billsPage = (site: Site, index: IndexRow[]): string => listPage(site, {
  kind: 'bills', nav: 'Bills', title: 'Every bill in this Congress', lead: 'Newest step first. The date is when the bill reached where it stands now.',
  label: 'Title, number, sponsor or topic', groupLabel: 'Where it stands', groups: BILL_GROUPS, index,
});

export function hearingsPage(site: Site, index: IndexRow[]): string {
  const types = [...new Set(index.map((r) => r[4]).filter(Boolean))].sort();
  return listPage(site, {
    kind: 'hearings', nav: 'Hearings', title: 'Every committee meeting in this Congress', lead: 'Search by title, committee, witness or the group they spoke for. Meetings that were postponed or called off are included and marked.',
    label: 'Title, committee, witness or group', groupLabel: 'Kind of meeting', groups: types.map((t) => [t, t]), index,
  });
}

export function votesPage(site: Site, view: View): string {
  const votes = [...view.records.votes].sort((a, b) => b.date.localeCompare(a.date) || a.chamber.localeCompare(b.chamber) || b.number - a.number);
  const body = html`<div class="k band"><div class="top"><div><h1>Every recorded vote in this Congress</h1><p class="lead">Some bills pass without a recorded vote, so they aren’t in this list. Attendance calls and the election of the Speaker aren’t either.</p></div><div class="pills" role="group" aria-label="Show" data-filter="allvotes">${['All', 'House', 'Senate', 'Failed'].map((k, i) => html`<button type="button" aria-pressed="${i ? 'false' : 'true'}" data-show="${k}">${k}</button>`)}</div></div>
<table class="stk votes" id="allvotes" data-page="50">${VOTE_HEAD}<tbody>${voteRows(site, view, votes)}</tbody></table><button type="button" class="btn o after" data-more="allvotes" hidden>Show more votes</button></div>`;
  return page(site, { title: 'Every recorded vote | SpicyGov Congress', description: 'House and Senate votes in this Congress, with the count and a link to each official record.', path: 'votes/', nav: 'Votes', body });
}

export function searchPage(site: Site): string {
  const body = html`<div class="k band"><h1>Search</h1><form role="search" class="srch" action="${site.base}search/" data-search="all"><label class="hide" for="q">Search bills, hearings and witnesses</label><input id="q" name="q" type="search" autocomplete="off" placeholder="Bill, witness, committee or topic"><button type="submit" class="btn">Search</button></form><div data-hits></div><noscript><p class="lead">Search needs JavaScript. The bill and hearing lists work without it.</p></noscript></div>`;
  return page(site, { title: 'Search | SpicyGov Congress', description: 'Search bills, hearings and witnesses.', path: 'search/', body });
}

export function notFoundPage(site: Site): string {
  const body = html`<div class="k band"><h1>That page isn’t here</h1><p class="lead">The address may be mistyped, or the record may be from an earlier Congress. This site covers the current one.</p><p class="acts"><a class="btn" href="${site.base}search/">Search</a><a class="lk" href="${site.base}">Go to the home page</a></p></div>`;
  return page(site, { title: 'Page not found | SpicyGov Congress', description: 'Page not found.', path: '404.html', body });
}

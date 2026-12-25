import { billLabel, committeeTally, congressGovUrl, hearingPath, longDate, opening, ordinal, shortDate, outcome, STATES, voteQuestion, type Standing } from '../facts.ts';
import { html, safeUrl, type Html } from '../html.ts';
import type { Action, Bill, Member } from '../model.ts';
import type { View } from '../view.ts';
import { BAR_KEY, bar, crumb, folded, out, page, plural, rows, steps, type Site } from './layout.ts';

const PARTY: Record<string, string> = { R: 'Republican', D: 'Democrat', I: 'Independent' };
const PARTY_PLURAL: Record<string, string> = { R: 'Republicans', D: 'Democrats', I: 'Independents' };

const memberText = (m: Member): string => {
  const place = [m.party, m.state].filter(Boolean).join('-');
  return place ? `${m.name}, ${place}` : m.name;
};

function partyCount(members: readonly Member[]): string {
  const counts = new Map<string, number>();
  for (const m of members) counts.set(m.party, (counts.get(m.party) ?? 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1])
    .map(([party, n]) => `${n} ${(n === 1 ? PARTY : PARTY_PLURAL)[party] ?? 'with no party on record'}`).join(', ');
}

/** Congress.gov lists some steps twice, once from each chamber's own record. */
export function timeline(actions: readonly Action[]): Action[] {
  const plain = (t: string): string => t.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const seen = new Set<string>();
  return [...actions]
    .map((a) => ({ ...a, text: a.text.replace(/^(.{8,80}?): (?=\1)/, '') }))
    .sort((a, b) => b.date.localeCompare(a.date))
    .filter((a) => {
      const key = `${a.date}|${plain(a.text)}`;
      return !seen.has(key) && Boolean(seen.add(key));
    })
    .filter((a, _i, all) => !all.some((b) => b !== a && b.date === a.date && plain(b.text).length > plain(a.text).length && plain(b.text).includes(plain(a.text))));
}

function introducedText(bill: Bill): Html {
  const who = bill.sponsor
    ? html`${bill.sponsor.name}${PARTY[bill.sponsor.party] && `, ${PARTY[bill.sponsor.party]}`}${bill.sponsor.state && ` of ${STATES[bill.sponsor.state] ?? bill.sponsor.state}`}`
    : html`The sponsor isn’t on record`;
  const n = bill.cosponsors.length;
  return html`${who}${bill.introduced && `, on ${longDate(bill.introduced)}`}. ${n ? `${plural(n, 'other member has', 'other members have')} signed on: ${partyCount(bill.cosponsors)}.` : 'No other member has signed on.'}`;
}

/** What the tables don't hold for this bill. "Not on record" never means it doesn't exist. */
export function missing(bill: Bill, standing: Standing, hearings: number): string[] {
  const list: string[] = [];
  if (!bill.summary) list.push('An official plain summary.');
  if (!bill.costEstimates.length && !['committee', 'stopped'].includes(standing.group)) list.push('A cost estimate from the budget office.');
  if (!hearings) list.push('A hearing linked to this bill.');
  if (!bill.lobbying.groups) list.push('A lobbying filing that names this bill.');
  if (standing.group === 'floor') list.push('A date for a vote.');
  return list;
}

/** Printings that repeat a text already agreed to. */
const SAME_TEXT = /enrolled|public law|private law|received|referred|calendar/i;

export function billPage(site: Site, view: View, bill: Bill): string {
  const label = billLabel(bill);
  const standing = view.standings.get(bill.id)!;
  const votes = [...(view.votesOf.get(bill.id) ?? [])].sort((a, b) => b.date.localeCompare(a.date) || b.number - a.number);
  const hearings = [...(view.hearingsOf.get(bill.id) ?? [])].sort((a, b) => b.date.localeCompare(a.date));
  const actions = timeline(bill.actions);
  const tally = committeeTally(bill.actions);
  const source = congressGovUrl(bill);
  const stepRow = steps(standing, view.votes);
  const absent = missing(bill, standing, hearings.length);

  const does = bill.summary
    ? html`${opening(bill.summary.text, 700)} <span class="s">From Congress’s research service, for the version “${bill.summary.version || 'on record'}”${bill.summary.date && ` of ${longDate(bill.summary.date)}`}.${bill.replaced ? ' The other chamber has since replaced this text, so the summary may describe a different bill.' : bill.versions.some((v) => bill.summary!.date && v.date > bill.summary!.date && !SAME_TEXT.test(v.name)) ? ' A later version of the text exists.' : ''}</span>`
    : html`No official summary is on record yet. ${out(`${source}/text`, 'Read the text', '')}`;

  const lawNumber = /^Public Law (\d+)-(\d+)$/.exec(standing.law ?? '');
  const lawText = lawNumber ? `https://www.congress.gov/${lawNumber[1]}/plaws/publ${lawNumber[2]}/PLAW-${lawNumber[1]}publ${lawNumber[2]}.pdf` : undefined;

  const body = html`<div class="k ph">${crumb(site, 'Bills', 'bills/', label)}
<p class="num">${label}, ${ordinal(bill.congress)} Congress</p><h1>${bill.title}</h1>
${rows(['What it does', does], ['Where it stands', standing.sentence], bill.officialTitle ? ['Official title', bill.officialTitle] : false, ['Who introduced it', introducedText(bill)], bill.policyArea ? ['Topic', bill.policyArea] : false)}
${stepRow}${stepRow.text.includes('class="bar"') && BAR_KEY}</div>
<div class="rule"><div class="k pg"><div>
<section><h2>Who Congress heard from</h2>${hearings.length
    ? html`<p class="lead">${plural(hearings.length, 'committee meeting', 'committee meetings')} had this bill on the agenda. A bill can be on the agenda without anyone speaking about it.</p>
${folded(hearings, 5, `Show all ${hearings.length} meetings`, (items) => html`<ul class="hr">${items.map((h) => html`<li><span class="s">${shortDate(h.date)}</span><div><b><a href="${site.base}${hearingPath(h)}">${h.title}</a></b><span class="s">${[h.committees.join(' and '), h.witnesses.length ? plural(h.witnesses.length, 'witness', 'witnesses') : 'No witnesses on record'].filter(Boolean).join('. ')}.</span></div></li>`)}</ul>`)}`
    : html`<p class="lead">No hearing in the archive lists this bill. A committee may still have discussed it under another title.</p>`}</section>
<section><h2>Who lobbied on it</h2>${bill.lobbying.groups
    ? html`<p class="lead">${plural(bill.lobbying.groups, 'group')} reported lobbying on this bill.${bill.lobbying.groups > 1 ? ' A few file under more than one name and count twice.' : ''} A filing shows that a group lobbied. It rarely says which side the group took. Bill numbers are read from the filing’s own words, so open a filing before you cite it.${bill.lobbying.groups > bill.lobbying.list.length ? ` The ${bill.lobbying.list.length} groups with the most filings are listed.` : ''}</p>
${folded(bill.lobbying.list, 6, `Show ${bill.lobbying.list.length - 6} more groups`, (items) => html`<table class="stk"><thead><tr><th>Group</th><th>Filings</th><th>What its latest filing says</th></tr></thead><tbody>${items.map((l) => html`<tr><td><span class="t">${l.client}</span></td><td class="nw">${plural(l.filings, 'filing')}</td><td>“${opening(l.text, 260)}” ${out(l.url, 'Read the filing', 's')}</td></tr>`)}</tbody></table>`)}`
    : html`<p class="lead">No lobbying filing in the tables names this bill.</p>`}</section>
${votes.length > 0 && html`<section><h2>Recorded votes</h2><p class="lead">Some steps pass without a recorded vote, so they aren’t in this list.</p><ol class="tl">${votes.map((v) => html`<li id="vote-${v.id}"><span class="s">${shortDate(v.date)}</span><div><h3>${voteQuestion(v)}</h3>${bar(v)}<p class="soft">${v.chamber}. ${outcome(v)}. <span class="s">Official wording: “${v.question}. ${v.result}”</span></p>${out(v.url, 'Official vote record')}</div><span class="v">${v.yes} to ${v.no}</span></li>`)}</ol></section>`}
<section><h2>How it got here</h2>${tally && html`<p class="lead">The committee approved it ${tally.yes} to ${tally.no} on ${longDate(tally.date)}.</p>`}
${actions.length ? folded(actions, 6, `Show all ${actions.length} steps`, (items) => html`<ol class="tl">${items.map((a) => html`<li><span class="s">${shortDate(a.date)}</span><p class="soft">${a.text}</p></li>`)}</ol>`) : html`<p class="lead">No official steps are on record.</p>`}</section>
</div><aside class="side">
${absent.length > 0 && html`<div class="box d"><h2>Not in our records</h2><ul>${absent.map((t) => html`<li>${t}</li>`)}</ul><p class="s">It may exist elsewhere. Check the official record.</p></div>`}
${bill.cosponsors.length > 0 && html`<div class="box"><h2>Who signed on</h2>${folded(bill.cosponsors, 12, `Show all ${bill.cosponsors.length}`, (items) => html`<ul class="names">${items.map((m) => html`<li>${memberText(m)}</li>`)}</ul>`)}</div>`}
${bill.costEstimates.length > 0 && html`<div class="box"><h2>Cost estimates</h2>${folded(bill.costEstimates, 4, `Show all ${bill.costEstimates.length}`, (items) => html`<ul>${items.map((c) => html`<li>${safeUrl(c.url) ? out(c.url, c.title, '') : c.title}${c.date && `, ${shortDate(c.date)}`}</li>`)}</ul>`)}</div>`}
<div class="box"><h2>Go to the source</h2><p>${lawText && html`${out(lawText, `Text of ${standing.law}`)}<br>`}${out(source, 'Bill record, Congress.gov')}<br>${out(`${source}/text`, 'Every version of the text')}</p>
${bill.versions.length > 0 && html`<ul>${bill.versions.map((v) => html`<li>${safeUrl(v.url) ? out(v.url, v.name, '') : v.name}${v.date && `, ${shortDate(v.date)}`}</li>`)}</ul>`}</div>
</aside></div></div>`;

  return page(site, { title: `${bill.title} (${label})`, description: `${label}: ${standing.sentence}`, path: `bills/${bill.congress}/${bill.type}${bill.number}/`, nav: 'Bills', body });
}

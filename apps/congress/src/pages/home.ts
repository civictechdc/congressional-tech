import { billLabel, billPath, congressGovUrl, congressYears, didPass, findings, hearingPath, isPassage, longDate, opening, ordinal, shortDate, STATES, tieBroken, voteQuestion, wasHeld } from '../facts.ts';
import { html, jsonScript, raw, type Html } from '../html.ts';
import type { Bill, Hearing, Vote } from '../model.ts';
import { nameOf, roleOf, type View } from '../view.ts';
import { BAR_KEY, out, page, plural, rows, steps, type Site } from './layout.ts';

const daysBefore = (day: string, n: number): string => new Date(Date.parse(`${day}T00:00:00Z`) - n * 86_400_000).toISOString().slice(0, 10);

/** The week of votes the home page shows: the seven days up to the last recorded vote. */
export function latestWeek(votes: readonly Vote[]): { from: string; to: string; votes: Vote[] } | undefined {
  const to = votes.reduce((max, v) => (v.date > max ? v.date : max), '');
  if (!to) return undefined;
  const from = daysBefore(to, 6);
  return { from, to, votes: votes.filter((v) => v.date >= from && v.date <= to).sort((a, b) => b.date.localeCompare(a.date) || a.chamber.localeCompare(b.chamber) || b.number - a.number) };
}

/** Bills that took a step past committee in the last three weeks, the most lobbied and most voted on first. */
export function movingBills(view: View, count = 7): Bill[] {
  const since = daysBefore(view.records.asOf, 21);
  const weight = (b: Bill): number =>
    b.lobbying.list.reduce((n, l) => n + l.filings, 0) + 10 * (view.votesOf.get(b.id)?.length ?? 0) + 5 * (view.hearingsOf.get(b.id)?.length ?? 0);
  return view.records.bills
    .filter((b) => ['hr', 's', 'hjres', 'sjres'].includes(b.type))
    .filter((b) => {
      const s = view.standings.get(b.id)!;
      return s.since >= since && !['committee', 'floor'].includes(s.group);
    })
    .sort((a, b) => weight(b) - weight(a) || a.id.localeCompare(b.id))
    .slice(0, count);
}

/** The newest hearing that has a bill, witnesses and something they handed in. */
export function featuredHearing(view: View): Hearing | undefined {
  const complete = view.records.hearings.filter((h) => wasHeld(h) && h.date <= view.records.asOf && h.witnesses.filter((w) => w.position !== 'Member of Congress' && w.organization !== 'Member of Congress').length > 1
    && h.witnesses.some((w) => w.documents.length) && h.recordings.length && h.billIds.some((id) => view.bills.has(id)));
  return complete.sort((a, b) => b.date.localeCompare(a.date) || b.witnesses.length - a.witnesses.length)[0];
}

const top = (title: string, lead?: string, right?: Html): Html =>
  html`<div class="top"><div><h2>${title}</h2>${lead && html`<p class="lead">${lead}</p>`}</div>${right}</div>`;

export const voteTitle = (view: View, v: Vote): string => {
  const bill = nameOf(view, v.billId);
  const asked = voteQuestion(v);
  return bill ? `${asked}: ${bill}` : v.subject && v.subject !== v.question ? `${asked}: ${v.subject}` : asked;
};

export function voteRows(site: Site, view: View, votes: readonly Vote[]): Html {
  return html`${votes.map((v) => {
    const bill = v.billId ? view.bills.get(v.billId) : undefined;
    const passed = didPass(v);
    return html`<tr data-kind="${v.chamber}${passed ? '' : ' Failed'}"><td class="nw">${shortDate(v.date)}</td><td>${v.chamber}</td><td>${bill ? html`<a class="t" href="${site.base}${billPath(bill)}">${nameOf(view, v.billId)}</a>` : html`<span class="t">${v.subject && v.subject !== v.question ? v.subject : voteQuestion(v)}</span>`}${(bill || (v.subject && v.subject !== v.question)) && html`<span class="s ask">${voteQuestion(v)}</span>`}</td><td class="nw">${v.yes} to ${v.no}</td><td><i class="sq${passed ? ' y' : ''}"></i>${passed ? 'Passed' : 'Failed'}${tieBroken(v) && ', on a tie the vice president broke'} ${out(v.url, 'Vote record', 's')}</td></tr>`;
  })}`;
}

export const VOTE_HEAD = html`<thead><tr><th>Date</th><th>Chamber</th><th>What they voted on</th><th>Yes to no</th><th>Result</th></tr></thead>`;

function picker(site: Site, view: View, bills: readonly Bill[]): Html {
  return html`<div class="pick" data-picker><div class="pl" role="group" aria-label="Bills">${bills.map((b, i) => html`<button type="button" aria-pressed="${i === 0 ? 'true' : 'false'}" data-pick="${b.id}"><b>${b.title}</b><span>${view.standings.get(b.id)!.label}</span></button>`)}</div><div class="pb" aria-live="polite">${bills.map((b, i) => {
    const s = view.standings.get(b.id)!;
    const row = steps({ ...s, steps: s.steps.slice(1) }, view.votes);
    return html`<div data-panel="${b.id}"${i ? raw(' hidden') : ''}><div class="pbh"><h3>${b.title}</h3><span class="num">${billLabel(b)}</span></div>${rows(b.summary ? ['What it does', html`${opening(b.summary.text, 300)} <span class="s">Official summary.</span>`] : false, ['Where it stands', s.sentence])}${row}${row.text.includes('class="bar"') && BAR_KEY}<p class="acts"><a class="btn" href="${site.base}${billPath(b)}">Open the full bill page</a>${out(congressGovUrl(b), 'Official bill record')}</p></div>`;
  })}</div></div>`;
}

export function homePage(site: Site, view: View): string {
  const { records } = view;
  const groups = [...view.standings];
  const lawful = groups.filter(([id]) => ['hr', 's', 'hjres', 'sjres'].includes(view.bills.get(id)!.type)).map(([, s]) => s);
  const passed = (c: string): number => lawful.filter((s) => s.steps.some((x) => x.name === c && x.state === 'done')).length;
  const laws = lawful.filter((s) => s.group === 'law').length;
  const held = records.hearings.filter((h) => wasHeld(h) && h.date <= records.asOf);
  const week = latestWeek(records.votes);
  const span = week ? `${longDate(week.from)} to ${longDate(week.to)}` : '';
  const bills = movingBills(view);
  const featured = featuredHearing(view);
  const recent = held.filter((h) => h.witnesses.length > 0).sort((a, b) => b.date.localeCompare(a.date) || a.id.localeCompare(b.id)).slice(0, 6);
  const stood = week ? findings(week.votes, (id) => nameOf(view, id)) : [];
  const count = (n: number): string => n.toLocaleString('en-US');
  const figure = (label: string, n: number): Html => html`<div><dt>${label}</dt><dd>${count(n)}</dd></div>`;
  const senatorVotes = records.senators.voteIds.map((id) => view.votes.get(id)).filter((v) => v !== undefined);

  const body = html`<section class="k hero"><h1>What Congress did, and who it heard from</h1><p class="lead">Follow a bill to the hearings behind it, or a hearing to the bill that came next. Every record links to its source.</p>
<form role="search" class="srch" action="${site.base}search/" data-search><label class="hide" for="q">Search bills, hearings and witnesses</label><input id="q" name="q" type="search" autocomplete="off" placeholder="Bill, witness, committee or topic"><button type="submit" class="btn">Search</button></form>
<div data-hits></div>
<div class="doors"><div><h2>Start with a bill</h2><p class="soft">See what it does, where it stands and who spoke about it.</p><dl>${figure('passed the House', passed('House'))}${figure('passed the Senate', passed('Senate'))}${figure('became law', laws)}</dl><a class="lk" href="${site.base}bills/">All ${count(records.bills.length)} bills</a></div>
<div><h2>Start with a hearing</h2><p class="soft">See who the witnesses were, who they spoke for and what they handed in.</p><dl>${figure('committee meetings', held.length)}${figure('had witnesses', held.filter((h) => h.witnesses.length).length)}${figure('witness appearances', held.reduce((n, h) => n + h.witnesses.length, 0))}</dl><a class="lk" href="${site.base}hearings/">All hearings and meetings</a></div></div>
<p class="s after">Totals for the ${ordinal(records.congress)} Congress, from ${longDate(congressYears(records.congress).start)} to ${longDate(records.asOf)}. Passage counts are bills and joint resolutions.</p></section>
${bills.length > 0 && html`<section class="sunk" id="bills"><div class="k band">${top('Bills that moved in the last three weeks', 'Pick one to see how far it got. The most lobbied and most voted on come first.', html`<span class="s">As of ${longDate(records.asOf)}</span>`)}${picker(site, view, bills)}</div></section>`}
<section class="k band" id="hearings">${top('Who Congress heard from', 'A hearing is where a committee questions people in public.')}
${featured && html`<p class="s sub">The newest hearing with a bill, witness papers and a recording all on file:</p><div class="feat"><div><p class="s">${featured.committees[0]}, ${longDate(featured.date)}</p><h3>${featured.title}</h3><p class="soft">${plural(featured.witnesses.length, 'witness', 'witnesses')} on the list, and ${plural(featured.billIds.length, 'bill')} on the agenda.</p><a class="btn" href="${site.base}${hearingPath(featured)}">Open this hearing</a></div><div><ul>${featured.witnesses.slice(0, 6).map((w) => html`<li><b>${w.name}</b><span>${roleOf(w)}</span></li>`)}</ul></div></div>`}
<h3 class="sub">Latest hearings</h3><ul class="hr">${recent.map((h) => html`<li><span class="s">${shortDate(h.date)}</span><div><b><a href="${site.base}${hearingPath(h)}">${h.title}</a></b><span class="s">${h.committees.join(' and ')}. ${plural(h.witnesses.length, 'witness', 'witnesses')}.</span></div><div class="nw">${out(h.recordings[0]?.url, 'Watch')}</div></li>`)}</ul></section>
${stood.length > 0 && html`<section class="sunk"><div class="k band"><h2>What stood out in the last week of votes</h2><p class="lead">${span}. Picked by fixed rules: vetoes overridden, measures that failed with a majority, nominees rejected and the closest vote.</p><ol class="fl">${stood.map((f) => html`<li><h3>${f.title}</h3><div><p class="soft">${f.text}</p>${f.voteIds.slice(0, 3).map((id) => { const v = view.votes.get(id)!; return out(v.url, `${v.chamber} vote ${v.number}`); })}</div><p class="fn">${f.figure}</p></li>`)}</ol></div></section>`}
${week && html`<section class="k band" id="votes">${top('Every recorded vote in that week', 'Some bills pass without a recorded vote, so they aren’t in this list.', html`<div class="pills" role="group" aria-label="Show" data-filter="week">${['All', 'House', 'Senate', 'Failed'].map((k, i) => html`<button type="button" aria-pressed="${i ? 'false' : 'true'}" data-show="${k}">${k}</button>`)}</div>`)}
<table class="stk votes" id="week">${VOTE_HEAD}<tbody>${voteRows(site, view, week.votes)}</tbody></table><p class="acts"><button type="button" class="btn o" data-more="week" hidden>Show all votes</button><a class="lk" href="${site.base}votes/">All ${count(records.votes.length)} votes this Congress</a></p></section>`}
${senatorVotes.length > 0 && html`<section class="sunk"><div class="k band sen"><div><h2>How your senators voted</h2><p class="lead">The latest Senate votes on passing a bill.</p><label for="st">Your state</label><select id="st" data-state>${Object.entries(STATES).map(([k, v]) => html`<option value="${k}">${v}</option>`)}</select><p class="s">A vote shows what a senator did, not why.</p></div><div data-senators><p class="s">Choose a state to see its two senators.</p></div></div></section>`}`;

  const scripts = html`${jsonScript('senators', { votes: senatorVotes.map((v) => ({ title: voteTitle(view, v), url: v.url })), states: records.senators.states })}`;
  return page(site, { title: 'What Congress did, and who it heard from | SpicyGov Congress', description: 'Follow a bill to the hearings behind it, or a hearing to the bill that came next. Every record links to its source.', path: '', nav: 'Home', body, scripts });
}

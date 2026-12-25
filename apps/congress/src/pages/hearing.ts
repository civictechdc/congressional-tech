import { billLabel, billPath, hearingPath, longDate, ordinal, shortDate, wasHeld } from '../facts.ts';
import { html, safeUrl, type Html } from '../html.ts';
import type { Hearing } from '../model.ts';
import { roleOf, type View } from '../view.ts';
import { crumb, folded, out, page, plural, rows, type Site } from './layout.ts';

const isHearing = (h: Hearing): boolean => /hearing/i.test(h.type);

/** Where the hearing's record stands today, in the archive's own states. */
export function gaps(h: Hearing): string[] {
  const say: [string, string][] = [
    ['transcript', 'A transcript. They often come out months later.'],
    ['documents', 'Documents from the committee.'],
    ...(isHearing(h) ? [['witnesses', 'A list of witnesses.'] as [string, string]] : []),
    ['recording', 'A recording.'],
  ];
  return say.filter(([part]) => !['present', 'partial'].includes(h.coverage[part] ?? 'unknown')).map(([, text]) => text);
}

function billRow(site: Site, view: View, h: Hearing): Html {
  const linked = h.billIds.map((id) => view.bills.get(id)).filter((b) => b !== undefined);
  return folded(linked, 6, `Show all ${linked.length} bills`, (items) => html`<ul class="plain">${items.map((b) => html`<li><a href="${site.base}${billPath(b)}">${b.title}, ${billLabel(b)}</a>. ${view.standings.get(b.id)!.sentence}</li>`)}</ul>`);
}

export function hearingPage(site: Site, view: View, h: Hearing): string {
  const official = h.chamber ? `https://www.congress.gov/event/${ordinal(view.records.congress)}-congress/${h.chamber.toLowerCase()}-event/${h.id}` : undefined;
  const committee = h.committees.join(' and ') || 'Committee not on record';
  const known = h.billIds.filter((id) => view.bills.has(id));
  const watch = h.recordings.map((r) => ({ ...r, url: safeUrl(r.url) })).filter((r) => r.url);
  const bare = h.witnesses.every((w) => !roleOf(w) && !w.documents.length);
  const tallies = h.documents.filter((d) => d.kind === 'Committee vote');
  const absent = gaps(h);
  const place = [h.start && `${h.start} Eastern`, h.place].filter(Boolean).join(', ');
  const next = known.flatMap((id) => {
    const bill = view.bills.get(id)!;
    const standing = view.standings.get(id)!;
    return standing.since > h.date ? [{ bill, standing }] : [];
  }).sort((a, b) => a.standing.since.localeCompare(b.standing.since));

  const body = html`<div class="k ph w">${crumb(site, 'Hearings', 'hearings/', shortDate(h.date))}
<p class="num">${committee}</p><h1>${h.title}</h1>
${rows(
    !isHearing(h) && ['What it was', /markup/i.test(h.type) ? 'A markup, where a committee debates, changes and votes on bills.' : 'A business meeting, where a committee votes and handles its own work.'],
    (isHearing(h) || h.witnesses.length > 0) && ['Witnesses', h.witnesses.length ? `${plural(h.witnesses.length, 'person', 'people')} on the committee’s list.` : 'No witnesses are on record.'],
    known.length > 0 && [known.length === 1 ? 'The bill' : 'The bills', billRow(site, view, h)],
    ['When and where', `${longDate(h.date)}${place ? `, ${place}` : ''}`],
    !wasHeld(h) && ['Status', `Listed as ${h.status.toLowerCase()}.`],
  )}
<p class="acts">${watch[0] ? out(watch[0].url, 'Watch the recording', 'btn') : ''}${out(official, 'Official record')}</p></div>
<div class="rule"><div class="k pg"><div>
${tallies.length > 0 && html`<section><h2>How the committee voted</h2><p class="lead">In the committee’s own words. Each links to the official vote sheet.</p>${folded(tallies, 6, `Show all ${tallies.length} votes`, (items) => html`<ul class="reclist two-col">${items.map((d) => html`<li>${out(d.url, d.title, 't')}</li>`)}</ul>`)}</section>`}
${(isHearing(h) || h.witnesses.length > 0) && html`<section><h2>Witnesses</h2>${h.witnesses.length
    ? html`${!bare && html`<p class="lead">Links open what each person handed in to the committee.</p>`}${bare ? html`<p class="s">The committee’s list gives no titles, and no documents from these people are saved yet.</p><ul class="names after">${h.witnesses.map((w) => html`<li><b>${w.name}</b></li>`)}</ul>` : html`<ol class="wit">${h.witnesses.map((w) => html`<li><div><h3>${w.name}</h3><p class="soft">${roleOf(w) || 'No title on record'}</p></div><div>${w.documents.length ? w.documents.map((d) => out(d.url, d.kind)) : html`<p class="s">No documents from this person are saved yet.</p>`}</div></li>`)}</ol>`}`
    : html`<p class="lead">The archive has no witness list for this hearing.</p>`}</section>`}
${next.length > 0 && html`<section><h2>What happened to the bills since</h2><ol class="tl">${next.slice(0, 12).map(({ bill, standing }) => html`<li><span class="s">${shortDate(standing.since)}</span><div><h3><a href="${site.base}${billPath(bill)}">${bill.title}</a></h3><p class="soft">${standing.sentence}</p></div><span class="v">${billLabel(bill)}</span></li>`)}</ol></section>`}
<section><h2>${h.documents.length ? (h.documents.length === 1 ? 'One document' : `All ${h.documents.length} documents`) : 'Documents'}</h2>${h.documents.length
    ? html`<p class="lead">These links go to the originals.</p>${folded(h.documents, 8, `Show all ${h.documents.length} documents`, (items) => html`<table class="stk"><thead><tr><th>Document</th><th>Kind</th></tr></thead><tbody>${items.map((d) => html`<tr><td>${out(d.url, d.title, 't')}</td><td>${d.kind}</td></tr>`)}</tbody></table>`)}`
    : html`<p class="lead">No documents are saved for this meeting yet. ${official && html`${out(official, 'The official page may list some', '')}.`}</p>`}</section>
</div><aside class="side">
${absent.length > 0 && html`<div class="box d"><h2>Not in our records</h2><ul>${absent.map((t) => html`<li>${t}</li>`)}</ul><p class="s">It may exist elsewhere. Check the official record.</p></div>`}
<div class="box"><h2>Words Congress uses</h2><p><b>Hearing.</b> A committee questions people in public.</p><p><b>Markup.</b> A committee debates, changes and votes on bills.</p><p><b>Disclosure form.</b> Witnesses list federal grants, contracts and foreign payments tied to their topic. Congress calls it “Truth in Testimony”.</p></div>
<div class="box"><h2>Go to the source</h2><p>${out(official, 'Meeting record, Congress.gov')}${watch.slice(0, 4).map((r, i) => html`<br>${out(r.url, `${r.name || 'Recording'}${watch.length > 1 ? ` ${i + 1}` : ''}`)}`)}</p></div>
</aside></div></div>`;

  return page(site, { title: `${h.title}, ${longDate(h.date)}`, description: `${committee}, ${longDate(h.date)}. ${plural(h.witnesses.length, 'witness', 'witnesses')}, ${plural(h.documents.length, 'document')}.`, path: hearingPath(h), nav: 'Hearings', body });
}

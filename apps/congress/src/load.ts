/** Reads the live tables into the one shape the pages use. */
import { Catalog, type Row } from './ddk.ts';
import { canBeLaw, congressYears, dayWithin, decode, isPassage, STATES } from './facts.ts';
import { lobbyingByBill } from './lobbying.ts';
import type { Action, Bill, Chamber, Hearing, HearingDocument, Member, Records, SenatorVotes, TextVersion, Vote, Witness } from './model.ts';

type Struct = Record<string, unknown>;
const text = (v: unknown): string => decode(String(v ?? '')).replace(/\s+/g, ' ').replace(/,(?:\s*,)+/g, ',').trim();
const some = (v: unknown): string | undefined => text(v) || undefined;
const list = (v: unknown): Struct[] => (Array.isArray(v) ? v as Struct[] : []);
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.map(text).filter(Boolean) : []);
const titleCase = (v: string): string => v.charAt(0).toUpperCase() + v.slice(1);

function push<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const known = map.get(key);
  if (known) known.push(value); else map.set(key, [value]);
}

/** "Rep. Davidson, Warren [R-OH-8]" holds a name, a party and a state. */
export function memberFrom(id: string, fullName: string, official: ReadonlyMap<string, string>, party = '', state = ''): Member {
  const m = /^(?:(?:Rep|Sen|Del|Resident Commissioner|Res\. ?Comm)\.?\s+)?([^,[]+)(?:,\s*([^[]+?))?\s*(?:\[([A-Z]+)-([A-Z]{2})[^\]]*\])?$/.exec(fullName);
  return { id, name: official.get(id) ?? (m ? [m[2], m[1]].filter(Boolean).join(' ').trim() : fullName), party: party || m?.[3] || '', state: state || m?.[4] || '' };
}

export interface Tables {
  members: Row[]; bills: Row[]; actions: Row[]; cosponsors: Row[]; versions: Row[]; summaries: Row[]; estimates: Row[];
}

/** The name people know. After amendments, the official title can lose it, as with H.R. 1. */
export function titlesOf(row: Row): { title: string; officialTitle?: string; replaced?: boolean } {
  const title = text(row.title).replace(/\.$/, '') || 'Untitled bill';
  if (!/^(?:an act|a bill|a joint resolution|to) /i.test(title)) return { title };
  const short = list(row.title_history)
    .filter((t) => /short title/i.test(text(t.title_type)) && !/portion/i.test(text(t.title_type)))
    .sort((a, b) => text(b.update_date).localeCompare(text(a.update_date)))[0];
  // The other chamber can put a different bill under the same number. The old short name is then wrong.
  const second = text(row.bill_type).toLowerCase().startsWith('h') ? 'Senate' : 'House';
  if (list(row.title_history).some((t) => text(t.title_type) === `Official Titles as Amended by ${second}` && text(t.update_date) > text(short?.update_date))) return { title, replaced: true };
  return text(short?.title) ? { title: text(short!.title), officialTitle: title } : { title };
}

export function billsFrom(t: Tables, congress: number, today: string): Bill[] {
  const day = (v: unknown): string | undefined => dayWithin(v, congress, today);
  const official = new Map(t.members.map((m) => [text(m.bioguide_id), text(m.name_official_full)] as const).filter(([, name]) => name));
  const bills = new Map<string, Bill>();
  for (const row of t.bills) {
    const introduced = day(row.introduced_date);
    // Numbers held for the Speaker and the minority leader are not bills yet.
    if (/^reserved for the /i.test(text(row.title)) || (!introduced && !text(row.latest_action_text))) continue;
    const id = text(row.bill_id);
    bills.set(id, {
      id, congress, type: text(row.bill_type).toLowerCase(), number: Number(row.bill_number), ...titlesOf(row), introduced: introduced ?? '',
      ...(row.sponsor_bioguide_id ? { sponsor: memberFrom(text(row.sponsor_bioguide_id), text(row.sponsor_full_name), official) } : {}),
      ...(some(row.policy_area) ? { policyArea: text(row.policy_area) } : {}),
      otherTitles: list(row.title_history).map((t) => text(t.title)).filter(Boolean), actions: [], cosponsors: [], versions: [], lobbying: { groups: 0, list: [] }, costEstimates: [],
    });
  }
  const order = new Map<Action, number>();
  for (const row of t.actions) {
    const bill = bills.get(text(row.bill_id));
    const date = day(row.action_date);
    if (!bill || !date || !text(row.action_text)) continue;
    const action = { date, text: text(row.action_text) };
    order.set(action, Number(row.action_index));
    bill.actions.push(action);
  }
  for (const row of t.cosponsors) {
    if (row.sponsorship_withdrawn_date) continue;
    bills.get(text(row.bill_id))?.cosponsors.push(memberFrom(text(row.bioguide_id), text(row.full_name), official, text(row.party), text(row.state)));
  }
  for (const row of t.versions) {
    const bill = bills.get(text(row.bill_id));
    if (!bill) continue;
    const pack = text(row.package_id);
    const date = day(row.version_date) ?? '';
    const version: TextVersion = { code: text(row.version_code), name: text(row.label), date, ...(pack ? { url: `https://www.congress.gov/${congress}/bills/${bill.type}${bill.number}/${pack}.pdf` } : {}) };
    if (!bill.versions.some((v) => v.name === version.name && v.date === version.date)) bill.versions.push(version);
  }
  for (const row of t.summaries) {
    const bill = bills.get(text(row.bill_id));
    const date = day(row.action_date) ?? '';
    if (!bill || !text(row.summary_html) || (bill.summary && bill.summary.date >= date)) continue;
    bill.summary = { text: withoutTitle(String(row.summary_html)), date, version: text(row.action_desc) };
  }
  for (const row of t.estimates) {
    bills.get(text(row.bill_id))?.costEstimates.push({ title: text(row.title), date: day(row.pub_date) ?? '', url: `https://www.cbo.gov/publication/${text(row.publication_id)}` });
  }
  for (const bill of bills.values()) {
    bill.actions.sort((a, b) => b.date.localeCompare(a.date) || order.get(a)! - order.get(b)!);
    bill.versions.sort((a, b) => b.date.localeCompare(a.date));
    bill.costEstimates.sort((a, b) => b.date.localeCompare(a.date));
  }
  return [...bills.values()];
}

/** Summaries open with the bill's title in bold, which the page already shows. */
export const withoutTitle = (summary: string): string =>
  (summary.replace(/^\s*<p>(?:\s|&nbsp;|<(strong|b|em)>[^<]*<\/\1>)+<\/p>\s*/i, '').replace(/^\s*(?:<p>)?(?:\s|<em>|<\/em>)*<(strong|b)>.*?<\/\1>(?:\s|<\/p>|<br\s*\/?>)*/is, '') || summary)
    // A title can be split in two, which leaves "of 2025" behind.
    .replace(/^(?:\s|<[^>]+>)*(?:of )?(?:19|20)\d\d\b(?=\s*(?:<|This|The|A))(?:\s|<[^>]+>)*/, '');

export function votesFrom(rows: Row[], congress: number, today: string): Vote[] {
  return rows.flatMap((row): Vote[] => {
    const date = dayWithin(row.vote_day, congress, today);
    if (!date || row.yea === null || row.yea === undefined || row.nay === null || row.nay === undefined) return [];
    const chamber: Chamber = text(row.chamber).toLowerCase() === 'senate' ? 'Senate' : 'House';
    const [asked, about] = [text(row.question), text(row.vote_title)];
    if (/^call (?:of|by)\b/i.test(asked)) return [];
    // The Senate files "accept the House's changes" as a plain motion, and names it in the title.
    const question = chamber === 'Senate' && /^on the motion$/i.test(asked) && /^motion to concur\b/i.test(about) ? about : asked;
    const document = list(row.documents)[0];
    // The House leaves the rule out. These two questions always need two-thirds there.
    const required = text(row.majority_requirement)
      || (chamber === 'House' ? /suspend the rules|objections of the president/i.test(question) ? '2/3' : isPassage({ question }) && !/constitution/i.test(text(row.vote_desc)) ? '1/2' : '' : '');
    return [{
      id: text(row.vote_id), chamber, number: Number(row.roll_number), date, question, required,
      subject: text(row.vote_desc) || text(document?.title) || text(row.vote_title), result: text(row.result), yes: Number(row.yea), no: Number(row.nay),
      ...(some(row.bill_id) ? { billId: text(row.bill_id) } : {}),
      ...(some(row.source_url) ? { url: text(row.source_url).replace(/(senate\.gov\/.*)\.xml$/, '$1.htm') } : {}),
    }];
  });
}

const MEETING_TYPE: Record<string, string> = { HHRG: 'Hearing', HMKP: 'Markup', HMTG: 'Business meeting', Meeting: 'Business meeting' };
const DOCUMENT_KIND: Record<string, string> = {
  'witness-statement': 'Written statement', testimony: 'Written statement', 'witness-biography': 'Biography', 'testimony-disclosure': 'Disclosure form',
};
const OTHER_KIND: Record<string, string> = {
  'meeting-support': 'Committee paper', 'witness-support': 'Attached by a witness', 'member-roster': 'Member list', 'published-hearing': 'Printed hearing record',
  'questions-for-record': 'Follow-up questions', 'questions-for-record-response': 'Follow-up answers', 'bill-comparison': 'Bill comparison', 'appropriation-routed': 'Spending bill',
  'crs-report': 'Research service report', 'meeting-notice': 'Notice',
};
const plainKind = (kinds: string[]): string => {
  const first = kinds[0] ?? 'document';
  return kinds.map((k) => DOCUMENT_KIND[k]).find(Boolean) ?? OTHER_KIND[first] ?? (first.startsWith('bill-') ? 'Bill text' : titleCase(first.replace(/-/g, ' ')));
};
const isFileName = (title: string): boolean => /^(?:https?:\/\/\S+|.+\.(?:pdf|docx?|xml|html?))$/i.test(title);
/** A few archive rows hold the text of a memo where a name should be. */
const isName = (name: string): boolean => name !== '' && name.length <= 60 && !/^(?:to|subject|from):|@/i.test(name);

const HOSTS = ['docs.house.gov', 'www.congress.gov', 'www.govinfo.gov'];
/** The publisher's own address for a file, the committee's before the library's. */
export function bestSource(sources: readonly { url: string; saved: boolean }[]): string | undefined {
  const rank = (s: { url: string; saved: boolean }): number => {
    const host = HOSTS.findIndex((h) => s.url.startsWith(`https://${h}/`));
    return host >= 0 ? host : s.saved ? HOSTS.length : HOSTS.length + 1;
  };
  return [...sources].sort((a, b) => rank(a) - rank(b))[0]?.url;
}

const clock = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' });
/** Midnight in a schedule means that no time was given. */
const MIDNIGHT = new Date('2026-01-01T05:00:00Z');
const timeOf = (v: unknown): string | undefined => (v instanceof Date && clock.format(v) !== clock.format(MIDNIGHT) ? clock.format(v).replace(/\s/g, ' ').replace('AM', 'a.m.').replace('PM', 'p.m.') : undefined);

/** A long title ends at a whole word. Ending at a period would stop inside "H.R." or an initial. */
const cut = (title: string, limit: number): string => (title.length <= limit ? title : `${title.slice(0, limit).replace(/[\s,;:]+\S*$/, '')}…`);

/** Some titles hold a whole agenda, and "Various Measures" says nothing. */
const meetingTitle = (title: string, bills: number): string =>
  /^various measures\.?$/i.test(title) && bills ? `Committee session on ${bills} ${bills === 1 ? 'bill' : 'bills'}` : cut(title.replace(/\.$/, ''), 240) || 'Untitled meeting';

export interface HearingTables {
  meetings: Row[]; coverage: Row[]; witnesses: Row[]; committees: Row[]; recordings: Row[];
  /** Every row of the document list, in file order: the other tables point to it by position. */
  documents: Row[];
  sources: Row[];
}

export function hearingsFrom(t: HearingTables, congress: number, today: string): Hearing[] {
  const committees = new Map(t.committees.map((c) => [text(c.system_code), c]));
  const committeeName = (code: string): string | undefined => {
    const c = committees.get(code);
    if (!c) return undefined;
    const chamber = titleCase(text(c.chamber));
    const parent = c.parent_system_code ? committees.get(text(c.parent_system_code)) : undefined;
    return parent ? `${chamber} ${text(parent.name)}, ${text(c.name)}` : `${chamber === 'Joint' ? '' : `${chamber} `}${text(c.name)}`;
  };
  const sources = new Map<number, { url: string; saved: boolean; label: string }[]>();
  for (const row of t.sources) if (!row.member_path) push(sources, Number(row.list_row), { url: text(row.url), saved: row.is_saved === true, label: text(row.link_text) });

  const names = new Map<string, string>();
  const witnesses = new Map<string, Row[]>();
  for (const row of t.witnesses) {
    if (row.superseded_by || row.event_id === null || text(row.witness_type) === 'record_material' || !isName(text(row.display_name || row.name))) continue;
    names.set(text(row.witness_key), text(row.display_name || row.name));
    push(witnesses, text(row.event_id), row);
  }
  const listed = new Map<string, string>();
  for (const m of t.meetings) for (const d of list(m.document_references)) if (d.url) listed.set(text(d.url), text(d.description) || text(d.name));

  const byMeeting = new Map<string, HearingDocument[]>();
  const byWitness = new Map<string, { kind: string; url: string }[]>();
  t.documents.forEach((row, position) => {
    if (row.hidden || Number(row.congress) !== congress) return;
    const known = sources.get(position) ?? [];
    const url = bestSource(known);
    if (!url) return;
    const kind = plainKind(strings(row.document_kind));
    const people = strings(row.witness_keys);
    const own = Object.values(DOCUMENT_KIND).includes(kind);
    // One page about the whole hearing is not something each witness handed in.
    if (own || people.length === 1) for (const key of people) push(byWitness, key, { kind, url });
    const person = people.map((k) => names.get(k)).find(Boolean);
    const stated = [text(row.title), ...known.map((s) => listed.get(s.url)), ...known.map((s) => s.label)].find((t) => t && !isFileName(t));
    const title = person && own ? `${kind}, ${person}` : stated ?? `${kind}${person ? `, ${person}` : ` (${text(row.filename)})`}`;
    for (const event of strings(row.meeting_keys)) push(byMeeting, event, { title, kind, url });
  });
  const coverage = new Map<string, Record<string, string>>();
  for (const row of t.coverage) {
    const id = text(row.event_id);
    coverage.set(id, { ...coverage.get(id), [text(row.aspect)]: text(row.state) });
  }
  const videos = new Map<string, string[]>();
  for (const row of t.recordings) for (const id of strings(row.event_ids)) push(videos, id, text(row.video_key));

  return t.meetings.flatMap((m): Hearing[] => {
    const id = text(m.event_id);
    const date = dayWithin(m.meeting_date, congress, `${congressYears(congress).end}`);
    if (!date) return [];
    const billIds = strings(m.subject_keys).filter((k) => /^\d+-(?:hr|s|[hs](?:j|con)?res)-\d+$/.test(k));
    const sitting = list(m.sittings)[0];
    const stated = list(m.videos).map((v) => ({ url: text(v.url), key: text(v.video_key), name: text(v.name) }));
    const recordings = new Map<string, { url: string; name: string }>();
    for (const key of videos.get(id) ?? []) {
      const url = key.startsWith('youtube:') ? `https://www.youtube.com/watch?v=${key.slice(8)}` : stated.find((v) => v.key === key)?.url;
      if (url) recordings.set(url, { url, name: key.startsWith('youtube:') ? 'Recording, YouTube' : 'Recording, committee site' });
    }
    for (const v of stated) if (v.url && v.key && !recordings.has(v.url)) recordings.set(v.url, { url: v.url, name: 'Recording' });
    const kind = text(m.congress_gov_meeting_type) || text(m.meeting_type);
    const called = text(m.publisher_status || m.status);
    const people = (witnesses.get(id) ?? []).sort((a, b) => Number(a.panel_order ?? 99) - Number(b.panel_order ?? 99) || Number(a.display_order ?? 99) - Number(b.display_order ?? 99));
    return [{
      id, title: meetingTitle(text(m.title), billIds.length), date, type: MEETING_TYPE[kind] ?? (titleCase(kind) || 'Meeting'),
      status: m.not_held === true && !/cancel|postpone/i.test(called) ? 'Not held' : called,
      ...(some(m.chamber) ? { chamber: titleCase(text(m.chamber)) } : {}),
      ...(timeOf(sitting?.start) ? { start: timeOf(sitting?.start)! } : {}), ...(some(sitting?.place) ? { place: text(sitting?.place).replace(/^(?=\d)/, 'Room ') } : {}),
      committees: [...new Set(list(m.committees).map((c) => committeeName(text(c.system_code))).filter((c) => c !== undefined))],
      billIds,
      witnesses: people.map((w): Witness => ({
        key: text(w.witness_key), name: text(w.display_name || w.name),
        ...(some(w.position) ? { position: text(w.position) } : {}),
        ...(some(w.organization) ? { organization: text(w.organization) } : text(w.witness_type) === 'member_appearance' ? { organization: 'Member of Congress' } : {}),
        documents: (byWitness.get(text(w.witness_key)) ?? []).filter((d, i, all) => all.findIndex((x) => x.kind === d.kind) === i),
      })),
      documents: byMeeting.get(id) ?? [], recordings: [...recordings.values()], coverage: coverage.get(id) ?? {},
    }];
  });
}

export function senatorsFrom(rows: Row[], members: Row[], voteIds: string[]): SenatorVotes {
  const official = new Map(members.map((m) => [text(m.bioguide_id), text(m.name_official_full)]));
  const states: SenatorVotes['states'] = {};
  for (const row of rows) {
    const [state, at] = [text(row.state), voteIds.indexOf(text(row.vote_id))];
    if (at < 0 || !STATES[state]) continue;
    const name = official.get(text(row.bioguide_id)) || text(row.member_name).replace(/\s*\([^)]*\)$/, '');
    const pair = states[state] ??= [];
    let person = pair.find((p) => p.name === name);
    if (!person) pair.push(person = { name, votes: voteIds.map(() => '') });
    person.votes[at] = titleCase(text(row.position_normalized));
  }
  return { voteIds, states };
}

export interface LoadOptions { congress: number; today: string; cache: string; log?: (line: string) => void; }

export async function loadRecords({ congress, today, cache, log = () => {} }: LoadOptions): Promise<Records> {
  const [gov, archive] = await Promise.all([Catalog.open('SpicyGov', cache), Catalog.open('Congressional Tech', cache)]);
  log(`SpicyGov ${gov.releaseId.slice(0, 12)}, Congressional Tech ${archive.releaseId.slice(0, 12)}`);
  const ofCongress = { congress: { $eq: String(congress) } };
  // "." is the character after "-", so this keeps every id that starts with "119-".
  const byBill = { bill_id: { $gte: `${congress}-`, $lt: `${congress}.` } };

  const members = await gov.rows('members', ['bioguide_id', 'name_official_full']);
  const bills = billsFrom({
    members,
    bills: await gov.rows('congress_bills', ['bill_id', 'congress', 'bill_type', 'bill_number', 'title', 'introduced_date', 'title_history', 'latest_action_text', 'policy_area', 'sponsor_bioguide_id', 'sponsor_full_name'], ofCongress),
    actions: await gov.rows('bill_actions', ['bill_id', 'action_index', 'action_date', 'action_text'], byBill),
    cosponsors: await gov.rows('bill_cosponsors', ['bill_id', 'bioguide_id', 'full_name', 'party', 'state', 'sponsorship_withdrawn_date'], byBill),
    versions: await gov.rows('bill_versions', ['bill_id', 'version_code', 'label', 'version_date', 'package_id'], byBill),
    summaries: await gov.rows('bill_publisher_summaries', ['bill_id', 'action_date', 'action_desc', 'summary_html'], byBill),
    estimates: await gov.rows('cbo_cost_estimates', ['bill_id', 'publication_id', 'pub_date', 'title'], byBill),
  }, congress, today);
  log(`${bills.length} bills`);

  const votes = votesFrom(await gov.rows('roll_call_votes', ['vote_id', 'congress', 'chamber', 'roll_number', 'vote_day', 'question', 'result', 'yea', 'nay', 'bill_id', 'vote_desc', 'vote_title', 'majority_requirement', 'documents', 'source_url'], ofCongress), congress, today);
  const passage = senatePassage(votes);
  const senators = senatorsFrom(await gov.rows('member_votes', ['vote_id', 'bioguide_id', 'member_name', 'state', 'position_normalized'], { vote_id: { $in: passage.map((v) => v.id) } }), members, passage.map((v) => v.id));
  log(`${votes.length} votes`);

  const meetings = await archive.rows('meetings', ['event_id', 'chamber', 'title', 'meeting_date', 'meeting_type', 'status', 'publisher_status', 'sittings', 'committees', 'subject_keys', 'videos', 'congress', 'congress_gov_meeting_type', 'not_held', 'document_references'], { congress: { $eq: congress } });
  const ids = new Set(meetings.map((m) => text(m.event_id)));
  const documents = await archive.rows('list', ['filename', 'title', 'document_kind', 'congress', 'hidden', 'meeting_keys', 'witness_keys']);
  const wanted = new Set(documents.flatMap((d, i) => (Number(d.congress) === congress ? [i] : [])));
  const hearings = hearingsFrom({
    meetings, documents,
    coverage: (await archive.rows('meeting_coverage', ['event_id', 'aspect', 'state'])).filter((r) => ids.has(text(r.event_id))),
    witnesses: (await archive.rows('witnesses', ['witness_key', 'event_id', 'name', 'display_name', 'position', 'organization', 'panel_order', 'display_order', 'witness_type', 'superseded_by'])).filter((r) => ids.has(text(r.event_id))),
    committees: await archive.rows('committees', ['system_code', 'name', 'chamber', 'parent_system_code']),
    recordings: await archive.rows('recordings', ['video_key', 'event_ids']),
    sources: (await archive.rows('sources', ['list_row', 'url', 'member_path', 'is_saved', 'link_text'])).filter((r) => wanted.has(Number(r.list_row))),
  }, congress, today);
  log(`${hearings.length} meetings, ${hearings.reduce((n, h) => n + h.witnesses.length, 0)} witnesses, ${hearings.reduce((n, h) => n + h.documents.length, 0)} documents`);

  const year = Number(congressYears(congress).start.slice(0, 4));
  const lobbying = await lobbyingByBill(gov, congress, [year, year + 1], new Map(bills.map((b) => [b.id, { introduced: b.introduced, titles: [b.title, b.officialTitle, ...b.otherTitles].filter((t) => t !== undefined) }])), cache);
  for (const bill of bills) bill.lobbying = lobbying[bill.id] ?? bill.lobbying;
  log(`${Object.keys(lobbying).length} bills with lobbying`);

  const asOf = [...votes.map((v) => v.date), ...bills.flatMap((b) => (b.actions[0] ? [b.actions[0].date] : []))].reduce((max, d) => (d > max ? d : max), '');
  return { congress, asOf, releases: [gov, archive].map((c) => ({ catalog: c.name, id: c.releaseId })), bills, votes, hearings, senators };
}

/** Senate votes on passing a bill, the newest first. */
export const senatePassage = (votes: readonly Vote[], count = 4): Vote[] =>
  votes.filter((v) => v.chamber === 'Senate' && canBeLaw(v.billId) && isPassage(v)).sort((a, b) => b.date.localeCompare(a.date) || b.number - a.number).slice(0, count);

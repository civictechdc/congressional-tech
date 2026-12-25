/** What the pages say about a record, worked out from the record alone. */
import type { Action, Bill, Chamber, Hearing, Vote } from './model.ts';

const TYPE_LABEL: Record<string, string> = {
  hr: 'H.R.', s: 'S.', hjres: 'H.J.Res.', sjres: 'S.J.Res.',
  hconres: 'H.Con.Res.', sconres: 'S.Con.Res.', hres: 'H.Res.', sres: 'S.Res.',
};
const TYPE_PATH: Record<string, string> = {
  hr: 'house-bill', s: 'senate-bill', hjres: 'house-joint-resolution', sjres: 'senate-joint-resolution',
  hconres: 'house-concurrent-resolution', sconres: 'senate-concurrent-resolution',
  hres: 'house-resolution', sres: 'senate-resolution',
};
/** Only these can become law. The rest state a chamber's view or set its rules. */
const CAN_BE_LAW = new Set(['hr', 's', 'hjres', 'sjres']);

export const canBeLaw = (billId?: string): boolean => CAN_BE_LAW.has(billId?.split('-')[1] ?? '');

export const billLabel = (b: { type: string; number: number }): string => `${TYPE_LABEL[b.type] ?? b.type.toUpperCase()} ${b.number}`;
export const billPath = (b: { congress: number; type: string; number: number }): string => `bills/${b.congress}/${b.type}${b.number}/`;
export const hearingPath = (h: { id: string }): string => `hearings/${h.id}/`;

export function ordinal(n: number): string {
  const tens = n % 100;
  const suffix = tens > 10 && tens < 14 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th';
  return `${n}${suffix}`;
}
export const congressGovUrl = (b: { congress: number; type: string; number: number }): string =>
  `https://www.congress.gov/bill/${ordinal(b.congress)}-congress/${TYPE_PATH[b.type]}/${b.number}`;

/** The first day of a Congress is January 3 of an odd year. */
export const congressYears = (congress: number): { start: string; end: string } => {
  const year = 1789 + (congress - 1) * 2;
  return { start: `${year}-01-03`, end: `${year + 2}-01-03` };
};

export const STATES: Record<string, string> = { AL: 'Alabama', AK: 'Alaska', AZ: 'Arizona', AR: 'Arkansas', CA: 'California', CO: 'Colorado', CT: 'Connecticut', DE: 'Delaware', FL: 'Florida', GA: 'Georgia', HI: 'Hawaii', ID: 'Idaho', IL: 'Illinois', IN: 'Indiana', IA: 'Iowa', KS: 'Kansas', KY: 'Kentucky', LA: 'Louisiana', ME: 'Maine', MD: 'Maryland', MA: 'Massachusetts', MI: 'Michigan', MN: 'Minnesota', MS: 'Mississippi', MO: 'Missouri', MT: 'Montana', NE: 'Nebraska', NV: 'Nevada', NH: 'New Hampshire', NJ: 'New Jersey', NM: 'New Mexico', NY: 'New York', NC: 'North Carolina', ND: 'North Dakota', OH: 'Ohio', OK: 'Oklahoma', OR: 'Oregon', PA: 'Pennsylvania', RI: 'Rhode Island', SC: 'South Carolina', SD: 'South Dakota', TN: 'Tennessee', TX: 'Texas', UT: 'Utah', VT: 'Vermont', VA: 'Virginia', WA: 'Washington', WV: 'West Virginia', WI: 'Wisconsin', WY: 'Wyoming' };

const DAY = /^\d{4}-\d{2}-\d{2}/;
/** A day inside this Congress and not after `today`, or nothing. Some records state years like 2066. */
export function dayWithin(value: unknown, congress: number, today: string): string | undefined {
  const text = value instanceof Date ? value.toISOString() : String(value ?? '');
  const day = DAY.exec(text)?.[0];
  const { start, end } = congressYears(congress);
  return day && day >= start && day <= end && day <= today ? day : undefined;
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
export function longDate(day: string): string {
  const [y, m, d] = day.split('-').map(Number);
  return `${MONTHS[m! - 1]} ${d}, ${y}`;
}
export function shortDate(day: string): string {
  const [y, m, d] = day.split('-').map(Number);
  return `${MONTHS[m! - 1]!.slice(0, 3)} ${d}, ${y}`;
}

export type StepState = 'done' | 'waiting' | 'stopped' | 'ahead';
export interface Step { name: string; state: StepState; text: string; detail?: string; voteId?: string; }

export interface Standing {
  /** One short phrase for lists. */
  label: string;
  /** One sentence for the bill's page. */
  sentence: string;
  /** Which list filter the bill belongs to. */
  group: 'law' | 'president' | 'both' | 'one' | 'floor' | 'committee' | 'stopped';
  since: string;
  law?: string;
  steps: Step[];
}

type Find = { date: string; text: string } | undefined;

function newestFirst(actions: readonly Action[]): Action[] {
  return [...actions].sort((a, b) => b.date.localeCompare(a.date));
}

const PASSED: Record<Chamber, RegExp> = {
  House: /^passed\/agreed to in house\b|^passed house\b(?! over veto)|^agreed to in house\b|\bis considered passed house\b|^(?:on (?:passage|agreeing to the resolution)|on motion to suspend the rules and (?:pass|agree)).*\b(?:passed|agreed to)\b/i,
  Senate: /^passed\/agreed to in senate\b|^passed senate\b(?! over veto)|^agreed to in senate\b|^(?:resolution agreed to in|passed) senate\b/i,
};
const FAILED: Record<Chamber, RegExp> = {
  House: /^failed of passage\/not agreed to in house\b|^on (?:passage|motion to suspend the rules and (?:pass|agree)).*\bfailed\b/i,
  Senate: /^failed of passage\/not agreed to in senate\b/i,
};
const REPORTED = /^(?:reported\b|committee on .*\breported by\b|the committee on .* reported|committee on .*\. (?:original measure )?reported\b)/i;
const ORDERED = /^(?:ordered to be reported|committee on .*\bordered to be reported)\b/i;
const CALENDAR = /\bplaced on (?:the )?(?:union|house|senate legislative) calendar(?! under read the first time)/i;
const SENT_BACK = /^(?:referred sequentially|re-?referred|recommitted)\b/i;
const VOTED_DOWN = /^motion to report measure defeated\b(?:.*?(\d+)\s*[-–]\s*(\d+))?/i;
const TABLED = /^on motion to table agreed to\b/i;
const NOT_INVOKED = /^(?:upon reconsideration, |(?:second|third|fourth|fifth) )?cloture\b.*\bnot invoked\b/i;
const HELD_AT_DESK = /^(?:held at the desk|received in the (?:house|senate))/i;
const PRESENTED = /^presented to president\b/i;
const SIGNED = /^signed by president\b/i;
const VETOED = /^vetoed by president\b/i;
const LAW = /^became (public|private) law no:?\s*([\d-]+)/i;
const CLEARED = /^(?:message on senate action sent|resolving differences|cleared for white house)/i;
const AGREED_AMENDMENT = /\b(house|senate) (?:agreed to|concurred in) (?:the )?(?:senate|house) amendments?\b|on motion (?:to|that the) (?:concur|house (?:suspend the rules and )?(?:agree|concur)).*\bagreed to\b/i;

/** A committee's own tally, such as "by the Yeas and Nays: 31 - 18". */
export function committeeTally(actions: readonly Action[]): { yes: number; no: number; date: string } | undefined {
  for (const a of newestFirst(actions)) {
    const m = ORDERED.test(a.text) ? /yeas and nays:\s*(\d+)\s*[-–]\s*(\d+)/i.exec(a.text) : null;
    if (m) return { yes: Number(m[1]), no: Number(m[2]), date: a.date };
  }
  return undefined;
}

const originOf = (type: string): Chamber => (type.startsWith('h') ? 'House' : 'Senate');
const other = (c: Chamber): Chamber => (c === 'House' ? 'Senate' : 'House');

/** How far a bill got, read from its official actions and its recorded votes. */
export function standingOf(bill: Bill, votes: readonly Vote[] = []): Standing {
  const actions = newestFirst(bill.actions);
  const first = (pattern: RegExp): Find => actions.find((a) => pattern.test(a.text));
  const earliest = (pattern: RegExp): Find => [...actions].reverse().find((a) => pattern.test(a.text));
  const origin = originOf(bill.type);
  const second = other(origin);
  const single = bill.type === 'hres' || bill.type === 'sres';
  const lawful = CAN_BE_LAW.has(bill.type);

  const passageVote = (c: Chamber): Vote | undefined => votes
    .filter((v) => v.chamber === c && isPassage(v))
    .sort((a, b) => b.date.localeCompare(a.date) || b.number - a.number)[0];
  const passed = (c: Chamber): Find => {
    const action = earliest(PASSED[c]);
    if (action) return action;
    const vote = votes.find((v) => v.chamber === c && isPassage(v) && didPass(v));
    return vote && { date: vote.date, text: vote.question };
  };
  const failed = (c: Chamber): Find => {
    const action = first(FAILED[c]);
    if (action) return action;
    const vote = passageVote(c);
    return vote && !didPass(vote) ? { date: vote.date, text: vote.question } : undefined;
  };

  const lawAction = first(LAW);
  const lawMatch = lawAction && LAW.exec(lawAction.text);
  const law = lawMatch ? `${lawMatch[1]![0]!.toUpperCase()}${lawMatch[1]!.slice(1).toLowerCase()} Law ${lawMatch[2]}` : undefined;
  const vetoed = first(VETOED);
  const signed = first(SIGNED);
  const presented = first(PRESENTED);
  const reported = first(REPORTED);
  const onCalendar = first(CALENDAR);
  const sentBack = first(SENT_BACK);
  const calendar = onCalendar && sentBack && sentBack.date > onCalendar.date ? undefined : onCalendar;
  const ordered = first(ORDERED);
  const tally = committeeTally(actions);
  const introduced = bill.introduced || actions.at(-1)?.date || '';
  const latest = actions[0]?.date ?? introduced;

  const [inOrigin, inSecond] = [passed(origin), passed(second)];
  const steps: Step[] = [];
  const committeeDone = reported ?? ordered;
  const down = committeeDone ? undefined : first(VOTED_DOWN);
  const downTally = down && VOTED_DOWN.exec(down.text);
  const downText = downTally?.[1] ? `Voted down ${downTally[1]} to ${downTally[2]}` : 'Voted down';
  steps.push(
    committeeDone || inOrigin || calendar || failed(origin)
      ? {
          name: `${origin} committee`, state: 'done',
          text: tally ? `Approved ${tally.yes} to ${tally.no}` : committeeDone ? 'Approved' : 'No committee vote on record',
          detail: tally ? longDate(tally.date) : committeeDone ? longDate(committeeDone.date) : 'It went to the full chamber',
        }
      : down ? { name: `${origin} committee`, state: 'stopped', text: downText, detail: longDate(down.date) }
      : { name: `${origin} committee`, state: 'waiting', text: 'In committee', detail: introduced ? `Since ${longDate(introduced)}` : undefined },
  );
  const chamberStep = (c: Chamber, got: Find, reached: boolean): Step => {
    const vote = passageVote(c);
    if (got) {
      const own = votes.filter((v) => v.chamber === c && isPassage(v) && didPass(v))
        .sort((a, b) => b.date.localeCompare(a.date) || b.number - a.number)[0];
      return {
        name: c, state: 'done',
        text: own ? `${isOverride(own) ? 'Overrode the veto,' : isConcurrence(own) ? `Accepted the ${other(c)}’s changes,` : 'Passed'} ${own.yes} to ${own.no}` : 'Passed without a recorded vote',
        detail: longDate(own?.date ?? got.date), voteId: own?.id,
      };
    }
    const lost = failed(c);
    if (lost) return { name: c, state: 'stopped', text: vote && !didPass(vote) ? `Failed ${vote.yes} to ${vote.no}` : 'Failed', detail: longDate(lost.date), voteId: vote?.id };
    return { name: c, state: reached ? 'waiting' : 'ahead', text: reached ? 'Waiting for a vote' : 'Not reached' };
  };
  // A second committee can take a bill the first one approved.
  const elsewhere = sentBack && reported && sentBack.date > reported.date;
  const onFloor = Boolean(calendar || (reported && !elsewhere));
  const originStep = chamberStep(origin, inOrigin, onFloor);
  if (originStep.state === 'waiting' && calendar) originStep.detail = `On the calendar since ${longDate(calendar.date)}`;
  const blocked = origin === 'Senate' && !inOrigin ? first(NOT_INVOKED) : undefined;
  const tabled = single && !inOrigin ? first(TABLED) : undefined;
  if (originStep.state !== 'stopped') {
    if (tabled) Object.assign(originStep, { state: 'stopped', text: 'Voted to set it aside', detail: longDate(tabled.date) });
    else if (blocked) Object.assign(originStep, { state: 'waiting', text: 'Held up', detail: `Not enough votes on ${longDate(blocked.date)}` });
  }
  if ((tabled || blocked) && steps[0]!.state === 'waiting') Object.assign(steps[0]!, { state: 'done', text: 'No committee vote on record', detail: 'It went to the full chamber' });
  steps.push(originStep);
  if (!single) steps.push(chamberStep(second, inSecond, Boolean(inOrigin)));
  if (lawful) {
    steps.push(
      law && vetoed ? { name: 'President', state: 'done', text: 'Vetoed it', detail: `${longDate(vetoed.date)}. Both chambers then voted to make it law` }
      : signed ? { name: 'President', state: 'done', text: 'Signed', detail: longDate(signed.date) }
      : law ? { name: 'President', state: 'done', text: 'Became law', detail: longDate(lawAction!.date) }
      : vetoed ? { name: 'President', state: 'stopped', text: 'Vetoed it', detail: longDate(vetoed.date) }
      : presented ? { name: 'President', state: 'waiting', text: 'No signature on record', detail: `Sent ${longDate(presented.date)}` }
      : { name: 'President', state: 'ahead', text: 'Not reached' },
    );
  }

  const say = (group: Standing['group'], label: string, sentence: string, since: string): Standing => ({ group, label, sentence, since, law, steps });
  if (law) return say('law', vetoed ? 'Law, over a veto' : 'Law', `It became ${law} on ${longDate(lawAction!.date)}${vetoed ? ', after both chambers overrode a veto' : ''}.`, lawAction!.date);
  if (signed) return say('law', 'Signed', `The president signed it on ${longDate(signed.date)}. No law number is on record yet.`, signed.date);
  if (vetoed) return say('stopped', 'Vetoed', `The president vetoed it on ${longDate(vetoed.date)}.`, vetoed.date);
  if (presented) return say('president', 'Sent to the president', `It went to the president on ${longDate(presented.date)}. No signature or veto is on record.`, presented.date);
  if (inOrigin && inSecond) {
    const when = inOrigin.date > inSecond.date ? inOrigin.date : inSecond.date;
    // Passing twice is not the same as agreeing: the second chamber may have changed the text.
    const refused = votes.filter((v) => isConcurrence(v) && v.date >= when).sort((a, b) => b.date.localeCompare(a.date) || b.number - a.number)[0];
    if (refused && !didPass(refused)) return say('both', 'The chambers disagree', `Both chambers passed it, in different versions. ${refused.yes > refused.no
      ? `A ${refused.chamber} vote to accept the ${other(refused.chamber)}’s changes fell short, ${refused.yes} to ${refused.no}, on ${longDate(refused.date)}. It needed ${votesNeeded(refused) ?? 'more'}.`
      : `The ${refused.chamber} voted down the ${other(refused.chamber)}’s changes, ${refused.yes} to ${refused.no}, on ${longDate(refused.date)}.`}`, refused.date);
    const agreed = first(AGREED_AMENDMENT) ?? first(CLEARED);
    return say('both', 'Passed both chambers', lawful
      ? agreed ? 'Both chambers passed it. It isn’t on record as sent to the president yet.' : 'Both chambers passed it. If the second one changed the text, the first must agree before it goes to the president.'
      : 'Both chambers agreed to it.', when);
  }
  if (inOrigin) {
    if (single) return say('one', `Agreed to in the ${origin}`, `The ${origin} agreed to it on ${longDate(inOrigin.date)}. It doesn’t go any further.`, inOrigin.date);
    const lost = failed(second);
    if (lost) return say('stopped', `Failed in the ${second}`, `It passed the ${origin}, then failed in the ${second} on ${longDate(lost.date)}.`, lost.date);
    return say('one', `Passed the ${origin}`, `It passed the ${origin} on ${longDate(inOrigin.date)}. It still needs the ${second}.`, inOrigin.date);
  }
  const lost = failed(origin);
  if (lost) return say('stopped', `Failed in the ${origin}`, `It failed in the ${origin} on ${longDate(lost.date)}.`, lost.date);
  if (tabled) return say('stopped', `Set aside in the ${origin}`, `The ${origin} voted to set it aside on ${longDate(tabled.date)}.`, tabled.date);
  if (blocked) return say('floor', 'Held up in the Senate', `The Senate didn’t get the votes it needed to move ahead on ${longDate(blocked.date)}.`, blocked.date);
  if (calendar) return say('floor', `Waiting for a ${origin} vote`, `It is waiting for a vote in the full ${origin}, on the calendar since ${longDate(calendar.date)}.`, calendar.date);
  if (reported || ordered) return say('floor', 'Approved in committee', `A ${origin} committee approved it on ${longDate((reported ?? ordered)!.date)}.`, (reported ?? ordered)!.date);
  if (down) return say('stopped', 'Voted down in committee', `A ${origin} committee voted not to send it to the full ${origin} on ${longDate(down.date)}${downTally?.[1] ? `, ${downTally[1]} to ${downTally[2]}` : ''}.`, down.date);
  if (first(HELD_AT_DESK) && !bill.introduced) return say('one', 'Received', 'It was received by the other chamber.', latest);
  return say('committee', 'In committee', introduced ? `It was introduced on ${longDate(introduced)} and is still in committee.` : 'It is in committee.', introduced || latest);
}

/** A vote on the bill itself, not on debate rules, amendments or sending it back. */
export function isPassage(v: Pick<Vote, 'question'>): boolean {
  const q = v.question;
  if (/recommit|amendment(?!s? to the constitution)|previous question|table|cloture|proceed|rule\b/i.test(q) && !/concur|agree to (?:the )?(?:house|senate) amendment/i.test(q)) return false;
  return /\bpassage\b|suspend the rules and (?:pass|agree)|on the (?:joint |concurrent )?resolution|agreeing to the (?:joint |concurrent )?resolution|concur|objections of the president|veto/i.test(q);
}
const isOverride = (v: Pick<Vote, 'question'>): boolean => /veto|objections of the president/i.test(v.question);
/** Agreeing to the other chamber’s changes. */
const isConcurrence = (v: Pick<Vote, 'question'>): boolean => /\bconcur\b/i.test(v.question);
export const didPass = (v: Pick<Vote, 'result'>): boolean =>
  !/\b(?:failed|rejected|not agreed|not sustained|defeated)\b/i.test(v.result) && /\b(?:passed|agreed|confirmed|adopted|sustained|overridden|well taken)\b/i.test(v.result);

/** The Senate passes nothing on a level vote unless the vice president votes yes. */
export const tieBroken = (v: Pick<Vote, 'chamber' | 'result' | 'yes' | 'no'>): boolean => v.chamber === 'Senate' && v.yes > 0 && v.yes === v.no && didPass(v);

/** Yes votes needed among those cast, or nothing when the record does not state the rule. */
export function votesNeeded(v: Pick<Vote, 'chamber' | 'required' | 'yes' | 'no'>): number | undefined {
  const cast = v.yes + v.no;
  if (!cast) return undefined;
  if (/2\s*\/\s*3|two.?thirds/i.test(v.required)) return Math.ceil((cast * 2) / 3);
  // Three-fifths in the Senate counts all 100 seats, not only those voting.
  if (/3\s*\/\s*5|three.?fifths/i.test(v.required)) return v.chamber === 'Senate' ? 60 : Math.ceil((cast * 3) / 5);
  if (/1\s*\/\s*2|majority|recorded vote|yea.?and.?nay/i.test(v.required)) return Math.floor(cast / 2) + 1;
  return undefined;
}

export interface Finding { title: string; text: string; figure: string; voteIds: string[]; }

const listed = (n: number, one: string, many: string): string => `${n < 10 ? ['Zero', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine'][n] : n} ${n === 1 ? one : many}`;

/** What stood out in a set of votes. Every line follows a fixed rule, stated on the page. */
export function findings(votes: readonly Vote[], titleOf: (billId?: string) => string | undefined): Finding[] {
  const out: Finding[] = [];
  const name = (v: Vote): string => titleOf(v.billId) ?? v.subject;
  const score = (v: Vote): string => `${v.chamber} ${v.yes} to ${v.no}`;

  const overrides = new Map<string, Vote[]>();
  for (const v of votes) {
    if (v.billId && didPass(v) && isOverride(v)) overrides.set(v.billId, [...(overrides.get(v.billId) ?? []), v]);
  }
  for (const group of overrides.values()) {
    if (new Set(group.map((v) => v.chamber)).size === 2) {
      out.push({ title: 'Congress overrode a presidential veto', text: `Both chambers passed ${name(group[0]!)} over the president’s veto.`, figure: group.map(score).join('. ') + '.', voteIds: group.map((v) => v.id) });
    }
  }
  const lostWithMajority = votes.filter((v) => isPassage(v) && !didPass(v) && v.yes > v.no);
  if (lostWithMajority.length) {
    const top = [...lostWithMajority].sort((a, b) => b.yes / (b.yes + b.no) - a.yes / (a.yes + a.no))[0]!;
    const need = votesNeeded(top);
    out.push({
      title: `${listed(lostWithMajority.length, 'measure', 'measures')} failed with a majority in favor`,
      text: `They came up under a rule that asks for more than half, usually two-thirds. The one with the most support: ${name(top)}.`,
      figure: `${top.yes} to ${top.no}.${need ? ` It needed ${need}.` : ''}`, voteIds: [top.id],
    });
  }
  const nominees = votes.filter((v) => /nomination/i.test(v.question) && !/cloture/i.test(v.question));
  const rejected = nominees.filter((v) => !didPass(v));
  if (rejected.length) {
    const approved = nominees.length - rejected.length;
    out.push({
      title: `The Senate rejected ${rejected.length === 1 ? 'a nominee' : `${listed(rejected.length, '', 'nominees').toLowerCase()}`}`,
      text: `${rejected.map((v) => v.subject).join('. ')}.${approved ? ` ${listed(approved, 'other confirmation vote', 'other confirmation votes')} passed.` : ''}`,
      figure: rejected.map((v) => `${v.subject.split(',')[0]} ${v.yes} to ${v.no}`).join('. ') + '.', voteIds: rejected.map((v) => v.id),
    });
  }
  const close = votes.filter((v) => isPassage(v) && v.yes + v.no > 0 && canBeLaw(v.billId)).sort((a, b) => Math.abs(a.yes - a.no) - Math.abs(b.yes - b.no))[0];
  if (close && Math.abs(close.yes - close.no) <= 15 && !out.some((f) => f.voteIds.includes(close.id))) {
    out.push({ title: 'The closest vote on a bill', text: `${name(close)} ${didPass(close) ? 'passed' : 'failed'} in the ${close.chamber}.`, figure: `${close.yes} to ${close.no}.`, voteIds: [close.id] });
  }
  return out.slice(0, 4);
}

/** Meetings that took place or are on record, without those called off. */
export const wasHeld = (h: Pick<Hearing, 'status'>): boolean => !/cancel|postpone|not held/i.test(h.status);

const NAMED: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
/** Some records were escaped twice, so "&amp;#039;" must become an apostrophe. */
export function decode(text: string): string {
  const once = (t: string): string => t.replace(/&(?:#(\d+)|#x([\da-f]+)|([a-z]+));/gi, (whole, dec, hex, name) =>
    dec ? String.fromCodePoint(Number(dec)) : hex ? String.fromCodePoint(parseInt(hex, 16)) : NAMED[name.toLowerCase()] ?? whole);
  return text.includes('&') ? once(once(text)) : text;
}

/** The start of a longer text, cut at the end of a sentence. */
export function opening(text: string, limit = 320): string {
  const clean = decode(text.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').replace(/ ([.,;:)])/g, '$1').trim();
  if (clean.length <= limit) return clean;
  const cut = clean.slice(0, limit);
  const end = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('; '));
  const later = clean.slice(0, limit * 1.6).indexOf('. ', limit);
  if (end <= limit * 0.4 && later > 0) return clean.slice(0, later + 1);
  return end > limit * 0.4 ? cut.slice(0, end + 1).replace(/;$/, '.') : `${cut.slice(0, cut.lastIndexOf(' '))}…`;
}

/** A vote's question in plain words. Anything not listed keeps the chamber's own wording. */
const PLAIN: [RegExp, string][] = [
  [/objections of the president|overriding the veto|veto/i, 'Override the veto'],
  [/suspend the rules and concur/i, 'Accept the Senate’s changes, under a faster rule that needs two-thirds'],
  [/concur in the house\b.*\bwith\b/i, 'Accept the House’s changes, with more changes'],
  [/concur in the senate\b.*\bwith\b/i, 'Accept the Senate’s changes, with more changes'],
  [/concur in the house\b/i, 'Accept the House’s changes'],
  [/concur in the senate\b/i, 'Accept the Senate’s changes'],
  [/suspend the rules and (?:pass|agree)/i, 'Pass it under a faster rule that needs two-thirds'],
  [/recommit/i, 'Send it back to committee'],
  [/previous question/i, 'End debate on the rules for a bill'],
  [/cloture on the motion to proceed/i, 'End debate on starting the bill'],
  [/cloture/i, 'End debate'],
  [/motion to proceed/i, 'Start debate'],
  [/motion to (?:lay on the )?table/i, 'Set it aside'],
  [/^on (?:agreeing to )?the amendment/i, 'Change the bill'],
  [/^on agreeing to the (?:joint |concurrent )?resolution|^on the (?:joint |concurrent )?resolution/i, 'Agree to it'],
  [/^(?:on )?(?:the )?nomination/i, 'Confirm a nominee'],
  [/^(?:on )?(?:the )?passage(?: of the (?:bill|joint resolution))?(?:,? as amended)?$/i, 'Pass it'],
];
/** How a vote ended, in one word that fits what was asked. */
export const outcome = (v: Pick<Vote, 'question' | 'result'>): string =>
  /nomination/i.test(v.question) && !/cloture/i.test(v.question) ? (didPass(v) ? 'Confirmed' : 'Rejected') : didPass(v) ? 'Passed' : 'Failed';
export const voteQuestion = (v: Pick<Vote, 'question'>): string => PLAIN.find(([pattern]) => pattern.test(v.question))?.[1] ?? v.question;

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { around, billsNamed, namesAnother } from '../src/lobbying.ts';
import { bestSource, billsFrom, hearingsFrom, memberFrom, titlesOf, votesFrom, withoutTitle } from '../src/load.ts';

const TODAY = '2026-12-25';
const NONE = { members: [], actions: [], cosponsors: [], versions: [], summaries: [], estimates: [] };
const BILL = { bill_id: '119-hr-7866', bill_type: 'hr', bill_number: '7866', title: 'American Lending Fairness Act of 2026', introduced_date: '2026-03-09', latest_action_text: 'Introduced', sponsor_bioguide_id: 'D000626', sponsor_full_name: 'Rep. Davidson, Warren [R-OH-8]' };

test('a name in the catalog’s form becomes a plain name, party and state', () => {
  assert.deepEqual(memberFrom('D000626', 'Rep. Davidson, Warren [R-OH-8]', new Map()), { id: 'D000626', name: 'Warren Davidson', party: 'R', state: 'OH' });
  assert.equal(memberFrom('X', 'Sen. Grassley, Chuck [R-IA]', new Map([['X', 'Chuck Grassley']])).name, 'Chuck Grassley');
});
test('numbers held for the Speaker are left out, and so are withdrawn names and impossible dates', () => {
  const [bill, ...rest] = billsFrom({
    ...NONE,
    bills: [BILL, { bill_id: '119-hr-6', bill_type: 'hr', bill_number: '6', title: 'Reserved for the Speaker.' }],
    cosponsors: [{ bill_id: BILL.bill_id, bioguide_id: 'A', full_name: 'Rep. Barr, Andy [R-KY-6]', party: 'R', state: 'KY' }, { bill_id: BILL.bill_id, bioguide_id: 'B', full_name: 'Rep. Gone, Al [D-NY-1]', sponsorship_withdrawn_date: '2026-05-01' }],
    actions: [{ bill_id: BILL.bill_id, action_index: 1, action_date: '2066-01-01', action_text: 'Impossible' }, { bill_id: BILL.bill_id, action_index: 0, action_date: '2026-03-09', action_text: 'Introduced in House' }],
  }, 119, TODAY);
  assert.equal(rest.length, 0);
  assert.deepEqual(bill!.cosponsors.map((c) => c.name), ['Andy Barr']);
  assert.deepEqual(bill!.actions.map((a) => a.text), ['Introduced in House']);
});
test('a summary loses only its opening title', () => {
  assert.equal(withoutTitle('<p><strong>Some Act</strong></p><p>This bill <strong>bans</strong> it.</p>').replace(/<\/?p>/g, ''), 'This bill <strong>bans</strong> it.');
  assert.equal(withoutTitle('<p>This bill bans it.</p>'), '<p>This bill bans it.</p>');
});
test('the House rule is worked out from the question, and the Speaker election is not a yes or no vote', () => {
  const row = { vote_id: '119-house-2-366', chamber: 'house', roll_number: '366', vote_day: '2026-12-16', question: 'On Motion to Suspend the Rules and Pass, as Amended', result: 'Failed', yea: 205, nay: 216, bill_id: '119-hr-11244' };
  const votes = votesFrom([row, { ...row, vote_id: '119-house-1-2', question: 'Election of the Speaker', yea: null, nay: null }], 119, TODAY);
  assert.equal(votes.length, 1);
  assert.equal(votes[0]!.required, '2/3');
  assert.equal(votesFrom([{ ...row, chamber: 'senate', source_url: 'https://www.senate.gov/a/vote_1.xml' }], 119, TODAY)[0]!.url, 'https://www.senate.gov/a/vote_1.htm');
});
test('documents join by position, replaced witness rows are dropped, and times are Eastern', () => {
  const [hearing] = hearingsFrom({
    meetings: [{ event_id: 119522n, title: 'Economy', chamber: 'house', meeting_date: new Date('2026-09-02'), congress_gov_meeting_type: 'Hearing', status: 'Scheduled', committees: [{ system_code: 'hsba00' }], subject_keys: ['119-hr-7866', '119-pn-12'], sittings: [{ start: new Date('2026-09-02T14:00:00Z'), place: '2128 Rayburn' }] }],
    coverage: [{ event_id: 119522n, aspect: 'transcript', state: 'not_stated' }],
    witnesses: [
      { witness_key: 'w1', event_id: 119522n, name: 'Darrick Hamilton', organization: 'The New School', superseded_by: null, panel_order: 1, display_order: 2 },
      { witness_key: 'w0', event_id: 119522n, name: 'Heath Tarbert', superseded_by: null, panel_order: 1, display_order: 1 },
      { witness_key: 'old', event_id: 119522n, name: 'Heath Talbert', superseded_by: 'w0' },
    ],
    committees: [{ system_code: 'hsba00', name: 'Financial Services Committee', chamber: 'house' }], recordings: [{ video_key: 'youtube:kX', event_ids: [119522n] }],
    documents: [{ filename: 'other.pdf', congress: 118 }, { filename: 'x.pdf', title: 'Professor Darrick Hamilton', congress: 119, document_kind: ['witness-statement'], meeting_keys: ['119522'], witness_keys: ['w1'] }],
    sources: [{ list_row: 1, url: 'https://www.congress.gov/x.pdf', is_saved: true }, { list_row: 1, url: 'https://docs.house.gov/x.pdf', is_saved: false }],
  }, 119, TODAY);
  assert.deepEqual(hearing!.witnesses.map((w) => w.name), ['Heath Tarbert', 'Darrick Hamilton']);
  assert.deepEqual(hearing!.witnesses[1]!.documents, [{ kind: 'Written statement', url: 'https://docs.house.gov/x.pdf' }]);
  assert.equal(hearing!.documents[0]!.title, 'Written statement, Darrick Hamilton');
  assert.deepEqual([hearing!.start, hearing!.committees, hearing!.billIds], ['10:00 a.m.', ['House Financial Services Committee'], ['119-hr-7866']]);
  assert.equal(bestSource([]), undefined);
});
test('a filing names a bill only when its words say so', () => {
  assert.deepEqual(billsNamed('Consumer finance; H.R. 7866 - the American Lending Fairness Act. S.3889 and S. J. Res. 12', 119), ['119-hr-7866', '119-s-3889', '119-sjres-12']);
  assert.deepEqual(billsNamed('U.S. 2026 budget; H.R. 1234 (118th Congress); FY2027; $5 million for S. 5 million', 119), []);
  assert.deepEqual(billsNamed('H.R. 1, One Big Bill (119th Congress)', 119), ['119-hr-1']);
  assert.match(around(`${'word '.repeat(100)}H.R. 7866 lending ${'word '.repeat(100)}`, '119-hr-7866'), /^….*H\.R\. 7866 lending/);
});

test('a filing that gives the number another title is about another bill', () => {
  const titles = ['To codify Executive Order 14319 relating to preventing woke AI'];
  assert.ok(namesAnother('H. R. 4873 Food Supply Chain Capacity and Resiliency Act', '119-hr-4873', titles));
  assert.ok(!namesAnother('H.R. 7866 - American Lending Fairness Act of 2026', '119-hr-7866', ['American Lending Fairness Act of 2026']));
  assert.ok(!namesAnother('H.R. 4873, H.R. 12', '119-hr-4873', titles));
});
test('a bill known by a short name keeps it when its official title is a description', () => {
  assert.deepEqual(titlesOf({ title: 'An act to provide for reconciliation pursuant to title II of H. Con. Res. 14.', title_history: [{ title: 'One Big Beautiful Bill Act', title_type: 'Short Title(s) as Passed House', update_date: '2025-05-22' }, { title: 'Part of it Act', title_type: 'Short Title(s) as Passed House for portions of this bill', update_date: '2025-06-01' }] }),
    { title: 'One Big Beautiful Bill Act', officialTitle: 'An act to provide for reconciliation pursuant to title II of H. Con. Res. 14' });
});
test('a stray year left from a split title is dropped', () => {
  assert.equal(withoutTitle('<p><strong>Some Act of </strong><strong>2025</strong></p><p>This bill bans it.</p>').replace(/<[^>]+>/g, ''), 'This bill bans it.');
});

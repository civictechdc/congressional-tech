import assert from 'node:assert/strict';
import { test } from 'node:test';
import { committeeTally, dayWithin, decode, didPass, findings, isPassage, opening, ordinal, standingOf, tieBroken, voteQuestion, votesNeeded } from '../src/facts.ts';
import { defense, files, lending, nasa, votes } from './records.ts';

const of = (b: typeof lending) => standingOf(b, votes.filter((v) => v.billId === b.id));
const states = (b: typeof lending) => of(b).steps.map((s) => s.state);

test('a bill on the calendar is waiting for its own chamber', () => {
  assert.equal(of(lending).group, 'floor');
  assert.deepEqual(states(lending), ['done', 'waiting', 'ahead', 'ahead']);
  assert.deepEqual(committeeTally(lending.actions), { yes: 31, no: 18, date: '2026-09-16' });
});
test('a vetoed bill that became law is a law, not a stopped bill', () => {
  assert.equal(of(files).label, 'Law, over a veto');
  assert.equal(of(files).law, 'Public Law 119-164');
  assert.equal(of(files).steps[1]!.text, 'Overrode the veto, 415 to 5');
});
test('passing the Senate without a recorded vote still counts', () => {
  assert.equal(of(nasa).group, 'president');
  assert.equal(of(nasa).steps[2]!.text, 'Passed without a recorded vote');
});
test('a failed vote stops a bill even when no action says so', () => {
  assert.equal(of(defense).label, 'Failed in the House');
  assert.deepEqual(states(defense), ['done', 'stopped', 'ahead', 'ahead']);
});
test('a bill nobody has acted on is in committee, and a simple resolution has no second chamber', () => {
  assert.equal(standingOf({ ...lending, actions: [] }).group, 'committee');
  const resolution = { ...lending, type: 'hres', actions: [{ date: '2025-02-01', text: 'Passed/agreed to in House: On agreeing to the resolution Agreed to by voice vote.' }] };
  assert.equal(standingOf(resolution).label, 'Agreed to in the House');
  assert.equal(standingOf(resolution).steps.length, 2);
});
test('dates outside this Congress, or in the future, are dropped', () => {
  assert.equal(dayWithin('2066-01-01', 119, '2026-12-25'), undefined);
  assert.equal(dayWithin('2024-12-31', 119, '2026-12-25'), undefined);
  assert.equal(dayWithin(new Date('2026-12-17T00:00:00Z'), 119, '2026-12-25'), '2026-12-17');
});
test('the votes needed follow the rule the record states', () => {
  assert.equal(votesNeeded({ chamber: 'House', required: '2/3', yes: 250, no: 173 }), 282);
  assert.equal(votesNeeded({ chamber: 'Senate', required: '3/5', yes: 56, no: 42 }), 60);
  assert.equal(votesNeeded({ chamber: 'House', required: 'YEA-AND-NAY', yes: 218, no: 205 }), 212);
  assert.equal(votesNeeded({ chamber: 'House', required: '', yes: 218, no: 205 }), undefined);
});
test('debate and nominee votes are not votes on passing a bill', () => {
  assert.ok(isPassage({ question: 'On Motion to Suspend the Rules and Pass, as Amended' }));
  for (const question of ['On the Cloture Motion', 'On Motion to Recommit', 'On Ordering the Previous Question', 'On the Nomination', 'On the Amendment']) assert.ok(!isPassage({ question }), question);
  assert.ok(!didPass({ result: 'Nomination Rejected' }));
  assert.ok(didPass({ result: 'Veto Overridden' }));
  assert.equal(voteQuestion({ question: 'On Passage' }), 'Pass it');
});
test('findings name the override and the rejected nominee', () => {
  const titles = findings(votes, (id) => id).map((f) => f.title);
  assert.deepEqual(titles, ['Congress overrode a presidential veto', 'The Senate rejected a nominee', 'The closest vote on a bill']);
});
test('text helpers', () => {
  assert.equal(ordinal(119), '119th');
  assert.equal(opening('<p>One &amp; two.</p>'), 'One & two.');
  assert.ok(opening('word '.repeat(200)).length < 325);
});

const withActions = (type: string, ...actions: [string, string][]) => standingOf({ ...lending, type, actions: actions.map(([date, text]) => ({ date, text })) });
test('official wording seen in the live tables is read the right way', () => {
  assert.equal(withActions('s', ['2026-06-11', 'Read the second time. Placed on Senate Legislative Calendar under General Orders. Calendar No. 433.']).label, 'Waiting for a Senate vote');
  assert.equal(withActions('hr', ['2026-06-03', 'Rule H. Res. 1333 passed House.']).label, 'In committee');
  assert.equal(withActions('hr', ['2026-05-20', 'Rule H. Res. 1300 passed House.'], ['2026-05-21', 'Failed of passage/not agreed to in House On passage Failed by the Yeas and Nays: 204 - 216 (Roll no. 188).']).label, 'Failed in the House');
  assert.equal(withActions('sres', ['2026-12-20', 'Agreed to in Senate: Submitted in the Senate, considered, and agreed to without amendment by Unanimous Consent.']).label, 'Agreed to in the Senate');
  assert.equal(withActions('hres', ['2025-06-10', 'Pursuant to the provisions of H. Res. 499, H. Res. 492 is considered passed House.']).label, 'Agreed to in the House');
  assert.equal(withActions('s', ['2026-03-11', 'Placed on Senate Legislative Calendar under General Orders. Calendar No. 350.'], ['2026-03-20', 'Referred sequentially to the Committee on Commerce, Science, and Transportation.']).group, 'committee');
  assert.match(withActions('hr', ['2026-09-16', 'Motion to Report Measure Defeated by the Yeas and Nays: 21 - 28.']).sentence, /voted not to send it .* 21 to 28/);
  assert.equal(withActions('hres', ['2026-12-09', 'On motion to table Agreed to by the Yeas and Nays: 232 - 149, 44 Present (Roll no. 344).']).group, 'stopped');
});
test('a refused change does not hide the vote that passed the bill', () => {
  const bill = { ...lending, id: '119-hr-6504', number: 6504, actions: [{ date: '2026-01-12', text: 'Passed/agreed to in House: On passage Passed by recorded vote: 345 - 45 (Roll no. 15).' }, { date: '2026-12-10', text: 'Passed/agreed to in Senate: Passed Senate with an amendment by Unanimous Consent.' }] };
  const vote = { ...votes[0]!, billId: bill.id };
  const standing = standingOf(bill, [
    { ...vote, id: 'a', number: 15, date: '2026-01-12', question: 'On Passage', yes: 345, no: 45 },
    { ...vote, id: 'b', number: 383, date: '2026-12-21', question: 'On Motion to Suspend the Rules and Concur in the Senate Amendment', result: 'Failed', yes: 182, no: 150 },
  ]);
  assert.equal(standing.label, 'The chambers disagree');
  assert.equal(standing.steps[1]!.text, 'Passed 345 to 45');
});
test('a level Senate vote that passed was settled by the vice president', () => {
  assert.ok(tieBroken({ chamber: 'Senate', result: 'Bill Passed', yes: 50, no: 50 }));
  assert.ok(!tieBroken({ chamber: 'House', result: 'Failed', yes: 210, no: 210 }));
});
test('text escaped twice is read once', () => assert.equal(decode('CBO&amp;#039;s'), 'CBO\'s'));
test('the steps agree with the sentence when a chamber sets a measure aside or falls short', () => {
  const held = withActions('s', ['2026-07-14', 'Cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 52 - 46.'], ['2026-12-20', 'Upon reconsideration, cloture on the motion to proceed to the measure not invoked in Senate by Yea-Nay Vote. 56 - 42.']);
  assert.match(held.sentence, /December 20, 2026/);
  assert.equal(held.steps[1]!.text, 'Held up');
  const aside = withActions('hres', ['2026-12-09', 'On motion to table Agreed to by the Yeas and Nays: 232 - 149, 44 Present (Roll no. 344).']);
  assert.equal(aside.steps[1]!.state, 'stopped');
});

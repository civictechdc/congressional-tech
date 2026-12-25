import assert from 'node:assert/strict';
import { test } from 'node:test';
import { committeeTally, dayWithin, didPass, findings, isPassage, opening, ordinal, standingOf, voteQuestion, votesNeeded } from '../src/facts.ts';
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

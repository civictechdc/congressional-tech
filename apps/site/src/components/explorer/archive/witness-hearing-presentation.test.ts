import assert from 'node:assert/strict';
import test from 'node:test';
import {
  hearingDateText,
  hearingDocumentLabels,
  hearingRoleGroups,
  hearingStatementRoles,
  orderHearingRoles,
  statementRoleQualifiers,
} from './witness-hearing-presentation.ts';

test('renders the date in plain English and follows roster order without changing source data', () => {
  assert.equal(hearingDateText('2013-04-24'), 'April 24, 2013');
  assert.equal(hearingDateText('unknown'), 'unknown');
  const roles = [
    {id: 'second', appearance: {panel_order: 1, display_order: 19}},
    {id: 'first', appearance: {panel_order: 1, display_order: 18}},
    {id: 'third', appearance: {panel_order: 2, display_order: 1}},
    {id: 'unranked', appearance: {panel_order: null, display_order: null}},
  ];
  assert.deepEqual(orderHearingRoles(roles).map(({id}) => id), ['first', 'second', 'third', 'unranked']);
  assert.equal(roles[0].id, 'second');
});

test('uses plain submission labels while retaining names and same-kind variants', () => {
  assert.deepEqual(hearingDocumentLabels([
    {title:'Witness Statement',kindLabel:'Witness Statement',filename:'HHRG-119-AP23-Wstate-JonesS-20260915.pdf',kinds:['witness-statement']},
  ]), ['Read statement']);
  assert.deepEqual(hearingDocumentLabels([
    {title: 'Wstate.pdf', filename: 'Wstate.pdf', kinds: ['witness-statement']},
    {title: 'Bio.pdf', filename: 'Bio.pdf', kinds: ['witness-biography']},
    {title: 'TTF.pdf', filename: 'TTF.pdf', kinds: ['testimony-disclosure']},
    {title: 'Prepared remarks on the salmon treaty', filename: 'WstateB.pdf', kinds: ['witness-statement']},
    {title: 'Other material.pdf', filename: 'Other material.pdf', kinds: ['other']},
  ]), ['Read statement', 'Read biography', 'Read disclosure form', 'Prepared remarks on the salmon treaty', 'Other material.pdf']);
  assert.deepEqual(hearingDocumentLabels([
    {title: 'Statement-original.pdf', filename: 'Statement-original.pdf', kinds: ['witness-statement']},
    {title: 'Statement-revised.pdf', filename: 'Statement-revised.pdf', kinds: ['witness-statement']},
  ]), ['Statement-original.pdf', 'Statement-revised.pdf']);
});

test('qualifies ordinary statements with a distinct source role without changing titled or duplicate documents', () => {
  const qualifiers = statementRoleQualifiers(['Tribal Council Chairman and CEO', 'United States Commissioner']);
  assert.deepEqual(qualifiers, ['tribal', 'commissioner']);
  const filing = {title: 'Wstate.pdf', filename: 'Wstate.pdf', kinds: ['witness-statement']};
  assert.deepEqual(hearingDocumentLabels([filing], qualifiers[0]), ['Read tribal statement']);
  assert.deepEqual(hearingDocumentLabels([filing], qualifiers[1]), ['Read commissioner statement']);
  assert.deepEqual(hearingDocumentLabels([filing]), ['Read statement']);
  assert.deepEqual(statementRoleQualifiers(['Acting Commissioner', 'Former Commissioner']), [undefined, undefined]);
  assert.deepEqual(hearingDocumentLabels([
    {...filing, title: 'My published statement'},
    filing,
    {...filing, title: 'Revised.pdf', filename: 'Revised.pdf'},
  ], qualifiers[0]), ['My published statement', 'Wstate.pdf', 'Revised.pdf']);
});

test('distinguishes affiliations and panel statements while leaving repeated role rows neutral', () => {
  const president = {position: 'President', organization: 'National Congress of American Indians'};
  const delegate = {...president, on_behalf_of: 'Tribal Interior Budget Council'};
  const presidents = [president, delegate];
  const presidentGroups = hearingRoleGroups(presidents);
  assert.deepEqual(presidentGroups.colors, ['first', 'second']);
  assert.deepEqual(hearingStatementRoles(presidents, presidentGroups.identities, [true, true]), [
    {qualifier: undefined, preserveTitle: false}, {qualifier: 'tribal', preserveTitle: false},
  ]);

  const advisors = [
    {position: 'Senior Advisor', organization: 'Bureau of Reclamation', panel: 1},
    {position: ' senior  advisor ', organization: 'BUREAU OF RECLAMATION', panel: 2},
  ];
  const advisorGroups = hearingRoleGroups(advisors);
  assert.equal(advisorGroups.distinctCount, 1);
  assert.deepEqual(advisorGroups.colors, [undefined, undefined]);
  assert.deepEqual(hearingStatementRoles(advisors, advisorGroups.identities, [true, true]), [
    {qualifier: 'Panel 1', preserveTitle: false}, {qualifier: 'Panel 2', preserveTitle: false},
  ]);
  assert.deepEqual(hearingStatementRoles(advisors, advisorGroups.identities, [false, false]), []);
  const samePanel = [advisors[0], {...advisors[1], panel: 1}];
  const [statement] = hearingStatementRoles(samePanel, advisorGroups.identities, [true, true]);
  assert.deepEqual(hearingDocumentLabels(
    [{title: 'Wstate1.pdf', filename: 'Wstate1.pdf', kinds: ['witness-statement']}],
    statement.qualifier,
    statement.preserveTitle,
  ), ['Wstate1.pdf']);
});

test('distinguishes separate files that share the same original title', () => {
  const document = {title: 'Testimony.pdf', filename: 'Testimony.pdf', kinds: ['witness-statement']};
  assert.deepEqual(hearingDocumentLabels([document, document]), [
    'Testimony.pdf · file 1 of 2', 'Testimony.pdf · file 2 of 2',
  ]);
});

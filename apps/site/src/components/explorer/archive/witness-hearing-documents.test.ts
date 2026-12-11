import assert from 'node:assert/strict';
import test from 'node:test';
import {groupWitnessHearingDocuments} from './witness-hearing-documents.ts';

test('keeps role-specific witness documents under one hearing card and lists shared documents once', () => {
  const {hearings, otherDocuments} = groupWitnessHearingDocuments([
    {event_id: 100520, witness_key: 'tribal'},
    {event_id: '100520', witness_key: 'commissioner'},
    {event_id: '102898', witness_key: 'later'},
  ], [
    {list_row: 0, meeting_keys: ['100520'], witness_keys: ['tribal']},
    {list_row: 1, meeting_keys: ['100520'], witness_keys: ['commissioner']},
    {list_row: 2, meeting_keys: ['100520'], witness_keys: ['tribal', 'commissioner']},
    {list_row: 2, meeting_keys: ['100520'], witness_keys: ['tribal', 'commissioner']},
    {list_row: 3, meeting_keys: ['100520']},
    {list_row: 4, meeting_keys: ['102898'], witness_keys: ['tribal']},
  ]);
  assert.deepEqual(hearings.map(h => h.key), ['100520', '102898']);
  assert.deepEqual(hearings[0].roles.map(r => r.documents.map(d => d.list_row)), [[0], [1]]);
  assert.deepEqual(hearings[0].sharedDocuments.map(d => d.list_row), [2]);
  assert.deepEqual(hearings[0].hearingDocuments.map(d => d.list_row), [3]);
  assert.deepEqual(hearings[1].roles[0].documents, []);
  assert.deepEqual(otherDocuments.map(d => d.list_row), [4]);
});

test('requires a hearing match when legacy witness keys recur and retains other documents', () => {
  const {hearings, otherDocuments} = groupWitnessHearingDocuments([
    {event_id: 'a'},
    {package_id: 'CHRG-118hhrg100'},
    {event_id: 'b'},
  ], [
    {list_row: 0, meeting_keys: ['meeting:a'], witness_keys: ['legacy']},
    {list_row: 1, meeting_keys: ['package:CHRG-118hhrg100'], witness_keys: ['legacy']},
    {list_row: 2, witness_keys: ['legacy']},
    {list_row: 3, meeting_keys: ['a', 'b'], witness_keys: ['legacy']},
    {list_row: 4},
    {list_row: 5, meeting_keys: ['b'], witness_keys: ['another-witness']},
  ], 'legacy');
  assert.deepEqual(hearings.map(h => h.roles[0].documents.map(d => d.list_row)), [[0, 3], [1], [3]]);
  assert.deepEqual(otherDocuments.map(d => d.list_row), [2, 4, 5]);
});

test('uses a unique hearing source key when the document omits its hearing', () => {
  const {hearings, otherDocuments} = groupWitnessHearingDocuments([
    {event_id: 'a', witness_key: 'first'},
    {event_id: 'b', witness_key: 'later'},
    {witness_key: 'no-hearing'},
  ], [
    {list_row: 0, witness_keys: ['first']},
    {list_row: 1, witness_keys: ['no-hearing']},
  ]);
  assert.deepEqual(hearings[0].roles[0].documents.map(d => d.list_row), [0]);
  assert.deepEqual(otherDocuments.map(d => d.list_row), [1]);
});

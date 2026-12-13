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

test('uses exact unique witness evidence on a committee-page hearing with no indexed ID', () => {
  const {hearings, otherDocuments} = groupWitnessHearingDocuments([
    {occasion: 'page:contee', page_url: 'https://committee.example/hearing'},
  ], [
    {list_row: 274252, witness_keys: ['7e777d28535163cd'], meeting_keys: ['328765']},
  ], '7e777d28535163cd');
  assert.deepEqual(hearings[0].roles[0].documents.map(d => d.list_row), [274252]);
  assert.deepEqual(otherDocuments, []);
});

test('shows a reused biography at each source-listed hearing without inventing a role link', () => {
  const {hearings, otherDocuments} = groupWitnessHearingDocuments([
    {event_id: '114633', name: 'John Plumb', witness_key: '7b5b09754e4e2020'},
    {event_id: '115059', name: 'John Plumb', witness_key: '8478c66ac5f7368e'},
    {event_id: '115062', name: 'John Plumb', witness_key: 'e1ea56f3e4f3da43'},
  ], [
    {
      list_row: 189219, recorded_biography_name: 'john plumb',
      meeting_keys: ['114633', '115059', '115062'], witness_keys: ['8478c66ac5f7368e', 'e1ea56f3e4f3da43'],
    },
    {list_row: 189220, meeting_keys: ['114633'], witness_keys: ['unrelated-witness']},
  ]);
  assert.deepEqual(hearings.map(h => h.roles[0].documents.map(d => d.list_row)), [[], [189219], [189219]]);
  assert.deepEqual(hearings[0].hearingDocuments.map(d => d.list_row), [189219]);
  assert.deepEqual(otherDocuments.map(d => d.list_row), [189220]);
});

test('assigns a printed hearing to its listed hearings and keeps individual submissions with the role', () => {
  const {hearings} = groupWitnessHearingDocuments([
    {event_id: '115885', witness_key: 'record-a'},
    {event_id: '115893', witness_key: 'record-b'},
    {package_id: 'CHRG-118hhrg52397', witness_key: 'record-print'},
  ], [
    {
      list_row: 100124, filename: 'CHRG-118hhrg52397.pdf', document_kind: ['published-hearing'],
      meeting_keys: ['115885', '115893'], witness_keys: ['record-b', 'record-print'],
    },
    {list_row: 190701, document_kind: ['witness-statement'], meeting_keys: ['115893'], witness_keys: ['record-b']},
    {list_row: 100125, filename: 'CHRG-118hhrg52397.html', document_kind: ['published-hearing']},
  ]);
  assert.deepEqual(hearings.map(h => h.hearingDocuments.map(d => d.list_row)), [[100124], [100124], [100125]]);
  assert.deepEqual(hearings.map(h => h.roles[0].documents.map(d => d.list_row)), [[], [190701], []]);
});

test('uses the printed package for errata only when it identifies one hearing', () => {
  const {hearings, otherDocuments} = groupWitnessHearingDocuments([
    {package_id: 'CHRG-106hhrg59318', witness_key: 'mele'},
    {event_id: 'b', package_id: 'CHRG-106shrg98240', witness_key: 'other-a'},
    {event_id: 'c', package_id: 'CHRG-106shrg98240', witness_key: 'other-b'},
  ], [
    {list_row: 67758, filename: 'CHRG-106hhrg59318-err.htm', document_kind: ['published-hearing'], witness_keys: ['mele']},
    {list_row: 67759, filename: 'CHRG-106hhrg59318-err.pdf', document_kind: ['published-hearing'], witness_keys: ['mele']},
    {list_row: 67760, filename: 'CHRG-106hhrg593180-err.pdf', document_kind: ['published-hearing'], witness_keys: ['mele']},
    {list_row: 67761, filename: 'CHRG-106shrg98240-pt1-err.pdf', document_kind: ['published-hearing']},
    {list_row: 67762, filename: 'CHRG-106hhrg59318-err.pdf', document_kind: ['published-hearing'], meeting_keys: ['d']},
  ]);
  assert.deepEqual(hearings.map(h => h.hearingDocuments.map(d => d.list_row)), [[67758, 67759], [], []]);
  assert.deepEqual(otherDocuments.map(d => d.list_row), [67760, 67761, 67762]);
});

test('an explicit volume listing keeps the print without assigning the first sitting', () => {
  const {hearings} = groupWitnessHearingDocuments([
    {package_id:'CHRG-114hhrg98359',occasion:'package:CHRG-114hhrg98359',witness_key:'print'},
  ], [{list_row:1,filename:'CHRG-114hhrg98359.pdf',document_kind:['published-hearing'],meeting_keys:['104319']}]);
  assert.equal(hearings[0].indexedEvent,false);
  assert.deepEqual(hearings[0].hearingDocuments.map(d=>d.list_row),[1]);
});

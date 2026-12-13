import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createArchiveEntities} from './archive-entities.ts';
import {createWitnessDirectory} from './witness-directory.ts';

function createReader(options: {legacy?: boolean; failPeople?: boolean} = {}) {
  const records: Record<string, any[]> = {
    meetings: [
      {event_id: 1, congress: 118, chamber: 'House', committees: [{system_code: 'HSAG'}]},
      {
        event_id: 2,
        congress: 119,
        chamber: 'senate',
        committee_keys: ['ss01'],
        transcripts: [{package_id: 'chrg-senate'}],
      },
    ],
    people: [
      {person_key: 'jane', name: 'Jane Doe', name_variants: ['J. Doe']},
      {person_key: 'alex-1', name: 'Alex Smith'},
      {person_key: 'alex-2', name: 'Alex Smith'},
      {person_key: 'card-person', name: 'Witness Card'},
    ],
    witnesses: [
      {
        witness_key: 'j1',
        person_key: 'jane',
        name: 'Jane Doe',
        event_id: 1,
        rank: 'General',
        credentials: 'USAF',
        position: 'Director',
        organization: 'Grid Lab',
        list_rows: [0],
      },
      {
        witness_key: 'j2',
        person_key: 'jane',
        name: 'J. Doe',
        occasion: 'meeting:2',
        on_behalf_of: 'Public institutions',
        list_rows: [1],
      },
      {
        witness_key: 'j3',
        person_key: 'jane',
        name: 'J. Doe',
        package_id: 'CHRG-SENATE',
        position: 'Professor',
        list_rows: [1],
      },
      {
        witness_key: 'old',
        person_key: 'jane',
        superseded_by: 'j1',
        name: 'Superseded',
        occasion: 'meeting:3',
      },
      {witness_key: 'a1', person_key: 'alex-1', name: 'Alex Smith', occasion: 'meeting:1'},
      {witness_key: 'a2', person_key: 'alex-2', name: 'Alex Smith', occasion: 'meeting:1'},
      {witness_key: 'unresolved', person_key: 'missing', name: 'Alex Smith', occasion: 'meeting:1'},
      {witness_key: 'org', organization: 'Stated organization', occasion: 'meeting:1'},
      {
        witness_key: 'card',
        person_key: 'card-person',
        name: 'Witness Card',
        witness_type: 'directory_evidence',
        event_id: 1,
      },
      {
        witness_key: 'postponed',
        person_key: 'card-person',
        name: 'Witness Card',
        witness_type: 'postponed_listing',
        event_id: 1,
      },
      {
        witness_key: 'official',
        person_key: 'excluded',
        name: 'Official Member',
        witness_type: 'member_appearance',
        event_id: 1,
      },
    ],
  };
  if (options.legacy) delete records.people;
  const loads: string[] = [];
  const reader = createArchiveEntities({
    count: 2,
    files: new Map(Object.keys(records).map((name) => [name + '.parquet', {}])),
    columns: new Map(),
    value: () => null,
    row: () => ({}),
    entry: async () => null,
    resolve: async () => null,
    versions: async () => [],
    entity: async (name) => {
      loads.push(name);
      if (options.failPeople && name === 'people') {
        options.failPeople = false;
        throw Error('read failed');
      }
      return records[name] ?? [];
    },
    personRecord: async () => {
      throw Error('directory should not open a profile');
    },
  });
  return {
    list: (opts: Record<string, unknown> = {}) => reader.listEntities('witness_directory', opts),
    loads,
  };
}

test('the witness directory groups by current published person, preserves individual records and zero-hearing evidence', async () => {
  const {list, loads} = createReader();
  const all = await list();
  assert.equal(all.mode, 'people');
  assert.equal(all.total, 6);
  const jane = all.rows.find((r) => r.key === 'jane');
  assert.equal(jane.kind, 'person');
  assert.deepEqual([jane.hearing_count, jane.document_count], [2, 2]);
  assert.equal(all.rows.find((r) => r.key === 'card-person').hearing_count, 0);
  assert.deepEqual(
    (await list({q: 'Alex Smith'})).rows.map((r) => [r.kind, r.key]),
    [
      ['person', 'alex-1'],
      ['person', 'alex-2'],
      ['witness', 'unresolved'],
    ],
  );
  assert.equal((await list({q: 'Stated organization'})).rows[0].key, 'org');
  assert.equal((await list({q: 'Official Member'})).total, 0);
  assert.equal((await list({q: 'Superseded'})).total, 0);
  const sliced = await list({offset: 3, limit: 2});
  assert.equal(sliced.next, 5);
  assert.deepEqual(sliced.rows, all.rows.slice(3, 5));
  assert.deepEqual(loads.sort(), ['meetings', 'people', 'witnesses']);
});

test('directory search scopes all filters and counts to the same appearance', async () => {
  const {list} = createReader();
  for (const text of [
    'USAF',
    'General Jane Doe',
    'Grid Lab',
    'Director',
    'Public institutions',
    'Professor',
    'J. Doe',
  ]) {
    assert.deepEqual(
      (await list({q: text})).rows.map((r) => r.key),
      ['jane'],
    );
  }
  assert.equal((await list({q: 'J. Doe', congress: 119, chamber: 'House', committee: 'HSAG'})).total, 0);
  assert.equal((await list({q: 'J. Doe', congress: 118, chamber: 'senate', committee: 'SS01'})).total, 0);
  const filtered = await list({q: 'J. Doe', congress: 119, chamber: 'senate', committee: 'SS01'});
  assert.deepEqual(
    filtered.rows.map((r) => [r.key, r.hearing_count, r.document_count]),
    [['jane', 1, 1]],
  );
  assert.equal((await list({q: 'Director', congress: 119})).total, 0);
});

test('a missing people table uses witness records; a declared unreadable table retries', async () => {
  const legacy = await createReader({legacy: true}).list({q: 'Alex Smith'});
  assert.equal(legacy.mode, 'records');
  assert.deepEqual(
    legacy.rows.map((r) => [r.kind, r.key]),
    [
      ['witness', 'a1'],
      ['witness', 'a2'],
      ['witness', 'unresolved'],
    ],
  );
  const {list} = createReader({failPeople: true});
  await assert.rejects(list(), /read failed/);
  assert.equal((await list()).mode, 'people');
});

test('counts only witness-linked documents and scopes older multi-appearance records', () => {
  const rows = createWitnessDirectory(
    [
      {
        witness_key: 'w1',
        person_key: 'p',
        name: 'Ada Smith',
        package_id: 'book',
        list_rows: [1],
        appearances: [
          {occasion: 'meeting:1', congress: 118, position: 'Professor', list_rows: [2]},
          {occasion: 'meeting:2', congress: 119, position: 'Dean', list_rows: [3]},
        ],
      },
    ],
    [{person_key: 'p', name: 'Ada Smith'}],
    [],
    {
      mode: 'people',
      documentRows: () => [4],
      packageSummary: () => ({event_id: null, congress: null, list_rows: [1, 2, 3, 4, 5, 6]}),
    },
  );
  const query = {text: '', congress: null, chamber: null, committee: null};
  assert.equal(rows.page(query, 0, 10).rows[0].document_count, 4);
  assert.equal(rows.page({...query, congress: 119}, 0, 10).rows[0].document_count, 1);
  assert.equal(rows.page({...query, congress: 118, text: 'dean'}, 0, 10).total, 0);
});

test('listed hearings preserve publisher occasions and distinguish unconfirmed listings from explicit non-appearances', () => {
  const rows = createWitnessDirectory(
    [
      {witness_key: 'meeting', person_key: 'p', occasion: 'meeting:1', event_id: 1},
      {witness_key: 'print', person_key: 'p', occasion: 'package:one', package_id: 'one'},
      {witness_key: 'pending', person_key: 'p', occasion: 'meeting:2', event_id: 2},
      {
        witness_key: 'explicit',
        person_key: 'p',
        witness_type: 'postponed_listing',
        occasion: 'meeting:3',
        event_id: 3,
      },
    ],
    [{person_key: 'p', name: 'Witness'}],
    [
      {
        event_id: 1,
        outcome: 'held',
        publisher_status: 'Postponed',
        chamber: 'house',
        transcripts: [{package_id: 'one'}],
      },
      {event_id: 2, outcome: 'unknown', publisher_status: 'Postponed', chamber: 'senate'},
      {event_id: 3, outcome: 'unknown', publisher_status: 'Postponed', chamber: 'senate'},
    ],
    {mode: 'people', documentRows: () => [], packageSummary: () => undefined},
  );
  const query = {text: '', congress: null, chamber: null, committee: null};
  assert.equal(rows.page(query, 0, 10).rows[0].hearing_count, 3);
  assert.equal(rows.page({...query, chamber: 'house'}, 0, 10).rows[0].hearing_count, 2);
  assert.equal(rows.page({...query, chamber: 'senate'}, 0, 10).rows[0].hearing_count, 1);
});

test('resolves a witness document to its meeting and retains only the scope shared across candidate meetings', () => {
  const rows = createWitnessDirectory(
    [
      {witness_key: 'page', name: 'Witness on a Senate page', occasion: 'page:1'},
      {
        witness_key: 'print',
        name: 'Witness in a shared print',
        occasion: 'package:joint-print',
        package_id: 'joint-print',
      },
    ],
    [],
    [
      {event_id: 1, congress: 117, chamber: 'senate', committee_keys: ['sscm34']},
      {
        event_id: 2,
        congress: 117,
        chamber: 'house',
        committee_keys: ['hs01'],
        transcripts: [{package_id: 'joint-print'}],
      },
      {
        event_id: 3,
        congress: 117,
        chamber: 'house',
        committee_keys: ['hs02'],
        transcripts: [{package_id: 'joint-print'}],
      },
    ],
    {
      mode: 'records',
      documentRows: (key) => (key === 'page' ? [5] : []),
      documentScope: () => ({events: ['1'], committee_keys: ['sscm34', 'sscm00']}),
      packageSummary: () => undefined,
    },
  );
  const query = {text: '', congress: 117, chamber: 'senate', committee: 'sscm00'};
  assert.deepEqual(
    rows.page(query, 0, 10).rows.map((r) => r.key),
    ['page'],
  );
  assert.deepEqual(
    rows.page({...query, chamber: 'house', committee: null}, 0, 10).rows.map((r) => r.key),
    ['print'],
  );
  assert.equal(rows.page({...query, chamber: 'house', committee: 'hs01'}, 0, 10).total, 0);
});

test('record-wide legacy scope and role do not override or fill another appearance', () => {
  const rows = createWitnessDirectory(
    [
      {
        witness_key: 'w',
        name: 'Jane Doe',
        congress: 118,
        chamber: 'house',
        organization: 'Grid Lab',
        on_behalf_of: 'Trade council',
        appearances: [{event_id: 1, organization: 'Grid Lab', on_behalf_of: 'Trade council'}, {event_id: 2}],
      },
    ],
    [],
    [
      {event_id: 1, congress: 118, chamber: 'house'},
      {event_id: 2, congress: 119, chamber: 'senate'},
    ],
    {mode: 'records', documentRows: () => [], packageSummary: () => undefined},
  );
  const query = {text: '', congress: 118, chamber: 'house', committee: null};
  assert.equal(rows.page(query, 0, 10).rows[0].hearing_count, 1);
  const later = {...query, congress: 119, chamber: 'senate'};
  assert.equal(rows.page(later, 0, 10).rows[0].hearing_count, 1);
  assert.deepEqual(rows.page(later, 0, 10).rows[0].organizations, []);
  assert.equal(rows.page({...later, text: 'trade council'}, 0, 10).total, 0);
});

test('contradictory document metadata cannot manufacture an appearance scope or attach unrelated documents', () => {
  const meetings = [
    {event_id: '1', chamber: 'house', congress: 118, committee_keys: ['hsag00'], package_id: 'joint'},
    {event_id: '2', chamber: 'house', congress: 118, committee_keys: ['hsag00'], package_id: 'joint'},
    {event_id: '3', chamber: 'senate', congress: 119, committee_keys: ['sscm00']},
  ];
  const directory = createWitnessDirectory(
    [
      {witness_key: 'single', name: 'Single', occasion: 'meeting:1', event_id: '1'},
      {witness_key: 'shared', name: 'Shared', occasion: 'package:joint', package_id: 'joint'},
    ],
    [],
    meetings,
    {
      mode: 'records',
      documentRows: (key) => (key === 'single' ? [0, 1] : [2]),
      documentScope: (row) => ({
        events: [row === 2 ? '3' : '1'],
        chamber: row === 0 ? 'house' : 'senate',
        congress: row === 0 ? 118 : 119,
        committee_keys: row === 0 ? ['hsag00', 'hsag01'] : ['sscm00'],
      }),
      packageSummary: () => undefined,
    },
  );
  const query = {text: 'single', chamber: 'house', congress: 118, committee: 'sscm00'};
  assert.equal(directory.page(query, 0, 10).total, 0);
  const aligned = directory.page({...query, committee: 'hsag01'}, 0, 10).rows;
  assert.deepEqual(
    aligned.map((row) => [row.key, row.document_count]),
    [['single', 1]],
  );
  assert.equal(directory.page({...query, text: 'shared', committee: 'hsag00'}, 0, 10).total, 0);
  const unfiltered = {text: '', chamber: null, congress: null, committee: null};
  assert.deepEqual(
    directory.page(unfiltered, 0, 10).rows.map((row) => [row.key, row.document_count]),
    [
      ['single', 2],
      ['shared', 1],
    ],
  );
});

test('personal names match unaccented spellings and optional middle initials without joining people or scopes', () => {
  const directory = createWitnessDirectory(
    [
      {
        witness_key: 'm1',
        person_key: 'm',
        name: 'Glenn M. Hackbarth',
        occasion: 'meeting:1',
        congress: 118,
        organization: 'Café Ágora',
        position: 'Président',
      },
      {
        witness_key: 'm2',
        person_key: 'm',
        name: 'Glenn M. Hackbarth',
        occasion: 'meeting:2',
        congress: 119,
        organization: 'Commission',
      },
      {witness_key: 'r1', person_key: 'r', name: 'Glenn R. Hackbarth', occasion: 'meeting:1', congress: 118},
      {witness_key: 'landry', name: 'Landry Signé', occasion: 'meeting:1'},
      {witness_key: 'org', display_name: 'Café Ágora', organization: 'Café Ágora', occasion: 'meeting:1'},
      {
        witness_key: 'legacy',
        display_name: 'Álvaro J. Díaz',
        organization: 'Commission',
        occasion: 'meeting:1',
      },
    ],
    [
      {person_key: 'm', name: 'Chairman Glenn M. Hackbarth', name_variants: ['Chairman Glenn M. Hackbarth']},
      {person_key: 'r', name: 'Glenn R. Hackbarth'},
    ],
    [],
    {mode: 'people', documentRows: () => [], packageSummary: () => undefined},
  );
  const search = (text: string, congress: number | null = null) =>
    directory.page({text, congress, chamber: null, committee: null}, 0, 20).rows;
  assert.deepEqual(
    search('glenn hackbarth').map((row) => row.key),
    ['m', 'r'],
  );
  for (const query of ['glenn m hackbarth', 'glenn m. hackbarth']) {
    assert.deepEqual(
      search(query).map((row) => row.key),
      ['m'],
    );
  }
  assert.deepEqual(search('glenn t. hackbarth'), []);
  assert.deepEqual(
    search('glenn hackbarth', 119).map((row) => [row.key, row.hearing_count, row.organizations]),
    [['m', 1, ['Commission']]],
  );
  assert.deepEqual(
    search('landry signe').map((row) => [row.kind, row.key, row.label]),
    [['witness', 'landry', 'Landry Signé']],
  );
  assert.deepEqual(
    search('signe\u0301').map((row) => row.key),
    ['landry'],
  );
  assert.deepEqual(
    search('alvaro diaz').map((row) => row.key),
    ['legacy'],
  );
  assert.deepEqual(search('cafe agora'), []);
  assert.deepEqual(search('president'), []);
  assert.deepEqual(new Set(search('café ágora').map((row) => row.key)), new Set(['m', 'org']));
  assert.deepEqual(search('café ágora', 119), []);
});

test('omitting an initial matches only the full surname, while original spellings retain substring search', () => {
  const directory = createWitnessDirectory(
    [
      {witness_key: 'roy', name: 'James D. Roy'},
      {witness_key: 'royston', name: 'James D. Royston'},
      {witness_key: 'long', name: 'James Daniel Roy'},
    ],
    [],
    [],
    {mode: 'records', documentRows: () => [], packageSummary: () => undefined},
  );
  const keys = (text: string) =>
    directory.page({text, chamber: null, congress: null, committee: null}, 0, 20).rows.map((row) => row.key);
  assert.deepEqual(keys('james roy'), ['roy']);
  assert.deepEqual(keys('james d. roy'), ['roy', 'royston']);
  assert.deepEqual(keys('james d roy'), ['roy']);
});

test('normalized name matching respects word boundaries, personal name fields and Latin initials', () => {
  const directory = createWitnessDirectory(
    [
      {witness_key: 'ha', name: 'Christine Hà'},
      {witness_key: 'harada', name: 'Christine Harada'},
      {witness_key: 'initial', name: 'Glenn M. Hackbarth'},
      {witness_key: 'middle', name: 'Glenn Marie Hackbarth'},
      {witness_key: 'tim', name: 'Tim Hackbarth'},
      {witness_key: 'org', display_name: 'Café Ágora'.normalize('NFD'), organization: 'Café Ágora'},
      {witness_key: 'han', name: '王 小 明'},
    ],
    [],
    [],
    {mode: 'records', documentRows: () => [], packageSummary: () => undefined},
  );
  const keys = (text: string) =>
    directory.page({text, chamber: null, congress: null, committee: null}, 0, 20).rows.map((row) => row.key);
  assert.deepEqual(keys('christine hà'), ['ha']);
  assert.deepEqual(new Set(keys('christine ha')), new Set(['ha', 'harada']));
  assert.deepEqual(keys('hà'), ['ha']);
  assert.deepEqual(keys('glenn m.'), ['initial']);
  assert.deepEqual(keys('m. hackbarth'), ['initial']);
  assert.deepEqual(keys('cafe agora'), []);
  assert.deepEqual(keys('王 明'), []);
});

test('counts both committee rosters once per joint sitting without losing their evidence',()=>{
  const rows=createWitnessDirectory([
    {witness_key:'a',person_key:'sample',event_id:1,list_rows:[1]},
    {witness_key:'b',person_key:'sample',event_id:2,list_rows:[2]},
    {witness_key:'c',person_key:'sample',event_id:3,list_rows:[3]},
    {witness_key:'d',person_key:'sample',event_id:4,witness_type:'written_statement'},
  ],[{person_key:'sample',name:'A Witness',hearing_count:2}],undefined,{
    mode:'people',documentRows:()=>[],packageSummary:()=>undefined,
  });
  const query={text:'',committee:null,chamber:null,congress:null};
  assert.equal(rows.needsMeetings(query),true);
  rows.applyMeetingScopes([1,2,3].map(event_id=>({event_id,committee_keys:['c'+event_id],
    meeting_date:event_id===3?'2024-03-11':'2024-03-10',transcripts:[{source:'printed_hearing',package_id:'CHRG-118jhrg1'}]})));
  const [result]=rows.page(query,0,10).rows;
  assert.equal(result.hearing_count,2);
  assert.equal(result.document_count,3);
  assert.equal(rows.page({...query,committee:'c2'},0,10).rows[0].hearing_count,1);
});

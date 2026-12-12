import test from 'node:test';
import assert from 'node:assert/strict';
import {appearanceListings, organizationHearings} from './organization-hearings.ts';

test('organization cards keep the individual sources and link documents once per hearing',()=>{
  const listing = {witness_name:'Alex Li',position:'Director',field:'organization',raw_text:'Budget Office',event_id:123};
  const appearances = [
    {...listing,witness_key:'a',list_rows:[3,4]},
    {...listing,witness_key:'b',list_rows:[4]},
    {...listing,witness_key:'c',list_rows:[5],field:'on_behalf_of'},
    {...listing,witness_key:'d',event_id:456,list_rows:[]},
  ];
  const documents = [3,4,5,6].map(list_row=>({list_row}));
  const {hearings,otherDocuments}=organizationHearings(appearances, documents);
  assert.equal(hearings.length,2);
  assert.deepEqual([...hearings[0].documents],[3,4,5]);
  assert.deepEqual(appearanceListings(hearings[0].appearances).map(group=>group.map(a=>a.witness_key)),[['a','b'],['c']]);
  assert.deepEqual(otherDocuments,[{list_row:6}]);
});

test('same-title occurrences need a shared event or unique hearing print to group',()=>{
  const a={title:'Budget hearing',meeting_date:'2026-04-01'};
  const publications=[1,2].map(list_row=>({list_row,document_kind:['published-hearing'],filename:'CHRG-119shrg0000'+list_row+'.pdf'}));
  const {hearings}=organizationHearings([
    {...a,witness_key:'a',list_rows:[1]}, {...a,witness_key:'b',list_rows:[1]},
    {...a,witness_key:'c',list_rows:[1,2]}, {...a,witness_key:'d',list_rows:[2]},
    a,a,
  ],publications);
  assert.deepEqual(hearings.map(h=>h.appearances.length),[2,1,1,1,1]);
});

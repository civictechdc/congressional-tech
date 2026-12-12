import test from 'node:test';
import assert from 'node:assert/strict';
import {profileRoles} from './profile-roles.ts';
import {committeePageLabel} from './witness-hearing-presentation.ts';
import {appearanceListings, organizationHearings} from './organization-hearings.ts';

test('organization cards keep the individual sources and link documents once per hearing',()=>{
  const listing = {person_key:'same-person',witness_name:'Alex Li',position:'Director',field:'organization',raw_text:'Budget Office',event_id:123};
  const appearances = [
    {...listing,witness_key:'a',list_rows:[3,4]},
    {...listing,witness_key:'b',list_rows:[4]},
    {...listing,witness_key:'c',list_rows:[5],field:'on_behalf_of',person_key:'different-person'},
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

test('one resolved person has one link across changed labels, retaining every listing and role',()=>{
  const rows=[
    {person_key:'a',witness_key:'1',witness_name:'A. Li',position:'Counsel'},
    {person_key:'a',witness_key:'2',witness_name:'Alex Li',position:'Director'},
    {person_key:'b',witness_key:'3',witness_name:'Alex Li',position:'Director'},
    {witness_key:'4',witness_name:'Alex Li',position:'Director'},
    {witness_key:'5',witness_name:'Alex Li',position:'Director'},
  ];
  assert.deepEqual(appearanceListings(rows).map(group=>group.map(a=>a.witness_key)),[['1','2'],['3'],['4'],['5']]);
});

test('committee-page evidence groups only matching URLs and offers an informative label',()=>{
  const page_url='https://www.banking.senate.gov/hearings/housing-finance-reform';
  const {hearings}=organizationHearings([
    {page_url,witness_key:'1'}, {page_url,witness_key:'2'}, {page_url:page_url+'-update',witness_key:'3'},
    {page_url:'invalid',witness_key:'4'}, {page_url:'invalid',witness_key:'5'},
  ],[]);
  assert.deepEqual(hearings.map(h=>h.appearances.length),[2,1,1,1]);
  assert.equal(committeePageLabel(page_url),'Housing finance reform');
  assert.equal(committeePageLabel('invalid'),'Open committee hearing page');
});

test('consistent role labels keep distinct offices and leave source spellings intact',()=>{
  const source = ['president','Presient','President','Vice President'];
  assert.deepEqual(profileRoles(source),['President','Vice President']);
  assert.equal(source[1],'Presient');
});

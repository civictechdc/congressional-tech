import assert from 'node:assert/strict';
import {test} from 'node:test';
import {hearingTimeline,publications} from './hearing-timeline.ts';
import {groupWitnessHearingDocuments} from './witness-hearing-documents.ts';
import {organizationHearings} from './organization-hearings.ts';

const package_id='CHRG-118hhrg12345';
const print={list_row:0,filename:package_id+'.pdf',document_kind:['published-hearing'],meeting_keys:['7']};
const meeting={title:'Budget',event_id:'7',meeting_date:'2023-04-01'};

test('one timeline joins only explicit events before paging and keeps independent material',()=>{
  const other={...meeting,event_id:'8'};
  const rows=Array.from({length:35},(_,i)=>({...meeting,event_id:String(i)}));
  const result=hearingTimeline([...rows,meeting],[
    print,{...print,list_row:1,filename:package_id+'-err.htm',meeting_keys:[]},
    {list_row:2,meeting_keys:['8','8']},{list_row:3},print,
  ],[other,{...meeting,event_id:'100'}]);
  assert.equal(result.hearings.length,36);
  const card=result.hearings.find(c=>c.event==='7')!;
  assert.equal(card.viaDocument,false);
  assert.deepEqual(publications(card.documents,[{package_id,list_row:0}]).map(g=>g.copies.map(d=>d.list_row)),[[0,1]]);
  assert.deepEqual(result.hearings.find(c=>c.event==='8')!.documents.map(d=>d.list_row),[2]);
  assert.equal(result.hearings.find(c=>c.event==='100')!.viaDocument,true);
  assert.deepEqual(result.otherDocuments,[{list_row:3}]);
});

test('witness and organization views join an unambiguous print without assigning a multi-day appearance',()=>{
  const appearances=[{package_id,witness_key:'p'},{...meeting,witness_key:'a'}];
  for (const group of [groupWitnessHearingDocuments,organizationHearings]) {
    assert.equal(group(appearances,[print]).hearings.length,1);
    const multi={...print,meeting_keys:['7','8']};
    assert.equal(group(appearances,[multi]).hearings.length,2);
    assert.equal(group([...appearances,{...meeting,event_id:'8'}],[multi]).hearings.length,3);
  }
});

test('joint appearances share one session across profiles, keeping both sets of documents',()=>{
  const materials={cohosts:['7','8']};
  const appearances=[{...meeting,materials,witness_key:'a'},{...meeting,materials,event_id:'8',witness_key:'b'}];
  const files=[{...print,meeting_keys:['7','8']},{list_row:2,meeting_keys:['7'],witness_keys:['a']},
    {list_row:3,meeting_keys:['8'],witness_keys:['b']}];
  const timeline=hearingTimeline(appearances,files);
  assert.equal(timeline.hearings.length,1);
  assert.deepEqual(timeline.hearings[0].documents.map(d=>d.list_row),[0,2,3]);
  const witnesses=groupWitnessHearingDocuments(appearances,files);
  assert.equal(witnesses.hearings.length,1);
  assert.deepEqual(witnesses.hearings[0].roles.map(r=>r.documents.map(d=>d.list_row)),[[2],[3]]);
  assert.equal(witnesses.hearings[0].hearingDocuments.length,1);
  const organizations=organizationHearings(appearances,files);
  assert.equal(organizations.hearings.length,1);
  assert.deepEqual([...organizations.hearings[0].documents],[0,2,3]);
});

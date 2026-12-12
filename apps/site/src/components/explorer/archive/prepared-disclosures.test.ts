import assert from 'node:assert/strict';
import {test} from 'node:test';
import {preparedDisclosureProfile} from './prepared-disclosures.ts';
import {disclosureWitnessKeys,indexWitnessProfiles,selectWitnessProfile,type WitnessProfilesPointer} from './witness-profiles-lookup.ts';

const signal=new AbortController().signal;
const meta={available:true,releaseId:'public1',publishedAt:'2026-12-09',grants:0,career:0};
const grant=(claim_id:string,witness_key:string)=>({audience:'public',claim_id,witness_key,body_sha:'88'.repeat(32),evidence_quote:'The published quote.',amount_usd:100});
const index=indexWitnessProfiles({release_id:meta.releaseId,published_at_utc:meta.publishedAt} as WitnessProfilesPointer,
  [grant('shared','a'),{...grant('shared','b'),amount_usd:800},grant('other','b'),{...grant('private','a'),audience:'private'}],[]);

test('uses the declared keys and retains first matching claim ID across appearances',()=>{
  const record={witness_key:'A',witness_keys:['B','A'],appearances:[{witness_key:'a'},{witness_key:'B'}]};
  assert.deepEqual(disclosureWitnessKeys('witness',record),['a','b']);
  assert.deepEqual(disclosureWitnessKeys('person',record),['b','a']);
  const result=selectWitnessProfile(index,disclosureWitnessKeys('person',record));
  assert.deepEqual(result.grants.map(g=>g.claim_id).sort(),['other','shared']);
  assert.equal(result.grants.find(g=>g.claim_id==='shared')?.amount_usd,800);
});

test('a verified empty disclosure answer makes no request; unavailable, missing and wrong-release records are errors',async()=>{
  const never=async()=>{throw new Error('unexpected read');};
  assert.deepEqual((await preparedDisclosureProfile(meta,['a'],signal,never)).grants,[]);
  await assert.rejects(preparedDisclosureProfile({...meta,available:false},['a'],signal,never),/unavailable/);
  await assert.rejects(preparedDisclosureProfile({...meta,grants:1},['a'],signal,never),/missing/);
  const rows=selectWitnessProfile(index,['a']);
  const summary={...meta,grants:1,ref:['42'.repeat(32),50] as const};
  const blob={...rows,sources:{},organizationBadges:{}};
  assert.deepEqual((await preparedDisclosureProfile(summary,['a'],signal,async()=>blob)).grants,rows.grants);
  await assert.rejects(preparedDisclosureProfile(summary,['b'],signal,async()=>blob),/differs/);
  await assert.rejects(preparedDisclosureProfile(summary,['a'],signal,async()=>({...blob,releaseId:'different'})),/differs/);
  await assert.rejects(preparedDisclosureProfile(summary,['a'],signal,async()=>{throw Error('failed verification')}),/verification/);
});

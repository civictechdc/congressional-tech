import assert from 'node:assert/strict';
import {test} from 'node:test';
import {preparedDisclosureProfile} from './prepared-disclosures.ts';
import {disclosureWitnessKeys,indexWitnessProfiles,selectWitnessProfile,type WitnessProfilesPointer} from './witness-profiles-lookup.ts';

const signal=new AbortController().signal;
const meta={status:'verified' as const,available:true,releaseId:'public1',publishedAt:'2026-12-09',grants:0,career:0};
const grant=(claim_id:string,witness_key:string)=>({audience:'public',claim_id,witness_key,body_sha:'88'.repeat(32),evidence_quote:'The published quote.',amount_usd:100});
const index=indexWitnessProfiles({release_id:meta.releaseId,published_at_utc:meta.publishedAt} as WitnessProfilesPointer,
  [grant('shared','a'),{...grant('shared','b'),amount_usd:800},grant('other','b'),{...grant('private','a'),audience:'private'}],[]);

test('uses the declared keys and retains first matching claim ID across appearances',()=>{
  const record={witness_key:'A',witness_keys:['B','A'],appearances:[{witness_key:'a'},{witness_key:'B'}]};
  assert.deepEqual(disclosureWitnessKeys('witness',record),['a']);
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
  const summary={...meta,scopeHash:'41'.repeat(32),grants:1,ref:['42'.repeat(32),50] as const};
  const source={witnessKeys:['a'],link_key:'11'.repeat(8),list_row:1};
  const blob={...rows,scopeHash:summary.scopeHash,sources:{['88'.repeat(32)]:source},organizationBadges:{}};
  for (const invalid of [{sources:{}},{sources:{['88'.repeat(32)]:{...source,witnessKeys:['a','b']}}},
    {grants:[{...rows.grants[0],claim_id:''}]},{grants:[{...rows.grants[0],witness_key:'b'}]}])
    await assert.rejects(preparedDisclosureProfile(summary,['a'],signal,async()=>({...blob,...invalid})),/source/);
  await assert.rejects(preparedDisclosureProfile({...summary,status:'held'},['a'],signal,never),/unavailable/);
  await assert.rejects(preparedDisclosureProfile(summary,['a'],signal,async()=>({...blob,scopeHash:'42'.repeat(32)})),/differs/);
  assert.deepEqual((await preparedDisclosureProfile(summary,['a'],signal,async()=>blob)).grants,rows.grants);
  await assert.rejects(preparedDisclosureProfile(summary,['b'],signal,async()=>blob),/differs/);
  await assert.rejects(preparedDisclosureProfile(summary,['a'],signal,async()=>({...blob,releaseId:'different'})),/differs/);
  await assert.rejects(preparedDisclosureProfile(summary,['a'],signal,async()=>{throw Error('failed verification')}),/verification/);
});

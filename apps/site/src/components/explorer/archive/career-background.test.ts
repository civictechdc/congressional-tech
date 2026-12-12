import test from 'node:test';
import assert from 'node:assert/strict';
import {careerBackground} from './career-background.ts';
import type {WitnessCareerClaim} from './witness-profiles-lookup.ts';

const record: WitnessCareerClaim = {
  claim_id:'claim-a', witness_key:'person-a', body_sha:'a'.repeat(64), claim_type:'employment',
  organization:'Bonneville Power Administration', normalized_organization:null, parent_body:null, normalized_parent_body:null,
  role:'Director', degree_level:null, field_of_study:null, start_year:2015, end_year:2019, date_scope:'role_exact',
  as_of_date:'2020-01-01', evidence_quote:'Director of the program, 2015 to 2019.', byte_start:10, byte_end:46,
  on_ocr_page:false, ocr_repaired:false, attachment_status:'accepted_at_appearance', spicyentities_org_id:'org:bonneville',
};

test('same organization and role display once with distinct evidence, date accounts and role types retained',()=>{
  const alternate = {...record, claim_id:'claim-b', body_sha:'b'.repeat(64), parent_body:'U.S. Department of Energy'};
  const claims = [record,alternate,{...alternate,claim_id:'claim-c',end_year:2020},
    {...alternate,claim_id:'claim-d',role:'Deputy',end_year:null},
    {...alternate,claim_id:'claim-e',claim_type:'fiduciary'}];
  const groups=careerBackground(claims);
  assert.equal(groups.length,2);
  assert.deepEqual(groups[0].claims,claims.slice(0,4));
  assert.deepEqual([...groups[0].roles.values()].map(r=>r.period),['2015–2019','2015–2020','From 2015 (reported 2020-01-01)']);
  assert.equal(groups[1].claims[0].claim_id,'claim-e');
});

test('unresolved organization names stay scoped to the source, witness and parent',()=>{
  const a={...record,spicyentities_org_id:null};
  const groups=careerBackground([a,{...a,claim_id:'b',role:'Secretary',date_scope:'entry_span'},
    {...a,claim_id:'c',body_sha:'b'.repeat(64)},{...a,claim_id:'d',witness_key:'person-b'},
    {...a,claim_id:'e',parent_body:'Different parent'}]);
  assert.equal(groups.length,4);
  assert.equal(groups[0].claims.length,2);
  assert([...groups[0].roles.values()].some(r=>r.period==='Organization entry dates: 2015–2019'));
});


test('subsidiaries keep their disclosed names even when both resolve to the same registry record',()=>{
  const trust={...record,claim_type:'fiduciary',spicyentities_org_id:'org:5a0fb3c43591e679',
    organization:'WisdomTree Digital Trust',normalized_organization:'WisdomTree, Inc.',parent_body:'WisdomTree, Inc.'};
  const groups=careerBackground([trust,{...trust,claim_id:'claim-b',organization:'WisdomTree Digital Trust Company, LLC'}]);
  assert.deepEqual(groups.map(group=>group.label),[
    'WisdomTree, Inc. — WisdomTree Digital Trust','WisdomTree, Inc. — WisdomTree Digital Trust Company, LLC'
  ]);
});

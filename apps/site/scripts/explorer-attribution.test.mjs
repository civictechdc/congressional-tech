// Run after uv sync --frozen, npm --prefix apps/site ci. Tiny, locally generated
// Parquet fixtures exercise the actual reader, SQLite index and publication path.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtemp, readFile, rm, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {sha256} from './explorer-archive-inputs.mjs';
import {readAttribution} from './explorer-attribution.mjs';
import {memberLinks} from './member-hearing-context.mjs';
import {openIdentity} from './explorer-identity.mjs';
import {openDisclosures} from './explorer-disclosures.mjs';
import {verifiedWitnessMember} from '../src/components/explorer/reader/witness-labels.ts';
import {preparedDisclosureProfile} from '../src/components/explorer/archive/prepared-disclosures.ts';
import {DEFAULT_WITNESS_PROFILES_URL} from '../src/components/explorer/archive/witness-profiles-lookup.ts';

const key = n=>n.toString(16).padStart(16,'0');
const entityId='person:shared', heldId='person:held', org='org:one';
const sets={a:[key(1)],b:Array.from({length:61},(_,i)=>key(i+2)),c:[key(63)],d:[key(64)],
  held:[65,66,67,68,69,70].map(key)};
function person(person_key) {return {person_key,witness_keys:sets[person_key],name:person_key};}
const witnesses={},profiles={},evidence=new Map();
for(const [personKey,witnessKeys] of Object.entries(sets)){
  const common = personKey==='held' ? {status:'held',entityId:null} : {status:'verified',entityId};
  profiles[personKey]={...common,witnessKeys,shared:true};
  for (const witnessKey of witnessKeys) {
    witnesses[witnessKey] = {...common,personKey};
    evidence.set(witnessKey,{personKey,witnessKey,name:personKey,title:personKey.repeat(['c','d'].includes(personKey)?2048:1)});
  }
}
async function fixture(t) {
  const dir=await mkdtemp(join(tmpdir(),'explorer-attribution-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  async function json(name,data) {
    const bytes=JSON.stringify(data);
    await writeFile(join(dir,name),bytes);
    return sha256(bytes);
  }
  const relationships = Object.keys(witnesses).map((key,i)=>({
    audience:'publishable',relationship_key:key,relationship_type:'testified_representing',
    subject_system:'ct_witness_appearance',subject_identifier:key,subject_entity_id:i===69?heldId:entityId,object_entity_id:org,
  }));
  relationships.push({...relationships[0],relationship_key:'outside',relationship_type:'former_official_of'},
    {...relationships[0],relationship_key:'denied',subject_entity_id:heldId,relationship_type:'former_official_of'});
  const claims=[65,66,67].map(i=>({audience:'public',claim_id:'claim'+i,witness_key:key(i),body_sha:key(i).repeat(4),
    evidence_quote:'source',attachment_status:'accepted_at_appearance',funding_source:'Funder'}));
  const tables={
    entities:[{entity_id:entityId,entity_kind:'person',canonical_name:'Other name'},
      {entity_id:org,entity_kind:'organization',canonical_name:'Organization'}],
    identifiers:[{source_system:'bioguide',source_identifier:'A000001',entity_id:entityId,is_primary:true}],
    projected_relationships:relationships,
    witness_grant_disclosures:claims,witness_career_claims:[{...claims[0],claim_id:'career',claim_type:'employment'}],
    detail:[65,66].map(n=>({saved_body:key(n).repeat(4),link_key:key(n),witness_keys:n===65?[key(n)]:[key(n),key(n+1)],
      filename:'source.pdf',title:'Disclosure form',hidden:false})),
  };
  for(const [name,rows] of Object.entries(tables))await json(name+'.json',rows);
  execFileSync(fileURLToPath(new URL('../../../.venv/bin/python',import.meta.url)),['-c',`
from pathlib import Path
import json
import pyarrow as pa
import pyarrow.parquet as pq
for f in Path().glob("*.json"):
    rows=json.loads(f.read_text())
    table=pa.Table.from_pylist(rows)
    if f.stem=="detail":
        for name,width in [("saved_body",32), ("link_key",8)]:
            values=pa.array([bytes.fromhex(r[name]) for r in rows],type=pa.binary(width))
            table=table.set_column(table.schema.get_field_index(name),name,values)
    pq.write_table(table,f.with_suffix(".parquet"))
`],{cwd:dir});
  const files={};
  for(const [name,rows] of Object.entries(tables)){
    const path=name+'.parquet', bytes=await readFile(join(dir,path));
    files[name]={path,sha256:sha256(bytes),bytes:bytes.length,rows:rows.length};
  }
  const lock=sha256('lock'),asOf='2026-11-22';
  const lookupManifestSha256=await json('lookup-manifest.json',{format:'spicyentities-public-lookup-pack/1',
    audience:'publishable',sourceLockSha256:lock,asOf,releaseId:'lookup',files:{entities:files.entities,identifiers:files.identifiers}});
  const publicationManifestSha256=await json('publication.json',{schemaVersion:'spicyentities.publication.v1',
    lockSha256:lock,releaseId:'public',privacyAudit:{passed:true},tables:{projected_relationships:{...files.projected_relationships,audience:'publishable'}}});
  const disclosure=await json('pointer.json',{schema_version:'witness-profiles-release@1',audience:'public',
    dataset:'congressional-tech-witness-profiles',pointer_url:DEFAULT_WITNESS_PROFILES_URL,release_id:'public',published_at_utc:asOf,
    pii_audit:{passed:true,pii_leaks_total:0},files:Object.fromEntries([files.witness_grant_disclosures,files.witness_career_claims].map(f=>[f.path,f]))});
  const archive=[{...files.detail,name:'detail.parquet',size:files.detail.bytes},{name:'list.parquet',rows:2}];
  const release=sha256(JSON.stringify([2,archive.map(f=>[f.name,f.sha256,f.size,f.rows])]));
  await json('manifest.json',{release_id:release,schema_version:2,files:archive});
  const data={schema:'ct-witness-attribution/1',releaseId:release,asOf,sourceLockSha256:lock,lookupManifestSha256,publicationManifestSha256,
    ownersSha256:sha256('owners'),vetoSha256:sha256('veto'),policySha256:sha256('policy'),heldEntityIds:[heldId],profiles,witnesses,aliases:{old:key(1)}};
  const digest=await json('attribution.json',data),path=join(dir,'attribution.json');
  const attribution=await readAttribution(path,digest,release,disclosure);
  return {dir,path,digest,release,disclosure,attribution,data};
}

test('pins bind every audit input and require the entire CT appearance set',async t=>{
  const {dir,path,digest,release,disclosure,attribution,data}=await fixture(t);
  await assert.rejects(readAttribution(path,'stale',release,disclosure),/digest/);
  await assert.rejects(readAttribution(path,digest,'stale',disclosure),/release/);
  for(const field of ['asOf','sourceLockSha256','lookupManifestSha256','publicationManifestSha256'])
    assert.throws(()=>attribution.checkRegistry({...data,[field]:'wrong'}),/mismatch/);
  assert.throws(()=>attribution.scope('person',{...person('held'),witness_keys:sets.held.slice(0,5)}),/membership/);
  assert.equal(attribution.scope('witness',{person_key:'a',witness_key:'old'}).status,'partial');
  assert.throws(()=>attribution.scope('witness',{person_key:'b',witness_key:'old'}),/assignment/);
  const stale=await readAttribution(path,digest,release,sha256('stale'));
  await assert.rejects(openDisclosures(dir,null,dir,release,stale),/pointer digest/);
});

test('a superseded statement links to its listing without inheriting its owner or claims',async t=>{
  const {attribution}=await fixture(t);
  const statement={witness_key:'old',person_key:null,superseded_by:key(1),witness_type:'member_statement'};
  for(const witness_type of ['member_statement','statement_for_record','record_material']){
    const scope=attribution.scope('witness',{...statement,witness_type});
    assert.equal(scope.status,'held');
    assert.equal(scope.id,null);
    assert.equal(scope.publisherMember,null);
    assert.deepEqual([...scope.allowed],[]);
    assert.deepEqual(scope.keys,['old']);
  }
  for(const change of [{superseded_by:key(2)},{superseded_by:null},{witness_type:'member_appearance'},{person_key:'b'}]){
    assert.throws(()=>attribution.scope('witness',{...statement,...change}),/assignment/);
  }
  assert.equal(attribution.scope('witness',{...statement,person_key:'a'}).status,'partial');
});

test('policySha256 accepts semantic audit versions while other pins stay 64-hex',async t=>{
  const {dir,release,disclosure,data}=await fixture(t);
  async function writeAttr(name,patch) {
    const bytes=JSON.stringify({...data,...patch});
    const attrPath=join(dir,name);
    await writeFile(attrPath,bytes);
    return {attrPath,digest:sha256(bytes)};
  }
  const semver='ct-witness-ownership-audit/1';
  const ok=await writeAttr('attr-semver.json',{policySha256:semver});
  assert.equal((await readAttribution(ok.attrPath,ok.digest,release,disclosure)).pins.policySha256,semver);
  for (const bad of ['ct-witness-ownership-audit/','ct-witness-ownership-audit/v1','invalid']) {
    const attr=await writeAttr('attr-bad-policy.json',{policySha256:bad});
    await assert.rejects(readAttribution(attr.attrPath,attr.digest,release,disclosure));
  }
  for (const name of ['ownersSha256','vetoSha256']) {
    const attr=await writeAttr('attr-bad-'+name+'.json',{[name]:semver});
    await assert.rejects(readAttribution(attr.attrPath,attr.digest,release,disclosure));
  }
  await assert.rejects(readAttribution(ok.attrPath,ok.digest,release,semver));
});

test('disjoint owners stay separate before inline, detail, summary, and reverse lookups in either order',async t=>{
  const {dir,attribution}=await fixture(t);
  const reader=await openIdentity(dir,async wanted=>{
    assert(!wanted.has(key(65)));
    return evidence;
  },attribution);
  t.after(()=>reader.close());
  const objects=new Map();
  const put=async value=>{
    const bytes=JSON.stringify(value),hash=sha256(bytes);
    objects.set(hash,value);
    return [hash,bytes.length];
  };
  const prepare=record=>reader.prepare('person',record,put,attribution.scope('person',record));
  const blocked=await prepare({...person('held'),bioguide_id:'A000001'});
  assert.equal(blocked.attribution,'held');
  assert.deepEqual(blocked.entities,[]);
  for(const names of [['a','b','c','d'],['d','c','b','a']]){
    for (const name of names) {
      const [entity]=(await prepare(person(name))).entities;
      assert.equal(entity.relationshipsSummary.total,sets[name].length);
      assert.equal(entity.canonical_name,name);
      assert.equal(entity.identifiers.length,0);
      const blob=entity.relationshipsRef && objects.get(entity.relationshipsRef[0]);
      assert.equal(Boolean(blob),name!=='a');
      if (blob) assert.equal(blob.scopeHash,entity.scopeHash);
      const rows=blob?.relationships??entity.relationships;
      assert.equal(rows.length,Math.min(60,sets[name].length));
      assert(rows.every(row=>row.testimony.personKey===name && sets[name].includes(row.testimony.witnessKey)));
    }
  }
  const [reverse]=(await reader.prepare('organization',{organization_ids:[{scheme:'entity_id',value:org}]},put,null)).entities;
  assert.equal(reverse.relationshipsSummary.byType.testified_representing,64);
  assert.equal(reverse.relationshipsSummary.total,65);
  const rows=objects.get(reverse.relationshipsRef[0]).relationships;
  assert(rows.every(row=>row.relationship_key!=='denied' && (!row.testimony || row.counterparty_name===row.testimony.personKey)));
});

test('held profile never aggregates claims, verified direct appearance survives, missing and shared sources stay held',async t=>{
  const {dir,attribution,release}=await fixture(t);
  const reader=await openDisclosures(dir,null,dir,release,attribution);
  let blob;
  const put=async value=>{blob=value;return [sha256(JSON.stringify(value)),100];};
  const direct=n=>reader.prepare(attribution.scope('witness',{witness_key:key(n),person_key:'held'}),put);
  assert.equal((await reader.prepare(attribution.scope('person',person('held')),put)).status,'held');
  assert.equal((await direct(66)).status,'held');
  assert.equal((await direct(67)).status,'held');
  assert(!blob);
  const summary=await direct(65);
  assert.equal(summary.appearanceOnly,true);
  const profile=await preparedDisclosureProfile(summary,[key(65)],new AbortController().signal,async()=>blob);
  assert.equal(profile.grants[0].claim_id,'claim65');
  assert.equal(profile.careerClaims[0].claim_id,'career');
  const empty=await reader.prepare(attribution.scope('person',person('a')),put);
  assert.equal(empty.status,'verified');
  assert(!empty.ref);
});

test('the same approved listing controls hearing rosters, member hearing cards and related documents',async t=>{
  const {path,data,release,disclosure}=await fixture(t);
  const disputed={witness_key:'740d538829a209a8',event_id:110820,person_key:'K000395',
    bioguide_id:'KOOO395',matched_bioguide_id:'K000395',match_basis:'name_chamber'};
  const clear={witness_key:key(71),event_id:110821,person_key:'B001257',matched_bioguide_id:'B001257',match_basis:'name_chamber'};
  const shared={witness_key:key(72),event_id:110822,person_key:'A000001',bioguide_id:'A000001'};
  const rows=[disputed,clear,shared];
  const updated=structuredClone(data);
  for (const row of rows) {
    const personKey=row.person_key;
    const status=row===disputed?'held':'verified';
    const entityId=row===disputed?null:'person:'+personKey;
    updated.profiles[personKey]={status,entityId,witnessKeys:[row.witness_key],shared:row===shared};
    updated.witnesses[row.witness_key]={personKey,status,entityId};
  }
  const bytes=JSON.stringify(updated);
  await writeFile(path,bytes);
  const attribution=await readAttribution(path,sha256(bytes),release,disclosure);
  const {qualifyMember,qualifyRoster}=memberLinks(new Map(rows.map(row=>[row.witness_key,row])),attribution);
  for (const row of rows) {
    const verified=row===clear;
    const meeting={event_id:row.event_id,witnesses:[{...row,preparedIdentity:{attribution:'verified'}}]};
    qualifyRoster(meeting);
    assert.equal(meeting.witnesses[0].preparedIdentity?.attribution,verified?'verified':undefined);
    assert.equal(meeting.witnesses[0].bioguide_id,row.bioguide_id);
    const member={bioguide_id:row.person_key,hearings:[{event_id:String(row.event_id)}],
      documents:[{list_row:1,witness_keys:[row.witness_key]},{list_row:2,bioguide_ids:[row.person_key],witness_keys:[row.witness_key]}]};
    qualifyMember(member);
    assert.deepEqual(member.list_rows,verified?[1,2]:[2]);
    assert.equal(member.preparedHearings,verified?'verified':'partial');
    assert.deepEqual(member.hearings,verified?[{event_id:String(row.event_id),name_matched:true}]:[]);
    assert.equal(attribution.memberKeys(row.person_key,'person:'+row.person_key).size,verified?1:0);
  }
  const mismatch={event_id:disputed.event_id,witnesses:[{...clear}]};
  qualifyRoster(mismatch);
  assert(!mismatch.witnesses[0].preparedIdentity);
});

test('publisher ID confirms only its own member link when the registry ID is shared',async t=>{
  const {dir,path,data,release,disclosure}=await fixture(t);
  const row={witness_key:'f57b641b50cef503',event_id:100542,person_key:'V000128',name:'Chris Van Hollen',
    source:'house_xml',bioguide_id:'V000128',matched_bioguide_id:'V000128',match_basis:'publisher_id'};
  const updated=structuredClone(data);
  const profile=updated.profiles[row.person_key]={status:'verified',entityId,shared:true,witnessKeys:[row.witness_key]};
  const occurrence=updated.witnesses[row.witness_key]={status:'verified',entityId,personKey:row.person_key};
  async function audit(){
    const bytes=JSON.stringify(updated);
    await writeFile(path,bytes);
    return readAttribution(path,sha256(bytes),release,disclosure);
  }
  const attribution=await audit();
  const reader=await openIdentity(dir,async()=>evidence,attribution);
  t.after(()=>reader.close());
  const prepare=async witness=>{
    const scope=attribution.scope('witness',witness);
    return reader.prepare('witness',witness,()=>assert.fail('unrelated relationships'),scope);
  };
  const preparedIdentity=await prepare(row);
  assert.equal(preparedIdentity.attribution,'partial');
  assert.deepEqual(preparedIdentity.entities[0].identifiers,[]);
  assert.equal(preparedIdentity.entities[0].relationshipsSummary.total,0);
  assert.equal(attribution.memberKeys(row.person_key,entityId).size,0);
  assert.deepEqual(verifiedWitnessMember({...row,preparedIdentity}),{bioguide_id:'V000128',name_matched:false});
  function checkLinks(audit,witness,expected) {
    const {qualifyRoster,qualifyMember,memberDocumentsAllowed}=memberLinks(new Map([[witness.witness_key,witness]]),audit);
    assert.equal(memberDocumentsAllowed(row.person_key),expected);
    const roster={event_id:row.event_id,witnesses:[{...witness}]};
    qualifyRoster(roster);
    assert.equal(!!verifiedWitnessMember(roster.witnesses[0]),expected);
    const member={bioguide_id:row.person_key,hearings:[{event_id:row.event_id}],
      documents:[{list_row:1,witness_keys:[row.witness_key]}]};
    qualifyMember(member);
    assert.deepEqual(member.hearings,expected?[{event_id:row.event_id,name_matched:false}]:[]);
    assert.deepEqual(member.list_rows,expected?[1]:[]);
  }
  checkLinks(attribution,row,true);
  for (const patch of [{match_basis:'name_chamber'},{bioguide_id:'V000129'},{matched_bioguide_id:null}]) {
    const invalid={...row,...patch};
    checkLinks(attribution,invalid,false);
    assert.equal(verifiedWitnessMember({...invalid,preparedIdentity:await prepare(invalid)}),null);
  }
  for (const target of [profile,occurrence]) {
    target.status='held';
    checkLinks(await audit(),row,false);
    target.status='verified';
  }
  updated.heldEntityIds.push(entityId);
  checkLinks(await audit(),row,false);
});
test('shared filings require a matching subject, claim, page, publication and complete source membership',async()=>{
  const {reviewedClaims,disclosureSource}=await import('./explorer-disclosures.mjs');
  const fixture=JSON.parse(await readFile(new URL('./fixtures/reviewed-disclosure-pages.json',import.meta.url)));
  const claims=reviewedClaims(fixture,fixture.disclosurePointerSha256);
  assert.equal(claims.size,27);
  assert.equal(reviewedClaims(fixture,'0'.repeat(64)).size,0);
  for (const [claim_id,{item,page}] of claims) {
    const row={claim_id,body_sha:item.bodySha256,witness_key:item.witnessKey,
      evidence_quote:'Source text',attachment_status:'accepted_at_appearance'};
    const source={link_key:item.linkKey,witnessKeys:item.sourceWitnessKeys};
    const documents=new Map([[row.body_sha,[source]]]);
    assert.equal(disclosureSource(row,documents),null);
    const accepted=disclosureSource(row,documents,claims);
    assert.deepEqual(accepted.witnessKeys,[item.witnessKey]);
    assert.equal(accepted.review.claimPages[claim_id],page);
    assert.equal(disclosureSource({...row,claim_id:'unreviewed'},documents,claims),null);
    const other=source.witnessKeys.find(k=>k!==row.witness_key);
    assert.equal(disclosureSource({...row,witness_key:other},documents,claims),null);
    documents.set(row.body_sha,[{...source,witnessKeys:[row.witness_key]}]);
    assert.equal(disclosureSource(row,documents,claims),null);
  }
});

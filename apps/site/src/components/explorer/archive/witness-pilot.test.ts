import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import test from 'node:test';
import {createWitnessPilotReader,witnessPilotScope} from './witness-pilot.ts';

const base='https://data.example/preview/';
const release='aa'.repeat(32);
const docKey='42253b492a152f74';
const personKey='ea56fc31f49abfb6';
const alias='017508b294e610f4';
const day='2026-03-03T00:00:00.000Z';

function setup(selectorReleaseId?:string) {
  const objects=new Map<string,string>();
  function put(value:unknown) {
    const data=JSON.stringify(value);
    const sha256=createHash('sha256').update(data).digest('hex');
    const path='objects/'+sha256+'.json';
    objects.set(base+path,data);
    return {path,sha256,size:Buffer.byteLength(data)};
  }
  const header={schema:1,release_id:release};
  const row={list_row:26627,link_key:docKey,document_date:day,first_captured:null};
  const detail={entry:{document:row,detail:{link_key:docKey},sources:[],recoveries:[],releaseId:release}};
  const document=put({...header,key:docKey,detail});
  const profile=put({...header,person:{person_key:personKey,appearances:[],documents:[row]},committees:[],
    document_assets:{[docKey]:document}});
  const root=put({...header,entries:{
    [personKey]:{status:'active',asset:profile},[alias]:{status:'redirected',target:personKey},
    ffffffffffffffff:{status:'unknown'},'00015c26c4c85002':{status:'unresolved'},
    '18c298bd7ed4325c':{status:'ambiguous',candidates:[personKey,alias]},
  },entityCounts:{list:9}});
  const pointer='https://data.example/manifest.json';
  const selector=base+'selector.json';
  objects.set(pointer,JSON.stringify({release_id:release}));
  objects.set(selector,JSON.stringify({...header,scope:'pilot',root}));
  const requests:string[]=[];
  const lookup=createWitnessPilotReader(selector,pointer,async input=>{
    const url=String(input);
    requests.push(url);
    return new Response(objects.get(url),{status:objects.has(url)?200:404});
  },selectorReleaseId!==undefined,selectorReleaseId);
  return {lookup,requests,objects,profile,root};
}

test('opens a stable-key document, preserves native list dates and uses its verified release',async()=>{
  const {lookup,requests}=setup();
  const signal=new AbortController().signal;
  const loaded=await lookup(alias,undefined,signal);
  assert.ok(loaded);
  assert.equal(loaded.person.redirected_from,alias);
  assert.equal(loaded.person.person_key,personKey);
  assert.deepEqual(loaded.person.documents[0].document_date,new Date(day));
  assert.equal(loaded.person.documents[0].first_captured,null);
  assert.equal(requests.length,4);
  const entry=await loaded.loadDocument(docKey,signal);
  assert.equal(entry.entry.detail.link_key,docKey);
  assert.deepEqual(entry.entry.document.document_date,new Date(day));
  assert.equal(requests.length,5);
  await assert.rejects(lookup(personKey,'bb'.repeat(32),signal),/release changed/);
});

test('separates absent, unresolved, ambiguous and missing scoped keys',async()=>{
  const {lookup}=setup();
  const signal=new AbortController().signal;
  assert.equal((await lookup('ffffffffffffffff',release,signal))?.person,null);
  assert.equal((await lookup('00015c26c4c85002',release,signal))?.person.retired.status,'unresolved');
  assert.deepEqual((await lookup('18c298bd7ed4325c',release,signal))?.person.retired.candidates,[personKey,alias]);
  await assert.rejects(lookup('0999999999999999',release,signal),/missing a scoped key/);
});

test('refuses missing or corrupted declared bytes before substituting legacy data',async()=>{
  const {lookup,objects,profile,root}=setup();
  const signal=new AbortController().signal;
  const content=objects.get(base+root.path)!;
  objects.set(base+root.path,content.replace('"list":9','"list":8'));
  await assert.rejects(lookup(personKey,release,signal),/failed verification/);
  objects.set(base+root.path,content);
  objects.delete(base+profile.path);
  await assert.rejects(lookup(personKey,release,signal),/Could not load/);
});

test('a release-matched explicit legacy selection rolls back new visits and pins the old reader',async()=>{
  const {lookup,objects,requests}=setup();
  objects.set(base+'selector.json',JSON.stringify({schema:1,scope:'legacy',release_id:release}));
  let pinned:string|undefined;
  assert.equal(await lookup(personKey,undefined,new AbortController().signal,id=>{pinned=id;}),null);
  assert.equal(pinned,release);
  assert.deepEqual(requests,['https://data.example/manifest.json',base+'selector.json']);
});

test('uses a build-time scope even when the selector is unavailable',()=>{
  const keys=witnessPilotScope('ea56fc31f49abfb6,d000388');
  assert.deepEqual(keys,[personKey,'D000388']);
  assert.equal(keys.includes('0999999999999999'),false);
  assert.deepEqual(witnessPilotScope(undefined),[]);
  assert.throws(()=>witnessPilotScope('d000388,D000388'),/distinct scoped/);
});

test('complete publication shares keyed and numbered records, restores dates and defers unsupported views',async()=>{
  const releaseId='b1'.repeat(32);
  const header={schema:2,release_id:releaseId};
  const blobs=new Map<string,string>();
  function store(value:unknown):[string,number]{
    const encoded=JSON.stringify(value),sha=createHash('sha256').update(encoded).digest('hex');
    blobs.set(base+'objects/'+sha+'.json',encoded);return [sha,Buffer.byteLength(encoded)];
  }
  const document={entry:{document:{list_row:0,document_date:day},detail:{link_key:docKey},
    sources:[],recoveries:[],releaseId},meetings:[],versions:[]};
  const documents=store({'0':document});
  const load=store,
    docRanges=load([[0,documents]]),
    people=load({[personKey]:{status:'active',person:{person_key:personKey,appearances:[],documents:[{list_row:0,link_key:docKey}]},committees:[]}}),
    peopleRanges=load([[personKey,people]]),
    member=load({d000388:{bioguide_id:'D000388',documents:[]}}),
    memberRanges=load([['d000388',member]]);
  const removedKey='0001bca03ce7309f',redirectKey='06518290c10f000b';
  const gone={key:removedKey,successor:null,lastRelease:releaseId,lastFilename:'old.pdf',versions:[docKey],versionItems:[{key:docKey,label:'report.pdf'}]};
  const root=store({...header,includesRetired:true,entityCounts:{list:1},rowsPerDirectory:1024,people:{[personKey.slice(-2)]:peopleRanges},
    links:{[docKey.slice(-2)]:load({[docKey]:0}),[removedKey.slice(-2)]:load({[removedKey]:{removed:gone}}),[redirectKey.slice(-2)]:load({[redirectKey]:{redirect:0}})},rows:[docRanges],entities:{member:load({'88':memberRanges})}});
  const url=base+'selector.json';
  blobs.set(url,JSON.stringify({schema:1,release_id:releaseId,scope:'archive',root:{path:'objects/'+root[0]+'.json',sha256:root[0],size:root[1]}}));
  const fetcher=async(input:RequestInfo|URL)=>new Response(blobs.get(String(input)),{status:blobs.has(String(input))?200:404});
  const reader=createWitnessPilotReader(url,base+'pointer',fetcher,true,releaseId), signal=new AbortController().signal;
  assert.deepEqual(witnessPilotScope('*'),['*']);
  const profile=await reader(personKey,releaseId,signal);
  assert.equal(profile?.person.person_key,personKey);
  assert.equal((await profile?.loadDocument(docKey,signal)).entry.document.document_date.toISOString(),day);
  assert.deepEqual((await reader.document({index:0},releaseId,signal))?.value,(await reader.document({key:docKey},releaseId,signal))?.value);
  assert.equal((await reader.document.entity('member',{bioguideId:'D000388'},releaseId,signal))?.value.bioguide_id,'D000388');
  assert.equal(await reader.document.entity('member',{bioguideId:'D000388',congress:119},releaseId,signal),null);
  await assert.rejects(reader.document({key:'ff'.repeat(8)},releaseId,signal),/not found/);
  assert.deepEqual((await reader.document({key:removedKey},releaseId,signal))?.value,{removed:gone});
  assert.equal((await reader.document({key:redirectKey},releaseId,signal))?.value.redirectedFrom,redirectKey);
  assert.equal((await reader('ff'.repeat(8),releaseId,signal))?.person,null);
  blobs.set(base+'objects/'+documents[0]+'.json','{}');
  await assert.rejects(reader.document({index:0},releaseId,signal),/failed verification/);
});


test('a fixed publication yields all record operations to the newly selected archive without reading old assets',async()=>{
  const newer='bb'.repeat(32),pointer='https://data.example/manifest.json',signal=new AbortController().signal;
  const entries=[
    (reader:ReturnType<typeof createWitnessPilotReader>,expected:string|undefined,pin:(id:string)=>void)=>reader(personKey,expected,signal,pin),
    (reader:ReturnType<typeof createWitnessPilotReader>,expected:string|undefined,pin:(id:string)=>void)=>reader.document({key:docKey},expected,signal,pin),
    (reader:ReturnType<typeof createWitnessPilotReader>,expected:string|undefined,pin:(id:string)=>void)=>reader.document.entity('member',{bioguideId:'D000388'},expected,signal,pin),
  ];
  for(const entry of entries) {
    for(const expected of [undefined,newer]){
      const {lookup,objects,requests}=setup(release);
      objects.set(pointer,JSON.stringify({release_id:newer}));
      const pinned:string[]=[];
      assert.equal(await entry(lookup,expected,id=>pinned.push(id)),null);
      assert.equal(await lookup.document({index:0},newer,signal),null);
      assert.deepEqual(pinned,[newer]);
      assert.deepEqual(requests,expected?[]:[pointer]);
      assert.equal((await lookup(personKey,release,signal))?.person.person_key,personKey);
    }
  }
});

test('a fixed publication rejects invalid current selections and damaged data for its own release',async()=>{
  const signal=new AbortController().signal;
  const {lookup,objects,profile,requests}=setup(release);
  objects.set('https://data.example/manifest.json',JSON.stringify({release_id:'invalid'}));
  await assert.rejects(lookup(personKey,undefined,signal),{message:'Invalid archive release identity.'});
  assert.deepEqual(requests,['https://data.example/manifest.json']);
  const selector=base+'selector.json',matching=objects.get(selector)!;
  objects.set(selector,JSON.stringify({...JSON.parse(matching),release_id:'bb'.repeat(32)}));
  await assert.rejects(lookup.document({key:docKey},release,signal),/does not match/);
  objects.set(selector,matching);
  objects.set(base+profile.path,'{}');
  await assert.rejects(lookup(personKey,release,signal),/unexpected response length|failed verification/);
});

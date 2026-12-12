import assert from 'node:assert/strict';
import {test} from 'node:test';
import {stringify} from 'devalue';
import {decodeDirectory,directoryRequest,loadDirectoryPage,type DirectoryRef} from './directory-pages.ts';

const ref=(digit:string):DirectoryRef=>({sha256:digit.repeat(64),size:100});
const index=ref('a'),first=ref('b'),second=ref('c'),search=ref('d');
const catalog={entries:{'directory/members':index,'directory-search/committees':search}};
const bytes=(text:string)=>new TextEncoder().encode(text);
const descriptor={schema:1,kind:'members',total:125,blocks:[first,second]};

test('read across a block boundary, return a partial final page and preserve offsets beyond the end',async()=>{
  const bodies=new Map([
    [index.sha256,bytes(JSON.stringify(descriptor))],
    [first.sha256,bytes(stringify(Array.from({length:120},(_,i)=>i)))],
    [second.sha256,bytes(stringify([120,121,122,123,124]))],
  ]);
  for(const [offset,limit,expected,next] of [[118,4,[118,119,120,121],122],[123,30,[123,124],null],[180,30,[],null]] as const){
    const request=directoryRequest(catalog,'entities',{kind:'members',view:'cards',offset,limit});
    assert.ok(request);
    let reads=0;const result=await loadDirectoryPage(request,async r=>{reads++;return bodies.get(r.sha256)!;});
    assert.deepEqual(result,{total:125,rows:expected,offset,next});
    if(offset===180)assert.equal(reads,1);
  }
});

test('text search preserves native order, total and paging, and other query shapes use the query reader',async()=>{
  const request=directoryRequest(catalog,'entities',{kind:'committees',view:'cards',q:'  HEALTH ',limit:1,offset:1});
  assert.ok(request);
  const result=await loadDirectoryPage(request,async()=>bytes(stringify({schema:1,kind:'committees',rows:['a','b','c'],terms:['health',['tax','health'].join(' '),'tax']})));
  assert.deepEqual(result,{total:2,rows:['b'],offset:1,next:null});
  for(const args of [{kind:'members',q:'joe'},{kind:'committees',q:'health',chamber:'house'},{kind:'members',view:'full'},{kind:'members',limit:1001}])
    assert.equal(directoryRequest(catalog,'entities',{view:'cards',limit:30,...args}),null);
});

test('an invalid block count, descriptor or decoded block fails explicitly',async()=>{
  assert.throws(()=>decodeDirectory(bytes(JSON.stringify({...descriptor,total:1000})),'members'),/directory index/);
  assert.throws(()=>decodeDirectory(bytes(JSON.stringify({...descriptor,blocks:[first,{size:0,sha256:'wrong'}]})),'members'),/directory index/);
  const request=directoryRequest(catalog,'entities',{kind:'members',view:'cards',limit:30,offset:0});assert.ok(request);
  await assert.rejects(loadDirectoryPage(request,async r=>r===index?bytes(JSON.stringify(descriptor)):bytes(stringify([]))),/directory block/);
});

test('scattered compact text matches read just the matching blocks once and preserve rank',async()=>{
  const terms=Array.from({length:125},(_,i)=>[3,119,123].includes(i)?'sample':'');
  const c={entries:{'directory/members':index,'directory-search/members':search}};
  const request=directoryRequest(c,'entities',{kind:'members',view:'cards',limit:2,offset:1,q:'sample'});
  assert.ok(request);
  const reads:string[]=[];
  const result=await loadDirectoryPage(request,async r=>{
    reads.push(r.sha256);
    if(r.sha256===index.sha256)return bytes(JSON.stringify(descriptor));
    if(r.sha256===search.sha256)return bytes(stringify({schema:1,kind:'members',terms}));
    return bytes(stringify(r.sha256===first.sha256?Array.from({length:120},(_,i)=>i):[120,121,122,123,124]));
  });
  assert.deepEqual(result,{total:3,offset:1,next:null,rows:[119,123]});
  assert.equal(new Set(reads).size,reads.length);
});

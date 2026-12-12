import assert from 'node:assert/strict';
import test from 'node:test';
import {createHash} from 'node:crypto';
import {stringify} from 'devalue';
import {createBrowseReader} from './browse-reader.ts';
import {browseKey} from './browse-pages.ts';
import {cardPage,workspaceInfo} from './browse-cards.ts';

test('release-specific tab pages preserve typed values and coalesce overlapping reads',async()=>{
  const release='a'.repeat(64);
  const value={when:new Date('2026-01-01'),key:Uint8Array.of(1,17),count:123n};
  const bytes=new TextEncoder().encode(stringify(value));
  const ref={size:bytes.length,sha256:createHash('sha256').update(bytes).digest('hex')};
  let selected=release,reads=0;
  const catalog={schema:1 as const,releaseId:release,entries:{info:ref}};
  const reader=createBrowseReader(catalog,'https://example.test/',async()=>selected,async()=>{
    reads++;
    return new Response(bytes);
  });
  const info=()=>reader.lookup('info',{view:'workspace'});
  const rows=await Promise.all([info(),info(),info()]);
  for(const row of rows) assert.deepEqual(row?.value,value);
  assert.equal(reads,1);
  selected='b'.repeat(64);
  assert.equal(await info(),null);
  reader.dispose();
  const broken=createBrowseReader(catalog,'https://example.test/',async()=>release,async()=>new Response(new Uint8Array(bytes.length)));
  await assert.rejects(broken.lookup('info',{view:'workspace'}),/verification/i);
  broken.dispose();
});

test('unsaved filters and out-of-scope calls go to the query reader',()=>{
  assert.equal(browseKey('search',{sort:'document_date',offset:0,limit:30,text:'budget'}),null);
  assert.equal(browseKey('accountability',{kind:'all',limit:30,congress:119}),null);
  assert.equal(browseKey('entities',{view:'cards',kind:'members',offset:0,limit:30,chamber:'house'}),null);
  assert.equal(browseKey('entities',{kind:'members',offset:0,limit:30}),null);
  assert.equal(browseKey('entities',{view:'cards',kind:'members',offset:30,limit:30}),'entities/members/30');
});

test('card counts match complete records and workspace facets include each UI filter',()=>{
  const result=cardPage('organizations',{total:1,rows:[{org_id:'a',string_keys:['a','b'],organization_ids:[
    {id_scheme:'x',id_value:'1'},{scheme:'y',value:'2'},{scheme:'z',value:'3'}]}]});
  assert.deepEqual(result.rows[0],{org_id:'a',recordedNameCount:2,externalIdCount:3,organization_ids:[{scheme:'x',value:'1'},{scheme:'y',value:'2'}]});
  const facets=['chambers','committee_keys','congress','document_kind','format','meeting_keys'].map(facet=>({facet}));
  assert.deepEqual(workspaceInfo({facets}).facets.map((row:any)=>row.facet),['committee_keys','congress','document_kind','format']);
});

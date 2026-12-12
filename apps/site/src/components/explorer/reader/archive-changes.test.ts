import {test} from 'node:test';
import assert from 'node:assert/strict';
import {formatRetiredVersions} from './archive.ts';
import {attachAddressHistory,changePage,retiredChanges} from './archive-changes.ts';

const history=(link_key:string,address_versions:string[]=[],successor_key:string|null=null)=>({
  last_filename:'old-file',last_release_id:'prior',link_key,address_versions,successor_key,
});
const documents=[
  {title:'Witness testimony',filename:'witness-testimony',congress:118,saved_kind:'recovery'},
  {title:'Subcommittee report',filename:'report.pdf',congress:119,saved_kind:'original'},
];
const page=(items:any[],options:any)=>changePage(items,options,
  (field,i)=>documents[i][field as keyof typeof documents[number]],i=>documents[i]);

test('one current edition with two retired links and a recovery has one result across pages',()=>{
  const addresses=retiredChanges([
    history('old-1',['one']),history('old-2',['another-key-for-one']),history('old-3',[],'two'),
  ],new Map([['one',0],['another-key-for-one',0],['two',1]]));
  const items=attachAddressHistory([{list_row:0,document:documents[0],churn_kinds:['recovered_only']}],addresses);
  const first=page(items,{kind:'all',limit:1});
  assert.equal(first.total,2);
  assert.equal(first.next,1);
  assert.deepEqual(first.rows[0].history.map((d:any)=>d.link_key),['old-1','old-2']);
  assert.equal(first.rows[0].successor_key,null);
  assert.equal(first.rows[0].targets[0].document.title,'Witness testimony');
  assert.equal(first.counts.retiredRemoved,1);
  assert.equal(first.counts.retiredRedirected,1);
  assert.equal(first.counts.recoveredOnly,1);
  assert.equal(page(items,{kind:'all',offset:first.next}).rows[0].successor_key,'two');
  assert.equal(page(items,{kind:'removed'}).total,0);
  const filtered=page(items,{kind:'retired',congress:'118',q:'testimony'});
  assert.equal(filtered.total,1);
  assert.equal(filtered.counts.retiredRedirected,0);
  assert.equal(filtered.counts.recoveredOnly,1);
  assert.equal(page(items,{q:'old-2'}).total,1);
});

test('missing targets stay separate, several editions are not a redirect, and notices use titles',()=>{
  const items=retiredChanges([
    history('a',['missing']),history('b',['missing']),history('c',['one','two','one']),
  ],new Map([['one',0],['two',1]]));
  assert.equal(items.length,3);
  assert.deepEqual(items[0].targets,[]);
  assert.equal(items[2].successor_key,null);
  assert.deepEqual(items[2].targets.map(t=>t.key),['one','two']);
  assert.equal(page(items,{congress:'119'}).total,1);
  assert.deepEqual(formatRetiredVersions([
    {key:'one',doc:documents[0]},{key:'hidden',doc:{...documents[1],hidden:true}},{key:'gone',doc:null},
  ]),[{key:'one',label:'Witness testimony'}]);
});

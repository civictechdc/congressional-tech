import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {test} from 'node:test';
import {createWitnessDirectory} from './witness-directory.ts';
import {searchPublishedWitnesses,safeQueryTrigrams} from './witness-text-index.ts';
import {publishWitnessText} from '../../../../scripts/explorer-witness-text.mjs';

test('published candidates preserve exact native accent, middle-initial and appearance semantics',async()=>{
  const witnesses=[
    {witness_key:'a',person_key:'p',name:'Glenn M. Hackbarth',organization:'Café Ágora',occasion:'meeting:1',list_rows:[1]},
    {witness_key:'b',person_key:'p',name:'Glenn M. Hackbarth',organization:'Commission',occasion:'meeting:2',list_rows:[2]},
    {witness_key:'c',name:'Landry Signé',organization:'Laboratory',occasion:'meeting:1'},
    {witness_key:'d',display_name:'Café Ágora',organization:'Café Ágora',occasion:'meeting:2'},
  ];
  const directory=createWitnessDirectory(witnesses,[{person_key:'p',name:'Glenn M. Hackbarth'}],undefined,{mode:'people',documentRows:()=>[],packageSummary:()=>undefined});
  const bodies=new Map<string,Uint8Array>();
  const put=async(text:string)=>{const bytes=new TextEncoder().encode(text),sha256=createHash('sha256').update(bytes).digest('hex');bodies.set(sha256,bytes);return {sha256,size:bytes.length};};
  const root=await publishWitnessText('people',directory.publicationGroups(),put);
  const read=async(ref:{sha256:string})=>bodies.get(ref.sha256)!;
  for(const q of ['Glenn Hackbarth','Glenn M. Hackbarth','Landry Signe','Landry Signé','Café Ágora','Cafe Agora','commission','nonexistent']){
    const text=q.toLowerCase();
    const native=directory.page({text,congress:null,committee:null,chamber:null},0,30);
    assert.deepEqual(await searchPublishedWitnesses(await read(root),text,0,30,read),native,q);
  }
  assert.deepEqual(safeQueryTrigrams('ál'),[]);
});

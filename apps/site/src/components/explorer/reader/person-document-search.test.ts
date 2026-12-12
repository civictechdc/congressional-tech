import assert from 'node:assert/strict';
import test from 'node:test';
import {stringify} from 'devalue';
import {searchPublishedPerson,supportsPersonSearch} from './person-document-search.ts';

const args={person:'d000388',offset:0,limit:2,sort:'document_date',text:'',congress:[],org:undefined};
test('prepared person search preserves native date order, row ties, pagination and public identities',async()=>{
  const old=new Date('1980-06-01'), newer=new Date('2000-01-02');
  const rows=[old,newer,newer,null].map((d,i)=>({list_row:i,document_date:d,hidden:false}));
  const load=async(key:string)=>{assert.equal(key,'D000388');return stringify(rows);};
  const first=await searchPublishedPerson(args,0,4,load);
  assert.deepEqual(first?.value,{total:4,offset:0,next:2,rows:[rows[1],rows[2]]});
  const last=await searchPublishedPerson({...args,offset:2},0,4,load);
  assert.deepEqual(last?.value.rows,[rows[0],rows[3]]);
  assert.equal(last?.value.next,null);
  assert.equal(await searchPublishedPerson(args,0,4,async()=>null),null);
  assert.deepEqual((await searchPublishedPerson(args,0,4,async()=>stringify([])))?.value.rows,[]);
});
test('compound queries and unexpected or duplicate rows never become prepared results',async()=>{
  for(const change of [{congress:[118]},{format:['pdf']},{subject:'a'},{text:'energy'},{sort:'filename'},
    {includeHidden:true},{other:'unexpected'},{person:'unknown name'}])assert.equal(supportsPersonSearch({...args,...change}),false);
  for(const rows of [[{list_row:9}],[{list_row:1,hidden:true}],[{list_row:0},{list_row:0}]]){
    await assert.rejects(searchPublishedPerson(args,0,2,async()=>stringify(rows)),/Invalid person document rows/);
  }
});

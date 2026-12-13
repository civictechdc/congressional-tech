// Generate release-bound answers using the same request handlers as the browser.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdir,mkdtemp,rename,rm,writeFile} from 'node:fs/promises';
import {dirname,join,resolve} from 'node:path';
import {parseArgs} from 'node:util';
import {stringify,parse} from 'devalue';
import {documentCardWitnesses} from './document-card-witnesses.mjs';
import {startArchiveServer} from './archive-server.mjs';
import {browseKey,browseKinds,churnKinds,documentSorts,guidedTopics} from '../src/components/explorer/reader/browse-pages.ts';

const {values:{release,output}}=parseArgs({options:{release:{type:'string'},output:{type:'string'}}});
assert(release && output,'Supply --release and --output');
const out=resolve(output), input=resolve(release);
assert(out!==input && !out.startsWith(input+'/'),'Output overlaps release');
await mkdir(dirname(out),{recursive:true});
const stage=await mkdtemp(join(dirname(out),'.browse-'));
let origin;
try {
  origin=await startArchiveServer({release:input});
  const releaseId=origin.manifest.release_id;
  const entries={};
  let seq=0, reply, witnesses;
  globalThis.self={postMessage(value){reply=value;}};
  await import('../src/components/explorer/reader/archive-worker.ts');
  async function publish(operation,args){
    const key=browseKey(operation,args);
    assert(key && !Object.hasOwn(entries,key));
    const id=++seq;
    await self.onmessage({data:{id,url:'/'+operation,payload:args,pointerUrl:origin.pointerUrl,rawBase:origin.rawBase,releaseId,requireCompleteRelations:true}});
    if(reply?.error) throw new Error(key+': '+reply.error);
    assert.equal(reply.id,id);
    assert.equal(reply.releaseId,releaseId);
    if(operation==='search') {
      for(const row of reply.result.rows) {
        if(row.witness_keys?.length!==1) continue;
        witnesses ??= await documentCardWitnesses(input,origin.manifest);
        const link=witnesses.get(row.witness_keys[0]);
        if(link) row.witnessLink=link;
      }
    }
    const bytes=Buffer.from(stringify(reply.result));
    assert.deepEqual(parse(bytes.toString()),reply.result);
    assert(bytes.length <= 4*1024*1024,'Oversize browse page: '+key);
    const sha256=createHash('sha256').update(bytes).digest('hex');
    await writeFile(join(stage,sha256+'.json'),bytes);
    entries[key]={sha256,size:bytes.length};
    console.log(key,bytes.length);
    return reply.result;
  }
  const info=await publish('info',{view:'workspace'});
  const publishPages=async (operation,args)=>{
    const page=await publish(operation,{...args,limit:30,offset:0});
    if(page.next===30) await publish(operation,{...args,limit:30,offset:30});
  };
  for(const sort of documentSorts) await publishPages('search',{sort});
  witnesses=undefined;
  const {publishDirectory,publishAllDirectoryRows}=await import('./explorer-directory-pages.mjs');
  for(const kind of browseKinds) {
    if(kind==='organizations' && info.entityCounts.organizations===undefined) continue;
    const id=++seq;
    await self.onmessage({data:{id,url:'/entities',payload:{kind,[publishAllDirectoryRows]:true},pointerUrl:origin.pointerUrl,rawBase:origin.rawBase,releaseId,requireCompleteRelations:true}});
    if(reply?.error)throw Error('Directory '+kind+': '+reply.error);
    assert.equal(reply?.id,id);
    assert.equal(reply.releaseId,releaseId);
    await publishDirectory(stage,kind,reply.result,entries);
  }
  for(const topic of guidedTopics) await publish('topOrganizations',{topic,limit:20});
  for(const kind of churnKinds) await publishPages('accountability',{kind});
  await writeFile(join(stage,'index.json'),JSON.stringify({schema:1,releaseId,entries})+'\n');
  await rename(stage,out);
} finally {
  if(origin) await origin.close();
  await rm(stage,{recursive:true,force:true});
}

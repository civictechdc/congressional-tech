import {createHash} from 'node:crypto';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {stringify} from 'devalue';
import {cardPage} from '../src/components/explorer/reader/browse-cards.ts';
import {directorySearchText,publishAllDirectoryRows} from '../src/components/explorer/reader/directory-text.ts';
import {directoryBlockRows} from '../src/components/explorer/reader/directory-pages.ts';
export {publishAllDirectoryRows};

export async function publishDirectory(stage,kind,result,entries) {
  async function put(text) {
    const bytes=Buffer.from(text);
    if(bytes.length>4*1024*1024)throw Error('Oversized directory asset for '+kind);
    const sha256=createHash('sha256').update(bytes).digest('hex');
    await writeFile(join(stage,sha256+'.json'),bytes);
    return {sha256,size:bytes.length};
  }
  const {total,mode}=result;
  if(result.offset!==0||result.next!==null||result.rows.length!==total)throw Error('Incomplete directory enumeration for '+kind);
  const rows=cardPage(kind,result).rows;
  const key='entities/'+kind+'/';
  for(const offset of total>30?[0,30]:[0]){
    const page={...result,total,rows:rows.slice(offset,offset+30),offset,next:offset+30<total?offset+30:null};
    entries[key+offset]=await put(stringify(page));
  }
  const blocks=[];
  for(let i=0;i<total;i+=directoryBlockRows){
    blocks.push(await put(stringify(rows.slice(i,i+directoryBlockRows))));
  }
  entries['directory/'+kind]=await put(JSON.stringify({schema:1,kind,total,mode,blocks}));
  // Small directories can carry their exact searchable fields and cards in one verified response.
  // The witness directory has scope-dependent counts and its own name matching and ranking.
  if(kind!=='witness_directory'&&total<=15000){
    const terms=result.rows.map(row=>directorySearchText(kind,row));
    const compact=stringify({schema:1,kind,terms});
    if(Buffer.byteLength(compact)<=1024*1024){
      const joined=stringify({schema:1,kind,rows,terms});
      entries['directory-search/'+kind]=await put(Buffer.byteLength(joined)<=512*1024?joined:compact);
    }
  }
  if(kind==='witness_directory'){
    const {publishWitnessText}=await import('./explorer-witness-text.mjs');
    entries['directory-search/'+kind]=await publishWitnessText(mode,result[publishAllDirectoryRows],put);
  }
  console.log('directory/'+kind,total,blocks.length,'blocks');
}

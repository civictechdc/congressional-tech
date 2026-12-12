import {createHash} from 'node:crypto';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {decodeDirectory} from '../src/components/explorer/reader/directory-pages.ts';

// The client pins each answer to the selected archive and verifies its bytes.
export async function explorerBrowseAssets(directory){
  let catalog=null;
  if(directory) {
    catalog=JSON.parse(await readFile(join(directory,'index.json'),'utf8'));
    if(catalog.schema!==1 || !/^[0-9a-f]{64}$/.test(catalog.releaseId) || !catalog.entries?.info) throw Error('Invalid Explorer page catalog');
  }
  return {
    name:'explorer-browse-assets',
    hooks:{
      'astro:config:setup':({updateConfig})=>updateConfig({vite:{define:{'import.meta.env.EXPLORER_BROWSE_CATALOG':JSON.stringify(catalog)}}}),
      'astro:build:done':async({dir})=>{
        if(!catalog) return;
        const out=join(fileURLToPath(dir),'data','explorer-browse');
        await mkdir(out,{recursive:true});
        const copied=new Set();
        async function copyAsset({sha256,size},kind){
          if(!/^[0-9a-f]{64}$/.test(sha256) || !Number.isSafeInteger(size) || size<=0 || size>4*1024*1024) throw Error('Invalid Explorer page asset');
          if(copied.has(sha256)&&!kind) return;
          const name=sha256+'.json',bytes=await readFile(join(directory,name));
          if(bytes.length!==size || createHash('sha256').update(bytes).digest('hex')!==sha256) throw Error('Explorer page failed verification: '+name);
          if(!copied.has(sha256))await writeFile(join(out,name),bytes);
          copied.add(sha256);
          if(kind)for(const block of decodeDirectory(bytes,kind).blocks)await copyAsset(block);
        }
        for(const [key,asset] of Object.entries(catalog.entries))
          await copyAsset(asset,key.startsWith('directory/')?key.slice('directory/'.length):undefined);
      },
    },
  };
}

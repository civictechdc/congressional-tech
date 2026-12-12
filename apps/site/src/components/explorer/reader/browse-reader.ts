import {parse} from 'devalue';
import {byteCache,sharedLoad} from './cache.ts';
import {directoryRequest,loadDirectoryPage,type DirectoryRef} from './directory-pages.ts';
import {withVerifiedBytes} from './startup.ts';
import {browseKey} from './browse-pages.ts';

export type BrowseCatalog={schema:1;releaseId:string;entries:Record<string,{sha256:string;size:number}>};
export function createBrowseReader(catalog:BrowseCatalog, assetBase:string, selectedRelease:(signal?:AbortSignal)=>Promise<string>, fetcher:typeof fetch=fetch) {
  const lifetime=new AbortController();
  const pages=byteCache<Uint8Array>(2*1024*1024,1024*1024);
  const pending=new Map<string,Promise<Uint8Array>>();
  function load(ref:DirectoryRef,signal?:AbortSignal) {
    signal?.throwIfAborted();
    const cached=pages.get(ref.sha256);
    if(cached) return Promise.resolve(cached);
    return sharedLoad(pending,ref.sha256,async()=>{
      const url=new URL(ref.sha256+'.json',assetBase).href;
      const bytes=await withVerifiedBytes({deadlineMs:30_000,maxBytes:4*1024*1024},'Archive page',
        read=>read(fetcher,url,ref.sha256,ref.size,'archive page'),lifetime.signal);
      pages.set(ref.sha256,bytes,bytes.byteLength);
      return bytes;
    },signal);
  }
  return {
    dispose(){lifetime.abort();},
    async lookup(operation:string,args:Record<string,any>,signal?:AbortSignal){
      const key=browseKey(operation,args);
      const ref=key && catalog.entries[key];
      const directory=directoryRequest(catalog,operation,args);
      if(!ref && !directory) return null;
      if(await selectedRelease(signal)!==catalog.releaseId) return null;
      const value=ref ? parse(new TextDecoder().decode(await load(ref,signal))) :
        await loadDirectoryPage(directory!,ref=>load(ref,signal));
      signal?.throwIfAborted();
      return value===null ? null : {value};
    },
  };
}

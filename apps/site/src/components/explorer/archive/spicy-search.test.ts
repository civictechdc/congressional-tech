import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {build} from 'esbuild';
import {JSDOM} from 'jsdom';
import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import {searchSpicyPassages} from './spicy-search.ts';

test('hybrid aborts at 4,000 ms and retries once with the same query, limit and caller signal',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const caller=new AbortController();
  const requests:RequestInit[]=[];
  const pending=searchSpicyPassages('  Medicaid  ',{
    signal:caller.signal,limit:4,expectedReleaseId:'archive',
    fetcher:async (_url,init)=>{
      requests.push(init!);
      // A transport that ignores cancellation must not hold up the second request.
      if(requests.length===1)return new Promise<Response>(()=>{});
      return Response.json({release_id:'index',results:[{title:'Hearing'}]});
    },
  });
  t.mock.timers.tick(3_999);
  assert.equal(requests.length,1);
  assert.equal(requests[0].signal?.aborted,false);
  t.mock.timers.tick(1);
  assert.equal(requests[0].signal?.aborted,true);
  const result=await pending;
  assert.deepEqual(requests.map(r=>JSON.parse(String(r.body))),[
    {q:'Medicaid',mode:'hybrid',limit:4},{q:'Medicaid',mode:'fulltext',limit:4},
  ]);
  assert.equal(requests[1].signal,caller.signal);
  assert.equal(result.state,'ready');
  assert.equal(result.mode,'fulltext');
  assert.equal(result.fallback,'timeout');
  assert.equal(result.releaseMismatch,true);
  assert.equal(result.results[0].title,'Hearing');
});

test('503 retries hybrid once, without retrying errors from keyword or citation searches',async()=>{
  const requests:any[]=[];
  const fetcher=async (_url:unknown,init?:RequestInit)=>{
    requests.push(JSON.parse(String(init?.body)));
    return new Response(null,{status:503});
  };
  const failed=await searchSpicyPassages('housing',{fetcher});
  assert.equal(failed.state,'unavailable');
  assert.equal(failed.fallback,'503');
  assert.equal(failed.mode,'fulltext');
  assert.match(failed.reason!,/503/);
  await searchSpicyPassages('housing',{fetcher,mode:'fulltext'});
  await searchSpicyPassages('cited_reference:bill:118-hr-1',{fetcher});
  assert.deepEqual(requests.map(r=>r.mode),['hybrid','fulltext','fulltext',undefined]);
  assert.deepEqual(requests[3].filters,{cited_reference:['bill:118-hr-1']});
  assert.equal(requests[3].hybrid,false);
});

test('caller cancellation and non-503 failures do not start a second search',async()=>{
  const controller=new AbortController();
  let calls=0;
  const pending=searchSpicyPassages('old query',{signal:controller.signal,fetcher:async()=>{
    calls++;
    return new Promise<Response>(()=>{});
  }});
  controller.abort();
  await assert.rejects(pending,{name:'AbortError'});
  const result=await searchSpicyPassages('new query',{fetcher:async()=>{
    calls++;
    return new Response(null,{status:400});
  }});
  assert.equal(result.state,'unavailable');
  assert.equal(result.fallback,undefined);
  assert.equal(calls,2);
});

// Exercise the same Workspace, useRequest and PassageResults components as the archive route.
async function workspaceModule() {
  const result=await build({
    entryPoints:[new URL('./ArchiveExplorer.tsx',import.meta.url).pathname],
    bundle:true,platform:'node',format:'cjs',packages:'external',write:false,
    define:{'import.meta.env':'globalThis.__IMPORT_META_ENV__'},
  });
  const mod={exports:{} as any};
  new Function('require','module','exports',result.outputFiles[0].text)(createRequire(import.meta.url),mod,mod.exports);
  return mod.exports;
}

test('passages load before archive info, recheck the release without refetching, and accept the zero-hit action',async t=>{
  const {Workspace,readArchiveNavigation}=await workspaceModule();
  const dom=new JSDOM('<div id="root"></div>',{url:'https://archive.test/'});
  const previous={window:globalThis.window,document:globalThis.document,IS_REACT_ACT_ENVIRONMENT:globalThis.IS_REACT_ACT_ENVIRONMENT};
  Object.assign(globalThis,{window:dom.window,document:dom.window.document,IS_REACT_ACT_ENVIRONMENT:true});
  const container=document.getElementById('root')!;
  const root=createRoot(container);
  t.after(async()=>{
    await act(async()=>root.unmount());
    dom.window.close();
    Object.assign(globalThis,previous);
  });

  const info=Promise.withResolvers<any>();
  const first=Promise.withResolvers<Response>();
  const requests:any[]=[];
  t.mock.method(globalThis,'fetch',async (_url,init)=>{
    requests.push(JSON.parse(String(init.body)));
    if(requests.length===1)return first.promise;
    if(requests.length===2)return new Response(null,{status:503});
    return Response.json({release_id:'archive',results:[]});
  });
  const client={request:async kind=>kind==='info'?info.promise:{total:0,rows:[],next:null}};
  const changes:any[]=[];
  function Harness({query}:{query:string}){
    const [nav,setNav]=React.useState(()=>readArchiveNavigation(query));
    return React.createElement(Workspace,{nav,client,rawBase:'https://archive.test/',navigate:change=>{
      changes.push(change);
      setNav(prev=>({...prev,...change}));
    }});
  }
  await act(async()=>root.render(React.createElement(Harness,{query:'?mode=passages&q=health'})));
  assert.equal(requests.length,1);
  assert.match(container.textContent!,/Loading passage search results/);
  assert.equal(container.querySelector('[role=alert]'),null);
  await act(async()=>first.resolve(Response.json({release_id:'index',results:[]})));
  assert.ok(container.querySelector('[data-archive-passage-results]'));
  assert.doesNotMatch(container.textContent!,/different archive release/);
  await act(async()=>info.resolve({releaseId:'archive',committees:[],facets:[]}));
  assert.match(container.textContent!,/different archive release/);
  assert.equal(requests.length,1);

  await act(async()=>root.render(React.createElement(Harness,{key:'metadata',query:'?q=missing&offset=30'})));
  const button=Array.from(container.querySelectorAll('button')).find(b=>b.textContent==='Search inside full document text');
  assert.ok(button);
  assert.equal(requests.length,1,'metadata queries stay local');
  await act(async()=>button.click());
  assert.equal(changes.at(-1).mode,'passages');
  assert.equal(changes.at(-1).offset,0);
  assert.deepEqual(requests.slice(1).map(r=>[r.q,r.mode]),[['missing','hybrid'],['missing','fulltext']]);
  assert.match(container.querySelector('[data-passage-mode="fulltext"]')!.textContent!,/keyword.*unavailable/);
  assert.doesNotMatch(container.textContent!,/different archive release/);

  // Citation lookups do not show the keyword mode banner.
  await act(async()=>root.render(React.createElement(Harness,{key:'cite',query:'?mode=passages&q=cited_reference:bill:118-hr-1'})));
  assert.ok(container.querySelector('[data-archive-passage-results]'));
  assert.equal(container.querySelector('[data-passage-mode]'),null);
  assert.doesNotMatch(container.textContent!,/Searched by keyword/);
});

test('partial-match banner renders only when partial rows appear on the current page',async t=>{
  const {Workspace,readArchiveNavigation}=await workspaceModule();
  const dom=new JSDOM('<div id="root"></div>',{url:'https://archive.test/'});
  const previous={window:globalThis.window,document:globalThis.document,IS_REACT_ACT_ENVIRONMENT:globalThis.IS_REACT_ACT_ENVIRONMENT};
  Object.assign(globalThis,{window:dom.window,document:dom.window.document,IS_REACT_ACT_ENVIRONMENT:true});
  const container=document.getElementById('root')!;
  const root=createRoot(container);
  t.after(async()=>{
    await act(async()=>root.unmount());
    dom.window.close();
    Object.assign(globalThis,previous);
  });

  const sampleRow=(list_row:number,title:string)=>({
    list_row,title,filename:`doc-${list_row}.pdf`,format:'pdf',document_kind:[],committee_keys:[],
    chambers:[],congress:119,document_date:'2025-01-01',first_captured:'2025-01-02',date_kind:'captured',saved_kind:'original',
  });
  let searchResult:any={total:3,partialCount:2,rows:[],next:null};
  const client={request:async(kind:string)=>kind==='info'?{releaseId:'archive',committees:[],facets:[]}:searchResult};
  function Harness({query}:{query:string}){
    const [nav,setNav]=React.useState(()=>readArchiveNavigation(query));
    return React.createElement(Workspace,{nav,client,rawBase:'https://archive.test/',navigate:change=>setNav(prev=>({...prev,...change}))});
  }

  // Out-of-range offset: partialCount > 0 but 0 rows on page -> no partial banner.
  await act(async()=>root.render(React.createElement(Harness,{key:'oob',query:'?q=medicaid+eligibility&offset=999'})));
  assert.doesNotMatch(container.textContent!,/Partial matches/);

  // Exact-only page (1 exact on page, 2 partials on later page) -> no partial banner.
  searchResult={total:3,partialCount:2,rows:[sampleRow(0,'Medicaid eligibility')],next:1};
  await act(async()=>root.render(React.createElement(Harness,{key:'exact-only',query:'?q=medicaid+eligibility&offset=0'})));
  assert.doesNotMatch(container.textContent!,/Partial matches/);

  // Mixed page (1 exact + 1 partial on page) -> partial banner renders.
  searchResult={total:3,partialCount:2,rows:[sampleRow(0,'Medicaid eligibility'),sampleRow(1,'Medicaid')],next:2};
  await act(async()=>root.render(React.createElement(Harness,{key:'mixed',query:'?q=medicaid+eligibility&offset=0'})));
  assert.match(container.textContent!,/Partial matches \(2\)/);
});

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {writeObject} from "./archive-object.mjs";
import {readFile,mkdtemp,rm,writeFile,mkdir} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {startArchiveServer} from './archive-server.mjs';
import {verifyArchive} from './verify-archive.mjs';
import {writeTargets,checkTargets} from './archive-targets.mjs';
import {browserDependency,routeWhileOpen} from './archive-browser.mjs';

test('the site pins the one playwright that contract:archive loads',async()=>{
  const pin=JSON.parse(await readFile(new URL('../package.json',import.meta.url))).devDependencies.playwright;
  assert.match(pin??'',/^\d+\.\d+\.\d+$/,'playwright needs an exact site devDependency');
  const {chromium}=browserDependency('playwright');
  assert.equal(typeof chromium.launch,'function');
  const installed=JSON.parse(await readFile(new URL('../node_modules/playwright/package.json',import.meta.url))).version;
  assert.equal(installed,pin);
});

test('canary refuses unsafe transport before opening a reader',async()=>{
  await assert.rejects(verifyArchive({pointerUrl:'http://public.test/manifest.json'}),/HTTPS/i);
  await assert.rejects(verifyArchive({pointerUrl:'http://user:secret@localhost/manifest.json',local:true}),/credential|public/i);
});

test('targets require both real devices and measured worker heap',async()=>{
  const folder=await mkdtemp(join(tmpdir(),'archive-targets-'));try{
    const output=join(folder,'targets.json');
    const sample={releaseId:'ab'.repeat(32),startupMs:20,searchMs:2,detailMs:3,heapBytes:40,workerHeapBytes:20};
    await assert.rejects(writeTargets({measurements:[{deviceClass:'phone-profile',samples:[sample]}],ceilings:{startupMs:25,searchMs:5,detailMs:5,heapBytes:50},output}),/real.phone|real.desktop/i);
    const measurements=['real-phone','real-desktop'].map(deviceClass=>({deviceClass,samples:[sample]}));
    await assert.rejects(writeTargets({measurements,ceilings:{startupMs:1,searchMs:5,detailMs:5,heapBytes:50},output}),/startup/i);
    await writeTargets({measurements,ceilings:{startupMs:25,searchMs:5,detailMs:5,heapBytes:50},output});
    const targets=JSON.parse(await readFile(output));assert.equal(targets.status,'owner-approved');assert.equal(targets.devices.length,2);
    assert.throws(()=>checkTargets({...sample,startupMs:26},targets),/startup/i);
    assert.throws(()=>checkTargets(sample,{status:'measured',ceilings:{}}),/target/i);
  }finally{await rm(folder,{recursive:true,force:true});}
});

test('canary checks pointer caching and one global deadline',async()=>{
  await assert.rejects(verifyArchive({pointerUrl:'https://public.test/manifest.json',fetcher:async()=>Response.json({release_id:'ab'.repeat(32)})}),/no-store/);
  await assert.rejects(verifyArchive({pointerUrl:'https://public.test/manifest.json',deadlineMs:15,fetcher:async(_url,options)=>new Promise((_,reject)=>{options.signal.addEventListener('abort',()=>reject(options.signal.reason),{once:true});})}),/deadline/);
});

test('pinned candidate canaries still check live pointer cache policy',async()=>{
  await assert.rejects(verifyArchive({pointerUrl:'https://public.test/manifest.json',releaseId:'ab'.repeat(32),fetcher:async()=>Response.json({release_id:'cd'.repeat(32)})}),/no-store/);
});



test('the canary refuses unsupported pointers before assets, including pinned candidates',async()=>{
  const old=JSON.parse(await readFile(new URL('./fixtures/old-viewer-pointer.json',import.meta.url),'utf8'));
  const pointerUrl='https://public.test/viewer-publications/manifest.json';
  for(const releaseId of [undefined,'ab'.repeat(32)])for(const pointer of [old,{unexpected:'shape'},{release_id:'invalid'}]){
    const requests=[];
    await assert.rejects(verifyArchive({pointerUrl,releaseId,fetcher:async address=>{
      requests.push(String(address));return Response.json(pointer,{headers:{'Cache-Control':'no-store'}});
    }}),/Invalid live archive pointer/);
    assert.deepEqual(requests,[pointerUrl]);
  }
});

for(const origin of [{kind:'model'},{kind:'model',display_only:false}])test(`provisional targets bind five emulated runs to ${JSON.stringify(origin)} and keep each profile median`,async()=>{
  const folder=await mkdtemp(join(tmpdir(),'archive-seed-targets-'));try{
    const {measurementProfiles,readTargets}=await import('./archive-targets.mjs');
    const harnessCommit='a'.repeat(40);
    const measurements=['phone','desktop'].map((kind,index)=>({deviceClass:kind+'-profile',basis:'emulated',profile:measurementProfiles[kind],harnessCommit,origin,
      samples:[10,20,30,40,100].map(startupMs=>({releaseId:'ab'.repeat(32),startupMs:startupMs*(index?1:2),searchMs:2,detailMs:3,heapBytes:40,workerHeapBytes:20}))}));
    const output=join(folder,'targets.json');
    await assert.rejects(writeTargets({measurements:measurements.map(r=>({...r,samples:r.samples.slice(1)})),basis:'emulated',harnessCommit,output}),/five|5/i);
    await assert.rejects(writeTargets({measurements:measurements.map(r=>({...r,origin:{kind:'model',display_only:true}})),basis:'emulated',harnessCommit,output}),/origin/i);
    await assert.rejects(writeTargets({measurements:measurements.map(r=>({...r,origin:{kind:'seed_v5',display_only:true}})),basis:'emulated',harnessCommit,output}),/origin/i);
    await writeTargets({measurements,basis:'emulated',harnessCommit,output});
    const targets=await readTargets(output);assert.equal(targets.status,'provisional-emulated');assert.equal(targets.basis,'emulated');
    assert.equal(targets.profile.phone.ceilings.startupMs,90);assert.equal(targets.profile.desktop.ceilings.startupMs,45);
    assert.equal(targets.ceilings.startupMs,90);assert.equal(targets.raw_runs.phone.length,5);assert.equal(targets.harness_commit,harnessCommit);
    const sample=measurements[1].samples[2];checkTargets(sample,targets,origin,'desktop');
    const {checkTargetRelease}=await import('./archive-targets.mjs');
    checkTargetRelease(sample.releaseId,targets,origin);
    assert.throws(()=>checkTargetRelease('cd'.repeat(32),targets,origin),/different release/);
    assert.throws(()=>checkTargetRelease(sample.releaseId,targets,{kind:'model',display_only:true}),/model|origin/i);
    assert.throws(()=>checkTargets({...sample,startupMs:50},targets,origin,'desktop'),/startup/);
    for(const other of [undefined,{kind:'unknown'},{kind:'model',display_only:true},{kind:'seed_v5',display_only:false},{kind:'seed_v5',display_only:true}])assert.throws(()=>checkTargets(sample,targets,other),/model|origin/i);
    assert.throws(()=>checkTargets(sample,{status:'measured',ceilings:targets.ceilings},origin),/target/i);
    const broken={...targets,raw_runs:{...targets.raw_runs,phone:targets.raw_runs.phone.slice(1)}};
    const invalid=join(folder,'invalid.json');await (await import('node:fs/promises')).writeFile(invalid,JSON.stringify(broken));
    await assert.rejects(readTargets(invalid),/five|5/i);
  }finally{await rm(folder,{recursive:true,force:true});}
});

test('measurement argument errors refuse before opening a release or browser',async()=>{
  const {measureArchive}=await import('./measure-archive.mjs');
  await assert.rejects(measureArchive({release:'/missing/not-opened',dist:'/missing/not-opened'}),/harness.commit/i);
  await assert.rejects(measureArchive({release:'/missing/not-opened',repeats:'0','harness-commit':'a'.repeat(40)}),/repetitions/i);
});

test('provisional targets refuse a different release identity and CLI validation reuses the shared policy',async()=>{
  const {measurementProfiles,validateTargetFile}=await import('./archive-targets.mjs');
  const folder=await mkdtemp(join(tmpdir(),'archive-target-identity-'));try{
    const origin={kind:'model',display_only:false},harnessCommit='b'.repeat(40),releaseId='cd'.repeat(32);
    const sample={releaseId,startupMs:10,searchMs:2,detailMs:3,heapBytes:40,workerHeapBytes:20};
    const measurements=['phone','desktop'].map(kind=>({deviceClass:kind+'-profile',basis:'emulated',profile:measurementProfiles[kind],harnessCommit,origin,samples:Array.from({length:5},()=>({...sample}))}));
    const output=join(folder,'targets.json'),targets=await writeTargets({measurements,basis:'emulated',harnessCommit,output});
    assert.throws(()=>checkTargets({...sample,releaseId:'ab'.repeat(32)},targets,origin),/release|identity/i);
    assert.deepEqual(await validateTargetFile(output,origin),{status:'provisional-emulated',basis:'emulated',measured_release_id:releaseId});
    await assert.rejects(validateTargetFile(output,{kind:'model',display_only:true}),/model|origin/i);
    await assert.rejects(validateTargetFile(output,{kind:'seed_v5',display_only:true}),/model|origin/i);
  }finally{await rm(folder,{recursive:true,force:true});}
});


test('Node canary keeps its decoded budget without applying browser runtime ceilings',async()=>{
  const server=await startArchiveServer({release:fileURLToPath(new URL('../../../model/fixtures/archive-contract/current',import.meta.url))});
  const targets={version:1,status:'owner-approved',basis:'real-device',ceilings:{startupMs:1,searchMs:1,detailMs:1,heapBytes:1}};
  try{
    const options={pointerUrl:server.pointerUrl,releaseId:server.manifest.release_id,local:true,checkSaved:false,targets};
    const receipt=await verifyArchive(options);
    assert.equal(receipt.status,'incomplete');assert.equal(receipt.savedCopyChecked,false);
    assert(receipt.estimatedListPeakBytes>targets.ceilings.heapBytes);
    assert.throws(()=>checkTargets({releaseId:server.manifest.release_id,startupMs:2,searchMs:2,detailMs:2,heapBytes:2},targets,server.manifest.origin),/startupMs/);
    await assert.rejects(verifyArchive({...options,heapBytes:1}),/budget|allowance|limit|bytes/i);
  }finally{await server.close();}
});

test('the public canary names the explorer origin so the host returns CORS headers',async()=>{
  const pointer=JSON.parse(await readFile(new URL('./fixtures/old-viewer-pointer.json',import.meta.url),'utf8'));
  const origins=[];
  await assert.rejects(verifyArchive({pointerUrl:'https://public.test/viewer-publications/manifest.json',fetcher:async(_address,options)=>{
    origins.push(options.headers?.Origin);return Response.json(pointer,{headers:{'Cache-Control':'no-store'}});
  }}),/Invalid live archive pointer/);
  assert.deepEqual(origins,['https://civictechdc.github.io']);
});


for(const origin of [{kind:'model'},{kind:'model',display_only:false}])test('raw model target validation derives actual identity and refuses mixed candidates',async()=>{
  const {measurementProfiles,validateTargetFile,checkTargetRelease}=await import('./archive-targets.mjs');
  const folder=await mkdtemp(join(tmpdir(),'archive-model-targets-'));try{
    const releaseId='de'.repeat(32),harnessCommit='c'.repeat(40);
    const sample={releaseId,startupMs:10,searchMs:2,detailMs:3,heapBytes:40,workerHeapBytes:20};
    const measurements=['phone','desktop'].map(kind=>({deviceClass:kind+'-profile',basis:'emulated',profile:measurementProfiles[kind],harnessCommit,origin,samples:Array.from({length:5},()=>({...sample}))}));
    const output=join(folder,'targets.json');
    const mixed=measurements.map((receipt,index)=>({...receipt,samples:receipt.samples.map(sample=>({...sample,releaseId:index?'ef'.repeat(32):releaseId}))}));
    await assert.rejects(writeTargets({measurements:mixed,basis:'emulated',harnessCommit,output}),/same release/);
    const targets=await writeTargets({measurements,basis:'emulated',harnessCommit,output});
    assert.equal(targets.ceilings.startupMs,15);assert.equal(targets.profile.phone.ceilings.heapBytes,60);
    assert.deepEqual(await validateTargetFile(output,origin),{status:'provisional-emulated',basis:'emulated',measured_release_id:releaseId});
    assert.throws(()=>checkTargetRelease('ef'.repeat(32),targets,origin),/different release/);
    assert.throws(()=>checkTargets({...sample,heapBytes:61},targets,origin,'phone'),/heapBytes/);
    assert.equal(Object.hasOwn(targets,'measured_release_id'),false);
  }finally{await rm(folder,{recursive:true,force:true});}
});

test('routeWhileOpen ignores worker fulfill disposal during context or browser close and rethrows while open',async()=>{
  const {EventEmitter}=await import('node:events');
  function fakeHarness(){
    const browser=Object.assign(new EventEmitter(),{
      connected:true,
      isConnected(){return this.connected;},
      async close(){
        await this.onBeforeClose?.();
        this.connected=false;
        this.emit('disconnected');
      },
    });
    const pages=[];
    const context=Object.assign(new EventEmitter(),{
      routes:[],
      browser(){return browser;},
      pages(){return pages;},
      async route(_matcher,handler){this.routes.push(handler);},
      async close(){
        await this.onBeforeClose?.();
        this.emit('close');
      },
    });
    const page=Object.assign(new EventEmitter(),{
      closed:false,
      context(){return context;},
      isClosed(){return this.closed;},
      routes:[],
      async route(_matcher,handler){this.routes.push(handler);},
      async close(){
        await this.onBeforeClose?.();
        this.closed=true;
        const idx=pages.indexOf(this);if(idx>=0)pages.splice(idx,1);
        this.emit('close');
      },
    });
    pages.push(page);
    return {browser,context,page};
  }
  const workerRoute={request:()=>({frame:()=>null})};

  // 1. Open context/page: errors must NOT be masked.
  {
    const {context}=fakeHarness();
    await routeWhileOpen(context,'**/*',async()=>{throw new Error('real fixture failure');});
    await assert.rejects(context.routes[0](workerRoute),/real fixture failure/);
  }

  // 2. Worker request failing mid-context.close() BEFORE 'close' event arrives on client.
  {
    const {context}=fakeHarness();
    let inFlight;
    await routeWhileOpen(context,'**/*',async()=>{
      await new Promise(resolve=>{context.onBeforeClose=resolve;});
      throw new Error('route.fulfill: Fetch response has been disposed');
    });
    inFlight=context.routes[0](workerRoute);
    await context.close();
    await inFlight;
  }

  // 3. Worker request failing mid-browser.close() BEFORE 'close'/'disconnected' event arrives.
  {
    const {browser,context}=fakeHarness();
    await routeWhileOpen(context,'**/*',async()=>{
      await new Promise(resolve=>{browser.onBeforeClose=resolve;});
      throw new Error('route.fulfill: Fetch response has been disposed');
    });
    const inFlight=context.routes[0](workerRoute);
    await browser.close();
    await inFlight;
  }

  // 4. Worker request routed on context failing when its sole page is closing.
  {
    const {context,page}=fakeHarness();
    await routeWhileOpen(context,'**/*',async()=>{
      await new Promise(resolve=>{page.onBeforeClose=resolve;});
      throw new Error('Target page, context or browser has been closed');
    });
    const inFlight=context.routes[0](workerRoute);
    await page.close();
    await inFlight;
  }

  // 5. Two-tab context: closing one tab does NOT mask worker route errors while the second tab remains open.
  {
    const {context,page}=fakeHarness();
    const secondPage=Object.assign(new EventEmitter(),{
      closed:false,
      context(){return context;},
      isClosed(){return this.closed;},
    });
    context.pages().push(secondPage);
    context.emit('page',secondPage);
    await routeWhileOpen(context,'**/*',async()=>{throw new Error('real second-tab failure');});
    await page.close();
    await assert.rejects(context.routes[0](workerRoute),/real second-tab failure/);
  }
});

test('reuse copies only identical objects and leaves the previous archive independent',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'archive-reuse-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const previous=join(dir,'prior'), bytes=Buffer.from('{"id":1}');
  await mkdir(previous);
  await writeFile(join(previous,'a.json'),bytes);
  assert.equal(await writeObject(dir,'a.json',bytes,previous),true);
  await writeFile(join(dir,'a.json'),'new');
  assert.deepEqual(await readFile(join(previous,'a.json')),bytes);
  assert.equal(await writeObject(dir,'b.json',bytes,previous),false);
  assert.deepEqual(await readFile(join(dir,'b.json')),bytes);
  await assert.rejects(writeObject(dir,'a.json',Buffer.from('corrupt'),previous),/differs/);
});

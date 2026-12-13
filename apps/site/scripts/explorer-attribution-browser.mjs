// Narrow Chromium check of the real components, including navigation without
// remounting, content-addressed reads, stale details, and a failed retry.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {build} from 'esbuild';
import {chromium} from 'playwright';
import {sha256} from './explorer-archive-inputs.mjs';

const origin='https://explorer.test/';
const witnessKey='a1'.repeat(8),body='31'.repeat(32),source='42'.repeat(8);
const meta={available:true,releaseId:'public',publishedAt:'2026-11-22',scopeHash:sha256('approved')};
const value=JSON.stringify({...meta,witnessKeys:[witnessKey],organizationBadges:{},
  sources:{[body]:{link_key:source,list_row:1,title:'Original filing',witnessKeys:[witnessKey]}},
  grants:[{claim_id:'grant',witness_key:witnessKey,body_sha:body,evidence_quote:'Original quotation',
    funding_source:'Example Agency',attachment_status:'accepted_at_appearance',disclosure_type:'federal_grant_contract'}],
  careerClaims:[]});
const summary={...meta,status:'verified',grants:1,career:0,ref:[sha256(value),Buffer.byteLength(value)]};
const bundle=await build({stdin:{resolveDir:process.cwd(),loader:'tsx',contents:`
  import {createRoot} from 'react-dom/client';
  import {WitnessDetail} from './src/components/explorer/archive/WitnessDetail.tsx';
  import {HearingDetail} from './src/components/explorer/archive/HearingDetail.tsx';
  const root=createRoot(document.getElementById('root'));
  window.roster=attribution=>root.render(<HearingDetail meeting={{
    event_id:110820,title:'Public hearing',witnesses:[{name:'Roster witness',
    witness_key:'740d538829a209a8',person_key:'K000395',matched_bioguide_id:'K000395',
    bioguide_id:attribution==='verified'?null:'KOOO395',match_basis:'name_chamber',
    preparedIdentity:attribution && {attribution}}]}}/>);
  window.show=(attribution,preparedDisclosures)=>root.render(<WitnessDetail
    witness={{witness_key:${JSON.stringify(witnessKey)},name:'Sample witness',matched_bioguide_id:'S000001',
      appearances:[{title:'Public hearing',event_id:12345,meeting_date:'2025-04-02'}],
      preparedIdentity:attribution && {attribution,entities:[],witnessDecisions:[]},preparedDisclosures}}
    onHearing={()=>{}} onMember={()=>{}}/>);`},
  jsx:'automatic',bundle:true,write:false,
  define:{'import.meta.env':JSON.stringify({PUBLIC_WITNESS_PILOT_URL:origin}),'process.env.NODE_ENV':'"production"'}});
const css=(await Promise.all(['tokens','global','explorer','archive'].map(
  name=>readFile('src/styles/'+name+'.css','utf8')))).join('\n');
export async function checkAttribution(browser,screenshots) {
  for (const viewport of [{width:1366,height:900},{width:390,height:844}]) {
    const page=await browser.newPage({viewport});
    const requests=[];
    page.setDefaultTimeout(4000);
    await page.route('**/*',route=>{
      const url=route.request().url();
      if(url===origin)return route.fulfill({contentType:'text/html',
        body:'<!doctype html><style>'+css+'</style><main class="archive-workspace" id="root"></main>'});
      requests.push(url);
      if(url===origin+'objects/'+summary.ref[0]+'.json')return route.fulfill({body:value,contentType:'application/json'});
      return route.fulfill({status:404});
    });
    await page.goto(origin);
    await page.addScriptTag({content:bundle.outputFiles[0].text});
    async function show(attribution,data) {
      await page.evaluate(([status,record])=>{
        window.show(status,record);
        return new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())));
      },[attribution,data]);
    }
    const text=()=>page.locator('main').textContent();
    const open=()=>page.getByText('Show funding disclosures',{exact:false}).click();
    for (const status of ['verified','held',null]) {
      await page.evaluate(value=>window.roster(value),status);
      await page.locator('a[href*="person=K000395"]').waitFor();
      await page.locator('a[href*="member=K000395"]').waitFor({state:status==='verified'?'visible':'detached'});
    }
    await show('verified',summary);
    assert.equal(requests.length,0);
    await open();
    await page.getByText('Example Agency',{exact:true}).waitFor();
    assert.equal(requests.length,1);
    assert((await page.locator('a[href*="'+source+'"]').count())>0);
    await show('held',summary);
    assert.match(await text(),/Public hearing/);
    assert.doesNotMatch(await text(),/Example Agency|View member profile|Show funding|S000001|Find related/);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if(screenshots)await page.screenshot({path:join(screenshots,'held-'+viewport.width+'.png')});
    await show(undefined,undefined);
    assert.doesNotMatch(await text(),/Example Agency|View member profile|Show funding|S000001|Find related/);
    await show('verified',{...summary,scopeHash:sha256('other')});
    await open();
    await page.getByRole('alert').waitFor();
    assert.doesNotMatch(await text(),/Example Agency/);
    assert.equal(requests.length,1);
    await show('verified',{...summary,ref:[sha256('missing'),50]});
    await open();
    await page.getByRole('alert').waitFor();
    await page.getByText('Try again',{exact:true}).click();
    await page.getByRole('alert').waitFor();
    assert.equal(requests.length,3);
    assert(requests.every(url=>url.startsWith(origin+'objects/')));
    await show('held',{...summary,appearanceOnly:true});
    await open();
    await page.getByText('Example Agency',{exact:true}).waitFor();
    assert.match(await text(),/only to this appearance/);
    assert.equal(requests.length,3);
    console.log(viewport.width,'verified claim, hold, missing source, stale response, retry and direct appearance passed');
    await page.close();
  }
}

if (import.meta.url===pathToFileURL(process.argv[1]).href) {
  const browser=await chromium.launch();
  try {await checkAttribution(browser,process.argv[2]);} finally {await browser.close();}
}

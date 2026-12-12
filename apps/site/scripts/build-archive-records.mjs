// Build a complete release-bound lookup beside the retained Parquet archive.
// node --max-old-space-size=8192 scripts/build-archive-records.mjs --release DIR --output NEW_DIR
// An incremental update can add retired keys (--key-update-for EXISTING_DIR) or
// person document search (--person-search-update-for EXISTING_DIR).
// That incremental output shares the base generation's objects. Copy immutable objects before
// selecting selector.json, retain the prior generation for pinned pages, and serve JSON with
// normal HTTP compression. PUBLIC_WITNESS_PILOT_URL selects the companion, and
// PUBLIC_WITNESS_PILOT_KEYS=* enables the complete archive lookup in the site build.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdir, mkdtemp, readFile, rename, rm, writeFile} from 'node:fs/promises';
import {dirname, join, resolve} from 'node:path';
import {parseArgs} from 'node:util';
import {parquetMetadataAsync, parquetReadObjects, parquetSchema} from 'hyparquet';
import {compressors} from 'hyparquet-compressors';
import {openArchive, detailProjection,formatRetiredVersions} from '../src/components/explorer/reader/archive.ts';
import {createArchiveEntities} from '../src/components/explorer/reader/archive-entities.ts';
import {indexCommittees} from '../src/components/explorer/archive/archive-metadata.ts';
import {startArchiveServer} from './archive-server.mjs';
import {memberLinks} from './member-hearing-context.mjs';
import {readAttribution} from './explorer-attribution.mjs';
import {writeObject} from './archive-object.mjs';
import {recordingLinks} from './document-relations.mjs';
import {publishPersonDocuments} from './archive-person-documents.mjs';

const {values} = parseArgs({options:{attribution:{type:'string'},'attribution-sha256':{type:'string'},'disclosures-sha256':{type:'string'},'reuse-objects':{type:'string'},release:{type:'string'},output:{type:'string'},'key-update-for':{type:'string'},'person-search-update-for':{type:'string'}}});
assert(values.release && values.output, 'Supply --release DIR and --output NEW_DIR');
const directory=resolve(values.release), output=resolve(values.output);
assert(output!==directory && !output.startsWith(directory+'/'), 'Output overlaps the release');
await mkdir(dirname(output),{recursive:true});
const stage=await mkdtemp(join(dirname(output),'.archive-records-'));
await mkdir(join(stage,'objects'));
let server;
const hash=bytes=>createHash('sha256').update(bytes).digest('hex');
const asJSON=value=>JSON.stringify(value,(_k,item)=>{
  if (item instanceof Uint8Array) return Buffer.from(item).toString('hex');
  if (typeof item==='bigint') {assert(Number.isSafeInteger(Number(item)));return Number(item);}
  return item;
});
const indexRows=(rows,key)=>{
  const map=new Map();
  for (const row of rows) {assert(!map.has(row[key]),'Duplicate '+key);map.set(row[key],row);}
  return map;
};
const bucket=key=>key.slice(-2);
const stats={documents:0,sources:0,recoveries:0,people:0,aliases:0,links:0,objects:0,reused:0,bytes:0,maxBytes:0};
const maximumBytes=16*1024*1024;
const blockTarget=64*1024;
const rowsPerDirectory=1024;
async function bytesObject(bytes) {
  assert(bytes.length>0 && bytes.length<=maximumBytes,'Oversized archive record block ('+bytes.length+' bytes)');
  const sha=hash(bytes);
  if (await writeObject(join(stage,'objects'),sha+'.json',bytes,values['reuse-objects'])) stats.reused++;
  stats.objects++;stats.bytes+=bytes.length;stats.maxBytes=Math.max(stats.maxBytes,bytes.length);
  return [sha,bytes.length];
}
const object=value=>bytesObject(Buffer.from(asJSON(value)));
function blocks() {
  // Bound every response by its encoded size. A large individual record gets a separate block.
  let fragments=[], size=0, first;
  const ranges=[];
  async function flush(){
    if (!fragments.length) return;
    const ref=await bytesObject(Buffer.from('{'+fragments.join(',')+'}'));
    ranges.push([first,ref]);fragments=[];size=0;
  }
  return {
    async add(key,value) {
      const pair=JSON.stringify(String(key))+':'+asJSON(value), bytes=Buffer.byteLength(pair);
      if (size+bytes>blockTarget) await flush();
      if (!fragments.length) first=key;
      fragments.push(pair);size+=bytes+1;
    },
    async finish(){await flush();return ranges;},
  };
}
const pick=(record,keys)=>Object.fromEntries(keys.filter(k=>Object.hasOwn(record,k)).map(k=>[k,record[k]]));
function compactDocument(opened,releaseId,versions) {
  const {document,detail,sources,recoveries,detailShard,relation_states}=opened;
  const meetings=opened.meetings.map(m=>({...pick(m,['event_id','title','meeting_date','status']),
    recordings:recordingLinks(m)}));
  return {entry:{document,detail,sources,recoveries,detailShard,releaseId},meetings,versions,relation_states,
    committees:opened.committees.map(c=>pick(c,['committee_key','system_code','current_name','name','thomas_id','parent_key','resolved_name','short_name','names','histories','display_name'])),
    subjects:opened.subjects.map(s=>pick(s,['subject_key','bill_id','nomination_id','citation','bill_type','bill_number','short_title','title'])),
    witnesses:opened.witnesses.map(w=>pick(w,['witness_key','person_key','name_key','name','display_name','rank','credentials','witness_type','organization'])),
    members:opened.members.map(m=>pick(m,['bioguide_id','name','party','state']))};
}
async function localTable(name,only) {
  const buf=await readFile(join(directory,name));
  const file=buf.buffer.slice(buf.byteOffset,buf.byteOffset+buf.byteLength);
  const metadata=await parquetMetadataAsync(file);
  const names=parquetSchema(metadata).children.map(c=>c.element.name);
  const columns=only?.(names);
  return parquetReadObjects({file,metadata,columns,compressors});
}
function committeeRecords(person,catalog) {
  const keys=new Set([...person.appearances,...person.documents].flatMap(x=>x.committee_keys??[]));
  const found=new Set();
  for (const key of keys) {
    const item=catalog.get(String(key).toLowerCase());
    if(!item || found.has(item)) continue;
    found.add(item);
    if(item.parent_key || item.parent_system_code) keys.add(item.parent_key??item.parent_system_code);
  }
  return [...found];
}
function addRetired(keyed,retired,row) {
  const keyHex=value=>value==null?null:Buffer.from(value).toString('hex');
  const find=k=>keyed[parseInt(bucket(k),16)][k];
  let redirects=0,removals=0;
  for(const item of retired) {
    const key=keyHex(item.link_key), next=keyHex(item.successor_key);
    const keys=keyed[parseInt(bucket(key),16)];
    // The archive always prefers its live mapping when a release also retains old history.
    if (Number.isSafeInteger(keys[key]))continue;
    assert(!Object.hasOwn(keys,key),'Duplicate retired key');
    if (next){
      const index=find(next);assert(Number.isSafeInteger(index),'Missing retired successor');
      keys[key]={redirect:index};redirects++;
    } else {
      const versions=(item.address_versions??[]).map(keyHex).filter(Boolean);
      const versionItems=formatRetiredVersions(versions.map(k=>{
        const index=find(k);return {key:k,doc:Number.isSafeInteger(index)?row(index):null};
      }));
      keys[key]={removed:{key,successor:null,lastRelease:String(item.last_release_id),
        lastFilename:item.last_filename??null,versions,versionItems}};removals++;
    }
  }
  return {redirects,removals};
}
async function readPrior(source,ref){
  assert(Array.isArray(ref)&&/^[a-f0-9]{64}$/.test(ref[0])&&Number.isSafeInteger(ref[1]));
  const buf=await readFile(join(source,'objects',ref[0]+'.json'));
  assert.equal(buf.length,ref[1]);assert.equal(hash(buf),ref[0]);return JSON.parse(buf);
}
async function finish(root,extra={}){
  const ref=await object(root);
  const selector={schema:1,release_id:root.release_id,scope:'archive',root:{path:'objects/'+ref[0]+'.json',sha256:ref[0],size:ref[1]}};
  await writeFile(join(stage,'selector.json'),JSON.stringify(selector));
  await rename(stage,output);console.log(JSON.stringify({releaseId:root.release_id,root:ref,...stats,...extra}));
}
function displayedRow(ctx,index,entry){
  const row=ctx.row(index);
  if(row.date_kind==='import_day'||(!row.title&&!row.filename)){
    const e=entry(index);
    Object.assign(row,{in_archive_since:e.detail.in_archive_since,removed_on:e.detail.removed_on,source_url:e.sources[0]?.url||e.recoveries[0]?.recovered_url||null});
  }
  return row;
}
async function build() {
  // The server verifies every original against the release manifest before our local bulk reads.
  server=await startArchiveServer({release:directory});
  const {manifest}=server, releaseId=manifest.release_id;
  const audit = values.attribution || values['attribution-sha256'] || values['disclosures-sha256']
    ? await readAttribution(values.attribution, values['attribution-sha256'], releaseId, values['disclosures-sha256'])
    : null;
  // A selected complete generation can gain retired-key history without rebuilding its documents.
  // The update carries only its replacement directories and selector. Serve immutable objects from both.
  const searchBase=values['person-search-update-for'];
  if(searchBase && values['key-update-for'])throw Error('Select one incremental update.');
  if(values['key-update-for']){
    const source=resolve(values['key-update-for']);
    const prior=JSON.parse(await readFile(join(source,'selector.json')));
    assert.equal(prior.scope,'archive');assert.equal(prior.release_id,releaseId);
    const root=await readPrior(source,[prior.root.sha256,prior.root.size]);
    assert.equal(root.schema,2);assert.equal(root.release_id,releaseId);
    assert(!root.includesRetired,'The selected generation already contains retired keys.');
    const keyed=Array.from({length:256},()=>Object.create(null));
    for(const [suffix,ref] of Object.entries(root.links)) keyed[parseInt(suffix,16)]=await readPrior(source,ref);
    const found=manifest.files.some(f=>f.name==='retired_links.parquet');
    const retired=found?await localTable('retired_links.parquet'):[];
    const labels=await localTable('list.parquet',()=>['title','filename','format','first_captured','hidden','print_number']);
    Object.assign(stats,addRetired(keyed,retired,index=>labels[index]));
    for(let i=0;i<keyed.length;i++) if(Object.keys(keyed[i]).length)root.links[i.toString(16).padStart(2,'0')]=await object(keyed[i]);
    root.includesRetired=true;
    return finish(root,{extendsRoot:prior.root.sha256});
  }
  const counts=Object.fromEntries(manifest.files.filter(f=>f.name.endsWith('.parquet')).map(f=>[f.name.slice(0,-8),f.rows]));
  const logical=name=>manifest.files.filter(f=>f.name===name+'.parquet'||f.shard===name)
    .sort((a,b)=>(a.row_range?.[0]??0)-(b.row_range?.[0]??0));
  let ctx;
  await openArchive(server.pointerUrl,{requireCompleteRelations:true},base=>{
    ctx=base;return createArchiveEntities(base);
  });
  const memberDocumentsAllowed = audit
    ? memberLinks(await ctx.entity('witnesses'),audit).memberDocumentsAllowed : undefined;
  async function all(name,columns){
    const rows=[];
    for(const part of logical(name)) {
      assert.equal(part.row_range?.[0]??0,rows.length);
      const data=await localTable(part.name,columns);
      assert.equal(data.length,part.rows);
      for (const row of data) rows.push(row);
    }
    return rows;
  }
  // Incremental search publication reads only the list and the display columns. Other
  // verified objects remain shared with the selected immutable record generation.
  if(searchBase){
    const source=resolve(searchBase), prior=JSON.parse(await readFile(join(source,'selector.json')));
    assert.equal(prior.scope,'archive');assert.equal(prior.release_id,releaseId);
    const root=await readPrior(source,[prior.root.sha256,prior.root.size]);
    assert.equal(root.schema,2);assert.equal(root.release_id,releaseId);assert(!root.personSearch);
    assert.equal(root.personAttribution, audit?.pins.sha256, 'Verify membership against the original profile audit');
    const people=indexRows(await ctx.entity('people'),'person_key');
    const aliases=indexRows(await ctx.entity('person_aliases'),'old_person_key');
    const entities=createArchiveEntities({...ctx,memberDocumentsAllowed,personRecord:async k=>people.get(k),
      personAlias:async k=>{const a=aliases.get(k);return a?{status:a.status,successor:a.person_key}:null;}});
    const details=await all('detail',ns=>ns.filter(n=>['src_start','src_len','rec_start','rec_len','in_archive_since','removed_on'].includes(n)));
    const sources=await all('sources',ns=>ns.filter(n=>['list_row','url'].includes(n)));
    const recoveries=await all('recoveries',ns=>ns.filter(n=>['list_row','recovered_url'].includes(n)));
    function entry(index){
      const detail=details[index],source=detail.src_len?sources[detail.src_start]:null,recovery=detail.rec_len?recoveries[detail.rec_start]:null;
      assert(!detail.src_len || source?.list_row===index);assert(!detail.rec_len || recovery?.list_row===index);
      return {detail,sources:source?[source]:[],recoveries:recovery?[recovery]:[]};
    }
    const published=await publishPersonDocuments({ctx,entities,keys:[...people.keys(),...aliases.keys()],
      displayedRow:i=>displayedRow(ctx,i,entry),object,blocks,maximumBytes});
    root.personSearch=published.index;
    return finish(root,{extendsRoot:prior.root.sha256,personSearch:published.stats});
  }
  const details=await all('detail',names=>detailProjection(names,[...ctx.columns.keys()]));
  const sources=await all('sources'), recoveries=await all('recoveries'), detailParts=logical('detail');
  assert.equal(details.length,ctx.count);
  const rawPeople=await ctx.entity('people'), personMap=indexRows(rawPeople,'person_key');
  const orgMap=indexRows(await ctx.entity('organizations'),'org_id');
  function byColumn(rows,col,normalize=String){
    const map=new Map();
    for(const row of rows){
      const key=normalize(row[col]);if(!map.has(key))map.set(key,[]);
      map.get(key).push(row);
    }
    return map;
  }
  const witnessOrgRows=await ctx.entity('witness_organizations');
  const orgLinks=byColumn(witnessOrgRows,'org_id');
  const children=byColumn([...orgMap.values()],'parent_org_id');
  const externalIds=byColumn(await ctx.entity('organization_ids'),'org_id');
  const coverage=byColumn(await ctx.entity('meeting_coverage'),'event_id');
  const linksByWitness=new Map();
  for (const row of witnessOrgRows) {
    if (!linksByWitness.has(row.witness_key)) linksByWitness.set(row.witness_key,[]);
    linksByWitness.get(row.witness_key).push(row);
  }
  const keyed=Array.from({length:256},()=>Object.create(null));
  for(const l of await all('links')) {
    const k=Buffer.from(l.link_key).toString('hex'), group=keyed[parseInt(bucket(k),16)];
    assert(/^[0-9a-f]{16}$/.test(k) && Number.isSafeInteger(l.list_row) && l.list_row>=0 && l.list_row<ctx.count);
    assert(!Object.hasOwn(group,k)); group[k]=l.list_row;stats.links++;
  }
  const canonicalKeys=details.map((d,i)=>{
    const k=Buffer.from(d.link_key).toString('hex');assert.equal(keyed[parseInt(bucket(k),16)][k],i);return k;
  });
  const versionRows=new Map();
  for(let i=0;i<ctx.count;i++) for(const key of ctx.value('version_keys',i)??[]) {
    if(!versionRows.has(key)) versionRows.set(key,[]);
    versionRows.get(key).push(i);
  }
  function entry(i) {
    const detail=details[i];assert(detail);
    for(const k of ['src_start','src_len','rec_start','rec_len']) assert(Number.isSafeInteger(detail[k])&&detail[k]>=0);
    const src=sources.slice(detail.src_start,detail.src_start+detail.src_len);
    const rec=recoveries.slice(detail.rec_start,detail.rec_start+detail.rec_len);
    assert.equal(src.length,detail.src_len);assert.equal(rec.length,detail.rec_len);
    assert(src.every(s=>s.list_row===i)&&rec.every(s=>s.list_row===i));
    const shard=detailParts.find(p=>!p.row_range||p.row_range[0]<=i&&i<p.row_range[1]);
    return {document:ctx.row(i),detail,sources:src,recoveries:rec,detailShard:{name:shard.name,rowStart:shard.row_range?.[0]??0}};
  }
  function versions(i) {
    const indexes=new Set((ctx.value('version_keys',i)??[]).flatMap(k=>versionRows.get(k)??[]));
    const rows=[...indexes].map(idx=>displayedRow(ctx,idx,entry));
    const day=value=>value instanceof Date?value.toISOString().slice(0,10):String(value??'').slice(0,10);
    return rows.sort((a,b)=>day(b.first_captured).localeCompare(day(a.first_captured))||a.list_row-b.list_row);
  }
  const entities=createArchiveEntities({...ctx,memberDocumentsAllowed,
    personRecord:async k=>personMap.get(k),orgRecord:async k=>orgMap.get(k),
    orgChildren:async k=>children.get(k)??[],orgExternalIds:async k=>externalIds.get(k)??[],
    witnessOrgsByOrg:async k=>orgLinks.get(k)??[],meetingCoverage:async k=>coverage.get(k)??[],
    witnessOrgsByWitness:async keys=>keys.flatMap(k=>linksByWitness.get(k)??[]),
    entry:async i=>entry(i),versions:async i=>versions(i)});
  const root={schema:2,release_id:releaseId,personAttribution:audit?.pins.sha256,entityCounts:counts,rowsPerDirectory,people:{},links:{},rows:[]};
  const catalog=indexCommittees(await ctx.entity('committees'));
  const aliases=indexRows(await ctx.entity('person_aliases'),'old_person_key');
  const personBuckets=new Map();
  for(const key of [...personMap.keys(),...aliases.keys()]){
    assert(/^(?:[a-f0-9]{16}|[A-Z][0-9]{6})$/.test(key));
    if(!personBuckets.has(bucket(key))) personBuckets.set(bucket(key),new Set());
    personBuckets.get(bucket(key)).add(key);
  }
  for (const [id,keys] of [...personBuckets].sort()) {
    const group=blocks();
    for(const key of [...keys].sort()) {
      let record;
      if(personMap.has(key)){
        const person=await entities.getPerson(key);assert.equal(person.person_key,key);
        for(const d of person.documents) {d.link_key=canonicalKeys[d.list_row];assert(d.link_key);}
        // getPerson exposes the same appearances array under both names.
        delete person.hearings;
        record={status:'active',person,committees:committeeRecords(person,catalog)};
        stats.people++;
      } else {
        const a=aliases.get(key);
        if(a.status==='unambiguous') {assert(personMap.has(a.person_key));record={status:'redirected',target:a.person_key};}
        else if(a.status==='ambiguous') {assert(a.candidate_keys?.length>1);record={status:'ambiguous',candidates:a.candidate_keys};}
        else {assert.equal(a.status,'unresolved');record={status:'unresolved'};}
        stats.aliases++;
      }
      await group.add(key,record);
    }
    root.people[id]=await object(await group.finish());
  }
  assert.equal(stats.people,counts.people);
  assert.equal(stats.aliases+ [...aliases.keys()].filter(k=>personMap.has(k)).length,counts.person_aliases);
  console.error('Published '+stats.people+' active person records');
  Object.assign(stats,addRetired(keyed,await all('retired_links'),index=>ctx.row(index)));
  root.includesRetired=true;
  for(let i=0;i<keyed.length;i++) if(Object.keys(keyed[i]).length) root.links[i.toString(16).padStart(2,'0')]=await object(keyed[i]);
  for(let start=0;start<ctx.count;start+=rowsPerDirectory){
    const group=blocks();
    for(let i=start;i<Math.min(start+rowsPerDirectory,ctx.count);i++){
      const opened=await entities.openDocument(i);
      const rec=compactDocument(opened,releaseId,opened.versions);
      await group.add(i,rec);
      stats.documents++;stats.sources+=rec.entry.sources.length;stats.recoveries+=rec.entry.recoveries.length;
    }
    root.rows.push(await object(await group.finish()));
    if (root.rows.length%50===0) console.error('Published '+stats.documents+' documents');
  }
  assert.equal(stats.documents,ctx.count);assert.equal(stats.sources,sources.length);assert.equal(stats.recoveries,recoveries.length);
  // Each table uses the same public join and normalization logic as the browser.
  // Keep linked hearing and bill cards small; their own keys open their full records.
  const rawMeetings=await ctx.entity('meetings');
  const configs=[
    ['meeting',rawMeetings,r=>r.event_id,k=>entities.getMeeting(k)],
    ['committee',await ctx.entity('committees'),r=>r.committee_key??r.system_code,k=>entities.getCommittee(k)],
    ['member',await ctx.entity('members'),r=>r.bioguide_id,k=>entities.getMember(k)],
    ['organization',[...orgMap.values()],r=>r.org_id,k=>entities.getOrganization(k)],
    ['bill',await ctx.entity('bills'),r=>r.bill_id,k=>entities.getBill(k)],
    ['nomination',await ctx.entity('nominations'),r=>r.nomination_id,k=>entities.getNomination(k)],
    ['witness',await ctx.entity('witnesses'),r=>r.witness_key,k=>entities.getWitness(k)],
  ];
  root.entities={};stats.entities={};
  for(const [kind,records,identity,load] of configs){
    const keys=new Set(records.map(r=>{
      const key=identity(r);assert(key!=null,'Missing '+kind+' key');return String(key).toLowerCase();
    }));
    const groups=byColumn([...keys].map(key=>({key})),'key',bucket);
    const index={};const tally={keys:keys.size,served:0,oversize:[]};stats.entities[kind]=tally;
    for(const [suffix,groupKeys] of [...groups].sort()){
      const group=blocks();
      for(const key of groupKeys.map(r=>r.key).sort()){
        const entity=await load(key);assert(entity,kind+' '+key+' missing from its table');
        if(kind==='committee'||kind==='member'||kind==='bill'||kind==='nomination'){
          entity.hearings=entity.hearings.map(h=>pick(h,['event_id','meeting_key','title','meeting_date','name_matched',...(kind==='member'?['committee_keys']:[])]));
        }
        if(kind==='member'){
          // The member page displays linked bill labels and hearing cards.
          delete entity.witness_records;
          entity.sponsored_bills=entity.sponsored_bills.map(b=>pick(b,['subject_key','bill_id','citation','bill_type','bill_number','short_title','title']));
        }
        if(kind==='organization' || (kind==='witness' && entity.hearings===entity.appearances)) delete entity.hearings;
        const size=Buffer.byteLength(asJSON(entity));
        if(size>maximumBytes-1024){
          tally.oversize.push({key,size});continue;
        }
        await group.add(key,entity);tally.served++;
      }
      const ranges=await group.finish();
      if(ranges.length)index[suffix]=await object(ranges);
    }
    root.entities[kind]=await object(index);
    console.error('Published '+tally.served+' '+kind+' records; '+tally.oversize.length+' exceeded record limit');
  }
  const search=await publishPersonDocuments({ctx,entities,keys:[...personMap.keys(),...aliases.keys()],
    displayedRow:i=>displayedRow(ctx,i,entry),object,blocks,maximumBytes});
  root.personSearch=search.index;
  await finish(root,{personSearch:search.stats});
}
try {
  await build();
} finally {
  await server?.close();
  await rm(stage,{recursive:true,force:true});
}

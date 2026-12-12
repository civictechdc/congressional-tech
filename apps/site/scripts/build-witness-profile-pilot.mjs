// Produce preview-only, release-bound profiles from the site's own archive reader.
// node scripts/build-witness-profile-pilot.mjs --release DIR --output DIR --sample FILE
// Sample JSON: {release_id, keys:[...], document_keys:[...]}.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {mkdir, mkdtemp, readFile, rename, rm, writeFile} from 'node:fs/promises';
import {dirname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {parseArgs} from 'node:util';
import {indexCommittees} from '../src/components/explorer/archive/archive-metadata.ts';
import {startArchiveServer} from './archive-server.mjs';

const {values: args} = parseArgs({options:{
  release:{type:'string'}, output:{type:'string'}, sample:{type:'string'},
}});
for (const arg of ['release','output','sample']) assert(args[arg], 'Missing --'+arg);
const sample = JSON.parse(await readFile(args.sample, 'utf8'));
assert.match(sample.release_id, /^[0-9a-f]{64}$/);
assert(Array.isArray(sample.keys) && sample.keys.length > 0 && sample.keys.length < 100);
assert(new Set(sample.keys).size === sample.keys.length, 'Duplicate sample key');
for (const key of sample.keys) assert.match(key, /^(?:[A-Z]\d{6}|[0-9a-f]{16})$/);
assert(Array.isArray(sample.document_keys) && new Set(sample.document_keys).size === sample.document_keys.length);
for (const key of sample.document_keys) assert.match(key, /^[a-f0-9]{16}$/);

function sha256(bytes) {return createHash('sha256').update(bytes).digest('hex');}
function json(value) {
  return Buffer.from(JSON.stringify(value, (_key, item) => {
    if (item instanceof Uint8Array) return Buffer.from(item).toString('hex');
    if (typeof item === 'bigint') {
      assert(Number.isSafeInteger(Number(item)), 'Integer cannot be safely encoded');
      return Number(item);
    }
    return item;
  }));
}

// A Git revision is a useful producer identity only when its actual inputs are
// committed. Scope this check to source and dependency inputs used by this CLI.
const repo=resolve(dirname(fileURLToPath(import.meta.url)),'../../..');
const git=(...args)=>execFileSync('git',args,{cwd:repo,encoding:'utf8'}).trim();
const producerInputs=[
  'apps/site/scripts/build-witness-profile-pilot.mjs','apps/site/scripts/archive-server.mjs',
  'apps/site/src/components/explorer/reader','apps/site/src/components/explorer/archive/archive-metadata.ts',
  'apps/site/src/components/explorer/archive/search-config.ts','apps/site/src/data/congress_metadata.json',
  'apps/site/package-lock.json','model/registries/reader-limits.json',
  'packages/congress_shared/src/congress_shared/data/document-classifications.json',
];
git('ls-files','--error-unmatch',producerInputs[0]);
assert.equal(git('status','--porcelain','--',...producerInputs),'','Commit the exact producer inputs before building a generation');
const producer={version:1,revision:git('rev-parse','HEAD'),generator_sha256:sha256(await readFile(fileURLToPath(import.meta.url)))};

const out = resolve(args.output);
const directory = resolve(args.release);
assert(out !== directory && !out.startsWith(directory+'/'), 'Output overlaps release');
await mkdir(dirname(out), {recursive:true});
const stage = await mkdtemp(join(dirname(out), '.profile-pilot-'));
await mkdir(join(stage, 'objects'));
const base = {schema:1, release_id:sample.release_id};
const documentAssets = new Map();
let origin;

async function object(value) {
  const bytes=json({...base,...value}), hash=sha256(bytes);
  assert(bytes.length <= 4 * 1024 * 1024, 'Witness asset exceeds the preview reader limit');
  const path='objects/'+hash+'.json';
  await writeFile(join(stage,path),bytes);
  return {path,sha256:hash,size:bytes.length};
}

// The reader returns document row numbers. Read the stable link keys once for
// the union of all selected rows. An older key may resolve to the same row,
// so take the canonical key from detail and confirm it resolves via links.
function linkKeys(rows) {
  if (!rows.size) return new Map();
  for (const row of rows) assert(Number.isSafeInteger(row) && row >= 0);
  const details = origin.manifest.files.filter(f => f.name === 'detail.parquet' || f.shard === 'detail');
  const queries = [];
  for (const file of details) {
    const [first,end] = file.row_range ?? [0,file.rows];
    const localRows = [...rows].filter(row => row >= first && row < end).map(row => row-first);
    if (!localRows.length) continue;
    assert.match(file.name,/^detail(?:-\d{5})?\.parquet$/);
    queries.push(`SELECT file_row_number + ${first} AS list_row, link_key
      FROM read_parquet('${file.name}', file_row_number=true)
      WHERE file_row_number IN (${localRows.join(',')})`);
  }
  assert(queries.length,'Missing document detail partition');
  const sql = `WITH selected AS (${queries.join(' UNION ALL ')})
    SELECT s.list_row, l.list_row AS resolved_row, lower(hex(s.link_key)) AS key FROM selected s
    JOIN 'links.parquet' l USING (link_key) ORDER BY s.list_row`;
  const links = JSON.parse(execFileSync('duckdb',['-json','-c',sql],{cwd:directory,encoding:'utf8'}));
  const result = new Map();
  for (const {list_row,resolved_row,key} of links) {
    assert.equal(resolved_row,list_row,'Document key also resolves to another row');
    assert.match(key,/^[a-f0-9]{16}$/);
    assert(!result.has(list_row), 'Duplicate link for document row');
    result.set(list_row,key);
  }
  assert.equal(new Set(result.values()).size,rows.size,'Missing or repeated stable document key');
  return result;
}

function committeesFor(person, catalog) {
  const codes = new Set([...person.appearances,...person.documents].flatMap(item => item.committee_keys ?? []));
  const selected = new Set();
  for (const code of codes) {
    const record=catalog.get(String(code).toLowerCase());
    if (!record || selected.has(record)) continue;
    selected.add(record);
    const parent=record.parent_key ?? record.parent_system_code;
    if (parent) codes.add(parent);
  }
  return [...selected];
}

try {
  origin = await startArchiveServer({release:directory});
  assert.equal(origin.manifest.release_id,sample.release_id,'Sample targets a different archive release');
  let reply, sequence=0;
  globalThis.self={postMessage(message) {reply=message;}};
  await import('../src/components/explorer/reader/archive-worker.ts');
  async function request(url,payload) {
    const id=++sequence;
    reply=null;
    await self.onmessage({data:{id,url,payload,requireCompleteRelations:true,releaseId:sample.release_id,pointerUrl:origin.pointerUrl,rawBase:origin.rawBase}});
    if (reply?.error) throw Error(reply.error);
    assert.equal(reply?.id,id);
    assert.equal(reply.releaseId,sample.release_id);
    return reply.result;
  }

  // All calls share one archive worker, its verified list and its relationship indexes.
  const info=await request('/info',{});
  const committees=indexCommittees(info.committees);
  const entries={}, people=new Map(), rows=new Set();
  for (const key of sample.keys) {
    const person=await request('/person',{personKey:key});
    if (person == null) entries[key]={status:'unknown'};
    else if (person.retired?.status === 'ambiguous') {
      entries[key]={status:'ambiguous',candidates:person.retired.candidates};
    } else if (person.retired) {
      assert.equal(person.retired.status,'unresolved','Unsupported retirement disposition');
      entries[key]={status:'unresolved'};
    } else if (person.redirected_from) {
      assert.equal(person.redirected_from,key);
      entries[key]={status:'redirected',target:person.person_key};
    } else {
      assert.equal(person.person_key,key);
      people.set(key,person);
      for (const doc of person.documents) rows.add(doc.list_row);
    }
  }
  const keys=linkKeys(rows);
  for (const key of sample.document_keys) {
    assert([...keys.values()].includes(key),'Document is outside the pilot profiles');
    const detail=await request('/entry',{key});
    assert.equal(Buffer.from(detail.entry.detail.link_key).toString('hex'),key);
    assert.equal(detail.entry.releaseId,sample.release_id);
    documentAssets.set(key,await object({key,detail}));
  }
  for (const [key,person] of people) {
    const document_assets={};
    for (const doc of person.documents) {
      doc.link_key=keys.get(doc.list_row);
      if (documentAssets.has(doc.link_key)) document_assets[doc.link_key]=documentAssets.get(doc.link_key);
    }
    entries[key]={status:'active',asset:await object({person,committees:committeesFor(person,committees),document_assets})};
  }
  for (const entry of Object.values(entries)) {
    if (entry.status === 'redirected') assert(people.has(entry.target),'Redirect target missing from sample');
  }
  const root=await object({entries,entityCounts:info.entityCounts});
  await writeFile(join(stage,'selector.json'),json({...base,scope:'pilot',root,producer}));
  // A complete generation appears atomically at a fresh preview destination.
  await rename(stage,out);
  console.log(JSON.stringify({output:out,root,profiles:people.size,document_links:keys.size,document_assets:documentAssets.size,lookup_keys:Object.keys(entries).length}));
} finally {
  if (origin) await origin.close();
  await rm(stage,{recursive:true,force:true});
}

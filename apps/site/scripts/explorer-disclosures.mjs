// Release-build input is the selected public pointer and its two named public files.
// Reuse the same audience checks, normalized fields, claim-ID deduplication and ordering as the live reader.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {sha256,verifiedArchiveManifest,verifiedRows} from './explorer-archive-inputs.mjs';
import {ALLOWED_WITNESS_PROFILES_HOSTS, DEFAULT_WITNESS_PROFILES_URL, indexWitnessProfiles,
  resolvePublicTableUrl, selectWitnessProfile, validateWitnessProfilesPointer} from '../src/components/explorer/archive/witness-profiles-lookup.ts';

const hex=bytes=>bytes instanceof Uint8Array?Buffer.from(bytes).toString('hex'):null;
async function sourceDocuments(dir,expectedRelease,wanted){
  const manifest=await verifiedArchiveManifest(dir,expectedRelease);
  const parts=manifest.files.filter(f=>f.name==='detail.parquet'||f.shard==='detail').sort((a,b)=>(a.row_range?.[0]??0)-(b.row_range?.[0]??0));
  const documents=new Map();let count=0;
  for(const part of parts){
    assert(/^detail(?:-[0-9]{5})?\.parquet$/.test(part.name));
    assert.equal(part.row_range?.[0]??0,count);
    const rows=await verifiedRows(join(dir,part.name),{...part,bytes:part.size},['saved_body','link_key','filename','title','witness_keys','hidden']);
    for(const row of rows){
      const list_row=count++,body=hex(row.saved_body);
      if(!wanted.has(body)||row.hidden)continue;
      if(!documents.has(body))documents.set(body,[]);
      const link_key=hex(row.link_key);assert(/^[0-9a-f]{16}$/.test(link_key));
      documents.get(body).push({list_row,link_key,filename:row.filename,title:row.title,witnessKeys:row.witness_keys??[]});
    }
  }
  assert.equal(count,manifest.files.find(f=>f.name==='list.parquet')?.rows,'Archive document detail coverage differs from list');
  return {documents,releaseId:manifest.release_id};
}

// A body match alone cannot identify the speaker. The selected public tables
// carry no page/subject proof for shared documents, so keep those on hold.
export function disclosureSource(row,documents) {
  if (!row.claim_id || !row.witness_key || !row.evidence_quote ||
      row.attachment_status !== 'accepted_at_appearance' || !/^[0-9a-f]{64}$/.test(row.body_sha)) return null;
  const matches = documents.get(row.body_sha);
  if (matches?.length !== 1) return null;
  const [source] = matches;
  return source.witnessKeys.length === 1 && source.witnessKeys[0] === row.witness_key ? source : null;
}

export async function openDisclosures(inputDir,forOrgBadge,releaseDir,expectedReleaseId,attribution){
  assert(releaseDir,'Supply the selected archive release for disclosure source checks');
  const pointerBytes=await readFile(join(inputDir,'pointer.json'));
  assert.equal(sha256(pointerBytes),attribution.pins.disclosureSha256,'Disclosure pointer digest mismatch');
  const pointer=validateWitnessProfilesPointer(JSON.parse(pointerBytes));
  assert.equal(pointer.dataset,'congressional-tech-witness-profiles');
  assert.equal(pointer.pointer_url,DEFAULT_WITNESS_PROFILES_URL);
  assert(pointer.release_id && pointer.published_at_utc,'Missing public disclosure release identity');
  const filenames=['witness_grant_disclosures.parquet','witness_career_claims.parquet'];
  const tables=await Promise.all(filenames.map(async name=>{
    resolvePublicTableUrl(new URL(DEFAULT_WITNESS_PROFILES_URL),pointer,name,ALLOWED_WITNESS_PROFILES_HOSTS);
    const rows=await verifiedRows(join(inputDir,name),pointer.files[name]);
    assert(rows.every(row=>row.audience==='public'),'A disclosure input contains a non-public row');
    return rows;
  }));
  const bodies=new Set(tables.flatMap(rows=>rows.map(row=>row.body_sha)));
  const archive=await sourceDocuments(releaseDir,expectedReleaseId,bodies);
  const held = new Set(), claimIds = new Set(), sources = new Map();
  const eligible = tables.map(rows=>rows.filter(row=>{
    assert(/^[0-9a-f]{16}$/.test(row.witness_key),'Disclosure has no witness key');
    assert(!claimIds.has(row.claim_id),'Duplicate disclosure claim');
    claimIds.add(row.claim_id);
    const source = disclosureSource(row,archive.documents);
    if (!source) {
      held.add(row.witness_key);
      return false;
    }
    sources.set(row.body_sha,source);
    return true;
  }));
  const index=indexWitnessProfiles(pointer,eligible[0],eligible[1]);
  const provenance={dataset:pointer.dataset,releaseId:pointer.release_id,publishedAt:pointer.published_at_utc,
    audience:pointer.audience,piiAudit:pointer.pii_audit,pointer:DEFAULT_WITNESS_PROFILES_URL,pointerSha256:sha256(pointerBytes),
    files:Object.fromEntries(filenames.map(name=>[name,pointer.files[name]])),archiveReleaseId:archive.releaseId};
  return {provenance,async prepare(scope,put){
    const {keys,status} = scope;
    const base = {releaseId:pointer.release_id,publishedAt:pointer.published_at_utc};
    // An independently attributed filing remains on its own appearance. A
    // disputed grouping never aggregates filings or asserts that none exist.
    if ((status === 'held' && scope.kind === 'person') || !keys.length)
      return {...base,status:'held',available:false,grants:0,career:0};
    const profile = selectWitnessProfile(index,keys);
    const summary = {...base,status:keys.some(key=>held.has(key))?'partial':'verified',
      available:true,grants:profile.grants.length,career:profile.careerClaims.length};
    if (!summary.grants && !summary.career) {
      if (status === 'held' || summary.status === 'partial') return {...summary,status:'held',available:false};
      return summary;
    }
    if (status === 'held') summary.appearanceOnly = true;
    const documents={}, organizationBadges={};
    for (const row of [...profile.grants,...profile.careerClaims]) {
      documents[row.body_sha] = sources.get(row.body_sha);
      const org=row.spicyentities_org_id;
      if (org && !Object.hasOwn(organizationBadges,org)) {
        organizationBadges[org]=forOrgBadge ? await forOrgBadge(org):{available:false,entity:null};
      }
    }
    const scopeHash = attribution.scopeHash('disclosures',keys,scope);
    const ref=await put({...profile,scopeHash,sources:documents,organizationBadges});
    return {...summary,scopeHash,ref};
  }};
}

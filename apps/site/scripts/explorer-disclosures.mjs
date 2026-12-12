// Release-build input is the selected public pointer and its two named public files.
// Reuse the same audience checks, normalized fields, claim-ID deduplication and ordering as the live reader.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {parquetReadObjects} from 'hyparquet';
import {compressors} from 'hyparquet-compressors';
import {ALLOWED_WITNESS_PROFILES_HOSTS, DEFAULT_WITNESS_PROFILES_URL, indexWitnessProfiles,
  disclosureWitnessKeys, resolvePublicTableUrl, selectWitnessProfile, validateWitnessProfilesPointer} from '../src/components/explorer/archive/witness-profiles-lookup.ts';

const sha256=bytes=>createHash('sha256').update(bytes).digest('hex');
const hex=bytes=>bytes instanceof Uint8Array?Buffer.from(bytes).toString('hex'):null;
async function verifiedRows(path,meta,columns) {
  const bytes=await readFile(path);
  assert.equal(bytes.length,meta.bytes,'Input length differs from its published descriptor');
  assert.equal(sha256(bytes),meta.sha256,'Input hash differs from its published descriptor');
  const rows=await parquetReadObjects({file:bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength),compressors,columns});
  assert.equal(rows.length,meta.rows,'Table row count differs from its published descriptor');
  return rows;
}
async function sourceDocuments(dir,expectedRelease,wanted){
  const manifest=JSON.parse(await readFile(join(dir,'manifest.json'),'utf8'));
  const identity=JSON.stringify([manifest.schema_version,manifest.files.map(f=>[f.name,f.sha256,f.size,f.rows])]);
  assert.equal(sha256(identity),manifest.release_id,'Invalid archive release identity');
  if(expectedRelease)assert.equal(manifest.release_id,expectedRelease,'Disclosure sources target a different archive release');
  const parts=manifest.files.filter(f=>f.name==='detail.parquet'||f.shard==='detail').sort((a,b)=>(a.row_range?.[0]??0)-(b.row_range?.[0]??0));
  const documents=new Map();let count=0;
  for(const part of parts){
    assert(/^detail(?:-[0-9]{5})?\.parquet$/.test(part.name));
    assert.equal(part.row_range?.[0]??0,count);
    const rows=await verifiedRows(join(dir,part.name),{...part,bytes:part.size},['saved_body','link_key','filename','title']);
    for(const row of rows){
      const list_row=count++,body=hex(row.saved_body);
      if(!wanted.has(body))continue;
      if(!documents.has(body))documents.set(body,[]);
      const link_key=hex(row.link_key);assert(/^[0-9a-f]{16}$/.test(link_key));
      documents.get(body).push({list_row,link_key,filename:row.filename,title:row.title});
    }
  }
  assert.equal(count,manifest.files.find(f=>f.name==='list.parquet')?.rows,'Archive document detail coverage differs from list');
  return {documents,releaseId:manifest.release_id};
}

export async function openDisclosures(inputDir,forOrgBadge,releaseDir,expectedReleaseId){
  assert(releaseDir,'Supply the selected archive release for disclosure source checks');
  const pointerBytes=await readFile(join(inputDir,'pointer.json'));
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
  const index=indexWitnessProfiles(pointer,tables[0],tables[1]);
  const bodies=new Set(tables.flatMap(rows=>rows.map(row=>row.body_sha)));
  const archive=await sourceDocuments(releaseDir,expectedReleaseId,bodies);
  const provenance={dataset:pointer.dataset,releaseId:pointer.release_id,publishedAt:pointer.published_at_utc,
    audience:pointer.audience,piiAudit:pointer.pii_audit,pointer:DEFAULT_WITNESS_PROFILES_URL,pointerSha256:sha256(pointerBytes),
    files:Object.fromEntries(filenames.map(name=>[name,pointer.files[name]])),archiveReleaseId:archive.releaseId};
  return {provenance,async prepare(kind,record,put){
    if(kind!=='person'&&kind!=='witness')return null;
    const keys=disclosureWitnessKeys(kind,record);if(!keys.length)return null;
    const profile=selectWitnessProfile(index,keys);
    const summary={available:true,releaseId:profile.releaseId,publishedAt:profile.publishedAt,grants:profile.grants.length,career:profile.careerClaims.length};
    if(!summary.grants&&!summary.career)return summary;
    const docs=new Set((record.documents??[]).map(d=>d.list_row));
    const sources={},organizationBadges={};
    for(const row of [...profile.grants,...profile.careerClaims]){
      if(!Object.hasOwn(sources,row.body_sha)){
        const matches=archive.documents.get(row.body_sha)??[];
        const attached=matches.filter(d=>docs.has(d.list_row));
        sources[row.body_sha]=attached[0]??(matches.length===1?matches[0]:null);
      }
      const org=row.spicyentities_org_id;
      if(org&&!Object.hasOwn(organizationBadges,org)){
        organizationBadges[org]=forOrgBadge ? await forOrgBadge(org):{available:false,entity:null};
      }
    }
    const ref=await put({...profile,sources,organizationBadges});
    return {...summary,ref};
  }};
}

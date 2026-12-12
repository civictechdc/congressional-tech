import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {parquetReadObjects} from 'hyparquet';
import {compressors} from 'hyparquet-compressors';

export const sha256=bytes=>createHash('sha256').update(bytes).digest('hex');
export async function verifiedRows(path,meta,columns) {
  const bytes=await readFile(path);
  assert.equal(bytes.length,meta.bytes,'Input length differs from its published descriptor');
  assert.equal(sha256(bytes),meta.sha256,'Input hash differs from its published descriptor');
  const rows=await parquetReadObjects({file:bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength),compressors,columns});
  assert.equal(rows.length,meta.rows,'Table row count differs from its published descriptor');
  return rows;
}
export async function verifiedArchiveManifest(dir,expectedRelease){
  const manifest=JSON.parse(await readFile(join(dir,'manifest.json'),'utf8'));
  const identity=JSON.stringify([manifest.schema_version,manifest.files.map(f=>[f.name,f.sha256,f.size,f.rows])]);
  assert.equal(sha256(identity),manifest.release_id,'Invalid archive release identity');
  if(expectedRelease)assert.equal(manifest.release_id,expectedRelease,'Inputs target a different archive release');
  return manifest;
}

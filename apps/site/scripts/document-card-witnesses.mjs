import {join} from 'node:path';
import {verifiedRows} from './explorer-archive-inputs.mjs';
import {normalizePersonKey,witnessLabel,witnessRecordEntryLabel} from '../src/components/explorer/reader/witness-labels.ts';

// Attach names to the published search pages in one join. A browser should
// never have to download the witness table to label a page of documents.
export async function documentCardWitnesses(dir,manifest) {
  const part=manifest.files.find(f=>f.name==='witnesses.parquet');
  if (!part) return new Map();
  const rows=await verifiedRows(join(dir,part.name),{...part,bytes:part.size},
    ['witness_key','person_key','name','display_name','rank','credentials','witness_type','superseded_by']);
  const links=new Map();
  for (const witness of rows) {
    if (!witness.name || witness.superseded_by || witnessRecordEntryLabel(witness.witness_type)) continue;
    const person=normalizePersonKey(witness.person_key);
    links.set(witness.witness_key,{label:witnessLabel(witness),person});
  }
  return links;
}

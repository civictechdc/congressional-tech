import assert from 'node:assert/strict';
import {createArchiveEntities,recentCommitteeDocuments} from '../src/components/explorer/reader/archive-entities.ts';
import {formatRetiredVersions,openArchive} from '../src/components/explorer/reader/archive.ts';
import {startArchiveServer} from './archive-server.mjs';

// The compact profile retains all related row IDs but only a preview of the documents.
// Re-select from the verified list instead of reordering that incomplete preview.
export async function prepareDocumentContext(root,dir) {
  const server = await startArchiveServer({release:dir});
  try {
    assert.equal(server.manifest.release_id,root.release_id,'Committee records target a different archive release');
    let context;
    await openArchive(server.pointerUrl,{},ctx=>{
      context=ctx;
      return createArchiveEntities(ctx);
    });
    const sortCommittee = committee => {
      const rows = committee.list_rows;
      assert(Array.isArray(rows) && rows.every(row=>Number.isSafeInteger(row) && row>=0 && row<context.count),
        'Invalid committee document references');
      committee.documents = recentCommitteeDocuments(context,rows);
      return committee;
    };
    // Reuse this release's packed list and the existing document-key index.
    // Keep the original notice and its old key. An edition isn't a redirect.
    async function refreshRetiredLinks(readBase,put) {
      if (!root.includesRetired) return;
      const buckets = new Map();
      for (const [suffix,ref] of Object.entries(root.links)) buckets.set(suffix,await readBase(ref));
      for (const [suffix,keys] of buckets) {
        let changed = false;
        for (const {removed} of Object.values(keys)) {
          if (!removed?.versions?.length) continue;
          const labels = formatRetiredVersions(removed.versions.map(key => {
            const index = buckets.get(key.slice(-2))?.[key];
            if (!Number.isSafeInteger(index)) return {key,doc:null};
            assert(index >= 0 && index < context.count,'Invalid retired document reference');
            return {key,doc:context.row(index)};
          }));
          if (JSON.stringify(labels) !== JSON.stringify(removed.versionItems)) {
            removed.versionItems = labels;
            changed = true;
          }
        }
        if (changed) root.links[suffix] = await put(keys);
      }
    }
    return {sortCommittee,refreshRetiredLinks};
  } finally {
    await server.close();
  }
}

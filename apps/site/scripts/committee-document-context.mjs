import assert from 'node:assert/strict';
import {createArchiveEntities,recentCommitteeDocuments} from '../src/components/explorer/reader/archive-entities.ts';
import {openArchive} from '../src/components/explorer/reader/archive.ts';
import {startArchiveServer} from './archive-server.mjs';

// The compact profile retains all related row IDs but only a preview of the documents.
// Re-select from the verified list instead of reordering that incomplete preview.
export async function prepareCommitteeDocuments(root,dir) {
  const server = await startArchiveServer({release:dir});
  try {
    assert.equal(server.manifest.release_id,root.release_id,'Committee records target a different archive release');
    let context;
    await openArchive(server.pointerUrl,{},ctx=>{
      context=ctx;
      return createArchiveEntities(ctx);
    });
    return committee => {
      const rows = committee.list_rows;
      assert(Array.isArray(rows) && rows.every(row=>Number.isSafeInteger(row) && row>=0 && row<context.count),
        'Invalid committee document references');
      committee.documents = recentCommitteeDocuments(context,rows);
      return committee;
    };
  } finally {
    await server.close();
  }
}

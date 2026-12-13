import assert from 'node:assert/strict';
import {hearingMedia} from '../src/components/explorer/archive/hearing-resources.ts';

// Document previews need the direct players, not a second link to the event.
// Full metadata and recording provenance stay in the hearing record.
export function recordingLinks(meeting) {
  return hearingMedia(meeting).players.filter(row=>row.url).map(({url})=>({url}));
}

// Existing compact records predate person links and kept only the first video
// URL. Reuse the same verified joins as organization and member profiles.
// Preserve the original range boundaries and inherit unchanged blocks.
export async function refreshDocumentRelations(root,read,put,personFor,meetingFor) {
  let changed = 0, rows = 0, rewritten = 0;
  for (const [i,ref] of root.rows.entries()) {
    const ranges = await read(ref);
    let dirty = false;
    for (const range of ranges) {
      const block = await read(range[1]);
      let updates = 0;
      for (const [key,record] of Object.entries(block)) {
        assert.equal(Number(key),rows++);
        assert.equal(record.entry.document.list_row,Number(key));
        assert.equal(record.entry.releaseId,root.release_id);
        for (const w of record.witnesses) {
          const person = personFor(w.witness_key);
          if (person && person!==w.person_key) { w.person_key = person; updates++; }
        }
        for (const meeting of record.meetings) {
          const source = meetingFor(meeting.event_id);
          if (!source?.videos?.length) continue;
          const links = recordingLinks({...meeting,videos:source.videos});
          if (JSON.stringify(links)!==JSON.stringify(meeting.recordings)) {meeting.recordings=links; updates++;}
        }
      }
      if (updates) {
        range[1]=await put(block);
        dirty=true;
        changed+=updates;
        rewritten++;
      }
    }
    if (dirty) root.rows[i]=await put(ranges);
  }
  assert.equal(rows,root.entityCounts.list);
  console.log('Document relations',JSON.stringify({rows,changed,rewritten}));
}

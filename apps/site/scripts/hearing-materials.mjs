import assert from 'node:assert/strict';
import {hearingMedia} from '../src/components/explorer/archive/hearing-resources.ts';
import {eventId,publicationId,uniqueDocuments} from '../src/components/explorer/archive/hearing-timeline.ts';

// Small actions travel with each profile. The full document list stays on
// the existing event record and is read only when a reader expands that event.
export function hearingMaterials(){
  const byEvent=new Map();
  function index(meeting) {
    const event=eventId(meeting);
    assert(event && !byEvent.has(event),'Expected one record per hearing');
    const videos=hearingMedia(meeting).players.flatMap(row=>row.url ? [row.url] : []);
    const prints=new Map();
    const docs=uniqueDocuments([...(meeting.documents??[]),...(meeting.witnesses??[]).flatMap(w=>w.documents??[])]);
    for (const doc of [...(meeting.transcripts??[]),...docs]) {
      const id=publicationId(doc);
      if (!id) continue;
      const list_row=Number.isSafeInteger(doc.list_row) ? doc.list_row : undefined;
      prints.set(id+':'+list_row,{package_id:id,list_row});
    }
    const files=docs.filter(doc=>!publicationId(doc) && Number.isSafeInteger(doc.list_row)).length;
    byEvent.set(event,{...(videos.length && {videos}),...(prints.size && {prints:[...prints.values()]}),files});
  }
  function attach(record) {
    for (const group of [record.hearings,record.document_hearings,record.appearances]) {
      for (const row of group??[]) {
        const resources=byEvent.get(eventId(row));
        if (resources) row.materials=resources;
      }
    }
  }
  return {index,attach};
}

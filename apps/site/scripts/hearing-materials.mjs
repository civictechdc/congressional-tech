import assert from 'node:assert/strict';
import {jointHearings} from '../src/components/explorer/reader/joint-hearings.ts';
import {hearingMedia} from '../src/components/explorer/archive/hearing-resources.ts';
import {eventId,publicationId,uniqueDocuments} from '../src/components/explorer/archive/hearing-timeline.ts';

// Small actions travel with each profile. The full document list stays on
// the existing event record and is read only when a reader expands that event.
export function hearingMaterials(){
  const byEvent=new Map(), joint=jointHearings(), jointFiles=new Map();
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
    const files=docs.filter(doc=>!publicationId(doc) && Number.isSafeInteger(doc.list_row));
    if (joint.index(meeting)) jointFiles.set(event,{committee_keys:meeting.committee_keys??[],rows:files.map(d=>d.list_row)});
    byEvent.set(event,{...(videos.length && {videos}),...(prints.size && {prints:[...prints.values()]}),files:files.length});
  }
  function finish() {
    for (const cohosts of joint.pairs()) {
      const rows=cohosts.map(event=>byEvent.get(event));
      const meta=cohosts.map(event=>jointFiles.get(event));
      const resources={cohosts,committee_keys:[...new Set(meta.flatMap(x=>x.committee_keys))],
        videos:rows.flatMap(x=>x.videos??[]),prints:rows.flatMap(x=>x.prints??[]),
        files:new Set(meta.flatMap(x=>x.rows)).size};
      for (const event of cohosts) byEvent.set(event,resources);
    }
    jointFiles.clear();
  }
  function attach(record) {
    for (const group of [record.hearings,record.document_hearings,record.appearances]) {
      for (const row of group??[]) {
        const resources=byEvent.get(eventId(row));
        if (!resources) continue;
        row.materials=resources;
        if (resources.cohosts) row.committee_keys=[...new Set([...(row.committee_keys??[]),...resources.committee_keys])];
      }
    }
  }
  return {index,finish,attach};
}

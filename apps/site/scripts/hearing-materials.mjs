import assert from 'node:assert/strict';
import {hearingMedia} from '../src/components/explorer/archive/hearing-resources.ts';
import {eventId,publicationId,uniqueDocuments} from '../src/components/explorer/archive/hearing-timeline.ts';

// Small actions travel with each profile. The full document list stays on
// the existing event record and is read only when a reader expands that event.
export function hearingMaterials(){
  const byEvent=new Map(), jointDays=new Map();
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
    // A joint print can cover several sittings. Only its vetted transcript
    // links, never a document title, establish two cohosts on the same day.
    if (meeting.meeting_date && !meeting.not_held) {
      for (const print of meeting.transcripts??[]) {
        const id=publicationId(print);
        if (print.source!=='printed_hearing' || !/^CHRG-[0-9]+jhrg[0-9]+$/.test(id)) continue;
        const key=id+':'+meeting.meeting_date;
        if (!jointDays.has(key)) jointDays.set(key,new Map());
        jointDays.get(key).set(event,{committee_keys:meeting.committee_keys??[],rows:files.map(d=>d.list_row)});
      }
    }
    byEvent.set(event,{...(videos.length && {videos}),...(prints.size && {prints:[...prints.values()]}),files:files.length});
  }
  function finish() {
    const pairs=[...jointDays.values()].filter(events=>events.size===2);
    const counts=new Map();
    for (const events of pairs) for (const event of events.keys()) counts.set(event,(counts.get(event)??0)+1);
    for (const pair of pairs) {
      const cohosts=[...pair.keys()].sort();
      if (cohosts.some(event=>counts.get(event)!==1)) continue;
      const rows=cohosts.map(event=>byEvent.get(event));
      const meta=[...pair.values()];
      const joint={cohosts,committee_keys:[...new Set(meta.flatMap(x=>x.committee_keys))],
        videos:rows.flatMap(x=>x.videos??[]),prints:rows.flatMap(x=>x.prints??[]),
        files:new Set(meta.flatMap(x=>x.rows)).size};
      for (const event of cohosts) byEvent.set(event,joint);
    }
    jointDays.clear();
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

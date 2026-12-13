import {publishedHearingPackageId} from '../reader/archive-entities.ts';

export const eventId = (entry:any) => String(entry.event_id ?? entry.meeting_key ?? '').trim();

// Keep the first listed event as the destination. Documents from the
// other cohost still belong to this sitting. The prepare step verifies
// the joint print, both dates and the absence of competing records.
export function hearingSessions(listings:readonly any[]) {
  const sessions=new Map<string,string>();
  for (const listing of listings) {
    const event=eventId(listing);
    const peers=listing.materials?.cohosts;
    if (event && peers?.length===2 && peers.includes(event) && !sessions.has(event)) {
      for (const id of peers) sessions.set(id,event);
    }
  }
  return (event:string)=>sessions.get(event)??event;
}

export function publicationId(entry:any):string {
  const value = entry.package_id || (entry.document_kind?.includes('published-hearing') && publishedHearingPackageId(entry.filename));
  return /^CHRG-[a-z0-9-]+$/i.test(value || '') ? 'CHRG-'+value.slice(5).toLowerCase() : '';
}

export function uniqueDocuments(documents:any[]) {
  const seen=new Set<number>();
  return documents.filter(doc=>{
    if (!Number.isSafeInteger(doc.list_row)) return true;
    if (seen.has(doc.list_row)) return false;
    seen.add(doc.list_row);
    return true;
  });
}

export type Publication = {id:string; copies:any[]};
export function publications(documents:any[],transcripts:any[]=[]) {
  const groups=new Map<string,Publication>();
  for (const doc of [...documents,...transcripts]) {
    const id=publicationId(doc);
    if (!id) continue;
    const group=groups.get(id) ?? {id,copies:[]};
    if (Number.isSafeInteger(doc.list_row) && !group.copies.some(copy=>copy.list_row===doc.list_row)) group.copies.push(doc);
    groups.set(id,group);
  }
  return [...groups.values()];
}

// A print may span several days. Never pick a day for a package-only
// appearance unless all its links identify the same event.
export function publicationEvents(listings:readonly any[],documents:readonly any[],session=hearingSessions(listings)) {
  const byPackage=new Map<string,Set<string>>();
  function link(id:string,event:string) {
    if (!id || !event) return;
    const events=byPackage.get(id) ?? new Set<string>();
    events.add(session(event));
    byPackage.set(id,events);
  }
  for (const listing of listings) {
    const event=eventId(listing);
    link(publicationId(listing),event);
    for (const print of listing.materials?.prints??[]) link(publicationId(print),event);
  }
  for (const doc of documents) for (const key of doc.meeting_keys??[]) link(publicationId(doc),String(key??'').trim());
  return (id:string)=>{
    const ids=byPackage.get(id);
    return ids?.size===1 ? [...ids][0] : '';
  };
}

export type HearingCard = {key:string;event:string;listing:any;documents:any[];viaDocument:boolean};

// Only explicit links establish identity. Neither a date/title pair nor a member's
// document proves that the member appeared. Group before filtering or pagination.
export function hearingTimeline(listings:any[], documents:any[], documentEvents:any[]=[]) {
  const cards=new Map<string,HearingCard>();
  const entries=[...listings,...documentEvents];
  const session=hearingSessions(entries);
  const eventFor=publicationEvents(entries,documents,session);
  function add(event:string,listing:any,viaDocument:boolean,key='event:'+session(event)) {
    let card=cards.get(key);
    if (!card) {
      card={key,event,listing:{...listing},documents:[],viaDocument};
      cards.set(key,card);
    } else {
      card.viaDocument &&= viaDocument;
      const prior=card.listing;
      prior.title ||= listing.title;
      prior.meeting_date ||= listing.meeting_date;
      prior.materials ||= listing.materials;
      prior.committee_keys=[...new Set([...(prior.committee_keys??[]),...(listing.committee_keys??[])])];
      if (!viaDocument && listing.name_matched===false) prior.name_matched=false;
    }
    return card;
  }
  for (const listing of listings) {
    const event=eventId(listing);
    if (event) {
      add(event,listing,false);
    }
  }
  for (const entry of documentEvents) if (eventId(entry)) add(eventId(entry),entry,true);
  const docs=uniqueDocuments(documents);
  function printCard(id:string,entry:any,viaDocument:boolean) {
    const event=eventFor(id);
    if (event) return add(event,{event_id:event},viaDocument);
    return add('',entry,viaDocument,'package:'+id);
  }
  let unlinked=0;
  for (const listing of listings) {
    if (eventId(listing)) continue;
    const pkg=publicationId(listing);
    if (pkg) printCard(pkg,listing,false);
    else if (listing.title?.trim() || listing.meeting_date) add('',listing,false,'listing:'+cards.size);
    else unlinked++;
  }
  const otherDocuments:any[]=[];
  for (const doc of docs) {
    const pkg=publicationId(doc);
    const ids=[...new Set<string>((doc.meeting_keys??[]).map((key:any)=>session(String(key??'').trim())).filter(Boolean))];
    if (ids.length) {
      for (const id of ids) {
        const card=add(id,{event_id:id},true);
        if (!card.listing.committee_keys?.length) card.listing.committee_keys=doc.committee_keys;
        card.documents.push(doc);
      }
    } else if (pkg) {
      printCard(pkg,{package_id:pkg,title:doc.title,meeting_date:doc.document_date,committee_keys:doc.committee_keys},true).documents.push(doc);
    } else otherDocuments.push(doc);
  }
  const hearings=[...cards.values()].sort((a,b)=>String(b.listing.meeting_date??'').localeCompare(String(a.listing.meeting_date??'')));
  return {hearings,otherDocuments,unlinked};
}

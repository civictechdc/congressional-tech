import {validUrl} from '../browse/provenance.ts';
import {eventId,hearingSessions,publicationEvents,publicationId} from './hearing-timeline.ts';
import {publishedHearingPackageId} from '../reader/archive-entities.ts';

type Appearance = {
  occasion?: string; witness_type?: string; page_url?: string; witness_key?: string; witness_name?: string; person_key?: string; field?: string; raw_text?: string;
  position?: string; organization?: string; meeting_title?: string; title?: string; meeting_date?: string;
  committee_keys?: string[]; congress?: number; package_id?: string; event_id?: string | number;
  list_rows?: number[];
};
type Doc = {list_row: number; meeting_keys?: (string|number)[]; filename?: string; document_kind?: string[]};
type Hearing<A extends Appearance> = {key: string; event: string; packageId: string; appearances: A[]; documents: Set<number>};

export function organizationHearings<A extends Appearance, D extends Doc>(appearances: A[], documents: D[]) {
  const docs = new Map(documents.map(doc => [doc.list_row, doc]));
  const associated = new Set<number>();
  const hearings = new Map<string, Hearing<A>>();
  const session=hearingSessions(appearances);
  const eventFor=publicationEvents(appearances,documents,session);
  const indexed=new Set(appearances.map(eventId));
  for (const [index, appearance] of appearances.entries()) {
    const rows = (appearance.list_rows ?? []).filter(row => docs.has(row));
    // An occurrence sometimes names a published hearing through its document link alone.
    const packages = new Set(rows.flatMap(row => {
      const doc = docs.get(row)!;
      const pkg = doc.document_kind?.includes('published-hearing') && publishedHearingPackageId(doc.filename);
      return pkg ? [pkg] : [];
    }));
    const pkg = appearance.package_id || (packages.size === 1 ? [...packages][0] : null);
    const joined=eventFor(publicationId({package_id:pkg}));
    const event=session(eventId(appearance)) || (!appearance.occasion?.startsWith('package:') && indexed.has(joined) ? joined : '');
    const page = validUrl(appearance.page_url);
    const key = event ? 'event:'+event : pkg ? 'package:'+pkg.toLowerCase() : page ? 'page:'+page.href :
      appearance.witness_key ? 'appearance:'+appearance.witness_key : 'row:'+index;
    const hearing = hearings.get(key) ?? {key,event,packageId:pkg || '',appearances:[],documents:new Set<number>()};
    hearing.appearances.push(appearance);
    for (const row of rows) {
      hearing.documents.add(row);
      associated.add(row);
    }
    hearings.set(key,hearing);
  }
  for (const doc of docs.values()) {
    for (const id of doc.meeting_keys??[]) {
      const hearing=hearings.get('event:'+session(String(id)));
      if (!hearing) continue;
      hearing.documents.add(doc.list_row);
      associated.add(doc.list_row);
    }
  }
  return {hearings:[...hearings.values()], docs, otherDocuments:[...docs.values()].filter(doc=>!associated.has(doc.list_row))};
}

// One person within an event can have several sources and roles. Preserve
// every listing, and never infer a shared person from similar names alone.
export function appearanceListings<A extends Appearance>(appearances: A[]) {
  const listings = new Map<string,A[]>();
  for (const [index,a] of appearances.entries()) {
    const key = a.person_key ? 'person:'+a.person_key :
      a.witness_key ? 'witness:'+a.witness_key : 'row:'+index;
    const group = listings.get(key) ?? [];
    group.push(a);
    listings.set(key,group);
  }
  return [...listings.values()];
}

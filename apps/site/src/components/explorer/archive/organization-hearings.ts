import {publishedHearingPackageId} from '../reader/archive-entities.ts';

type Appearance = {
  witness_key?: string; witness_name?: string; person_key?: string; field?: string; raw_text?: string;
  position?: string; organization?: string; meeting_title?: string; title?: string; meeting_date?: string;
  committee_keys?: string[]; congress?: number; package_id?: string; event_id?: string | number;
  list_rows?: number[];
};
type Doc = {list_row: number; filename?: string; document_kind?: string[]};
type Hearing<A extends Appearance> = {key: string; event: string; appearances: A[]; documents: Set<number>};

export function organizationHearings<A extends Appearance, D extends Doc>(appearances: A[], documents: D[]) {
  const docs = new Map(documents.map(doc => [doc.list_row, doc]));
  const associated = new Set<number>();
  const hearings = new Map<string, Hearing<A>>();
  for (const [index, appearance] of appearances.entries()) {
    const event = String(appearance.event_id ?? '').trim();
    const rows = (appearance.list_rows ?? []).filter(row => docs.has(row));
    // An occurrence sometimes names a published hearing through its document link alone.
    const packages = new Set(rows.flatMap(row => {
      const doc = docs.get(row)!;
      const pkg = doc.document_kind?.includes('published-hearing') && publishedHearingPackageId(doc.filename);
      return pkg ? [pkg] : [];
    }));
    const pkg = appearance.package_id || (packages.size === 1 ? [...packages][0] : null);
    const key = event ? 'event:'+event : pkg ? 'package:'+pkg :
      appearance.witness_key ? 'appearance:'+appearance.witness_key : 'row:'+index;
    const hearing = hearings.get(key) ?? {key,event,appearances:[],documents:new Set<number>()};
    hearing.appearances.push(appearance);
    for (const row of rows) {
      hearing.documents.add(row);
      associated.add(row);
    }
    hearings.set(key,hearing);
  }
  return {hearings:[...hearings.values()], docs, otherDocuments:[...docs.values()].filter(doc=>!associated.has(doc.list_row))};
}

// Identical displayed evidence can share one line within a hearing. The source
// occurrence keys stay separate even when the witness labels are identical.
export function appearanceListings<A extends Appearance>(appearances: A[]) {
  const listings = new Map<string,A[]>();
  for (const [index,a] of appearances.entries()) {
    const key = JSON.stringify([a.person_key || '', a.witness_name || a.witness_key || index,
      a.position, a.field, a.raw_text, a.organization]);
    const group = listings.get(key) ?? [];
    group.push(a);
    listings.set(key,group);
  }
  return [...listings.values()];
}

import {formatRelationshipDates, type ResolvedStandingRelationship} from './spicyentities-lookup.ts';
import {hearingDateText} from './witness-hearing-presentation.ts';
import {profileRoles} from './profile-roles.ts';

type Row = ResolvedStandingRelationship;
const route = (tab: string, field: string, value: string) => '?' + new URLSearchParams({tab, [field]:value});
// Compare names only among organizations explicitly linked to this appearance.
const nameKey = (name: string) => name.toLowerCase().trim().replace(/,?\s+inc\.?$/, '').replace(/\s+/g,' ');

function recordKey(row: Row) {
  const source = row.testimony;
  if (source?.eventId) return 'meeting:'+source.eventId;
  if (source?.packageId) return 'package:'+source.packageId;
  return source?.hearingUrl || source?.witnessKey || row.relationship_key;
}

function recordLink(row: Row) {
  const source = row.testimony;
  if (source?.eventId) return route('hearings','hearing',source.eventId);
  if (source?.documentKey) return route('documents','key',source.documentKey);
  if (source?.hearingUrl) return source.hearingUrl;
  if (source?.packageId && /^CHRG-[a-z0-9-]+$/i.test(source.packageId))
    return 'https://www.govinfo.gov/app/details/'+encodeURIComponent(source.packageId);
  if (source?.witnessKey) return route('witnesses','witness',source.witnessKey);
  // Older catalogs carry the original archive occurrence key without hearing metadata.
  if (row.subject_system === 'ct_witness_appearance' && /^[0-9a-f]{16}$/i.test(row.subject_identifier))
    return route('witnesses','witness',row.subject_identifier);
  return null;
}

function profileLink(rows: Row[], isOrg: boolean) {
  const ids = new Set<string>();
  for (const row of rows) {
    if (isOrg && row.testimony?.personKey) ids.add(row.testimony.personKey);
    if (!isOrg && row.counterparty_name) {
      const name = nameKey(row.counterparty_name);
      for (const org of row.testimony?.organizations ?? []) {
        if (nameKey(org.name) === name) ids.add(org.id);
      }
    }
  }
  const [id] = ids;
  return ids.size === 1 ? (isOrg ? route('witnesses','person',id) : route('organizations','org',id)) : null;
}

function evidenceDate(row: Row) {
  return row.testimony ? row.testimony.date ?? '' : row.valid_from ?? '';
}

function evidenceLabel(row: Row) {
  const source = row.testimony;
  if (source?.title) return source.title;
  if (source?.hearingUrl) {
    const slug = new URL(source.hearingUrl).pathname.match(/\/hearings?\/([a-z][a-z0-9-]*[a-z0-9])\/?$/i)?.[1];
    return slug?.replaceAll('-', ' ').replace(/^./, c => c.toUpperCase()) || 'Open committee hearing page';
  }
  if (source?.eventId || source?.documentKey) return 'Open hearing record';
  if (source?.packageId) return 'Read published hearing on GovInfo';
  return 'Witness appearance';
}

function EvidenceGroup({rows, isOrg}: {rows: Row[]; isOrg: boolean}) {
  const records = new Map<string, Row[]>();
  for (const row of rows) {
    const source = row.testimony;
    // One dated title can have several published transcripts. Keep every source link.
    const key = source?.packageId && source.documentKey && source.date && source.title && !source.eventId
      ? JSON.stringify([source.date, source.title.trim().toLowerCase()]) : recordKey(row);
    const existing = records.get(key);
    if (existing) existing.push(row);
    else records.set(key,[row]);
  }
  const ordered = [...records.values()].sort((a,b) => evidenceDate(b[0]).localeCompare(evidenceDate(a[0])));
  const name = rows[0].counterparty_name;
  const title = name && name !== rows[0].counterparty_entity_id ? name : isOrg ? 'Unnamed witness' : 'Unnamed organization';
  const href = profileLink(rows,isOrg);
  const linkedName = !isOrg && href && rows.flatMap(r=>r.testimony?.organizations ?? [])
    .find(org=>route('organizations','org',org.id) === href)?.name;
  const roles = profileRoles(rows.map(row=>row.role_detail));
  const years = [...new Set(rows.map(row=>row.testimony ? row.testimony.date?.slice(0,4) : formatRelationshipDates(row)).filter(Boolean))].sort();
  const recordCount = new Set(rows.map(recordKey)).size;
  const noun = ordered.every(([r])=>r.testimony?.eventId || r.testimony?.packageId || r.testimony?.hearingUrl) ? (recordCount === ordered.length ? 'hearing' : 'hearing record') : 'record';
  return <li className="archive-testimony-group">
    <strong>{href ? <a href={href}>{linkedName || title}</a> : title}</strong>
    {(roles.length > 0 || years.length > 0) && <p className="archive-source-meta">{[roles.join(', '),years.join(', ')].filter(Boolean).join(' · ')}</p>}
    <details>
      <summary>View {recordCount} {noun}{recordCount === 1 ? '' : 's'}</summary>
      <ul>{ordered.map(records => {
        const row = records.find(r=>r.testimony?.title) ?? records[0];
        const source = row.testimony, url = recordLink(row);
        const label = evidenceLabel(row);
        const copies = [...new Map(records.filter(r=>r.testimony?.packageId && r.testimony.documentKey)
          .map(r=>[r.testimony!.documentKey!,r])).values()];
        const details = [source ? (source.date ? hearingDateText(source.date) : 'Date unavailable') : formatRelationshipDates(row), ...profileRoles(records.map(r=>r.role_detail))].filter(Boolean);
        return <li key={recordKey(row)}>
          {url && copies.length < 2 ? <a href={url}>{label}</a> : label}
          {details.length > 0 && <span className="archive-source-meta">{details.join(' · ')}</span>}
          {copies.length > 1 && <span className="archive-testimony-copies">{copies.map((r,i)=><a
            key={r.testimony!.documentKey} href={recordLink(r)!} title={r.testimony!.packageId}>Published copy {i+1}</a>)}</span>}
          {records.map(r => r.episode_count > 1 && <span key={r.relationship_key} className="archive-source-meta">{r.episode_count} appearances recorded by the registry</span>)}
          {records.length > 1 && copies.length < 2 && records.filter(r=>r.testimony?.witnessKey).map(r=><a key={r.relationship_key}
            href={route('witnesses','witness',r.testimony!.witnessKey)}>View appearance{r.role_detail ? ' · '+r.role_detail : ''}</a>)}
          {records.some(r=>r.conflict) && <span className="archive-source-meta">Sources disagree about this record.</span>}
        </li>;
      })}</ul>
    </details>
  </li>;
}

export function TestimonyGroups({rows,total,isOrg}: {rows: Row[]; total: number; isOrg: boolean}) {
  const groups = new Map<string, Row[]>();
  for (const row of rows) {
    const key = row.direction + ':' + (row.counterparty_entity_id || row.relationship_key);
    const group = groups.get(key);
    if (group) group.push(row);
    else groups.set(key,[row]);
  }
  const ordered = [...groups.entries()].sort((a,b) =>
    b[1].length-a[1].length || (a[1][0].counterparty_name ?? '').localeCompare(b[1][0].counterparty_name ?? ''));
  const cards = ordered.map(([key,group])=><EvidenceGroup key={key} rows={group} isOrg={isOrg}/>);
  return <section className="archive-spicyentities-rel-group" data-spicyentities-rel-group="testified_representing">
    <h3>{isOrg ? 'Witnesses who represented this organization' : 'Organizations represented in testimony'} ({groups.size})</h3>
    {rows.length < total && <p className="archive-source-meta">Based on {rows.length} of {total.toLocaleString()} testimony records.</p>}
    <ul className="archive-entity-list">{cards.slice(0,6)}</ul>
    {cards.length > 6 && <details><summary>Show {cards.length-6} more {isOrg ? 'witnesses' : 'organizations'}</summary>
      <ul className="archive-entity-list">{cards.slice(6)}</ul>
    </details>}
  </section>;
}

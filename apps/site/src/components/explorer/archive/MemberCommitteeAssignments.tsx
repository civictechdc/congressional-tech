import {recordedCongresses} from './member-service.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {committeeLabel, congressLabel, indexCommittees, type CommitteeCatalogInput} from './archive-metadata.ts';
import {PublicLink, day} from './ArchiveRows.tsx';
import type {MemberAssignmentHistory} from './spicyentities-lookup.ts';

interface CommitteeGroup {
  code: string;
  roster: any[];
  history: MemberAssignmentHistory[];
}

export function MemberCommitteeAssignments({roster, history, catalog, compact, onCommittee}: {
  roster: any[];
  history: readonly MemberAssignmentHistory[];
  catalog?: CommitteeCatalogInput;
  compact?: boolean;
  onCommittee?: (code: string) => void;
}) {
  const groups = new Map<string, CommitteeGroup>();
  function group(id: string, code: string) {
    let current = groups.get(id);
    if (!current) {
      current = {code, roster:[], history:[]};
      groups.set(id, current);
    }
    return current;
  }
  for (const [index, raw] of roster.entries()) {
    if (!raw) continue;
    const row = typeof raw === 'string' ? {name:raw} : raw;
    const code = String(row.committee_key || row.system_code || '').trim().toLowerCase();
    group(code || 'roster:'+index, code).roster.push(row);
  }
  for (const record of history) {
    const code = record.committeeCode || '';
    group(code || record.entityId, code).history.push(record);
  }
  if (!groups.size) return null;
  const indexed = indexCommittees(catalog);
  const sections = [...groups].map(([id, {code, roster, history}]) => {
    const rows = [...roster].sort((a,b) => Number(b.congress || 0) - Number(a.congress || 0));
    const name = rows.find(row => row.name)?.name || history.find(row => row.name)?.name ||
      committeeLabel(code, indexed, rows[0]?.congress) || history[0]?.entityId || 'Committee name unavailable';
    const congresses = recordedCongresses(rows.map(row => row.congress));
    const navigable = code && (rows.length || indexed.has(code));
    return <li key={id} data-member-committee={id}>
      {navigable
        ? <ExplorerLink tab="committees" field="committee" value={code} onOpen={onCommittee}><strong>{name}</strong></ExplorerLink>
        : <strong>{name}</strong>}
      {congresses && <div className="archive-source-meta">{congresses}</div>}
      <details data-member-committee-history>
        <summary>Assignment history</summary>
        {rows.length > 0 && <ul className="archive-entity-list">
          {rows.map((row,index) => <li key={index} data-member-roster-congress={String(row.congress ?? '')}>
            {[congressLabel(row.congress),row.name !== name ? row.name : null,
              row.role || row.title, (row.rank_in_party ?? row.rank) != null ? `Rank ${row.rank_in_party ?? row.rank}` : null]
              .filter(Boolean).join(' · ') || 'Archived roster entry'}
            <div className="archive-source-meta">
              {[row.congress_basis === 'directory' ? 'Congressional Directory' : 'Archive roster',
                row.edition_date ? day(row.edition_date) : null,
                row.position_basis === 'inferred' ? 'Role inferred' : null].filter(Boolean).join(' · ')}
              {row.source_granule && (/^https?:\/\//i.test(row.source_granule)
                ? <> · <PublicLink url={row.source_granule}>Roster source</PublicLink></>
                : <> · {row.source_granule}</>)}
              {row.source_line && <> · Line {row.source_line}</>}
            </div>
          </li>)}
        </ul>}
        {history.map(row => <div className="archive-source-meta" key={row.relationshipKey}
          data-member-registry-assignment={row.relationshipKey}>
          <strong>Registry history</strong>
          {row.name && row.name !== name && <> · {row.name}</>}
          {' · '}{row.episodes} {row.episodes === 1 ? 'episode' : 'episodes'}
          {row.from && <> · First recorded {row.from}</>}
          {row.through && <> · Through {row.through}</>}
          {row.role && <> · {row.role}</>}
          {row.current && <> · Marked current</>}
          {row.assumedOpen && <> · Assumed open</>}
          {row.conflict && <> · Sources disagree</>}
          {' · Source: '}{row.source}
        </div>)}
      </details>
    </li>;
  });
  return <div className="archive-entity-section">
    <h3>Committee Assignments ({groups.size})</h3>
    <ul className="archive-entity-list">{compact ? sections.slice(0,5) : sections}</ul>
    {compact && sections.length > 5 && <details data-member-more-committees>
      <summary>Show {sections.length-5} more committees</summary>
      <ul className="archive-entity-list">{sections.slice(5)}</ul>
    </details>}
  </div>;
}

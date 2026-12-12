import {committeeLabel, formatChamber, indexCommittees, type CommitteeCatalogInput} from './archive-metadata.ts';
import {ExplorerLink} from './ExplorerLink.tsx';

type Action = {name: string; date: string; records: number};
type Group = {code: string; label: string; actions: Action[]; notices: Set<string>};

export function SubjectCommittees({subject, catalog, nomination, compact, onCommittee}: {
  subject: any; catalog?: CommitteeCatalogInput; nomination: boolean; compact?: boolean;
  onCommittee?: (code: string) => void;
}) {
  const committees = indexCommittees(catalog);
  const labelCounts = new Map<string, number>();
  const groups = new Map<string, Group>();
  function groupFor(item: any) {
    const code = String(typeof item === 'string' ? item : item.committee_key ?? item.system_code ?? '').trim().toLowerCase();
    const key = code || 'unknown-'+groups.size;
    let group = groups.get(key);
    if (!group) {
      const label = typeof item === 'object' && item.name && !item.activity && !item.activities ? item.name : '';
      group = {code, label: label || (code ? committeeLabel(code,committees,subject.congress) : 'Committee not stated'), actions: [], notices: new Set()};
      groups.set(key,group);
      labelCounts.set(group.label, (labelCounts.get(group.label) ?? 0) + 1);
    }
    return group;
  }
  for (const committee of subject.committees ?? []) if (committee) groupFor(committee);
  const activities = subject.committee_activities;
  for (const record of activities ?? []) {
    if (!record) continue;
    const committee = groupFor({system_code: record.committee_key ?? record.system_code});
    const actions = 'activities' in record ? record.activities : [record];
    if (!Array.isArray(actions)) committee.notices.add('The source did not supply readable activities for this committee.');
    else if (!actions.length) committee.notices.add('The source lists no activities for this committee.');
    for (const action of Array.isArray(actions) ? actions : []) {
      const name = action?.activity || action?.name || 'Activity name not stated';
      const sourceDate = action?.date instanceof Date ? action.date.toISOString() : String(action?.date ?? '');
      // Bill dates are calendar days, serialized by the catalog as UTC midnight.
      const date = nomination ? sourceDate : sourceDate.replace(/T00:00:00(?:\.000)?Z$/,'');
      // Published bill actions can lose time precision. Matching labels share a line, not an identity.
      const line = committee.actions.find(a => a.name === name && a.date === date);
      if (line) line.records++;
      else committee.actions.push({name,date,records:1});
    }
  }
  const coverage = nomination && !activities?.length
    ? activities === undefined ? 'This release does not include nomination committee activities.'
      : activities === null ? 'The source did not supply readable committee activities.' : 'The source lists no committee activity groups.'
    : '';
  if (!groups.size && (!coverage || compact)) return null;
  // A bill can visit committees with the same name in different chambers.
  for (const group of groups.values()) {
    if (labelCounts.get(group.label) === 1) continue;
    const chamber = formatChamber(committees.get(group.code)?.chamber);
    if (chamber) group.label = chamber + ' · ' + group.label;
  }
  return <section className="archive-entity-section">
    <h3>{activities?.length ? 'Committee activities' : 'Committees'}</h3>
    <ul className="archive-entity-list">{[...groups.entries()].map(([key,group])=><li key={key}>
      <strong>{group.code ? <ExplorerLink tab="committees" field="committee" value={group.code} onOpen={onCommittee}>{group.label}</ExplorerLink> : group.label}</strong>
      {group.actions.length > 0 && <ul>{(compact ? group.actions.slice(0,4) : group.actions).map(a=><li key={JSON.stringify(a)}>
        {a.name}{a.date ? <> · <time dateTime={a.date} title={a.date}>{a.date.replace(/T(\d{2}:\d{2})(?::\d{2})?Z$/, ' at $1 UTC')}</time></> : ' · Date not stated'}
        {a.records>1 && <span className="archive-source-meta"> · {a.records} recorded actions</span>}
      </li>)}</ul>}
      {compact && group.actions.length > 4 && <span className="archive-source-meta">{group.actions.slice(4).reduce((n,action)=>n + action.records,0)} more recorded actions in the full profile</span>}
      {[...group.notices].map(note=><p key={note} className="archive-source-meta">{note}</p>)}
    </li>)}</ul>
    {coverage && <p className="archive-source-meta">{coverage}</p>}
  </section>;
}

import {Children, type ReactNode} from 'react';
import {PublicLink} from './ArchiveRows.tsx';
import {buildSpicyGovLinks, ENTITY_SCHEMES, externalEntityIdUrl, normalizeEntityScheme} from './entity-resolvers.ts';
import type {ResolvedSpicyEntity} from './spicyentities-lookup.ts';

type Identifier = {scheme: string; value: string};
type Source = {label: string; value: string; href: string; biography: boolean};

const recordLabels: Record<string, string> = {
  bioguide: 'Congressional biography',
  fec_candidate: 'Candidate campaign finances',
  fec_committee: 'Committee campaign finances',
  federal_register_agency: 'Federal Register publications',
  regulations_gov_agency: 'Regulations.gov dockets',
  sec: 'SEC filings',
  sam: 'SAM.gov registration',
  ipeds_unitid: 'College Navigator profile',
  house_committee: 'Committee roster',
  ein: 'IRS nonprofit filings',
  lda_lobbyist: 'Lobbying filings',
  lda_registrant: 'Lobbying filings',
  lda_client: 'Lobbying filings',
};

function sourceRecords(ids: readonly Identifier[]) {
  const records = new Map<string, Source>();
  for (const id of ids) {
    const scheme = normalizeEntityScheme(id.scheme);
    const value = id.value.trim();
    const info = ENTITY_SCHEMES[scheme];
    if (!value || !info) continue;
    const href = externalEntityIdUrl(scheme, value);
    if (!href || records.has(href)) continue;
    records.set(href, {label: recordLabels[scheme] ?? info.label, value, href, biography: scheme === 'bioguide'});
  }
  for (const {href, value, label} of buildSpicyGovLinks(ids)) {
    records.set(href, {href, value, label, biography: false});
  }
  return [...records.values()];
}

function entityIds(entity: Pick<ResolvedSpicyEntity, 'identifiers'>) {
  return entity.identifiers.map(id => ({scheme: id.source_system, value: id.source_identifier}));
}

export function OrganizationSourceLinks({entity}: {entity: Pick<ResolvedSpicyEntity, 'identifiers'>}) {
  return <>{sourceRecords(entityIds(entity)).map(record =>
    <span key={record.href}> · <PublicLink url={record.href}>{record.label}</PublicLink> ({record.value})</span>
  )}</>;
}

export function ProfileSources({identifiers = [], entities = [], witnessDecisions = [], children}: {
  children?: ReactNode;
  identifiers?: readonly Identifier[];
  entities?: readonly Pick<ResolvedSpicyEntity, 'canonical_name' | 'identifiers'>[];
  witnessDecisions?: readonly {decision: string; lda_lobbyist_id: string | null}[];
}) {
  const groups = entities.map(entity => ({
    name: entity.canonical_name,
    ids: entityIds(entity),
  }));
  // Multiple matches must keep their records attributed to the right entity.
  const sections = groups.length <= 1
    ? [{name: '', records: sourceRecords([...identifiers, ...(groups[0]?.ids ?? [])])}]
    : [{name: '', records: sourceRecords(identifiers)}, ...groups.map(g => ({name: g.name, records: sourceRecords(g.ids)}))];
  const listed = new Set(sections.flatMap(s => s.records.map(r => r.href)));
  for (const review of witnessDecisions) {
    if (!review.lda_lobbyist_id) continue;
    const [record] = sourceRecords([{scheme:'lda_lobbyist', value:review.lda_lobbyist_id}]);
    if (record && !listed.has(record.href)) {
      sections.push({name: `Reviewed lobbyist match (${review.decision})`, records: [record]});
      listed.add(record.href);
    }
  }
  const populated = sections.filter(section => section.records.length);
  if (!populated.length && !Children.toArray(children).length) return null;
  const biographies = sections[0].records.filter(record => record.biography);
  const biography = biographies.length === 1 ? biographies[0] : undefined;
  return <>
    {biography && <p className="archive-entity-meta"><PublicLink url={biography.href}>Congressional biography</PublicLink></p>}
    <details className="archive-profile-sources">
      <summary>Sources</summary>
      {populated.map(({name, records}, index) => <div key={index}>
        {name && <strong>{name}</strong>}
        <ul>{records.map(record => <li key={record.href}>
          {record.href === biography?.href ? 'Bioguide ID' : <PublicLink url={record.href}>{record.label}</PublicLink>}
          {record.label !== record.value && <> · {record.value}</>}
        </li>)}</ul>
      </div>)}
      {children}
    </details>
  </>;
}

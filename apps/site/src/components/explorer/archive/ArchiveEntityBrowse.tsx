import {
  committeeShortLabel,
  congressLabel,
  formatBillStage,
  formatChamber,
  formatCommitteeType,
  formatMeetingType,
  formatSubject,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {day} from './ArchiveRows.tsx';
import {integer} from '../view/request-state.tsx';
import type {WitnessDirectoryRow} from '../reader/witness-directory.ts';

export type ArchiveTab = 'documents' | 'hearings' | 'committees' | 'witnesses' | 'organizations' | 'members' | 'subjects' | 'accountability';

export const ARCHIVE_TABS: ReadonlyArray<{
  key: ArchiveTab;
  label: string;
  noun: string;
  singular: string;
}> = [
  {key: 'documents', label: 'Documents', noun: 'documents', singular: 'document'},
  {key: 'hearings', label: 'Hearings', noun: 'hearings', singular: 'hearing'},
  {key: 'committees', label: 'Committees', noun: 'committees', singular: 'committee'},
  {key: 'witnesses', label: 'Witnesses', noun: 'witnesses', singular: 'witness'},
  {key: 'organizations', label: 'Organizations', noun: 'organizations', singular: 'organization'},
  {key: 'members', label: 'Members', noun: 'members', singular: 'member'},
  {key: 'subjects', label: 'Bills & Nominations', noun: 'bills and nominations', singular: 'bill or nomination'},
  {key: 'accountability', label: 'Accountability & Churn', noun: 'accountability records', singular: 'accountability record'},
];

export function visibleArchiveTabs(entityCounts?: Record<string, number>) {
  const hasOrganizations = typeof entityCounts?.organizations === 'number';
  return ARCHIVE_TABS.filter(tab => tab.key !== 'organizations' || hasOrganizations);
}

export function normalizeArchiveTab(raw: string | null | undefined): ArchiveTab {
  const clean = String(raw ?? '').trim().toLowerCase();
  switch (clean) {
    case 'hearings':
    case 'hearing':
    case 'meetings':
    case 'meeting':
      return 'hearings';
    case 'committees':
    case 'committee':
      return 'committees';
    case 'witnesses':
    case 'witness':
      return 'witnesses';
    case 'organizations':
    case 'organization':
    case 'orgs':
    case 'org':
      return 'organizations';
    case 'members':
    case 'member':
      return 'members';
    case 'subjects':
    case 'subject':
    case 'bills':
    case 'bill':
    case 'nominations':
    case 'nomination':
      return 'subjects';
    case 'accountability':
    case 'churn':
    case 'removed':
      return 'accountability';
    default:
      return 'documents';
  }
}

export function tabTotalCount(tab: ArchiveTab, docCount?: number, entityCounts?: Record<string, number>): number | null {
  if (tab === 'documents') return typeof docCount === 'number' ? docCount : null;
  if (tab === 'accountability') return null;
  if (!entityCounts) return null;
  switch (tab) {
    case 'hearings':
      return entityCounts.meetings ?? null;
    case 'committees':
      return entityCounts.committees ?? null;
    case 'witnesses':
      return null; // The release lists appearance records. The directory counts people and individual fallback records.
    case 'organizations':
      return entityCounts.organizations ?? null;
    case 'members':
      return entityCounts.members ?? null;
    case 'subjects': {
      const bills = entityCounts.bills ?? 0;
      const nominations = entityCounts.nominations ?? 0;
      return bills + nominations > 0 ? bills + nominations : (entityCounts.subjects ?? null);
    }
  }
}

export function ArchiveEntityRows({
  tab,
  rows,
  committeesCatalog,
  onInspectHearing,
  onInspectCommittee,
  onInspectWitness,
  onInspectPerson,
  onInspectOrganization,
  onInspectMember,
  onInspectSubject,
}: {
  tab: Exclude<ArchiveTab, 'documents' | 'accountability'>;
  rows: any[];
  committeesCatalog?: CommitteeCatalogInput;
  onInspectHearing: (key: string) => void;
  onInspectCommittee: (key: string) => void;
  onInspectWitness: (key: string) => void;
  onInspectPerson: (key: string) => void;
  onInspectOrganization?: (orgId: string) => void;
  onInspectMember: (bioguideId: string) => void;
  onInspectSubject: (key: string) => void;
}) {
  if (!rows.length) {
    return <p className="explorer-muted">No matching {ARCHIVE_TABS.find(t => t.key === tab)?.noun ?? 'records'} found.</p>;
  }
  return <ul className="archive-rows" data-archive-entity-list={tab}>{rows.map((item, idx) => {
    if (tab === 'hearings') {
      const ev = String(item.event_id ?? item.meeting_key ?? idx);
      const committeeNames = (item.committee_keys ?? [])
        .slice(0, 2)
        .map((ck: string) => committeeShortLabel(ck, committeesCatalog, item.meeting_date || item.congress));
      const contextParts = [
        congressLabel(item.congress),
        formatChamber(item.chamber),
        ...committeeNames,
        formatMeetingType(item.meeting_type),
      ].filter(Boolean);
      const docCount = item.documentCount ?? (Array.isArray(item.list_rows) ? item.list_rows.length : 0);
      const witnessCount = item.witnessCount ?? (Array.isArray(item.witnesses) ? item.witnesses.length : 0);
      return <li key={ev}>
        <div className="archive-row-main">
          {contextParts.length > 0 && <span className="archive-row-context">{contextParts.join(' · ')}</span>}
          <button type="button" className="archive-document" onClick={() => onInspectHearing(ev)}>
            <strong>{item.title || `Hearing ${ev}`}</strong>
            {item.status && <span className="archive-document-subtitle">Publisher status: {item.publisher_status??item.status}</span>}
          </button>
        </div>
        <span className="archive-row-format">{ev}</span>
        <div className="archive-row-dates">
          <span>Outcome: {item.outcome??'evidence unavailable in this release'}</span>
          {item.meeting_date ? <span>Hearing date: {day(item.meeting_date)}</span> : <span>Date not recorded</span>}
          <span>{integer(docCount)} {docCount === 1 ? 'document' : 'documents'}{witnessCount > 0 ? ` · ${integer(witnessCount)} ${witnessCount === 1 ? 'witness' : 'witnesses'}` : ''}</span>
        </div>
      </li>;
    }

    if (tab === 'committees') {
      const code = String(item.committee_key ?? item.system_code ?? idx).toLowerCase();
      const title = item.current_name || item.name || code.toUpperCase();
      const parentName = item.parent_key ? committeeShortLabel(item.parent_key, committeesCatalog) : null;
      const contextParts = [
        formatChamber(item.chamber),
        formatCommitteeType(item.type || item.committee_type),
        parentName ? `Subcommittee of ${parentName}` : null,
      ].filter(Boolean);
      const docCount = Number(item.doc_count ?? 0);
      const hearingCount = Number(item.hearing_count ?? 0);
      return <li key={code}>
        <div className="archive-row-main">
          {contextParts.length > 0 && <span className="archive-row-context">{contextParts.join(' · ')}</span>}
          <button type="button" className="archive-document" onClick={() => onInspectCommittee(code)}>
            <strong>{title}</strong>
            {item.jurisdiction && <span className="archive-document-subtitle">{String(item.jurisdiction).slice(0, 140)}{String(item.jurisdiction).length > 140 ? '…' : ''}</span>}
          </button>
        </div>
        <span className="archive-row-format">{code.toUpperCase()}</span>
        <div className="archive-row-dates">
          <span>{integer(docCount)} {docCount === 1 ? 'document' : 'documents'}</span>
          {hearingCount > 0 && <span>{integer(hearingCount)} {hearingCount === 1 ? 'hearing' : 'hearings'}</span>}
        </div>
      </li>;
    }

    if (tab === 'witnesses') {
      const entry: WitnessDirectoryRow = item;
      const inspect = entry.kind === 'person' ? onInspectPerson : onInspectWitness;
      return <li key={entry.kind + '/' + entry.key}>
        <div className="archive-row-main">
          {entry.organizations.length > 0 && <span className="archive-row-context">{entry.organizations.slice(0, 2).join(' · ')}</span>}
          <button type="button" className="archive-document" onClick={() => inspect(entry.key)}>
            <strong>{entry.label}</strong>
            {entry.positions.length > 0 && <span className="archive-document-subtitle">{entry.positions.slice(0, 2).join(' · ')}</span>}
          </button>
        </div>
        <span className="archive-row-format">{integer(entry.hearing_count)} {entry.hearing_count === 1 ? 'listed hearing' : 'listed hearings'}</span>
        <div className="archive-row-dates">
          <span>{integer(entry.document_count)} {entry.document_count === 1 ? 'document' : 'documents'}</span>
        </div>
      </li>;
    }

    if (tab === 'organizations') {
      const orgId = String(item.org_id ?? idx);
      const extIds: any[] = Array.isArray(item.organization_ids) ? item.organization_ids : [];
      const remainingIds=(item.externalIdCount ?? extIds.length)-Math.min(2,extIds.length);
      const contextParts = [
        item.taxonomy_parent,
        item.taxonomy_category,
        item.kind,
      ].filter(Boolean);
      const appCount = Number(item.appearance_count ?? 0);
      const nameCount = item.recordedNameCount ?? (Array.isArray(item.string_keys) ? item.string_keys.length : 0);
      return <li key={orgId}>
        <div className="archive-row-main">
          {contextParts.length > 0 && <span className="archive-row-context">{contextParts.join(' · ')}</span>}
          <button type="button" className="archive-document" onClick={() => onInspectOrganization?.(orgId)}>
            <strong>{item.display_name || orgId}</strong>
            {extIds.length > 0 && <span className="archive-document-subtitle">
              {extIds.slice(0,2).map((id: any) => `${id.scheme ?? id.id_scheme ?? ''}:${id.value ?? id.id_value ?? ''}`).join(' · ')}{remainingIds>0 && ` · ${integer(remainingIds)} more`}
            </span>}
          </button>
        </div>
        <span className="archive-row-format">{orgId}</span>
        <div className="archive-row-dates">
          <span>{integer(appCount)} {appCount === 1 ? 'appearance' : 'appearances'}</span>
          {nameCount > 0 && <span>{integer(nameCount)} recorded {nameCount === 1 ? 'name' : 'names'}</span>}
        </div>
      </li>;
    }

    if (tab === 'members') {
      const bio = String(item.bioguide_id ?? idx);
      const stateLabel = item.state ? (item.district != null ? `${item.state}-${item.district}` : String(item.state)) : null;
      const contextParts = [
        item.party,
        stateLabel,
        formatChamber(item.chamber),
      ].filter(Boolean);
      const termCount = item.termCount ?? (Array.isArray(item.terms) ? item.terms.length : 0);
      const docCount = item.documentCount ?? (Array.isArray(item.list_rows) ? item.list_rows.length : 0);
      return <li key={bio}>
        <div className="archive-row-main">
          {contextParts.length > 0 && <span className="archive-row-context">{contextParts.join(' · ')}</span>}
          <button type="button" className="archive-document" onClick={() => onInspectMember(bio)}>
            <strong>{item.name || bio}</strong>
          </button>
        </div>
        <span className="archive-row-format">{bio}</span>
        <div className="archive-row-dates">
          {termCount > 0 && <span>{integer(termCount)} {termCount === 1 ? 'term' : 'terms'}</span>}
          <span>{integer(docCount)} {docCount === 1 ? 'document' : 'documents'}</span>
        </div>
      </li>;
    }

    // tab === 'subjects'
    const sk = String(item.subject_key ?? item.bill_id ?? item.nomination_id ?? idx);
    const isNom = item.kind === 'nomination' || Boolean(item.nomination_id) || /^(?:\d+-)?pn-/i.test(sk);
    const label = formatSubject(sk, item);
    const heading = item.short_title || item.title || item.description || '';
    const contextParts = [
      congressLabel(item.congress),
      isNom ? 'Presidential Nomination' : 'Legislation',
      formatBillStage(item.status || item.stage),
      item.policy_area,
    ].filter(Boolean);
    const docCount = item.documentCount ?? (Array.isArray(item.list_rows) ? item.list_rows.length : 0);
    const actionDate = day(item.latest_action_date || item.introduced_date || item.received_date);
    return <li key={sk}>
      <div className="archive-row-main">
        {contextParts.length > 0 && <span className="archive-row-context">{contextParts.join(' · ')}</span>}
        <button type="button" className="archive-document" onClick={() => onInspectSubject(sk)}>
          <strong>{label}{heading && heading !== label ? ` — ${heading}` : ''}</strong>
          {item.sponsor_name && <span className="archive-document-subtitle">Sponsor: {item.sponsor_name}</span>}
        </button>
      </div>
      <span className="archive-row-format">{isNom ? 'Nomination' : 'Legislation'}</span>
      <div className="archive-row-dates">
        {actionDate && <span>{isNom ? 'Received/Action: ' : 'Action: '}{actionDate}</span>}
        <span>{integer(docCount)} {docCount === 1 ? 'document' : 'documents'}</span>
      </div>
    </li>;
  })}</ul>;
}

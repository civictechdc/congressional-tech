import {HearingMaterials} from './HearingMaterials.tsx';
import {meetingStatusLabel,subjectHeadline} from './hearing-resources.ts';
import {organizationType} from './organization-type.ts';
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
import type {ComponentProps, ReactNode} from 'react';
import {ExplorerLink} from './ExplorerLink.tsx';
import {profileRoles} from './profile-roles.ts';
import {day} from './ArchiveRows.tsx';
import {integer} from '../view/request-state.tsx';
import type {WitnessDirectoryRow} from '../reader/witness-directory.ts';
import {trackResultClick} from '../telemetry.ts';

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
  {key: 'accountability', label: 'Archive changes', noun: 'accountability records', singular: 'accountability record'},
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

function resultCount(value: number, singular: string) {
  return integer(value)+' '+singular+(value === 1 ? '' : 's');
}

type ResultLink = Pick<ComponentProps<typeof ExplorerLink>, 'tab' | 'field' | 'value' | 'onOpen'>;
function DirectoryResult({link, title, context, subtitle, actions, children}: {
  link: ResultLink; title: string; context?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode;
}) {
  return <li>
    <div className="archive-row-main">
      {link.value
        ? <ExplorerLink {...link} className="archive-document"><strong>{title}</strong></ExplorerLink>
        : <strong>{title}</strong>}
      {context && <span className="archive-row-context">{context}</span>}
      {subtitle && <div className="archive-document-subtitle">{subtitle}</div>}
      {actions}
    </div>
    <div className="archive-row-dates">{children}</div>
  </li>;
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
  onFilterDocuments,
  searchId,
  offset = 0,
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
  onFilterDocuments?: (field: ResultLink['field'], value: string) => void;
  searchId?: string;
  offset?: number;
}) {
  function withRankClick(resultKind: string, rank: number, handler?: (key: string) => void) {
    if (!handler) return undefined;
    return (value: string) => {
      trackResultClick({
        surface: 'archive',
        route_template: `/archive/${tab}`,
        result_kind: resultKind,
        item_id: value,
        rank,
        search_id: searchId,
      });
      handler(value);
    };
  }
  function documentCount(count: number | undefined, field: ResultLink['field'], value: string) {
    if (!count || !value) return null;
    return <ExplorerLink tab="documents" field={field} value={value}
      onOpen={onFilterDocuments && (key => onFilterDocuments(field,key))}>{resultCount(count,'document')}</ExplorerLink>;
  }
  if (!rows.length) {
    return <p className="explorer-muted">No matching {ARCHIVE_TABS.find(t => t.key === tab)?.noun ?? 'records'} found.</p>;
  }
  return <ul className="archive-rows" data-archive-entity-list={tab}>{rows.map((item, idx) => {
    if (tab === 'hearings') {
      const id = String(item.event_id ?? item.meeting_key ?? '');
      const committees = [...new Set<string>(item.committee_keys ?? [])];
      const context = <>
        {[formatChamber(item.chamber),formatMeetingType(item.meeting_type)].filter(Boolean).join(' · ')}
        {committees.map((key,index)=><span key={key}>
          {(index>0 || item.chamber || item.meeting_type) && ' · '}
          <ExplorerLink tab="committees" field="committee" value={key} onOpen={onInspectCommittee}>
            {committeeShortLabel(key,committeesCatalog,item.meeting_date || item.congress)}
          </ExplorerLink>
        </span>)}
      </>;
      const documents = item.documentCount ?? item.list_rows?.length ?? 0;
      const witnesses = item.witnessCount ?? item.witnesses?.length ?? 0;
      const status = meetingStatusLabel(item);
      return <DirectoryResult key={id || idx} link={{tab,field:'hearing',value:id,onOpen:withRankClick('hearing',offset+idx+1,onInspectHearing)}}
        title={item.title || 'Untitled hearing'} context={context}
        actions={id && (documents>0 || item.outcome==='held') && <HearingMaterials event={id} listing={item}/>}>
        <span>{item.meeting_date ? day(item.meeting_date) : 'Date unavailable'}</span>
        {status && <span>{status}</span>}
        {documentCount(documents,'hearing',id)}
        {witnesses > 0 && <span>{resultCount(witnesses,'witness listing')}</span>}
      </DirectoryResult>;
    }

    if (tab === 'committees') {
      const code = String(item.committee_key ?? item.system_code ?? '').toLowerCase();
      const context = [formatChamber(item.chamber), formatCommitteeType(item.type || item.committee_type)].filter(Boolean).join(' · ');
      return <DirectoryResult key={code || idx} link={{tab,field:'committee',value:code,onOpen:withRankClick('committee',offset+idx+1,onInspectCommittee)}}
        title={item.current_name || item.name || code.toUpperCase()} context={context} subtitle={item.jurisdiction}>
        {item.parent_key && <ExplorerLink tab={tab} field="committee" value={item.parent_key} onOpen={onInspectCommittee}>
          Parent: {committeeShortLabel(item.parent_key,committeesCatalog)}
        </ExplorerLink>}
        {code && <ExplorerLink tab="documents" field="committee" value={code}
          onOpen={onFilterDocuments && (key=>onFilterDocuments('committee',key))}>Find documents</ExplorerLink>}

      </DirectoryResult>;
    }

    if (tab === 'witnesses') {
      const entry: WitnessDirectoryRow = item;
      const roles = profileRoles(entry.positions);
      const orgs = [...new Map(entry.organizations.map(name=>[name.toLowerCase().replace(/^the /,''),name])).values()];
      return <DirectoryResult key={entry.kind+entry.key}
        link={{tab,field:entry.kind,value:entry.key,onOpen:withRankClick(entry.kind === 'person' ? 'person' : 'witness',offset+idx+1,entry.kind === 'person' ? onInspectPerson : onInspectWitness)}}
        title={entry.label} context={orgs.slice(0,2).join(' · ')} subtitle={roles.slice(0,2).join(' · ')}>
        <span>{resultCount(entry.hearing_count,'listed hearing')}</span>
        {documentCount(entry.document_count,entry.kind,entry.key)}
      </DirectoryResult>;
    }

    if (tab === 'organizations') {
      const id = String(item.org_id ?? '');
      return <DirectoryResult key={id || idx} link={{tab,field:'org',value:id,onOpen:withRankClick('organization',offset+idx+1,onInspectOrganization)}}
        title={item.display_name || 'Unnamed organization'} context={organizationType(item.kind)}>
        {item.appearance_count > 0 && <span>{resultCount(item.appearance_count,'witness listing')}</span>}
      </DirectoryResult>;
    }

    if (tab === 'members') {
      const id = String(item.bioguide_id ?? '');
      const district = item.district != null && item.state ? item.state+'-'+item.district : item.state;
      const terms = item.termCount ?? item.terms?.length ?? 0;
      return <DirectoryResult key={id || idx} link={{tab,field:'member',value:id,onOpen:withRankClick('member',offset+idx+1,onInspectMember)}}
        title={item.name || 'Unnamed member'} context={[item.party,district,formatChamber(item.chamber)].filter(Boolean).join(' · ')}>
        {terms > 0 && <span>{resultCount(terms,'term')}</span>}
        {documentCount(item.documentCount ?? item.list_rows?.length,'member',id)}
      </DirectoryResult>;
    }

    const id = String(item.subject_key ?? item.bill_id ?? item.nomination_id ?? '');
    const isNom = item.kind === 'nomination' || Boolean(item.nomination_id) || /^(?:\d+-)?pn-/i.test(id);
    const label = formatSubject(id,item);
    const heading = subjectHeadline(item);
    const context = [congressLabel(item.congress), isNom ? 'Presidential nomination' : 'Legislation',
      formatBillStage(item.status || item.stage),item.policy_area].filter(Boolean).join(' · ');
    const date = item.latest_action_date || item.introduced_date || item.received_date;
    return <DirectoryResult key={id || idx} link={{tab,field:'subject',value:id,onOpen:withRankClick(isNom ? 'nomination' : 'bill',offset+idx+1,onInspectSubject)}}
      title={heading && heading !== label ? label+' — '+heading : label} context={context}
      subtitle={item.sponsor_name && <>Sponsor · {item.sponsor_member_key
        ? <ExplorerLink tab="members" field="member" value={item.sponsor_member_key} onOpen={onInspectMember}>{item.sponsor_name}</ExplorerLink>
        : item.sponsor_name}</>}>
      {date && <span>{item.latest_action_date ? 'Latest action' : item.introduced_date ? 'Introduced' : 'Received'} {day(date)}</span>}
      {documentCount(item.documentCount ?? item.list_rows?.length,'subject',id)}
    </DirectoryResult>;
  })}</ul>;
}

import {ProfileHearingList} from './ProfileHearingList.tsx';
import {profileRole} from './profile-roles.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {committeeLabel, congressLabel, formatBytes, presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {PublicLink, StatementDocuments, day} from './ArchiveRows.tsx';
import {formatRankedName} from '../reader/archive-entities.ts';
import {groupWitnessHearingDocuments} from './witness-hearing-documents.ts';
import {committeePageLabel, hearingDateText, hearingDocumentLabels, hearingRoleGroups, hearingStatementRoles, orderHearingRoles} from './witness-hearing-presentation.ts';

type EntityHandlers = {
  onSelect?: (row: number) => void;
  onHearing?: (key: string) => void;
  onWitness?: (key: string) => void;
  onCommittee?: (key: string) => void;
  onOrganization?: (key: string) => void;
};

export function appearanceListingNote(item: any): string | null {
  if (item?.listing_status !== 'no_longer_listed') return null;
  return item.unlisted_since
    ? `No longer listed by Congress.gov since ${day(item.unlisted_since)}`
    : 'No longer listed by Congress.gov';
}

export function WitnessDocumentList({documents, label, context, hearingDay, statementRole, committeesCatalog, onSelect}: {
  documents: any[];
  label: string;
  context?: string;
  hearingDay?: string;
  statementRole?: ReturnType<typeof hearingStatementRoles>[number];
  committeesCatalog?: CommitteeCatalogInput;
  onSelect: (row: number) => void;
}){
  if (!documents.length) return null;
  const presentations = documents.map(doc => presentDocument(doc, undefined, undefined, undefined, committeesCatalog));
  const labels = hearingDocumentLabels(documents.map((doc, index) => ({
    title: presentations[index].title, kindLabel:presentations[index].kinds[0], filename: doc.filename, kinds: doc.document_kind,
  })), statementRole?.qualifier, statementRole?.preserveTitle);
  const entries = (start: number, end: number) => <ul className="archive-hearing-documents" aria-label={label}>
    {documents.slice(start, end).map((doc, offset) => {
      const index = start + offset;
      const pres = presentations[index];
      const text = labels[index];
      const kind = pres.kinds[0];
      const originalTitle = text === pres.title || text.startsWith(`${pres.title} · file `);
      const type = [originalTitle && kind !== pres.title ? kind : '', pres.format, formatBytes(doc.saved_bytes)].filter(Boolean).join(', ');
      const documentDay = day(doc.document_date);
      const documentDate = documentDay && documentDay !== hearingDay ? hearingDateText(documentDay) : '';
      const metadata = [documentDate, type].filter(Boolean).join(' · ');
      const name = [text, context, documentDate].filter(Boolean).join(', ');
      return <li key={doc.list_row}>
        <button type="button" className="explorer-text-button archive-hearing-document-link"
          data-witness-document={doc.list_row} data-witness-document-title={pres.title}
          aria-label={name} title={originalTitle ? undefined : pres.title}
          onClick={() => onSelect(doc.list_row)}>{text}</button>
        {metadata && <span className="archive-source-meta">{metadata}</span>}
      </li>;
    })}
  </ul>;
  const pageSize = 20;
  return <>
    {entries(0, pageSize)}
    {documents.length > pageSize && <details className="archive-hearing-documents-more">
      <summary>Show {documents.length - pageSize} more documents</summary>
      {entries(pageSize, documents.length)}
    </details>}
  </>;
}

export function WitnessHearingSections({
  appearances,
  documents,
  heading = 'Hearing Appearances',
  sectionId,
  showMemberStatements = false,
  compact,
  committeesCatalog,
  witnessKey,
  personName,
  displayName,
  recordLabel,
  otherHeading = 'Other documents',
  onSelect,
  onHearing,
  onWitness,
  onCommittee,
  onOrganization,
}: EntityHandlers & {
  appearances: any[];
  documents: any[];
  heading?: string;
  sectionId?: string;
  showMemberStatements?: boolean;
  compact?: boolean;
  committeesCatalog?: CommitteeCatalogInput;
  witnessKey?: string;
  personName?: string;
  displayName?: string;
  recordLabel?: string | null;
  otherHeading?: string;
}){
  const {hearings, otherDocuments} = groupWitnessHearingDocuments(appearances.map(entry=>({
    ...entry, position:profileRole(entry.position),
  })), documents, witnessKey);
  const affiliation = (entry:any,field:'organization'|'on_behalf_of')=>{
    const label = entry[field];
    const links = (entry.org_links ?? []).filter((link:any)=>link.field===field && link.org_id && link.raw_text===label);
    const ids = [...new Set<string>(links.map((link:any)=>link.org_id))];
    return ids.length===1 ? <ExplorerLink tab="organizations" field="org" value={ids[0]} onOpen={onOrganization}>{label}</ExplorerLink> : label;
  };
  const isMemberStatement = (appearance: any) => showMemberStatements && appearance.witness_type === 'member_statement';
  let shown = hearings;
  if (compact) {
    const appearanceCards = hearings.filter(hearing => hearing.roles.some(({appearance}) => !isMemberStatement(appearance))).slice(0, 5);
    const statementCards = hearings.filter(hearing => hearing.roles.some(({appearance}) => isMemberStatement(appearance))).slice(0, 5);
    const compactCards = new Set([...appearanceCards, ...statementCards]);
    shown = hearings.filter(hearing => compactCards.has(hearing));
  }
  const documentList = (items: any[], label: string, context?: string, hearingDay?: string, statementRole?: ReturnType<typeof hearingStatementRoles>[number]) => onSelect &&
    <WitnessDocumentList documents={items} label={label} context={context} hearingDay={hearingDay}
      statementRole={statementRole} committeesCatalog={committeesCatalog} onSelect={onSelect}/>;

  return <>
    {hearings.length > 0 && <section id={sectionId} tabIndex={sectionId ? -1 : undefined} className="archive-entity-section archive-hearings-target" aria-label={heading}>
      <h3>{heading} ({hearings.length.toLocaleString('en-US')})</h3>
      <ProfileHearingList key={sectionId || witnessKey} items={shown} catalog={committeesCatalog} compact={compact}
        entries={hearing=>hearing.roles.map(role=>role.appearance)}>
      {page=><ul className="archive-entity-list archive-hearing-cards">
        {page.map(hearing => {
          const lead = hearing.roles[0].appearance;
          const orderedRoles = orderHearingRoles(hearing.roles);
          const roleData = orderedRoles.map(role => role.appearance);
          const {identities, distinctCount, colors} = hearingRoleGroups(roleData);
          const statementRoles = hearingStatementRoles(roleData, identities, orderedRoles.map(role =>
            role.documents.some(doc => doc.document_kind?.includes('witness-statement'))));
          const event = String(lead.event_id ?? lead.meeting_key ?? '').trim();
          const leadIsStatement = isMemberStatement(lead);
          const cleanTitle = String(lead.meeting_title || lead.title || '').trim().replace(/^[-–—]+\s+/, '').trim();
          const title = cleanTitle || (lead.package_id ? `Hearing Print ${lead.package_id}` :
            event ? `Hearing ${event}` : leadIsStatement ? '' :
            lead.page_url ? committeePageLabel(lead.page_url) : 'Recorded hearing appearance');
          const hearingDay = day(lead.meeting_date);
          const hearingDate = hearingDay ? hearingDateText(hearingDay) : '';
          const congress = congressLabel(lead.congress);
          const committees = [...new Set<string>(hearing.roles.flatMap(({appearance}) => appearance.committee_keys ?? []))];
          const sharedBiography = hearing.sharedDocuments.length === 1 &&
            hearing.sharedDocuments[0].document_kind?.includes('witness-biography');
          return <li key={hearing.key} className="archive-hearing-card" data-witness-hearing={hearing.key}>
            {(hearingDate || title) && <h4 className="archive-hearing-title">
              {hearingDate && <time className="archive-hearing-date" dateTime={hearingDay}>{hearingDate}</time>}
              {title && (event && onHearing
                ? <button type="button" className="explorer-text-button" onClick={() => onHearing(event)}><strong>{title}</strong></button>
                : lead.package_id
                  ? <PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(String(lead.package_id))}`}><strong>{title}</strong></PublicLink>
                  : lead.page_url && !leadIsStatement
                    ? <PublicLink url={lead.page_url}><strong>{title}</strong></PublicLink>
                    : <strong>{title}</strong>)}
            </h4>}
            {(committees.length > 0 || congress) && <div className="archive-hearing-context">
              {committees.map(committee => onCommittee
                ? <button key={committee} type="button" className="explorer-text-button" onClick={() => onCommittee(committee)}>{committeeLabel(committee, committeesCatalog, lead.meeting_date || lead.congress)}</button>
                : <span key={committee}>{committeeLabel(committee, committeesCatalog, lead.meeting_date || lead.congress)}</span>)}
              {congress && <span>{congress}</span>}
            </div>}
            <ul className="archive-hearing-roles" aria-label="Witness appearances">
              {orderedRoles.map(({appearance, witnessKey: source, documents: roleDocuments}, index) => {
                const isStatement = isMemberStatement(appearance);
                const appName = formatRankedName(appearance.name, appearance.rank);
                const rosterName = personName && appName && appName !== displayName && appearance.name !== personName ? appName : null;
                const role = [
                  rosterName ? `Listed as ${rosterName}` : null,
                  appearance.position, appearance.organization,
                  appearance.on_behalf_of ? `on behalf of ${appearance.on_behalf_of}` : null,
                ].filter(Boolean).join(' — ');
                const panel = appearance.panel == null ? null : recordLabel || isStatement ? String(appearance.panel) : `Panel ${appearance.panel}`;
                const notes = [panel, appearanceListingNote(appearance)].filter(Boolean);
                const documentContext = [
                  appearance.position, appearance.organization,
                  appearance.on_behalf_of ? `on behalf of ${appearance.on_behalf_of}` : null,
                  panel, hearingDate,
                ].filter(Boolean).join(', ');
                return <li key={`${source}:${index}`} className="archive-hearing-pair"
                  data-hearing-role-color={colors[index]} data-witness-appearance={source || undefined}>
                  <div className="archive-hearing-role">
                    {rosterName && <span className="archive-source-meta">Listed as {rosterName}</span>}
                    {appearance.position && <strong>{appearance.position}</strong>}
                    {appearance.organization && <span>{affiliation(appearance,'organization')}</span>}
                    {appearance.on_behalf_of && appearance.on_behalf_of!==appearance.organization && <span>On behalf of {affiliation(appearance,'on_behalf_of')}</span>}
                    {(notes.length > 0 || (source && onWitness) || isStatement) && <div className="archive-hearing-role-links">
                      {notes.length > 0 && <span className="archive-source-meta">{notes.join(' · ')}</span>}
                      {source && onWitness
                        ? <button type="button" className="explorer-text-button archive-hearing-appearance-link" onClick={() => onWitness(source)}>{isStatement ? 'Member statement' : 'Appearance'}</button>
                        : isStatement && <strong>Member statement</strong>}
                    </div>}
                    {isStatement && <>
                      {appearance.page_url && <PublicLink url={appearance.page_url}>Committee hearing page</PublicLink>}
                      <StatementDocuments urls={appearance.statement_document_urls} reviews={appearance.statement_document_reviews} />
                    </>}
                  </div>
                  {documentList(roleDocuments, isStatement ? 'Archived member statement documents' : role ? `Documents for ${role}` : 'Appearance documents', documentContext, hearingDay, statementRoles[index])}
                </li>;
              })}
            </ul>
            {onSelect && hearing.sharedDocuments.length > 0 && <div className="archive-hearing-pair archive-hearing-shared">
              <div>
                <h5>{sharedBiography ? 'Biography' : 'Shared documents'}</h5>
                <span>Shared by {orderedRoles.length === 2 && distinctCount === 2 ? 'both roles' : 'these appearances'}</span>
              </div>
              {documentList(hearing.sharedDocuments, 'Shared appearance documents', hearingDate, hearingDay)}
            </div>}
            {onSelect && hearing.hearingDocuments.length > 0 && <div className="archive-hearing-pair archive-hearing-material">
              <h5>Hearing documents</h5>
              {documentList(hearing.hearingDocuments, 'Hearing documents', hearingDate, hearingDay)}
            </div>}
          </li>;
        })}
      </ul>}
      </ProfileHearingList>
    </section>}
    {!compact && onSelect && otherDocuments.length > 0 && <section className="archive-entity-section" aria-label={otherHeading}>
      <h3>{otherHeading} ({otherDocuments.length})</h3>
      {documentList(otherDocuments, otherHeading)}
    </section>}
  </>;
}

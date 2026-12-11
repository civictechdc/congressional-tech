import {committeeLabel, presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {PublicLink, StatementDocuments, day} from './ArchiveRows.tsx';
import {formatRankedName} from '../reader/archive-entities.ts';
import {groupWitnessHearingDocuments} from './witness-hearing-documents.ts';

type EntityHandlers = {
  onSelect?: (row: number) => void;
  onHearing?: (key: string) => void;
  onWitness?: (key: string) => void;
  onCommittee?: (key: string) => void;
};

export function appearanceListingNote(item: any): string | null {
  if (item?.listing_status !== 'no_longer_listed') return null;
  return item.unlisted_since
    ? `No longer listed by Congress.gov since ${day(item.unlisted_since)}`
    : 'No longer listed by Congress.gov';
}

function WitnessDocumentList({documents, label, committeesCatalog, onSelect}: {
  documents: any[];
  label: string;
  committeesCatalog?: CommitteeCatalogInput;
  onSelect: (row: number) => void;
}){
  if (!documents.length) return null;
  const entries = (items: any[]) => <ul className="archive-hearing-documents" aria-label={label}>
    {items.map(doc => {
      const pres = presentDocument(doc, undefined, undefined, undefined, committeesCatalog);
      const kind = pres.kinds[0];
      const type = kind && pres.format ? `${kind} (${pres.format})` : kind || pres.format;
      const metadata = [doc.document_date ? day(doc.document_date) : '', type].filter(Boolean).join(' · ');
      return <li key={doc.list_row}>
        <button type="button" className="explorer-text-button" data-witness-document={doc.list_row} onClick={() => onSelect(doc.list_row)}>{pres.title}</button>
        {metadata && <span className="archive-source-meta">{metadata}</span>}
      </li>;
    })}
  </ul>;
  const pageSize = 20;
  return <>
    {entries(documents.slice(0, pageSize))}
    {documents.length > pageSize && <details className="archive-hearing-documents-more">
      <summary>Show {documents.length - pageSize} more documents</summary>
      {entries(documents.slice(pageSize))}
    </details>}
  </>;
}

export function WitnessHearingSections({
  appearances,
  documents,
  heading = 'Hearing Appearances',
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
}: EntityHandlers & {
  appearances: any[];
  documents: any[];
  heading?: string;
  showMemberStatements?: boolean;
  compact?: boolean;
  committeesCatalog?: CommitteeCatalogInput;
  witnessKey?: string;
  personName?: string;
  displayName?: string;
  recordLabel?: string | null;
  otherHeading?: string;
}){
  const {hearings, otherDocuments} = groupWitnessHearingDocuments(appearances, documents, witnessKey);
  const isMemberStatement = (appearance: any) => showMemberStatements && appearance.witness_type === 'member_statement';
  let shown = hearings;
  if (compact) {
    const appearanceCards = hearings.filter(hearing => hearing.roles.some(({appearance}) => !isMemberStatement(appearance))).slice(0, 5);
    const statementCards = hearings.filter(hearing => hearing.roles.some(({appearance}) => isMemberStatement(appearance))).slice(0, 5);
    const compactCards = new Set([...appearanceCards, ...statementCards]);
    shown = hearings.filter(hearing => compactCards.has(hearing));
  }
  const documentList = (items: any[], label: string) => onSelect &&
    <WitnessDocumentList documents={items} label={label} committeesCatalog={committeesCatalog} onSelect={onSelect}/>;

  return <>
    {hearings.length > 0 && <section className="archive-entity-section" aria-label={heading}>
      <h3>{heading} ({appearances.length})</h3>
      <ul className="archive-entity-list">
        {shown.map(hearing => {
          const lead = hearing.roles[0].appearance;
          const event = String(lead.event_id ?? lead.meeting_key ?? '').trim();
          const leadIsStatement = isMemberStatement(lead);
          const cleanTitle = String(lead.meeting_title || lead.title || '').trim().replace(/^[-–—]+\s+/, '').trim();
          const title = cleanTitle || (lead.package_id ? `Hearing Print ${lead.package_id}` :
            event ? `Hearing ${event}` : leadIsStatement ? '' :
            lead.page_url ? 'Committee hearing page' : lead.occasion || 'Recorded Hearing Appearance');
          const committees = [...new Set<string>(hearing.roles.flatMap(({appearance}) => appearance.committee_keys ?? []))];
          return <li key={hearing.key} data-witness-hearing={hearing.key}>
            {title && (event && onHearing
              ? <button type="button" className="explorer-text-button" onClick={() => onHearing(event)}><strong>{title}</strong></button>
              : lead.package_id
                ? <PublicLink url={`https://www.govinfo.gov/app/details/${encodeURIComponent(String(lead.package_id))}`}><strong>{title}</strong></PublicLink>
                : lead.page_url && !leadIsStatement
                  ? <PublicLink url={lead.page_url}><strong>{title}</strong></PublicLink>
                  : <strong>{title}</strong>)}
            {lead.meeting_date && <span className="archive-source-meta archive-hearing-date">{day(lead.meeting_date)}</span>}
            {committees.length > 0 && <div className="archive-pill-list">
              {committees.map(committee => onCommittee
                ? <button key={committee} type="button" className="archive-measure-pill" onClick={() => onCommittee(committee)}>{committeeLabel(committee, committeesCatalog, lead.meeting_date || lead.congress)}</button>
                : <span key={committee} className="archive-measure-pill">{committeeLabel(committee, committeesCatalog, lead.meeting_date || lead.congress)}</span>)}
            </div>}
            <ul className="archive-hearing-roles" aria-label="Witness appearances">
              {hearing.roles.map(({appearance, witnessKey: source, documents: roleDocuments}, index) => {
                const isStatement = isMemberStatement(appearance);
                const appName = formatRankedName(appearance.name, appearance.rank);
                const role = [
                  personName && appName && appName !== displayName && appearance.name !== personName ? `Listed as ${appName}` : null,
                  appearance.position, appearance.organization,
                  appearance.on_behalf_of ? `on behalf of ${appearance.on_behalf_of}` : null,
                ].filter(Boolean).join(' — ');
                const panel = appearance.panel == null ? null : recordLabel || isStatement ? String(appearance.panel) : `Panel ${appearance.panel}`;
                const notes = [panel, appearanceListingNote(appearance)].filter(Boolean);
                return <li key={`${source}:${index}`} data-witness-appearance={source || undefined}>
                  <div className="archive-hearing-role">
                    {role && <strong>{role}</strong>}
                    {source && onWitness
                      ? <button type="button" className="archive-measure-pill" onClick={() => onWitness(source)}>{isStatement ? 'Member statement' : 'Appearance'}</button>
                      : isStatement && <strong>Member statement</strong>}
                  </div>
                  {notes.length > 0 && <p className="archive-source-meta">{notes.join(' · ')}</p>}
                  {isStatement && <>
                    {appearance.page_url && <PublicLink url={appearance.page_url}>Committee hearing page</PublicLink>}
                    <StatementDocuments urls={appearance.statement_document_urls} reviews={appearance.statement_document_reviews} />
                  </>}
                  {documentList(roleDocuments, isStatement ? 'Archived member statement documents' : role ? `Documents for ${role}` : 'Appearance documents')}
                </li>;
              })}
            </ul>
            {onSelect && hearing.sharedDocuments.length > 0 && <>
              <h4>Documents shared by these appearances</h4>
              {documentList(hearing.sharedDocuments, 'Shared appearance documents')}
            </>}
            {onSelect && hearing.hearingDocuments.length > 0 && <>
              <h4>Hearing documents</h4>
              {documentList(hearing.hearingDocuments, 'Hearing documents')}
            </>}
          </li>;
        })}
      </ul>
    </section>}
    {!compact && onSelect && otherDocuments.length > 0 && <section className="archive-entity-section" aria-label={otherHeading}>
      <h3>{otherHeading} ({otherDocuments.length})</h3>
      {documentList(otherDocuments, otherHeading)}
    </section>}
  </>;
}

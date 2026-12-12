import {formatBytes, presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {day} from './ArchiveRows.tsx';
import {hearingDateText, hearingDocumentLabels, type hearingStatementRoles} from './witness-hearing-presentation.ts';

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

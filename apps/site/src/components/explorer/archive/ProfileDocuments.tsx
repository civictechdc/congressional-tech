import {day} from './ArchiveRows.tsx';
import {RecordPage} from './RecordPage.tsx';
import {presentDocument, type CommitteeCatalogInput} from './archive-metadata.ts';
import {hearingDateText, hearingDocumentLabels} from './witness-hearing-presentation.ts';

type Props = {documents:any[];catalog?:CommitteeCatalogInput;onSelect:(row:number)=>void};

export function ProfileDocuments(props:Props) {
  return <RecordPage items={props.documents} limit={20} label="documents">{page=>
    <DocumentLinks {...props} documents={page}/>
  }</RecordPage>;
}

export function DocumentLinks({documents:docs,date,catalog,onSelect}:Props & {date?:string}) {
  const records = docs.map(doc=>presentDocument(doc,undefined,undefined,undefined,catalog));
  const titles = records.map(p=>p.title);
  const labels = hearingDocumentLabels(records.map((p,i)=>({
    title: p.subtitle && titles.indexOf(p.title)!==titles.lastIndexOf(p.title) ? p.title+' · '+p.subtitle : p.title,
    filename:docs[i].filename, kinds:docs[i].document_kind,
  })));
  return <ul className="archive-hearing-documents">
  {docs.map((doc,i)=>{
    const documentDate=day(doc.document_date);
    const metadata=[documentDate && documentDate!==date && hearingDateText(documentDate),records[i].format].filter(Boolean);
    return <li key={doc.list_row}>
      <button type="button" className="explorer-text-button archive-hearing-document-link"
        onClick={()=>onSelect(doc.list_row)}>{labels[i]}</button>
      {metadata.length>0 && <span className="archive-source-meta">{metadata.join(' · ')}</span>}
    </li>;
  })}
  </ul>;
}

import {
  cleanIdentityNote,
  formatBytes,
  isPublisherErrorTitle,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {HearingLinks, PublicLink, day, siteBase} from './ArchiveRows.tsx';
import {recoveryLabel} from '../reader/archive-display.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {integer} from '../view/request-state.tsx';
import {trackResultClick} from '../telemetry.ts';

export type AccountabilityKind = 'all' | 'removed' | 'review' | 'retired' | 'recovered' | 'identity_notes' | 'multi_edition';

const CHURN_LABELS: Record<string, string> = {
  removed_on: 'Removed from hearing page',
  review_removed: 'Removed by review',
  retired_redirected: 'Archive address replaced',
  retired_removed: 'Archive address retired',
  recovered_only: 'Recovered document',
  identity_note: 'Recovery evidence',
  multi_edition: 'Multiple editions',
};

export function ChangeFilter({kind, counts, onChange}:{
  kind:AccountabilityKind;
  counts?:Record<string,number>;
  onChange:(kind:AccountabilityKind)=>void;
}) {
  const choices:Array<[AccountabilityKind,string,number|undefined]> = [
    ['all','All changes',counts?.all],
    ['retired','Retired links',counts && counts.retiredRedirected + counts.retiredRemoved],
    ['removed','Removed by committee',counts?.removedOn],
    ['review','Hidden after review',counts?.hidden],
    ['recovered','Recovered',counts?.recoveredOnly],
    ['identity_notes','Recovery evidence',counts?.withIdentityNote],
    ['multi_edition','Multiple editions',counts?.multiEdition],
  ];
  return <label><span>Change type</span>
    <select aria-label="Change type" value={kind} onChange={e=>onChange(e.currentTarget.value as AccountabilityKind)}>
      {choices.map(([value,label,n])=><option key={value} value={value}>
        {label}{n!==undefined && Number.isFinite(n) ? ' ('+integer(n)+')' : ''}
      </option>)}
    </select>
  </label>;
}

function LinkHistory({item,onNavigateKey}:{item:any;onNavigateKey:(key:string)=>void}) {
  const history:any[]=item.history??[item];
  return <details className="archive-link-history">
    <summary>Link history{history.length>1?' ('+history.length+')':''}</summary>
    <p>{item.successor_key
      ? 'The archive now redirects the old link to a replacement.'
      : 'The archive retired this link without naming a replacement. This does not establish that Congress removed the document.'}</p>
    {history.map(address=><div key={address.link_key}>
      {address.last_filename && <span>Former filename · {address.last_filename}</span>}
      {!address.successor_key && <ExplorerLink tab="documents" field="key" value={address.link_key} onOpen={onNavigateKey}>
        View archived link notice
      </ExplorerLink>}
      {address.last_release_id && <span>Last archive release · <code>{address.last_release_id}</code></span>}
    </div>)}
  </details>;
}

function RetiredRecord({item,onNavigateKey,catalog}:{
  item:any; onNavigateKey:(key:string)=>void; catalog?:CommitteeCatalogInput;
}) {
  const targets:any[]=item.targets??[];
  const history=item.history??[item];
  const title=history[0].last_filename?.replace(/[-_]+/g,' ') || 'Former document address';
  return <li className="archive-retired-record">
    <div className="archive-row-main">
      <span className="archive-row-context">{item.successor_key ? CHURN_LABELS.retired_redirected :
        targets.length===1 ? 'Retired link · Another edition is available' :
        targets.length>1 ? 'Retired link · Other editions are available' : 'Retired link · No current edition found'}</span>
      {targets.map(({key,document},i)=>{
        const doc=presentDocument(document,undefined,undefined,undefined,catalog);
        const date=document.document_date && document.document_date_status!=='suspect'
          ? day(document.document_date) : document.first_captured ? 'Captured '+day(document.first_captured) : null;
        const info=[...doc.contextParts,doc.format,date].filter(text=>text && text!==doc.title);
        return <div key={key}>
          <ExplorerLink className="archive-document" tab="documents" field="key" value={key} onOpen={onNavigateKey}>
            <strong>{targets.length>1 && 'Edition '+(i+1)+' · '}{doc.title}</strong>
          </ExplorerLink>
          {info.length>0 && <div className="archive-source-meta">{[...new Set(info)].join(' · ')}</div>}
        </div>;
      })}
      {targets.length===0 && <ExplorerLink tab="documents" field="key" value={item.successor_key||item.link_key} onOpen={onNavigateKey}>
        {item.successor_key ? 'Open replacement document' : 'View link notice'} · {title}
      </ExplorerLink>}
      {targets.length>0 && <LinkHistory item={item} onNavigateKey={onNavigateKey}/>}
    </div>
  </li>;
}

export function AccountabilityView({
  data,
  committeesCatalog,
  kindFilter,
  onSelect,
  onNavigateKey,
  offset,
  pageSize,
  onOffsetChange,
  searchId,
}: {
  data: any;
  committeesCatalog?: CommitteeCatalogInput;
  kindFilter: AccountabilityKind;
  onSelect: (listRow: number) => void;
  onNavigateKey: (key: string) => void;
  offset: number;
  pageSize: number;
  onOffsetChange: (nextOffset: number) => void;
  searchId?: string;
}) {
  if (!data) return null;
  const counts = data.counts ?? {};
  const availability = data.availability ?? {};
  const rows: any[] = Array.isArray(data.rows) ? data.rows : [];
  const feedHref = `${siteBase()}/archive/feed.xml`;

  const missingNotices = [
    availability.retiredLinks === 'missing' ? 'This release does not include retired addresses.' : null,
    availability.removedOn === 'missing' ? 'Hearing-page removal dates are unavailable for this release.' : null,
    availability.recoveries === 'missing' ? 'Recovery records are unavailable for this release.' : null,
  ].filter(Boolean) as string[];

  return <section className="archive-accountability" aria-label="Archive changes" data-archive-accountability>
    <div className="archive-results-bar">
      <p className="archive-total" data-archive-total>
        {data.total===1?'1 record':integer(data.total)+' records'}
      </p>
      <a href={feedHref}>Subscribe to changes</a>
    </div>
    {kindFilter==='retired' && <p className="archive-source-meta">
      A retired archive link can still have another edition. Links to the same record are grouped.
    </p>}
    {missingNotices.length > 0 && <div role="status" className="archive-notice">
      {missingNotices.map(msg => <p key={msg}>{msg}</p>)}
    </div>}

    {rows.length === 0 ? (
      <p className="explorer-muted">
        {kindFilter === 'removed' && availability.removedOn === 'ready' && counts.removedOn === 0
          ? 'No matching documents have a recorded removal from a committee hearing page.'
          : 'No matching changes in this release.'}
      </p>
    ) : (
      <>
        <ul className="archive-rows archive-accountability-rows">
          {rows.map((item, index) => {
            const rank = offset + index + 1;
            if (item.churn_kind==='retired_removed'||item.churn_kind==='retired_redirected') {
              return <RetiredRecord key={item.link_key} item={item} catalog={committeesCatalog} onNavigateKey={key => {
                trackResultClick({
                  surface: 'archive',
                  route_template: '/archive/accountability',
                  result_kind: 'accountability',
                  item_id: key,
                  rank,
                  search_id: searchId,
                });
                onNavigateKey(key);
              }}/>;
            }
            const labels=(item.churn_kinds??[item.churn_kind]).map((kind:string)=>CHURN_LABELS[kind]);
            const doc = item.document ?? {};
            const recs: any[] = item.recoveries ?? [];
            const presented = presentDocument(doc, undefined, undefined, recs, committeesCatalog);
            const sources = new Map(recs.map(record => [JSON.stringify([record.kind,record.recovered_url,record.imported_at]),record]));
            const notes = [...new Set(recs.map(r=>cleanIdentityNote(r.identity_note)).filter(Boolean))];
            const removed = item.removed_on;
            const review = item.review_note;
            const editions = Number(item.edition_count)||0;
            const size = formatBytes(doc.saved_bytes);
            const publisherError = isPublisherErrorTitle(doc.title);
            const context = [...new Set([...labels,...presented.contextParts,...(publisherError ? ['Publisher error page'] : [])])].filter(label=>label!==presented.title);
            return <li key={item.list_row}>
              <div className="archive-row-main">
                <span className="archive-row-context">{context.join(' · ')}</span>
                <button type="button" className="archive-document" onClick={() => {
                  trackResultClick({
                    surface: 'archive',
                    route_template: '/archive/accountability',
                    result_kind: 'accountability',
                    item_id: typeof item.link_key === 'string' && item.link_key ? item.link_key : `row:${item.list_row}`,
                    rank,
                    search_id: searchId,
                  });
                  onSelect(item.list_row);
                }}>
                  <strong>{presented.title}</strong>
                  {doc.edition_title && <span className="archive-document-subtitle">Title from linked edition</span>}
                  {presented.generatedTitle && presented.subtitle && <span className="archive-document-subtitle">{presented.subtitle}</span>}
                </button>
                <HearingLinks keys={doc.meeting_keys}/>
                {item.history && <LinkHistory item={item} onNavigateKey={onNavigateKey}/>}
                {Array.from(sources, ([sourceKey,record]) => <p className="archive-source-meta" key={sourceKey}>
                  {record.recovered_url
                    ? <PublicLink url={record.recovered_url}>{recoveryLabel(record.kind) || 'Recovery source'}</PublicLink>
                    : recoveryLabel(record.kind)}
                  {record.imported_at && ' · Added '+day(record.imported_at)}
                </p>)}
                {(notes.length > 0 || review) && <details open={kindFilter === 'identity_notes'}>
                  <summary>Why this record changed</summary>
                  {review && <p>{review}</p>}
                  {notes.map(note=><p key={note}>{note}</p>)}
                </details>}
              </div>
              {!publisherError && presented.format && <span className="archive-row-format">{presented.format}</span>}
              <div className="archive-row-dates">
                {removed && <span className="archive-row-removed">Removed {day(removed)}</span>}
                {size && <span>{size}</span>}
                {editions > 0 && <span>{integer(editions)} linked {editions === 1 ? 'edition' : 'editions'}</span>}
                {doc.document_date && doc.document_date_status!=='suspect' ? <span>Document date: {day(doc.document_date)}</span> : doc.first_captured ? <span>Captured {day(doc.first_captured)}</span> : null}
              </div>
            </li>;
          })}
        </ul>
        <nav className="explorer-pagination" aria-label="Archive changes pages">
          <button type="button" className="explorer-button" disabled={!offset} onClick={() => onOffsetChange(Math.max(0, offset - pageSize))}>Previous</button>
          <span>{data.total ? integer(offset + 1) : 0}–{integer(Math.min(offset + rows.length, data.total))} of {integer(data.total)}</span>
          <button type="button" className="explorer-button" disabled={data.next === null} onClick={() => onOffsetChange(data.next)}>Next</button>
        </nav>
      </>
    )}
  </section>;
}

import {
  cleanIdentityNote,
  formatBytes,
  isPublisherErrorTitle,
  presentDocument,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {PublicLink, day, siteBase} from './ArchiveRows.tsx';
import {recoveryLabel} from '../reader/archive-display.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {integer} from '../view/request-state.tsx';

export type AccountabilityKind = 'all' | 'removed' | 'retired' | 'recovered' | 'identity_notes' | 'multi_edition';

const CHURN_LABELS: Record<string, string> = {
  removed_on: 'Removed from hearing page',
  review_removed: 'Removed by review',
  retired_redirected: 'Archive address replaced',
  retired_removed: 'Archive address retired',
  recovered_only: 'Recovered document',
  identity_note: 'Recovery evidence',
  multi_edition: 'Multiple editions',
};

// Each result is a change. A removed document can also have a recovery or another edition.
function groupChanges(rows: any[]) {
  const groups = new Map<string, any[]>();
  for (const [index, row] of rows.entries()) {
    const key = Number.isSafeInteger(row.list_row) ? 'document/' + row.list_row
      : row.link_key ? 'address/' + row.link_key : 'change/' + index;
    const existing = groups.get(key);
    if (existing) existing.push(row);
    else groups.set(key, [row]);
  }
  return [...groups.entries()];
}

export function AccountabilityView({
  data,
  committeesCatalog,
  kindFilter,
  onKindFilter,
  onSelect,
  onNavigateKey,
  offset,
  pageSize,
  onOffsetChange,
}: {
  data: any;
  committeesCatalog?: CommitteeCatalogInput;
  kindFilter: AccountabilityKind;
  onKindFilter: (kind: AccountabilityKind) => void;
  onSelect: (listRow: number) => void;
  onNavigateKey: (key: string) => void;
  offset: number;
  pageSize: number;
  onOffsetChange: (nextOffset: number) => void;
}) {
  if (!data) return null;
  const counts = data.counts ?? {};
  const availability = data.availability ?? {};
  const rows: any[] = Array.isArray(data.rows) ? data.rows : [];
  const feedHref = `${siteBase()}/archive/feed.xml`;

  const filters: Array<{key: AccountabilityKind; label: string; count?: number}> = [
    {key: 'all', label: 'All changes'},
    {key: 'removed', label: 'Removed', count: (counts.removedOn ?? 0) + (counts.hidden ?? 0) + (counts.retiredRemoved ?? 0)},
    {key: 'retired', label: 'Retired addresses', count: (counts.retiredRedirected ?? 0) + (counts.retiredRemoved ?? 0)},
    {key: 'recovered', label: 'Recovered', count: counts.recoveredOnly ?? 0},
    {key: 'identity_notes', label: 'Recovery evidence', count: counts.withIdentityNote ?? 0},
    {key: 'multi_edition', label: 'Multiple editions', count: counts.multiEdition ?? 0},
  ];

  const missingNotices = [
    availability.retiredLinks === 'missing' ? 'This release does not include retired addresses.' : null,
    availability.removedOn === 'missing' ? 'Hearing-page removal dates are unavailable for this release.' : null,
    availability.recoveries === 'missing' ? 'Recovery records are unavailable for this release.' : null,
  ].filter(Boolean) as string[];

  return <section className="archive-accountability" aria-label="Archive changes" data-archive-accountability>
    <div className="archive-accountability-header">
      <div>
        <h2>Archive changes</h2>
        <p className="archive-source-meta">
          Find a removed document, follow its replacement, or compare archived editions.
        </p>
      </div>
      <a className="archive-measure-pill" href={feedHref}>Subscribe to changes</a>
    </div>

    {missingNotices.length > 0 && <div role="status" className="archive-notice">
      {missingNotices.map(msg => <p key={msg}>{msg}</p>)}
    </div>}

    <div className="archive-pill-list archive-accountability-filters" role="group" aria-label="Filter accountability records">
      {filters.map(item => <button
        key={item.key}
        type="button"
        className={kindFilter === item.key ? 'archive-measure-pill archive-pill-active' : 'archive-measure-pill'}
        aria-pressed={kindFilter === item.key}
        onClick={() => onKindFilter(item.key)}
      >
        {item.label}{typeof item.count === 'number' ? ` (${integer(item.count)})` : ''}
      </button>)}
    </div>

    <div className="archive-results-bar">
      <p className="archive-total" data-archive-total>
        {data.total === 1 ? '1 change' : `${integer(data.total)} changes`}
      </p>
    </div>

    {rows.length === 0 ? (
      <p className="explorer-muted">
        {kindFilter === 'removed' && availability.removedOn === 'ready' && counts.removedOn === 0 && counts.hidden === 0 && counts.retiredRemoved === 0
          ? 'No matching documents have a recorded removal.'
          : 'No matching changes in this release.'}
      </p>
    ) : (
      <>
        <ul className="archive-rows archive-accountability-rows">
          {groupChanges(rows).map(([key, changes]) => {
            const item = changes[0];
            const labels = [...new Set(changes.map(change=>CHURN_LABELS[change.churn_kind] ?? change.churn_kind))];
            if (item.churn_kind === 'retired_redirected' || item.churn_kind === 'retired_removed') {
              const versions = [...new Set<string>(item.address_versions ?? [])];
              return <li key={key}>
                <div className="archive-row-main">
                  <span className="archive-row-context">{labels.join(' · ')}</span>
                  <strong>{item.last_filename || 'Former document address'}</strong>
                  <div className="archive-pill-list">
                    <ExplorerLink tab="documents" field="key" value={item.successor_key || item.link_key} onOpen={onNavigateKey}>
                      {item.successor_key ? 'Open replacement document' : 'View removal notice'}
                    </ExplorerLink>
                  </div>
                  {versions.length > 0 && <details>
                    <summary>{versions.length} other {versions.length === 1 ? 'edition' : 'editions'} at this address</summary>
                    <ul>{versions.map((version,i)=><li key={version}>
                      <ExplorerLink tab="documents" field="key" value={version} onOpen={onNavigateKey}>Open edition {i+1}</ExplorerLink>
                    </li>)}</ul>
                  </details>}
                </div>
              </li>;
            }

            const doc = item.document ?? {};
            const recs: any[] = changes.flatMap(change=>change.recoveries ?? []);
            const presented = presentDocument(doc, undefined, undefined, recs, committeesCatalog);
            const sources = new Map(recs.map(record => [JSON.stringify([record.kind,record.recovered_url,record.imported_at]),record]));
            const notes = [...new Set(recs.map(r=>cleanIdentityNote(r.identity_note)).filter(Boolean))];
            const removed = changes.find(change=>change.removed_on);
            const review = changes.find(change=>change.review_note);
            const editions = Math.max(...changes.map(change=>Number(change.edition_count)||0));
            const size = formatBytes(doc.saved_bytes);
            const publisherError = isPublisherErrorTitle(doc.title);
            const context = [...new Set([...labels,...presented.contextParts,...(publisherError ? ['Publisher error page'] : [])])].filter(label=>label!==presented.title);
            return <li key={key}>
              <div className="archive-row-main">
                <span className="archive-row-context">{context.join(' · ')}</span>
                <button type="button" className="archive-document" onClick={() => onSelect(item.list_row)}>
                  <strong>{presented.title}</strong>
                  {doc.edition_title && <span className="archive-document-subtitle">Title from linked edition</span>}
                  {presented.generatedTitle && presented.subtitle && <span className="archive-document-subtitle">{presented.subtitle}</span>}
                </button>
                {Array.from(sources, ([sourceKey,record]) => <p className="archive-source-meta" key={sourceKey}>
                  {record.recovered_url
                    ? <PublicLink url={record.recovered_url}>{recoveryLabel(record.kind) || 'Recovery source'}</PublicLink>
                    : recoveryLabel(record.kind)}
                  {record.imported_at && ' · Added '+day(record.imported_at)}
                </p>)}
                {(notes.length > 0 || review) && <details open={kindFilter === 'identity_notes'}>
                  <summary>Why this record changed</summary>
                  {review && <p>{review.review_note}</p>}
                  {notes.map(note=><p key={note}>{note}</p>)}
                </details>}
              </div>
              {!publisherError && presented.format && <span className="archive-row-format">{presented.format}</span>}
              <div className="archive-row-dates">
                {removed && <span className="archive-row-removed">Removed {day(removed.removed_on)}</span>}
                {size && <span>{size}</span>}
                {editions > 0 && <span>{integer(editions)} linked {editions === 1 ? 'edition' : 'editions'}</span>}
                {doc.document_date ? <span>Document date: {day(doc.document_date)}</span> : doc.first_captured ? <span>Captured {day(doc.first_captured)}</span> : null}
              </div>
            </li>;
          })}
        </ul>
        <nav className="explorer-pagination" aria-label="Accountability pages">
          <button type="button" className="explorer-button" disabled={!offset} onClick={() => onOffsetChange(Math.max(0, offset - pageSize))}>Previous</button>
          <span>{data.total ? integer(offset + 1) : 0}–{integer(Math.min(offset + rows.length, data.total))} of {integer(data.total)}</span>
          <button type="button" className="explorer-button" disabled={data.next === null} onClick={() => onOffsetChange(data.next)}>Next</button>
        </nav>
      </>
    )}
  </section>;
}

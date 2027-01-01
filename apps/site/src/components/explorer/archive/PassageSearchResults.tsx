import {useState} from 'react';
import {guidedTopics} from '../reader/browse-pages.ts';
import {
  readSpicySection,
  type PassageHit,
  type PassageSearchResponse,
} from './spicy-search.ts';
import {SPICYENGINE_SEARCH_ORIGIN} from './search-config.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {PublicLink} from './ArchiveRows.tsx';
import {integer} from '../view/request-state.tsx';
import {CitationPreviewLayer, InlineCitationText} from './InlineCitationText.tsx';
import {extractUrlHost, trackAction, trackResultClick} from '../telemetry.ts';

export type SearchMode = 'metadata' | 'passages' | 'top_orgs';

export function normalizeSearchMode(raw: string | null | undefined): SearchMode {
  const clean = String(raw ?? '').trim().toLowerCase();
  if (clean === 'passages' || clean === 'fulltext' || clean === 'hybrid') return 'passages';
  if (clean === 'top_orgs' || clean === 'orgs_topic') return 'top_orgs';
  return 'metadata';
}



export function GuidedRecipesBar({
  mode,
  currentQuery,
  onSelectMode,
  onRunRecipe,
  onOpenAccountability,
}: {
  mode: SearchMode;
  currentQuery: string;
  onSelectMode: (mode: SearchMode) => void;
  onRunRecipe: (mode: SearchMode, topic: string) => void;
  onOpenAccountability: () => void;
}) {
  return <div className="archive-recipes" aria-label="Search mode and guided question recipes">
    <div className="archive-mode-switch" role="group" aria-label="Document search mode">
      <button
        type="button"
        className={mode === 'metadata' ? 'archive-measure-pill archive-pill-active' : 'archive-measure-pill'}
        aria-pressed={mode === 'metadata'}
        onClick={() => onSelectMode('metadata')}
      >
        Titles &amp; filenames
      </button>
      <button
        type="button"
        className={mode === 'passages' ? 'archive-measure-pill archive-pill-active' : 'archive-measure-pill'}
        aria-pressed={mode === 'passages'}
        onClick={() => onSelectMode('passages')}
      >
        Document text
      </button>
      <button
        type="button"
        className={mode === 'top_orgs' ? 'archive-measure-pill archive-pill-active' : 'archive-measure-pill'}
        aria-pressed={mode === 'top_orgs'}
        onClick={() => onSelectMode('top_orgs')}
      >
        Organizations by topic
      </button>
    </div>
    {mode === 'metadata' && !currentQuery && <details className="archive-recipe-examples">
      <summary>Example searches</summary>
      <div className="archive-recipe-pills">
        <button type="button" className="explorer-text-button" onClick={() => onRunRecipe('passages', 'artificial intelligence')}>
          Find passages about artificial intelligence
        </button>
        <button type="button" className="explorer-text-button" onClick={() => onRunRecipe('top_orgs', 'energy')}>
          Who testified about energy?
        </button>
        <button type="button" className="explorer-text-button" onClick={onOpenAccountability}>
          Find a removed or recovered document
        </button>
      </div>
    </details>}
    {mode !== 'metadata' && <div className="archive-recipe-examples">
      <span className="archive-source-meta">Try topic:</span>
      {guidedTopics.map(topic => <button
        key={topic}
        type="button"
        className="explorer-text-button"
        onClick={() => onRunRecipe(mode, topic)}
      >
        {topic}
      </button>)}
    </div>}
  </div>;
}

function PassageHitCard({
  hit,
  onOpenKey,
  grouped = false,
  rank,
  searchId,
  surface = 'archive',
  routeTemplate = '/archive/documents',
}: {
  grouped?: boolean;
  hit: PassageHit;
  onOpenKey: (linkKey: string) => void;
  rank?: number;
  searchId?: string;
  surface?: string;
  routeTemplate?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [sectionState, setSectionState] = useState<Awaited<ReturnType<typeof readSpicySection>> | null>(null);
  const [sectionUrl, setSectionUrl] = useState(hit.url);

  async function togglePassage() {
    if (expanded) {
      setExpanded(false);
      return;
    }
    trackResultClick({
      surface,
      route_template: routeTemplate,
      result_kind: 'passage',
      item_id: hit.linkKey || hit.id,
      rank,
      search_id: searchId,
    });
    setExpanded(true);
    if (sectionState !== null) return;
    setLoading(true);
    const res = await readSpicySection(sectionUrl);
    setLoading(false);
    setSectionState(res);
  }

  return <li>
    <div className="archive-row-main">
      <span className="archive-row-context">
        {[hit.crumb, hit.citationSource ? 'Source passage' : hit.kind === 'text' ? 'Indexed passage' : hit.kind]
          .filter(Boolean).join(' · ')}
      </span>
      {!grouped && (hit.linkKey ? (
        <ExplorerLink tab="documents" field="key" value={hit.linkKey} onOpen={key => {
          trackResultClick({
            surface,
            route_template: routeTemplate,
            result_kind: 'passage_document',
            item_id: key,
            rank,
            search_id: searchId,
          });
          onOpenKey(key);
        }} className="archive-document">
          <strong>{hit.title}</strong>
        </ExplorerLink>
      ) : <strong className="archive-passage-title">{hit.title}</strong>)}
      {hit.snippet && hit.snippet.trim()!==hit.title?.trim() && <p className="archive-passage-snippet">{hit.snippet}</p>}
      <div className="archive-pill-list">
        {hit.occurrences && hit.occurrences.length > 1 && <label>
          Citation occurrence{' '}
          <select value={sectionUrl} disabled={loading} onChange={event => {
            setSectionUrl(event.currentTarget.value);
            setSectionState(null);
            setExpanded(false);
          }}>
            {hit.occurrences.map(item => <option key={item.url} value={item.url}>
              {item.page === null ? `Character ${integer(item.start + 1)}` : `Page ${integer(item.page)} · character ${integer(item.start + 1)}`} · {item.quote}
            </option>)}
          </select>
        </label>}
        <button type="button" className="archive-measure-pill" aria-expanded={expanded} onClick={togglePassage}>
          {expanded ? 'Hide full passage' : 'Read passage'}
        </button>
        {hit.publisherUrl && !hit.citationSource && <span className="archive-measure-pill"><PublicLink url={hit.publisherUrl} surface={surface}>Publisher page</PublicLink></span>}
        {hit.sourceUrl && (hit.sourceUrl !== hit.publisherUrl || hit.citationSource) && <span className="archive-measure-pill"><PublicLink url={hit.sourceUrl} surface={surface}>Source file</PublicLink></span>}
      </div>
      {expanded && <div className="archive-passage-expanded">
        {loading ? <p className="archive-source-meta">Loading passage…</p>
          : sectionState?.content ? (
            sectionState.quoteMark || sectionState.citations?.length
              ? <InlineCitationText body={sectionState.content} refs={sectionState.citations}
                  mark={sectionState.quoteMark?.range ?? null} markText={sectionState.quoteMark?.text ?? null}
                  markSegments={sectionState.quoteMark?.segments} markOffsetUnit="codepoints" allowMarkQuoteFallback={false}/>
              : <p style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{sectionState.content}</p>
          )
            : <p className="archive-source-meta">{sectionState?.reason || 'Passage text is unavailable from the search service.'}</p>}
        {sectionState?.citationSource && <div className="archive-source-meta">
          <span data-citation-source-field>{sectionState.citationSource.table}.{sectionState.citationSource.field}</span>
          {sectionState.citationSource.cueStart && <span> · Caption cue {sectionState.citationSource.cueStart}</span>}
          {sectionState.citationSource.href && <> · <PublicLink url={sectionState.citationSource.href} surface={surface}>Open source record</PublicLink></>}
          {sectionState.citationSource.playbackHref && <> · <PublicLink url={sectionState.citationSource.playbackHref} actionName="play_video" surface={surface}>Play at citation</PublicLink></>}
        </div>}
      </div>}
    </div>
  </li>;
}

export function PassageResults({
  data,
  activeReleaseId,
  onOpenKey,
  onRetry,
  onSwitchToMetadata,
  searchId,
  surface = 'archive',
}: {
  data: PassageSearchResponse;
  activeReleaseId?: string;
  onOpenKey: (linkKey: string) => void;
  onRetry: () => void;
  onSwitchToMetadata: () => void;
  searchId?: string;
  surface?: string;
}) {
  const routeTemplate = surface === 'archive_search' ? '/archive/search' : '/archive/documents';
  if (!data.query) {
    return <p className="explorer-muted">
      Enter a word or quoted phrase to find it in document text.
    </p>;
  }

  const citation = /^cited_reference:\s*([a-z][a-z_0-9]*:.+)$/i.exec(data.query)?.[1];

  if (data.state === 'unavailable') {
    const hosted = new URL('/',SPICYENGINE_SEARCH_ORIGIN);
    hosted.searchParams.set('search',JSON.stringify({
      source_id:'archive-documents',
      ...(citation ? {query:'',filters:{cited_reference:[citation]}} : {query:data.query}),
    }));
    return <div role="status" className="archive-notice" data-archive-passage-unavailable>
      <h2>Full-text results couldn’t load in Explorer</h2>
      <p>Continue your search for “{data.query}” on SpicyEngine, or search document titles and filenames here.</p>
      <div className="archive-pill-list">
        <a className="archive-measure-pill" href={hosted.href} target="_blank" rel="noreferrer" onClick={() => trackAction({
          surface,
          route_template: routeTemplate,
          action_name: 'cross_site',
          item_id: extractUrlHost(hosted.href) || 'spicyengine',
        })}>Open full-text results on SpicyEngine</a>
        <button type="button" className="archive-measure-pill" onClick={onSwitchToMetadata}>Search titles and filenames</button>
        <button type="button" className="explorer-text-button" onClick={onRetry}>Retry text search</button>
      </div>
    </div>;
  }

  const groups = new Map<string, Array<{hit: PassageHit; rank: number}>>();
  data.results.forEach((hit,index)=>{
    // Separate passages stay available even when several point to one document.
    const key = hit.linkKey || 'unlinked/'+index;
    const item = {hit, rank: index + 1};
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key,[item]);
  });

  return <section aria-label="Full-text passage results" data-archive-passage-results>
    {data.mode && !citation && <p role="status" className="explorer-muted" data-passage-mode={data.mode}>
      {data.mode === 'hybrid' ? 'Searched for keywords and related ideas.' :
        data.fallback === 'timeout' ? 'Searched by keyword because the combined search took too long.' :
        data.fallback === '503' ? 'Searched by keyword because the combined search was unavailable.' :
        'Searched by keyword.'}
    </p>}
    {data.releaseMismatch && data.releaseId && activeReleaseId && <p role="status" className="archive-notice">
      These passages come from a different archive release. The current document may have changed.
    </p>}
    <div className="archive-results-bar">
      <p className="archive-total" data-archive-total>
        {data.results.length === 0
          ? '0 matching passages'
          : `${integer(data.results.length)}${data.hasMore ? '+' : ''} matching ${data.results.length === 1 && !data.hasMore ? 'passage' : 'passages'}`}
      </p>
    </div>
    {data.results.length === 0 ? (
      <div className="archive-zero-boundary" role="status">
        <p className="explorer-muted">
          No indexed passages matched &ldquo;{data.query}&rdquo;. Searching titles and filenames also covers documents without searchable text.
        </p>
        <button type="button" className="archive-measure-pill" onClick={onSwitchToMetadata}>
          Search titles and filenames
        </button>
      </div>
    ) : (
      <ul className="archive-rows archive-passage-rows">
        {[...groups].map(([key,items]) => items.length === 1
          ? <PassageHitCard key={key+items[0].hit.url} hit={items[0].hit} rank={items[0].rank} searchId={searchId} surface={surface} routeTemplate={routeTemplate} onOpenKey={onOpenKey}/>
          : <li key={key}><div className="archive-row-main">
              <ExplorerLink tab="documents" field="key" value={key} onOpen={linkKey => {
                trackResultClick({
                  surface,
                  route_template: routeTemplate,
                  result_kind: 'passage_document',
                  item_id: linkKey,
                  rank: items[0].rank,
                  search_id: searchId,
                });
                onOpenKey(linkKey);
              }} className="archive-document"><strong>{items[0].hit.title}</strong></ExplorerLink>
              <details><summary>View {items.length} matching passages</summary>
                <ul>{items.map(({hit,rank},i)=><PassageHitCard key={hit.url+':'+i} hit={hit} rank={rank} searchId={searchId} surface={surface} routeTemplate={routeTemplate} grouped onOpenKey={onOpenKey}/>)}</ul>
              </details>
            </div></li>)}
      </ul>
    )}
    <CitationPreviewLayer/>
  </section>;
}

export function TopOrganizationsResults({
  data,
  onInspectOrganization,
  onSwitchToMetadata,
  searchId,
}: {
  data: any;
  onInspectOrganization: (orgId: string) => void;
  onSwitchToMetadata: () => void;
  searchId?: string;
}) {
  if (!data) return null;
  if (!data.topic) {
    return <p className="explorer-muted">
      Enter a topic above (or choose an example topic) to rank organizations linked to matching hearings and witness documents.
    </p>;
  }
  if (data.state === 'unavailable') {
    return <div role="status" className="archive-notice"><p>{data.reason || 'Organizations are unavailable for this release.'}</p>
      <button type="button" className="explorer-text-button" onClick={onSwitchToMetadata}>Search titles and filenames</button>
    </div>;
  }
  const rows: any[] = Array.isArray(data.rows) ? data.rows : [];
  return <section aria-label="Top testifying organizations results" data-archive-top-orgs>
    <div className="archive-results-bar">
      <p className="archive-total" data-archive-total>
        {rows.length === 0
          ? '0 linked organizations found'
          : `Top ${integer(rows.length)} of ${integer(data.totalOrgs)} testifying organizations on "${data.topic}"`}
      </p>
      <span className="archive-source-meta">
        Matched {integer(data.matchedHearings)} {data.matchedHearings === 1 ? 'hearing' : 'hearings'} and {integer(data.matchedDocuments)} {data.matchedDocuments === 1 ? 'document' : 'documents'}
      </span>
    </div>
    <p className="archive-source-meta">
      Ranked by matching witness listings. Multiple sources may list the same person.
    </p>
    {rows.length === 0 ? (
      <div className="archive-zero-boundary" role="status">
        <p className="explorer-muted">
          No linked testifying organizations matched &ldquo;{data.topic}&rdquo; in this release.
        </p>
        <button type="button" className="archive-measure-pill" onClick={onSwitchToMetadata}>
          Search titles and filenames
        </button>
      </div>
    ) : (
      <ul className="archive-rows">
        {rows.map((org: any, index: number) => <li key={org.org_id}>
          <div className="archive-row-main">
            <ExplorerLink tab="organizations" field="org" value={org.org_id} className="archive-document" onOpen={orgId => {
              trackResultClick({
                surface: 'archive',
                route_template: '/archive/documents',
                result_kind: 'organization',
                item_id: orgId,
                rank: index + 1,
                search_id: searchId,
              });
              onInspectOrganization(orgId);
            }}>
              <strong>{org.display_name || 'Organization profile'}</strong>
            </ExplorerLink>
            {org.hearing_examples?.length > 0
              ? <span>Related hearing · <ExplorerLink tab="hearings" field="hearing" value={org.hearing_examples[0].id}>{org.hearing_examples[0].title}</ExplorerLink></span>
              : org.sample_hearings?.length > 0 && <span>Find hearing · <a href={'?'+new URLSearchParams({tab:'hearings',q:org.sample_hearings[0]})}>{org.sample_hearings[0]}</a></span>}
          </div>
          <div className="archive-row-dates">
            <span>{integer(org.matching_appearances)} matching witness {org.matching_appearances === 1 ? 'listing' : 'listings'}</span>
            <span>{integer(org.matching_hearings)} {org.matching_hearings === 1 ? 'hearing' : 'hearings'}</span>
          </div>
        </li>)}
      </ul>
    )}
  </section>;
}

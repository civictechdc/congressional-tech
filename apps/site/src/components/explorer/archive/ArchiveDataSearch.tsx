import {useEffect, useState, type SubmitEvent} from 'react';
import {withBase} from '../../../lib/paths';
import {PassageResults} from './PassageSearchResults';
import {searchSpicyPassages, type PassageSearchResponse} from './spicy-search';
import {
  classifyErrorStatus,
  classifyReferrer,
  extractHttpStatus,
  newSearchId,
  nowMs,
  scrubArchiveQuery,
  trackAction,
  trackClientError,
  trackResultClick,
  trackSearch,
  trackViewOpen,
} from '../telemetry.ts';

type Dataset = {
  id: string;
  table: string;
  title: string;
  summary: string;
  rows: number;
  record_search: boolean;
  relationships: string[];
  recipes: string[];
  files: string[];
};

type RecordHit = {
  id: string;
  table: string;
  title: string;
  summary: string;
  key: Record<string, string | number>;
};

type DataResults = {release_id: string; datasets: Dataset[]; records: RecordHit[]};
type Mode = 'keyword' | 'semantic' | 'hybrid';

function browseLink(hit: RecordHit) {
  const key = hit.key;
  const target: Record<string, Record<string, string | number>> = {
    meetings: {tab: 'hearings', hearing: key.event_id},
    committees: {tab: 'committees', committee: key.system_code},
    witnesses: {tab: 'witnesses', witness: key.witness_key},
    people: {tab: 'witnesses', person: key.person_key},
    organizations: {tab: 'organizations', org: key.org_id},
    members: {tab: 'members', member: key.bioguide_id},
    bills: {tab: 'subjects', subject: key.bill_id, subject_kind: 'bill'},
    nominations: {tab: 'subjects', subject: key.nomination_id, subject_kind: 'nomination'},
  };
  const params = target[hit.table];
  if (!params) return null;
  return withBase('/archive/?' + new URLSearchParams(Object.entries(params).map(([name, value]) => [name, String(value)])));
}

export default function ArchiveDataSearch({origin, pointerUrl}: {origin: string; pointerUrl: string}) {
  const [draft, setDraft] = useState('');
  const [mode, setMode] = useState<Mode>('hybrid');
  const [request, setRequest] = useState<{query: string; mode: Mode; table?: string}>();
  const [activeSearchId, setActiveSearchId] = useState<string>();
  const [release, setRelease] = useState<string>();
  const [data, setData] = useState<DataResults>();
  const [passages, setPassages] = useState<PassageSearchResponse>();
  const [error, setError] = useState('');

  useEffect(() => {
    trackViewOpen({
      surface: 'archive_search',
      route_template: '/archive/search',
      referrer_kind: classifyReferrer(),
    });
  }, []);

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const {signal} = controller;
    const searchId = newSearchId();
    const started = nowMs();
    setActiveSearchId(searchId);
    setData(undefined);
    setPassages(undefined);
    setError('');
    const active = async () => {
      const response = await fetch(pointerUrl, {signal});
      if (!response.ok) {
        const err = new Error('The current archive release is unavailable.') as Error & {status?: number};
        err.status = response.status;
        throw err;
      }
      const pointer = await response.json();
      if (typeof pointer.release_id !== 'string' || !/^[a-f0-9]{64}$/.test(pointer.release_id)) {
        throw new Error('The current archive release could not be identified.');
      }
      setRelease(pointer.release_id);
      return pointer.release_id as string;
    };
    const selected = active();
    const dataPromise = selected.then(async releaseId => {
      const response = await fetch(new URL('/v1/search-data', origin), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...request, release_id: releaseId, limit: 10}),
        signal,
      });
      if (response.status === 409) {
        const err = new Error('The data index is serving a different archive release.') as Error & {status?: number};
        err.status = 409;
        throw err;
      }
      if (!response.ok) {
        const err = new Error('Archive data search is unavailable.') as Error & {status?: number};
        err.status = response.status;
        throw err;
      }
      const results: DataResults = await response.json();
      if (results.release_id !== releaseId) throw new Error('The data index is serving a different archive release.');
      if (!signal.aborted) setData(results);
      return results;
    }).catch(reason => {
      if (!signal.aborted) {
        setError(reason instanceof Error ? reason.message : 'Archive data search is unavailable.');
        trackClientError({
          surface: 'archive_search',
          route_template: '/archive/search',
          action_name: 'search_data',
          status: classifyErrorStatus(reason),
          http_status: extractHttpStatus(reason),
        });
      }
      return null;
    });
    const passagePromise = selected.then(releaseId =>
      searchSpicyPassages(request.query, {expectedReleaseId: releaseId, limit: 5, signal})
    ).then(results => {
      if (!signal.aborted) setPassages(results);
      return results;
    }).catch(() => {
      // The shared release request reports its failure alongside the data results.
      return null;
    });
    void Promise.all([dataPromise, passagePromise]).then(([dataResult, passageResult]) => {
      if (signal.aborted) return;
      const filters = request.table ? `mode=${request.mode}&scope=${request.table}` : `mode=${request.mode}`;
      const elapsed = nowMs() - started;
      const dataOk = dataResult !== null;
      const passagesOk = passageResult !== null && passageResult.state === 'ready';
      if (!dataOk && !passagesOk) {
        trackSearch({
          surface: 'archive_search',
          route_template: '/archive/search',
          engine_path: 'spicyengine',
          query_norm: scrubArchiveQuery(request.query),
          filters,
          status: 'error',
          latency_ms: elapsed,
          search_id: searchId,
        });
        return;
      }
      const total =
        (dataResult?.datasets.length ?? 0) +
        (dataResult?.records.length ?? 0) +
        (passagesOk ? passageResult.results.length : 0);
      trackSearch({
        surface: 'archive_search',
        route_template: '/archive/search',
        engine_path: 'spicyengine',
        query_norm: scrubArchiveQuery(request.query),
        filters,
        result_count: total,
        status: total === 0 ? 'zero' : 'ok',
        latency_ms: elapsed,
        search_id: searchId,
      });
    });
    return () => controller.abort();
  }, [origin, pointerUrl, request]);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = draft.trim();
    if (query) setRequest({query, mode});
  }

  return <>
    <form className="archive-search" onSubmit={submit}>
      <label>
        <span>Search datasets, records, and document passages</span>
        <input type="search" value={draft} onChange={event => setDraft(event.target.value)}
          maxLength={1000} required placeholder="For example, rural hospital closures" />
      </label>
      <label>
        <span>Data search</span>
        <select value={mode} onChange={event => setMode(event.target.value as Mode)}>
          <option value="semantic">By meaning</option>
          <option value="keyword">By keyword</option>
          <option value="hybrid">Meaning and keywords</option>
        </select>
      </label>
      <button type="submit" className="explorer-button archive-search-button">Search</button>
    </form>
    {request && !data && !error && <p role="status">Searching archive data…</p>}
    {error && <p role="status" className="archive-notice">{error}</p>}
    {data && <>
      <section className="archive-detail" aria-label="Matching datasets">
        <h2>Datasets</h2>
        {data.datasets.length === 0 && <p>No matching datasets.</p>}
        <ul className="archive-rows">
          {data.datasets.map((dataset, index) => <li key={dataset.id}>
            <strong>{dataset.title}</strong> · <code>{dataset.table}</code> · {dataset.rows.toLocaleString()} rows
            <p>{dataset.summary}</p>
            {dataset.record_search && <button type="button" className="archive-measure-pill"
              onClick={() => {
                trackResultClick({
                  surface: 'archive_search',
                  route_template: '/archive/search',
                  result_kind: 'dataset',
                  item_id: dataset.table,
                  rank: index + 1,
                  search_id: activeSearchId,
                });
                if (request) setRequest({...request, table: dataset.table});
              }}>Search this table</button>}
            <details>
              <summary>Parquet files and joins</summary>
              <ul>
                {dataset.files.map(file => <li key={file}>
                  <a href={new URL(`releases/${data.release_id}/${file}`, pointerUrl).href} onClick={() => trackAction({
                    surface: 'archive_search',
                    route_template: '/archive/search',
                    action_name: 'download_parquet',
                    item_id: dataset.table,
                  })}>{file}</a>
                </li>)}
                {dataset.relationships.map(relationship => <li key={relationship}><code>{relationship}</code></li>)}
                {dataset.recipes.map(recipe => <li key={'recipe:' + recipe}>Query <code>{recipe}</code></li>)}
              </ul>
            </details>
          </li>)}
        </ul>
      </section>
      <section className="archive-detail" aria-label="Matching records">
        <h2>Records{request?.table ? ` in ${request.table}` : ''}</h2>
        {request?.table && <button type="button" className="archive-measure-pill"
          onClick={() => setRequest({...request, table: undefined})}>Search all tables</button>}
        {data.records.length === 0 && <p>No matching records.</p>}
        <ul className="archive-rows">
          {data.records.map((hit, index) => {
            const browse = browseLink(hit);
            return <li key={hit.id}>
              <strong>{browse ? <a href={browse} onClick={() => trackResultClick({
                surface: 'archive_search',
                route_template: '/archive/search',
                result_kind: hit.table,
                item_id: hit.id,
                rank: index + 1,
                search_id: activeSearchId,
              })}>{hit.title}</a> : hit.title}</strong>
              <p>{hit.summary}</p>
              <code>{hit.id}</code>
            </li>;
          })}
        </ul>
      </section>
    </>}
    {passages && <section className="archive-detail">
      <h2>Document passages</h2>
      <PassageResults data={passages} activeReleaseId={release}
        searchId={activeSearchId}
        surface="archive_search"
        onOpenKey={key => location.assign(withBase('/archive/?key=' + encodeURIComponent(key)))}
        onRetry={() => request && setRequest({...request})}
        onSwitchToMetadata={() => location.assign(withBase('/archive/?q=' + encodeURIComponent(draft)))} />
    </section>}
  </>;
}

import {awaitShared} from '../reader/cache.ts';
import {SPICYENGINE_SEARCH_ORIGIN} from './search-config.ts';
import {
  normalizeInlineCitations,
  sourceSegments, resolveSourceSegments,
  type TextRange,
  sliceCitationsForWindow,
  type InlineCitationRef,
} from './inline-citations.ts';

function documentFetch(origin: string): typeof fetch {
  if (!import.meta.env?.PUBLIC_ARCHIVE_DOCS_PROXY) return fetch;
  const base = import.meta.env.BASE_URL.replace(/\/+$/, '');
  return (input, init) => {
    if (typeof input === 'string' && input.startsWith(origin + '/v1/')) {
      return fetch(base + '/_document-search' + input.slice(origin.length), init);
    }
    return fetch(input, init);
  };
}

export interface CitationSource {
  table: string;
  record: string;
  field: string;
  href: string | null;
  cueStart: string | null;
  playbackHref: string | null;
}

export interface PassageOccurrence {
  url: string;
  quote: string;
  start: number;
  page: number | null;
}

export interface PassageHit {
  id: string;
  linkKey: string | null;
  title: string;
  url: string;
  path: string | null;
  crumb: string | null;
  kind: string | null;
  snippet: string;
  passage: {start_char?: number; end_char?: number} | null;
  publisherUrl: string | null;
  sourceUrl: string | null;
  citationSource?: CitationSource;
  occurrences?: PassageOccurrence[];
}

export interface PassageSearchResponse {
  state: 'ready' | 'unavailable';
  origin: string;
  query: string;
  mode: 'hybrid' | 'fulltext';
  fallback?: 'timeout' | '503';
  releaseId: string | null;
  releaseMismatch: boolean;
  total: number;
  hasMore: boolean;
  tookMs: number | null;
  results: PassageHit[];
  reason?: string;
}

export function extractLinkKeyFromHitId(id: any): string | null {
  const clean = String(id ?? '').trim();
  const match = /^archive-documents:([a-f0-9]{16})$/i.exec(clean);
  if (match) return match[1].toLowerCase();
  if (/^[a-f0-9]{16}$/i.test(clean)) return clean.toLowerCase();
  return null;
}

export function resolveOriginUrl(origin: string, pathOrUrl: any): string | null {
  const raw = String(pathOrUrl ?? '').trim();
  if (!raw) return null;
  try {
    const base = origin.endsWith('/') ? origin : `${origin}/`;
    const parsed = raw.startsWith('/') ? new URL(raw, base) : new URL(raw);
    if (!/^https?:$/i.test(parsed.protocol)) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

function readCitationSource(value: any, origin: string): CitationSource | undefined {
  const table = value?.source_table;
  const field = value?.source_field_path;
  const record = value?.source_record_id;
  if (typeof table !== 'string' || !/^[a-z][a-z0-9_]{0,63}$/.test(table)
      || typeof field !== 'string' || !/^[a-z][a-z0-9_]*(?:\[\d+\])?(?:\.[a-z][a-z0-9_]*(?:\[\d+\])?)*$/.test(field)
      || typeof record !== 'string' || !record.trim() || record.length > 200) return;
  const href = resolveOriginUrl(origin, value.source_record_href);
  const firstCue = value?.cue_spans?.[0]?.cue_start;
  const cueStart = field === 'tracks.cues.text' && typeof firstCue === 'string'
    && /^(?:\d{2,}:)?[0-5]\d:[0-5]\d\.\d{3}$/.test(firstCue) ? firstCue : null;
  const proposed = cueStart ? resolveOriginUrl(origin, value.playback_url) : null;
  let playbackHref: string | null = null;
  if (proposed && typeof value.video_key === 'string' && value.video_key.startsWith('youtube:')
      && Number.isFinite(value.playback_start_seconds) && value.playback_start_seconds >= 0) {
    const url = new URL(proposed);
    if (url.origin === 'https://www.youtube.com' && url.pathname === '/watch'
        && url.searchParams.get('v') === value.video_key.slice('youtube:'.length)
        && url.searchParams.get('t') === `${Math.floor(value.playback_start_seconds)}s`) playbackHref = proposed;
  }
  return {table, field, record, href, cueStart, playbackHref};
}

const hybridDeadlineMs = 4_000;

export function passageReleaseMismatch(expected?: string | null, actual?: string | null) {
  return Boolean(expected && actual && actual !== expected);
}

export async function searchSpicyPassages(
  query: string,
  options: {
    origin?: string;
    mode?: 'hybrid' | 'fulltext';
    limit?: number;
    expectedReleaseId?: string | null;
    citedReference?: string;
    fetcher?: typeof fetch;
    signal?: AbortSignal;
  } = {},
): Promise<PassageSearchResponse> {
  const trimmed = String(query ?? '').trim();
  const origin = (options.origin || SPICYENGINE_SEARCH_ORIGIN).replace(/\/+$/, '');
  const limit = Math.min(10, Math.max(1, Number(options.limit) || 10));
  const fetcher = options.fetcher ?? documentFetch(origin);
  const typedReference = /^cited_reference:\s*([a-z][a-z_0-9]*:.+)$/i.exec(trimmed)?.[1];
  const citedReference = options.citedReference ?? typedReference;
  let mode: PassageSearchResponse['mode'] = citedReference ? 'fulltext' : options.mode ?? 'hybrid';
  let fallback: PassageSearchResponse['fallback'];

  if (!trimmed && !citedReference) {
    return {
      state: 'ready',
      origin,
      query: '',
      mode,
      releaseId: options.expectedReleaseId ?? null,
      releaseMismatch: false,
      total: 0,
      hasMore: false,
      tookMs: null,
      results: [],
    };
  }

  const request = async (signal?: AbortSignal) => {
    const response = await fetcher(`${origin}/v1/search`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(citedReference
        ? {query: typedReference ? '' : trimmed, hybrid: false, limit, filters: {cited_reference: [citedReference]}}
        : {q: trimmed, mode, limit}),
      signal,
    });
    if (!response.ok) return {status: response.status, reason: `Search service returned HTTP ${response.status}`};
    try {
      return {payload: await response.json()};
    } catch {
      signal?.throwIfAborted();
      return {reason: 'Search service returned an unreadable response'};
    }
  };

  const unavailable = (reason: string): PassageSearchResponse => ({
    state: 'unavailable', origin, query: trimmed, mode, fallback, reason,
    releaseId: null, releaseMismatch: false, total: 0, hasMore: false, tookMs: null, results: [],
  });
  let payload: any;
  try {
    options.signal?.throwIfAborted();
    let result;
    if (mode === 'hybrid') {
      // Bound the entire attempt, including a stalled body after HTTP headers.
      const deadline = new AbortController();
      const signal = options.signal ? AbortSignal.any([options.signal, deadline.signal]) : deadline.signal;
      const timer = setTimeout(() => deadline.abort(), hybridDeadlineMs);
      try {
        result = await awaitShared(request(signal), signal);
        if (result.status === 503) fallback = '503';
      } catch (error) {
        if (!deadline.signal.aborted) throw error;
        fallback = 'timeout';
      } finally {
        clearTimeout(timer);
      }
    }
    if (fallback) mode = 'fulltext';
    options.signal?.throwIfAborted();
    if (mode === 'fulltext') result = await request(options.signal);
    if (result?.reason) return unavailable(result.reason);
    payload = result?.payload;
  } catch (error) {
    options.signal?.throwIfAborted();
    return unavailable(error instanceof Error && error.message ? error.message : 'Network or cross-origin (CORS) request blocked');
  }

  const releaseId = typeof payload?.release_id === 'string' ? payload.release_id : null;
  const releaseMismatch = passageReleaseMismatch(options.expectedReleaseId, releaseId);
  const searchRoot = resolveOriginUrl(origin, '/');
  const rawResults: any[] = Array.isArray(payload?.results) ? payload.results : [];
  const results: PassageHit[] = rawResults.map((hit: any) => {
    const rawOccurrences = Array.isArray(hit?.citation_occurrences) ? hit.citation_occurrences : [];
    const unique = new Map<string, PassageOccurrence>();
    let citationSource: CitationSource | undefined;
    for (const item of rawOccurrences) {
      const url = resolveOriginUrl(origin, item?.url);
      if (!url || !searchRoot || !url.startsWith(searchRoot) || unique.has(url)
          || typeof item.matched_text !== 'string' || !item.matched_text
          || !Number.isSafeInteger(item.span_start) || item.span_start < 0) continue;
      if (item.source_segments !== undefined) {
        const segments = sourceSegments(item.source_segments, item.span_start, item.span_end);
        if (!segments || new URL(url).searchParams.get('markSegments') !== segments.map(({start, end}) => `${start}-${end}`).join(',')) continue;
      }
      if (unique.size === 0) citationSource = readCitationSource(item, origin);
      unique.set(url, {url, quote: item.matched_text, start: item.span_start,
        page: Number.isSafeInteger(item.page) && item.page > 0 ? item.page : null});
    }
    const occurrences = Array.from(unique.values());
    const citationUrl = occurrences[0]?.url;
    const snippet = typeof hit?.snippet === 'string' ? hit.snippet : hit?.snippet?.text;
    return {
      id: String(hit?.id ?? ''),
      linkKey: extractLinkKeyFromHitId(hit?.id),
      title: String(hit?.title ?? '').trim() || 'Archived congressional document',
      url: citationUrl ?? resolveOriginUrl(origin, hit?.passage_url ?? hit?.url) ?? `${origin}/`,
      path: typeof hit?.path === 'string' ? hit.path : null,
      crumb: typeof hit?.crumb === 'string' ? hit.crumb : null,
      kind: typeof hit?.kind === 'string' ? hit.kind : null,
      snippet: typeof snippet === 'string' ? snippet : '',
      passage: hit?.passage && typeof hit.passage === 'object' ? hit.passage : null,
      publisherUrl: resolveOriginUrl(origin, hit?.publisher_url ?? hit?.listed_on),
      sourceUrl: resolveOriginUrl(origin, hit?.source_url),
      ...(citationSource ? {citationSource} : {}),
      ...(occurrences.length ? {occurrences} : {}),
    };
  });

  return {
    state: 'ready',
    origin,
    query: trimmed || citedReference || '',
    mode: payload?.mode === 'fulltext' || payload?.mode === 'hybrid' ? payload.mode : mode,
    fallback,
    releaseId,
    releaseMismatch,
    total: Number.isFinite(Number(payload?.total)) ? Number(payload.total) : results.length,
    hasMore: Boolean(payload?.hasMore),
    tookMs: Number.isFinite(Number(payload?.tookMs)) ? Number(payload.tookMs) : null,
    results,
  };
}

export async function readSpicySection(
  sectionUrl: string,
  options: {
    origin?: string;
    fetcher?: typeof fetch;
    signal?: AbortSignal;
  } = {},
): Promise<{
  state: 'ready' | 'unavailable';
  content?: string;
  title?: string;
  crumb?: string | null;
  citations?: InlineCitationRef[];
  quoteMark?: {range: string; text: string; segments?: TextRange[]};
  citationSource?: CitationSource;
  reason?: string;
}> {
  const origin = (options.origin || SPICYENGINE_SEARCH_ORIGIN).replace(/\/+$/, '');
  const fetcher = options.fetcher ?? documentFetch(origin);
  let path = sectionUrl;
  if (sectionUrl.startsWith(origin + '/')) {
    path = '/' + sectionUrl.slice(origin.length + 1);
  }
  try {
    const response = await fetcher(`${origin}/v1/section?url=${encodeURIComponent(path)}`, {
      signal: options.signal,
    });
    if (!response.ok) {
      return {state: 'unavailable', reason: `Passage reader returned HTTP ${response.status}`};
    }
    const payload: any = await response.json();
    const content = typeof payload?.content === 'string' ? payload.content : '';
    const hasValidStartChar = Number.isSafeInteger(payload?.start_char) && payload.start_char >= 0;
    const startChar = hasValidStartChar ? payload.start_char : 0;
    const isPhysicalPageRead = /^\/?page(?:\?|$)/i.test(path);
    const coordinateScope: 'document' | 'page' = isPhysicalPageRead ? 'page' : 'document';
    let urlParams: URLSearchParams | null = null;
    try {
      urlParams = new URL(path.startsWith('/') ? path : `/${path}`, 'https://example.invalid').searchParams;
    } catch {
      urlParams = null;
    }
    const urlField = urlParams?.get('field')?.trim() || undefined;
    const urlSha = urlParams?.get('sha256')?.trim() || null;
    const rawUrlPage = urlParams?.get('page')?.trim() || '';
    const parsedUrlPage = /^\d+$/.test(rawUrlPage) ? Number(rawUrlPage) : null;
    const validUrlPage = parsedUrlPage !== null && Number.isSafeInteger(parsedUrlPage) && parsedUrlPage > 0
      ? parsedUrlPage
      : null;
    const payloadField = typeof payload?.source_field === 'string' && payload.source_field.trim()
      ? payload.source_field.trim()
      : undefined;
    const payloadSha = typeof payload?.text_sha256 === 'string' && payload.text_sha256.trim()
      ? payload.text_sha256.trim()
      : null;
    const payloadPage = Number.isSafeInteger(payload?.page) && payload.page > 0 ? payload.page : null;
    // F7: When both the response and the requested URL pin source_field, text_sha256, or page,
    // require agreement before emitting rich citations (degrading cleanly to plain text on conflict).
    const identityConflict = Boolean(
      (payloadField && urlField && payloadField !== urlField)
      || (payloadSha && urlSha && payloadSha.toLowerCase() !== urlSha.toLowerCase())
      || (isPhysicalPageRead && payloadPage !== null && validUrlPage !== null && payloadPage !== validUrlPage),
    );
    const expectedPage = payloadPage ?? validUrlPage;
    // Additive optional consumer boundary: current SpicyEngine /v1/section returns
    // bounded `content` + `start_char`; `citations`/`citation_occurrences` activates
    // ONLY when the response/URL establishes a consistent window origin (`start_char`),
    // source field, and text SHA-256 digest, resolving producer-relative URLs against `origin`.
    const rawCitations = Array.isArray(payload?.citations)
      ? payload.citations
      : (Array.isArray(payload?.citation_occurrences) ? payload.citation_occurrences : undefined);
    let citations: InlineCitationRef[] | undefined;
    if (rawCitations && !identityConflict) {
      const expectedField = payloadField ?? urlField;
      const expectedSha256 = payloadSha ?? urlSha;
      if (hasValidStartChar && expectedField && expectedSha256) {
        const normalized = normalizeInlineCitations(rawCitations, {
          expectedField,
          expectedSha256,
          expectedPage: isPhysicalPageRead ? expectedPage : null,
          requireFieldMatch: true,
          requireDigestMatch: true,
          requireCitationText: true,
          baseOrigin: origin,
          coordinateScope,
        });
        citations = sliceCitationsForWindow(normalized, startChar, content, {
          offsetUnit: 'codepoints',
          requireCitationText: true,
        });
      }
    }
    const mark = payload?.quote_mark;
    const requestedQuote = urlParams?.get('match') ?? '';
    const requestedEdition = urlParams?.get('edition') ?? undefined;
    const start = mark?.span_start;
    const end = mark?.span_end;
    const requestedSegments = urlParams?.get('markSegments') ?? null;
    const segments = sourceSegments(mark?.source_segments, startChar + start, startChar + end);
    const pieces = segments && !isPhysicalPageRead
      && requestedSegments === segments.map(({start, end}) => `${start}-${end}`).join(',')
      ? resolveSourceSegments(content, segments, startChar, requestedQuote) : null;
    const quoteMatches = mark?.source_segments !== undefined || requestedSegments !== null
      ? Boolean(pieces)
      : Array.from(content).slice(start, end).join('') === requestedQuote && end - start === Array.from(requestedQuote).length;
    const validMark = mark && !identityConflict && hasValidStartChar && urlField
      && (isPhysicalPageRead || /^\/?passage\?/i.test(path))
      && mark.source_field === urlField
      && mark.text_sha256 === (urlSha ?? undefined) && mark.edition_id === requestedEdition
      && (!isPhysicalPageRead || (validUrlPage !== null && mark.page === validUrlPage))
      && Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && end > start
      && requestedQuote && mark.matched_text === requestedQuote
      && quoteMatches;
    const citationSource = validMark ? readCitationSource(mark, origin) : undefined;
    return {
      state: 'ready',
      content,
      title: typeof payload?.title === 'string' ? payload.title : undefined,
      crumb: typeof payload?.crumb === 'string' ? payload.crumb : null,
      citations,
      ...(validMark ? {quoteMark: {range: `${start}-${end}`, text: requestedQuote, ...(pieces ? {segments: pieces} : {})}} : {}),
      ...(citationSource ? {citationSource} : {}),
    };
  } catch (error) {
    if (options.signal?.aborted) throw error;
    return {
      state: 'unavailable',
      reason: error instanceof Error && error.message ? error.message : 'Unable to reach passage reader',
    };
  }
}

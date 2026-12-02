/**
 * Single-pass overlap-safe inline citation splicer, ?mark=start-end passage
 * highlighter, and hover-preview geometry/sanitization helpers for Congress Explorer.
 */
import {validUrl} from '../browse/provenance.ts';

export type OffsetUnit = 'auto' | 'codepoints' | 'utf16';

export interface InlineCitationRef {
  start_offset: number;
  end_offset: number;
  citation_text?: string | null;
  target_path?: string | null;
  href?: string | null;
  label?: string | null;
  snippet?: string | null;
  effective_date?: string | null;
  resolved?: boolean;
  direction?: 'outgoing' | 'incoming';
  kind?: string | null;
  source_field?: string | null;
  text_sha256?: string | null;
}

export interface RawCitationOccurrence {
  start_offset?: number;
  end_offset?: number;
  span_start?: number;
  span_end?: number;
  text_span_start?: number;
  text_span_end?: number;
  citation_text?: string | null;
  matched_text?: string | null;
  target_path?: string | null;
  cited_reference?: string | null;
  href?: string | null;
  url?: string | null;
  label?: string | null;
  snippet?: string | null;
  effective_date?: string | null;
  resolved?: boolean;
  direction?: 'outgoing' | 'incoming';
  kind?: string | null;
  role?: string | null;
  source_field?: string | null;
  text_sha256?: string | null;
}

export interface TextRange {
  start: number;
  end: number;
}

export interface BaseSplicedSegment {
  offset: number;
  end: number;
  text: string;
  kind: 'plain' | 'citation';
  ref?: InlineCitationRef;
}

export interface SplicedSegment extends BaseSplicedSegment {
  marked: boolean;
}

export interface CitationPreviewData {
  citeKey: string;
  href: string | null;
  heading: string | null;
  snippet: string | null;
  effectiveDate: string | null;
  kind: string | null;
}

export interface RectLike {
  top: number;
  bottom: number;
  left: number;
}

export interface ViewportLike {
  width: number;
  height: number;
}

export interface PreviewPosition {
  top: number;
  left: number;
  width: number;
  above: boolean;
}

export const DEFAULT_PREVIEW_SNIPPET_LENGTH = 300;
export const DEFAULT_PREVIEW_CARD_WIDTH = 380;

const SAFE_RELATIVE_HREF_RE = /^(?:\/(?!\/)|\?|#)/;
const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]/;
const MARK_PARAM_RE = /^(\d+)-(\d+)$/;
const TRUSTED_RELATIVE_ORIGIN = 'https://example.invalid';

/**
 * Normalize raw citation payloads from Congress Explorer, SpicyEngine
 * (`span_start`/`span_end`/`matched_text`/`cited_reference`/`url`/`source_field`),
 * or SpicyRegs (`text_span_start`/`text_span_end`) into `InlineCitationRef`.
 * Drops entries whose `source_field` does not match `options.expectedField`
 * or whose `text_sha256` disagrees with `options.expectedSha256`.
 */
export function normalizeInlineCitationRef(
  raw: RawCitationOccurrence | null | undefined,
  options: {expectedField?: string; expectedSha256?: string | null} = {},
): InlineCitationRef | null {
  if (!raw || typeof raw !== 'object') return null;
  if (
    options.expectedField
    && typeof raw.source_field === 'string'
    && raw.source_field.trim()
    && raw.source_field.trim() !== options.expectedField
  ) {
    return null;
  }
  if (
    options.expectedSha256
    && typeof raw.text_sha256 === 'string'
    && raw.text_sha256.trim()
    && raw.text_sha256.trim().toLowerCase() !== options.expectedSha256.trim().toLowerCase()
  ) {
    return null;
  }
  const start = raw.start_offset ?? raw.span_start ?? raw.text_span_start;
  const end = raw.end_offset ?? raw.span_end ?? raw.text_span_end;
  if (typeof start !== 'number' || typeof end !== 'number') return null;
  return {
    start_offset: start,
    end_offset: end,
    citation_text: raw.citation_text ?? raw.matched_text ?? null,
    target_path: raw.target_path ?? raw.cited_reference ?? null,
    href: raw.href ?? raw.url ?? null,
    label: raw.label ?? null,
    snippet: raw.snippet ?? null,
    effective_date: raw.effective_date ?? null,
    resolved: raw.resolved,
    direction: raw.direction,
    kind: raw.kind ?? raw.role ?? null,
    source_field: raw.source_field ?? null,
    text_sha256: raw.text_sha256 ?? null,
  };
}

export function normalizeInlineCitations(
  rawList: readonly RawCitationOccurrence[] | null | undefined,
  options: {expectedField?: string; expectedSha256?: string | null} = {},
): InlineCitationRef[] {
  if (!Array.isArray(rawList)) return [];
  const out: InlineCitationRef[] = [];
  for (const item of rawList) {
    const normalized = normalizeInlineCitationRef(item, options);
    if (normalized) out.push(normalized);
  }
  return out;
}

/**
 * Validate a citation href so only safe relative routes or credential-free
 * http(s) URLs can become clickable anchors. Rejects javascript:, data:,
 * vbscript:, protocol-relative //evil.test, backslash /\\evil.test tricks,
 * control characters, and embedded credentials.
 */
export function sanitizeCitationHref(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || CONTROL_CHARS_RE.test(trimmed)) return null;
  if (SAFE_RELATIVE_HREF_RE.test(trimmed)) {
    if (trimmed.includes('\\')) return null;
    try {
      const resolved = new URL(trimmed, TRUSTED_RELATIVE_ORIGIN);
      if (resolved.origin !== TRUSTED_RELATIVE_ORIGIN) return null;
    } catch {
      return null;
    }
    return trimmed;
  }
  const parsed = validUrl(trimmed);
  return parsed ? parsed.href : null;
}

/**
 * Parse a `?mark=start-end` parameter into a strict half-open `[start, end)`
 * range. Rejects zero-width, inverted, negative, non-numeric, or unsafe ints.
 */
export function parseMarkParam(raw: string | null | undefined): TextRange | null {
  if (typeof raw !== 'string') return null;
  const match = MARK_PARAM_RE.exec(raw.trim());
  if (!match) return null;
  const start = Number(match[1]);
  const end = Number(match[2]);
  if (
    !Number.isSafeInteger(start)
    || !Number.isSafeInteger(end)
    || start < 0
    || start >= end
  ) {
    return null;
  }
  return {start, end};
}

/**
 * Build a `?mark=start-end` (plus optional `&mt=...`) query string for
 * deep-linking to an exact citing passage.
 */
export function buildMarkQuery(
  startOffset: number,
  endOffset: number,
  citationText?: string | null,
): string {
  if (
    !Number.isSafeInteger(startOffset)
    || !Number.isSafeInteger(endOffset)
    || startOffset < 0
    || startOffset >= endOffset
  ) {
    return '';
  }
  const text = typeof citationText === 'string' && citationText.length > 0
    ? `&mt=${encodeURIComponent(citationText)}`
    : '';
  return `?mark=${startOffset}-${endOffset}${text}`;
}

/**
 * Return true if `index` falls between the high and low surrogate of a UTF-16
 * supplementary character pair in `text`.
 */
export function isSurrogatePairMiddle(text: string, index: number): boolean {
  if (index <= 0 || index >= text.length) return false;
  const prev = text.charCodeAt(index - 1);
  const curr = text.charCodeAt(index);
  return prev >= 0xd800 && prev <= 0xdbff && curr >= 0xdc00 && curr <= 0xdfff;
}

/**
 * Build a table mapping Unicode code-point indices `[0..cpLen]` to UTF-16 code
 * unit indices. Returns `null` on pure-BMP strings so callers pay zero memory
 * or lookup overhead in the common case.
 */
export function buildCodePointToUtf16Map(text: string): Int32Array | null {
  let hasSurrogate = false;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        hasSurrogate = true;
        break;
      }
    }
  }
  if (!hasSurrogate) return null;
  const offsets: number[] = [];
  let i = 0;
  while (i < text.length) {
    offsets.push(i);
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        i += 2;
        continue;
      }
    }
    i += 1;
  }
  offsets.push(text.length);
  return Int32Array.from(offsets);
}

function resolveSpanToUtf16(
  body: string,
  start: number,
  end: number,
  cpMap: Int32Array | null,
  expectedText: string | null,
  offsetUnit: OffsetUnit = 'auto',
): TextRange | null {
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end <= start) {
    return null;
  }
  if (cpMap === null) {
    if (end > body.length) return null;
    if (expectedText && body.slice(start, end) !== expectedText) return null;
    return {start, end};
  }
  if (offsetUnit === 'codepoints') {
    if (end >= cpMap.length) return null;
    const uStart = cpMap[start];
    const uEnd = cpMap[end];
    if (expectedText && body.slice(uStart, uEnd) !== expectedText) return null;
    return {start: uStart, end: uEnd};
  }
  if (offsetUnit === 'utf16') {
    if (end > body.length || isSurrogatePairMiddle(body, start) || isSurrogatePairMiddle(body, end)) {
      return null;
    }
    if (expectedText && body.slice(start, end) !== expectedText) return null;
    return {start, end};
  }
  // offsetUnit === 'auto': prefer Python code-point offsets (never bisects surrogates),
  // falling back to surrogate-safe UTF-16 when verified by expectedText.
  if (end < cpMap.length) {
    const uStart = cpMap[start];
    const uEnd = cpMap[end];
    if (!expectedText || body.slice(uStart, uEnd) === expectedText) {
      return {start: uStart, end: uEnd};
    }
  }
  if (
    expectedText
    && end <= body.length
    && !isSurrogatePairMiddle(body, start)
    && !isSurrogatePairMiddle(body, end)
    && body.slice(start, end) === expectedText
  ) {
    return {start, end};
  }
  return null;
}

/**
 * Resolve a parsed `?mark=` range against `body`, verifying against optional
 * `markText` (`mt`) so stale offsets re-anchor on the exact cited text or drop
 * cleanly rather than highlighting unrelated words. Converts Unicode code-point
 * offsets to UTF-16 indices and refuses spans that bisect a surrogate pair.
 */
export function resolveMarkRange(
  range: TextRange | null,
  markText: string | null | undefined,
  body: string,
  offsetUnit: OffsetUnit = 'auto',
): TextRange | null {
  if (!range || !body) return null;
  const cpMap = buildCodePointToUtf16Map(body);
  const expected = typeof markText === 'string' && markText.length > 0 ? markText : null;
  const direct = resolveSpanToUtf16(body, range.start, range.end, cpMap, expected, offsetUnit);
  if (direct) return direct;
  if (!expected) return null;

  const anchorHint = cpMap && range.start >= 0 && range.start < cpMap.length ? cpMap[range.start] : range.start;
  let best = -1;
  let bestDist = Number.POSITIVE_INFINITY;
  let idx = body.indexOf(expected);
  while (idx !== -1) {
    const dist = Math.abs(idx - anchorHint);
    if (dist < bestDist) {
      best = idx;
      bestDist = dist;
    }
    idx = body.indexOf(expected, idx + 1);
  }
  if (best === -1) return null;
  return {start: best, end: best + expected.length};
}

function isValidUtf16Span(start: number, end: number, body: string): boolean {
  return (
    Number.isSafeInteger(start)
    && Number.isSafeInteger(end)
    && start >= 0
    && end <= body.length
    && end > start
    && !isSurrogatePairMiddle(body, start)
    && !isSurrogatePairMiddle(body, end)
  );
}

function overlapsAny(claimed: readonly TextRange[], start: number, end: number): boolean {
  for (let i = 0; i < claimed.length; i += 1) {
    const r = claimed[i];
    if (start < r.end && end > r.start) return true;
  }
  return false;
}

/**
 * Re-anchor citation refs against `body`:
 * 1. Reserves verified spans first (converting Python code-point offsets cleanly
 *    to UTF-16 and rejecting surrogate-pair bisection).
 * 2. Recovers drifted spans in order using `citation_text` with per-text scan
 *    cursors (avoiding O(N²) rescans) and without overlapping claimed spans.
 * 3. Refs whose `citation_text` cannot be located receive sentinel `(-1, -1)`
 *    offsets so the splicer omits them instead of attaching a link to wrong text.
 */
export function reanchorInlineCitations(
  body: string,
  refs: readonly InlineCitationRef[],
  options: {offsetUnit?: OffsetUnit} = {},
): InlineCitationRef[] {
  if (!body || refs.length === 0) return [];
  const offsetUnit = options.offsetUnit ?? 'auto';
  const cpMap = buildCodePointToUtf16Map(body);

  const sorted = refs
    .map((ref, index) => ({ref, index}))
    .sort((a, b) => {
      const aStart = Number.isFinite(a.ref.start_offset) ? a.ref.start_offset : Number.MAX_SAFE_INTEGER;
      const bStart = Number.isFinite(b.ref.start_offset) ? b.ref.start_offset : Number.MAX_SAFE_INTEGER;
      if (aStart !== bStart) return aStart - bStart;
      const aLen = Number.isFinite(a.ref.end_offset) ? a.ref.end_offset - aStart : 0;
      const bLen = Number.isFinite(b.ref.end_offset) ? b.ref.end_offset - bStart : 0;
      if (aLen !== bLen) return bLen - aLen;
      return a.index - b.index;
    });

  const claimed: TextRange[] = [];
  const resolved: Array<InlineCitationRef | null> = new Array(sorted.length).fill(null);

  // Pass 1: Reserve all verified non-overlapping spans first.
  for (let i = 0; i < sorted.length; i += 1) {
    const {ref} = sorted[i];
    if (ref.direction === 'incoming') {
      resolved[i] = ref;
      continue;
    }
    const expectedText = typeof ref.citation_text === 'string' && ref.citation_text.length > 0
      ? ref.citation_text
      : null;
    const direct = resolveSpanToUtf16(body, ref.start_offset, ref.end_offset, cpMap, expectedText, offsetUnit);
    if (direct && !overlapsAny(claimed, direct.start, direct.end)) {
      claimed.push(direct);
      resolved[i] = direct.start === ref.start_offset && direct.end === ref.end_offset
        ? ref
        : {...ref, start_offset: direct.start, end_offset: direct.end};
    }
  }

  // Pass 2: Recover drifted spans using per-text scan cursors (linear total scan per distinct text).
  const cursorByText = new Map<string, number>();
  for (let i = 0; i < sorted.length; i += 1) {
    if (resolved[i] !== null) continue;
    const {ref} = sorted[i];
    const expectedText = typeof ref.citation_text === 'string' && ref.citation_text.length > 0
      ? ref.citation_text
      : null;
    if (!expectedText) {
      resolved[i] = {...ref, start_offset: -1, end_offset: -1};
      continue;
    }
    let idx = body.indexOf(expectedText, cursorByText.get(expectedText) ?? 0);
    let found: TextRange | null = null;
    while (idx !== -1) {
      const end = idx + expectedText.length;
      if (!overlapsAny(claimed, idx, end)) {
        found = {start: idx, end};
        cursorByText.set(expectedText, end);
        break;
      }
      idx = body.indexOf(expectedText, idx + 1);
    }
    if (found) {
      claimed.push(found);
      resolved[i] = {...ref, start_offset: found.start, end_offset: found.end};
    } else {
      cursorByText.set(expectedText, body.length);
      resolved[i] = {...ref, start_offset: -1, end_offset: -1};
    }
  }

  return resolved as InlineCitationRef[];
}

/**
 * Single-pass overlap-safe and out-of-bounds-safe inline citation splicer.
 *
 * Guarantees that concatenating every emitted segment's `.text` equals `body`
 * verbatim: stale, out-of-bounds, inverted, zero-width, non-integer,
 * surrogate-bisecting, incoming, or overlapping refs are skipped silently
 * rather than corrupting legal text.
 */
export function spliceInlineCitations(
  body: string,
  refs: readonly InlineCitationRef[],
  options: {reanchor?: boolean; offsetUnit?: OffsetUnit} = {},
): BaseSplicedSegment[] {
  if (!body) return [];
  const offsetUnit = options.offsetUnit ?? 'auto';
  const prepared = options.reanchor
    ? reanchorInlineCitations(body, refs, {offsetUnit})
    : refs;
  if (prepared.length === 0) {
    return [{offset: 0, end: body.length, text: body, kind: 'plain'}];
  }

  const cpMap = options.reanchor ? null : buildCodePointToUtf16Map(body);
  const candidates: Array<{ref: InlineCitationRef; start: number; end: number; index: number}> = [];
  for (let index = 0; index < prepared.length; index += 1) {
    const ref = prepared[index];
    if (ref.direction === 'incoming') continue;
    if (options.reanchor) {
      if (!isValidUtf16Span(ref.start_offset, ref.end_offset, body)) continue;
      candidates.push({ref, start: ref.start_offset, end: ref.end_offset, index});
    } else {
      const expectedText = typeof ref.citation_text === 'string' && ref.citation_text.length > 0
        ? ref.citation_text
        : null;
      const mapped = resolveSpanToUtf16(body, ref.start_offset, ref.end_offset, cpMap, expectedText, offsetUnit);
      if (!mapped) continue;
      candidates.push({ref, start: mapped.start, end: mapped.end, index});
    }
  }

  candidates.sort((a, b) => {
    if (a.start !== b.start) return a.start - b.start;
    const aLen = a.end - a.start;
    const bLen = b.end - b.start;
    if (aLen !== bLen) return bLen - aLen;
    return a.index - b.index;
  });

  const out: BaseSplicedSegment[] = [];
  let cursor = 0;

  for (const {ref, start, end} of candidates) {
    if (start < cursor) continue;

    if (start > cursor) {
      out.push({
        offset: cursor,
        end: start,
        text: body.slice(cursor, start),
        kind: 'plain',
      });
    }
    out.push({
      offset: start,
      end,
      text: body.slice(start, end),
      kind: 'citation',
      ref,
    });
    cursor = end;
  }

  if (cursor < body.length) {
    out.push({
      offset: cursor,
      end: body.length,
      text: body.slice(cursor),
      kind: 'plain',
    });
  }
  return out;
}

/**
 * Split any segment straddling `range` into `(pre, overlap, post)` so the
 * overlapping slice receives `marked: true` while keeping citation links intact.
 */
export function applyMarkRange(
  segments: readonly BaseSplicedSegment[],
  range: TextRange | null,
): SplicedSegment[] {
  if (!range) {
    return segments.map(seg => ({...seg, marked: false}));
  }
  const out: SplicedSegment[] = [];
  for (const seg of segments) {
    const segEnd = seg.offset + seg.text.length;
    if (range.end <= seg.offset || range.start >= segEnd) {
      out.push({...seg, marked: false});
      continue;
    }
    const ovStart = Math.max(range.start, seg.offset);
    const ovEnd = Math.min(range.end, segEnd);
    const local = (pos: number) => pos - seg.offset;
    if (seg.offset < ovStart) {
      out.push({
        ...seg,
        end: ovStart,
        text: seg.text.slice(0, local(ovStart)),
        marked: false,
      });
    }
    out.push({
      ...seg,
      offset: ovStart,
      end: ovEnd,
      text: seg.text.slice(local(ovStart), local(ovEnd)),
      marked: true,
    });
    if (ovEnd < segEnd) {
      out.push({
        ...seg,
        offset: ovEnd,
        end: segEnd,
        text: seg.text.slice(local(ovEnd)),
        marked: false,
      });
    }
  }
  return out;
}

/**
 * Resolve a safe href and stable `data-cite` key for an inline citation ref.
 */
export function resolveCitationTarget(
  ref: InlineCitationRef,
  resolveHref?: (ref: InlineCitationRef) => string | null | undefined,
): {href: string | null; citeKey: string | null} {
  const citeKey = typeof ref.target_path === 'string' && ref.target_path.trim()
    ? ref.target_path.trim()
    : (typeof ref.label === 'string' && ref.label.trim() ? ref.label.trim() : null);

  const rawCandidate = resolveHref ? resolveHref(ref) : ref.href;
  let candidate = sanitizeCitationHref(rawCandidate);
  if (candidate && ref.direction === 'incoming') {
    const query = buildMarkQuery(ref.start_offset, ref.end_offset, ref.citation_text);
    if (query && !/[?&]mark=/.test(candidate)) {
      const hashIdx = candidate.indexOf('#');
      const base = hashIdx >= 0 ? candidate.slice(0, hashIdx) : candidate;
      const hash = hashIdx >= 0 ? candidate.slice(hashIdx) : '';
      const sep = base.includes('?') ? '&' : '?';
      candidate = `${base}${sep}${query.slice(1)}${hash}`;
    }
  }
  return {href: candidate, citeKey};
}

/**
 * Collapse whitespace and truncate preview body text cleanly at a word boundary.
 */
export function buildPreviewSnippet(
  body: string | null | undefined,
  maxLen: number = DEFAULT_PREVIEW_SNIPPET_LENGTH,
): string | null {
  if (typeof body !== 'string') return null;
  const flat = body.replace(/\s+/g, ' ').trim();
  if (!flat) return null;
  if (flat.length <= maxLen) return flat;
  const cut = flat.slice(0, maxLen);
  const lastSpace = cut.lastIndexOf(' ');
  return `${lastSpace > 0 ? cut.slice(0, lastSpace) : cut}…`;
}

/**
 * Compute viewport-clamped hover-preview card coordinates, flipping above the
 * anchor when it sits in the bottom third of the viewport.
 */
export function computePreviewPosition(
  rect: RectLike,
  viewport: ViewportLike,
  cardWidth: number = DEFAULT_PREVIEW_CARD_WIDTH,
): PreviewPosition {
  const margin = 8;
  const width = Math.max(160, Math.min(cardWidth, viewport.width - margin * 2));
  const maxLeft = Math.max(margin, viewport.width - width - margin);
  const left = Math.min(Math.max(rect.left, margin), maxLeft);
  const above = rect.bottom > viewport.height * 0.66;
  const top = above ? rect.top - margin : rect.bottom + margin;
  return {top, left, width, above};
}

/**
 * Single-pass overlap-safe inline citation splicer, ?mark=start-end passage
 * highlighter, and hover-preview geometry/sanitization helpers for Congress Explorer.
 */
import {validUrl} from '../browse/provenance.ts';

export type OffsetUnit = 'auto' | 'codepoints' | 'utf16' | 'utf8bytes';

export interface InlineCitationRef {
  source_segments?: TextRange[];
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
  offset_unit?: OffsetUnit;
  page?: number | null;
}

export interface RawCitationOccurrence {
  source_segments?: unknown;
  start_offset?: number;
  end_offset?: number;
  span_start?: number;
  span_end?: number;
  page?: number | null;
  page_span_start?: number;
  page_span_end?: number;
  page_byte_start?: number;
  page_byte_end?: number;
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
  offset_unit?: OffsetUnit;
}

export interface TextRange {
  start: number;
  end: number;
}

/** Validate absolute native character ranges before translating them into a rendered window. */
export function sourceSegments(value: unknown, start: number, end: number): TextRange[] | null {
  if (!Array.isArray(value) || value.length < 2) return null;
  let previous = -1;
  for (const segment of value) {
    if (!segment || !Number.isSafeInteger(segment.start) || !Number.isSafeInteger(segment.end)
        || segment.start < 0 || segment.start <= previous || segment.end <= segment.start) return null;
    previous = segment.end;
  }
  return value[0].start === start && previous === end ? value : null;
}

/** Return UTF-16 ranges only if the original native slices form the complete printed quote. */
export function resolveSourceSegments(
  text: string, segments: readonly TextRange[], origin: number, quote: string,
  map = buildCodePointToUtf16Map(text),
): TextRange[] | null {
  if (!quote || !Number.isSafeInteger(origin) || origin < 0) return null;
  const ranges: TextRange[] = [];
  for (const segment of segments) {
    const mapped = resolveSpanToUtf16(text, segment.start - origin, segment.end - origin, map, null, 'codepoints');
    if (!mapped) return null;
    ranges.push(mapped);
  }
  return ranges.map(({start, end}) => text.slice(start, end)).join('') === quote ? ranges : null;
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
export const MAX_REANCHOR_REPAIRS = 64;

/**
 * Count Unicode code points in `text` (matching Python `len(text)`).
 */
export function codePointLength(text: string): number {
  const cpMap = buildCodePointToUtf16Map(text);
  return cpMap ? cpMap.length - 1 : text.length;
}

/**
 * Truncate `text` to at most `maxChars` UTF-16 code units without bisecting a
 * trailing high/low surrogate pair.
 */
export function sliceUtf16Safe(text: string, maxChars: number): string {
  if (maxChars <= 0) return '';
  if (text.length <= maxChars) return text;
  let end = maxChars;
  if (end > 0 && isSurrogatePairMiddle(text, end)) {
    end -= 1;
  }
  return text.slice(0, end);
}

/**
 * Map full-document (or page-local) citation coordinates onto a displayed
 * excerpt or section window `[windowStart, windowStart + windowLength)`,
 * measured in the declared coordinate unit (`codepoints` default or `utf16`).
 * Drops refs falling outside the displayed slice (or whose `citation_text`
 * disagrees with the window slice when `windowText` is supplied).
 */
export function sliceCitationsForWindow(
  refs: readonly InlineCitationRef[],
  windowStart: number,
  windowTextOrLength: string | number,
  options: {offsetUnit?: 'codepoints' | 'utf16'; requireCitationText?: boolean} = {},
): InlineCitationRef[] {
  const unit = options.offsetUnit ?? 'codepoints';
  if (unit !== 'codepoints' && unit !== 'utf16') return [];
  const windowText = typeof windowTextOrLength === 'string' ? windowTextOrLength : null;
  const windowLength: number = typeof windowTextOrLength === 'string'
    ? (unit === 'codepoints' ? codePointLength(windowTextOrLength) : windowTextOrLength.length)
    : windowTextOrLength;
  if (!Number.isSafeInteger(windowStart) || windowStart < 0 || !Number.isSafeInteger(windowLength) || windowLength <= 0) {
    return [];
  }
  const cpMap = windowText !== null && unit === 'codepoints' ? buildCodePointToUtf16Map(windowText) : null;
  const windowEnd = windowStart + windowLength;
  const out: InlineCitationRef[] = [];
  for (const ref of refs) {
    if (ref.direction === 'incoming') continue;
    const expectedText = typeof ref.citation_text === 'string' && ref.citation_text.length > 0
      ? ref.citation_text
      : null;
    if (options.requireCitationText && !expectedText) continue;
    if (ref.source_segments !== undefined) {
      const segments = sourceSegments(ref.source_segments, ref.start_offset, ref.end_offset);
      if (segments && unit === 'codepoints' && windowText !== null && expectedText
          && resolveSourceSegments(windowText, segments, windowStart, expectedText, cpMap)) {
        out.push({...ref, start_offset: ref.start_offset - windowStart, end_offset: ref.end_offset - windowStart,
          source_segments: segments.map(({start, end}) => ({start: start - windowStart, end: end - windowStart})),
          offset_unit: 'codepoints'});
      }
      continue;
    }
    if (ref.offset_unit === 'utf8bytes') {
      // UTF-8 byte offsets are anchored at byte 0 of the page text; fail closed if windowStart > 0 or windowText is absent.
      if (windowStart !== 0 || windowText === null) continue;
      const mapped = resolveUtf8ByteSpanToUtf16(windowText, ref.start_offset, ref.end_offset, expectedText);
      if (!mapped) continue;
      out.push({
        ...ref,
        start_offset: mapped.start,
        end_offset: mapped.end,
        offset_unit: 'utf16',
      });
      continue;
    }
    if (ref.offset_unit === 'utf16' && unit === 'codepoints') {
      // At window origin 0, UTF-16 offsets apply directly against windowText without unit-mixing subtraction.
      if (windowStart !== 0 || windowText === null) continue;
      const mapped = resolveSpanToUtf16(windowText, ref.start_offset, ref.end_offset, cpMap, expectedText, 'utf16');
      if (!mapped) continue;
      out.push({
        ...ref,
        start_offset: mapped.start,
        end_offset: mapped.end,
        offset_unit: 'utf16',
      });
      continue;
    }
    if (ref.offset_unit && ref.offset_unit !== unit) continue;
    if (
      !Number.isSafeInteger(ref.start_offset)
      || !Number.isSafeInteger(ref.end_offset)
      || ref.start_offset < windowStart
      || ref.end_offset > windowEnd
      || ref.end_offset <= ref.start_offset
    ) {
      continue;
    }
    const localStart = ref.start_offset - windowStart;
    const localEnd = ref.end_offset - windowStart;
    if (windowText !== null) {
      const mapped = resolveSpanToUtf16(windowText, localStart, localEnd, cpMap, expectedText, unit);
      if (!mapped) continue;
    }
    out.push({
      ...ref,
      start_offset: localStart,
      end_offset: localEnd,
      offset_unit: unit,
    });
  }
  return out;
}

const SAFE_RELATIVE_HREF_RE = /^(?:\/(?!\/)|\?|#)/;
const PRODUCER_RELATIVE_PATH_RE = /^\/(?:(?:page|passage)(?:[/?#]|$)|v1\/)/i;
const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]/;
const MARK_PARAM_RE = /^(\d+)-(\d+)$/;
const TRUSTED_RELATIVE_ORIGIN = 'https://example.invalid';

function resolveProducerHref(rawHref: string | null | undefined, baseOrigin?: string | null): string | null {
  if (typeof rawHref !== 'string') return null;
  const trimmed = rawHref.trim();
  if (!trimmed || CONTROL_CHARS_RE.test(trimmed)) return null;
  if (PRODUCER_RELATIVE_PATH_RE.test(trimmed)) {
    if (typeof baseOrigin !== 'string' || !baseOrigin.trim()) {
      // Never emit Engine-relative /page or /passage URLs onto the static archive origin.
      return null;
    }
    const validBase = validUrl(baseOrigin.trim());
    if (!validBase) return null;
    try {
      const resolved = new URL(trimmed, validBase.origin);
      if (resolved.origin !== validBase.origin) return null;
      return resolved.href;
    } catch {
      return null;
    }
  }
  return trimmed;
}

export interface NormalizeCitationOptions {
  expectedField?: string | readonly string[];
  expectedSha256?: string | null;
  /** Expected 1-based physical page number when `coordinateScope === 'page'`. */
  expectedPage?: number | null;
  /** Require non-empty `source_field` matching `expectedField` when `expectedField` is given (default `true`). */
  requireFieldMatch?: boolean;
  /** Require non-empty `text_sha256` matching `expectedSha256` when `expectedSha256` is given (default `true`). */
  requireDigestMatch?: boolean;
  /** Require non-empty `citation_text`/`matched_text` so bare numeric offsets cannot link without quotation proof. */
  requireCitationText?: boolean;
  /** Configured upstream producer origin used to resolve producer-relative `/page`/`/passage`/`/v1/` links. */
  baseOrigin?: string | null;
  /** Coordinate scope of the displayed slice: `'page'` requires page-local coordinates (`page_span_*` or `page_byte_*`) rather than document-wide spans. */
  coordinateScope?: 'document' | 'page';
}

/**
 * Normalize raw citation payloads from Congress Explorer, SpicyEngine
 * (`span_start`/`span_end`/`page`/`page_byte_*`/`page_span_*`/`matched_text`/`cited_reference`/`url`/`source_field`),
 * or SpicyRegs (`text_span_start`/`text_span_end`) into `InlineCitationRef`.
 * Enforces strict source-field, digest, quotation, page, and coordinate-scope
 * binding when expected values are provided, and resolves producer-relative
 * `/page`/`/passage` links against `options.baseOrigin` (leaving descriptive when absent).
 */
export function normalizeInlineCitationRef(
  raw: RawCitationOccurrence | null | undefined,
  options: NormalizeCitationOptions = {},
): InlineCitationRef | null {
  if (!raw || typeof raw !== 'object') return null;
  const requireField = options.requireFieldMatch !== false;
  const requireDigest = options.requireDigestMatch !== false;

  if (options.expectedField) {
    const allowed = Array.isArray(options.expectedField) ? options.expectedField : [options.expectedField];
    const actualField = typeof raw.source_field === 'string' ? raw.source_field.trim() : '';
    if (!actualField) {
      if (requireField) return null;
    } else if (!allowed.includes(actualField)) {
      return null;
    }
  }
  if (options.expectedSha256) {
    const actualSha = typeof raw.text_sha256 === 'string' ? raw.text_sha256.trim().toLowerCase() : '';
    if (!actualSha) {
      if (requireDigest) return null;
    } else if (actualSha !== options.expectedSha256.trim().toLowerCase()) {
      return null;
    }
  }

  const citationText = raw.citation_text ?? raw.matched_text ?? null;
  if (options.requireCitationText && !(typeof citationText === 'string' && citationText.length > 0)) {
    return null;
  }

  let start: number | undefined;
  let end: number | undefined;
  let inferredUnit: OffsetUnit | undefined = raw.offset_unit;

  let segments: TextRange[] | null = null;
  if (raw.source_segments !== undefined) {
    if (options.coordinateScope === 'page' || !citationText || raw.span_start === undefined || raw.span_end === undefined) return null;
    segments = sourceSegments(raw.source_segments, raw.span_start, raw.span_end);
    if (!segments) return null;
    start = raw.span_start;
    end = raw.span_end;
    inferredUnit = 'codepoints';
  } else if (options.coordinateScope === 'page') {
    // On physical-page reads, require matching page number (when known) and explicit
    // page-local coordinates (code-point page_span_* or UTF-8 page_byte_*);
    // never mis-translate document-wide span_start/span_end.
    if (options.expectedPage != null) {
      if (typeof raw.page !== 'number' || raw.page !== options.expectedPage) return null;
    }
    if (typeof raw.page_span_start === 'number' && typeof raw.page_span_end === 'number') {
      start = raw.page_span_start;
      end = raw.page_span_end;
      inferredUnit = inferredUnit ?? 'codepoints';
    } else if (typeof raw.page_byte_start === 'number' && typeof raw.page_byte_end === 'number') {
      start = raw.page_byte_start;
      end = raw.page_byte_end;
      inferredUnit = 'utf8bytes';
    }
  } else {
    if (typeof raw.start_offset === 'number' && typeof raw.end_offset === 'number') {
      start = raw.start_offset;
      end = raw.end_offset;
    } else if (typeof raw.span_start === 'number' && typeof raw.span_end === 'number') {
      start = raw.span_start;
      end = raw.span_end;
      inferredUnit = inferredUnit ?? 'codepoints';
    } else if (typeof raw.text_span_start === 'number' && typeof raw.text_span_end === 'number') {
      start = raw.text_span_start;
      end = raw.text_span_end;
      inferredUnit = inferredUnit ?? 'codepoints';
    }
  }
  if (typeof start !== 'number' || typeof end !== 'number') return null;

  const rawHref = raw.href ?? raw.url ?? null;
  const resolvedHref = resolveProducerHref(rawHref, options.baseOrigin);
  return {
    start_offset: start,
    end_offset: end,
    ...(segments ? {source_segments: segments} : {}),
    citation_text: citationText,
    target_path: raw.target_path ?? raw.cited_reference ?? null,
    href: resolvedHref,
    label: raw.label ?? null,
    snippet: raw.snippet ?? null,
    effective_date: raw.effective_date ?? null,
    resolved: raw.resolved,
    direction: raw.direction,
    kind: raw.kind ?? raw.role ?? null,
    source_field: raw.source_field ?? null,
    text_sha256: raw.text_sha256 ?? null,
    offset_unit: inferredUnit,
    ...(typeof raw.page === 'number' ? {page: raw.page} : {}),
  };
}

export function normalizeInlineCitations(
  rawList: readonly RawCitationOccurrence[] | null | undefined,
  options: NormalizeCitationOptions = {},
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
 * Parse an optional `?mu=codepoints|utf16` mark coordinate-unit query parameter.
 */
export function parseMarkUnitParam(raw: string | null | undefined): 'codepoints' | 'utf16' | null {
  if (typeof raw !== 'string') return null;
  const clean = raw.trim().toLowerCase();
  if (clean === 'codepoints' || clean === 'utf16') return clean;
  return null;
}

/**
 * Build a `?mark=start-end` (plus optional `&mt=...` and `&mu=codepoints|utf16`)
 * query string for deep-linking to an exact citing passage.
 */
export function buildMarkQuery(
  startOffset: number,
  endOffset: number,
  citationText?: string | null,
  offsetUnit?: 'codepoints' | 'utf16' | null,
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
  const unit = offsetUnit === 'codepoints' || offsetUnit === 'utf16'
    ? `&mu=${offsetUnit}`
    : '';
  return `?mark=${startOffset}-${endOffset}${text}${unit}`;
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

function utf8ByteLengthOfCodePoint(cp: number): number {
  if (cp <= 0x7f) return 1;
  if (cp <= 0x7ff) return 2;
  if (cp <= 0xffff) return 3;
  return 4;
}

function resolveUtf8ByteSpanToUtf16(
  body: string,
  byteStart: number,
  byteEnd: number,
  expectedText: string | null,
): TextRange | null {
  if (!Number.isSafeInteger(byteStart) || !Number.isSafeInteger(byteEnd) || byteStart < 0 || byteEnd <= byteStart) {
    return null;
  }
  let utf8 = 0;
  let uStart = byteStart === 0 ? 0 : -1;
  let uEnd = -1;
  let i = 0;
  while (i < body.length && uEnd === -1) {
    const code = body.charCodeAt(i);
    let step = 1;
    let cp = code;
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < body.length) {
      const next = body.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        cp = 0x10000 + ((code - 0xd800) << 10) + (next - 0xdc00);
        step = 2;
      }
    }
    if (step === 1 && code >= 0xd800 && code <= 0xdfff) return null;
    utf8 += utf8ByteLengthOfCodePoint(cp);
    i += step;
    if (uStart === -1 && utf8 === byteStart) uStart = i;
    if (utf8 === byteEnd) uEnd = i;
    if (utf8 > byteEnd) return null;
  }
  if (uStart === -1 || uEnd === -1) return null;
  if (expectedText && body.slice(uStart, uEnd) !== expectedText) return null;
  return {start: uStart, end: uEnd};
}

function resolveSpanToUtf16(
  body: string,
  start: number,
  end: number,
  cpMap: Int32Array | null,
  expectedText: string | null,
  offsetUnit: OffsetUnit = 'auto',
): TextRange | null {
  if (offsetUnit === 'utf8bytes') {
    return resolveUtf8ByteSpanToUtf16(body, start, end, expectedText);
  }
  if (offsetUnit !== 'auto' && offsetUnit !== 'codepoints' && offsetUnit !== 'utf16') {
    return null;
  }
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
  options: {allowQuoteFallback?: boolean} = {},
): TextRange | null {
  if (!range || !body) return null;
  const cpMap = buildCodePointToUtf16Map(body);
  const expected = typeof markText === 'string' && markText.length > 0 ? markText : null;
  const direct = resolveSpanToUtf16(body, range.start, range.end, cpMap, expected, offsetUnit);
  if (direct) return direct;
  if (!expected || options.allowQuoteFallback === false) return null;

  // F1: Preserve declared UTF-16 offset hints directly without remapping through cpMap.
  const anchorHint = offsetUnit === 'utf16'
    ? Math.min(Math.max(0, range.start), body.length)
    : (cpMap && range.start >= 0 && range.start < cpMap.length ? cpMap[range.start] : range.start);
  let best = -1;
  let bestDist = Number.POSITIVE_INFINITY;
  let idx = body.indexOf(expected);
  while (idx !== -1) {
    const end = idx + expected.length;
    if (!isSurrogatePairMiddle(body, idx) && !isSurrogatePairMiddle(body, end)) {
      const dist = Math.abs(idx - anchorHint);
      if (dist < bestDist) {
        best = idx;
        bestDist = dist;
      }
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

/**
 * Binary-search overlap check against a sorted, non-overlapping interval list.
 */
function overlapsSorted(claimed: readonly TextRange[], start: number, end: number): boolean {
  let lo = 0;
  let hi = claimed.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const item = claimed[mid];
    if (item.end <= start) {
      lo = mid + 1;
    } else if (item.start >= end) {
      hi = mid - 1;
    } else {
      return true;
    }
  }
  return false;
}

function insertSortedRange(claimed: TextRange[], range: TextRange): void {
  let lo = 0;
  let hi = claimed.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (claimed[mid].start < range.start) lo = mid + 1;
    else hi = mid;
  }
  claimed.splice(lo, 0, range);
}

/**
 * Re-anchor citation refs against `body`:
 * 1. Direct pass: sorts spans and reserves verified direct spans in one linear
 *    moving-boundary pass. Known overlapping/duplicate verified spans are
 *    dropped immediately rather than relocated onto unrelated later occurrences.
 * 2. Optional repair pass (bounded by `maxRepairs`): recovers genuinely drifted
 *    spans using per-text cursors and binary-search overlap checks.
 * 3. Unlocatable or dropped refs receive sentinel `(-1, -1)` offsets.
 */
export function reanchorInlineCitations(
  body: string,
  refs: readonly InlineCitationRef[],
  options: {offsetUnit?: OffsetUnit; maxRepairs?: number} = {},
): InlineCitationRef[] {
  if (!body || refs.length === 0) return [];
  const offsetUnit = options.offsetUnit ?? 'auto';
  const maxRepairs = typeof options.maxRepairs === 'number' && Number.isFinite(options.maxRepairs)
    ? Math.max(0, Math.floor(options.maxRepairs))
    : MAX_REANCHOR_REPAIRS;
  const cpMap = buildCodePointToUtf16Map(body);

  const sorted = refs
    .map((ref, index) => {
      const expectedText = typeof ref.citation_text === 'string' && ref.citation_text.length > 0
        ? ref.citation_text
        : null;
      const direct = ref.direction === 'incoming'
        ? null
        : resolveSpanToUtf16(body, ref.start_offset, ref.end_offset, cpMap, expectedText, offsetUnit);
      return {ref, index, expectedText, direct};
    })
    .sort((a, b) => {
      const aStart = a.direct ? a.direct.start : (Number.isFinite(a.ref.start_offset) ? a.ref.start_offset : Number.MAX_SAFE_INTEGER);
      const bStart = b.direct ? b.direct.start : (Number.isFinite(b.ref.start_offset) ? b.ref.start_offset : Number.MAX_SAFE_INTEGER);
      if (aStart !== bStart) return aStart - bStart;
      const aLen = a.direct ? a.direct.end - a.direct.start : (Number.isFinite(a.ref.end_offset) ? a.ref.end_offset - aStart : 0);
      const bLen = b.direct ? b.direct.end - b.direct.start : (Number.isFinite(b.ref.end_offset) ? b.ref.end_offset - bStart : 0);
      if (aLen !== bLen) return bLen - aLen;
      return a.index - b.index;
    });

  const claimed: TextRange[] = [];
  const resolved: Array<InlineCitationRef | null> = new Array(sorted.length).fill(null);

  // Pass 1: Linear moving-boundary reservation for verified spans.
  // Any verified span that overlaps a higher-priority verified span is dropped
  // as a duplicate rather than sent to Pass 2 for relocation.
  let lastEnd = 0;
  for (let i = 0; i < sorted.length; i += 1) {
    const {ref, direct} = sorted[i];
    if (ref.direction === 'incoming') {
      resolved[i] = ref;
      continue;
    }
    if (!direct) continue;
    if (direct.start >= lastEnd) {
      claimed.push(direct);
      lastEnd = direct.end;
      resolved[i] = direct.start === ref.start_offset && direct.end === ref.end_offset
        ? ref
        : {...ref, start_offset: direct.start, end_offset: direct.end};
    } else {
      // Known overlapping/duplicate verified span: drop rather than relocating.
      resolved[i] = {...ref, start_offset: -1, end_offset: -1};
    }
  }

  // Pass 2: Bounded recovery for genuinely drifted spans using per-text cursors + O(log N) overlap check.
  const cursorByText = new Map<string, number>();
  let repairsAttempted = 0;
  for (let i = 0; i < sorted.length; i += 1) {
    if (resolved[i] !== null) continue;
    const {ref, expectedText} = sorted[i];
    if (!expectedText || repairsAttempted >= maxRepairs) {
      resolved[i] = {...ref, start_offset: -1, end_offset: -1};
      continue;
    }
    repairsAttempted += 1;
    let idx = body.indexOf(expectedText, cursorByText.get(expectedText) ?? 0);
    let found: TextRange | null = null;
    while (idx !== -1) {
      const end = idx + expectedText.length;
      if (
        !isSurrogatePairMiddle(body, idx)
        && !isSurrogatePairMiddle(body, end)
        && !overlapsSorted(claimed, idx, end)
      ) {
        found = {start: idx, end};
        cursorByText.set(expectedText, end);
        break;
      }
      idx = body.indexOf(expectedText, idx + 1);
    }
    if (found) {
      insertSortedRange(claimed, found);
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
  const contiguous = refs.filter(ref => ref.source_segments === undefined);
  const prepared = options.reanchor ? reanchorInlineCitations(body, contiguous, {offsetUnit}) : contiguous;
  if (refs.length === 0) {
    return [{offset: 0, end: body.length, text: body, kind: 'plain'}];
  }

  const cpMap = buildCodePointToUtf16Map(body);
  const candidates: Array<{ref: InlineCitationRef; start: number; end: number; index: number; pieces?: TextRange[]}> = [];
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
      const effectiveUnit = ref.offset_unit ?? offsetUnit;
      const mapped = resolveSpanToUtf16(body, ref.start_offset, ref.end_offset, cpMap, expectedText, effectiveUnit);
      if (!mapped) continue;
      candidates.push({ref, start: mapped.start, end: mapped.end, index});
    }
  }

  for (const [index, ref] of refs.entries()) {
    if (ref.source_segments === undefined || ref.direction === 'incoming') continue;
    const segments = sourceSegments(ref.source_segments, ref.start_offset, ref.end_offset);
    const pieces = segments && resolveSourceSegments(body, segments, 0, ref.citation_text ?? '', cpMap);
    if (pieces) candidates.push({ref, start: pieces[0].start, end: pieces[pieces.length - 1].end, index, pieces});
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

  for (const {ref, start, end, pieces} of candidates) {
    if (start < cursor) continue;
    for (const part of pieces ?? [{start, end}]) {
      if (part.start > cursor) out.push({offset: cursor, end: part.start, text: body.slice(cursor, part.start), kind: 'plain'});
      out.push({offset: part.start, end: part.end, text: body.slice(part.start, part.end), kind: 'citation', ref});
      cursor = part.end;
    }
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
  range: TextRange | readonly TextRange[] | null,
): SplicedSegment[] {
  const ranges: readonly TextRange[] = range === null ? [] : 'start' in range ? [range] : range;
  const out: SplicedSegment[] = [];
  let index = 0;
  for (const seg of segments) {
    let cursor = seg.offset;
    while (index < ranges.length && ranges[index].end <= cursor) index++;
    const append = (start: number, end: number, marked: boolean) => {
      if (end > start) out.push({...seg, offset: start, end, text: seg.text.slice(start - seg.offset, end - seg.offset), marked});
    };
    for (let i = index; i < ranges.length && ranges[i].start < seg.end; i++) {
      const start = Math.max(cursor, ranges[i].start);
      const end = Math.min(seg.end, ranges[i].end);
      append(cursor, start, false);
      append(start, end, true);
      cursor = end;
    }
    append(cursor, seg.end, false);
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
    const unit = ref.offset_unit === 'codepoints' || ref.offset_unit === 'utf16' ? ref.offset_unit : null;
    const query = buildMarkQuery(ref.start_offset, ref.end_offset, ref.citation_text, unit);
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
  const cut = sliceUtf16Safe(flat, maxLen);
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

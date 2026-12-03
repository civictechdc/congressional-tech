/**
 * Bounded bill redline preview adapter compatible with structured amendment-block
 * and offset-mapped patch payloads produced by spicy-docs
 * (`spicy_docs.interpretation.amendment_blocks` & `effective_date`).
 *
 * Guarantees:
 * - Bounded block count, operation count, character count, and diff token budget.
 * - No fabricated Act-to-U.S.C. mapping: Act-relative, non-U.S.C., whole-act,
 *   and unresolved targets remain explicitly labeled.
 * - Fail-closed client patch application when pre-applied text is absent:
 *   word-boundary-aware whitespace-collapsed offset mapping, short-needle
 *   ambiguity refusal (<= 12 chars without digits/currency), and `body_is_exact`
 *   ancestor guard.
 * - Heuristic (`sliced`) scopes are surfaced explicitly rather than masquerading
 *   as corpus-verified scopes.
 */

import {
  buildCodePointToUtf16Map,
  isSurrogatePairMiddle,
  sliceUtf16Safe,
} from './inline-citations.ts';

export type PatchOffsetUnit = 'utf16' | 'codepoints';

export type OpKind =
  | 'strike-insert'
  | 'strike'
  | 'add-end'
  | 'insert-after'
  | 'amend-to-read'
  | 'repeal'
  | 'redesignate'
  | 'unknown'
  | (string & {});

export type ScopeSource = '' | 'corpus' | 'sliced' | 'block' | 'unscoped' | 'ancestor' | (string & {});

export type TargetKind =
  | 'usc'
  | 'usc_note'
  | 'act_relative'
  | 'non_usc'
  | 'whole_act'
  | 'unresolved'
  | (string & {});

export type EffectiveDateStatus =
  | 'unambiguous'
  | 'multiple_dates'
  | 'mixed_enactment_relative'
  | 'none';

export interface AmendmentOpInput {
  kind?: OpKind;
  op?: OpKind;
  target?: string;
  needle?: string;
  payload?: string;
  anchor?: string;
  redesignate_to?: string;
  at_end?: boolean;
  raw?: string;
  scope_source?: ScopeSource;
  applied?: boolean;
  note?: string;
  reason?: string;
}

export interface OffsetPatchInput {
  start_offset?: number;
  end_offset?: number;
  start?: number;
  end?: number;
  deleted?: string;
  inserted?: string;
  kind?: OpKind;
  target?: string;
  scope_source?: ScopeSource;
  offset_unit?: PatchOffsetUnit;
}

export interface EffectiveDateObservationInput {
  effective_date?: string | null;
  status?: EffectiveDateStatus | string;
  has_enactment_relative?: boolean;
}

export type UnappliedEntryInput =
  | AmendmentOpInput
  | [AmendmentOpInput, string]
  | {op: AmendmentOpInput; note?: string; reason?: string};

export interface AmendmentBlockInput {
  target?: string;
  target_kind?: TargetKind;
  target_source?: string;
  act_name?: string | null;
  section?: string;
  before_text?: string | null;
  after_text?: string | null;
  body_is_exact?: boolean;
  block_scope_source?: ScopeSource;
  block?: {
    target?: string;
    target_kind?: TargetKind;
    target_source?: string;
    act_name?: string | null;
    section?: string;
    operations?: readonly AmendmentOpInput[];
    raw?: string;
    parse_warnings?: readonly string[];
  };
  operations?: readonly AmendmentOpInput[];
  applied?: readonly AmendmentOpInput[];
  unapplied?: readonly UnappliedEntryInput[];
  patches?: readonly OffsetPatchInput[];
  offset_unit?: PatchOffsetUnit;
  parse_warnings?: readonly string[];
  notes?: readonly string[];
  effective_date?: string | null;
  effective_date_observation?: EffectiveDateObservationInput | null;
  raw?: string;
}

export type BillRedlinePayloadInput =
  | readonly AmendmentBlockInput[]
  | {
      blocks?: readonly AmendmentBlockInput[];
      applied_blocks?: readonly AmendmentBlockInput[];
      amendment_blocks?: readonly AmendmentBlockInput[];
      effective_date?: string | null;
      effective_date_observation?: EffectiveDateObservationInput | null;
    };

export interface RedlineSegment {
  kind: 'equal' | 'del' | 'ins';
  text: string;
  startOffset?: number;
  endOffset?: number;
}

export interface RedlineOpSummary {
  kind: string;
  target: string;
  scopeSource: ScopeSource;
  applied: boolean;
  note: string;
}

export type RedlineBlockStatus = 'applied' | 'partial' | 'unapplied' | 'non_diffable' | 'parse_warning';
export type ScopeReliability = 'verified' | 'heuristic' | 'unscoped' | 'unknown';

export interface BillRedlineBlock {
  target: string;
  targetKind: TargetKind;
  targetSource: string;
  actName: string | null;
  section: string;
  status: RedlineBlockStatus;
  scopeReliability: ScopeReliability;
  isNonUscOrActRelative: boolean;
  segments: RedlineSegment[];
  beforeText: string | null;
  afterText: string | null;
  truncated: boolean;
  diffOmitted?: boolean;
  omittedChars: number;
  omittedCharsExact?: boolean;
  appliedCount: number;
  unappliedCount: number;
  operations: RedlineOpSummary[];
  omittedOpsCount: number;
  unappliedReasons: string[];
  parseWarnings: string[];
  notes: string[];
  effectiveDate: string | null;
  effectiveDateStatus: EffectiveDateStatus;
  hasEnactmentRelativeDate: boolean;
  rawExcerpt: string;
}

export interface BillRedlinePreviewModel {
  blocks: BillRedlineBlock[];
  totalBlocks: number;
  /** False when raw block inspection hit the bounded scan cap before counting all remaining entries. */
  totalBlocksExact?: boolean;
  truncatedBlocks: number;
  effectiveDate: string | null;
  effectiveDateStatus: EffectiveDateStatus;
  hasEnactmentRelativeDate: boolean;
  summary: {
    applied: number;
    partial: number;
    unapplied: number;
    nonDiffable: number;
  };
}

export interface RedlineAdapterOptions {
  maxBlocks?: number;
  maxOpsPerBlock?: number;
  maxCharsPerBlock?: number;
  maxInputCharsPerBlock?: number;
  maxDiffTokens?: number;
  maxRawExcerptChars?: number;
  maxNotesPerBlock?: number;
}

export const DEFAULT_MAX_BLOCKS = 20;
export const DEFAULT_MAX_OPS_PER_BLOCK = 40;
export const DEFAULT_MAX_CHARS_PER_BLOCK = 16_000;
export const DEFAULT_MAX_INPUT_CHARS_PER_BLOCK = 32_000;
export const DEFAULT_MAX_DIFF_TOKENS = 2_000;
export const DEFAULT_MAX_RAW_EXCERPT_CHARS = 600;
export const DEFAULT_MAX_NOTES_PER_BLOCK = 20;
export const DEFAULT_MAX_NEEDLE_CHARS = 4_000;
export const DEFAULT_MAX_LABEL_CHARS = 240;
export const DEFAULT_MAX_PREBUILT_SEGMENTS = 1_000;
export const SHORT_NEEDLE_MAX_CHARS = 12;

const SPECIFIC_NEEDLE_RE = /[0-9$%£€¥]/;
const INEXACT_SCOPE_SOURCES = new Set<string>(['ancestor', 'unscoped']);
const VALID_OFFSET_UNITS = new Set<string>(['utf16', 'codepoints']);
const NON_DIFFABLE_PREFIXES = ['act_relative:', 'dccode:', 'houserule', 'houseres', 'publiclaw:', 'wholeact:', 'unresolved:', 'unscoped:'];

export function normalizeWhitespace(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

export function isAmbiguousNeedle(needle: string): boolean {
  const norm = normalizeWhitespace(needle);
  return norm.length <= SHORT_NEEDLE_MAX_CHARS && !SPECIFIC_NEEDLE_RE.test(norm);
}

function hasLoneSurrogate(text: string): boolean {
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      if (i + 1 >= text.length) return true;
      const next = text.charCodeAt(i + 1);
      if (next < 0xdc00 || next > 0xdfff) return true;
      i += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return true;
    }
  }
  return false;
}

function codePointAtStart(text: string, index: number): string {
  const cp = text.codePointAt(index);
  return cp === undefined ? '' : String.fromCodePoint(cp);
}

function codePointEndingBefore(text: string, endExclusive: number): string {
  if (endExclusive <= 0) return '';
  let idx = endExclusive - 1;
  if (idx > 0 && isSurrogatePairMiddle(text, idx)) {
    idx -= 1;
  }
  return codePointAtStart(text, idx);
}

function isWordChar(cpStr: string): boolean {
  return /[\p{L}\p{M}\p{N}_]/u.test(cpStr);
}

/**
 * Collapse whitespace runs in `haystack` into single spaces while retaining
 * `indexMap[i]` -> original UTF-16 offset in `haystack` (1:1 per UTF-16 code
 * unit in `normalized`, preserving supplementary surrogate pairs verbatim).
 */
export function buildNormalizedIndex(haystack: string): {normalized: string; indexMap: number[]} {
  const chars: string[] = [];
  const indexMap: number[] = [];
  let prevWs = true;
  for (let i = 0; i < haystack.length; ) {
    const cp = haystack.codePointAt(i)!;
    const step = cp > 0xffff ? 2 : 1;
    const ch = haystack.slice(i, i + step);
    if (step === 1 && /\s/.test(ch)) {
      if (!prevWs) {
        chars.push(' ');
        indexMap.push(i);
        prevWs = true;
      }
    } else {
      chars.push(ch);
      indexMap.push(i);
      if (step === 2) {
        indexMap.push(i + 1);
      }
      prevWs = false;
    }
    i += step;
  }
  while (chars.length > 0 && chars[chars.length - 1] === ' ') {
    chars.pop();
    indexMap.pop();
  }
  return {normalized: chars.join(''), indexMap};
}

/**
 * Find all whitespace-tolerant occurrences of `needle` in `haystack`, returning
 * exact `[start, end)` offsets into the original `haystack`. With `bounded=true`
 * (default), complete Unicode code points (including combining marks and
 * supplementary letters) govern word boundaries so striking `"and"` never
 * rewrites `"standard"`, `"e\u0301and"`, or `"𝐀and"`. Refuses lone-surrogate
 * needles and surrogate-bisecting matches.
 */
export function findNormalizedSpans(
  haystack: string,
  needle: string,
  bounded: boolean = true,
): Array<[number, number]> {
  if (!needle || hasLoneSurrogate(needle)) return [];
  const needleNorm = normalizeWhitespace(needle);
  if (!needleNorm) return [];
  const {normalized, indexMap} = buildNormalizedIndex(haystack);
  const width = needleNorm.length;
  const firstCp = codePointAtStart(needleNorm, 0);
  const lastCp = codePointEndingBefore(needleNorm, width);
  const spans: Array<[number, number]> = [];
  let pos = normalized.indexOf(needleNorm);
  while (pos >= 0) {
    const stop = pos + width;
    const origStart = indexMap[pos];
    const origEnd = indexMap[stop - 1] + 1;
    let ok = !isSurrogatePairMiddle(haystack, origStart) && !isSurrogatePairMiddle(haystack, origEnd);
    if (ok && bounded) {
      if (isWordChar(firstCp) && pos > 0 && isWordChar(codePointEndingBefore(normalized, pos))) {
        ok = false;
      }
      if (ok && isWordChar(lastCp) && stop < normalized.length && isWordChar(codePointAtStart(normalized, stop))) {
        ok = false;
      }
    }
    if (ok) {
      spans.push([origStart, origEnd]);
    }
    pos = normalized.indexOf(needleNorm, pos + 1);
  }
  return spans;
}

function replaceTrailing(haystack: string, needle: string, payload: string): {text: string; ok: boolean} {
  const spans = findNormalizedSpans(haystack, needle, true);
  if (spans.length === 0) return {text: haystack, ok: false};
  const trimmedEnd = haystack.trimEnd().length;
  const [start, end] = spans[spans.length - 1];
  if (end !== trimmedEnd) return {text: haystack, ok: false};
  return {
    text: haystack.slice(0, start) + payload + haystack.slice(end),
    ok: true,
  };
}

export interface OffsetPatchOutcome {
  patch: OffsetPatchInput;
  applied: boolean;
  note: string;
}

/**
 * Apply offset-mapped patch spans in a single pass over `beforeText`.
 * Validates coordinate unit strictly (`utf16` or Python `codepoints` — fails
 * closed on unknown units), refuses ancestral/unscoped patches, refuses
 * surrogate-pair bisection (including zero-width insertions), enforces an
 * output size budget, and rejects overlapping, inverted, negative, mismatched,
 * or out-of-bounds patches cleanly with explicit per-patch outcomes.
 */
export function applyOffsetPatches(
  beforeText: string,
  patches: readonly OffsetPatchInput[],
  options: {offsetUnit?: PatchOffsetUnit; maxOutputChars?: number} = {},
): {
  segments: RedlineSegment[];
  afterText: string;
  appliedCount: number;
  warnings: string[];
  outcomes: OffsetPatchOutcome[];
} {
  const defaultUnit = options.offsetUnit ?? 'utf16';
  const maxOutputChars = clampBoundedInt(
    options.maxOutputChars,
    Math.max(DEFAULT_MAX_INPUT_CHARS_PER_BLOCK, beforeText.length),
    Math.max(256, beforeText.length),
  );
  const cpMap = buildCodePointToUtf16Map(beforeText);
  const warnings: string[] = [];
  const outcomes: OffsetPatchOutcome[] = patches.map(patch => ({patch, applied: false, note: ''}));

  const indexed = patches.map((patch, idx) => {
    const validObj = Boolean(patch && typeof patch === 'object');
    const rawStart = validObj ? (patch.start_offset ?? patch.start ?? -1) : -1;
    const rawEnd = validObj ? (patch.end_offset ?? patch.end ?? -1) : -1;
    const unitRaw = validObj ? (patch.offset_unit ?? defaultUnit) : defaultUnit;
    const unitSupported = typeof unitRaw === 'string' && VALID_OFFSET_UNITS.has(unitRaw);
    let start = rawStart;
    let end = rawEnd;
    let unitValid = validObj && unitSupported && Number.isSafeInteger(rawStart) && Number.isSafeInteger(rawEnd) && rawStart >= 0 && rawStart <= rawEnd;
    if (unitValid && unitRaw === 'codepoints' && cpMap !== null) {
      if (rawEnd >= cpMap.length) {
        unitValid = false;
      } else {
        start = cpMap[rawStart];
        end = cpMap[rawEnd];
      }
    }
    return {patch, validObj, idx, rawStart, rawEnd, start, end, unitRaw, unitSupported, unitValid};
  });

  indexed.sort((a, b) => {
    if (a.start !== b.start) return a.start - b.start;
    if (a.end !== b.end) return a.end - b.end;
    return a.idx - b.idx;
  });

  const segments: RedlineSegment[] = [];
  let cursor = 0;
  let afterText = '';
  let appliedCount = 0;

  for (const {patch, validObj, idx, rawStart, rawEnd, start, end, unitRaw, unitSupported, unitValid} of indexed) {
    if (!validObj) {
      const note = 'Skipped malformed offset patch entry';
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    // F1: Refuse any patch explicitly marked as ancestral or unscoped.
    const patchScope = safeString(patch.scope_source, '');
    if (INEXACT_SCOPE_SOURCES.has(patchScope)) {
      const note = `Refused offset patch [${rawStart}, ${rawEnd}] with inexact scope_source "${patchScope}"`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    // F4: Fail closed on unrecognized runtime offset_unit values.
    if (!unitSupported) {
      const note = `Skipped offset patch [${rawStart}, ${rawEnd}] with unsupported offset_unit "${safeString(unitRaw, 'invalid')}"`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    const valid = unitValid
      && Number.isSafeInteger(start)
      && Number.isSafeInteger(end)
      && start >= 0
      && end <= beforeText.length
      && start <= end;
    if (!valid) {
      const note = `Skipped out-of-bounds offset patch [${rawStart}, ${rawEnd}] for body length ${beforeText.length}`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    if (isSurrogatePairMiddle(beforeText, start) || isSurrogatePairMiddle(beforeText, end)) {
      const note = `Skipped offset patch [${rawStart}, ${rawEnd}] bisecting a UTF-16 surrogate pair`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    if (start < cursor) {
      const note = `Skipped overlapping offset patch [${rawStart}, ${rawEnd}] starting before cursor ${cursor}`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    const deletedActual = beforeText.slice(start, end);
    if (typeof patch.deleted === 'string' && patch.deleted.length > 0 && patch.deleted !== deletedActual) {
      const note = `Skipped mismatched offset patch [${rawStart}, ${rawEnd}]: expected deleted text did not match body slice`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    const inserted = typeof patch.inserted === 'string' ? patch.inserted : '';
    const projectedLen = afterText.length + (start - cursor) + inserted.length + (beforeText.length - end);
    if (projectedLen > maxOutputChars) {
      const note = `Skipped offset patch [${rawStart}, ${rawEnd}] whose inserted text exceeds bounded output budget (${maxOutputChars} chars)`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    if (start > cursor) {
      const unchanged = beforeText.slice(cursor, start);
      segments.push({kind: 'equal', text: unchanged, startOffset: cursor, endOffset: start});
      afterText += unchanged;
    }
    if (deletedActual.length > 0) {
      segments.push({kind: 'del', text: deletedActual, startOffset: start, endOffset: end});
    }
    if (inserted.length > 0) {
      segments.push({kind: 'ins', text: inserted, startOffset: start, endOffset: end});
      afterText += inserted;
    }
    cursor = end;
    appliedCount += 1;
    outcomes[idx] = {patch, applied: true, note: ''};
  }

  if (cursor < beforeText.length) {
    const tail = beforeText.slice(cursor);
    segments.push({kind: 'equal', text: tail, startOffset: cursor, endOffset: beforeText.length});
    afterText += tail;
  }

  return {segments: mergeAdjacentSegments(segments), afterText, appliedCount, warnings, outcomes};
}

function mergeAdjacentSegments(segments: readonly RedlineSegment[]): RedlineSegment[] {
  const merged: RedlineSegment[] = [];
  for (const seg of segments) {
    if (!seg.text) continue;
    const prev = merged[merged.length - 1];
    if (prev && prev.kind === seg.kind) {
      prev.text += seg.text;
      if (seg.endOffset !== undefined) prev.endOffset = seg.endOffset;
    } else {
      merged.push({...seg});
    }
  }
  return merged;
}

function tokenizeForDiff(text: string): string[] {
  return text.match(/\s+|\S+/g) ?? [];
}

/**
 * Compute a bounded token-level redline diff between `beforeText` and `afterText`.
 * Enforces `maxTokens` so huge sections never cause quadratic memory blowup,
 * falling back cleanly to a whole-block replacement pair with a notice.
 */
export function diffRedlineTokens(
  beforeText: string,
  afterText: string,
  maxTokens: number = DEFAULT_MAX_DIFF_TOKENS,
): {segments: RedlineSegment[]; fallbackUsed: boolean} {
  if (beforeText === afterText) {
    return {
      segments: beforeText ? [{kind: 'equal', text: beforeText, startOffset: 0, endOffset: beforeText.length}] : [],
      fallbackUsed: false,
    };
  }
  const a = tokenizeForDiff(beforeText);
  const b = tokenizeForDiff(afterText);

  // Strip common prefix and suffix before running DP to keep the core table tiny.
  let prefix = 0;
  const minLen = Math.min(a.length, b.length);
  while (prefix < minLen && a[prefix] === b[prefix]) prefix += 1;

  let suffix = 0;
  while (
    suffix < minLen - prefix
    && a[a.length - 1 - suffix] === b[b.length - 1 - suffix]
  ) {
    suffix += 1;
  }

  const midA = a.slice(prefix, a.length - suffix);
  const midB = b.slice(prefix, b.length - suffix);

  const prefixText = a.slice(0, prefix).join('');
  const suffixText = suffix > 0 ? a.slice(a.length - suffix).join('') : '';

  if (midA.length + midB.length > maxTokens || midA.length * midB.length > 250_000) {
    const segments: RedlineSegment[] = [];
    if (prefixText) segments.push({kind: 'equal', text: prefixText});
    const delText = midA.join('');
    const insText = midB.join('');
    if (delText) segments.push({kind: 'del', text: delText});
    if (insText) segments.push({kind: 'ins', text: insText});
    if (suffixText) segments.push({kind: 'equal', text: suffixText});
    return {segments: mergeAdjacentSegments(segments), fallbackUsed: true};
  }

  const m = midA.length;
  const n = midB.length;
  const width = n + 1;
  const dp = new Int32Array((m + 1) * width);
  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      if (midA[i] === midB[j]) {
        dp[i * width + j] = dp[(i + 1) * width + (j + 1)] + 1;
      } else {
        const down = dp[(i + 1) * width + j];
        const right = dp[i * width + (j + 1)];
        dp[i * width + j] = down >= right ? down : right;
      }
    }
  }

  const segments: RedlineSegment[] = [];
  if (prefixText) segments.push({kind: 'equal', text: prefixText});
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (midA[i] === midB[j]) {
      segments.push({kind: 'equal', text: midA[i]});
      i += 1;
      j += 1;
    } else if (dp[(i + 1) * width + j] >= dp[i * width + (j + 1)]) {
      segments.push({kind: 'del', text: midA[i]});
      i += 1;
    } else {
      segments.push({kind: 'ins', text: midB[j]});
      j += 1;
    }
  }
  while (i < m) {
    segments.push({kind: 'del', text: midA[i]});
    i += 1;
  }
  while (j < n) {
    segments.push({kind: 'ins', text: midB[j]});
    j += 1;
  }
  if (suffixText) segments.push({kind: 'equal', text: suffixText});

  return {segments: mergeAdjacentSegments(segments), fallbackUsed: false};
}

function safeString(value: unknown, fallback: string = ''): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  if (typeof value === 'boolean') return String(value);
  return fallback;
}

function applyOneClientOp(
  op: AmendmentOpInput,
  body: string,
  blockTarget: string,
  bodyIsExact: boolean,
): {body: string; applied: boolean; scopeSource: ScopeSource; note: string} {
  if (!op || typeof op !== 'object') {
    return {
      body,
      applied: false,
      scopeSource: 'unscoped',
      note: 'refused malformed non-object amendment operation',
    };
  }
  const kind = safeString(op.kind ?? op.op, 'unknown');
  // Inherit blockTarget ONLY when op.target is omitted (undefined/null); refuse explicit non-string targets.
  if (op.target !== undefined && op.target !== null && typeof op.target !== 'string') {
    return {
      body,
      applied: false,
      scopeSource: 'unscoped',
      note: `operation declared invalid non-string target — refusing to apply ${kind} against ${blockTarget}`,
    };
  }
  const opTarget = typeof op.target === 'string' && op.target.trim() ? op.target : blockTarget;
  if (!bodyIsExact) {
    return {
      body,
      applied: false,
      scopeSource: 'ancestor',
      note: `corpus has no exact row for ${blockTarget} — refusing to apply ${kind} against an undelimited ancestor`,
    };
  }
  const declaredOpScope = safeString(op.scope_source, '');
  if (INEXACT_SCOPE_SOURCES.has(declaredOpScope)) {
    return {
      body,
      applied: false,
      scopeSource: declaredOpScope,
      note: `operation declared inexact scope "${declaredOpScope}" for ${opTarget} — refusing to apply ${kind} against an inexact body`,
    };
  }
  const narrowedUnscoped = opTarget !== blockTarget;
  const scopeSource: ScopeSource = declaredOpScope || (narrowedUnscoped ? 'unscoped' : 'block');

  if (narrowedUnscoped) {
    return {
      body,
      applied: false,
      scopeSource: 'unscoped',
      note: `couldn't isolate ${opTarget} within ${blockTarget} — refusing to apply ${kind} against surrounding text`,
    };
  }

  if (kind === 'strike-insert' || kind === 'strike') {
    if (op.needle !== undefined && op.needle !== null && typeof op.needle !== 'string') {
      return {body, applied: false, scopeSource, note: 'refused strike operation with malformed non-string needle'};
    }
    if (kind === 'strike-insert' && op.payload !== undefined && op.payload !== null && typeof op.payload !== 'string') {
      return {body, applied: false, scopeSource, note: 'refused strike-insert operation with malformed non-string payload'};
    }
    const needle = safeString(op.needle, '');
    if (needle.length > DEFAULT_MAX_NEEDLE_CHARS) {
      return {body, applied: false, scopeSource, note: `needle exceeded bounded search limit (${DEFAULT_MAX_NEEDLE_CHARS} chars)`};
    }
    if (hasLoneSurrogate(needle)) {
      return {body, applied: false, scopeSource, note: 'refused needle containing an unpaired UTF-16 surrogate'};
    }
    const payload = kind === 'strike-insert' ? safeString(op.payload, '') : '';
    const shown = sliceUtf16Safe(normalizeWhitespace(needle), 60);
    if (op.at_end) {
      const trailing = replaceTrailing(body, needle, payload);
      if (trailing.ok) {
        return {body: trailing.text, applied: true, scopeSource, note: ''};
      }
      return {body, applied: false, scopeSource, note: `needle not found at end of ${opTarget}: "${shown}"`};
    }
    const spans = findNormalizedSpans(body, needle, true);
    if (spans.length === 0) {
      return {body, applied: false, scopeSource, note: `needle not found: "${shown}"`};
    }
    if (spans.length > 1 && isAmbiguousNeedle(needle)) {
      return {
        body,
        applied: false,
        scopeSource,
        note: `ambiguous needle "${shown}": ${spans.length} matches in ${opTarget} without narrowing`,
      };
    }
    const [start, end] = spans[0];
    return {body: body.slice(0, start) + payload + body.slice(end), applied: true, scopeSource, note: ''};
  }

  if (kind === 'add-end') {
    if (op.payload !== undefined && op.payload !== null && typeof op.payload !== 'string') {
      return {body, applied: false, scopeSource, note: 'refused add-end operation with malformed non-string payload'};
    }
    const payload = safeString(op.payload, '');
    return {body: `${body.trimEnd()}\n\n${payload}`, applied: true, scopeSource, note: ''};
  }

  if (kind === 'insert-after') {
    if (op.anchor !== undefined && op.anchor !== null && typeof op.anchor !== 'string') {
      return {body, applied: false, scopeSource, note: 'refused insert-after operation with malformed non-string anchor'};
    }
    if (op.payload !== undefined && op.payload !== null && typeof op.payload !== 'string') {
      return {body, applied: false, scopeSource, note: 'refused insert-after operation with malformed non-string payload'};
    }
    const anchor = safeString(op.anchor, '');
    if (anchor.length > DEFAULT_MAX_NEEDLE_CHARS) {
      return {body, applied: false, scopeSource, note: `insert-after anchor exceeded bounded search limit (${DEFAULT_MAX_NEEDLE_CHARS} chars)`};
    }
    if (hasLoneSurrogate(anchor)) {
      return {body, applied: false, scopeSource, note: 'refused insert-after anchor containing an unpaired UTF-16 surrogate'};
    }
    const payload = safeString(op.payload, '');
    const spans = findNormalizedSpans(body, anchor, true);
    const shown = sliceUtf16Safe(normalizeWhitespace(anchor), 60);
    if (spans.length === 0) {
      return {body, applied: false, scopeSource, note: `insert-after anchor not found: "${shown}"`};
    }
    if (spans.length > 1 && isAmbiguousNeedle(anchor)) {
      return {body, applied: false, scopeSource, note: `ambiguous insert-after anchor "${shown}": ${spans.length} matches`};
    }
    const [, end] = spans[0];
    const joiner = !payload || /^[,.;: \t\n)]/.test(payload) ? '' : ' ';
    return {body: body.slice(0, end) + joiner + payload + body.slice(end), applied: true, scopeSource, note: ''};
  }

  if (kind === 'amend-to-read') {
    if (op.payload !== undefined && op.payload !== null && typeof op.payload !== 'string') {
      return {body, applied: false, scopeSource, note: 'refused amend-to-read operation with malformed non-string payload'};
    }
    return {body: safeString(op.payload, ''), applied: true, scopeSource, note: ''};
  }

  if (kind === 'repeal') {
    return {body: '[REPEALED]', applied: true, scopeSource, note: ''};
  }

  if (kind === 'redesignate') {
    const to = safeString(op.redesignate_to, '');
    return {
      body,
      applied: false,
      scopeSource,
      note: `redesignate ${opTarget} → (${to}) — recognized but not applied`,
    };
  }

  return {body, applied: false, scopeSource, note: `unknown op kind: ${kind}`};
}

function inferTargetKind(target: string, explicit?: TargetKind): TargetKind {
  if (explicit) return explicit;
  const lower = target.toLowerCase();
  if (lower.startsWith('act_relative:')) return 'act_relative';
  if (lower.startsWith('wholeact:')) return 'whole_act';
  if (lower.startsWith('unresolved:') || lower.startsWith('unscoped:')) return 'unresolved';
  if (lower.startsWith('dccode:') || lower.startsWith('houserule') || lower.startsWith('houseres') || lower.startsWith('publiclaw:')) {
    return 'non_usc';
  }
  if (/^\d+\s+usc\s+\S+.*\bnote\b/i.test(target)) return 'usc_note';
  if (/^\d+\s+usc\s+/i.test(target)) return 'usc';
  return 'unresolved';
}

function classifyScopeReliability(sources: readonly ScopeSource[]): ScopeReliability {
  const nonEmpty = sources.filter(Boolean);
  if (nonEmpty.length === 0) return 'unknown';
  if (nonEmpty.some(s => s === 'ancestor' || s === 'unscoped')) return 'unscoped';
  if (nonEmpty.some(s => s === 'sliced')) return 'heuristic';
  if (nonEmpty.every(s => s === 'corpus' || s === 'block' || s === 'exact')) return 'verified';
  return 'unknown';
}

function clampSegments(
  segments: readonly RedlineSegment[],
  maxChars: number,
): {segments: RedlineSegment[]; truncated: boolean; omittedChars: number} {
  const total = segments.reduce((sum, s) => sum + s.text.length, 0);
  if (total <= maxChars) {
    return {segments: [...segments], truncated: false, omittedChars: 0};
  }
  const out: RedlineSegment[] = [];
  let remaining = maxChars;
  let emitted = 0;
  for (const seg of segments) {
    if (remaining <= 0) break;
    if (seg.text.length <= remaining) {
      out.push(seg);
      remaining -= seg.text.length;
      emitted += seg.text.length;
    } else {
      const clipped = sliceUtf16Safe(seg.text, remaining);
      if (clipped.length > 0) {
        out.push({...seg, text: clipped});
        emitted += clipped.length;
      }
      remaining = 0;
    }
  }
  return {segments: out, truncated: true, omittedChars: Math.max(0, total - emitted)};
}

const DEFAULT_MAX_EFFECTIVE_DATE_CHARS = 64;

function clampLabel(raw: unknown, fallback: string = '', maxChars: number = DEFAULT_MAX_LABEL_CHARS): string {
  const clean = safeString(raw, '').trim();
  const val = clean || fallback;
  return val.length > maxChars ? `${sliceUtf16Safe(val, maxChars)}…` : val;
}

function clampStringList(
  items: readonly unknown[],
  maxCount: number,
  maxItemChars: number = 400,
): {items: string[]; omitted: number} {
  const unique: string[] = [];
  const seen = new Set<string>();
  let omitted = 0;
  // Bound total raw entries inspected so adversarial arrays of identical duplicates stay O(1).
  const maxInspect = Math.max(maxCount * 8, 64);
  const scanLimit = Math.min(items.length, maxInspect);
  for (let i = 0; i < scanLimit; i += 1) {
    const raw = items[i];
    if (raw == null) continue;
    if (unique.length >= maxCount) {
      omitted += items.length - i;
      return {items: unique, omitted};
    }
    const rawStr = safeString(raw, '');
    if (!rawStr) continue;
    const clipped = rawStr.length > maxItemChars ? `${sliceUtf16Safe(rawStr, maxItemChars)}…` : rawStr;
    const clean = clipped.trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    unique.push(clean);
  }
  if (items.length > scanLimit) {
    omitted += items.length - scanLimit;
  }
  return {items: unique, omitted};
}

function buildOversizedDiffOmittedSegments(
  beforeText: string,
  afterText: string,
  options: Required<RedlineAdapterOptions>,
): {segments: RedlineSegment[]; omittedChars: number; note: string} {
  // F2: Never mark identical clipped prefixes as <del>/<ins> when skipping diff on oversized bodies.
  const excerpt = sliceUtf16Safe(beforeText, options.maxCharsPerBlock);
  const maxLen = Math.max(beforeText.length, afterText.length);
  return {
    segments: excerpt ? [{kind: 'equal', text: excerpt}] : [],
    omittedChars: Math.max(0, maxLen - excerpt.length),
    note: `Diff omitted (exceeds bounded preview budget of ${options.maxInputCharsPerBlock} chars); showing unmarked excerpt only.`,
  };
}

function normalizeEffectiveDate(
  dateStr?: string | null,
  obs?: EffectiveDateObservationInput | null,
): {effectiveDate: string | null; status: EffectiveDateStatus; hasEnactmentRelative: boolean} {
  if (obs && typeof obs === 'object') {
    const rawStatus = safeString(obs.status, 'none');
    const status: EffectiveDateStatus = (
      rawStatus === 'unambiguous'
      || rawStatus === 'multiple_dates'
      || rawStatus === 'mixed_enactment_relative'
    )
      ? rawStatus
      : 'none';
    const rawEff = typeof obs.effective_date === 'string' ? obs.effective_date.trim() : '';
    const effectiveDate = status === 'unambiguous' && rawEff
      ? clampLabel(rawEff, '', DEFAULT_MAX_EFFECTIVE_DATE_CHARS)
      : null;
    return {
      effectiveDate,
      status,
      hasEnactmentRelative: Boolean(obs.has_enactment_relative),
    };
  }
  if (typeof dateStr === 'string' && dateStr.trim()) {
    return {
      effectiveDate: clampLabel(dateStr.trim(), '', DEFAULT_MAX_EFFECTIVE_DATE_CHARS),
      status: 'unambiguous',
      hasEnactmentRelative: false,
    };
  }
  return {effectiveDate: null, status: 'none', hasEnactmentRelative: false};
}

function normalizeUnappliedEntry(entry: UnappliedEntryInput): {op: AmendmentOpInput; note: string} {
  if (Array.isArray(entry)) {
    const opObj = entry[0] && typeof entry[0] === 'object' ? entry[0] : {};
    return {op: opObj, note: safeString(entry[1], '')};
  }
  if (entry && typeof entry === 'object' && 'op' in entry && typeof entry.op === 'object' && entry.op !== null) {
    const rec = entry as {op: AmendmentOpInput; note?: string; reason?: string};
    return {op: rec.op, note: safeString(rec.note ?? rec.reason, '')};
  }
  const op = (entry && typeof entry === 'object' ? entry : {}) as AmendmentOpInput;
  return {op, note: safeString(op.note ?? op.reason, 'operation could not be applied')};
}

function adaptOneBlock(
  input: AmendmentBlockInput,
  options: Required<RedlineAdapterOptions>,
): BillRedlineBlock {
  const nested = input.block && typeof input.block === 'object' ? input.block : undefined;
  const target = clampLabel(input.target ?? nested?.target, 'unresolved');
  const targetKind = inferTargetKind(target, input.target_kind ?? nested?.target_kind);
  const targetSource = clampLabel(input.target_source ?? nested?.target_source, String(targetKind));
  const rawActName = input.act_name ?? nested?.act_name ?? null;
  const actName = rawActName ? clampLabel(rawActName) || null : null;
  const section = clampLabel(input.section ?? nested?.section, '');
  const isNonUscOrActRelative = targetKind !== 'usc'
    || NON_DIFFABLE_PREFIXES.some(prefix => target.toLowerCase().startsWith(prefix));

  // Bound incoming warnings & notes before full-array allocation.
  const nestedWarnSlice = Array.isArray(nested?.parse_warnings) ? nested.parse_warnings : [];
  const inputWarnSlice = Array.isArray(input.parse_warnings) ? input.parse_warnings : [];
  const initialWarnings = clampStringList(
    [...nestedWarnSlice.slice(0, options.maxNotesPerBlock + 1), ...inputWarnSlice.slice(0, options.maxNotesPerBlock + 1)],
    options.maxNotesPerBlock,
  );
  const extraInputWarnOmitted = Math.max(0, nestedWarnSlice.length - (options.maxNotesPerBlock + 1))
    + Math.max(0, inputWarnSlice.length - (options.maxNotesPerBlock + 1));
  const parseWarnings: string[] = [...initialWarnings.items];
  const hasAnyParseWarnings = parseWarnings.length > 0 || nestedWarnSlice.length > 0 || inputWarnSlice.length > 0;

  const inputNotesSlice = Array.isArray(input.notes) ? input.notes : [];
  const initialNotes = clampStringList(inputNotesSlice, options.maxNotesPerBlock);
  const notes: string[] = [...initialNotes.items];
  const rawText = safeString(input.raw ?? nested?.raw, '');
  const rawExcerpt = rawText.length > options.maxRawExcerptChars
    ? `${sliceUtf16Safe(rawText, options.maxRawExcerptChars)}…`
    : rawText;

  const eff = normalizeEffectiveDate(input.effective_date, input.effective_date_observation);

  const fullBeforeText = typeof input.before_text === 'string' ? input.before_text : null;
  let fullAfterText = typeof input.after_text === 'string' ? input.after_text : null;
  const blockScope = safeString(input.block_scope_source, '');
  // F1: Resolve BOTH boolean body_is_exact AND block_scope_source ('ancestor'|'unscoped') before applying edits.
  const bodyIsExact = input.body_is_exact !== false && !INEXACT_SCOPE_SOURCES.has(blockScope);

  const operations: RedlineOpSummary[] = [];
  const unappliedReasons: string[] = [];
  const scopeSources: ScopeSource[] = [];
  if (input.block_scope_source) scopeSources.push(input.block_scope_source);

  let appliedCount = 0;
  let unappliedCount = 0;
  let rawSegments: RedlineSegment[] = [];
  let inputBudgetExceeded = false;
  let diffOmitted = false;
  let extraOmittedChars = 0;

  const beforeExceedsBudget = fullBeforeText !== null && fullBeforeText.length > options.maxInputCharsPerBlock;
  const afterExceedsBudget = fullAfterText !== null && fullAfterText.length > options.maxInputCharsPerBlock;
  const beforeText = fullBeforeText !== null && fullBeforeText.length > options.maxCharsPerBlock
    ? sliceUtf16Safe(fullBeforeText, options.maxCharsPerBlock)
    : fullBeforeText;
  let afterText = fullAfterText !== null && fullAfterText.length > options.maxCharsPerBlock
    ? sliceUtf16Safe(fullAfterText, options.maxCharsPerBlock)
    : fullAfterText;

  const hasPrecomputedLists = Array.isArray(input.applied) || Array.isArray(input.unapplied);
  const rawOps = Array.isArray(input.operations)
    ? input.operations
    : (Array.isArray(nested?.operations) ? nested.operations : []);
  const totalRawOps = hasPrecomputedLists
    ? (input.applied?.length ?? 0) + (input.unapplied?.length ?? 0)
    : (Array.isArray(input.patches) && input.patches.length > 0 ? input.patches.length : rawOps.length);

  if (Array.isArray(input.patches) && input.patches.length > 0 && fullBeforeText !== null) {
    const boundedPatches = input.patches.slice(0, options.maxOpsPerBlock);
    if (!bodyIsExact) {
      // F1: Never apply offset patches against an undelimited ancestor or unscoped body.
      const refusalScope: ScopeSource = INEXACT_SCOPE_SOURCES.has(blockScope) ? blockScope : 'ancestor';
      scopeSources.push(refusalScope);
      const refusal = `corpus has no exact row for ${target} (scope="${refusalScope}") — refusing to apply offset patch against an inexact ancestor`;
      unappliedReasons.push(refusal);
      notes.push(refusal);
      for (const p of boundedPatches) {
        const patchObj = p && typeof p === 'object' ? p : null;
        unappliedCount += 1;
        operations.push({
          kind: safeString(patchObj?.kind, 'strike-insert'),
          target: clampLabel(patchObj?.target, target),
          scopeSource: refusalScope,
          applied: false,
          note: refusal,
        });
      }
      afterText = null;
    } else if (beforeExceedsBudget) {
      inputBudgetExceeded = true;
      diffOmitted = true;
      const omittedPreview = buildOversizedDiffOmittedSegments(fullBeforeText, fullBeforeText, options);
      extraOmittedChars = omittedPreview.omittedChars;
      notes.push(omittedPreview.note);
      unappliedReasons.push(omittedPreview.note);
      for (const p of boundedPatches) {
        const patchObj = p && typeof p === 'object' ? p : null;
        unappliedCount += 1;
        operations.push({
          kind: safeString(patchObj?.kind, 'strike-insert'),
          target: clampLabel(patchObj?.target, target),
          scopeSource: safeString(patchObj?.scope_source, 'block'),
          applied: false,
          note: omittedPreview.note,
        });
      }
      rawSegments = omittedPreview.segments;
      afterText = null;
    } else {
      const patched = applyOffsetPatches(fullBeforeText, boundedPatches, {
        offsetUnit: input.offset_unit,
        maxOutputChars: options.maxInputCharsPerBlock,
      });
      appliedCount = patched.appliedCount;
      unappliedCount = boundedPatches.length - patched.appliedCount;
      for (const warning of patched.warnings) {
        unappliedReasons.push(warning);
        notes.push(warning);
      }
      for (const outcome of patched.outcomes) {
        const p = outcome.patch && typeof outcome.patch === 'object' ? outcome.patch : null;
        const pScope = safeString(p?.scope_source, '');
        if (pScope) scopeSources.push(pScope);
        operations.push({
          kind: safeString(p?.kind, 'strike-insert'),
          target: clampLabel(p?.target, target),
          scopeSource: pScope || 'block',
          applied: outcome.applied,
          note: outcome.note,
        });
      }
      if (appliedCount > 0) {
        rawSegments = patched.segments;
        fullAfterText = patched.afterText;
        afterText = fullAfterText.length > options.maxCharsPerBlock
          ? sliceUtf16Safe(fullAfterText, options.maxCharsPerBlock)
          : fullAfterText;
      } else {
        rawSegments = [];
        afterText = null;
      }
    }
  } else if (Array.isArray(input.patches) && input.patches.length > 0 && fullBeforeText === null) {
    for (const p of input.patches.slice(0, options.maxOpsPerBlock)) {
      const patchObj = p && typeof p === 'object' ? p : null;
      const pScope = safeString(patchObj?.scope_source, '');
      if (pScope) scopeSources.push(pScope);
      unappliedCount += 1;
      const note = 'no corpus text available to apply offset patch against';
      unappliedReasons.push(note);
      operations.push({
        kind: safeString(patchObj?.kind, 'strike-insert'),
        target: clampLabel(patchObj?.target, target),
        scopeSource: pScope,
        applied: false,
        note,
      });
    }
  } else if (hasPrecomputedLists) {
    const appliedList = Array.isArray(input.applied) ? input.applied : [];
    const unappliedList = Array.isArray(input.unapplied) ? input.unapplied : [];
    appliedCount = appliedList.length;
    unappliedCount = unappliedList.length;

    for (const op of appliedList.slice(0, options.maxOpsPerBlock)) {
      const opObj = op && typeof op === 'object' ? op : null;
      const opScope = safeString(opObj?.scope_source, '');
      if (opScope) scopeSources.push(opScope);
      operations.push({
        kind: safeString(opObj?.kind ?? opObj?.op, 'unknown'),
        target: clampLabel(opObj?.target, target),
        scopeSource: opScope,
        applied: true,
        note: '',
      });
    }
    const remainingBudget = Math.max(0, options.maxOpsPerBlock - operations.length);
    for (const entry of unappliedList.slice(0, remainingBudget)) {
      const {op, note} = normalizeUnappliedEntry(entry);
      const opScope = safeString(op?.scope_source, '');
      if (opScope) scopeSources.push(opScope);
      if (note) unappliedReasons.push(note);
      operations.push({
        kind: safeString(op?.kind ?? op?.op, 'unknown'),
        target: clampLabel(op?.target, target),
        scopeSource: opScope,
        applied: false,
        note,
      });
    }
    if (fullBeforeText !== null && fullAfterText !== null) {
      if (beforeExceedsBudget || afterExceedsBudget) {
        inputBudgetExceeded = true;
        diffOmitted = true;
        const omittedPreview = buildOversizedDiffOmittedSegments(fullBeforeText, fullAfterText, options);
        extraOmittedChars = omittedPreview.omittedChars;
        notes.push(omittedPreview.note);
        rawSegments = omittedPreview.segments;
      } else {
        const diff = diffRedlineTokens(fullBeforeText, fullAfterText, options.maxDiffTokens);
        rawSegments = diff.segments;
        if (diff.fallbackUsed) {
          notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
        }
      }
    }
  } else if (fullBeforeText !== null && fullAfterText !== null) {
    if (beforeExceedsBudget || afterExceedsBudget) {
      inputBudgetExceeded = true;
      diffOmitted = true;
      const omittedPreview = buildOversizedDiffOmittedSegments(fullBeforeText, fullAfterText, options);
      extraOmittedChars = omittedPreview.omittedChars;
      notes.push(omittedPreview.note);
      rawSegments = omittedPreview.segments;
    } else {
      const diff = diffRedlineTokens(fullBeforeText, fullAfterText, options.maxDiffTokens);
      rawSegments = diff.segments;
      if (diff.fallbackUsed) {
        notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
      }
    }
    for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
      const opObj = op && typeof op === 'object' ? op : null;
      const opScope = safeString(opObj?.scope_source, '');
      if (opScope) scopeSources.push(opScope);
      const isApplied = Boolean(opObj) && opObj!.applied !== false;
      const opNote = safeString(opObj?.note ?? opObj?.reason, '');
      if (isApplied) appliedCount += 1;
      else {
        unappliedCount += 1;
        if (opNote) unappliedReasons.push(opNote);
      }
      operations.push({
        kind: safeString(opObj?.kind ?? opObj?.op, 'unknown'),
        target: clampLabel(opObj?.target, target),
        scopeSource: opScope,
        applied: isApplied,
        note: opNote,
      });
    }
    if (rawOps.length === 0 && fullBeforeText !== fullAfterText) {
      appliedCount = 1;
    }
  } else if (fullBeforeText !== null && rawOps.length > 0) {
    if (beforeExceedsBudget) {
      inputBudgetExceeded = true;
      diffOmitted = true;
      const omittedPreview = buildOversizedDiffOmittedSegments(fullBeforeText, fullBeforeText, options);
      extraOmittedChars = omittedPreview.omittedChars;
      notes.push(omittedPreview.note);
      unappliedReasons.push(omittedPreview.note);
      for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
        const opObj = op && typeof op === 'object' ? op : null;
        unappliedCount += 1;
        operations.push({
          kind: safeString(opObj?.kind ?? opObj?.op, 'unknown'),
          target: clampLabel(opObj?.target, target),
          scopeSource: safeString(opObj?.scope_source, ''),
          applied: false,
          note: omittedPreview.note,
        });
      }
      rawSegments = omittedPreview.segments;
      afterText = null;
    } else {
      let current = fullBeforeText;
      for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
        if (!op || typeof op !== 'object') {
          const note = 'refused malformed non-object amendment operation';
          unappliedCount += 1;
          unappliedReasons.push(note);
          notes.push(note);
          operations.push({
            kind: 'unknown',
            target,
            scopeSource: 'unscoped',
            applied: false,
            note,
          });
          continue;
        }
        const payloadLen = typeof op.payload === 'string' ? op.payload.length : 0;
        if (current.length + payloadLen > options.maxInputCharsPerBlock) {
          const note = `Skipped operation that would exceed bounded redline budget (${options.maxInputCharsPerBlock} chars).`;
          unappliedCount += 1;
          unappliedReasons.push(note);
          notes.push(note);
          operations.push({
            kind: safeString(op.kind ?? op.op, 'unknown'),
            target: clampLabel(op.target, target),
            scopeSource: safeString(op.scope_source, ''),
            applied: false,
            note,
          });
          continue;
        }
        const res = applyOneClientOp(op, current, target, bodyIsExact);
        if (res.scopeSource) scopeSources.push(res.scopeSource);
        if (res.applied) {
          current = res.body;
          appliedCount += 1;
        } else {
          unappliedCount += 1;
          if (res.note) {
            unappliedReasons.push(res.note);
            notes.push(res.note);
          }
        }
        operations.push({
          kind: safeString(op.kind ?? op.op, 'unknown'),
          target: clampLabel(op.target, target),
          scopeSource: res.scopeSource,
          applied: res.applied,
          note: res.note,
        });
      }
      fullAfterText = current;
      afterText = current.length > options.maxCharsPerBlock
        ? sliceUtf16Safe(current, options.maxCharsPerBlock)
        : current;
      const diff = diffRedlineTokens(fullBeforeText, current, options.maxDiffTokens);
      rawSegments = diff.segments;
      if (diff.fallbackUsed) {
        notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
      }
    }
  } else {
    for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
      const opObj = op && typeof op === 'object' ? op : null;
      const opScope = safeString(opObj?.scope_source, '');
      if (opScope) scopeSources.push(opScope);
      unappliedCount += 1;
      operations.push({
        kind: safeString(opObj?.kind ?? opObj?.op, 'unknown'),
        target: clampLabel(opObj?.target, target),
        scopeSource: opScope,
        applied: false,
        note: safeString(opObj?.note ?? opObj?.reason, 'no corpus text available to diff against'),
      });
    }
  }

  const omittedOpsCount = Math.max(0, totalRawOps - options.maxOpsPerBlock);
  if (omittedOpsCount > 0) {
    notes.push(`Showing first ${options.maxOpsPerBlock} of ${totalRawOps} operations in this block.`);
  }

  const clamped = clampSegments(rawSegments, options.maxCharsPerBlock);
  const scopeReliability = classifyScopeReliability(scopeSources);

  const boundedWarnings = clampStringList(parseWarnings, options.maxNotesPerBlock);
  const boundedReasons = clampStringList(unappliedReasons, options.maxNotesPerBlock);
  const boundedNotes = clampStringList(notes, options.maxNotesPerBlock);
  const omittedReviewNotes =
    initialWarnings.omitted + extraInputWarnOmitted + initialNotes.omitted
    + boundedWarnings.omitted + boundedReasons.omitted + boundedNotes.omitted;
  const finalNotes = omittedReviewNotes > 0
    ? [...boundedNotes.items.slice(0, Math.max(0, options.maxNotesPerBlock - 1)), `${omittedReviewNotes} additional review note(s) omitted for bounded preview.`]
    : boundedNotes.items;

  let status: RedlineBlockStatus;
  if (isNonUscOrActRelative && fullBeforeText === null) {
    status = 'non_diffable';
  } else if (appliedCount > 0 && unappliedCount === 0 && !hasAnyParseWarnings && !inputBudgetExceeded) {
    status = 'applied';
  } else if (appliedCount > 0) {
    status = 'partial';
  } else if (hasAnyParseWarnings) {
    status = 'parse_warning';
  } else {
    status = 'unapplied';
  }

  return {
    target,
    targetKind,
    targetSource,
    actName,
    section,
    status,
    scopeReliability,
    isNonUscOrActRelative,
    segments: clamped.segments,
    beforeText,
    afterText,
    truncated: clamped.truncated || inputBudgetExceeded,
    diffOmitted,
    omittedChars: clamped.omittedChars + extraOmittedChars,
    appliedCount,
    unappliedCount,
    operations,
    omittedOpsCount,
    unappliedReasons: boundedReasons.items,
    parseWarnings: boundedWarnings.items,
    notes: finalNotes,
    effectiveDate: eff.effectiveDate,
    effectiveDateStatus: eff.status,
    hasEnactmentRelativeDate: eff.hasEnactmentRelative,
    rawExcerpt,
  };
}

function isBlockArray(value: BillRedlinePayloadInput): value is readonly AmendmentBlockInput[] {
  return Array.isArray(value);
}

function clampBoundedInt(value: number | undefined, fallback: number, min: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback;
  return Math.max(min, Math.floor(value));
}

function resolveAdapterOptions(options: RedlineAdapterOptions = {}): Required<RedlineAdapterOptions> {
  const maxCharsPerBlock = clampBoundedInt(options.maxCharsPerBlock, DEFAULT_MAX_CHARS_PER_BLOCK, 256);
  const defaultInputCap = Math.max(DEFAULT_MAX_INPUT_CHARS_PER_BLOCK, maxCharsPerBlock);
  return {
    maxBlocks: clampBoundedInt(options.maxBlocks, DEFAULT_MAX_BLOCKS, 1),
    maxOpsPerBlock: clampBoundedInt(options.maxOpsPerBlock, DEFAULT_MAX_OPS_PER_BLOCK, 1),
    maxCharsPerBlock,
    maxInputCharsPerBlock: clampBoundedInt(options.maxInputCharsPerBlock, defaultInputCap, maxCharsPerBlock),
    maxDiffTokens: clampBoundedInt(options.maxDiffTokens, DEFAULT_MAX_DIFF_TOKENS, 64),
    maxRawExcerptChars: clampBoundedInt(options.maxRawExcerptChars, DEFAULT_MAX_RAW_EXCERPT_CHARS, 80),
    maxNotesPerBlock: clampBoundedInt(options.maxNotesPerBlock, DEFAULT_MAX_NOTES_PER_BLOCK, 1),
  };
}

function collectBoundedObjects<T>(raw: readonly unknown[], maxItems: number): {items: T[]; totalValid: number; exact: boolean} {
  const items: T[] = [];
  const maxInspect = Math.max(maxItems * 8, 128);
  const scanLimit = Math.min(raw.length, maxInspect);
  let validCount = 0;
  for (let i = 0; i < scanLimit; i += 1) {
    const entry = raw[i];
    if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
      validCount += 1;
      if (items.length < maxItems) {
        items.push(entry as T);
      }
    }
  }
  return {items, totalValid: validCount, exact: scanLimit === raw.length};
}

/**
 * Enforce block, segment, text, and note bounds on an already-constructed
 * `BillRedlinePreviewModel` so untrusted prebuilt models cannot bypass bounds
 * at the `<BillRedlinePreview />` component boundary.
 */
export function boundBillRedlinePreviewModel(
  model: BillRedlinePreviewModel,
  options: RedlineAdapterOptions = {},
): BillRedlinePreviewModel {
  const resolved = resolveAdapterOptions(options);
  const rawBlocks = Array.isArray(model.blocks) ? model.blocks : [];
  const {items: selectedRawBlocks, totalValid, exact} = collectBoundedObjects<BillRedlineBlock>(rawBlocks, resolved.maxBlocks);
  const totalBlocksExact = exact && model.totalBlocksExact !== false;
  const totalBlocks = totalBlocksExact && Number.isSafeInteger(model.totalBlocks) && model.totalBlocks >= totalValid
    ? model.totalBlocks
    : totalValid;
  const boundedBlocks: BillRedlineBlock[] = selectedRawBlocks.map(block => {
    const rawSegs: RedlineSegment[] = [];
    let segCharsSeen = 0;
    let segBudgetClipped = false;
    if (Array.isArray(block.segments)) {
      const segLimit = Math.min(block.segments.length, DEFAULT_MAX_PREBUILT_SEGMENTS);
      if (block.segments.length > DEFAULT_MAX_PREBUILT_SEGMENTS) segBudgetClipped = true;
      for (let i = 0; i < segLimit; i += 1) {
        const s = block.segments[i];
        if (!s || typeof s !== 'object' || typeof s.text !== 'string') continue;
        if (s.kind !== 'equal' && s.kind !== 'del' && s.kind !== 'ins') continue;
        rawSegs.push({kind: s.kind, text: s.text, startOffset: s.startOffset, endOffset: s.endOffset});
        segCharsSeen += s.text.length;
        if (segCharsSeen > resolved.maxCharsPerBlock) {
          if (i + 1 < block.segments.length) segBudgetClipped = true;
          break;
        }
      }
    }
    const clamped = clampSegments(rawSegs, resolved.maxCharsPerBlock);
    const boundedWarnings = clampStringList(Array.isArray(block.parseWarnings) ? block.parseWarnings : [], resolved.maxNotesPerBlock);
    const boundedReasons = clampStringList(Array.isArray(block.unappliedReasons) ? block.unappliedReasons : [], resolved.maxNotesPerBlock);
    const boundedNotes = clampStringList(Array.isArray(block.notes) ? block.notes : [], resolved.maxNotesPerBlock);
    const rawText = typeof block.rawExcerpt === 'string' ? block.rawExcerpt : '';
    const rawExcerpt = rawText.length > resolved.maxRawExcerptChars
      ? `${sliceUtf16Safe(rawText, resolved.maxRawExcerptChars)}…`
      : rawText;
    const eff = normalizeEffectiveDate(null, {
      effective_date: block.effectiveDate,
      status: block.effectiveDateStatus,
      has_enactment_relative: block.hasEnactmentRelativeDate,
    });
    const safeStatus: RedlineBlockStatus = (
      block.status === 'applied'
      || block.status === 'partial'
      || block.status === 'unapplied'
      || block.status === 'non_diffable'
      || block.status === 'parse_warning'
    ) ? block.status : 'unapplied';
    const safeScope: ScopeReliability = (
      block.scopeReliability === 'verified'
      || block.scopeReliability === 'heuristic'
      || block.scopeReliability === 'unscoped'
    ) ? block.scopeReliability : 'unknown';
    const omittedCharsExact = !segBudgetClipped && block.omittedCharsExact !== false;
    return {
      ...block,
      target: clampLabel(block.target, 'unresolved'),
      targetSource: clampLabel(block.targetSource, ''),
      actName: block.actName ? clampLabel(block.actName) || null : null,
      section: clampLabel(block.section, ''),
      status: safeStatus,
      scopeReliability: safeScope,
      segments: clamped.segments,
      beforeText: typeof block.beforeText === 'string' ? sliceUtf16Safe(block.beforeText, resolved.maxCharsPerBlock) : null,
      afterText: typeof block.afterText === 'string' ? sliceUtf16Safe(block.afterText, resolved.maxCharsPerBlock) : null,
      truncated: Boolean(block.truncated) || clamped.truncated || segBudgetClipped,
      diffOmitted: Boolean(block.diffOmitted),
      omittedChars: omittedCharsExact
        ? (Number.isFinite(block.omittedChars) ? Math.max(0, Math.floor(block.omittedChars)) : 0) + clamped.omittedChars
        : 0,
      omittedCharsExact,
      operations: Array.isArray(block.operations) ? block.operations.slice(0, resolved.maxOpsPerBlock) : [],
      parseWarnings: boundedWarnings.items,
      unappliedReasons: boundedReasons.items,
      notes: boundedNotes.items,
      effectiveDate: eff.effectiveDate,
      effectiveDateStatus: eff.status,
      hasEnactmentRelativeDate: eff.hasEnactmentRelative,
      rawExcerpt,
    };
  });

  const topEff = normalizeEffectiveDate(null, {
    effective_date: model.effectiveDate,
    status: model.effectiveDateStatus,
    has_enactment_relative: model.hasEnactmentRelativeDate,
  });

  return {
    blocks: boundedBlocks,
    totalBlocks,
    totalBlocksExact,
    truncatedBlocks: totalBlocksExact
      ? Math.max(0, totalBlocks - boundedBlocks.length)
      : Math.max(1, totalValid - boundedBlocks.length),
    effectiveDate: topEff.effectiveDate,
    effectiveDateStatus: topEff.status,
    hasEnactmentRelativeDate: topEff.hasEnactmentRelative,
    summary: {
      applied: boundedBlocks.filter(b => b.status === 'applied').length,
      partial: boundedBlocks.filter(b => b.status === 'partial').length,
      unapplied: boundedBlocks.filter(b => b.status === 'unapplied' || b.status === 'parse_warning').length,
      nonDiffable: boundedBlocks.filter(b => b.status === 'non_diffable').length,
    },
  };
}

/**
 * Adapt a structured bill amendment-block payload (from `spicy-docs` or
 * compatible redline producers) into a bounded, honest UI preview model.
 */
export function adaptBillRedlinePreview(
  payload: BillRedlinePayloadInput | null | undefined,
  options: RedlineAdapterOptions = {},
): BillRedlinePreviewModel {
  const resolvedOptions = resolveAdapterOptions(options);

  if (!payload) {
    return {
      blocks: [],
      totalBlocks: 0,
      totalBlocksExact: true,
      truncatedBlocks: 0,
      effectiveDate: null,
      effectiveDateStatus: 'none',
      hasEnactmentRelativeDate: false,
      summary: {applied: 0, partial: 0, unapplied: 0, nonDiffable: 0},
    };
  }

  const rawBlocksRaw = isBlockArray(payload)
    ? payload
    : (payload.blocks ?? payload.applied_blocks ?? payload.amendment_blocks ?? []);
  const {items: bounded, totalValid, exact} = Array.isArray(rawBlocksRaw)
    ? collectBoundedObjects<AmendmentBlockInput>(rawBlocksRaw, resolvedOptions.maxBlocks)
    : {items: [], totalValid: 0, exact: true};

  const topEff = isBlockArray(payload)
    ? normalizeEffectiveDate(null, null)
    : normalizeEffectiveDate(payload.effective_date, payload.effective_date_observation);

  const blocks = bounded.map(item => adaptOneBlock(item, resolvedOptions));

  const summary = {
    applied: blocks.filter(b => b.status === 'applied').length,
    partial: blocks.filter(b => b.status === 'partial').length,
    unapplied: blocks.filter(b => b.status === 'unapplied' || b.status === 'parse_warning').length,
    nonDiffable: blocks.filter(b => b.status === 'non_diffable').length,
  };

  return {
    blocks,
    totalBlocks: totalValid,
    totalBlocksExact: exact,
    truncatedBlocks: exact
      ? Math.max(0, totalValid - blocks.length)
      : Math.max(1, totalValid - blocks.length),
    effectiveDate: topEff.effectiveDate,
    effectiveDateStatus: topEff.status,
    hasEnactmentRelativeDate: topEff.hasEnactmentRelative,
    summary,
  };
}

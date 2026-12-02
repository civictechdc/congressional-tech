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
  omittedChars: number;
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
export const SHORT_NEEDLE_MAX_CHARS = 12;

const SPECIFIC_NEEDLE_RE = /[0-9$%£€¥]/;
const NON_DIFFABLE_PREFIXES = ['act_relative:', 'dccode:', 'houserule', 'houseres', 'publiclaw:', 'wholeact:', 'unresolved:', 'unscoped:'];

export function normalizeWhitespace(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

export function isAmbiguousNeedle(needle: string): boolean {
  const norm = normalizeWhitespace(needle);
  return norm.length <= SHORT_NEEDLE_MAX_CHARS && !SPECIFIC_NEEDLE_RE.test(norm);
}

function isWordChar(ch: string): boolean {
  return /[\p{L}\p{N}_]/u.test(ch);
}

/**
 * Collapse whitespace runs in `haystack` into single spaces while retaining
 * `indexMap[i]` -> original UTF-16 offset in `haystack`.
 */
export function buildNormalizedIndex(haystack: string): {normalized: string; indexMap: number[]} {
  const chars: string[] = [];
  const indexMap: number[] = [];
  let prevWs = true;
  for (let i = 0; i < haystack.length; i += 1) {
    const ch = haystack[i];
    if (/\s/.test(ch)) {
      if (prevWs) continue;
      chars.push(' ');
      indexMap.push(i);
      prevWs = true;
    } else {
      chars.push(ch);
      indexMap.push(i);
      prevWs = false;
    }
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
 * (default), word-character ends refuse mid-word matches so striking `"and"`
 * never rewrites `"standard"`.
 */
export function findNormalizedSpans(
  haystack: string,
  needle: string,
  bounded: boolean = true,
): Array<[number, number]> {
  if (!needle) return [];
  const needleNorm = normalizeWhitespace(needle);
  if (!needleNorm) return [];
  const {normalized, indexMap} = buildNormalizedIndex(haystack);
  const width = needleNorm.length;
  const spans: Array<[number, number]> = [];
  let pos = normalized.indexOf(needleNorm);
  while (pos >= 0) {
    const stop = pos + width;
    let ok = true;
    if (bounded) {
      if (isWordChar(needleNorm[0]) && pos > 0 && isWordChar(normalized[pos - 1])) {
        ok = false;
      }
      if (ok && isWordChar(needleNorm[width - 1]) && stop < normalized.length && isWordChar(normalized[stop])) {
        ok = false;
      }
    }
    if (ok) {
      spans.push([indexMap[pos], indexMap[stop - 1] + 1]);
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
 * Validates coordinate unit (`utf16` or Python `codepoints`), refuses
 * surrogate-pair bisection (including zero-width insertions), and rejects
 * overlapping, inverted, negative, mismatched, or out-of-bounds patches
 * cleanly with explicit per-patch outcomes.
 */
export function applyOffsetPatches(
  beforeText: string,
  patches: readonly OffsetPatchInput[],
  options: {offsetUnit?: PatchOffsetUnit} = {},
): {
  segments: RedlineSegment[];
  afterText: string;
  appliedCount: number;
  warnings: string[];
  outcomes: OffsetPatchOutcome[];
} {
  const defaultUnit: PatchOffsetUnit = options.offsetUnit ?? 'utf16';
  const cpMap = buildCodePointToUtf16Map(beforeText);
  const warnings: string[] = [];
  const outcomes: OffsetPatchOutcome[] = patches.map(patch => ({patch, applied: false, note: ''}));

  const indexed = patches.map((patch, idx) => {
    const rawStart = patch.start_offset ?? patch.start ?? -1;
    const rawEnd = patch.end_offset ?? patch.end ?? -1;
    const unit: PatchOffsetUnit = patch.offset_unit ?? defaultUnit;
    let start = rawStart;
    let end = rawEnd;
    let unitValid = Number.isSafeInteger(rawStart) && Number.isSafeInteger(rawEnd) && rawStart >= 0 && rawStart <= rawEnd;
    if (unitValid && unit === 'codepoints' && cpMap !== null) {
      if (rawEnd >= cpMap.length) {
        unitValid = false;
      } else {
        start = cpMap[rawStart];
        end = cpMap[rawEnd];
      }
    }
    return {patch, idx, rawStart, rawEnd, start, end, unitValid};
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

  for (const {patch, idx, rawStart, rawEnd, start, end, unitValid} of indexed) {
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
    if (start > cursor) {
      const unchanged = beforeText.slice(cursor, start);
      segments.push({kind: 'equal', text: unchanged, startOffset: cursor, endOffset: start});
      afterText += unchanged;
    }
    if (deletedActual.length > 0) {
      segments.push({kind: 'del', text: deletedActual, startOffset: start, endOffset: end});
    }
    const inserted = typeof patch.inserted === 'string' ? patch.inserted : '';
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

function applyOneClientOp(
  op: AmendmentOpInput,
  body: string,
  blockTarget: string,
  bodyIsExact: boolean,
): {body: string; applied: boolean; scopeSource: ScopeSource; note: string} {
  const kind = String(op.kind ?? op.op ?? 'unknown');
  const opTarget = String(op.target ?? blockTarget);
  if (!bodyIsExact) {
    return {
      body,
      applied: false,
      scopeSource: 'ancestor',
      note: `corpus has no exact row for ${blockTarget} — refusing to apply ${kind} against an undelimited ancestor`,
    };
  }
  const narrowedUnscoped = opTarget !== blockTarget;
  const scopeSource: ScopeSource = op.scope_source || (narrowedUnscoped ? 'unscoped' : 'block');

  if (narrowedUnscoped) {
    return {
      body,
      applied: false,
      scopeSource: 'unscoped',
      note: `couldn't isolate ${opTarget} within ${blockTarget} — refusing to apply ${kind} against surrounding text`,
    };
  }

  if (kind === 'strike-insert' || kind === 'strike') {
    const needle = String(op.needle ?? '');
    const payload = kind === 'strike-insert' ? String(op.payload ?? '') : '';
    const shown = normalizeWhitespace(needle).slice(0, 60);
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
    const payload = String(op.payload ?? '');
    return {body: `${body.trimEnd()}\n\n${payload}`, applied: true, scopeSource, note: ''};
  }

  if (kind === 'insert-after') {
    const anchor = String(op.anchor ?? '');
    const payload = String(op.payload ?? '');
    const spans = findNormalizedSpans(body, anchor, true);
    const shown = normalizeWhitespace(anchor).slice(0, 60);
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
    return {body: String(op.payload ?? ''), applied: true, scopeSource, note: ''};
  }

  if (kind === 'repeal') {
    return {body: '[REPEALED]', applied: true, scopeSource, note: ''};
  }

  if (kind === 'redesignate') {
    const to = String(op.redesignate_to ?? '');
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

function clampStringList(
  items: readonly string[],
  maxCount: number,
  maxItemChars: number = 400,
): {items: string[]; omitted: number} {
  const unique: string[] = [];
  const seen = new Set<string>();
  let omitted = 0;
  for (const raw of items) {
    const clean = String(raw ?? '').trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    if (unique.length < maxCount) {
      unique.push(clean.length > maxItemChars ? `${sliceUtf16Safe(clean, maxItemChars)}…` : clean);
    } else {
      omitted += 1;
    }
  }
  return {items: unique, omitted};
}

function normalizeEffectiveDate(
  dateStr?: string | null,
  obs?: EffectiveDateObservationInput | null,
): {effectiveDate: string | null; status: EffectiveDateStatus; hasEnactmentRelative: boolean} {
  if (obs) {
    const rawStatus = String(obs.status ?? 'none');
    const status: EffectiveDateStatus = (
      rawStatus === 'unambiguous'
      || rawStatus === 'multiple_dates'
      || rawStatus === 'mixed_enactment_relative'
    )
      ? rawStatus
      : 'none';
    const effectiveDate = status === 'unambiguous' && typeof obs.effective_date === 'string' && obs.effective_date.trim()
      ? obs.effective_date.trim()
      : null;
    return {
      effectiveDate,
      status,
      hasEnactmentRelative: Boolean(obs.has_enactment_relative),
    };
  }
  if (typeof dateStr === 'string' && dateStr.trim()) {
    return {effectiveDate: dateStr.trim(), status: 'unambiguous', hasEnactmentRelative: false};
  }
  return {effectiveDate: null, status: 'none', hasEnactmentRelative: false};
}

function normalizeUnappliedEntry(entry: UnappliedEntryInput): {op: AmendmentOpInput; note: string} {
  if (Array.isArray(entry)) {
    return {op: entry[0] ?? {}, note: String(entry[1] ?? '')};
  }
  if ('op' in entry && typeof entry.op === 'object' && entry.op !== null) {
    const rec = entry as {op: AmendmentOpInput; note?: string; reason?: string};
    return {op: rec.op, note: String(rec.note ?? rec.reason ?? '')};
  }
  const op = entry as AmendmentOpInput;
  return {op, note: String(op.note ?? op.reason ?? 'operation could not be applied')};
}

function adaptOneBlock(
  input: AmendmentBlockInput,
  options: Required<RedlineAdapterOptions>,
): BillRedlineBlock {
  const nested = input.block;
  const target = String(input.target ?? nested?.target ?? 'unresolved').trim() || 'unresolved';
  const targetKind = inferTargetKind(target, input.target_kind ?? nested?.target_kind);
  const targetSource = String(input.target_source ?? nested?.target_source ?? targetKind);
  const actName = input.act_name ?? nested?.act_name ?? null;
  const section = String(input.section ?? nested?.section ?? '');
  const isNonUscOrActRelative = targetKind !== 'usc'
    || NON_DIFFABLE_PREFIXES.some(prefix => target.toLowerCase().startsWith(prefix));

  const parseWarnings = [
    ...(Array.isArray(nested?.parse_warnings) ? nested.parse_warnings : []),
    ...(Array.isArray(input.parse_warnings) ? input.parse_warnings : []),
  ].map(String).filter(Boolean);
  const notes = [...(Array.isArray(input.notes) ? input.notes : [])].map(String).filter(Boolean);
  const rawText = String(input.raw ?? nested?.raw ?? '');
  const rawExcerpt = rawText.length > options.maxRawExcerptChars
    ? `${sliceUtf16Safe(rawText, options.maxRawExcerptChars)}…`
    : rawText;

  const eff = normalizeEffectiveDate(input.effective_date, input.effective_date_observation);

  const fullBeforeText = typeof input.before_text === 'string' ? input.before_text : null;
  let fullAfterText = typeof input.after_text === 'string' ? input.after_text : null;
  const bodyIsExact = input.body_is_exact !== false;

  const operations: RedlineOpSummary[] = [];
  const unappliedReasons: string[] = [];
  const scopeSources: ScopeSource[] = [];
  if (input.block_scope_source) scopeSources.push(input.block_scope_source);

  let appliedCount = 0;
  let unappliedCount = 0;
  let rawSegments: RedlineSegment[] = [];
  let inputBudgetExceeded = false;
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
      // F1: Never apply offset patches against an undelimited ancestor body.
      scopeSources.push('ancestor');
      const refusal = `corpus has no exact row for ${target} — refusing to apply offset patch against an undelimited ancestor`;
      unappliedReasons.push(refusal);
      notes.push(refusal);
      for (const p of boundedPatches) {
        unappliedCount += 1;
        operations.push({
          kind: String(p.kind ?? 'strike-insert'),
          target: String(p.target ?? target),
          scopeSource: 'ancestor',
          applied: false,
          note: refusal,
        });
      }
      afterText = null;
    } else if (beforeExceedsBudget) {
      inputBudgetExceeded = true;
      extraOmittedChars = Math.max(0, fullBeforeText.length - options.maxCharsPerBlock);
      const refusal = `Input body (${fullBeforeText.length} chars) exceeded bounded redline budget (${options.maxInputCharsPerBlock} chars); offset patching omitted.`;
      notes.push(refusal);
      unappliedReasons.push(refusal);
      for (const p of boundedPatches) {
        unappliedCount += 1;
        operations.push({
          kind: String(p.kind ?? 'strike-insert'),
          target: String(p.target ?? target),
          scopeSource: p.scope_source ?? 'block',
          applied: false,
          note: refusal,
        });
      }
      rawSegments = [{kind: 'equal', text: sliceUtf16Safe(fullBeforeText, options.maxCharsPerBlock)}];
      afterText = null;
    } else {
      const patched = applyOffsetPatches(fullBeforeText, boundedPatches, {
        offsetUnit: input.offset_unit,
      });
      rawSegments = patched.segments;
      fullAfterText = patched.afterText;
      afterText = fullAfterText.length > options.maxCharsPerBlock
        ? sliceUtf16Safe(fullAfterText, options.maxCharsPerBlock)
        : fullAfterText;
      appliedCount = patched.appliedCount;
      unappliedCount = boundedPatches.length - patched.appliedCount;
      for (const warning of patched.warnings) {
        unappliedReasons.push(warning);
        notes.push(warning);
      }
      for (const outcome of patched.outcomes) {
        const p = outcome.patch;
        if (p.scope_source) scopeSources.push(p.scope_source);
        operations.push({
          kind: String(p.kind ?? 'strike-insert'),
          target: String(p.target ?? target),
          scopeSource: p.scope_source ?? 'block',
          applied: outcome.applied,
          note: outcome.note,
        });
      }
    }
  } else if (Array.isArray(input.patches) && input.patches.length > 0 && fullBeforeText === null) {
    for (const p of input.patches.slice(0, options.maxOpsPerBlock)) {
      if (p.scope_source) scopeSources.push(p.scope_source);
      unappliedCount += 1;
      const note = 'no corpus text available to apply offset patch against';
      unappliedReasons.push(note);
      operations.push({
        kind: String(p.kind ?? 'strike-insert'),
        target: String(p.target ?? target),
        scopeSource: p.scope_source ?? '',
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
      if (op.scope_source) scopeSources.push(op.scope_source);
      operations.push({
        kind: String(op.kind ?? op.op ?? 'unknown'),
        target: String(op.target ?? target),
        scopeSource: op.scope_source ?? '',
        applied: true,
        note: '',
      });
    }
    const remainingBudget = Math.max(0, options.maxOpsPerBlock - operations.length);
    for (const entry of unappliedList.slice(0, remainingBudget)) {
      const {op, note} = normalizeUnappliedEntry(entry);
      if (op.scope_source) scopeSources.push(op.scope_source);
      if (note) unappliedReasons.push(note);
      operations.push({
        kind: String(op.kind ?? op.op ?? 'unknown'),
        target: String(op.target ?? target),
        scopeSource: op.scope_source ?? '',
        applied: false,
        note,
      });
    }
    if (fullBeforeText !== null && fullAfterText !== null) {
      if (beforeExceedsBudget || afterExceedsBudget) {
        inputBudgetExceeded = true;
        extraOmittedChars = Math.max(
          0,
          Math.max(fullBeforeText.length, fullAfterText.length) - options.maxCharsPerBlock,
        );
        notes.push(
          `Redline body exceeded bounded preview input budget (${options.maxInputCharsPerBlock} chars); `
          + 'token diff skipped and excerpt truncated.',
        );
        const delSlice = sliceUtf16Safe(fullBeforeText, Math.floor(options.maxCharsPerBlock / 2));
        const insSlice = sliceUtf16Safe(fullAfterText, Math.floor(options.maxCharsPerBlock / 2));
        rawSegments = fullBeforeText === fullAfterText
          ? [{kind: 'equal', text: sliceUtf16Safe(fullBeforeText, options.maxCharsPerBlock)}]
          : [
              ...(delSlice ? [{kind: 'del' as const, text: delSlice}] : []),
              ...(insSlice ? [{kind: 'ins' as const, text: insSlice}] : []),
            ];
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
      extraOmittedChars = Math.max(
        0,
        Math.max(fullBeforeText.length, fullAfterText.length) - options.maxCharsPerBlock,
      );
      notes.push(
        `Redline body exceeded bounded preview input budget (${options.maxInputCharsPerBlock} chars); `
        + 'token diff skipped and excerpt truncated.',
      );
      const delSlice = sliceUtf16Safe(fullBeforeText, Math.floor(options.maxCharsPerBlock / 2));
      const insSlice = sliceUtf16Safe(fullAfterText, Math.floor(options.maxCharsPerBlock / 2));
      rawSegments = fullBeforeText === fullAfterText
        ? [{kind: 'equal', text: sliceUtf16Safe(fullBeforeText, options.maxCharsPerBlock)}]
        : [
            ...(delSlice ? [{kind: 'del' as const, text: delSlice}] : []),
            ...(insSlice ? [{kind: 'ins' as const, text: insSlice}] : []),
          ];
    } else {
      const diff = diffRedlineTokens(fullBeforeText, fullAfterText, options.maxDiffTokens);
      rawSegments = diff.segments;
      if (diff.fallbackUsed) {
        notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
      }
    }
    for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
      if (op.scope_source) scopeSources.push(op.scope_source);
      const isApplied = op.applied !== false;
      if (isApplied) appliedCount += 1;
      else {
        unappliedCount += 1;
        if (op.note || op.reason) unappliedReasons.push(String(op.note ?? op.reason));
      }
      operations.push({
        kind: String(op.kind ?? op.op ?? 'unknown'),
        target: String(op.target ?? target),
        scopeSource: op.scope_source ?? '',
        applied: isApplied,
        note: String(op.note ?? op.reason ?? ''),
      });
    }
    if (rawOps.length === 0 && fullBeforeText !== fullAfterText) {
      appliedCount = 1;
    }
  } else if (fullBeforeText !== null && rawOps.length > 0) {
    if (beforeExceedsBudget) {
      inputBudgetExceeded = true;
      extraOmittedChars = Math.max(0, fullBeforeText.length - options.maxCharsPerBlock);
      const refusal = `Input body (${fullBeforeText.length} chars) exceeded bounded redline budget (${options.maxInputCharsPerBlock} chars); client-side patching omitted.`;
      notes.push(refusal);
      unappliedReasons.push(refusal);
      for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
        unappliedCount += 1;
        operations.push({
          kind: String(op.kind ?? op.op ?? 'unknown'),
          target: String(op.target ?? target),
          scopeSource: op.scope_source ?? '',
          applied: false,
          note: refusal,
        });
      }
      rawSegments = [{kind: 'equal', text: sliceUtf16Safe(fullBeforeText, options.maxCharsPerBlock)}];
      afterText = null;
    } else {
      let current = fullBeforeText;
      for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
        const payloadLen = typeof op.payload === 'string' ? op.payload.length : 0;
        if (current.length + payloadLen > options.maxInputCharsPerBlock) {
          const note = `Skipped operation that would exceed bounded redline budget (${options.maxInputCharsPerBlock} chars).`;
          unappliedCount += 1;
          unappliedReasons.push(note);
          notes.push(note);
          operations.push({
            kind: String(op.kind ?? op.op ?? 'unknown'),
            target: String(op.target ?? target),
            scopeSource: op.scope_source ?? '',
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
          kind: String(op.kind ?? op.op ?? 'unknown'),
          target: String(op.target ?? target),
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
      if (op.scope_source) scopeSources.push(op.scope_source);
      unappliedCount += 1;
      operations.push({
        kind: String(op.kind ?? op.op ?? 'unknown'),
        target: String(op.target ?? target),
        scopeSource: op.scope_source ?? '',
        applied: false,
        note: String(op.note ?? op.reason ?? 'no corpus text available to diff against'),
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
  const omittedReviewNotes = boundedWarnings.omitted + boundedReasons.omitted + boundedNotes.omitted;
  const finalNotes = omittedReviewNotes > 0
    ? [...boundedNotes.items.slice(0, Math.max(0, options.maxNotesPerBlock - 1)), `${omittedReviewNotes} additional review note(s) omitted for bounded preview.`]
    : boundedNotes.items;

  let status: RedlineBlockStatus;
  if (isNonUscOrActRelative && fullBeforeText === null) {
    status = 'non_diffable';
  } else if (appliedCount > 0 && unappliedCount === 0 && parseWarnings.length === 0 && !inputBudgetExceeded) {
    status = 'applied';
  } else if (appliedCount > 0) {
    status = 'partial';
  } else if (parseWarnings.length > 0) {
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
  const totalBlocks = Number.isSafeInteger(model.totalBlocks) && model.totalBlocks >= rawBlocks.length
    ? model.totalBlocks
    : rawBlocks.length;
  const boundedBlocks: BillRedlineBlock[] = rawBlocks.slice(0, resolved.maxBlocks).map(block => {
    const rawSegs: RedlineSegment[] = Array.isArray(block.segments)
      ? block.segments
          .filter(s => s && typeof s.text === 'string' && (s.kind === 'equal' || s.kind === 'del' || s.kind === 'ins'))
          .map(s => ({kind: s.kind, text: s.text, startOffset: s.startOffset, endOffset: s.endOffset}))
      : [];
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
    return {
      ...block,
      segments: clamped.segments,
      beforeText: typeof block.beforeText === 'string' ? sliceUtf16Safe(block.beforeText, resolved.maxCharsPerBlock) : null,
      afterText: typeof block.afterText === 'string' ? sliceUtf16Safe(block.afterText, resolved.maxCharsPerBlock) : null,
      truncated: Boolean(block.truncated) || clamped.truncated,
      omittedChars: (Number.isFinite(block.omittedChars) ? Math.max(0, Math.floor(block.omittedChars)) : 0) + clamped.omittedChars,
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
    truncatedBlocks: Math.max(0, totalBlocks - boundedBlocks.length),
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
      truncatedBlocks: 0,
      effectiveDate: null,
      effectiveDateStatus: 'none',
      hasEnactmentRelativeDate: false,
      summary: {applied: 0, partial: 0, unapplied: 0, nonDiffable: 0},
    };
  }

  const rawBlocks: readonly AmendmentBlockInput[] = isBlockArray(payload)
    ? payload
    : (payload.blocks ?? payload.applied_blocks ?? payload.amendment_blocks ?? []);

  const topEff = isBlockArray(payload)
    ? normalizeEffectiveDate(null, null)
    : normalizeEffectiveDate(payload.effective_date, payload.effective_date_observation);

  const bounded = rawBlocks.slice(0, resolvedOptions.maxBlocks);
  const blocks = bounded.map(item => adaptOneBlock(item, resolvedOptions));

  const summary = {
    applied: blocks.filter(b => b.status === 'applied').length,
    partial: blocks.filter(b => b.status === 'partial').length,
    unapplied: blocks.filter(b => b.status === 'unapplied' || b.status === 'parse_warning').length,
    nonDiffable: blocks.filter(b => b.status === 'non_diffable').length,
  };

  return {
    blocks,
    totalBlocks: rawBlocks.length,
    truncatedBlocks: Math.max(0, rawBlocks.length - blocks.length),
    effectiveDate: topEff.effectiveDate,
    effectiveDateStatus: topEff.status,
    hasEnactmentRelativeDate: topEff.hasEnactmentRelative,
    summary,
  };
}

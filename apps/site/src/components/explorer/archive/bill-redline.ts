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

export type EffectiveDateStatus = 'unambiguous' | 'multiple_dates' | 'none';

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
  maxDiffTokens?: number;
  maxRawExcerptChars?: number;
}

export const DEFAULT_MAX_BLOCKS = 20;
export const DEFAULT_MAX_OPS_PER_BLOCK = 40;
export const DEFAULT_MAX_CHARS_PER_BLOCK = 16_000;
export const DEFAULT_MAX_DIFF_TOKENS = 2_000;
export const DEFAULT_MAX_RAW_EXCERPT_CHARS = 600;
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
  const needleNorm = normalizeWhitespace(needle);
  if (!needleNorm) return {text: haystack, ok: false};
  const stripped = haystack.trimEnd();
  if (!stripped.endsWith(needleNorm)) return {text: haystack, ok: false};
  const tail = haystack.slice(stripped.length);
  return {
    text: stripped.slice(0, stripped.length - needleNorm.length) + payload + tail,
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
 * Overlapping, inverted, negative, or out-of-bounds patches are rejected cleanly
 * with explicit per-patch outcomes and warnings rather than corrupting statutory text.
 */
export function applyOffsetPatches(
  beforeText: string,
  patches: readonly OffsetPatchInput[],
): {
  segments: RedlineSegment[];
  afterText: string;
  appliedCount: number;
  warnings: string[];
  outcomes: OffsetPatchOutcome[];
} {
  const warnings: string[] = [];
  const outcomes: OffsetPatchOutcome[] = patches.map(patch => ({patch, applied: false, note: ''}));
  const indexed = patches.map((patch, idx) => ({
    patch,
    idx,
    start: patch.start_offset ?? patch.start ?? -1,
    end: patch.end_offset ?? patch.end ?? -1,
  }));

  indexed.sort((a, b) => {
    if (a.start !== b.start) return a.start - b.start;
    if (a.end !== b.end) return a.end - b.end;
    return a.idx - b.idx;
  });

  const segments: RedlineSegment[] = [];
  let cursor = 0;
  let afterText = '';
  let appliedCount = 0;

  for (const {patch, idx, start, end} of indexed) {
    const valid = Number.isSafeInteger(start)
      && Number.isSafeInteger(end)
      && start >= 0
      && end <= beforeText.length
      && start <= end;
    if (!valid) {
      const note = `Skipped out-of-bounds offset patch [${start}, ${end}] for body length ${beforeText.length}`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    if (start < cursor) {
      const note = `Skipped overlapping offset patch [${start}, ${end}] starting before cursor ${cursor}`;
      warnings.push(note);
      outcomes[idx] = {patch, applied: false, note};
      continue;
    }
    const deletedActual = beforeText.slice(start, end);
    if (typeof patch.deleted === 'string' && patch.deleted.length > 0 && patch.deleted !== deletedActual) {
      const note = `Skipped mismatched offset patch [${start}, ${end}]: expected deleted text did not match body slice`;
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
  for (const seg of segments) {
    if (remaining <= 0) break;
    if (seg.text.length <= remaining) {
      out.push(seg);
      remaining -= seg.text.length;
    } else {
      out.push({...seg, text: seg.text.slice(0, remaining)});
      remaining = 0;
    }
  }
  return {segments: out, truncated: true, omittedChars: total - maxChars};
}

function normalizeEffectiveDate(
  dateStr?: string | null,
  obs?: EffectiveDateObservationInput | null,
): {effectiveDate: string | null; status: EffectiveDateStatus; hasEnactmentRelative: boolean} {
  if (obs) {
    const rawStatus = String(obs.status ?? 'none');
    const status: EffectiveDateStatus = rawStatus === 'unambiguous' || rawStatus === 'multiple_dates' ? rawStatus : 'none';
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
    ? `${rawText.slice(0, options.maxRawExcerptChars)}…`
    : rawText;

  const eff = normalizeEffectiveDate(input.effective_date, input.effective_date_observation);

  const beforeText = typeof input.before_text === 'string' ? input.before_text : null;
  let afterText = typeof input.after_text === 'string' ? input.after_text : null;
  const bodyIsExact = input.body_is_exact !== false;

  const operations: RedlineOpSummary[] = [];
  const unappliedReasons: string[] = [];
  const scopeSources: ScopeSource[] = [];
  if (input.block_scope_source) scopeSources.push(input.block_scope_source);

  let appliedCount = 0;
  let unappliedCount = 0;
  let rawSegments: RedlineSegment[] = [];

  const hasPrecomputedLists = Array.isArray(input.applied) || Array.isArray(input.unapplied);
  const rawOps = Array.isArray(input.operations)
    ? input.operations
    : (Array.isArray(nested?.operations) ? nested.operations : []);
  const totalRawOps = hasPrecomputedLists
    ? (input.applied?.length ?? 0) + (input.unapplied?.length ?? 0)
    : (Array.isArray(input.patches) && input.patches.length > 0 ? input.patches.length : rawOps.length);

  if (Array.isArray(input.patches) && input.patches.length > 0 && beforeText !== null) {
    const boundedPatches = input.patches.slice(0, options.maxOpsPerBlock);
    const patched = applyOffsetPatches(beforeText, boundedPatches);
    rawSegments = patched.segments;
    afterText = patched.afterText;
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
  } else if (Array.isArray(input.patches) && input.patches.length > 0 && beforeText === null) {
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
    if (beforeText !== null && afterText !== null) {
      const diff = diffRedlineTokens(beforeText, afterText, options.maxDiffTokens);
      rawSegments = diff.segments;
      if (diff.fallbackUsed) {
        notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
      }
    }
  } else if (beforeText !== null && afterText !== null) {
    const diff = diffRedlineTokens(beforeText, afterText, options.maxDiffTokens);
    rawSegments = diff.segments;
    if (diff.fallbackUsed) {
      notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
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
    if (rawOps.length === 0 && beforeText !== afterText) {
      appliedCount = 1;
    }
  } else if (beforeText !== null && rawOps.length > 0) {
    let current = beforeText;
    for (const op of rawOps.slice(0, options.maxOpsPerBlock)) {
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
    afterText = current;
    const diff = diffRedlineTokens(beforeText, afterText, options.maxDiffTokens);
    rawSegments = diff.segments;
    if (diff.fallbackUsed) {
      notes.push('Redline exceeded token diff budget; showing bounded block-level replacement.');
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

  let status: RedlineBlockStatus;
  if (isNonUscOrActRelative && beforeText === null) {
    status = 'non_diffable';
  } else if (appliedCount > 0 && unappliedCount === 0 && parseWarnings.length === 0) {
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
    truncated: clamped.truncated,
    omittedChars: clamped.omittedChars,
    appliedCount,
    unappliedCount,
    operations,
    omittedOpsCount,
    unappliedReasons: [...new Set(unappliedReasons)],
    parseWarnings: [...new Set(parseWarnings)],
    notes: [...new Set(notes)],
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

/**
 * Adapt a structured bill amendment-block payload (from `spicy-docs` or
 * compatible redline producers) into a bounded, honest UI preview model.
 */
export function adaptBillRedlinePreview(
  payload: BillRedlinePayloadInput | null | undefined,
  options: RedlineAdapterOptions = {},
): BillRedlinePreviewModel {
  const resolvedOptions: Required<RedlineAdapterOptions> = {
    maxBlocks: clampBoundedInt(options.maxBlocks, DEFAULT_MAX_BLOCKS, 1),
    maxOpsPerBlock: clampBoundedInt(options.maxOpsPerBlock, DEFAULT_MAX_OPS_PER_BLOCK, 1),
    maxCharsPerBlock: clampBoundedInt(options.maxCharsPerBlock, DEFAULT_MAX_CHARS_PER_BLOCK, 256),
    maxDiffTokens: clampBoundedInt(options.maxDiffTokens, DEFAULT_MAX_DIFF_TOKENS, 64),
    maxRawExcerptChars: clampBoundedInt(options.maxRawExcerptChars, DEFAULT_MAX_RAW_EXCERPT_CHARS, 80),
  };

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

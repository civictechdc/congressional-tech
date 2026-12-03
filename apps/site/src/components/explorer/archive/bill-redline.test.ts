import test from 'node:test';
import assert from 'node:assert/strict';
import {
  adaptBillRedlinePreview,
  applyOffsetPatches,
  boundBillRedlinePreviewModel,
  diffRedlineTokens,
  findNormalizedSpans,
  isAmbiguousNeedle,
} from './bill-redline.ts';

test('findNormalizedSpans maps wrapped whitespace to exact original offsets and enforces word boundaries', () => {
  const haystack = 'The standard deduction and   the\n  earned   income credit apply.';
  // "and" must match only the standalone word, NEVER inside "standard".
  const andSpans = findNormalizedSpans(haystack, 'and', true);
  assert.equal(andSpans.length, 1);
  assert.equal(haystack.slice(andSpans[0][0], andSpans[0][1]), 'and');

  // Wrapped multi-line whitespace collapses cleanly back to original offsets.
  const wrapped = findNormalizedSpans(haystack, 'the earned income credit', true);
  assert.equal(wrapped.length, 1);
  assert.equal(haystack.slice(wrapped[0][0], wrapped[0][1]), 'the\n  earned   income credit');

  assert.equal(isAmbiguousNeedle('and'), true);
  assert.equal(isAmbiguousNeedle('$1,000'), false);
  assert.equal(isAmbiguousNeedle('10 percent'), false);
  assert.equal(isAmbiguousNeedle('qualified transit facility'), false);
});

test('applyOffsetPatches applies non-overlapping patches in one pass and refuses overlapping or out-of-bounds spans', () => {
  const before = 'The rate is 15 percent for fiscal year 2025.';
  const startRate = before.indexOf('15 percent');
  const endRate = startRate + '15 percent'.length;
  const startYear = before.indexOf('2025');
  const endYear = startYear + '2025'.length;

  const result = applyOffsetPatches(before, [
    {start_offset: startYear, end_offset: endYear, deleted: '2025', inserted: '2028'},
    // Overlapping patch on rate: must be skipped with warning.
    {start_offset: startRate + 2, end_offset: endRate, deleted: ' percent', inserted: ' pct'},
    {start_offset: startRate, end_offset: endRate, deleted: '15 percent', inserted: '20 percent'},
    // Out-of-bounds patch: refused cleanly.
    {start_offset: 0, end_offset: 999, deleted: 'x', inserted: 'y'},
    // Mismatched deleted text: refused cleanly.
    {start_offset: 0, end_offset: 3, deleted: 'NOT', inserted: 'A'},
  ]);

  assert.equal(result.afterText, 'The rate is 20 percent for fiscal year 2028.');
  assert.equal(result.appliedCount, 2);
  assert.equal(result.warnings.length, 3);
  assert.deepEqual(
    result.outcomes.map(o => o.applied),
    [true, false, true, false, false],
  );
  assert.match(result.outcomes[1].note, /overlapping/i);
  assert.match(result.outcomes[3].note, /out-of-bounds/i);
  assert.match(result.outcomes[4].note, /mismatched/i);
  assert.equal(result.segments.filter(s => s.kind !== 'ins').map(s => s.text).join(''), before);
  assert.equal(result.segments.filter(s => s.kind !== 'del').map(s => s.text).join(''), result.afterText);

  // adaptBillRedlinePreview propagates exact per-patch applied/note outcomes and handles missing corpus text.
  const adapted = adaptBillRedlinePreview([
    {
      target: '26 USC 1',
      before_text: before,
      patches: [
        {start_offset: startRate, end_offset: endRate, deleted: '15 percent', inserted: '20 percent'},
        {start_offset: startRate + 2, end_offset: endRate, deleted: ' percent', inserted: ' pct'},
      ],
    },
    {
      target: '26 USC 2',
      before_text: null,
      patches: [
        {start_offset: 0, end_offset: 4, deleted: 'test', inserted: 'next'},
      ],
    },
  ]);
  assert.equal(adapted.blocks[0].status, 'partial');
  assert.deepEqual(adapted.blocks[0].operations.map(o => o.applied), [true, false]);
  assert.match(adapted.blocks[0].operations[1].note, /overlapping/i);
  assert.equal(adapted.blocks[1].status, 'unapplied');
  assert.equal(adapted.blocks[1].unappliedCount, 1);
  assert.equal(adapted.blocks[1].operations[0].applied, false);
});

test('adaptBillRedlinePreview handles spicy-docs AppliedBlock payloads, heuristic sliced scopes, and conservative effective dates', () => {
  const payload = {
    effective_date_observation: {
      effective_date: '2027-01-01',
      status: 'unambiguous',
      has_enactment_relative: false,
    },
    applied_blocks: [
      {
        target: '26 USC 32(a)',
        before_text: 'In the case of an eligible individual, the credit is $500.',
        after_text: 'In the case of an eligible individual, the credit is $750.',
        block_scope_source: 'corpus',
        block: {
          target: '26 USC 32(a)',
          target_kind: 'usc',
          target_source: 'irc_1986',
          act_name: 'Internal Revenue Code of 1986',
          section: '32(a)',
          parse_warnings: [],
        },
        applied: [
          {kind: 'strike-insert', target: '26 USC 32(a)', needle: '$500', payload: '$750', scope_source: 'corpus'},
        ],
        unapplied: [],
        notes: [],
      },
      {
        target: '16 USC 1533(a)',
        before_text: '(1) The Secretary shall list species. (2) Review every 5 years.',
        after_text: '(1) The Secretary shall list threatened species. (2) Review every 5 years.',
        block_scope_source: 'sliced',
        block: {
          target: '16 USC 1533(a)',
          target_kind: 'usc',
          target_source: 'usc_parenthetical',
          section: '1533(a)',
          parse_warnings: [],
        },
        applied: [
          {kind: 'strike-insert', target: '16 USC 1533(a)(1)', needle: 'list species', payload: 'list threatened species', scope_source: 'sliced'},
        ],
        unapplied: [
          {op: {kind: 'redesignate', target: '16 USC 1533(a)(2)', redesignate_to: '3', scope_source: 'sliced'}, note: 'redesignate recognized but not applied'},
        ],
        notes: ['scope for 16 USC 1533(a) came from marker heuristics, not a corpus row'],
      },
      {
        target: 'act_relative:social-security-act:1902',
        before_text: null,
        after_text: null,
        block: {
          target: 'act_relative:social-security-act:1902',
          target_kind: 'act_relative',
          target_source: 'act_relative',
          act_name: 'Social Security Act',
          section: '1902',
          raw: 'Section 1902 of the Social Security Act is amended by striking "10 percent" and inserting "15 percent".',
          parse_warnings: [],
        },
        applied: [],
        unapplied: [],
        notes: ['Act-relative reference preserved without fabricating a 42 U.S.C. section number'],
      },
    ],
  };

  const model = adaptBillRedlinePreview(payload);
  assert.equal(model.totalBlocks, 3);
  assert.equal(model.truncatedBlocks, 0);
  assert.equal(model.effectiveDate, '2027-01-01');
  assert.equal(model.effectiveDateStatus, 'unambiguous');
  assert.deepEqual(model.summary, {applied: 1, partial: 1, unapplied: 0, nonDiffable: 1});

  const [irc, esa, ssa] = model.blocks;
  assert.equal(irc.status, 'applied');
  assert.equal(irc.scopeReliability, 'verified');
  assert.ok(irc.segments.some(s => s.kind === 'del' && s.text.includes('$500')));
  assert.ok(irc.segments.some(s => s.kind === 'ins' && s.text.includes('$750')));

  assert.equal(esa.status, 'partial');
  assert.equal(esa.scopeReliability, 'heuristic');
  assert.equal(esa.appliedCount, 1);
  assert.equal(esa.unappliedCount, 1);
  assert.match(esa.unappliedReasons[0], /redesignate/i);

  assert.equal(ssa.status, 'non_diffable');
  assert.equal(ssa.isNonUscOrActRelative, true);
  assert.equal(ssa.target, 'act_relative:social-security-act:1902');
  assert.equal(ssa.actName, 'Social Security Act');
});

test('client-side fallback patching enforces short-needle ambiguity refusal and body_is_exact ancestor guard', () => {
  // Short needle "and" occurring twice without narrowing must be refused, never guessed.
  const ambiguous = adaptBillRedlinePreview([
    {
      target: '26 USC 63(b)',
      before_text: 'First standard and second and third.',
      body_is_exact: true,
      operations: [
        {kind: 'strike-insert', target: '26 USC 63(b)', needle: 'and', payload: 'or'},
      ],
    },
  ]);
  assert.equal(ambiguous.blocks[0].status, 'unapplied');
  assert.equal(ambiguous.blocks[0].appliedCount, 0);
  assert.equal(ambiguous.blocks[0].unappliedCount, 1);
  assert.match(ambiguous.blocks[0].unappliedReasons[0], /ambiguous needle/i);
  assert.equal(ambiguous.blocks[0].afterText, 'First standard and second and third.');

  // body_is_exact === false refuses applying against an undelimited ancestor body.
  const ancestorGuard = adaptBillRedlinePreview([
    {
      target: '26 USC 63(b)',
      before_text: '(a) $500 credit. (b) Other text.',
      body_is_exact: false,
      operations: [
        {kind: 'strike-insert', target: '26 USC 63(b)', needle: '$500', payload: '$900'},
      ],
    },
  ]);
  assert.equal(ancestorGuard.blocks[0].status, 'unapplied');
  assert.equal(ancestorGuard.blocks[0].scopeReliability, 'unscoped');
  assert.match(ancestorGuard.blocks[0].unappliedReasons[0], /refusing to apply/i);
  assert.equal(ancestorGuard.blocks[0].afterText, '(a) $500 credit. (b) Other text.');

  // Explicitly narrowed child target without verified scope refuses strike-insert (never edits a sibling).
  const narrowedSibling = adaptBillRedlinePreview([
    {
      target: '26 USC 32(a)',
      before_text: '(1) $500 credit. (2) Other text.',
      body_is_exact: true,
      operations: [
        {kind: 'strike-insert', target: '26 USC 32(a)(2)', needle: '$500', payload: '$900'},
      ],
    },
  ]);
  assert.equal(narrowedSibling.blocks[0].status, 'unapplied');
  assert.equal(narrowedSibling.blocks[0].scopeReliability, 'unscoped');
  assert.equal(narrowedSibling.blocks[0].afterText, '(1) $500 credit. (2) Other text.');

  // at_end refuses interior matches when needle is not actually at the end.
  const atEndInterior = adaptBillRedlinePreview([
    {
      target: '26 USC 32(a)',
      before_text: 'First period. Second sentence keeps going',
      body_is_exact: true,
      operations: [
        {kind: 'strike-insert', target: '26 USC 32(a)', needle: 'period.', payload: 'comma,', at_end: true},
      ],
    },
  ]);
  assert.equal(atEndInterior.blocks[0].status, 'unapplied');
  assert.match(atEndInterior.blocks[0].unappliedReasons[0], /not found at end/i);
  assert.equal(atEndInterior.blocks[0].afterText, 'First period. Second sentence keeps going');
});

test('adaptBillRedlinePreview enforces strict block, op, character, and diff-token bounds and preserves multi-date uncertainty', () => {
  const manyBlocks = Array.from({length: 12}, (_, i) => ({
    target: `26 USC ${100 + i}`,
    before_text: 'word '.repeat(200),
    after_text: 'term '.repeat(200),
    applied: Array.from({length: 10}, () => ({kind: 'strike-insert', target: `26 USC ${100 + i}`, scope_source: 'corpus'})),
  }));

  const model = adaptBillRedlinePreview(
    {
      blocks: manyBlocks,
      effective_date_observation: {effective_date: null, status: 'multiple_dates', has_enactment_relative: true},
    },
    {maxBlocks: 4, maxOpsPerBlock: 3, maxCharsPerBlock: 300, maxDiffTokens: 80},
  );

  assert.equal(model.totalBlocks, 12);
  assert.equal(model.blocks.length, 4);
  assert.equal(model.truncatedBlocks, 8);
  assert.equal(model.effectiveDate, null);
  assert.equal(model.effectiveDateStatus, 'multiple_dates');
  assert.equal(model.hasEnactmentRelativeDate, true);

  const first = model.blocks[0];
  assert.equal(first.truncated, true);
  assert.ok(first.omittedChars > 0);
  assert.equal(first.operations.length, 3);
  assert.equal(first.omittedOpsCount, 7);
  assert.ok(first.segments.reduce((n, s) => n + s.text.length, 0) <= 300);

  // Confirm diffRedlineTokens falls back cleanly when exceeding maxTokens.
  const largeDiff = diffRedlineTokens('a '.repeat(200), 'b '.repeat(200), 64);
  assert.equal(largeDiff.fallbackUsed, true);
  assert.equal(largeDiff.segments.filter(s => s.kind !== 'ins').map(s => s.text).join(''), 'a '.repeat(200));
  assert.equal(largeDiff.segments.filter(s => s.kind !== 'del').map(s => s.text).join(''), 'b '.repeat(200));

  // Non-finite options fall back to safe defaults rather than yielding NaN slices.
  const nanSafe = adaptBillRedlinePreview(manyBlocks, {
    maxBlocks: Number.NaN,
    maxOpsPerBlock: Number.POSITIVE_INFINITY,
    maxCharsPerBlock: Number.NaN,
  });
  assert.equal(nanSafe.blocks.length, 12);
});

test('F1/F2/F4/F5/F12 regressions: ancestor offset refusal, word-bounded trailing strike, mixed effective date, pre-tokenization bounds, and surrogate-safe offsets', () => {
  // F1: Offset patch against an inexact ancestor (body_is_exact === false, block_scope_source === 'ancestor', OR patch scope_source === 'ancestor'/'unscoped') MUST be refused even when deleted text matches.
  const ancestorText = '(a) $500 credit. (b) Other text.';
  const start500 = ancestorText.indexOf('$500');
  for (const variant of [
    {label: 'body_is_exact=false', block: {body_is_exact: false}},
    {label: 'block_scope_source=ancestor', block: {block_scope_source: 'ancestor' as const}},
    {label: 'block_scope_source=unscoped', block: {block_scope_source: 'unscoped' as const}},
    {label: 'patch scope_source=ancestor', block: {}, patchScope: 'ancestor' as const},
    {label: 'patch scope_source=unscoped', block: {}, patchScope: 'unscoped' as const},
  ]) {
    const ancestorOffset = adaptBillRedlinePreview([
      {
        target: '26 USC 32(b)',
        before_text: ancestorText,
        raw: 'Subsection (b) is amended by striking "$500" and inserting "$900".',
        ...variant.block,
        patches: [
          {
            start_offset: start500,
            end_offset: start500 + 4,
            deleted: '$500',
            inserted: '$900',
            scope_source: variant.patchScope,
          },
        ],
      },
    ]);
    assert.equal(ancestorOffset.blocks[0].status, 'unapplied', variant.label);
    assert.equal(ancestorOffset.blocks[0].appliedCount, 0, variant.label);
    assert.equal(ancestorOffset.blocks[0].unappliedCount, 1, variant.label);
    assert.equal(ancestorOffset.blocks[0].segments.length, 0, variant.label);
    assert.equal(ancestorOffset.blocks[0].scopeReliability, 'unscoped', variant.label);
    assert.match(ancestorOffset.blocks[0].unappliedReasons[0], /refus/i, variant.label);
  }

  // F2 (r3): Same-target raw client operations explicitly declaring scope_source:'ancestor' or 'unscoped'
  // MUST also be refused before modifying text, even when body_is_exact:true and needle matches!
  for (const opScope of ['ancestor', 'unscoped'] as const) {
    const rawOpInexact = adaptBillRedlinePreview([
      {
        target: '26 USC 32(b)',
        before_text: ancestorText,
        body_is_exact: true,
        operations: [
          {kind: 'strike-insert', target: '26 USC 32(b)', needle: '$500', payload: '$900', scope_source: opScope},
        ],
      },
    ]);
    assert.equal(rawOpInexact.blocks[0].status, 'unapplied', opScope);
    assert.equal(rawOpInexact.blocks[0].appliedCount, 0, opScope);
    assert.equal(rawOpInexact.blocks[0].unappliedCount, 1, opScope);
    assert.equal(rawOpInexact.blocks[0].afterText, ancestorText, opScope);
    assert.equal(rawOpInexact.blocks[0].scopeReliability, 'unscoped', opScope);
    assert.match(rawOpInexact.blocks[0].unappliedReasons[0], /refus/i, opScope);
  }

  // F2/F4: Trailing strike for "and" must NEVER edit "standard", combining-mark "e\u0301and", or supplementary-letter "𝐀and",
  // while a line-wrapped trailing match succeeds.
  for (const midWordText of ['Applies to the standard', 'Applies to cafe\u0301and', 'Applies to \u{1D400}and']) {
    const midWordTrailing = adaptBillRedlinePreview([
      {
        target: '26 USC 1(a)',
        before_text: midWordText,
        body_is_exact: true,
        operations: [
          {kind: 'strike', target: '26 USC 1(a)', needle: 'and', at_end: true},
        ],
      },
    ]);
    assert.equal(midWordTrailing.blocks[0].status, 'unapplied', midWordText);
    assert.equal(midWordTrailing.blocks[0].afterText, midWordText, midWordText);
  }

  // F4: Lone-surrogate raw needle is refused without bisecting a surrogate pair, and unknown offset_unit fails closed.
  const emojiRaw = adaptBillRedlinePreview([
    {
      target: '26 USC 1(c)',
      before_text: 'A😀BC',
      body_is_exact: true,
      operations: [{kind: 'strike-insert', target: '26 USC 1(c)', needle: '😀'.slice(0, 1), payload: 'X'}],
    },
  ]);
  assert.equal(emojiRaw.blocks[0].status, 'unapplied');
  assert.equal(emojiRaw.blocks[0].afterText, 'A😀BC');

  const unknownUnitPatch = applyOffsetPatches('A😀BC', [
    {start_offset: 0, end_offset: 1, deleted: 'A', inserted: 'Z', offset_unit: 'bytes' as any},
  ]);
  assert.equal(unknownUnitPatch.appliedCount, 0);
  assert.match(unknownUnitPatch.warnings[0], /unsupported offset_unit/i);
  assert.equal(unknownUnitPatch.afterText, 'A😀BC');

  const wrappedTrailing = adaptBillRedlinePreview([
    {
      target: '26 USC 1(b)',
      before_text: 'Applies to\n  and   the\n  credit.  ',
      body_is_exact: true,
      operations: [
        {kind: 'strike-insert', target: '26 USC 1(b)', needle: 'and the credit.', payload: 'and the deduction.', at_end: true},
      ],
    },
  ]);
  assert.equal(wrappedTrailing.blocks[0].status, 'applied');
  assert.equal(wrappedTrailing.blocks[0].afterText, 'Applies to\n  and the deduction.  ');

  // F4 (r1): Preserve spicy-docs mixed_enactment_relative distinctly (never collapse to "none" / "Effective on enactment").
  const mixedEff = adaptBillRedlinePreview({
    effective_date_observation: {
      effective_date: null,
      status: 'mixed_enactment_relative',
      has_enactment_relative: true,
    },
    applied_blocks: [
      {target: '26 USC 32(a)', before_text: 'Credit is $500.', after_text: 'Credit is $750.', applied: [{kind: 'strike-insert'}]},
    ],
  });
  assert.equal(mixedEff.effectiveDate, null);
  assert.equal(mixedEff.effectiveDateStatus, 'mixed_enactment_relative');
  assert.equal(mixedEff.hasEnactmentRelativeDate, true);

  // F2/F3 (r2): Oversized append beyond excerpt cap MUST emit unmarked excerpt ONLY (zero del/ins!) + diffOmitted=true;
  // huge patch.inserted, huge needle, huge notes, and malformed prebuilt blocks:[null] are all bounded safely.
  const hugeBody = 'statute '.repeat(1000); // 8,000 chars
  const overBudget = adaptBillRedlinePreview(
    [
      {
        target: '26 USC 500',
        before_text: hugeBody,
        after_text: hugeBody + ' amended',
        notes: Array.from({length: 30}, (_, i) => `review note ${i}`),
        applied: [{kind: 'add-end'}],
      },
    ],
    {maxCharsPerBlock: 300, maxInputCharsPerBlock: 500, maxNotesPerBlock: 5},
  );
  assert.equal(overBudget.blocks[0].truncated, true);
  assert.equal(overBudget.blocks[0].diffOmitted, true);
  assert.equal(overBudget.blocks[0].segments.some(s => s.kind === 'del' || s.kind === 'ins'), false, 'Oversized append beyond excerpt must produce ZERO del/ins segments');
  assert.ok(overBudget.blocks[0].omittedChars > 0);
  assert.ok((overBudget.blocks[0].beforeText?.length ?? 0) <= 300);
  assert.ok(overBudget.blocks[0].notes.length <= 5);
  assert.ok(overBudget.blocks[0].notes.some(n => /omitted/i.test(n)));

  // Oversized patch inserted string refused cleanly under maxOutputChars.
  const hugeInsert = applyOffsetPatches('Short body.', [{start_offset: 0, end_offset: 5, deleted: 'Short', inserted: 'X'.repeat(5000)}], {maxOutputChars: 500});
  assert.equal(hugeInsert.appliedCount, 0);
  assert.match(hugeInsert.warnings[0], /output budget/i);

  // Oversized client needle refused cleanly before scanning.
  const hugeNeedle = adaptBillRedlinePreview([
    {target: '26 USC 501', before_text: 'Short text.', operations: [{kind: 'strike', target: '26 USC 501', needle: 'a'.repeat(5000)}]},
  ]);
  assert.equal(hugeNeedle.blocks[0].status, 'unapplied');
  assert.match(hugeNeedle.blocks[0].unappliedReasons[0], /bounded search limit/i);

  const prebuiltBounded = boundBillRedlinePreviewModel(
    {
      blocks: [
        null as any,
        ...Array.from({length: 5}, (_, i) => ({
          ...overBudget.blocks[0],
          target: `26 USC ${600 + i} ` + 'T'.repeat(500),
          actName: 'A'.repeat(500),
          segments: Array.from({length: 1500}, () => ({kind: 'equal' as const, text: 'x'})),
        })),
      ],
      totalBlocks: 6,
      truncatedBlocks: 0,
      effectiveDate: null,
      effectiveDateStatus: 'none',
      hasEnactmentRelativeDate: false,
      summary: {applied: 5, partial: 0, unapplied: 0, nonDiffable: 0},
    },
    {maxBlocks: 2, maxCharsPerBlock: 256},
  );
  assert.equal(prebuiltBounded.blocks.length, 2);
  assert.ok(prebuiltBounded.blocks[0].target.length <= 241);
  assert.ok((prebuiltBounded.blocks[0].actName?.length ?? 0) <= 241);
  assert.ok(prebuiltBounded.blocks[0].segments.reduce((n, s) => n + s.text.length, 0) <= 256);
  assert.equal(prebuiltBounded.blocks[0].truncated, true);
  assert.equal(prebuiltBounded.blocks[0].omittedCharsExact, false, 'Early-stopped prebuilt clipping must mark omittedCharsExact=false rather than reporting 1 char omitted');

  // F3 (r3): Adversarial duplicate-note arrays, objects with {toString: null}, and huge effective dates are bounded without throwing.
  const hostileToString = Object.assign(Object.create(null), {toString: null});
  const hostile = adaptBillRedlinePreview({
    effective_date: '2027-01-01 ' + 'X'.repeat(500),
    applied_blocks: [
      ...Array.from({length: 500}, () => null as any),
      {
        target: hostileToString,
        act_name: hostileToString,
        raw: hostileToString,
        before_text: 'Credit is $500.',
        after_text: 'Credit is $750.',
        effective_date: '2027-01-01 ' + 'Y'.repeat(500),
        notes: Array.from({length: 10_000}, () => 'duplicate review note'),
        applied: [{kind: 'strike-insert'}],
      },
    ],
  }, {maxBlocks: 3, maxNotesPerBlock: 4});
  assert.equal(hostile.blocks.length, 0, '500 leading nulls exceeds inspection cap without scanning unbounded tail');
  assert.ok((hostile.effectiveDate?.length ?? 0) <= 65);

  const hostileValid = adaptBillRedlinePreview({
    applied_blocks: [
      {
        target: hostileToString,
        act_name: hostileToString,
        raw: hostileToString,
        before_text: 'Credit is $500.',
        after_text: 'Credit is $750.',
        effective_date: '2027-01-01 ' + 'Y'.repeat(500),
        notes: Array.from({length: 10_000}, () => 'duplicate review note'),
        applied: [{kind: 'strike-insert'}],
      },
    ],
  }, {maxNotesPerBlock: 4});
  assert.equal(hostileValid.blocks.length, 1);
  assert.equal(hostileValid.blocks[0].target, 'unresolved');
  assert.equal(hostileValid.blocks[0].actName, null);
  assert.ok((hostileValid.blocks[0].effectiveDate?.length ?? 0) <= 65);
  assert.ok(hostileValid.blocks[0].notes.length <= 4);
  assert.ok(hostileValid.blocks[0].notes.some(n => /omitted/i.test(n)));

  // F2 (r4): Malformed nested operations (null, explicit non-string target, non-string needle) must NOT throw
  // and explicit non-string target must NEVER inherit blockTarget to edit the block; uninspected nulls set totalBlocksExact=false.
  const nestedMalformed = adaptBillRedlinePreview([
    {
      target: '26 USC 32(b)',
      before_text: ancestorText,
      body_is_exact: true,
      operations: [
        null as any,
        {kind: 'strike-insert', target: hostileToString, needle: '$500', payload: '$900'},
        {kind: 'strike-insert', target: '26 USC 32(b)', needle: hostileToString, payload: '$900'},
      ],
    },
    ...Array.from({length: 200}, () => null as any),
  ], {maxBlocks: 1});
  assert.equal(nestedMalformed.blocks.length, 1);
  assert.equal(nestedMalformed.totalBlocksExact, false);
  assert.equal(nestedMalformed.totalBlocks, 1, 'Uninspected trailing nulls must not inflate totalBlocks to a bogus count');
  assert.equal(nestedMalformed.blocks[0].status, 'unapplied');
  assert.equal(nestedMalformed.blocks[0].appliedCount, 0);
  assert.equal(nestedMalformed.blocks[0].unappliedCount, 3);
  assert.equal(nestedMalformed.blocks[0].afterText, ancestorText);

  // F12: Refuse UTF-16 surrogate-pair bisection (including zero-width insertions) and support code-point offsets + safe segment clipping.
  const emojiBody = 'A😀BC';
  const bisectedInsert = applyOffsetPatches(emojiBody, [
    {start_offset: 2, end_offset: 2, inserted: 'X'},
  ]);
  assert.equal(bisectedInsert.appliedCount, 0);
  assert.match(bisectedInsert.warnings[0], /surrogate pair/i);
  assert.equal(bisectedInsert.afterText, emojiBody);

  const cpPatch = applyOffsetPatches(
    emojiBody,
    [{start_offset: 2, end_offset: 4, deleted: 'BC', inserted: 'YZ'}],
    {offsetUnit: 'codepoints'},
  );
  assert.equal(cpPatch.appliedCount, 1);
  assert.equal(cpPatch.afterText, 'A😀YZ');

  // Surrogate-safe clipping in BOTH segment clamping (400 UTF-16 units > 257 cap!) and rawExcerpt never emits lone surrogates.
  const emojiLong = '😀'.repeat(200);
  const clippedEmoji = adaptBillRedlinePreview(
    [{target: '26 USC 700', before_text: emojiLong, after_text: emojiLong, raw: emojiLong}],
    {maxCharsPerBlock: 257, maxRawExcerptChars: 81},
  );
  assert.equal(clippedEmoji.blocks[0].truncated, true);
  const segText = clippedEmoji.blocks[0].segments.map(s => s.text).join('');
  assert.equal(segText.length, 256, 'Clipped 400-unit emoji body under 257 cap must back off to 256 (even surrogate pairs)');
  const rawBody = clippedEmoji.blocks[0].rawExcerpt.replace(/…$/, '');
  assert.equal(rawBody.length, 80, 'Clipped rawExcerpt under 81 cap must back off to 80 (even surrogate pairs)');
});

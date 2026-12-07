import test from 'node:test';
import assert from 'node:assert/strict';
import {
  applyMarkRange,
  buildMarkQuery,
  buildPreviewSnippet,
  computePreviewPosition,
  normalizeInlineCitations,
  parseMarkParam,
  parseMarkUnitParam,
  reanchorInlineCitations,
  resolveCitationTarget,
  resolveMarkRange,
  sanitizeCitationHref,
  sliceCitationsForWindow,
  sliceUtf16Safe,
  spliceInlineCitations,
  type InlineCitationRef,
} from './inline-citations.ts';

test('spliceInlineCitations sorts unsorted refs and skips overlaps, zero-width, negative, NaN, and out-of-bounds spans without corrupting text', () => {
  const body = 'See 26 U.S.C. 32(a) and 42 U.S.C. 1396a(a)(10) for eligibility.';
  const startA = body.indexOf('26 U.S.C. 32(a)');
  const endA = startA + '26 U.S.C. 32(a)'.length;
  const startB = body.indexOf('42 U.S.C. 1396a(a)(10)');
  const endB = startB + '42 U.S.C. 1396a(a)(10)'.length;

  const refs: InlineCitationRef[] = [
    // Unsorted: second citation comes first in input.
    {start_offset: startB, end_offset: endB, target_path: 'usc:42:1396a(a)(10)', href: '/archive/?q=42+USC+1396a'},
    // Overlapping nested sub-span inside first citation: must be skipped cleanly.
    {start_offset: startA + 4, end_offset: endA, target_path: 'nested-overlap', href: '/bad'},
    // Exact first citation.
    {start_offset: startA, end_offset: endA, target_path: 'usc:26:32(a)', href: '/archive/?q=26+USC+32'},
    // Out-of-bounds, negative, inverted, zero-width, non-integer/NaN spans.
    {start_offset: -3, end_offset: 5, target_path: 'neg', href: '/neg'},
    {start_offset: 10, end_offset: 10, target_path: 'zero', href: '/zero'},
    {start_offset: 15, end_offset: 12, target_path: 'inverted', href: '/inv'},
    {start_offset: 0, end_offset: body.length + 5, target_path: 'oob', href: '/oob'},
    {start_offset: Number.NaN, end_offset: 5, target_path: 'nan', href: '/nan'},
    {start_offset: 1.5, end_offset: 4.5, target_path: 'float', href: '/float'},
  ];

  const segments = spliceInlineCitations(body, refs);
  // Strict text-preservation invariant: every byte of legal text stays verbatim.
  assert.equal(segments.map(s => s.text).join(''), body);
  const cited = segments.filter(s => s.kind === 'citation');
  assert.deepEqual(
    cited.map(s => [s.text, s.ref?.target_path]),
    [
      ['26 U.S.C. 32(a)', 'usc:26:32(a)'],
      ['42 U.S.C. 1396a(a)(10)', 'usc:42:1396a(a)(10)'],
    ],
  );
});

test('spliceInlineCitations prefers longer specific span deterministically when two refs share start_offset', () => {
  const body = 'Under 26 U.S.C. 32(a)(1), credits apply.';
  const start = body.indexOf('26 U.S.C. 32');
  const shortEnd = start + '26 U.S.C. 32'.length;
  const longEnd = start + '26 U.S.C. 32(a)(1)'.length;

  const segments = spliceInlineCitations(body, [
    {start_offset: start, end_offset: shortEnd, target_path: 'usc:26:32'},
    {start_offset: start, end_offset: longEnd, target_path: 'usc:26:32(a)(1)'},
  ]);
  assert.equal(segments.map(s => s.text).join(''), body);
  const cited = segments.filter(s => s.kind === 'citation');
  assert.equal(cited.length, 1);
  assert.equal(cited[0].text, '26 U.S.C. 32(a)(1)');
  assert.equal(cited[0].ref?.target_path, 'usc:26:32(a)(1)');
});

test('reanchorInlineCitations repairs stale offsets using citation_text and drops missing citations', () => {
  const body = 'Amended preamble. See section 152(c) and section 152(c) again.';
  const refs: InlineCitationRef[] = [
    // Stale offsets shifted by an earlier preamble edit.
    {start_offset: 0, end_offset: 14, citation_text: 'section 152(c)', target_path: 'usc:26:152(c)#1'},
    {start_offset: 20, end_offset: 34, citation_text: 'section 152(c)', target_path: 'usc:26:152(c)#2'},
    // Absent text must receive sentinel offsets (-1, -1) and not attach to wrong words.
    {start_offset: 0, end_offset: 10, citation_text: 'section 999(z)', target_path: 'usc:26:999(z)'},
  ];

  const anchored = reanchorInlineCitations(body, refs);
  const byTarget = new Map(anchored.map(r => [r.target_path, r]));
  assert.equal(byTarget.get('usc:26:152(c)#1')?.start_offset, body.indexOf('section 152(c)'));
  assert.equal(byTarget.get('usc:26:152(c)#2')?.start_offset, body.lastIndexOf('section 152(c)'));
  assert.equal(byTarget.get('usc:26:999(z)')?.start_offset, -1);

  const spliced = spliceInlineCitations(body, refs, {reanchor: true});
  assert.equal(spliced.map(s => s.text).join(''), body);
  assert.deepEqual(
    spliced.filter(s => s.kind === 'citation').map(s => s.ref?.target_path),
    ['usc:26:152(c)#1', 'usc:26:152(c)#2'],
  );

  // Incoming refs carry offsets for the citing document, so spliceInlineCitations must never splice them onto the target body.
  const withIncoming = spliceInlineCitations(body, [
    ...refs,
    {start_offset: 0, end_offset: 7, citation_text: 'Amended', target_path: 'incoming-citing-doc', href: '/archive/?key=abcd', direction: 'incoming'},
  ], {reanchor: true});
  assert.equal(withIncoming.map(s => s.text).join(''), body);
  assert.equal(withIncoming.some(s => s.ref?.target_path === 'incoming-citing-doc'), false);
});

test('parseMarkParam, resolveMarkRange, and applyMarkRange highlight passages and preserve straddling citation links', () => {
  assert.deepEqual(parseMarkParam('10-25'), {start: 10, end: 25});
  for (const bad of [null, undefined, '', '10-10', '25-10', '-1-5', '10-abc', '10-25-30', '1.5-4.5']) {
    assert.equal(parseMarkParam(bad), null, String(bad));
  }

  const body = 'Pursuant to 26 U.S.C. 32(a), the Secretary shall determine eligibility.';
  const citeStart = body.indexOf('26 U.S.C. 32(a)');
  const citeEnd = citeStart + '26 U.S.C. 32(a)'.length;

  // Mark range straddles both plain text and the inline citation link.
  const markRange = resolveMarkRange(
    parseMarkParam(`${citeStart - 3}-${citeEnd + 5}`),
    null,
    body,
  );
  assert.ok(markRange);
  const spliced = spliceInlineCitations(body, [
    {start_offset: citeStart, end_offset: citeEnd, target_path: 'usc:26:32(a)', href: '/archive/?q=26+USC+32'},
  ]);
  const marked = applyMarkRange(spliced, markRange);
  assert.equal(marked.map(s => s.text).join(''), body);
  const markedText = marked.filter(s => s.marked).map(s => s.text).join('');
  assert.equal(markedText, body.slice(citeStart - 3, citeEnd + 5));
  assert.ok(marked.some(s => s.marked && s.kind === 'citation' && s.ref?.target_path === 'usc:26:32(a)'));

  // Stale ?mark= with matching ?mt= re-anchors cleanly; absent ?mt= drops highlight rather than marking wrong words.
  const reanchored = resolveMarkRange({start: 0, end: 15}, '26 U.S.C. 32(a)', body);
  assert.deepEqual(reanchored, {start: citeStart, end: citeEnd});
  assert.equal(resolveMarkRange({start: 0, end: 15}, 'nonexistent phrase', body), null);
  assert.equal(resolveMarkRange({start: 0, end: body.length + 10}, null, body), null);

  assert.equal(buildMarkQuery(12, 27, '26 U.S.C. 32(a)'), '?mark=12-27&mt=26%20U.S.C.%2032(a)');
  assert.equal(buildMarkQuery(12, 27, '26 U.S.C. 32(a)', 'utf16'), '?mark=12-27&mt=26%20U.S.C.%2032(a)&mu=utf16');
  assert.equal(buildMarkQuery(12, 12), '');
  assert.equal(parseMarkUnitParam('codepoints'), 'codepoints');
  assert.equal(parseMarkUnitParam('UTF16'), 'utf16');
  assert.equal(parseMarkUnitParam('bytes'), null);
});

test('sanitizeCitationHref rejects XSS and unsafe URLs while preserving safe relative and http(s) links', () => {
  for (const unsafe of [
    '',
    '   ',
    'javascript:alert(1)',
    'JAVASCRIPT:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'vbscript:msgbox(1)',
    'file:///etc/passwd',
    '//evil.example/phish',
    '/\\evil.example',
    'https://user:secret@example.gov/doc',
    '/archive/?q=ok\u0000evil',
  ]) {
    assert.equal(sanitizeCitationHref(unsafe), null, `Expected rejection for ${unsafe}`);
  }

  assert.equal(sanitizeCitationHref('/archive/?subject=119-hr-1'), '/archive/?subject=119-hr-1');
  assert.equal(sanitizeCitationHref('?key=1111111111111111&mark=0-10'), '?key=1111111111111111&mark=0-10');
  assert.equal(sanitizeCitationHref('#section-2'), '#section-2');
  assert.equal(sanitizeCitationHref('https://www.congress.gov/bill/119th-congress/house-bill/1'), 'https://www.congress.gov/bill/119th-congress/house-bill/1');

  const incoming = resolveCitationTarget({
    start_offset: 5,
    end_offset: 18,
    citation_text: '26 U.S.C. 32',
    target_path: 'usc:26:32',
    href: '/archive/',
    direction: 'incoming',
  });
  assert.equal(incoming.href, '/archive/?mark=5-18&mt=26%20U.S.C.%2032');

  const incomingWithQuery = resolveCitationTarget({
    start_offset: 5,
    end_offset: 18,
    citation_text: '26 U.S.C. 32',
    target_path: 'usc:26:32',
    href: '/archive/?key=1111111111111111#body',
    direction: 'incoming',
  });
  assert.equal(incomingWithQuery.href, '/archive/?key=1111111111111111&mark=5-18&mt=26%20U.S.C.%2032#body');

  // Drifted ?mark= with duplicate ?mt= chooses the occurrence closest to the original offset.
  const dupBody = 'See 26 U.S.C. 32 early, and much later see 26 U.S.C. 32 again.';
  const secondIdx = dupBody.lastIndexOf('26 U.S.C. 32');
  assert.deepEqual(
    resolveMarkRange({start: secondIdx - 2, end: secondIdx + 10}, '26 U.S.C. 32', dupBody),
    {start: secondIdx, end: secondIdx + '26 U.S.C. 32'.length},
  );
});

test('buildPreviewSnippet and computePreviewPosition enforce word boundaries and viewport bounds', () => {
  assert.equal(buildPreviewSnippet('   \n  '), null);
  assert.equal(buildPreviewSnippet('Short   text\nwith spaces', 50), 'Short text with spaces');
  const longText = 'Section 32 allows an eligible individual a credit against the tax imposed by this subtitle for the taxable year.';
  const clipped = buildPreviewSnippet(longText, 40);
  assert.ok(clipped && clipped.endsWith('…') && clipped.length <= 41);

  const below = computePreviewPosition({top: 100, bottom: 120, left: 40}, {width: 1200, height: 900});
  assert.equal(below.above, false);
  assert.equal(below.top, 128);
  assert.equal(below.left, 40);

  const flipped = computePreviewPosition({top: 760, bottom: 780, left: 1150}, {width: 1200, height: 900});
  assert.equal(flipped.above, true);
  assert.equal(flipped.top, 752);
  assert.equal(flipped.left, 1200 - 380 - 8);
});

test('spliceInlineCitations and resolveMarkRange convert Unicode code-point offsets safely and refuse surrogate-pair bisection', () => {
  // 'A😀BC' has 4 Unicode code points (Python len == 4) and 5 UTF-16 code units (JS length == 5).
  const body = 'A😀BC 26 U.S.C. 32(a)';
  // Python code-point offsets for 'BC' are [2, 4]; for '26 U.S.C. 32(a)' are [5, 20].
  const spliced = spliceInlineCitations(body, [
    {start_offset: 2, end_offset: 4, citation_text: 'BC', target_path: 'codepoint-bc', href: '/archive/'},
    {start_offset: 5, end_offset: 20, citation_text: '26 U.S.C. 32(a)', target_path: 'usc:26:32(a)', href: '/archive/?q=32'},
  ]);
  assert.equal(spliced.map(s => s.text).join(''), body);
  assert.deepEqual(
    spliced.filter(s => s.kind === 'citation').map(s => [s.text, s.ref?.target_path]),
    [
      ['BC', 'codepoint-bc'],
      ['26 U.S.C. 32(a)', 'usc:26:32(a)'],
    ],
  );

  // Explicit UTF-16 span bisecting the surrogate pair '😀' (UTF-16 index 2 sits between high & low surrogate) must be rejected.
  const bisected = spliceInlineCitations('A😀BC', [
    {start_offset: 1, end_offset: 2, target_path: 'broken-surrogate', href: '/bad'},
  ], {reanchor: false, offsetUnit: 'utf16'});
  assert.equal(bisected.map(s => s.text).join(''), 'A😀BC');
  assert.equal(bisected.filter(s => s.kind === 'citation').length, 0);

  // ?mark=2-4 (code-point offsets) resolves cleanly to UTF-16 [3, 5] == 'BC'.
  const markRange = resolveMarkRange(parseMarkParam('2-4'), 'BC', 'A😀BC');
  assert.deepEqual(markRange, {start: 3, end: 5});
  assert.equal('A😀BC'.slice(markRange.start, markRange.end), 'BC');

  // F1 (r3): Declared mark unit disambiguates two copies of the same quote in supplementary Unicode ('😀XX', mark=2-3, mt='X'):
  // codepoints -> second 'X' (UTF-16 [3, 4)), utf16 -> first 'X' (UTF-16 [2, 3)).
  const cpSecondX = resolveMarkRange({start: 2, end: 3}, 'X', '😀XX', 'codepoints', {allowQuoteFallback: false});
  const utf16FirstX = resolveMarkRange({start: 2, end: 3}, 'X', '😀XX', 'utf16', {allowQuoteFallback: false});
  assert.deepEqual(cpSecondX, {start: 3, end: 4});
  assert.deepEqual(utf16FirstX, {start: 2, end: 3});

  // F1 (r4 BLOCKER): Stale UTF-16 fallback hint must stay in UTF-16 (never mapped through cpMap):
  // In '😀XabX', X occurs at UTF-16 offsets 2 and 5. Hint 3 is closer to 2 (dist 1) than 5 (dist 2).
  const utf16FallbackCloser = resolveMarkRange({start: 3, end: 4}, 'X', '😀XabX', 'utf16');
  assert.deepEqual(utf16FallbackCloser, {start: 2, end: 3});
});

test('normalizeInlineCitations adapts SpicyEngine and SpicyRegs producer shapes and enforces field/digest binding', () => {
  const normalized = normalizeInlineCitations(
    [
      {
        span_start: 4,
        span_end: 19,
        matched_text: '26 U.S.C. 32(a)',
        cited_reference: 'usc:26:32(a)',
        url: '/archive/?q=26+USC+32',
        role: 'amends',
        source_field: 'body',
        text_sha256: 'abc123',
      },
      {
        text_span_start: 0,
        text_span_end: 10,
        matched_text: 'wrong field',
        cited_reference: 'usc:1:1',
        source_field: 'summary',
        text_sha256: 'abc123',
      },
      {
        span_start: 0,
        span_end: 5,
        matched_text: 'stale digest',
        cited_reference: 'usc:1:2',
        source_field: 'body',
        text_sha256: 'deadbeef',
      },
    ],
    {expectedField: 'body', expectedSha256: 'abc123'},
  );
  assert.equal(normalized.length, 1);
  assert.deepEqual(normalized[0], {
    start_offset: 4,
    end_offset: 19,
    citation_text: '26 U.S.C. 32(a)',
    target_path: 'usc:26:32(a)',
    href: '/archive/?q=26+USC+32',
    label: null,
    snippet: null,
    effective_date: null,
    resolved: undefined,
    direction: undefined,
    kind: 'amends',
    source_field: 'body',
    text_sha256: 'abc123',
    offset_unit: 'codepoints',
  });

  // F4/F5/F6: Omitted source_field/text_sha256 are refused when expected values are required;
  // producer-relative /page, /passage, AND /v1/record links resolve against baseOrigin (or become null without baseOrigin).
  const omittedIdentity = normalizeInlineCitations(
    [
      {span_start: 0, span_end: 5, matched_text: 'foo', cited_reference: 'usc:1:1', url: '/page?id=1'},
      {span_start: 0, span_end: 5, matched_text: 'foo', cited_reference: 'usc:1:2', url: '/passage?id=2', source_field: 'body', text_sha256: 'abc123'},
      {span_start: 0, span_end: 5, matched_text: 'foo', cited_reference: 'usc:1:3', url: '/v1/record?id=3', source_field: 'body', text_sha256: 'abc123'},
    ],
    {expectedField: 'body', expectedSha256: 'abc123', baseOrigin: 'https://search.example.test'},
  );
  assert.equal(omittedIdentity.length, 2);
  assert.equal(omittedIdentity[0].href, 'https://search.example.test/passage?id=2');
  assert.equal(omittedIdentity[1].href, 'https://search.example.test/v1/record?id=3');

  const noOrigin = normalizeInlineCitations(
    [
      {span_start: 0, span_end: 5, matched_text: 'foo', cited_reference: 'usc:1:2', url: '/passage?id=2', source_field: 'body', text_sha256: 'abc123'},
      {span_start: 0, span_end: 5, matched_text: 'foo', cited_reference: 'usc:1:3', url: '/v1/record?id=3', source_field: 'body', text_sha256: 'abc123'},
    ],
    {expectedField: 'body', expectedSha256: 'abc123'},
  );
  assert.equal(noOrigin[0].href, null, 'Producer-relative /passage must not leak onto archive origin when baseOrigin is absent');
  assert.equal(noOrigin[1].href, null, 'Producer-relative /v1/record must not leak onto archive origin when baseOrigin is absent');

  // F5/F6: Non-ASCII code-point window slicing measures window length in code points, AND origin-0 windows support declared utf16 refs.
  const nonAsciiWindow = sliceCitationsForWindow(
    [{start_offset: 12, end_offset: 14, citation_text: 'BC', target_path: 'cp-bc'}],
    10,
    'A😀BC',
    {offsetUnit: 'codepoints', requireCitationText: true},
  );
  assert.equal(nonAsciiWindow.length, 1);
  assert.equal(nonAsciiWindow[0].start_offset, 2);
  assert.equal(nonAsciiWindow[0].end_offset, 4);

  const utf16Origin0 = sliceCitationsForWindow(
    [{start_offset: 3, end_offset: 5, citation_text: 'BC', target_path: 'utf16-bc', offset_unit: 'utf16'}],
    0,
    'A😀BC',
    {offsetUnit: 'codepoints', requireCitationText: true},
  );
  assert.equal(utf16Origin0.length, 1);
  assert.equal(utf16Origin0[0].offset_unit, 'utf16');
  assert.equal('A😀BC'.slice(utf16Origin0[0].start_offset, utf16Origin0[0].end_offset), 'BC');
  // Non-zero code-point window origin still refuses mixed utf16 refs.
  const utf16NonZero = sliceCitationsForWindow(
    [{start_offset: 13, end_offset: 15, citation_text: 'BC', target_path: 'utf16-bc', offset_unit: 'utf16'}],
    10,
    'A😀BC',
    {offsetUnit: 'codepoints', requireCitationText: true},
  );
  assert.equal(utf16NonZero.length, 0);

  // F6: Quotationless spans are rejected when requireCitationText is true; physical page UTF-8 byte offsets
  // (page_byte_start/page_byte_end) map multibyte '§' (2B) and '😀' (4B) accurately at start_char=0 and fail closed at start_char>0.
  const pageText = '§ 😀 26 U.S.C. 32(a)';
  // UTF-8 byte offsets: '§'(0..2) ' '(2..3) '😀'(3..7) ' '(7..8) '26 U.S.C. 32(a)'(8..23)
  const pageRefs = normalizeInlineCitations(
    [
      {page: 4, page_byte_start: 8, page_byte_end: 23, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:26:32(a)', source_field: 'body', text_sha256: 'abc123'},
      {page: 5, page_byte_start: 8, page_byte_end: 23, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:wrong-page', source_field: 'body', text_sha256: 'abc123'},
      {page: 4, page_byte_start: 8, page_byte_end: 23, cited_reference: 'usc:no-quote', source_field: 'body', text_sha256: 'abc123'},
      {page: 4, span_start: 4, span_end: 19, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:doc-only', source_field: 'body', text_sha256: 'abc123'},
    ],
    {expectedField: 'body', expectedSha256: 'abc123', expectedPage: 4, coordinateScope: 'page', requireCitationText: true},
  );
  assert.equal(pageRefs.length, 1);
  assert.equal(pageRefs[0].offset_unit, 'utf8bytes');
  const slicedPage0 = sliceCitationsForWindow(pageRefs, 0, pageText, {offsetUnit: 'codepoints', requireCitationText: true});
  assert.equal(slicedPage0.length, 1);
  assert.equal(pageText.slice(slicedPage0[0].start_offset, slicedPage0[0].end_offset), '26 U.S.C. 32(a)');
  // Non-zero code-point start_char cannot safely translate byte offsets without page prefix -> fails closed.
  const slicedPageNonZero = sliceCitationsForWindow(pageRefs, 5, pageText, {offsetUnit: 'codepoints', requireCitationText: true});
  assert.equal(slicedPageNonZero.length, 0);
});

test('F6/F11/F12 regressions: duplicate overlaps drop instead of relocating, window slicing drops out-of-slice refs, lone-surrogate mt refused', () => {
  // F6: Two refs declared at the SAME first occurrence of "section 5" must NOT relocate the duplicate onto a later "section 5".
  const body = 'See section 5 first, and unrelated section 5 later.';
  const firstStart = body.indexOf('section 5');
  const firstEnd = firstStart + 'section 5'.length;
  const duplicateRefs: InlineCitationRef[] = [
    {start_offset: firstStart, end_offset: firstEnd, citation_text: 'section 5', target_path: 'usc:26:5#primary', href: '/a'},
    {start_offset: firstStart, end_offset: firstEnd, citation_text: 'section 5', target_path: 'usc:26:5#duplicate', href: '/b'},
  ];
  const anchored = reanchorInlineCitations(body, duplicateRefs);
  const spliced = spliceInlineCitations(body, anchored);
  assert.equal(spliced.map(s => s.text).join(''), body);
  assert.deepEqual(
    spliced.filter(s => s.kind === 'citation').map(s => [s.offset, s.ref?.target_path]),
    [[firstStart, 'usc:26:5#primary']],
  );

  // Window slicing shifts coordinates onto excerpt/section slice and drops refs outside it.
  const windowed = sliceCitationsForWindow(
    [
      {start_offset: 10, end_offset: 20, target_path: 'before'},
      {start_offset: 105, end_offset: 120, target_path: 'inside'},
      {start_offset: 250, end_offset: 270, target_path: 'after'},
    ],
    100,
    50,
  );
  assert.deepEqual(
    windowed.map(r => [r.target_path, r.start_offset, r.end_offset]),
    [['inside', 5, 20]],
  );

  // F12: Lone-surrogate quote fallback in resolveMarkRange must NOT bisect a valid surrogate pair.
  const emojiText = 'A😀BC';
  const highSurrogate = emojiText.slice(1, 2);
  assert.equal(resolveMarkRange({start: 0, end: 1}, highSurrogate, emojiText), null);
  assert.equal(sliceUtf16Safe(emojiText, 2), 'A');

  // F11: Large non-overlapping ref set runs in O(N log N) linearly without quadratic blowup.
  const count = 4000;
  const chunk = '26 USC 1; ';
  const bigBody = chunk.repeat(count);
  const bigRefs: InlineCitationRef[] = Array.from({length: count}, (_, i) => ({
    start_offset: i * chunk.length,
    end_offset: i * chunk.length + 8,
    citation_text: '26 USC 1',
    target_path: `usc:26:${i}`,
  }));
  const bigSpliced = spliceInlineCitations(bigBody, bigRefs, {reanchor: true});
  assert.equal(bigSpliced.filter(s => s.kind === 'citation').length, count);
});

test('a segmented citation verifies both pieces of each occurrence and preserves the native gap', () => {
  const body = '😀 [29 U.S.C. § 1002](https://court.example)(2)(A), repeated [29 U.S.C. § 1002](elsewhere)(2)(A).';
  const label = '29 U.S.C. § 1002', suffix = '(2)(A)';
  const refs = Array.from(body.matchAll(/29 U\.S\.C\. § 1002/g)).map(match => {
    const a = Array.from(body.slice(0, match.index)).length;
    const b = Array.from(body.slice(0, body.indexOf(suffix, match.index))).length;
    return {span_start: a, span_end: b + suffix.length, matched_text: label + suffix,
      source_field: 'body', text_sha256: 'abc',
      source_segments: [{start: a, end: a + label.length}, {start: b, end: b + suffix.length}]};
  });
  const normalized = normalizeInlineCitations(refs, {expectedField: 'body', expectedSha256: 'abc', requireCitationText: true});
  const local = sliceCitationsForWindow(normalized, 1, body.slice(2), {requireCitationText: true});
  assert.equal(local.length, 2);
  for (const reanchor of [false, true]) {
    const display = spliceInlineCitations(body.slice(2), local, {reanchor});
    assert.deepEqual(display.filter(s => s.kind === 'citation').map(s => s.text), [label, suffix, label, suffix]);
    assert.equal(display.map(s => s.text).join(''), body.slice(2));
  }
  const first = refs[0];
  for (const invalid of [[], [{start: first.span_start, end: first.span_end}],
    first.source_segments.slice().reverse(), [{start: first.span_start, end: 10}, {start: 10, end: first.span_end}]]) {
    assert.deepEqual(normalizeInlineCitations([{...first, source_segments: invalid}]), []);
  }
  const corrupt = {...normalized[0], citation_text: 'altered'};
  assert.deepEqual(sliceCitationsForWindow([corrupt], 0, body), []);
  assert.equal(spliceInlineCitations(body, [corrupt], {reanchor: true}).some(s => s.kind === 'citation'), false);
});

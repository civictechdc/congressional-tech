import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {build} from 'esbuild';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createRoot} from 'react-dom/client';
import {act} from 'react';
import {JSDOM} from 'jsdom';

const require = createRequire(import.meta.url);

async function compile(name) {
  const result = await build({
    entryPoints: [new URL(`../src/components/explorer/archive/${name}`, import.meta.url).pathname],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    packages: 'external',
    write: false,
    define: {'import.meta.env': 'globalThis.__IMPORT_META_ENV__'},
  });
  const compiled = {exports: {}};
  new Function('require', 'module', 'exports', result.outputFiles[0].text)(require, compiled, compiled.exports);
  return compiled.exports;
}

const {
  ArchiveDetail,
  BillRedlinePreview,
  CitationPreviewLayer,
  InlineCitationText,
  SubjectDetail,
} = await compile('ArchiveDetail.tsx');
const {readArchiveNavigation} = await compile('ArchiveExplorer.tsx');

test('InlineCitationText renders clickable citations, ?mark=start-end highlights, and neutralizes XSS payloads', () => {
  const body = 'See <script>alert(1)</script> and 26 U.S.C. 32(a) plus <img src=x onerror=alert(2)>.';
  const citeStart = body.indexOf('26 U.S.C. 32(a)');
  const citeEnd = citeStart + '26 U.S.C. 32(a)'.length;
  const xssStart = body.indexOf('<script>');
  const xssEnd = xssStart + '<script>alert(1)</script>'.length;

  const html = renderToStaticMarkup(React.createElement(InlineCitationText, {
    body,
    mark: `${citeStart}-${citeEnd}`,
    markText: '26 U.S.C. 32(a)',
    refs: [
      {
        start_offset: xssStart,
        end_offset: xssEnd,
        citation_text: '<script>alert(1)</script>',
        target_path: 'xss-attempt',
        href: 'javascript:alert(1)',
        label: '<b>Malicious</b>',
      },
      {
        start_offset: citeStart,
        end_offset: citeEnd,
        citation_text: '26 U.S.C. 32(a)',
        target_path: 'usc:26:32(a)',
        href: '/archive/?subject=119-hr-1',
        label: 'Earned income credit',
        snippet: 'In the case of an eligible individual...',
      },
    ],
  }));

  assert(!html.includes('<script>alert(1)</script>'), 'Raw script tag must be HTML-escaped');
  assert(!html.includes('<img src=x'), 'Raw img tag must be HTML-escaped');
  assert(!html.includes('href="javascript:'), 'Unsafe javascript: href must never be rendered');
  assert(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
  assert(html.includes('data-cite-unresolved="xss-attempt"'));
  assert(html.includes('data-cite="usc:26:32(a)"'));
  assert(html.includes('href="/archive/?subject=119-hr-1"'));
  assert(html.includes('<mark data-citation-mark="true" class="archive-citation-mark">'));

  // Partial mark inside a single citation must render strictly ONE <a> wrapping an inner <mark>.
  const partialHtml = renderToStaticMarkup(React.createElement(InlineCitationText, {
    body: 'See 26 U.S.C. 32(a) here.',
    mark: '4-13',
    refs: [{
      start_offset: 4,
      end_offset: 19,
      citation_text: '26 U.S.C. 32(a)',
      target_path: 'usc:26:32(a)',
      href: '/archive/?subject=119-hr-1',
    }],
  }));
  const anchorMatches = partialHtml.match(/<a\b/g) ?? [];
  assert.equal(anchorMatches.length, 1, 'Partial mark inside a citation must not duplicate <a> elements');
  assert(partialHtml.includes('<mark data-citation-mark="true" class="archive-citation-mark">26 U.S.C.</mark>'));
});

test('CitationPreviewLayer delegates hover/focus previews with caching, stale-hover guard, Escape dismiss, and ?mark scroll', async () => {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'https://civictechdc.github.io/congressional-tech/archive/?key=1111111111111111&mark=4-19',
  });
  const prevGlobals = {
    window: globalThis.window,
    document: globalThis.document,
    HTMLElement: globalThis.HTMLElement,
    Element: globalThis.Element,
    Node: globalThis.Node,
    MouseEvent: globalThis.MouseEvent,
    FocusEvent: globalThis.FocusEvent,
    KeyboardEvent: globalThis.KeyboardEvent,
    requestAnimationFrame: globalThis.requestAnimationFrame,
    cancelAnimationFrame: globalThis.cancelAnimationFrame,
    IS_REACT_ACT_ENVIRONMENT: globalThis.IS_REACT_ACT_ENVIRONMENT,
  };

  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    MouseEvent: dom.window.MouseEvent,
    FocusEvent: dom.window.FocusEvent,
    KeyboardEvent: dom.window.KeyboardEvent,
    IS_REACT_ACT_ENVIRONMENT: true,
  });

  let scrolledIntoView = false;
  dom.window.HTMLElement.prototype.scrollIntoView = function () {
    scrolledIntoView = true;
  };
  dom.window.requestAnimationFrame = cb => dom.window.setTimeout(() => cb(0), 0);
  dom.window.cancelAnimationFrame = id => dom.window.clearTimeout(id);
  globalThis.requestAnimationFrame = dom.window.requestAnimationFrame;
  globalThis.cancelAnimationFrame = dom.window.cancelAnimationFrame;

  const loads = [];
  const loadPreview = async citeKey => {
    loads.push(citeKey);
    if (citeKey === 'usc:empty:0') return null;
    return {
      citeKey,
      href: 'https://www.congress.gov/bill/119th-congress/house-bill/1',
      heading: 'Earned income <script>alert(1)</script>',
      snippet: 'Allows an eligible individual a credit against tax.',
      effectiveDate: '2027-01-01',
      kind: 'usc',
    };
  };

  const container = dom.window.document.getElementById('root');
  const root = createRoot(container);
  try {
    const body = 'See 26 U.S.C. 32(a) for credit rules.';
    await act(async () => {
      root.render(
        React.createElement(React.Fragment, null,
          React.createElement(InlineCitationText, {
            body,
            refs: [{
              start_offset: 4,
              end_offset: 19,
              citation_text: '26 U.S.C. 32(a)',
              target_path: 'usc:26:32(a)',
              href: '/archive/?q=26+USC+32',
            }],
          }),
          React.createElement(CitationPreviewLayer, {
            loadPreview,
            showDelayMs: 5,
            hideGraceMs: 5,
          }),
        ),
      );
    });
    // Flush the requestAnimationFrame scheduled inside passive useEffect after commit.
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 25));
    });

    const mark = dom.window.document.querySelector('mark[data-citation-mark]');
    assert.ok(mark, 'Expected ?mark=4-19 from window.location.search to render <mark>');
    assert.equal(mark.textContent, '26 U.S.C. 32(a)');
    assert.equal(scrolledIntoView, true, 'Expected first <mark> to trigger scrollIntoView');

    const anchor = dom.window.document.querySelector('a[data-cite="usc:26:32(a)"]');
    assert.ok(anchor);
    anchor.getBoundingClientRect = () => ({top: 100, bottom: 120, left: 40, right: 160, width: 120, height: 20, x: 40, y: 100, toJSON: () => ({})});

    // Hover opens tooltip and caches loader call.
    await act(async () => {
      anchor.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    const preview = dom.window.document.querySelector('[data-citation-preview]');
    assert.ok(preview, 'Hover should open delegated preview card');
    assert.equal(preview.getAttribute('role'), 'tooltip');
    assert.equal(preview.querySelector('script'), null, 'Preview card must never inject script nodes');
    assert.match(preview.textContent, /Earned income <script>alert\(1\)<\/script>/);
    assert.match(preview.textContent, /Effective 2027-01-01/);
    assert.deepEqual(loads, ['usc:26:32(a)']);

    // Escape closes tooltip immediately.
    await act(async () => {
      dom.window.document.dispatchEvent(new dom.window.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null);

    // Focus re-opens tooltip from cache without re-invoking loadPreview.
    await act(async () => {
      anchor.dispatchEvent(new dom.window.FocusEvent('focusin', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.ok(dom.window.document.querySelector('[data-citation-preview]'));
    assert.deepEqual(loads, ['usc:26:32(a)'], 'Second open should serve cached preview');

    // Hovering a preview-less anchor clears any previously open preview card cleanly.
    const emptyAnchor = dom.window.document.createElement('a');
    emptyAnchor.setAttribute('href', '/archive/');
    emptyAnchor.setAttribute('data-cite', 'usc:empty:0');
    container.appendChild(emptyAnchor);
    await act(async () => {
      emptyAnchor.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null);
  } finally {
    await act(async () => {
      root.unmount();
    });
    Object.assign(globalThis, prevGlobals);
    dom.window.close();
  }
});

test('BillRedlinePreview renders bounded XSS-safe diffs inside SubjectDetail and preserves ArchiveExplorer ?mark navigation', () => {
  const nav = readArchiveNavigation('?key=1111111111111111&mark=12-30&mt=26+U.S.C.+32');
  assert.equal(nav.key, '1111111111111111');
  assert.equal(nav.mark, '12-30');
  assert.equal(nav.mt, '26 U.S.C. 32');

  const billHtml = renderToStaticMarkup(React.createElement(SubjectDetail, {
    subject: {
      kind: 'bill',
      subject_key: '119-hr-1',
      congress: 119,
      short_title: 'Transit Funding Act',
      redline_preview: {
        effective_date_observation: {effective_date: '2027-01-01', status: 'unambiguous', has_enactment_relative: false},
        applied_blocks: [
          {
            target: '26 USC 32(a)',
            before_text: 'Credit is $500 <script>evil()</script>.',
            after_text: 'Credit is $750 <script>evil()</script>.',
            block_scope_source: 'sliced',
            block: {target: '26 USC 32(a)', target_kind: 'usc', target_source: 'irc_1986'},
            applied: [{kind: 'strike-insert', target: '26 USC 32(a)', scope_source: 'sliced'}],
            unapplied: [],
            notes: ['scope came from marker heuristics'],
          },
          {
            target: 'act_relative:social-security-act:1902',
            before_text: null,
            after_text: null,
            block: {
              target: 'act_relative:social-security-act:1902',
              target_kind: 'act_relative',
              act_name: 'Social Security Act',
              raw: 'Section 1902 of the Social Security Act is amended.',
            },
            applied: [],
            unapplied: [],
          },
        ],
      },
    },
  }));

  assert(billHtml.includes('data-bill-redline-preview="true"'));
  assert(billHtml.includes('Statutory Amendment Redline Preview (2)'));
  assert(billHtml.includes('<del class="archive-redline-del">$500</del>'));
  assert(billHtml.includes('<ins class="archive-redline-ins">$750</ins>'));
  assert(billHtml.includes('Heuristic scope'));
  assert(billHtml.includes('Non-U.S.C. / Act-relative'));
  assert(billHtml.includes('Effective 2027-01-01'));
  assert(!billHtml.includes('<script>evil()</script>'), 'Redline diff must HTML-escape script payloads');
  assert(billHtml.includes('&lt;script&gt;evil()&lt;/script&gt;'));

  // Standalone BillRedlinePreview also renders truncation notice and deduplicates repeated warning notes.
  const truncatedHtml = renderToStaticMarkup(React.createElement(BillRedlinePreview, {
    payload: [
      {
        target: '26 USC 1',
        before_text: 'a and b and c',
        operations: [{kind: 'strike-insert', target: '26 USC 1', needle: 'and', payload: 'or'}],
      },
      {target: '26 USC 2', before_text: 'c', after_text: 'd', applied: [{kind: 'strike-insert'}]},
    ],
    options: {maxBlocks: 1},
  }));
  assert(truncatedHtml.includes('Showing first 1 of 2 amendment blocks (1 omitted for bounded preview).'));
  assert(truncatedHtml.includes('Amendment review notes (1)'), 'Identical unappliedReasons/notes must be deduplicated');

  // ArchiveDetail renders publisher snippet through InlineCitationText when citations or mark are present.
  const docHtml = renderToStaticMarkup(React.createElement(ArchiveDetail, {
    entry: {
      document: {list_row: 0, filename: 'Testimony.pdf', title: 'Testimony', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
      detail: {
        link_key: new Uint8Array(8).fill(1),
        saved_body: new Uint8Array(32).fill(2),
        saved_suffix: '.gz',
        saved_bytes: 1200,
        saved_media_type: 'text/html',
        main_content: {
          selector: 'main',
          snippet: 'Pursuant to 26 U.S.C. 32(a), the credit applies.',
          citations: [{
            start_offset: 12,
            end_offset: 27,
            citation_text: '26 U.S.C. 32(a)',
            target_path: 'usc:26:32(a)',
            href: '/archive/?q=26+USC+32',
            label: 'Earned income credit',
          }],
        },
      },
      sources: [],
      recoveries: [],
    },
    mark: '12-27',
    rawBase: 'https://raw.test/',
    onSelect: () => {},
    onHearing: () => {},
    onOpenSaved: () => {},
  }));
  assert(docHtml.includes('data-inline-citation-body="true"'));
  assert(docHtml.includes('data-cite="usc:26:32(a)"'));
  assert(docHtml.includes('<mark data-citation-mark="true" class="archive-citation-mark">'));
});

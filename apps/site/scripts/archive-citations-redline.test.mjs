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
const {readSpicySection} = await compile('spicy-search.ts');
const {PassageResults} = await compile('PassageSearchResults.tsx');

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
    assert.ok(preview.id, 'Tooltip must expose an id for aria-describedby');
    assert.equal(anchor.getAttribute('aria-describedby'), preview.id, 'Active trigger must link tooltip via aria-describedby');
    assert.equal(preview.querySelector('a, button'), null, 'Non-interactive tooltip must not trap keyboard focus');
    assert.equal(preview.querySelector('script'), null, 'Preview card must never inject script nodes');
    assert.match(preview.textContent, /Earned income <script>alert\(1\)<\/script>/);
    assert.match(preview.textContent, /Effective 2027-01-01/);
    assert.deepEqual(loads, ['usc:26:32(a)']);

    // Escape closes tooltip immediately and removes aria-describedby.
    await act(async () => {
      dom.window.document.dispatchEvent(new dom.window.KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null);
    assert.equal(anchor.getAttribute('aria-describedby'), null);

    // Focus re-opens tooltip from cache without re-invoking loadPreview, and Tab/focusout closes cleanly.
    await act(async () => {
      anchor.dispatchEvent(new dom.window.FocusEvent('focusin', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    const focusedPreview = dom.window.document.querySelector('[data-citation-preview]');
    assert.ok(focusedPreview);
    assert.equal(anchor.getAttribute('aria-describedby'), focusedPreview.id);
    assert.deepEqual(loads, ['usc:26:32(a)'], 'Second open should serve cached preview');

    // Simulating Tab away (focusout) closes immediately and clears aria-describedby.
    await act(async () => {
      anchor.dispatchEvent(new dom.window.FocusEvent('focusout', {bubbles: true}));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null);
    assert.equal(anchor.getAttribute('aria-describedby'), null);

    // Hovering a preview-less anchor clears any previously open preview card cleanly.
    await act(async () => {
      anchor.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.ok(dom.window.document.querySelector('[data-citation-preview]'));
    const emptyAnchor = dom.window.document.createElement('a');
    emptyAnchor.setAttribute('href', '/archive/');
    emptyAnchor.setAttribute('data-cite', 'usc:empty:0');
    container.appendChild(emptyAnchor);
    await act(async () => {
      emptyAnchor.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null);
    assert.equal(anchor.getAttribute('aria-describedby'), null);
  } finally {
    await act(async () => {
      root.unmount();
    });
    Object.assign(globalThis, prevGlobals);
    dom.window.close();
  }
});

test('F10/F7 regressions: out-of-order async preview stays bound to active anchor+generation and ArchiveDetail auto-expands post-excerpt ?mark=', async () => {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'https://civictechdc.github.io/congressional-tech/archive/',
  });
  const prevGlobals = {
    window: globalThis.window,
    document: globalThis.document,
    HTMLElement: globalThis.HTMLElement,
    Element: globalThis.Element,
    Node: globalThis.Node,
    MutationObserver: globalThis.MutationObserver,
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
    MutationObserver: dom.window.MutationObserver,
    MouseEvent: dom.window.MouseEvent,
    FocusEvent: dom.window.FocusEvent,
    KeyboardEvent: dom.window.KeyboardEvent,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  dom.window.requestAnimationFrame = cb => dom.window.setTimeout(() => cb(0), 0);
  dom.window.cancelAnimationFrame = id => dom.window.clearTimeout(id);
  globalThis.requestAnimationFrame = dom.window.requestAnimationFrame;
  globalThis.cancelAnimationFrame = dom.window.cancelAnimationFrame;

  const resolvers = new Map();
  // Rest-args loader (arity 0) still isolates per-anchor cache & in-flight state without relying on Function.length!
  const loadPreview = (...args) => new Promise(resolve => {
    const [citeKey, anchor] = args;
    const label = anchor.getAttribute('data-cite-label') || citeKey;
    resolvers.set(`${citeKey}::${label}`, resolve);
  });

  const container = dom.window.document.getElementById('root');
  const root = createRoot(container);
  try {
    // 1. F10: Out-of-order async preview loads across TWO anchors sharing the EXACT SAME citeKey,
    // plus pointer persistence when moving into the tooltip.
    const body = 'First 26 U.S.C. 32(a) and second 26 U.S.C. 32(a) here.';
    const start1 = body.indexOf('26 U.S.C. 32(a)');
    const start2 = body.lastIndexOf('26 U.S.C. 32(a)');
    await act(async () => {
      root.render(
        React.createElement(React.Fragment, null,
          React.createElement(InlineCitationText, {
            body,
            refs: [
              {start_offset: start1, end_offset: start1 + 15, target_path: 'usc:26:32(a)', label: 'anchor-one', href: '/a'},
              {start_offset: start2, end_offset: start2 + 15, target_path: 'usc:26:32(a)', label: 'anchor-two', href: '/b'},
            ],
          }),
          React.createElement(CitationPreviewLayer, {loadPreview, showDelayMs: 5, hideGraceMs: 10}),
        ),
      );
    });
    const anchors = dom.window.document.querySelectorAll('a[data-cite="usc:26:32(a)"]');
    assert.equal(anchors.length, 2);
    const [a1, a2] = anchors;
    a1.getBoundingClientRect = () => ({top: 80, bottom: 100, left: 20, right: 120, width: 100, height: 20, x: 20, y: 80, toJSON: () => ({})});
    a2.getBoundingClientRect = () => ({top: 300, bottom: 320, left: 20, right: 120, width: 100, height: 20, x: 20, y: 300, toJSON: () => ({})});

    // Hover a1 (slow load starts), then hover a2 (same citeKey!) before a1 resolves.
    await act(async () => {
      a1.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 15));
      a2.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 15));
    });
    // Resolve a2 first, then resolve stale a1 AFTER a2!
    await act(async () => {
      resolvers.get('usc:26:32(a)::anchor-two')({citeKey: 'usc:26:32(a)', href: '/b', heading: 'Second Same-Key Content', snippet: 'Active anchor 2'});
      await new Promise(resolve => setTimeout(resolve, 10));
      resolvers.get('usc:26:32(a)::anchor-one')({citeKey: 'usc:26:32(a)', href: '/a', heading: 'Stale First Same-Key Content', snippet: 'Must not overwrite'});
      await new Promise(resolve => setTimeout(resolve, 10));
    });
    const activePreview = dom.window.document.querySelector('[data-citation-preview]');
    assert.ok(activePreview);
    assert.match(activePreview.textContent, /Second Same-Key Content/);
    assert.doesNotMatch(activePreview.textContent, /Stale First Same-Key Content/);
    assert.equal(activePreview.style.top, '328px', 'Tooltip must be positioned against anchor 2, not anchor 1');
    assert.equal(a1.getAttribute('aria-describedby'), null);
    assert.equal(a2.getAttribute('aria-describedby'), activePreview.id);

    // Pointer moving from anchor 2 directly into the tooltip keeps tooltip open, then leaving closes cleanly.
    await act(async () => {
      a2.dispatchEvent(new dom.window.MouseEvent('mouseout', {bubbles: true, relatedTarget: activePreview}));
      await new Promise(resolve => setTimeout(resolve, 25));
    });
    assert.ok(dom.window.document.querySelector('[data-citation-preview]'), 'Moving pointer into tooltip must keep it open');
    await act(async () => {
      activePreview.dispatchEvent(new dom.window.MouseEvent('mouseout', {bubbles: true, relatedTarget: dom.window.document.body}));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null, 'Leaving tooltip must close it');
    assert.equal(a2.getAttribute('aria-describedby'), null);

    // 1b. F9 (r3): Same-anchor rendition change at IDENTICAL offsets must invalidate cached preview AND discard in-flight stale preview!
    const renditionResolvers = new Map();
    const renditionLoads = [];
    const renditionLoader = (citeKey, anchor) => {
      const sha = anchor.getAttribute('data-cite-sha256') || '';
      const key = `${citeKey}::${sha}`;
      renditionLoads.push(key);
      return new Promise(resolve => {
        renditionResolvers.set(key, resolve);
      });
    };
    const renderRendition = (sha, href, label) => root.render(
      React.createElement(React.Fragment, null,
        React.createElement(InlineCitationText, {
          body: 'See 26 U.S.C. 32(a) here.',
          refs: [{start_offset: 4, end_offset: 19, target_path: 'usc:26:32(a)', href, text_sha256: sha, label}],
        }),
        React.createElement(CitationPreviewLayer, {loadPreview: renditionLoader, showDelayMs: 5, hideGraceMs: 10}),
      ),
    );
    await act(async () => {
      renderRendition('sha-v1', '/v1', 'Edition 1');
    });
    const sameAnchor = dom.window.document.querySelector('a[data-cite="usc:26:32(a)"]');
    assert.ok(sameAnchor);
    sameAnchor.getBoundingClientRect = () => ({top: 100, bottom: 120, left: 20, right: 120, width: 100, height: 20, x: 20, y: 100, toJSON: () => ({})});
    await act(async () => {
      sameAnchor.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 15));
    });
    await act(async () => {
      renditionResolvers.get('usc:26:32(a)::sha-v1')({citeKey: 'usc:26:32(a)', href: '/v1', heading: 'Edition 1 Preview', snippet: 'Old text'});
      await new Promise(resolve => setTimeout(resolve, 10));
    });
    assert.match(dom.window.document.querySelector('[data-citation-preview]')?.textContent ?? '', /Edition 1 Preview/);
    assert.ok(sameAnchor.getAttribute('aria-describedby'), 'Open tooltip must set aria-describedby on active anchor');

    // F3 (r4): Re-render SAME offsets to Edition 2 WITHOUT firing mouseout/focusout while Edition 1 card is STILL OPEN!
    // The open tooltip MUST close immediately and strip aria-describedby from the reused anchor.
    await act(async () => {
      renderRendition('sha-v2', '/v2', 'Edition 2');
      await new Promise(resolve => setTimeout(resolve, 15));
    });
    assert.equal(dom.window.document.querySelector('a[data-cite="usc:26:32(a)"]'), sameAnchor, 'Expected React to reuse anchor DOM node at same offsets');
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null, 'Open tooltip must close immediately when reused anchor changes rendition');
    assert.equal(sameAnchor.getAttribute('aria-describedby'), null, 'aria-describedby must be stripped when active anchor changes rendition');

    await act(async () => {
      sameAnchor.dispatchEvent(new dom.window.MouseEvent('mouseover', {bubbles: true}));
      await new Promise(resolve => setTimeout(resolve, 15));
    });
    assert.deepEqual(renditionLoads, ['usc:26:32(a)::sha-v1', 'usc:26:32(a)::sha-v2'], 'Rendition change on same anchor must bypass Edition 1 cache');
    // Before Edition 2 resolves, transition SAME anchor to Edition 3 -> late Edition 2 resolution MUST NOT display on Edition 3!
    await act(async () => {
      renderRendition('sha-v3', '/v3', 'Edition 3');
    });
    await act(async () => {
      renditionResolvers.get('usc:26:32(a)::sha-v2')({citeKey: 'usc:26:32(a)', href: '/v2', heading: 'Stale Edition 2 Preview', snippet: 'Must not show on Edition 3'});
      await new Promise(resolve => setTimeout(resolve, 15));
    });
    assert.equal(dom.window.document.querySelector('[data-citation-preview]'), null, 'Late Edition 2 load must be discarded after same-anchor rendition switched to Edition 3');

    // 2. F1/F7: ArchiveDetail auto-expands verified SelectedText when ?mark= fails exact excerpt resolution:
    // (a) supplementary Unicode ('😀x' vs full '😀xy' with code-point mark 2-3 for 'y');
    // (b) F1 (r4 BLOCKER): stale UTF-16 deep link ('😀XabX', mark=3-4, mt='X', mu='utf16') picks closer first 'X' at [2,3), NOT second 'X' at [5,6)!
    let utf16FallbackLoads = 0;
    await act(async () => {
      root.render(
        React.createElement(ArchiveDetail, {
          entry: {
            document: {list_row: 6, filename: 'Utf16Fallback.html', title: 'Utf16Fallback', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
            detail: {
              link_key: new Uint8Array(8).fill(1),
              saved_body: new Uint8Array(32).fill(2),
              saved_suffix: '.gz',
              saved_bytes: 1200,
              saved_media_type: 'text/html',
              main_content: {selector: 'main', snippet: '😀Xa', text_available: true},
            },
            sources: [],
            recoveries: [],
          },
          mark: '3-4',
          markText: 'X',
          markUnit: 'utf16',
          rawBase: 'https://raw.test/',
          onSelectedText: async () => {
            utf16FallbackLoads += 1;
            return '😀XabX';
          },
          onSelect: () => {},
          onHearing: () => {},
          onOpenSaved: () => {},
        }),
      );
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.equal(utf16FallbackLoads, 1);
    const utf16BodyHtml = dom.window.document.querySelector('[data-inline-citation-body]')?.innerHTML ?? '';
    assert(
      /<span>😀<\/span><mark data-citation-mark="true" class="archive-citation-mark(?:\s+archive-citation-mark-flash)?">X<\/mark><span>abX<\/span>/.test(
        utf16BodyHtml,
      ),
      `Expected UTF-16 fallback to highlight closer first X at [2,3), got: ${utf16BodyHtml}`,
    );
    let emojiLoads = 0;
    await act(async () => {
      root.render(
        React.createElement(ArchiveDetail, {
          entry: {
            document: {list_row: 7, filename: 'Unicode.html', title: 'Unicode', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
            detail: {
              link_key: new Uint8Array(8).fill(1),
              saved_body: new Uint8Array(32).fill(2),
              saved_suffix: '.gz',
              saved_bytes: 1200,
              saved_media_type: 'text/html',
              main_content: {
                selector: 'main',
                snippet: '😀x',
                text_available: true,
              },
            },
            sources: [],
            recoveries: [],
          },
          mark: '2-3',
          markText: 'y',
          rawBase: 'https://raw.test/',
          onSelectedText: async () => {
            emojiLoads += 1;
            return '😀xy';
          },
          onSelect: () => {},
          onHearing: () => {},
          onOpenSaved: () => {},
        }),
      );
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.equal(emojiLoads, 1, 'Unicode excerpt where code-point mark 2-3 exceeds excerpt must auto-load SelectedText');
    const emojiMark = dom.window.document.querySelector('mark[data-citation-mark]');
    assert.ok(emojiMark, 'Expected <mark> on "y" inside auto-loaded full Unicode selected text');
    assert.equal(emojiMark.textContent, 'y');

    // Absent snippet + text_available=true still renders section and auto-loads SelectedText for ?mark=.
    let absentSnippetLoads = 0;
    await act(async () => {
      root.render(
        React.createElement(ArchiveDetail, {
          entry: {
            document: {list_row: 8, filename: 'NoExcerpt.html', title: 'NoExcerpt', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
            detail: {
              link_key: new Uint8Array(8).fill(2),
              saved_body: new Uint8Array(32).fill(3),
              saved_suffix: '.gz',
              saved_bytes: 1200,
              saved_media_type: 'text/html',
              main_content: {
                selector: 'main',
                snippet: null,
                text_available: true,
              },
            },
            sources: [],
            recoveries: [],
          },
          mark: '4-19',
          markText: '26 U.S.C. 32(a)',
          rawBase: 'https://raw.test/',
          onSelectedText: async () => {
            absentSnippetLoads += 1;
            return 'See 26 U.S.C. 32(a) for credit rules.';
          },
          onSelect: () => {},
          onHearing: () => {},
          onOpenSaved: () => {},
        }),
      );
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    assert.equal(absentSnippetLoads, 1, 'Absent excerpt with text_available must auto-load SelectedText for ?mark=');
    const absentSnippetMark = dom.window.document.querySelector('mark[data-citation-mark]');
    assert.ok(absentSnippetMark);
    assert.equal(absentSnippetMark.textContent, '26 U.S.C. 32(a)');
  } finally {
    await act(async () => {
      root.unmount();
    });
    Object.assign(globalThis, prevGlobals);
    dom.window.close();
  }
});

test('BillRedlinePreview renders bounded XSS-safe diffs inside SubjectDetail and preserves ArchiveExplorer ?mark navigation', () => {
  const nav = readArchiveNavigation('?key=1111111111111111&mark=12-30&mt=26+U.S.C.+32&mu=utf16');
  assert.equal(nav.key, '1111111111111111');
  assert.equal(nav.mark, '12-30');
  assert.equal(nav.mt, '26 U.S.C. 32');
  assert.equal(nav.mu, 'utf16');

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
          text_sha256: 'abc123',
          citations: [
            {
              start_offset: 12,
              end_offset: 27,
              citation_text: '26 U.S.C. 32(a)',
              target_path: 'usc:26:32(a)',
              href: '/archive/?q=26+USC+32',
              label: 'Earned income credit',
              source_field: 'snippet',
              text_sha256: 'abc123',
            },
            // Missing source_field -> must be rejected even though offsets are in-bounds.
            {
              start_offset: 0,
              end_offset: 8,
              citation_text: 'Pursuant',
              target_path: 'usc:missing-field',
              href: '/archive/?q=bad1',
              text_sha256: 'abc123',
            },
            // Missing citation_text -> must be rejected even with matching field & digest.
            {
              start_offset: 0,
              end_offset: 8,
              target_path: 'usc:missing-quote',
              href: '/archive/?q=bad2',
              source_field: 'snippet',
              text_sha256: 'abc123',
            },
          ],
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
  assert(!docHtml.includes('data-cite="usc:missing-field"'), 'ArchiveDetail must reject citations omitting source_field');
  assert(!docHtml.includes('data-cite="usc:missing-quote"'), 'ArchiveDetail must reject citations omitting citation_text');
  assert(docHtml.includes('<mark data-citation-mark="true" class="archive-citation-mark">'));

  // F4 UI check: mixed_enactment_relative never renders "Effective on enactment".
  const mixedDateHtml = renderToStaticMarkup(React.createElement(BillRedlinePreview, {
    payload: {
      effective_date_observation: {
        effective_date: null,
        status: 'mixed_enactment_relative',
        has_enactment_relative: true,
      },
      applied_blocks: [
        {target: '26 USC 32(a)', before_text: '$500', after_text: '$750', applied: [{kind: 'strike-insert'}]},
      ],
    },
  }));
  assert(mixedDateHtml.includes('Mixed calendar and enactment-relative dates (see section text)'));
  assert(!mixedDateHtml.includes('Effective on enactment'));

  // F7 unavailable-mark check: post-excerpt ?mark= without text_available shows explicit notice and never mis-highlights excerpt.
  const unavailableMarkHtml = renderToStaticMarkup(React.createElement(ArchiveDetail, {
    entry: {
      document: {list_row: 1, filename: 'Short.html', title: 'Short', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
      detail: {
        link_key: new Uint8Array(8).fill(1),
        saved_body: new Uint8Array(32).fill(2),
        saved_suffix: '.gz',
        saved_bytes: 200,
        saved_media_type: 'text/html',
        main_content: {
          selector: 'main',
          snippet: 'Excerpt mentions section 5 once.',
          text_available: false,
        },
      },
      sources: [],
      recoveries: [],
    },
    mark: '200-209',
    markText: 'section 5',
    rawBase: 'https://raw.test/',
    onSelect: () => {},
    onHearing: () => {},
    onOpenSaved: () => {},
  }));
  assert(unavailableMarkHtml.includes('data-citation-mark-unavailable="true"'));
  assert(!unavailableMarkHtml.includes('<mark '), 'Must not mis-highlight repeated mt quote inside truncated excerpt');

  // F1 (r3 BLOCKER): In-bounds ?mark=0-3 with mismatched ?mt=new on excerpt="old" (no full text)
  // MUST NOT drop markText and highlight "old"; must refuse and render data-citation-mark-unavailable!
  const inBoundsQuoteMismatchHtml = renderToStaticMarkup(React.createElement(ArchiveDetail, {
    entry: {
      document: {list_row: 2, filename: 'Mismatch.html', title: 'Mismatch', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
      detail: {
        link_key: new Uint8Array(8).fill(1),
        saved_body: new Uint8Array(32).fill(2),
        saved_suffix: '.gz',
        saved_bytes: 50,
        saved_media_type: 'text/html',
        main_content: {
          selector: 'main',
          snippet: 'old',
          text_available: false,
        },
      },
      sources: [],
      recoveries: [],
    },
    mark: '0-3',
    markText: 'new',
    rawBase: 'https://raw.test/',
    onSelect: () => {},
    onHearing: () => {},
    onOpenSaved: () => {},
  }));
  assert(inBoundsQuoteMismatchHtml.includes('data-citation-mark-unavailable="true"'));
  assert(!inBoundsQuoteMismatchHtml.includes('<mark '), 'In-bounds quote mismatch must never highlight unrelated excerpt text');

  // F1/F5 (r3): Declared markUnit disambiguates '😀XX' mark=2-3 mt='X', AND declared UTF-16 citation works in ArchiveDetail excerpt!
  const makeUnicodeEntry = (snippet, citations = []) => ({
    document: {list_row: 3, filename: 'DualUnit.html', title: 'DualUnit', format: 'html', date_kind: 'captured', first_captured: '2025-01-02', hidden: false},
    detail: {
      link_key: new Uint8Array(8).fill(1),
      saved_body: new Uint8Array(32).fill(2),
      saved_suffix: '.gz',
      saved_bytes: 50,
      saved_media_type: 'text/html',
      main_content: {selector: 'main', snippet, text_sha256: 'uni123', text_available: false, citations},
    },
    sources: [],
    recoveries: [],
  });
  const cpUnitHtml = renderToStaticMarkup(React.createElement(ArchiveDetail, {
    entry: makeUnicodeEntry('😀XX'),
    mark: '2-3',
    markText: 'X',
    markUnit: 'codepoints',
    rawBase: 'https://raw.test/',
    onSelect: () => {},
    onHearing: () => {},
    onOpenSaved: () => {},
  }));
  const utf16UnitHtml = renderToStaticMarkup(React.createElement(ArchiveDetail, {
    entry: makeUnicodeEntry('😀XX'),
    mark: '2-3',
    markText: 'X',
    markUnit: 'utf16',
    rawBase: 'https://raw.test/',
    onSelect: () => {},
    onHearing: () => {},
    onOpenSaved: () => {},
  }));
  assert(cpUnitHtml.includes('<span>😀X</span><mark data-citation-mark="true" class="archive-citation-mark">X</mark>'));
  assert(utf16UnitHtml.includes('<span>😀</span><mark data-citation-mark="true" class="archive-citation-mark">X</mark><span>X</span>'));

  const utf16CiteHtml = renderToStaticMarkup(React.createElement(ArchiveDetail, {
    entry: makeUnicodeEntry('A😀BC', [{
      start_offset: 3,
      end_offset: 5,
      offset_unit: 'utf16',
      citation_text: 'BC',
      target_path: 'usc:utf16:bc',
      href: '/archive/?q=bc',
      source_field: 'snippet',
      text_sha256: 'uni123',
    }]),
    rawBase: 'https://raw.test/',
    onSelect: () => {},
    onHearing: () => {},
    onOpenSaved: () => {},
  }));
  assert(utf16CiteHtml.includes('data-cite="usc:utf16:bc"'), 'Verified UTF-16 citation must survive ArchiveDetail excerpt window');

  // F2/F3 UI checks: oversized append renders ZERO <del>/<ins> + Diff omitted badge; early-stopped prebuilt model shows unspecified truncation notice.
  const huge = 'Section text remains unchanged here. '.repeat(40);
  const oversizedHtml = renderToStaticMarkup(React.createElement(BillRedlinePreview, {
    payload: [{target: '26 USC 900', before_text: huge, after_text: huge + ' Appended later.', applied: [{kind: 'add-end'}]}],
    options: {maxCharsPerBlock: 300, maxInputCharsPerBlock: 400},
  }));
  assert(oversizedHtml.includes('data-redline-diff-omitted="true"'));
  assert(oversizedHtml.includes('Diff omitted (exceeds preview budget)'));
  assert(!oversizedHtml.includes('<del '), 'Oversized append must never render <del> on identical prefix');
  assert(!oversizedHtml.includes('<ins '), 'Oversized append must never render <ins> on identical prefix');

  const prebuiltEarlyStopHtml = renderToStaticMarkup(React.createElement(BillRedlinePreview, {
    payload: {
      blocks: [{
        target: '26 USC 901',
        targetKind: 'usc',
        targetSource: 'usc',
        actName: null,
        section: '',
        status: 'applied',
        scopeReliability: 'verified',
        isNonUscOrActRelative: false,
        segments: Array.from({length: 1500}, () => ({kind: 'equal', text: 'x'})),
        beforeText: null,
        afterText: null,
        truncated: false,
        omittedChars: 0,
        appliedCount: 1,
        unappliedCount: 0,
        operations: [],
        omittedOpsCount: 0,
        unappliedReasons: [],
        parseWarnings: [],
        notes: [],
        effectiveDate: null,
        effectiveDateStatus: 'none',
        hasEnactmentRelativeDate: false,
        rawExcerpt: '',
      }],
      totalBlocks: 1,
      truncatedBlocks: 0,
      effectiveDate: null,
      effectiveDateStatus: 'none',
      hasEnactmentRelativeDate: false,
      summary: {applied: 1, partial: 0, unapplied: 0, nonDiffable: 0},
    },
    options: {maxCharsPerBlock: 256},
  }));
  assert(prebuiltEarlyStopHtml.includes('additional text omitted for bounded preview'));
  assert(!prebuiltEarlyStopHtml.includes('1 more characters omitted'));

  // F2 (r4) UI check: uninspected trailing blocks show generic omission notice instead of inflated total count.
  const uninspectedBlocksHtml = renderToStaticMarkup(React.createElement(BillRedlinePreview, {
    payload: [
      {target: '26 USC 902', before_text: '$10', after_text: '$20', applied: [{kind: 'strike-insert'}]},
      ...Array.from({length: 200}, () => null),
    ],
    options: {maxBlocks: 1},
  }));
  assert(uninspectedBlocksHtml.includes('(1+)'));
  assert(uninspectedBlocksHtml.includes('Showing first 1 amendment blocks (additional blocks omitted for bounded preview).'));
  assert(!uninspectedBlocksHtml.includes('of 74 amendment blocks'));
});

test('Read passage marks the verified page quote at its window position', async () => {
  const quote = '42 U.S.C. 7411';
  const prefix = `${quote} 😀 See `;
  const content = `${prefix}${quote} for details.`;
  const start = Array.from(prefix).length;
  const mark = {span_start: start, span_end: start + quote.length, matched_text: quote, source_field: 'body', page: 4};
  const url = '/page?' + new URLSearchParams({id: 'archive-documents:key', field: 'body', page: '4',
    configVersion: 'a'.repeat(64), at: '42000', match: quote});
  const payload = {content, start_char: 36_000, quote_mark: mark};
  const serve = data => async () => Response.json(data);
  const response = await readSpicySection(url, {fetcher: serve(payload)});
  assert.deepEqual(response.quoteMark, {range: `${start}-${start + quote.length}`, text: quote});
  for (const changed of [{source_field: 'title'}, {page: 5}, {span_end: 50_000}, {matched_text: 'Other'}]) {
    const read = await readSpicySection(url, {fetcher: serve({...payload, quote_mark: {...mark, ...changed}})});
    assert.equal(read.quoteMark, undefined);
  }
  const pinned = url + '&edition=edition-id&sha256=' + 'b'.repeat(64);
  const wrongDigest = await readSpicySection(pinned, {fetcher: serve({
    ...payload, quote_mark: {...mark, edition_id: 'edition-id', text_sha256: 'c'.repeat(64)},
  })});
  assert.equal(wrongDigest.quoteMark, undefined);

  const dom = new JSDOM('<div id="root"></div>');
  const globals = {
    window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement,
    Element: dom.window.Element, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true,
    fetch: serve(payload),
  };
  const saved = Object.fromEntries(Object.keys(globals).map(key => [key, globalThis[key]]));
  Object.assign(globalThis, globals);
  dom.window.requestAnimationFrame = fn => dom.window.setTimeout(() => fn(0), 0);
  dom.window.cancelAnimationFrame = id => dom.window.clearTimeout(id);
  dom.window.HTMLElement.prototype.scrollIntoView = () => {};
  const root = createRoot(dom.window.document.getElementById('root'));
  try {
    const data = {state: 'ready', query: quote, total: 1, results: [{id: 'archive-documents:key',
      title: 'Retained source', url, kind: 'text'}]};
    await act(async () => root.render(React.createElement(PassageResults, {data})));
    const read = dom.window.document.querySelector('button[aria-expanded="false"]');
    assert.equal(read?.textContent, 'Read passage');
    await act(async () => read.click());
    const rendered = dom.window.document.querySelector('mark[data-citation-mark]');
    assert.equal(rendered?.textContent, quote);
    assert.equal(rendered?.previousElementSibling?.textContent, prefix);
  } finally {
    await act(async () => root.unmount());
    Object.assign(globalThis, saved);
    dom.window.close();
  }
});

test('F3/F5/F6 producer check: readSpicySection handles live SpicyEngine /v1/section, resolves producer-relative links, and respects physical-page vs document scope', async () => {
  // 1. Live SpicyEngine /v1/section shape (no citations array yet) degrades cleanly.
  const liveNoCite = await readSpicySection('/page?id=1', {
    origin: 'https://search.example.test',
    fetcher: async () => new Response(JSON.stringify({
      title: 'Committee Hearing',
      content: 'Witness testified on transit safety.',
      start_char: 0,
      truncated: false,
      release_id: 'abc123',
    }), {status: 200, headers: {'Content-Type': 'application/json'}}),
  });
  assert.equal(liveNoCite.state, 'ready');
  assert.equal(liveNoCite.content, 'Witness testified on transit safety.');
  assert.equal(liveNoCite.citations, undefined);

  // 2. Document-wide /v1/record section with start_char=100 + non-ASCII char resolves producer-relative /passage AND /v1/record URLs against origin.
  const windowed = await readSpicySection('/v1/record?id=2', {
    origin: 'https://search.example.test',
    fetcher: async () => new Response(JSON.stringify({
      title: 'Hearing Section',
      content: 'A😀 26 U.S.C. 32(a) and 42 U.S.C. 1396a details.',
      start_char: 100,
      text_sha256: 'deadbeef',
      source_field: 'content',
      citation_occurrences: [
        // Python code-point offset in document: 'A'(100) '😀'(101) ' '(102) '26 U.S.C. 32(a)'(103..118) ' and '(118..123) '42 U.S.C. 1396a'(123..138)
        {span_start: 103, span_end: 118, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:26:32(a)', url: '/passage?id=9', source_field: 'content', text_sha256: 'deadbeef'},
        {span_start: 123, span_end: 138, matched_text: '42 U.S.C. 1396a', cited_reference: 'usc:42:1396a', url: '/v1/record?id=10', source_field: 'content', text_sha256: 'deadbeef'},
        {span_start: 10, span_end: 20, matched_text: 'before window', cited_reference: 'usc:1:1', url: '/page?id=1', source_field: 'content', text_sha256: 'deadbeef'},
        {span_start: 103, span_end: 118, matched_text: 'stale sha', cited_reference: 'usc:1:2', url: '/page?id=2', source_field: 'content', text_sha256: '00000000'},
        {span_start: 103, span_end: 118, matched_text: 'missing digest', cited_reference: 'usc:1:3', url: '/page?id=3', source_field: 'content'},
      ],
    }), {status: 200, headers: {'Content-Type': 'application/json'}}),
  });
  assert.equal(windowed.state, 'ready');
  assert.equal(windowed.citations?.length, 2);
  assert.equal(windowed.citations?.[0].start_offset, 3);
  assert.equal(windowed.citations?.[0].end_offset, 18);
  assert.equal(windowed.citations?.[0].target_path, 'usc:26:32(a)');
  assert.equal(windowed.citations?.[0].href, 'https://search.example.test/passage?id=9');
  assert.equal(windowed.citations?.[1].href, 'https://search.example.test/v1/record?id=10');

  // 2b. F5 (r3): Missing start_char, missing source_field, or missing text_sha256 degrades cleanly to plain text (citations === undefined).
  for (const incomplete of [
    {label: 'missing start_char', body: {content: 'See 26 U.S.C. 32(a).', source_field: 'content', text_sha256: 'deadbeef'}},
    {label: 'missing source_field', body: {content: 'See 26 U.S.C. 32(a).', start_char: 0, text_sha256: 'deadbeef'}},
    {label: 'missing text_sha256', body: {content: 'See 26 U.S.C. 32(a).', start_char: 0, source_field: 'content'}},
  ]) {
    const res = await readSpicySection('/v1/record?id=99', {
      origin: 'https://search.example.test',
      fetcher: async () => new Response(JSON.stringify({
        title: 'Incomplete',
        ...incomplete.body,
        citation_occurrences: [
          {span_start: 4, span_end: 19, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:26:32(a)', url: '/passage?id=9', source_field: 'content', text_sha256: 'deadbeef'},
        ],
      }), {status: 200, headers: {'Content-Type': 'application/json'}}),
    });
    assert.equal(res.state, 'ready', incomplete.label);
    assert.equal(res.citations, undefined, `Incomplete section identity (${incomplete.label}) must not emit rich citations`);
  }

  // 3. Physical /page read supports SpicyEngine's real page + UTF-8 page_byte_start/page_byte_end (including multibyte '§'/'😀'),
  // checks page/field/digest from URL params when omitted in payload, declines doc-only spans and wrong pages, and fails closed at start_char > 0.
  const pageContent = 'See § 😀 26 U.S.C. 32(a) on page 4.';
  // UTF-8 bytes: 'See '(4) + '§'(2) + ' '(1) + '😀'(4) + ' '(1) = 12; '26 U.S.C. 32(a)' = 15 -> [12, 27]
  const pageSection = await readSpicySection('/page?id=3&field=body&page=4&sha256=feedface', {
    origin: 'https://search.example.test',
    fetcher: async () => new Response(JSON.stringify({
      title: 'Page 4',
      content: pageContent,
      start_char: 0,
      citation_occurrences: [
        // Document-wide span only -> declined on physical /page read!
        {page: 4, span_start: 8, span_end: 23, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:doc-only', url: '/page?id=4', source_field: 'body', text_sha256: 'feedface'},
        // Wrong physical page -> declined!
        {page: 5, page_byte_start: 12, page_byte_end: 27, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:wrong-page', url: '/page?id=5', source_field: 'body', text_sha256: 'feedface'},
        // Quotationless occurrence -> declined!
        {page: 4, page_byte_start: 12, page_byte_end: 27, cited_reference: 'usc:no-quote', url: '/page?id=6', source_field: 'body', text_sha256: 'feedface'},
        // Exact physical page UTF-8 byte coordinates -> accepted and resolved against search origin!
        {page: 4, page_byte_start: 12, page_byte_end: 27, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:page-local', url: '/page?id=7&field=body&page=4', source_field: 'body', text_sha256: 'feedface'},
      ],
    }), {status: 200, headers: {'Content-Type': 'application/json'}}),
  });
  assert.equal(pageSection.state, 'ready');
  assert.equal(pageSection.citations?.length, 1);
  assert.equal(pageSection.citations?.[0].target_path, 'usc:page-local');
  assert.equal(pageSection.citations?.[0].href, 'https://search.example.test/page?id=7&field=body&page=4');
  assert.equal(
    pageContent.slice(pageSection.citations[0].start_offset, pageSection.citations[0].end_offset),
    '26 U.S.C. 32(a)',
  );

  // Mid-page slice (start_char > 0) with page_byte_start/end fails closed cleanly rather than mis-slicing.
  const midPageSection = await readSpicySection('/page?id=3&field=body&page=4&sha256=feedface', {
    origin: 'https://search.example.test',
    fetcher: async () => new Response(JSON.stringify({
      title: 'Page 4',
      content: pageContent,
      start_char: 20,
      citation_occurrences: [
        {page: 4, page_byte_start: 12, page_byte_end: 27, matched_text: '26 U.S.C. 32(a)', cited_reference: 'usc:page-mid', url: '/page?id=8', source_field: 'body', text_sha256: 'feedface'},
      ],
    }), {status: 200, headers: {'Content-Type': 'application/json'}}),
  });
  assert.equal(midPageSection.state, 'ready');
  assert.equal(midPageSection.citations?.length, 0);

  // 4. F7 (r4): Conflicting response vs /page URL pins (source_field, text_sha256, or page) degrade cleanly to plain text.
  for (const conflict of [
    {label: 'conflicting source_field', body: {source_field: 'other_field', text_sha256: 'feedface', page: 4}},
    {label: 'conflicting text_sha256', body: {source_field: 'body', text_sha256: '00000000', page: 4}},
    {label: 'conflicting page', body: {source_field: 'body', text_sha256: 'feedface', page: 9}},
  ]) {
    const res = await readSpicySection('/page?id=3&field=body&page=4&sha256=feedface', {
      origin: 'https://search.example.test',
      fetcher: async () => new Response(JSON.stringify({
        title: 'Conflicting Page',
        content: pageContent,
        start_char: 0,
        ...conflict.body,
        citation_occurrences: [
          {
            page: conflict.body.page,
            page_byte_start: 12,
            page_byte_end: 27,
            matched_text: '26 U.S.C. 32(a)',
            cited_reference: 'usc:conflict',
            url: '/page?id=9',
            source_field: conflict.body.source_field,
            text_sha256: conflict.body.text_sha256,
          },
        ],
      }), {status: 200, headers: {'Content-Type': 'application/json'}}),
    });
    assert.equal(res.state, 'ready', conflict.label);
    assert.equal(res.content, pageContent, conflict.label);
    assert.equal(res.citations, undefined, `Response vs URL ${conflict.label} must degrade to plain text`);
  }
});

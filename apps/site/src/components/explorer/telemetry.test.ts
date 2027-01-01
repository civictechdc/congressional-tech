import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import {
  TELEMETRY_ENDPOINT,
  classifyErrorStatus,
  classifyOutboundTarget,
  classifyReferrer,
  createTelemetry,
  currentArchiveRouteTemplate,
  extractHttpStatus,
  extractUrlHost,
  isTelemetryAllowedLocation,
  newSearchId,
  scrubArchiveQuery,
} from './telemetry.ts';

test('strict prod gate allows only civictechdc.github.io under /congressional-tech and blocks local/other origins', () => {
  const blocked = [
    null,
    undefined,
    { hostname: 'localhost', pathname: '/congressional-tech/archive/' },
    { hostname: '127.0.0.1', pathname: '/congressional-tech/archive/' },
    { hostname: 'example.com', pathname: '/congressional-tech/archive/' },
    { hostname: 'spicygov.ai', pathname: '/congressional-tech/archive/' },
    { hostname: 'civictechdc.github.io', pathname: '/' },
    { hostname: 'civictechdc.github.io', pathname: '/other-repo/' },
    { hostname: 'civictechdc.github.io', pathname: '/congressional-tech-staging/' },
  ];

  for (const loc of blocked) {
    assert.equal(isTelemetryAllowedLocation(loc), false, `Expected blocked: ${JSON.stringify(loc)}`);
    const sent: Array<{ url: string; data: string }> = [];
    const client = createTelemetry({
      location: loc ?? null,
      sendBeacon: (url, data) => {
        sent.push({ url, data });
        return true;
      },
    });
    assert.equal(client.isEnabled(), false);
    assert.equal(client.trackViewOpen({ surface: 'archive', route_template: '/archive/documents' }), false);
    assert.equal(sent.length, 0);
  }

  // Missing sendBeacon disables delivery even on production location.
  const noBeacon = createTelemetry({
    location: { hostname: 'civictechdc.github.io', pathname: '/congressional-tech/archive/' },
    sendBeacon: null,
  });
  assert.equal(noBeacon.isEnabled(), false);
  assert.equal(noBeacon.trackViewOpen({ surface: 'archive', route_template: '/archive/documents' }), false);

  const allowedPaths = [
    '/congressional-tech',
    '/congressional-tech/',
    '/congressional-tech/archive/',
    '/congressional-tech/archive/search/',
  ];
  for (const pathname of allowedPaths) {
    const sent: Array<{ url: string; data: string }> = [];
    const client = createTelemetry({
      location: { hostname: 'civictechdc.github.io', pathname },
      sendBeacon: (url, data) => {
        sent.push({ url, data });
        return true;
      },
    });
    assert.equal(client.isEnabled(), true, pathname);
    assert.equal(client.trackViewOpen({ surface: 'archive', route_template: '/archive/documents' }), true);
    assert.equal(sent.length, 1);
    assert.equal(sent[0].url, TELEMETRY_ENDPOINT);
    assert.equal(typeof sent[0].data, 'string');
    const parsed = JSON.parse(sent[0].data);
    assert.equal(parsed.event, 'view_open');
    assert.equal(parsed.surface, 'archive');
    assert.equal(parsed.route_template, '/archive/documents');
  }
});

test('URL-lookup scrubbing strips paths, query params, tokens, credentials, and raw IPs down to url:<host>', () => {
  assert.equal(scrubArchiveQuery('https://secret.gov/doc?token=abc'), 'url:secret.gov');
  assert.equal(
    scrubArchiveQuery('https://user:pass@docs.house.gov:8443/meetings/SY/file.pdf?api_key=secret#page=2'),
    'url:docs.house.gov',
  );
  assert.equal(
    scrubArchiveQuery('check https://www.congress.gov/bill/118?secret=12345 please'),
    'url:www.congress.gov',
  );
  assert.equal(scrubArchiveQuery('http://192.168.1.50/internal?token=abc'), '[redacted]');
  assert.equal(scrubArchiveQuery('http://[::1]:8080/secret'), '[redacted]');
  assert.equal(extractUrlHost('https://secret.gov/doc?token=abc'), 'secret.gov');
  assert.equal(extractUrlHost('http://10.0.0.1/admin'), '');
  assert.equal(extractUrlHost('javascript:alert(1)'), '');

  // Idempotent on already-scrubbed url:<host> values.
  assert.equal(scrubArchiveQuery('url:docs.house.gov'), 'url:docs.house.gov');

  // Leading dots, consecutive dots, and zero-alphanumeric hosts are rejected; trailing dots trim cleanly.
  assert.equal(extractUrlHost('https://.secret.gov/path'), '');
  assert.equal(extractUrlHost('https://a..b.gov/path'), '');
  assert.equal(extractUrlHost('https://---/path'), '');
  assert.equal(extractUrlHost('https://docs.house.gov./meetings'), 'docs.house.gov');

  // Linear-time ReDoS regression guard on pathological dot inputs (< 20 ms).
  const pathological = 'http://' + '.'.repeat(20000) + 'a';
  const t0 = performance.now();
  const hostResult = extractUrlHost(pathological);
  const scrubResult = scrubArchiveQuery(pathological);
  const elapsedMs = performance.now() - t0;
  assert.equal(hostResult, '');
  assert.equal(scrubResult, '[redacted]');
  assert.ok(elapsedMs < 20, `Expected linear-time handling (< 20ms), got ${elapsedMs.toFixed(2)}ms`);
});

test('ZIP and PII scrubbing protects personal data while preserving civic negative controls', () => {
  // Standalone 5-digit and delimited 9-digit ZIPs -> zip:<3>xx
  assert.equal(scrubArchiveQuery('20001'), 'zip:200xx');
  assert.equal(scrubArchiveQuery('20001-1234'), 'zip:200xx');
  assert.equal(scrubArchiveQuery('20001 1234'), 'zip:200xx');
  assert.equal(scrubArchiveQuery('district zip=90210 hearing'), 'district zip=902xx hearing');
  assert.equal(scrubArchiveQuery('office 10001-2345 testimony'), 'office zip:100xx testimony');

  // Emails, SSNs, phones, street addresses -> [redacted]
  assert.equal(scrubArchiveQuery('contact jane.doe@example.org about bill'), 'contact [redacted] about bill');
  assert.equal(scrubArchiveQuery('ssn 123-45-6789'), 'ssn [redacted]');
  assert.equal(scrubArchiveQuery('id 123456789'), 'id [redacted]');
  assert.equal(scrubArchiveQuery('call (202) 555-0199 now'), 'call [redacted] now');
  assert.equal(scrubArchiveQuery('call 202-555-0199'), 'call [redacted]');
  assert.equal(scrubArchiveQuery('call +1 202 555 0199'), 'call [redacted]');
  assert.equal(scrubArchiveQuery('1600 Pennsylvania Ave'), '[redacted]');
  assert.equal(scrubArchiveQuery('123 Main St'), '[redacted]');
  assert.equal(scrubArchiveQuery('45 Oak Court'), '[redacted]');

  // Civic negative controls MUST remain intact
  assert.equal(scrubArchiveQuery('2024 Supreme Court'), '2024 supreme court');
  assert.equal(scrubArchiveQuery('HR 7866'), 'hr 7866');
  assert.equal(scrubArchiveQuery('42 U.S.C. 7401'), '42 u.s.c. 7401');
  assert.equal(scrubArchiveQuery('40 CFR 60'), '40 cfr 60');
  assert.equal(scrubArchiveQuery('P.L. 117-58'), 'p.l. 117-58');
  assert.equal(scrubArchiveQuery('2024 polling place'), '2024 polling place');
  assert.equal(scrubArchiveQuery('2024 voter registration drive'), '2024 voter registration drive');
  assert.equal(scrubArchiveQuery('118001'), '118001');

  // Length capped at 120 characters
  const longQuery = 'congressional hearing oversight '.repeat(10);
  assert.ok(scrubArchiveQuery(longQuery).length <= 120);
});

test('search_id links search and result_click events, strips query_norm off non-search events, and fails safely', () => {
  const idA = newSearchId();
  const idB = newSearchId();
  assert.match(idA, /^[a-z0-9]{8,16}$/);
  assert.match(idB, /^[a-z0-9]{8,16}$/);
  assert.notEqual(idA, idB);

  const sent: Array<Record<string, unknown>> = [];
  const client = createTelemetry({
    location: { hostname: 'civictechdc.github.io', pathname: '/congressional-tech/archive/' },
    sendBeacon: (url, data) => {
      assert.equal(url, TELEMETRY_ENDPOINT);
      sent.push(JSON.parse(data));
      return true;
    },
  });

  client.trackSearch({
    surface: 'archive',
    route_template: '/archive/documents',
    engine_path: 'spicyengine',
    query_norm: 'https://secret.gov/doc?token=abc',
    result_count: 14,
    latency_ms: 42.6,
    status: 'ok',
    search_id: idA,
    filters: 'mode=passages',
  });

  client.trackResultClick({
    surface: 'archive',
    route_template: '/archive/documents',
    result_kind: 'passage',
    item_id: 'a1b2c3d4e5f60708',
    rank: 2,
    search_id: idA,
    // Even if accidentally supplied, query_norm is stripped from non-search events.
    query_norm: 'should not be sent',
  });

  client.trackAction({
    surface: 'archive',
    route_template: '/archive/document?secret=1',
    action_name: 'open_proof',
    item_id: 'https://docs.house.gov/private?token=xyz',
  });

  // Pre-truncation URL extraction (embedded URL, long-userinfo URL > 96 chars) and IP/SSN rejection in item_id.
  client.trackAction({
    surface: 'archive',
    action_name: 'outbound_source',
    item_id: 'prefix https://secret.gov/doc?token=abc',
  });
  client.trackAction({
    surface: 'archive',
    action_name: 'outbound_source',
    item_id: 'https://' + 'u'.repeat(90) + ':p@secret.gov/doc?token=abc',
  });
  client.trackAction({
    surface: 'archive',
    action_name: 'outbound_source',
    item_id: 'prefix http://192.168.1.50/secret?k=1',
  });
  client.trackAction({
    surface: 'archive',
    action_name: 'outbound_source',
    item_id: '192.168.1.50',
  });
  client.trackAction({
    surface: 'archive',
    action_name: 'outbound_source',
    item_id: '2001:db8::1',
  });
  client.trackAction({
    surface: 'archive',
    action_name: 'outbound_source',
    item_id: '123456789',
  });
  client.trackAction({
    surface: 'archive',
    action_name: 'open_proof',
    item_id: 'row:42',
  });

  assert.equal(sent.length, 10);
  assert.deepEqual(sent[0], {
    event: 'search',
    surface: 'archive',
    route_template: '/archive/documents',
    engine_path: 'spicyengine',
    query_norm: 'url:secret.gov',
    result_count: 14,
    latency_ms: 43,
    status: 'ok',
    search_id: idA,
    filters: 'mode=passages',
  });
  assert.deepEqual(sent[1], {
    event: 'result_click',
    surface: 'archive',
    route_template: '/archive/documents',
    result_kind: 'passage',
    item_id: 'a1b2c3d4e5f60708',
    rank: 2,
    search_id: idA,
  });
  assert.deepEqual(sent[2], {
    event: 'action',
    surface: 'archive',
    route_template: '/archive/document',
    action_name: 'open_proof',
    item_id: 'docs.house.gov',
  });
  assert.equal(sent[3].item_id, 'secret.gov');
  assert.equal(sent[4].item_id, 'secret.gov');
  assert.equal(sent[5].item_id, undefined);
  assert.equal(sent[6].item_id, undefined);
  assert.equal(sent[7].item_id, undefined);
  assert.equal(sent[8].item_id, undefined);
  assert.equal(sent[9].item_id, 'row:42');

  // Throwing sendBeacon fails silently without console.error.
  let consoleErrors = 0;
  const origError = console.error;
  console.error = () => {
    consoleErrors += 1;
  };
  try {
    const throwing = createTelemetry({
      location: { hostname: 'civictechdc.github.io', pathname: '/congressional-tech/archive/' },
      sendBeacon: () => {
        throw new Error('blocked by browser');
      },
    });
    assert.equal(throwing.trackAction({ surface: 'archive', action_name: 'copy_sql' }), false);
    assert.equal(consoleErrors, 0);
  } finally {
    console.error = origError;
  }
});

test('referrer, outbound, error, and route template classifiers return low-cardinality safe values', () => {
  assert.equal(classifyReferrer(''), 'direct');
  assert.equal(classifyReferrer('https://civictechdc.github.io/congressional-tech/'), 'internal');
  assert.equal(classifyReferrer('https://spicygov.ai/bills/118-hr-1?x=1'), 'estate:spicygov.ai');
  assert.equal(classifyReferrer('https://vote.civictechdc.org/states/dc'), 'estate:vote.civictechdc.org');
  assert.equal(classifyReferrer('https://www.google.com/search?q=secret'), 'search');
  assert.equal(classifyReferrer('https://github.com/civictechdc/congressional-tech'), 'github');
  assert.equal(classifyReferrer('https://www.congress.gov/committees'), 'gov');
  assert.equal(classifyReferrer('https://news.ycombinator.com/item?id=1'), 'social');
  assert.equal(classifyReferrer('https://example.org/blog/post?ref=1'), 'external');

  assert.deepEqual(classifyOutboundTarget('https://spicygov.ai/#/entity/bill/118-hr-1'), {
    action_name: 'cross_site',
    host: 'spicygov.ai',
  });
  assert.deepEqual(classifyOutboundTarget('https://www.youtube.com/watch?v=abc123&t=40s'), {
    action_name: 'outbound_source',
    host: 'www.youtube.com',
  });
  assert.equal(classifyOutboundTarget('javascript:alert(1)'), null);
  assert.equal(classifyOutboundTarget('http://192.168.1.50/report.pdf'), null);
  assert.equal(classifyOutboundTarget('http://[::1]:8080/report.pdf'), null);

  assert.equal(extractHttpStatus(new Error('Search service returned HTTP 503')), 503);
  assert.equal(classifyErrorStatus(new Error('Search service returned HTTP 503')), 'http_error');
  assert.equal(classifyErrorStatus(new Error('The archive release changed. Reload this page.')), 'release_changed');
  assert.equal(classifyErrorStatus(new Error('The archive stopped loading. Try again.')), 'worker_error');
  assert.equal(classifyErrorStatus(new TypeError('Failed to fetch')), 'network_error');

  assert.equal(
    currentArchiveRouteTemplate({ pathname: '/congressional-tech/archive/', search: '?tab=hearings&hearing=118001' }),
    '/archive/hearing',
  );
  assert.equal(
    currentArchiveRouteTemplate({ pathname: '/congressional-tech/archive/', search: '?key=a1b2c3d4e5f60708' }),
    '/archive/document',
  );
  assert.equal(
    currentArchiveRouteTemplate({ pathname: '/congressional-tech/archive/', search: '?tab=witnesses' }),
    '/archive/witnesses',
  );
  assert.equal(
    currentArchiveRouteTemplate({ pathname: '/congressional-tech/archive/search/', search: '' }),
    '/archive/search',
  );
});

test('telemetry module stays strictly main-thread, cookie-free, and zero-storage', async () => {
  const source = await readFile(new URL('./telemetry.ts', import.meta.url), 'utf8');
  const codeOnly = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.doesNotMatch(codeOnly, /\bnew\s+Worker\b/);
  assert.doesNotMatch(codeOnly, /\bSharedWorker\b/);
  assert.doesNotMatch(codeOnly, /\blocalStorage\b/);
  assert.doesNotMatch(codeOnly, /\bsessionStorage\b/);
  assert.doesNotMatch(codeOnly, /\bindexedDB\b/);
  assert.doesNotMatch(codeOnly, /\bdocument\.cookie\b/);
  assert.doesNotMatch(codeOnly, /\bconsole\.error\b/);
});

test('createArchiveClient emits data_perf only once on initial info boot, never on subsequent requests', async () => {
  const sent: Array<Record<string, unknown>> = [];
  const globals = globalThis as any;
  const prevWindow = globals.window;
  const prevNavigatorDesc = Object.getOwnPropertyDescriptor(globals, 'navigator');
  const prevWorker = globals.Worker;

  const releaseId = 'ab'.repeat(32);
  globals.window = {
    location: {
      hostname: 'civictechdc.github.io',
      pathname: '/congressional-tech/archive/',
      search: '',
    },
  };
  Object.defineProperty(globals, 'navigator', {
    configurable: true,
    value: {
      sendBeacon: (_url: string, data: string) => {
        sent.push(JSON.parse(data));
        return true;
      },
    },
  });
  globals.Worker = class FakeWorker {
    onmessage: ((event: { data: unknown }) => void) | null = null;
    onerror: unknown = null;
    onmessageerror: unknown = null;
    addEventListener() {}
    postMessage(msg: { id: number; url: string }) {
      queueMicrotask(() => {
        this.onmessage?.({
          data: {
            id: msg.id,
            releaseId,
            result: msg.url === '/info' ? { releaseId, count: 10, facets: [] } : { total: 1, rows: [] },
          },
        });
      });
    }
    terminate() {}
  };

  try {
    const { createArchiveClient } = await import('./reader/archive-client.ts');
    const client = createArchiveClient('https://archive.test/manifest.json', 'https://archive.test/', () => {});
    try {
      await client.request('info', { view: 'workspace' });
      await client.request('info', { view: 'workspace' });
      await client.request('search', { text: 'budget' });
      await client.request('entry', { index: 0 });
      await client.request('entities', { kind: 'meetings' });
    } finally {
      client.dispose();
    }

    const perfEvents = sent.filter(e => e.event === 'data_perf');
    assert.equal(perfEvents.length, 1, 'data_perf must fire only once on cold archive boot');
    assert.equal(perfEvents[0].engine_path, 'archive-worker');
    assert.equal(perfEvents[0].item_id, releaseId.slice(0, 16));
    assert.equal(perfEvents[0].status, 'ok');

    // Verify single cold-boot latch holds even when pointer fetch (selectedRelease) runs before info.
    sent.length = 0;
    const prevFetch = globals.fetch;
    globals.fetch = async (url: string) => {
      if (String(url).endsWith('manifest.json')) {
        return Response.json({ release_id: releaseId });
      }
      return new Response('not found', { status: 404 });
    };
    const pilotClient = createArchiveClient(
      'https://archive.test/manifest.json',
      'https://archive.test/',
      () => {},
      'https://archive.test/selector.json',
      true,
    );
    try {
      await pilotClient.request('entry', { key: '0123456789abcdef' }).catch(() => {});
      await pilotClient.request('info', { view: 'workspace' });
    } finally {
      pilotClient.dispose();
      globals.fetch = prevFetch;
    }
    const pilotPerfEvents = sent.filter(e => e.event === 'data_perf');
    assert.equal(pilotPerfEvents.length, 1, 'cold-boot latch must emit at most one data_perf across pointer + info');
  } finally {
    if (prevWindow === undefined) delete globals.window;
    else globals.window = prevWindow;
    if (prevNavigatorDesc) Object.defineProperty(globals, 'navigator', prevNavigatorDesc);
    else delete globals.navigator;
    if (prevWorker === undefined) delete globals.Worker;
    else globals.Worker = prevWorker;
  }
});

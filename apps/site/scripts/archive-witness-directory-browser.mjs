/** Measure the built Witnesses directory against a checksum-verified release.
 * --release DIR --dist DIR (or --page-url URL) --expected-total N --output FILE.
 * Optionally pass --cases FILE to check a release's known search/profile routes.
 */
import assert from 'node:assert/strict';
import {readFile, writeFile} from 'node:fs/promises';
import {performance} from 'node:perf_hooks';
import {ARCHIVE_ORIGIN, browserDependency, heapSampler, routeArchiveOrigin} from './archive-browser.mjs';
import {setTimeout as delay} from 'node:timers/promises';
import {startArchiveServer} from './archive-server.mjs';
import {argumentsMap} from './archive-targets.mjs';

const args = argumentsMap(process.argv.slice(2));
const expectedTotal = Number(args['expected-total']);
assert(args.release && args.output && (args.dist || args['page-url']) && Number.isSafeInteger(expectedTotal) && expectedTotal >= 0);
const cases = args.cases ? JSON.parse(await readFile(args.cases, 'utf8')) : null;
const server = await startArchiveServer({release: args.release, siteDist: args.dist});
const url = new URL(args['page-url'] || server.pageUrl);
url.searchParams.set('tab', 'witnesses');
const {chromium} = browserDependency('playwright');
const browser = await chromium.launch({headless: true, executablePath: args['browser-executable']});
try {
  const context = await browser.newContext();
  await routeArchiveOrigin(context, server);
  const archiveLatencyMs = Number(args['archive-latency-ms'] ?? 0);
  assert(Number.isFinite(archiveLatencyMs) && archiveLatencyMs >= 0);
  let delayedRequests = 0;
  if (archiveLatencyMs) {
    await context.route(u => u.origin === ARCHIVE_ORIGIN && u.pathname.startsWith('/viewer-publications/'), async route => {
      await delay(archiveLatencyMs);
      delayedRequests++;
      await route.fallback();
    });
  }
  const page = await context.newPage();
  page.setDefaultTimeout(120_000);
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const externalLookupRequests = [];
  context.on('request', request => {
    if (/\/spicyentities\/|\/witness-profiles\//.test(new URL(request.url()).pathname)) {
      externalLookupRequests.push(request.url());
    }
  });
  const results = page.locator('[data-archive-entity-tab="witnesses"]');
  const total = results.locator('[data-archive-entity-total]');
  const samples = [];
  async function measure(name, action) {
    const firstRequest = server.state.requests.length;
    const sampler = heapSampler(browser, page);
    await sampler.ready;
    try {
      const start = performance.now();
      await action();
      const elapsedMs = Math.round(performance.now() - start);
      const requests = server.state.requests.slice(firstRequest).filter(req => req.path.includes('/data/archive/'));
      const bytesByFile = {};
      for (const req of requests) {
        const file = req.path.split('/').at(-1);
        bytesByFile[file] = (bytesByFile[file] ?? 0) + req.end - req.start + 1;
      }
      samples.push({
        name, elapsedMs, archiveRequests: requests.length,
        archiveBytes: requests.reduce((n, r) => n + r.end - r.start + 1, 0),
        bytesByFile, ...await sampler.stop(),
      });
    } finally {
      await sampler.stop().catch(() => {});
    }
  }
  await measure('cold-directory', async () => {
    await page.goto(url.href, {waitUntil: 'domcontentloaded'});
    await total.waitFor();
    if (cases?.legacy) assert.match(await total.innerText(), /witness records?$/i);
    assert.equal((await total.innerText()).match(/[\d,]+/)[0].replaceAll(',', ''), String(expectedTotal));
    assert.equal(await page.locator('[data-archive-ready=true]').getAttribute('data-archive-release'), server.manifest.release_id);
  });
  const labels = () => results.locator('li .archive-document strong').allTextContents();
  const firstPage = await labels();
  assert(firstPage.length > 0);
  async function pageForward() {
    await results.getByRole('button', {name: 'Next'}).click();
    await results.getByText(/^31–/).waitFor();
  }
  if (expectedTotal > firstPage.length) {
    await measure('warm-next-page', pageForward);
    const nextPage = await labels();
    assert.notDeepEqual(firstPage, nextPage);
    await results.getByRole('button', {name: 'Previous'}).click();
    await results.getByText(/^1–/).waitFor();
    assert.deepEqual(await labels(), firstPage);
  }
  assert.deepEqual(externalLookupRequests, [], 'Browsing the directory triggered an external profile fetch.');
  const directoryChecks = [];
  for (const item of cases?.searches ?? []) {
    const search = page.getByRole('searchbox');
    await search.fill(item.term);
    await page.getByRole('button', {name: 'Search', exact: true}).click();
    if (item.total !== undefined) {
      const expectedLabel = item.total.toLocaleString('en-US') + (item.total === 1 ? ' witness' : ' witnesses');
      await total.filter({hasText: new RegExp('^' + expectedLabel + '$')}).waitFor();
    }
    const hit = results.locator('li').filter({hasText: item.context}).locator('.archive-document').filter({has: page.getByText(item.name, {exact: true})});
    await hit.click();
    await page.waitForURL(u => u.searchParams.get(item.kind) === item.key);
    await page.locator('[data-archive-entity="' + item.kind + '"]').waitFor();
    if (item.followEvidence) {
      const profile = page.locator('[data-archive-entity="person"]');
      const appearance = profile.locator('li').filter({has: page.locator('button.explorer-text-button strong')})
        .getByRole('button', {name: 'Appearance'}).first();
      await appearance.click();
      const witness = page.locator('[data-archive-entity="witness"]');
      const sourceHearing = witness.locator('.archive-entity-list li button.explorer-text-button').filter({has: page.locator('strong')}).first();
      await sourceHearing.click();
      await page.locator('[data-archive-entity="hearing"]').waitFor();
      await page.goBack();
      await witness.waitFor();
      await page.goBack();
      await profile.waitFor();
    }
    if (item.documentWitness) {
      const profile = page.locator('[data-archive-entity="person"]');
      const first = profile.locator(
        '[data-witness-appearance] [data-witness-document], [aria-label="Shared appearance documents"] [data-witness-document]',
      ).first();
      const title = await first.getAttribute('data-witness-document-title');
      assert.ok(title, 'Document buttons retain the title shown on the original record.');
      await first.click();
      const detail = page.locator('[data-archive-detail]');
      await detail.getByRole('heading', {name: title, exact: true}).waitFor();
      await detail.getByRole('button', {name: new RegExp(item.documentWitness)}).first().click();
      await page.waitForURL(u => Boolean(u.searchParams.get('witness')));
      const witnessParams = new URL(page.url()).searchParams;
      assert(item.documentWitnessKeys.includes(witnessParams.get('witness')), 'Document must link to its original witness.');
      assert.equal(witnessParams.get('person'), null, 'The document source witness must open without the previous person.');
      await page.locator('[data-archive-entity="witness"]').getByRole('heading', {name: new RegExp(item.documentWitness)}).waitFor();
      await page.goBack();
      await detail.waitFor();
      await page.goBack();
      await profile.waitFor();
    }
    await page.goBack();
    await results.waitFor();
    directoryChecks.push({term: item.term, kind: item.kind, key: item.key, documentWitness: item.documentWitness});
  }
  for (const check of cases?.filters ?? []) {
    const scopedUrl = new URL(url);
    for (const [k,v] of Object.entries(check.params)) scopedUrl.searchParams.set(k,v);
    await page.goto(scopedUrl.href, {waitUntil: 'domcontentloaded'});
    await total.waitFor();
    assert.equal(Number((await total.innerText()).match(/[\d,]+/)[0].replaceAll(',', '')), check.total, 'Wrong filtered total: ' + JSON.stringify(check.params));
    if (check.hearings !== undefined) {
      assert.equal(await results.locator('.archive-row-format').innerText(), check.hearings + (check.hearings === 1 ? ' listed hearing' : ' listed hearings'));
    }
  }
  if (cases?.returnToResults) {
    const origin = new URL(url.href);
    for (const [k, v] of Object.entries(cases.returnToResults)) origin.searchParams.set(k, v);
    await page.goto(origin.href, {waitUntil: 'domcontentloaded'});
    await results.waitFor();
    const before = await labels();
    await results.locator('li .archive-document').first().click();
    await page.getByRole('button', {name: /Back to witnesses$/}).click();
    await results.waitFor();
    const restored = new URL(page.url());
    for (const [k, v] of origin.searchParams) assert.equal(restored.searchParams.get(k), v);
    assert.deepEqual(await labels(), before);
  }
  for (const merge of cases?.verifiedMerges ?? []) {
    const old = new URL(url);
    old.searchParams.set('person', merge.prior);
    await page.goto(old.href, {waitUntil: 'domcontentloaded'});
    await page.waitForURL(u => u.searchParams.get('person') === merge.current);
    const profile = page.locator('[data-archive-entity="person"]');
    await profile.getByRole('status').filter({hasText: merge.prior}).waitFor();
    await profile.getByRole('heading', {name: merge.name, exact: true}).waitFor();
    const original = new URL(url);
    original.searchParams.set('witness', merge.witness);
    await page.goto(original.href, {waitUntil: 'domcontentloaded'});
    const witness = page.locator('[data-archive-entity="witness"]');
    await witness.getByRole('button', {name: 'Person page →'}).click();
    await page.waitForURL(u => u.searchParams.get('person') === merge.current);
    await profile.getByRole('heading', {name: merge.name, exact: true}).waitFor();
  }
  for (const alias of cases?.ambiguous ?? []) {
    const old = new URL(url.href);
    old.searchParams.set('person', alias.key);
    await page.goto(old.href, {waitUntil: 'domcontentloaded'});
    await page.getByText(alias.key, {exact: false}).first().waitFor();
    for (const key of alias.candidates) {
      await page.getByRole('button', {name: key, exact: true}).waitFor();
    }
    assert.equal(new URL(page.url()).searchParams.get('person'), alias.key);
  }
  assert.deepEqual(pageErrors, []);
  if (archiveLatencyMs) assert(delayedRequests > 0);
  await writeFile(args.output, JSON.stringify({
    release: server.manifest.release_id, page: url.href, browser: browser.version(),
    expectedTotal, samples, archiveLatencyMs, delayedRequests, directoryChecks, returnToResultsChecked: Boolean(cases?.returnToResults), filtersChecked: cases?.filters?.length ?? 0, ambiguousChecked: cases?.ambiguous?.length ?? 0,
    verifiedMergesChecked: cases?.verifiedMerges?.length ?? 0,
    note: 'Archive responses served locally after checksum verification. Bytes count fixture response bodies; heap samples cover page and archive worker, including backing storage.',
  }, null, 2) + '\n');
  console.log(JSON.stringify({release: server.manifest.release_id, expectedTotal, samples}));
} finally {
  await browser.close();
  await server.close();
}

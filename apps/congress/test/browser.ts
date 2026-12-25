/** Opens the built site at a computer and a phone size, and fails on errors, sideways scrolling or a dead control. */
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import type { AddressInfo } from 'node:net';
import { join } from 'node:path';
import { serve } from '../src/preview.ts';

// apps/site already pins Playwright and its browser, so this app does not carry a second copy.
const require = createRequire(join(import.meta.dirname, '../../site/package.json'));
const { chromium } = require('playwright');
const [root, shots] = [join(import.meta.dirname, '../dist'), process.env.SCREENSHOTS];
if (shots) mkdirSync(shots, { recursive: true });

const server = await serve(root, 0);
const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
const browser = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
const problems: string[] = [];
const PAGES = ['', 'bills/', 'bills/119/hr7866/', 'bills/119/hr185/', 'bills/119/hr1/', 'hearings/', 'hearings/119522/', 'votes/', 'search/?q=kraninger'];
try {
  for (const width of [1440, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    page.on('pageerror', (e: Error) => problems.push(`${width} ${page.url()} ${e.message}`));
    page.on('console', (m: { type(): string; text(): string }) => { if (m.type() === 'error') problems.push(`${width} ${page.url()} ${m.text()}`); });
    for (const path of PAGES) {
      await page.goto(base + path, { waitUntil: 'networkidle' });
      const extra = await page.evaluate('document.documentElement.scrollWidth - innerWidth');
      if (extra > 0) problems.push(`${width} /${path} scrolls sideways by ${extra}px`);
      if (shots) await page.screenshot({ path: join(shots, `${width}-${path.replace(/[^a-z0-9]+/g, '-') || 'home'}.png`), fullPage: true });
    }
    await page.goto(base);
    await page.fill('#q', 'H.R. 7866');
    await page.waitForSelector('.hits a[href$="bills/119/hr7866/"]');
    await page.fill('#q', 'kraninger');
    await page.waitForSelector('.hits a[href*="hearings/"]');
    const picks = page.locator('[data-pick]');
    await picks.nth(1).click();
    assert.equal(await page.locator('[data-panel]:visible').count(), 1);
    assert.equal(await picks.nth(1).getAttribute('aria-pressed'), 'true');
    await page.selectOption('[data-state]', 'FL');
    assert.equal(await page.locator('[data-senators] thead th').count(), 3);
    await page.click('[data-filter] [data-show="Senate"]');
    assert.equal(await page.locator('#week tbody tr:visible:not([data-kind^="Senate"])').count(), 0);
    await page.goto(`${base}bills/`);
    await page.selectOption('#group', 'law');
    await page.waitForFunction('/^\\d+ found/.test(document.querySelector("[data-count]").textContent)');
    await page.close();
  }
} finally {
  await browser.close();
  server.close();
}
assert.deepEqual(problems, []);
console.log(`${PAGES.length} pages passed at both sizes`);

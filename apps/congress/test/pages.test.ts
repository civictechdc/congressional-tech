import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { html, safeUrl } from '../src/html.ts';
import { writeSite } from '../src/write.ts';
import { records } from './records.ts';

const out = mkdtempSync(join(tmpdir(), 'congress-'));
writeSite(records, { out, base: '/x/' });
const read = (path: string): string => readFileSync(join(out, path), 'utf8');
const pages = readdirSync(out, { recursive: true }).map(String).filter((p) => p.endsWith('.html'));

test('record text can never become markup, and only web addresses become links', () => {
  assert.equal(html`<b>${'<script>'}</b>`.text, '<b>&lt;script&gt;</b>');
  assert.match(read('bills/119/hr7866/index.html'), /Example &amp; Sons &lt;Bankers&gt;/);
  assert.equal(safeUrl('javascript:alert(1)'), undefined);
});
test('every link inside the site opens a page or file that exists', () => {
  for (const path of pages) {
    for (const [, href] of read(path).matchAll(/(?:href|src)="\/x\/([^"#?]*)/g)) {
      const target = join(out, href!);
      assert.ok(existsSync(href === '' || href!.endsWith('/') ? join(target, 'index.html') : target), `${path} links to ${href}`);
    }
  }
});
test('every page has one main heading, a title and a description', () => {
  for (const path of pages) {
    const text = read(path);
    assert.equal(text.match(/<h1/g)?.length, 1, path);
    assert.match(text, /<title>[^<]+<\/title>/);
    assert.match(text, /<meta name="description" content="[^"]+">/);
    assert.doesNotMatch(text, /undefined|\[object|NaN/, path);
  }
});
test('a hearing says what is missing and never that a listed witness did not speak', () => {
  const text = read('hearings/119522/index.html');
  assert.match(text, /A transcript\./);
  assert.doesNotMatch(text, /did not (?:speak|testify)/i);
});

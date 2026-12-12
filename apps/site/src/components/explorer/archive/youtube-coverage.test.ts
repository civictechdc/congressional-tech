import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parseCsv, toReportRows } from '../../dashboard/data.ts';
import { allFilters, filtersFromUrl, urlForFilters } from '../../dashboard/coverage-filters.ts';

const read = (path: string) => readFileSync(new URL(path, import.meta.url), 'utf8');
const csv = read('../../../../public/data/youtube/youtube_event_id_report.csv');
const rows = toReportRows(csv);

test('published coverage rows carry the exact committee identity of each channel', () => {
  assert.equal(csv, read('../../../../../committee_youtube/data/youtube_event_id_report.csv'));
  const [, ...registry] = parseCsv(read(
    '../../../../../../packages/congress_shared/src/congress_shared/youtube/youtube-accounts.csv',
  ));
  const channels = new Map<string, string>();
  for (const [, code, primary, secondary] of registry) {
    for (const handle of [primary, ...secondary.split(';')].map(h => h.trim()).filter(Boolean)) {
      assert.ok(!channels.has(handle), `ambiguous channel ${handle}`);
      channels.set(handle, code);
    }
  }
  assert.equal(channels.get('@JSCBAPR'), 'jsba00');
  assert.equal(channels.get('@JointEconomicCommittee'), 'jsec00');
  assert.deepEqual(new Set(rows.map(r => r.handle)), new Set(channels.keys()));
  for (const row of rows) assert.equal(row.systemCode, channels.get(row.handle), row.handle);
});

test('shared coverage filters round-trip while keeping unrelated URL state', () => {
  const url = new URL('https://example.org/youtube-coverage/?from=project#report');
  for (const row of rows.filter(r => r.totalVideos > 0)) {
    const filters = { congress: String(row.congress), chamber: row.chamber, control: row.control };
    const link = urlForFilters(url, filters);
    assert.deepEqual(filtersFromUrl(link, rows), filters);
    if (!filters.control) assert.equal(link.searchParams.get('control'), 'joint');
    assert.equal(urlForFilters(link, allFilters).href, url.href);
  }
});

test('shared links skip unknown and disabled filters while retaining usable selections', () => {
  const url = new URL('https://example.org/?congress=119&chamber=senate&control=Democratic');
  assert.deepEqual(filtersFromUrl(url, rows), { congress: '119', chamber: 'senate', control: 'all' });
  url.searchParams.set('congress', 'invalid');
  assert.deepEqual(filtersFromUrl(url, rows), { congress: 'all', chamber: 'senate', control: 'Democratic' });
});

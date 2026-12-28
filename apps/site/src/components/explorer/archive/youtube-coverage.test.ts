import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { committeeConsistency, parseCsv, toReportRows, type ReportRow } from '../../dashboard/data.ts';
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

// A committee-congress with `total` videos, `missing` of them untagged.
const cell = (
  systemCode: string,
  congress: number,
  total: number,
  missing: number,
): ReportRow => ({
  committee: systemCode.toUpperCase(),
  systemCode,
  handle: `@${systemCode}`,
  totalVideos: total,
  missing,
  congress,
  control: '',
  chamber: 'house',
});

test('committeeConsistency ranks by coverage spread and reports mean coverage', () => {
  const synthetic = [
    // steady at 50% across 3 congresses -> spread 0
    cell('steady', 1, 10, 5), cell('steady', 2, 10, 5), cell('steady', 3, 10, 5),
    // steady at 0% across 3 congresses -> spread 0 too, but mean 0 (consistent-but-bad)
    cell('zero', 1, 10, 10), cell('zero', 2, 10, 10), cell('zero', 3, 10, 10),
    // swings 0% / 100% / 50% -> largest spread
    cell('swing', 1, 10, 10), cell('swing', 2, 10, 0), cell('swing', 3, 10, 5),
    // only 2 congresses with videos -> dropped at the default threshold
    cell('thin', 1, 10, 2), cell('thin', 2, 10, 2), cell('thin', 3, 0, 0),
  ];
  const result = committeeConsistency(synthetic);

  assert.deepEqual(result.map((e) => e.systemCode), ['steady', 'zero', 'swing']);
  assert.ok(!result.some((e) => e.systemCode === 'thin'), 'under-3-congress committee dropped');

  const steady = result.find((e) => e.systemCode === 'steady')!;
  const zero = result.find((e) => e.systemCode === 'zero')!;
  const swing = result.find((e) => e.systemCode === 'swing')!;
  assert.equal(steady.spread, 0);
  assert.equal(steady.meanCoverage, 50);
  assert.equal(zero.spread, 0);
  assert.equal(zero.meanCoverage, 0);
  assert.ok(swing.spread > 0);
  assert.equal(swing.congresses, 3);
});

test('committeeConsistency drops committees below the mean-coverage floor', () => {
  const synthetic = [
    cell('steady', 1, 10, 5), cell('steady', 2, 10, 5), cell('steady', 3, 10, 5), // 50%
    cell('zero', 1, 10, 10), cell('zero', 2, 10, 10), cell('zero', 3, 10, 10), // 0%
  ];
  // floor of 10% removes the steady-0% committee but keeps the 50% one.
  const result = committeeConsistency(synthetic, 3, 10);
  assert.deepEqual(result.map((e) => e.systemCode), ['steady']);
});

test('committeeConsistency pools a congress across both party handles', () => {
  // Dem channel 100% tagged, GOP channel 0% tagged, same committee+congress:
  // the congress coverage is the pooled 10/20 = 50%, steady across 3 congresses.
  const pooled = [1, 2, 3].flatMap((c) => [
    { ...cell('ag', c, 10, 0), handle: '@Dems' },
    { ...cell('ag', c, 10, 10), handle: '@GOP' },
  ]);
  const [entry, ...rest] = committeeConsistency(pooled);
  assert.equal(rest.length, 0);
  assert.equal(entry.meanCoverage, 50);
  assert.equal(entry.spread, 0);
});

test('committeeConsistency honours the minCongresses threshold and sorts real data', () => {
  const lowered = committeeConsistency(rows, 2);
  const strict = committeeConsistency(rows); // default 3
  assert.ok(lowered.length >= strict.length, 'lower threshold keeps at least as many');
  for (let i = 1; i < strict.length; i += 1) {
    assert.ok(strict[i].spread >= strict[i - 1].spread, 'sorted most-consistent first');
    assert.ok(strict[i].congresses >= 3, 'every entry clears the threshold');
  }
});

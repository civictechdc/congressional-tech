import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { coverageHeadline, parseCsv, rankCommittees, toReportRows } from '../../dashboard/data.ts';
import { allFilters, filtersFromUrl, hasCoverage, matches, urlForFilters } from '../../dashboard/coverage-filters.ts';
import { fullHearings, meetingCoverage } from '../../dashboard/recordings.ts';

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

test('full hearing filters retain offsite-only selections even when there are no channel uploads', () => {
  const hearings = fullHearings([
    'congress,committee_code,committee_name,status,hearings',
    '119,ssas00,,full_recording_offsite,2',
    '119,hsag00,,clips_only,5',
  ].join('\n'));
  const channels = toReportRows([
    'committee_name,congress_number,chamber,control,total_videos,missing_event_id',
    'Armed Services,119,senate,Republican,0,0',
    'Agriculture,118,house,Republican,5,1',
  ].join('\n'));
  const filters = {congress:'119', chamber:'senate', control:'Republican'};
  assert.equal(hasCoverage(filters, channels, hearings), true);
  assert.equal(hasCoverage(filters, channels), false);
  assert.equal(hasCoverage({...filters, chamber:'house'}, channels, hearings), false);
  assert.equal(hasCoverage({...filters, congress:'118', chamber:'house'}, channels, hearings), true);
  const url = urlForFilters(new URL('https://example.org/'), filters);
  assert.deepEqual(filtersFromUrl(url, channels, hearings), filters);
  assert.deepEqual(filtersFromUrl(url, [], hearings), filters);
  assert.deepEqual(filtersFromUrl(url, channels), {...allFilters, control:'Republican'});
  url.searchParams.set('chamber', 'house');
  assert.deepEqual(filtersFromUrl(url, channels, hearings), {...filters, chamber:'all'});
});

test('the headline weights uploads across the 118th and 119th only and keeps unavailable shares distinct from zero', () => {
  const sample = toReportRows([
    'committee_name,congress_number,chamber,total_videos,missing_event_id,with_captions',
    'Excluded,117,senate,500,0,500',
    'Small,118,senate,3,3,1',
    'Large,119,joint,97,87,13',
    'Excluded,120,joint,500,0,500',
  ].join('\n'));
  assert.deepEqual(coverageHeadline(sample),
    {total:100, missing:'90.0%', senate:'100.0%', joint:'89.7%', captioned:'14.0%'});
  assert.deepEqual(coverageHeadline([]),
    {total:0, missing:'—', senate:'—', joint:'—', captioned:'—'});
  const noCaptions = toReportRows('committee_name,congress_number,chamber,total_videos,missing_event_id\nCommittee,118,house,5,0');
  assert.equal(coverageHeadline(noCaptions).captioned, '—');
  assert.equal(coverageHeadline(noCaptions).missing, '0.0%');
  assert.equal(coverageHeadline([{...sample[1], captioned:4}]).captioned, '—');
});

test('full hearings include offsite recordings once and exclude clips, unmatched hearings and other channel uploads', () => {
  const hearings = fullHearings([
    'congress,committee_code,committee_name,status,hearings',
    '119,ssas00,,full_recording,1',
    '119,ssas00,,full_recording_offsite,32',
    '119,ssas00,,clips_only,900',
    '119,ssas00,,no_video_found,70',
    '119,hsag00,Agriculture,full_recording,12',
    '118,ssas00,,full_recording,70',
  ].join('\n'));
  const selected = hearings.filter(row => matches(row, {congress:'119', chamber:'senate', control:'Republican'}));
  assert.equal(selected.length, 1);
  assert.equal(selected[0].committee, 'Senate Armed Services');
  assert.equal(rankCommittees(selected)[0].total, 33);
  assert.equal(rankCommittees(selected)[0].missing, null);
  const channels = [100, 170].map(totalVideos => ({...rows[0], totalVideos, missing:10}));
  assert.equal(rankCommittees(channels)[0].total, 270);
  assert.equal(rankCommittees(channels)[0].missing, 20);
  assert.deepEqual(rankCommittees([]), []);
});

test('closed-meeting context uses open meetings as the denominator and counts recovered event IDs once', () => {
  const meetings = [
    'event_id,congress,chamber,closed,committees,recording,not_held',
    '1,113,House,yes,hlig00,,',
    '2,116,Senate,,ssas00,yes,',
    '3,119,Senate,yes,ssas00,yes,',
    '4,119,Senate,yes,slin00,,',
    '5,119,House,yes,hlig00,,',
    '6,119,Senate,,ssas00,yes,',
    '7,119,House,,hlig00,,',
    '8,119,House,,hlig00,,yes',
  ].join('\n');
  assert.deepEqual(meetingCoverage(meetings, 'event_id,recording\n6,one\n7,two\n7,three'), {
    series:[[113,1],[116,0],[119,3]], senateStart:116,
    closed119:3, security:2, open:2, withRecording:1, additional:1,
  });
  assert.equal(meetingCoverage('', ''), null);
});

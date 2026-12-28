import congressMetadata from '../../data/congress_metadata.json' with { type: 'json' };
import { committeeLabel } from '../explorer/archive/archive-metadata.ts';
import { parseCsv, type CongressInfo, type HearingCount } from './data.ts';

const metadata: Record<string, CongressInfo> = congressMetadata;
const chambers: Record<string, 'house' | 'senate' | 'joint'> = { h: 'house', s: 'senate', j: 'joint' };

/** The GPO report counts hearing publications once per status, independent of channel count. */
export function fullHearings(csv: string): HearingCount[] {
  const [header, ...rows] = parseCsv(csv);
  const counts = new Map<string, HearingCount>();
  if (!header) return [];
  const code = header.indexOf('committee_code');
  const name = header.indexOf('committee_name');
  const term = header.indexOf('congress');
  const status = header.indexOf('status');
  const total = header.indexOf('hearings');
  for (const row of rows) {
    if (row[status] !== 'full_recording' && row[status] !== 'full_recording_offsite') continue;
    const congress = Number(row[term]);
    const systemCode = row[code]?.toLowerCase();
    const chamber = chambers[systemCode?.[0]];
    const hearings = Number(row[total]);
    if (!chamber || !metadata[congress] || !Number.isSafeInteger(hearings) || hearings <= 0) continue;
    const key = congress + ':' + systemCode;
    const previous = counts.get(key);
    if (previous) previous.hearings += hearings;
    else counts.set(key, {
      congress, systemCode, chamber, hearings,
      committee: row[name] || committeeLabel(systemCode),
      control: chamber === 'joint' ? '' : metadata[congress][chamber],
    });
  }
  return [...counts.values()];
}

/** Run at build time so the browser receives counts, not thousands of meeting descriptions. */
export function meetingCoverage(inventory: string, recoveries: string) {
  const [header, ...rows] = parseCsv(inventory);
  const [foundHeader, ...found] = parseCsv(recoveries);
  if (!header) return null;
  const [term, chamber, closed, committees, recorded, id, notHeld] =
    ['congress', 'chamber', 'closed', 'committees', 'recording', 'event_id', 'not_held']
      .map(key => header.indexOf(key));
  if ([term, chamber, closed, committees, recorded, id, notHeld].includes(-1)) return null;
  // A manual recovery can duplicate a recording already counted in the inventory.
  const recovered = new Set(found.filter(row => row[foundHeader.indexOf('recording')])
    .map(row => row[foundHeader.indexOf('event_id')]));
  const series = new Map<number, number>();
  let senateStart = Infinity;
  let security = 0, open = 0, withRecording = 0, additional = 0;
  for (const row of rows) {
    const congress = Number(row[term]);
    if (!row[id] || !Number.isInteger(congress) || congress < 113 || congress > 119 || row[notHeld]) continue;
    if (row[chamber] === 'Senate') senateStart = Math.min(senateStart, congress);
    const isClosed = row[closed] === 'yes';
    series.set(congress, (series.get(congress) ?? 0) + Number(isClosed));
    if (congress !== 119) continue;
    if (isClosed) {
      if (/\b(?:slin|ssas)\d{2}\b/i.test(row[committees])) security++;
    } else {
      open++;
      if (row[recorded] === 'yes') withRecording++;
      else if (recovered.has(row[id])) additional++;
    }
  }
  const closed119 = series.get(119);
  if (!closed119 || !open || !Number.isFinite(senateStart)) return null;
  return {
    series: [...series].sort(([a], [b]) => a - b), senateStart,
    closed119, security, open, withRecording, additional,
  };
}

export type MeetingCoverage = NonNullable<ReturnType<typeof meetingCoverage>>;

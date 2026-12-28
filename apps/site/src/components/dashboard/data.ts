/** CSV parsing + aggregation for the YouTube coverage dashboard. */

export interface CommitteeRow {
  committee: string;
  systemCode: string;
  congress: number;
  control: string;
  chamber: string;
}

export interface HearingCount extends CommitteeRow {
  hearings: number;
}

export interface ReportRow extends CommitteeRow {
  handle: string;
  totalVideos: number;
  missing: number;
  captioned: number | null;
}

export interface CongressInfo {
  start: string;
  end: string;
  senate: string;
  house: string;
}

/** Minimal quote-aware CSV parser (handles quoted commas and "" escapes). */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = '';
  let inQuotes = false;
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (inQuotes) {
      if (c === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        field += c;
      }
    } else if (c === '"') {
      inQuotes = true;
    } else if (c === ',') {
      row.push(field);
      field = '';
    } else if (c === '\n') {
      row.push(field);
      rows.push(row);
      row = [];
      field = '';
    } else if (c !== '\r') {
      field += c;
    }
  }
  if (field !== '' || row.length > 0) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

export function toReportRows(csv: string): ReportRow[] {
  const [header, ...body] = parseCsv(csv);
  if (!header) return [];
  const col = (name: string) => header.indexOf(name);
  const committee = col('committee_name');
  const systemCode = col('system_code');
  const handle = col('handle');
  const total = col('total_videos');
  const missing = col('missing_event_id');
  const captioned = col('with_captions');
  const congress = col('congress_number');
  const control = col('control');
  const chamber = col('chamber');
  return body
    .filter((cells) => cells.length >= header.length)
    .map((cells) => ({
      committee: cells[committee] ?? '',
      systemCode: cells[systemCode] ?? '',
      handle: cells[handle] ?? '',
      totalVideos: Number(cells[total]?.trim() || NaN),
      missing: Number(cells[missing]?.trim() || NaN),
      captioned: cells[captioned]?.trim() ? Number(cells[captioned]) : null,
      congress: Number(cells[congress]),
      control: cells[control] ?? '',
      chamber: cells[chamber] ?? '',
    }))
    .filter((row) => row.committee !== '' && Number.isSafeInteger(row.congress) && row.congress > 0 &&
      Number.isSafeInteger(row.totalVideos) && Number.isSafeInteger(row.missing) &&
      row.missing >= 0 && row.missing <= row.totalVideos);
}

export function share(part: number | null, total: number): string {
  return part === null || !total ? '—' : `${pct(part, total).toFixed(1)}%`;
}

/** A fixed two-Congress baseline. Weight by uploads, including channels with no tags. */
export function coverageHeadline(rows: ReportRow[]) {
  const recent = rows.filter(row => (row.congress === 118 || row.congress === 119) && row.totalVideos > 0);
  const {total, missing} = sumTotals(recent);
  const chamberShare = (chamber: string) => {
    const group = sumTotals(recent.filter(row => row.chamber === chamber));
    return share(group.missing, group.total);
  };
  let captions: number | null = 0;
  for (const row of recent) {
    if (row.captioned == null || !Number.isSafeInteger(row.captioned) ||
        row.captioned < 0 || row.captioned > row.totalVideos) {
      captions = null;
      break;
    }
    captions += row.captioned;
  }
  return {
    total, missing: share(missing, total), senate: chamberShare('senate'),
    joint: chamberShare('joint'), captioned: share(captions, total),
  };
}

export interface Totals {
  total: number;
  missing: number;
  withId: number;
}

export function sumTotals(rows: ReportRow[]): Totals {
  const total = rows.reduce((acc, r) => acc + r.totalVideos, 0);
  const missing = rows.reduce((acc, r) => acc + r.missing, 0);
  return { total, missing, withId: total - missing };
}

interface CommitteeRank extends Pick<CommitteeRow, 'committee' | 'systemCode' | 'chamber'> {
  key: string;
  total: number;
  missing: number | null;
}

export function rankCommittees(rows: ReportRow[] | HearingCount[]) {
  const committees = new Map<string, CommitteeRank>();
  for (const row of rows) {
    const { committee, systemCode, chamber } = row;
    const key = systemCode || `${chamber}:${committee}`;
    const entry = committees.get(key) ?? { key, committee, systemCode, chamber, total: 0, missing: null };
    if ('hearings' in row) entry.total += row.hearings;
    else {
      entry.total += row.totalVideos;
      entry.missing = (entry.missing ?? 0) + row.missing;
    }
    committees.set(key, entry);
  }
  return [...committees.values()].filter(entry => entry.total > 0).sort((a, b) => b.total - a.total).slice(0, 12);
}

export function groupBy<K extends string | number>(
  rows: ReportRow[],
  key: (row: ReportRow) => K,
): Map<K, ReportRow[]> {
  const out = new Map<K, ReportRow[]>();
  for (const row of rows) {
    const k = key(row);
    const bucket = out.get(k);
    if (bucket) bucket.push(row);
    else out.set(k, [row]);
  }
  return out;
}

export const formatInt = new Intl.NumberFormat('en-US');

export function pct(part: number, whole: number): number {
  return whole === 0 ? 0 : (part / whole) * 100;
}

/** "106" → "106th" */
export function ordinal(n: number): string {
  const rem10 = n % 10;
  const rem100 = n % 100;
  if (rem10 === 1 && rem100 !== 11) return `${n}st`;
  if (rem10 === 2 && rem100 !== 12) return `${n}nd`;
  if (rem10 === 3 && rem100 !== 13) return `${n}rd`;
  return `${n}th`;
}

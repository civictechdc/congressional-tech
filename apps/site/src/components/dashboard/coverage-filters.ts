import type { CommitteeRow, HearingCount, ReportRow } from './data.ts';

export interface Filters {
  congress: string;
  chamber: string;
  control: string;
}

export const allFilters: Filters = { congress: 'all', chamber: 'all', control: 'all' };

export function matches(row: CommitteeRow, filters: Filters) {
  return (filters.congress === 'all' || String(row.congress) === filters.congress) &&
    (filters.chamber === 'all' || row.chamber === filters.chamber) &&
    (filters.control === 'all' || row.control === filters.control);
}

/** Full hearings can be available offsite even when the channel has no uploads. */
export function hasCoverage(filters: Filters, rows: ReportRow[], hearings: HearingCount[] = []) {
  return rows.some(row => row.totalVideos > 0 && matches(row, filters)) ||
    hearings.some(row => row.hearings > 0 && matches(row, filters));
}

const keys = ['congress', 'chamber', 'control'] as const;

export function filtersFromUrl(url: URL, rows: ReportRow[], hearings?: HearingCount[]): Filters {
  // Treat a shared URL like making the same selections in order. Skip stale
  // values and combinations the form would disable, retaining useful filters.
  const filters = { ...allFilters };
  for (const key of keys) {
    const value = url.searchParams.get(key);
    if (!value || value === 'all') continue;
    const selection = key === 'control' && value === 'joint' ? '' : value;
    const candidate = { ...filters, [key]: selection };
    if (hasCoverage(candidate, rows, hearings)) {
      filters[key] = selection;
    }
  }
  return filters;
}

export function urlForFilters(current: URL, filters: Filters): URL {
  const url = new URL(current);
  for (const key of keys) {
    if (filters[key] === 'all') url.searchParams.delete(key);
    else url.searchParams.set(key, filters[key] || 'joint');
  }
  return url;
}

import type { CommitteeRow, ReportRow } from './data.ts';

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

const keys = ['congress', 'chamber', 'control'] as const;

export function filtersFromUrl(url: URL, rows: ReportRow[]): Filters {
  // Treat a shared URL like making the same selections in order. Skip stale
  // values and combinations the form would disable, retaining useful filters.
  const filters = { ...allFilters };
  for (const key of keys) {
    const value = url.searchParams.get(key);
    if (!value || value === 'all') continue;
    const selection = key === 'control' && value === 'joint' ? '' : value;
    const candidate = { ...filters, [key]: selection };
    if (rows.some(row => row.totalVideos > 0 && matches(row, candidate))) {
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

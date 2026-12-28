import { useEffect, useMemo, useState } from 'react';
import { withBase } from '../../lib/paths';
import { allFilters, filtersFromUrl, matches, urlForFilters, type Filters } from './coverage-filters';
import congressMetadata from '../../data/congress_metadata.json';
import { createCsvReportSource, type CoverageReportSource } from './report-source';
import {
  committeeConsistency,
  formatInt,
  groupBy,
  ordinal,
  pct,
  sumTotals,
  type CongressInfo,
  type ConsistencyEntry,
  type ReportRow,
} from './data';

/**
 * The original YouTube report island: loads the committee YouTube coverage
 * report (CSV) and renders filterable, hand-rolled SVG/HTML charts styled
 * with the ctdc tokens. Coverage entity colors are fixed everywhere:
 * "has Event ID" = primary blue, "missing" = amber gold.
 */

const COLOR_WITH = '#104378'; // --ctdc-primary
const COLOR_MISSING = '#eec05e'; // --ctdc-gold

// Consistency ranks only committees that actually adopted Event IDs: below
// this mean coverage a committee is steady at ~0% and not a "performer".
const CONSISTENCY_MIN_MEAN = 10;

const METADATA = congressMetadata as Record<string, CongressInfo>;

const titleCase = (value: string) =>
  value.length === 0 ? value : value[0].toUpperCase() + value.slice(1);

/** "Agriculture" (house) → "House Agriculture", with comma spacing fixed. */
const committeeLabel = (committee: string, chamber: string) => {
  const name = committee.replace(/,(?=\S)/g, ', ');
  return chamber === 'house' && !name.startsWith('House ') ? `House ${name}` : name;
};

type LoadState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; rows: ReportRow[] };

// Composition stays inside the hydrated island: Astro does not serialize functions.
// A future Parquet/API source must return the same ReportRow values.
const defaultReportSource = createCsvReportSource({
  url: withBase('/data/youtube/youtube_event_id_report.csv'),
});

export default function Dashboard() {
  return <CoverageDashboard source={defaultReportSource} />;
}

export function CoverageDashboard({ source }: { source: CoverageReportSource }) {
  const [state, setState] = useState<LoadState>({ status: 'loading' });
  const [filters, setFilters] = useState<Filters>(allFilters);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    setState({ status: 'loading' });
    const restore = (rows: ReportRow[]) => {
      const url = new URL(window.location.href);
      const next = filtersFromUrl(url, rows);
      const canonical = urlForFilters(url, next);
      if (canonical.href !== url.href) history.replaceState(history.state, '', canonical);
      setFilters(next);
    };
    source.load({ signal: controller.signal })
      .then((rows) => {
        if (cancelled) return;
        restore(rows);
        window.addEventListener('popstate', () => restore(rows), { signal: controller.signal });
        setState({ status: 'ready', rows });
      })
      .catch((err: unknown) => {
        if (!cancelled)
          setState({
            status: 'error',
            message: err instanceof Error ? err.message : String(err),
          });
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [source]);

  const allRows = state.status === 'ready' ? state.rows : [];

  const options = useMemo(
    () => ({
      congresses: [...new Set(allRows.map((r) => r.congress))].sort(
        (a, b) => b - a,
      ),
      chambers: [...new Set(allRows.map((r) => r.chamber))].sort(),
      controls: [...new Set(allRows.map((r) => r.control))].sort(),
    }),
    [allRows],
  );

  const rows = useMemo(
    () => allRows.filter((r) => matches(r, filters)),
    [allRows, filters],
  );

  /**
   * Cooperative filters: an option is disabled when combining it with the
   * other current selections would yield zero videos (e.g. a Republican-
   * control congress while "Democratic" is selected, or a pre-YouTube
   * congress). Prevents dead-end combinations instead of failing silently.
   */
  const isDead = (patch: Partial<Filters>) => {
    const candidate = { ...filters, ...patch };
    return !allRows.some((r) => r.totalVideos > 0 && matches(r, candidate));
  };

  if (state.status === 'loading') {
    return <p className="dash-status">Loading the coverage report…</p>;
  }
  if (state.status === 'error') {
    return (
      <p className="dash-status" role="alert">
        Could not load the coverage report ({state.message}). Reload to retry.
      </p>
    );
  }

  const totals = sumTotals(rows);
  // Consistency is a cross-Congress view, so it ignores the Congress filter
  // (a single Congress has no spread) while honouring chamber and party.
  const trendRows = allRows.filter((r) =>
    matches(r, { ...filters, congress: 'all' }),
  );
  const set = (patch: Partial<Filters>) => {
    const next = { ...filters, ...patch };
    const url = urlForFilters(new URL(window.location.href), next);
    if (url.href !== window.location.href) history.pushState(history.state, '', url);
    setFilters(next);
  };

  return (
    <div className="dash">
      {/* One filter row above the charts; filters scope everything below. */}
      <form className="dash-filters" aria-label="Filter the report">
        <label className="dash-filter">
          <span className="dash-filter-label">Congress</span>
          <select
            value={filters.congress}
            onChange={(e) => set({ congress: e.target.value })}
          >
            <option value="all">All congresses</option>
            {options.congresses.map((congress) => {
              const meta = METADATA[String(congress)];
              const years = meta
                ? ` (${meta.start.slice(0, 4)}–${meta.end.slice(0, 4)})`
                : '';
              return (
                <option
                  key={congress}
                  value={String(congress)}
                  disabled={isDead({ congress: String(congress) })}
                >
                  {ordinal(congress)}
                  {years}
                </option>
              );
            })}
          </select>
        </label>
        <label className="dash-filter">
          <span className="dash-filter-label">Chamber</span>
          <select
            value={filters.chamber}
            onChange={(e) => set({ chamber: e.target.value })}
          >
            <option value="all">All chambers</option>
            {options.chambers.map((chamber) => (
              <option
                key={chamber}
                value={chamber}
                disabled={isDead({ chamber })}
              >
                {titleCase(chamber)}
              </option>
            ))}
          </select>
        </label>
        <label className="dash-filter">
          <span className="dash-filter-label">Party control</span>
          <select
            value={filters.control}
            onChange={(e) => set({ control: e.target.value })}
          >
            <option value="all">All parties</option>
            {options.controls.map((control) => (
              <option
                key={control}
                value={control}
                disabled={isDead({ control })}
              >
                {control || 'No party control (joint)'}
              </option>
            ))}
          </select>
        </label>
      </form>

      {/* KPI row */}
      <div className="dash-kpis">
        <StatTile label="Total videos" value={totals.total} />
        <StatTile label="With an Event ID" value={totals.withId} />
        <StatTile label="Missing an Event ID" value={totals.missing} />
      </div>

      {rows.length === 0 ? (
        <div className="dash-empty">
          <p className="dash-status">
            No videos match that combination of filters.
          </p>
          <button
            type="button"
            className="dash-reset"
            onClick={() => set(allFilters)}
          >
            Reset filters
          </button>
        </div>
      ) : (
        <>
          <div className="dash-grid">
            <section className="dash-card" aria-label="Event ID coverage">
              <h2 className="dash-card-title">Event ID coverage</h2>
              <p className="dash-card-sub">
                Share of committee videos whose descriptions include the
                official Event ID linking them to Congress.gov.
              </p>
              <CoverageDonut withId={totals.withId} missing={totals.missing} />
            </section>
            <section
              className="dash-card"
              aria-label="Coverage by congress and party control"
            >
              <h2 className="dash-card-title">By congress</h2>
              <p className="dash-card-sub">
                Videos per congress, split by Event ID coverage. Letters mark
                the chamber's party control (D/R).
              </p>
              <CongressColumns rows={rows} />
            </section>
          </div>
          <section className="dash-card" aria-label="Committee leaderboard">
            <h2 className="dash-card-title">Committee leaderboard</h2>
            <p className="dash-card-sub">
              Ranked by video uploads. Select a committee to explore its hearings.
            </p>
            <Leaderboard rows={rows} />
          </section>
          <section
            className="dash-card"
            aria-label="Coverage consistency across Congresses"
          >
            <h2 className="dash-card-title">Consistency across Congresses</h2>
            <p className="dash-card-sub">
              Which committees hold a steady Event ID coverage rate from one
              Congress to the next, and which swing the most. Spread is the
              standard deviation of each committee's per-Congress coverage;
              lower is steadier. Committees averaging under{' '}
              {CONSISTENCY_MIN_MEAN}% coverage are left out, since a steady 0%
              is not consistent performance. Across all Congresses — the filter
              above sets chamber and party only.
            </p>
            <ConsistencyBoard rows={trendRows} />
          </section>
        </>
      )}
    </div>
  );
}

function StatTile({ label, value }: { label: string; value: number }) {
  return (
    <div className="dash-stat">
      <span className="dash-stat-label">{label}</span>
      <span className="dash-stat-value">{formatInt.format(value)}</span>
    </div>
  );
}

function Legend() {
  return (
    <ul className="dash-legend">
      <li>
        <span className="dash-swatch" style={{ background: COLOR_WITH }} />
        Has Event ID
      </li>
      <li>
        <span className="dash-swatch" style={{ background: COLOR_MISSING }} />
        Missing Event ID
      </li>
    </ul>
  );
}

/** Two-slice coverage donut with a hero % in the middle (inline SVG). */
function CoverageDonut({ withId, missing }: { withId: number; missing: number }) {
  const total = withId + missing;
  const coverage = pct(withId, total);
  const size = 200;
  const radius = 78;
  const strokeWidth = 26;
  const c = 2 * Math.PI * radius;
  const gap = total > 0 && withId > 0 && missing > 0 ? 3 : 0; // 2px-ish surface gap
  const withLen = Math.max((withId / (total || 1)) * c - gap, 0);
  const missLen = Math.max((missing / (total || 1)) * c - gap, 0);

  const circleProps = {
    cx: size / 2,
    cy: size / 2,
    r: radius,
    fill: 'none' as const,
    strokeWidth,
  };

  return (
    <div className="dash-donut">
      <svg
        viewBox={`0 0 ${size} ${size}`}
        role="img"
        aria-label={`${coverage.toFixed(1)} percent of ${formatInt.format(total)} videos include an Event ID`}
      >
        {/* track */}
        <circle {...circleProps} stroke="rgba(11, 26, 48, 0.06)" />
        {withLen > 0 && (
          <circle
            {...circleProps}
            stroke={COLOR_WITH}
            strokeDasharray={`${withLen} ${c - withLen}`}
            strokeDashoffset={c / 4}
          >
            <title>{`Has Event ID: ${formatInt.format(withId)} videos`}</title>
          </circle>
        )}
        {missLen > 0 && (
          <circle
            {...circleProps}
            stroke={COLOR_MISSING}
            strokeDasharray={`${missLen} ${c - missLen}`}
            strokeDashoffset={c / 4 - withLen - gap}
          >
            <title>{`Missing Event ID: ${formatInt.format(missing)} videos`}</title>
          </circle>
        )}
        <text
          x={size / 2}
          y={size / 2 - 4}
          textAnchor="middle"
          className="dash-donut-hero"
        >
          {total === 0 ? '—' : `${Math.round(coverage)}%`}
        </text>
        <text
          x={size / 2}
          y={size / 2 + 22}
          textAnchor="middle"
          className="dash-donut-sub"
        >
          have Event IDs
        </text>
      </svg>
      <div className="dash-donut-side">
        <Legend />
        <dl className="dash-donut-figures">
          <div>
            <dt>Has Event ID</dt>
            <dd>{formatInt.format(withId)}</dd>
          </div>
          <div>
            <dt>Missing</dt>
            <dd>{formatInt.format(missing)}</dd>
          </div>
          <div>
            <dt>Total</dt>
            <dd>{formatInt.format(withId + missing)}</dd>
          </div>
        </dl>
      </div>
    </div>
  );
}

/** Committee leaderboard: horizontal stacked bars, values always visible. */
function Leaderboard({ rows }: { rows: ReportRow[] }) {
  const committees = [...groupBy(rows, (r) => r.systemCode || `${r.chamber}:${r.committee}`)]
    .map(([key, group]) => ({
      key,
      committee: group[0].committee,
      chamber: group[0].chamber,
      systemCode: group[0].systemCode,
      ...sumTotals(group),
    }))
    .filter((entry) => entry.total > 0)
    .sort((a, b) => b.total - a.total)
    .slice(0, 12);
  const max = committees[0]?.total ?? 0;

  if (committees.length === 0) {
    return <p className="dash-status">No videos in this slice.</p>;
  }

  return (
    <div>
      <Legend />
      <ol className="dash-board">
        {committees.map((entry) => {
          const name = entry.committee.replace(/,(?=\S)/g, ', ');
          const displayName = entry.chamber === 'house' && !name.startsWith('House ')
            ? `House ${name}` : name;
          return (
            <li key={entry.key} className="dash-board-row">
              {entry.systemCode ? (
                <a
                  className="dash-board-name"
                  href={withBase(`/archive/?tab=committees&committee=${encodeURIComponent(entry.systemCode)}`)}
                  title={`Explore ${displayName} in the archive`}
                >
                  {displayName}
                </a>
              ) : (
                <span className="dash-board-name">{displayName}</span>
              )}
              <span className="dash-board-bar" aria-hidden="true">
                {entry.withId > 0 && (
                  <span
                    className="dash-board-seg"
                    style={{
                      width: `${pct(entry.withId, max)}%`,
                      background: COLOR_WITH,
                    }}
                    title={`Has Event ID: ${formatInt.format(entry.withId)}`}
                  />
                )}
                {entry.missing > 0 && (
                  <span
                    className="dash-board-seg"
                    style={{
                      width: `${pct(entry.missing, max)}%`,
                      background: COLOR_MISSING,
                    }}
                    title={`Missing Event ID: ${formatInt.format(entry.missing)}`}
                  />
                )}
              </span>
              <span className="dash-board-value">
                {formatInt.format(entry.total)}
                <small>{Math.round(pct(entry.withId, entry.total))}% tagged</small>
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/**
 * Most / least consistent committees by Event ID coverage across Congresses.
 * Two side-by-side lists off the same sorted ranking; the split keeps a
 * committee out of both columns when the qualifying set is small.
 */
function ConsistencyBoard({ rows }: { rows: ReportRow[] }) {
  const ranked = committeeConsistency(rows, 3, CONSISTENCY_MIN_MEAN);
  if (ranked.length < 2) {
    return (
      <p className="dash-status">
        Not enough committees with three or more Congresses of videos and at
        least {CONSISTENCY_MIN_MEAN}% average coverage in this slice to compare
        consistency.
      </p>
    );
  }
  const half = Math.min(5, Math.floor(ranked.length / 2));
  const mostConsistent = ranked.slice(0, half);
  const leastConsistent = ranked.slice(ranked.length - half).reverse();

  return (
    <div className="dash-consistency">
      <ConsistencyColumn title="Most consistent" entries={mostConsistent} />
      <ConsistencyColumn title="Least consistent" entries={leastConsistent} />
    </div>
  );
}

function ConsistencyColumn({
  title,
  entries,
}: {
  title: string;
  entries: ConsistencyEntry[];
}) {
  return (
    <div className="dash-consist-col">
      <h3 className="dash-consist-title">{title}</h3>
      <ol className="dash-consist-list">
        {entries.map((entry) => {
          const label = committeeLabel(entry.committee, entry.chamber);
          return (
            <li key={entry.key} className="dash-consist-row">
              {entry.systemCode ? (
                <a
                  className="dash-consist-name"
                  href={withBase(
                    `/archive/?tab=committees&committee=${encodeURIComponent(entry.systemCode)}`,
                  )}
                  title={`Explore ${label} in the archive`}
                >
                  {label}
                </a>
              ) : (
                <span className="dash-consist-name">{label}</span>
              )}
              <span className="dash-consist-fig">
                ±{entry.spread.toFixed(1)} pts
                <small>
                  {Math.round(entry.meanCoverage)}% avg · {entry.congresses}{' '}
                  congresses
                </small>
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** Stacked columns per congress (inline SVG) + a table view fallback. */
function CongressColumns({ rows }: { rows: ReportRow[] }) {
  const congresses = [...groupBy(rows, (r) => r.congress)]
    .map(([congress, group]) => ({
      congress,
      ...sumTotals(group),
      controls: [...new Set(group.map((r) => r.control))],
      chambers: [...new Set(group.map((r) => r.chamber))],
    }))
    .sort((a, b) => a.congress - b.congress);

  const width = 640;
  const height = 260;
  const margin = { top: 12, right: 8, bottom: 44, left: 56 };
  const plotW = width - margin.left - margin.right;
  const plotH = height - margin.top - margin.bottom;
  const max = Math.max(...congresses.map((c) => c.total), 1);
  // Clean tick step: 1/2/5 × 10^n covering max in <= 4 steps.
  const rawStep = max / 4;
  const pow = 10 ** Math.floor(Math.log10(rawStep));
  const step =
    [1, 2, 5, 10].map((m) => m * pow).find((s) => s * 4 >= max) ?? pow * 10;
  const ticks = Array.from(
    { length: Math.floor(max / step) + 1 },
    (_, i) => i * step,
  );
  const yFor = (value: number) => margin.top + plotH - (value / max) * plotH;
  const band = plotW / Math.max(congresses.length, 1);
  const barW = Math.min(band * 0.6, 24);

  return (
    <div>
      <Legend />
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Stacked columns of videos per congress, split by Event ID coverage"
        className="dash-columns"
      >
        {ticks.map((tick) => (
          <g key={tick}>
            <line
              x1={margin.left}
              x2={width - margin.right}
              y1={yFor(tick)}
              y2={yFor(tick)}
              stroke="rgba(11, 26, 48, 0.08)"
              strokeWidth="1"
            />
            <text
              x={margin.left - 8}
              y={yFor(tick) + 4}
              textAnchor="end"
              className="dash-axis-text"
            >
              {formatInt.format(tick)}
            </text>
          </g>
        ))}
        {congresses.map((entry, i) => {
          const x = margin.left + band * i + (band - barW) / 2;
          const gapPx = entry.withId > 0 && entry.missing > 0 ? 2 : 0;
          const withTop = yFor(entry.withId);
          const missH = Math.max(
            (entry.missing / max) * plotH - gapPx,
            entry.missing > 0 ? 1 : 0,
          );
          const label = `${ordinal(entry.congress)} Congress — has ID ${formatInt.format(entry.withId)}, missing ${formatInt.format(entry.missing)}`;
          return (
            <g key={entry.congress}>
              {entry.withId > 0 && (
                <rect
                  x={x}
                  y={withTop}
                  width={barW}
                  height={Math.max(margin.top + plotH - withTop, 1)}
                  fill={COLOR_WITH}
                >
                  <title>{label}</title>
                </rect>
              )}
              {entry.missing > 0 && (
                <rect
                  x={x}
                  y={withTop - gapPx - missH}
                  width={barW}
                  height={missH}
                  rx="4"
                  fill={COLOR_MISSING}
                >
                  <title>{label}</title>
                </rect>
              )}
              <text
                x={x + barW / 2}
                y={height - 26}
                textAnchor="middle"
                className="dash-axis-text"
              >
                {entry.congress}
              </text>
              <text
                x={x + barW / 2}
                y={height - 10}
                textAnchor="middle"
                className="dash-axis-sub"
              >
                {entry.controls
                  // joint committees have no party control ('')
                  .map((control) =>
                    control === 'Democratic' ? 'D' : control === 'Republican' ? 'R' : '',
                  )
                  .filter(Boolean)
                  .join('/')}
              </text>
            </g>
          );
        })}
        <line
          x1={margin.left}
          x2={width - margin.right}
          y1={margin.top + plotH}
          y2={margin.top + plotH}
          stroke="rgba(11, 26, 48, 0.25)"
          strokeWidth="1"
        />
      </svg>
      <details className="dash-table-details">
        <summary>View as table</summary>
        <div className="dash-table-wrap">
          <table className="dash-table">
          <thead>
            <tr>
              <th scope="col">Congress</th>
              <th scope="col">Control</th>
              <th scope="col" className="num">
                Has Event ID
              </th>
              <th scope="col" className="num">
                Missing
              </th>
              <th scope="col" className="num">
                Total
              </th>
            </tr>
          </thead>
          <tbody>
            {congresses.map((entry) => (
              <tr key={entry.congress}>
                <th scope="row">{ordinal(entry.congress)}</th>
                <td>
                  {entry.chambers
                    .map((chamber) => {
                      const meta = METADATA[String(entry.congress)];
                      const control =
                        chamber === 'senate' ? meta?.senate : meta?.house;
                      return `${titleCase(chamber)}: ${control ?? '—'}`;
                    })
                    .join(' · ')}
                </td>
                <td className="num">{formatInt.format(entry.withId)}</td>
                <td className="num">{formatInt.format(entry.missing)}</td>
                <td className="num">{formatInt.format(entry.total)}</td>
              </tr>
            ))}
          </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

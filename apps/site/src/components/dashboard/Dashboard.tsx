import { useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from 'react';
import type { MeetingCoverage } from './recordings';
import { withBase } from '../../lib/paths';
import { allFilters, filtersFromUrl, hasCoverage, matches, urlForFilters, type Filters } from './coverage-filters';
import congressMetadata from '../../data/congress_metadata.json';
import { createCsvReportSource, type CoverageReportSource } from './report-source';
import {
  coverageHeadline,
  formatInt,
  groupBy,
  ordinal,
  pct,
  rankCommittees,
  share,
  sumTotals,
  type CongressInfo,
  type HearingCount,
  type ReportRow,
} from './data';

/**
 * The original YouTube report island: loads the committee YouTube coverage
 * report (CSV) and renders filterable, hand-rolled SVG/HTML charts styled
 * with the ctdc tokens. Coverage entity colors are fixed everywhere:
 * "has Event ID" = primary blue, "missing" = ochre.
 */

const COLOR_WITH = '#104378'; // --ctdc-primary
const COLOR_MISSING = '#a16207'; // 4.92:1 on the white chart surface
const JOINT_CONTROL = 'No party control (joint)';

const METADATA = congressMetadata as Record<string, CongressInfo>;

const titleCase = (value: string) =>
  value.length === 0 ? value : value[0].toUpperCase() + value.slice(1);

type LoadState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; rows: ReportRow[] };

// Composition stays inside the hydrated island: Astro does not serialize functions.
// A future Parquet/API source must return the same ReportRow values.
const defaultReportSource = createCsvReportSource({
  url: withBase('/data/youtube/youtube_event_id_report.csv'),
});

interface RecordingReports {
  hearings?: HearingCount[];
  meetings?: MeetingCoverage | null;
}

export default function Dashboard(reports: RecordingReports) {
  return <CoverageDashboard source={defaultReportSource} {...reports} />;
}

export function CoverageDashboard({ source, hearings = [], meetings }: RecordingReports & { source: CoverageReportSource }) {
  const [state, setState] = useState<LoadState>({ status: 'loading' });
  const [filters, setFilters] = useState<Filters>(allFilters);
  const [fullOnly, setFullOnly] = useState(hearings.length > 0);
  const activeHearings = fullOnly ? hearings : undefined;

  const restore = useEffectEvent((rows: ReportRow[]) => {
    const url = new URL(window.location.href);
    const next = filtersFromUrl(url, rows, activeHearings);
    const canonical = urlForFilters(url, next);
    if (canonical.href !== url.href) history.replaceState(history.state, '', canonical);
    setFilters(next);
  });

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    setState({ status: 'loading' });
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

  const options = useMemo(() => {
    const choices = [...allRows, ...hearings];
    return {
      congresses: [...new Set(choices.map(r => r.congress))].sort((a, b) => b - a),
      chambers: [...new Set(choices.map(r => r.chamber))].sort(),
      controls: [...new Set(choices.map(r => r.control))].sort(),
    };
  }, [allRows, hearings]);

  const rows = useMemo(
    () => allRows.filter((r) => matches(r, filters)),
    [allRows, filters],
  );

  const isDead = (patch: Partial<Filters>) =>
    !hasCoverage({ ...filters, ...patch }, allRows, activeHearings);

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

  const headline = coverageHeadline(allRows);
  const totals = sumTotals(rows);
  const selectedHearings = hearings.filter(row => matches(row, filters));
  const set = (patch: Partial<Filters>) => {
    const next = { ...filters, ...patch };
    const url = urlForFilters(new URL(window.location.href), next);
    if (url.href !== window.location.href) history.pushState(history.state, '', url);
    setFilters(next);
  };

  return (
    <div className="dash">
      <section className="dash-headline" aria-label="118th–119th Congress YouTube coverage">
        <h2 className="dash-card-title">
          118th–119th Congress
          {headline.total > 0 && <span> · {formatInt.format(headline.total)} videos</span>}
        </h2>
        <div className="dash-kpis">
          <div className="dash-stat">
            <strong>{headline.missing}</strong>
            <span>Missing an official Event ID</span>
          </div>
          <div className="dash-stat">
            <div className="dash-chambers">
              <strong>{headline.senate} <small>Senate</small></strong>
              <strong>{headline.joint} <small>Joint</small></strong>
            </div>
            <span>Missing an Event ID</span>
          </div>
          <div className="dash-stat">
            <strong>{headline.captioned}</strong>
            <span>Videos with captions</span>
          </div>
        </div>
      </section>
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
                {control || JOINT_CONTROL}
              </option>
            ))}
          </select>
        </label>
      </form>

      {rows.length === 0 && selectedHearings.length === 0 ? (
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
              <h2 className="dash-card-title">By Congress</h2>
              <p className="dash-card-sub">
                Videos per Congress, split by Event ID coverage. Letters mark
                the chamber's party control (D/R).
              </p>
              <CongressColumns rows={rows} />
            </section>
          </div>
          <section className="dash-card" aria-label="Committee leaderboard">
            <h2 className="dash-card-title">Committee leaderboard</h2>
            <div className="dash-switch" role="group" aria-label="Rank committees by">
              <button type="button" aria-pressed={fullOnly} disabled={!hearings.length}
                onClick={() => setFullOnly(true)}>Full hearings only</button>
              <button type="button" aria-pressed={!fullOnly}
                onClick={() => setFullOnly(false)}>All channel videos</button>
            </div>
            <p className="dash-card-sub">
              {fullOnly
                ? 'Ranked by published hearings with a full recording on YouTube or elsewhere. Each hearing counts once.'
                : 'Ranked by all committee channel uploads, including clips, floor speeches and Shorts.'}
            </p>
            <Leaderboard rows={rows} hearings={fullOnly ? selectedHearings : null} />
          </section>
        </>
      )}
      {meetings && <ClosedMeetings report={meetings} />}
    </div>
  );
}

function ClosedMeetings({ report }: { report: MeetingCoverage }) {
  const { series, senateStart, closed119, security, withRecording, open, additional } = report;
  const max = Math.max(...series.map(([, count]) => count));
  return (
    <section className="dash-card dash-closed" aria-label="Closed meetings by Congress">
      <figure>
        <h2 className="dash-card-title">Closed meetings by Congress</h2>
        <p className="dash-card-sub">All committees, independent of the video filters.</p>
        <ol className="dash-closed-chart">
          {series.map(([congress, count]) => (
            <li key={congress} className={congress === senateStart ? 'dash-senate-start' : undefined}>
              <span>{ordinal(congress)}</span>
              <span className="dash-closed-track" aria-hidden="true">
                <span style={{ width: `${pct(count, max)}%` }} />
              </span>
              <strong>{count}</strong>
            </li>
          ))}
        </ol>
        <figcaption>
          The line marks the start of Senate coverage.
          {additional > 0 && ` A separate search found video for ${additional} more open ${additional === 1 ? 'meeting' : 'meetings'} in the 119th.`}
        </figcaption>
      </figure>
      <aside>
        <h3 className="dash-card-title">Myth We Checked &amp; Killed</h3>
        <p>
          Senate tracking began in the {ordinal(senateStart)}, so comparing the 113th and
          119th alone can’t establish a surge in secrecy. In the 119th, Senate Intelligence (SLIN)
          and Armed Services (SSAS) held about {Math.round(pct(security, closed119) / 10) * 10}%
          of closed meetings ({security} of {closed119}), including classified briefings, while
          <strong> {share(withRecording, open)}</strong> of open meetings had recordings.
        </p>
      </aside>
    </section>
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

function ChartTable({ caption, children }: { caption: string; children: ReactNode }) {
  return (
    <details className="dash-table-details">
      <summary aria-label={`View as table — ${caption}`}>View as table</summary>
      <div className="dash-table-wrap" tabIndex={0} role="region" aria-label={caption}>
        <table className="dash-table">
          <caption>{caption}</caption>
          {children}
        </table>
      </div>
    </details>
  );
}

/** The two populations share committee keys, but only uploads have Event ID counts. */
function Leaderboard({ rows, hearings }: { rows: ReportRow[]; hearings: HearingCount[] | null }) {
  const committees = rankCommittees(hearings ?? rows).map(entry => {
    const name = entry.committee.replace(/,(?=\S)/g, ', ');
    return {
      ...entry,
      displayName: entry.chamber === 'house' && !name.startsWith('House ') ? `House ${name}` : name,
      withId: entry.missing === null ? null : entry.total - entry.missing,
    };
  });
  const max = committees[0]?.total ?? 0;

  if (!committees.length) {
    return <p className="dash-status">{hearings ? 'No full hearing recordings' : 'No uploads'} match these filters.</p>;
  }

  return (
    <div aria-live="polite">
      {!hearings && <Legend />}
      <ol className="dash-board">
        {committees.map((entry) => {
          const { displayName, withId } = entry;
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
                {withId === null ? (
                  <span className="dash-board-seg" style={{ width: `${pct(entry.total, max)}%`, background: COLOR_WITH }} />
                ) : withId > 0 && (
                  <span
                    className="dash-board-seg"
                    style={{
                      width: `${pct(withId, max)}%`,
                      background: COLOR_WITH,
                    }}
                    title={`Has Event ID: ${formatInt.format(withId)}`}
                  />
                )}
                {entry.missing !== null && entry.missing > 0 && (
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
                <small>{withId === null ? 'full hearings' : `${Math.round(pct(withId, entry.total))}% tagged`}</small>
              </span>
            </li>
          );
        })}
      </ol>
      <ChartTable caption={hearings ? 'Full hearing recordings by committee' : 'Channel videos by committee'}>
        <thead>
          <tr>
            <th scope="col">Committee</th>
            <th scope="col" className="num">{hearings ? 'Full hearings' : 'Total videos'}</th>
            {!hearings && <>
              <th scope="col" className="num">Has Event ID</th>
              <th scope="col" className="num">Missing Event ID</th>
            </>}
          </tr>
        </thead>
        <tbody>
          {committees.map(({ key, displayName, total, withId, missing }) => (
            <tr key={key}>
              <th scope="row">{displayName}</th>
              <td className="num">{formatInt.format(total)}</td>
              {withId !== null && missing !== null && <>
                <td className="num">{formatInt.format(withId)}</td>
                <td className="num">{formatInt.format(missing)}</td>
              </>}
            </tr>
          ))}
        </tbody>
      </ChartTable>
    </div>
  );
}

function coverageByCongress(rows: ReportRow[]) {
  return [...groupBy(rows, (r) => r.congress)]
    .map(([congress, group]) => ({
      congress,
      ...sumTotals(group),
      controls: [...new Set(group.map((r) => r.control))],
      controlLabels: [...new Set(group.map(({ chamber, control }) =>
        chamber === 'joint' && !control ? JOINT_CONTROL : `${titleCase(chamber)}: ${control || '—'}`,
      ))],
    }))
    .sort((a, b) => a.congress - b.congress);
}

// Resize just the plot. Keep one SVG unit per CSS pixel, even on narrow screens.
function CongressPlot({ congresses }: { congresses: ReturnType<typeof coverageByCongress> }) {
  const plot = useRef<HTMLDivElement>(null);
  const [availableWidth, setAvailableWidth] = useState(640);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setAvailableWidth(Math.floor(entry.contentRect.width)));
    observer.observe(plot.current!);
    return () => observer.disconnect();
  }, []);
  const height = 260;
  const margin = { top: 12, right: 8, bottom: 44, left: 56 };
  const width = Math.max(availableWidth, margin.left + margin.right + 26 * congresses.length);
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
    <div
      ref={plot}
      className="dash-plot"
      tabIndex={width > availableWidth ? 0 : undefined}
      role="region"
      aria-label="Videos by Congress chart"
    >
      <svg
        width={width}
        height={height}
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
    </div>
  );
}

function CongressColumns({ rows }: { rows: ReportRow[] }) {
  const congresses = coverageByCongress(rows);
  return (
    <div>
      <Legend />
      <CongressPlot congresses={congresses} />
      <ChartTable caption="Event ID coverage by Congress">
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
              <td>{entry.controlLabels.join(' · ')}</td>
              <td className="num">{formatInt.format(entry.withId)}</td>
              <td className="num">{formatInt.format(entry.missing)}</td>
              <td className="num">{formatInt.format(entry.total)}</td>
            </tr>
          ))}
        </tbody>
      </ChartTable>
    </div>
  );
}

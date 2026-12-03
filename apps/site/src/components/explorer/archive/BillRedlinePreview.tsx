import {
  adaptBillRedlinePreview,
  boundBillRedlinePreviewModel,
  type BillRedlineBlock,
  type BillRedlinePayloadInput,
  type BillRedlinePreviewModel,
  type RedlineAdapterOptions,
} from './bill-redline.ts';

const STATUS_LABELS: Record<BillRedlineBlock['status'], string> = {
  applied: 'Applied preview',
  partial: 'Partial preview',
  unapplied: 'Unapplied',
  non_diffable: 'Non-U.S.C. / Act-relative',
  parse_warning: 'Parse warning',
};

function effectiveDateLabel(
  effectiveDate: string | null,
  status: BillRedlineBlock['effectiveDateStatus'],
  hasEnactmentRelative: boolean,
): string | null {
  if (status === 'unambiguous' && effectiveDate) {
    return `Effective ${effectiveDate}`;
  }
  if (status === 'multiple_dates') {
    return 'Multiple effective dates (see section text)';
  }
  if (status === 'mixed_enactment_relative') {
    return 'Mixed calendar and enactment-relative dates (see section text)';
  }
  if (status === 'none' && hasEnactmentRelative) {
    return 'Effective on enactment';
  }
  return null;
}

function isPreviewModel(value: BillRedlinePayloadInput | BillRedlinePreviewModel): value is BillRedlinePreviewModel {
  return (
    typeof value === 'object'
    && value !== null
    && !Array.isArray(value)
    && 'summary' in value
    && 'totalBlocks' in value
    && Array.isArray((value as BillRedlinePreviewModel).blocks)
  );
}

export interface BillRedlinePreviewProps {
  payload?: BillRedlinePayloadInput | BillRedlinePreviewModel | null;
  options?: RedlineAdapterOptions;
  heading?: string;
}

/**
 * Bounded, XSS-safe React preview of structured statutory bill amendment blocks
 * and offset-mapped redline diffs. Always enforces adapter bounds even on
 * prebuilt `BillRedlinePreviewModel` inputs.
 */
export function BillRedlinePreview({
  payload,
  options,
  heading = 'Statutory Amendment Redline Preview',
}: BillRedlinePreviewProps) {
  if (!payload) return null;
  const model = isPreviewModel(payload)
    ? boundBillRedlinePreviewModel(payload, options)
    : adaptBillRedlinePreview(payload, options);
  if (model.blocks.length === 0) return null;

  const billEffective = effectiveDateLabel(
    model.effectiveDate,
    model.effectiveDateStatus,
    model.hasEnactmentRelativeDate,
  );

  return (
    <section className="archive-entity-section archive-redline" aria-label={heading} data-bill-redline-preview>
      <div className="archive-redline-header">
        <h3>
          {heading} ({model.totalBlocksExact === false ? `${model.blocks.length}+` : model.totalBlocks})
        </h3>
        <div className="archive-pill-list">
          {model.summary.applied > 0 && (
            <span className="archive-redline-badge archive-redline-badge-applied">
              {model.summary.applied} applied
            </span>
          )}
          {model.summary.partial > 0 && (
            <span className="archive-redline-badge archive-redline-badge-partial">
              {model.summary.partial} partial
            </span>
          )}
          {model.summary.unapplied > 0 && (
            <span className="archive-redline-badge archive-redline-badge-unapplied">
              {model.summary.unapplied} unapplied
            </span>
          )}
          {model.summary.nonDiffable > 0 && (
            <span className="archive-redline-badge archive-redline-badge-non-diffable">
              {model.summary.nonDiffable} non-diffable
            </span>
          )}
          {billEffective && (
            <span className="archive-redline-badge">{billEffective}</span>
          )}
        </div>
      </div>

      {model.truncatedBlocks > 0 && (
        <p role="status" className="archive-source-meta">
          {model.totalBlocksExact === false
            ? `Showing first ${model.blocks.length} amendment blocks (additional blocks omitted for bounded preview).`
            : `Showing first ${model.blocks.length} of ${model.totalBlocks} amendment blocks (${model.truncatedBlocks} omitted for bounded preview).`}
        </p>
      )}

      <div className="archive-redline-list">
        {model.blocks.map((block, index) => {
          const blockEff = effectiveDateLabel(
            block.effectiveDate,
            block.effectiveDateStatus,
            block.hasEnactmentRelativeDate,
          );
          const warnings = [...new Set([...block.parseWarnings, ...block.unappliedReasons, ...block.notes])];

          return (
            <article
              key={`${block.target}:${index}`}
              className="archive-redline-card"
              data-redline-status={block.status}
              data-redline-scope={block.scopeReliability}
            >
              <header className="archive-redline-card-head">
                <div>
                  <strong className="archive-redline-target">{block.target}</strong>
                  {block.actName && (
                    <span className="archive-source-meta"> · {block.actName}</span>
                  )}
                </div>
                <div className="archive-pill-list">
                  <span className={`archive-redline-badge archive-redline-badge-${block.status}`}>
                    {STATUS_LABELS[block.status]}
                  </span>
                  {block.diffOmitted && (
                    <span className="archive-redline-badge archive-redline-badge-warning" data-redline-diff-omitted>
                      Diff omitted (exceeds preview budget)
                    </span>
                  )}
                  {block.scopeReliability === 'heuristic' && (
                    <span className="archive-redline-badge archive-redline-badge-warning">
                      Heuristic scope
                    </span>
                  )}
                  {block.scopeReliability === 'unscoped' && (
                    <span className="archive-redline-badge archive-redline-badge-warning">
                      Unscoped fallback
                    </span>
                  )}
                  {block.isNonUscOrActRelative && block.status !== 'non_diffable' && (
                    <span className="archive-redline-badge archive-redline-badge-non-diffable">
                      Act-relative / Non-U.S.C.
                    </span>
                  )}
                  {blockEff && <span className="archive-redline-badge">{blockEff}</span>}
                </div>
              </header>

              {block.segments.length > 0 ? (
                <div className="archive-redline-diff" data-redline-diff>
                  {block.segments.map((seg, segIdx) => {
                    if (seg.kind === 'del') {
                      return (
                        <del key={segIdx} className="archive-redline-del">
                          {seg.text}
                        </del>
                      );
                    }
                    if (seg.kind === 'ins') {
                      return (
                        <ins key={segIdx} className="archive-redline-ins">
                          {seg.text}
                        </ins>
                      );
                    }
                    return <span key={segIdx}>{seg.text}</span>;
                  })}
                  {block.truncated && (
                    <span className="archive-source-meta" data-redline-truncated>
                      {block.omittedCharsExact !== false && block.omittedChars > 0
                        ? ` … (${block.omittedChars.toLocaleString('en-US')} more characters omitted)`
                        : ' … (additional text omitted for bounded preview)'}
                    </span>
                  )}
                </div>
              ) : block.rawExcerpt ? (
                <p className="archive-redline-raw">{block.rawExcerpt}</p>
              ) : (
                <p className="archive-source-meta">
                  No statutory corpus text was available to diff this amendment block.
                </p>
              )}

              {warnings.length > 0 && (
                <details className="archive-provenance-details archive-redline-notes">
                  <summary>
                    Amendment review notes ({warnings.length})
                  </summary>
                  <ul>
                    {warnings.map((item, wIdx) => (
                      <li key={wIdx}>{item}</li>
                    ))}
                  </ul>
                </details>
              )}
            </article>
          );
        })}
      </div>
    </section>
  );
}

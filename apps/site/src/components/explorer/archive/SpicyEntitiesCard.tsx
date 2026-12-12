import {useEffect, useMemo, useRef, useState} from 'react';
import {PublicLink} from './ArchiveRows.tsx';
import {readEnrichment} from './enrichment-assets.ts';
import {
  formatRelationshipDates,
  lookupSpicyEntities,
  relationshipTypeLabel,
  type ResolvedSpicyEntity,
  type ResolvedStandingRelationship,
  type SpicyEntitiesLookupResponse,
} from './spicyentities-lookup.ts';

function RelationshipRow({
  rel,
  entityKind,
  showTypeBadge,
  onWitness,
}: {
  rel: ResolvedStandingRelationship;
  entityKind: string;
  showTypeBadge: boolean;
  onWitness?: (key: string) => void;
}) {
  const displayName = rel.counterparty_name || rel.counterparty_entity_id;
  const dateLabel = formatRelationshipDates(rel);
  const canOpenWitness =
    entityKind === 'organization' &&
    rel.relationship_type === 'testified_representing' &&
    rel.subject_system === 'ct_witness_appearance' &&
    Boolean(rel.subject_identifier) &&
    Boolean(onWitness);

  return (
    <li data-relationship-type={rel.relationship_type} data-relationship-direction={rel.direction}>
      <div className="archive-relationship-row">
        {showTypeBadge && (
          <span className="archive-measure-pill archive-relationship-badge">
            {relationshipTypeLabel(rel.relationship_type, rel.direction, entityKind)}
          </span>
        )}
        {canOpenWitness && onWitness ? (
          <button
            type="button"
            className="explorer-text-button"
            onClick={() => onWitness(rel.subject_identifier)}
          >
            <strong>{displayName}</strong>
          </button>
        ) : (
          <strong>{displayName}</strong>
        )}{' '}
        <code className="archive-entity-id-code">{rel.counterparty_entity_id}</code>
        {dateLabel && <span className="archive-source-meta"> · {dateLabel}</span>}
        {rel.episode_count > 1 && (
          <span className="archive-source-meta">
            {' '}
            · {rel.episode_count} {rel.relationship_type === 'testified_representing' ? 'appearances' : 'episodes'}
          </span>
        )}
      </div>
      {(rel.role_detail || rel.asserted_by) && (
        <p className="archive-source-meta archive-relationship-detail">
          {[rel.role_detail, rel.asserted_by ? `Source: ${rel.asserted_by}` : null]
            .filter(Boolean)
            .join(' · ')}
        </p>
      )}
    </li>
  );
}

function EntityStandingRelationships({
  entity,
  onWitness,
}: {
  entity: ResolvedSpicyEntity;
  onWitness?: (key: string) => void;
}) {
  const [showAllTestified, setShowAllTestified] = useState(false);
  const [showAllOther, setShowAllOther] = useState(false);

  const rels = entity.relationships ?? [];
  if (rels.length === 0) return null;

  const isOrg = entity.entity_kind === 'organization';
  const testifiedRels = rels.filter((r) => r.relationship_type === 'testified_representing');
  const otherRels = rels.filter((r) => r.relationship_type !== 'testified_representing');

  const testifiedTotal = entity.relationshipsSummary?.byType?.testified_representing ?? testifiedRels.length;
  const otherTotal = Math.max(
    otherRels.length,
    (entity.relationshipsSummary?.total ?? rels.length) - testifiedTotal,
  );

  const testifiedLimit = 8;
  const otherLimit = 10;
  const shownTestified = showAllTestified ? testifiedRels : testifiedRels.slice(0, testifiedLimit);
  const shownOther = showAllOther ? otherRels : otherRels.slice(0, otherLimit);

  return (
    <div className="archive-spicyentities-relationships" data-spicyentities-relationships="true">
      {testifiedRels.length > 0 && (
        <div
          className="archive-spicyentities-rel-group"
          data-spicyentities-rel-group="testified_representing"
        >
          <p className="archive-spicyentities-rel-heading">
            <strong>
              {isOrg
                ? `Witnesses who testified representing this organization (${testifiedTotal})`
                : `Canonical organizations testified representing (${testifiedTotal})`}
            </strong>
          </p>
          <ul className="archive-entity-list archive-relationship-list">
            {shownTestified.map((rel) => (
              <RelationshipRow
                key={`${rel.direction}:${rel.relationship_key}`}
                rel={rel}
                entityKind={entity.entity_kind}
                showTypeBadge={false}
                onWitness={onWitness}
              />
            ))}
          </ul>
          {testifiedRels.length > testifiedLimit && (
            <div className="archive-pill-list" style={{marginTop: '0.25rem'}}>
              <button
                type="button"
                className="archive-measure-pill"
                onClick={() => setShowAllTestified((v) => !v)}
              >
                {showAllTestified
                  ? 'Show fewer'
                  : `Show all ${testifiedRels.length} loaded${testifiedTotal > testifiedRels.length ? ` (of ${testifiedTotal})` : ''}`}
              </button>
            </div>
          )}
        </div>
      )}

      {otherRels.length > 0 && (
        <div
          className="archive-spicyentities-rel-group"
          data-spicyentities-rel-group={isOrg ? 'institutional' : 'standing'}
        >
          <p className="archive-spicyentities-rel-heading">
            <strong>
              {isOrg
                ? `Institutional & revolving-door relationships (${otherTotal})`
                : `Government, revolving-door & campaign relationships (${otherTotal})`}
            </strong>
          </p>
          <ul className="archive-entity-list archive-relationship-list">
            {shownOther.map((rel) => (
              <RelationshipRow
                key={`${rel.direction}:${rel.relationship_key}`}
                rel={rel}
                entityKind={entity.entity_kind}
                showTypeBadge={true}
                onWitness={onWitness}
              />
            ))}
          </ul>
          {otherRels.length > otherLimit && (
            <div className="archive-pill-list" style={{marginTop: '0.25rem'}}>
              <button
                type="button"
                className="archive-measure-pill"
                onClick={() => setShowAllOther((v) => !v)}
              >
                {showAllOther
                  ? 'Show fewer relationships'
                  : `Show all ${otherRels.length} loaded${otherTotal > otherRels.length ? ` (of ${otherTotal})` : ''}`}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function PreparedRelationships({entity, onWitness}: {
  entity: ResolvedSpicyEntity;
  onWitness?: (key: string) => void;
}) {
  const [rows, setRows] = useState<ResolvedStandingRelationship[] | null>(null);
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const ref = entity.relationshipsRef;
  if (!ref || rows) return <EntityStandingRelationships entity={rows ? {...entity, relationships:rows} : entity} onWitness={onWitness}/>;
  const total = entity.relationshipsSummary.total;
  async function show() {
    if (!ref) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setStatus('loading');
    try {
      const details = await readEnrichment(ref, controller.signal);
      if (details?.entityId !== entity.entity_id || !Array.isArray(details.relationships) ||
          details.relationships.length !== Math.min(total, 60)) throw new Error('Invalid relationship details');
      if (!controller.signal.aborted) setRows(details.relationships);
    } catch {
      if (!controller.signal.aborted) setStatus('error');
    }
  }
  return <div className="archive-spicyentities-relationships">
    <button type="button" className="archive-measure-pill" onClick={show} disabled={status === 'loading'}>
      {status === 'loading' ? 'Loading relationships…' : status === 'error' ? 'Retry relationships' :
        total > 60 ? `View first 60 of ${total} relationships` : `View ${total} relationships`}
    </button>
    {status === 'error' && <span role="status"> Relationship details unavailable.</span>}
  </div>;
}

export function SpicyEntitiesCard({
  identifiers,
  witnessKeys,
  entityKind,
  manifestUrl,
  publicationUrl,
  initialResult,
  onWitness,
}: {
  identifiers: readonly {readonly scheme: string; readonly value: string}[];
  witnessKeys?: readonly string[];
  entityKind?: 'person' | 'organization';
  manifestUrl?: string;
  publicationUrl?: string;
  initialResult?: SpicyEntitiesLookupResponse | null;
  onWitness?: (key: string) => void;
}) {
  const validIds = useMemo(
    () => identifiers.filter((i) => i.scheme.trim() && i.value.trim()),
    [identifiers],
  );
  const validWitnessKeys = useMemo(
    () => (witnessKeys ?? []).map((k) => k.trim()).filter(Boolean),
    [witnessKeys],
  );
  const lookupSignature = useMemo(
    () =>
      `${entityKind ?? ''}|${validIds.map((i) => `${i.scheme}:${i.value}`).join(',')}|${validWitnessKeys.join(',')}`,
    [entityKind, validIds, validWitnessKeys],
  );

  const [liveState, setState] = useState<
    | {status: 'idle'}
    | {status: 'loading'}
    | {status: 'done'; result: SpicyEntitiesLookupResponse}
    | {status: 'error'; message: string}
  >(() => (initialResult ? {status: 'done', result: initialResult} : {status: 'idle'}));

  const state = initialResult ? {status: 'done' as const, result: initialResult} : liveState;
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    if (initialResult) {
      setState({status: 'done', result: initialResult});
    } else {
      setState({status: 'idle'});
    }
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [lookupSignature, initialResult]);

  if (validIds.length === 0 && validWitnessKeys.length === 0 && !initialResult) return null;

  async function handleResolve() {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setState({status: 'loading'});
    try {
      const result = await lookupSpicyEntities(validIds, {
        witnessKeys: validWitnessKeys,
        ...(entityKind ? {entityKind} : {}),
        ...(manifestUrl ? {manifestUrl} : {}),
        ...(publicationUrl ? {publicationUrl} : {}),
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      setState({status: 'done', result});
    } catch (err) {
      if (controller.signal.aborted) return;
      setState({
        status: 'error',
        message: err instanceof Error ? err.message : 'Unable to reach SpicyEntities lookup pack.',
      });
    }
  }

  return (
    <div className="archive-entity-meta" data-spicyentities-live-lookup="true">
      <strong>SpicyEntities registry:</strong>{' '}
      {state.status === 'idle' && (
        <button type="button" className="archive-measure-pill" onClick={handleResolve}>
          Resolve canonical identity, IDs &amp; standing relationships
        </button>
      )}
      {state.status === 'loading' && (
        <span>Resolving identity &amp; standing relationships from published SpicyEntities pack…</span>
      )}
      {state.status === 'error' && (
        <span>
          Lookup unavailable ({state.message}).{' '}
          <button type="button" className="archive-measure-pill" onClick={handleResolve}>
            Retry
          </button>
        </span>
      )}
      {state.status === 'done' && !state.result.resolved && (
        <span>
          No publishable match found in the SpicyEntities release ({state.result.asOf ?? 'latest'}).
        </span>
      )}
      {state.status === 'done' && state.result.resolved && (
        <div className="archive-spicyentities-results">
          {state.result.lookupReleaseId && <p className="archive-source-meta" title={state.result.lookupReleaseId}>
            Registry snapshot as of {state.result.asOf}.
          </p>}
          {state.result.entities.map((ent) => (
            <div key={ent.entity_id} style={{marginTop: '0.35rem'}}>
              <div>
                <strong>{ent.canonical_name}</strong>{' '}
                <code>{ent.entity_id}</code>
                {ent.kind_detail ? ` · ${ent.kind_detail}` : ''}
                {ent.resolution_status && ent.resolution_status !== 'current'
                  ? ` · ${ent.resolution_status}`
                  : ''}
                {ent.current_successor_entity_ids.length > 0
                  ? ` → successors: ${ent.current_successor_entity_ids.join(', ')}`
                  : ''}
              </div>
              {ent.identifiers.length > 0 && (
                <details className="archive-registry-identifiers">
                  <summary>Source identifiers</summary>
                  <div className="archive-pill-list" style={{marginTop: '0.25rem'}}>
                    {ent.identifiers.slice(0, 12).map((id) => (
                      <span key={`${id.source_system}:${id.source_identifier}`} className="archive-measure-pill">
                        {id.externalUrl ? (
                          <PublicLink url={id.externalUrl}>
                            {id.source_system}: {id.source_identifier}
                          </PublicLink>
                        ) : (
                          `${id.source_system}: ${id.source_identifier}`
                        )}
                      </span>
                    ))}
                  </div>
                </details>
              )}
              {ent.spicyGovLinks.length > 0 && (
                <div className="archive-pill-list" style={{marginTop: '0.25rem'}}>
                  {ent.spicyGovLinks.map((link) => (
                    <span key={link.href} className="archive-measure-pill">
                      <PublicLink url={link.href}>{link.label}</PublicLink>
                    </span>
                  ))}
                </div>
              )}
              <PreparedRelationships key={ent.entity_id+String(ent.relationshipsRef?.[0] ?? '')} entity={ent} onWitness={onWitness} />
              {!state.result.relationshipsAvailable && <span className="archive-source-meta">Standing relationships unavailable.</span>}
            </div>
          ))}
          {state.result.witnessDecisions.length > 0 && (
            <div style={{marginTop: '0.35rem'}}>
              <strong>Reviewed witness–lobbyist links (REF-085):</strong>{' '}
              {state.result.witnessDecisions.map((d, i) => (
                <span key={`${d.witness_key}:${d.lda_lobbyist_id ?? i}`} className="archive-measure-pill">
                  {d.decision}
                  {d.lda_lobbyist_id ? ` · LDA ${d.lda_lobbyist_id}` : ''}
                  {d.rule ? ` (${d.rule})` : ''}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

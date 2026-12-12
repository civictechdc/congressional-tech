import {useEffect, useMemo, useRef, useState} from 'react';
import {TestimonyGroups} from './TestimonyGroups.tsx';
import {ProfileSources} from './ProfileSources.tsx';
import {externalEntityIdUrl} from './entity-resolvers.ts';
import {readEnrichment} from './enrichment-assets.ts';
import {
  formatRelationshipDates,
  lookupSpicyEntities,
  relationshipTypeLabel,
  type ResolvedSpicyEntity,
  type ResolvedStandingRelationship,
  type SpicyEntitiesLookupResponse,
} from './spicyentities-lookup.ts';

function fecRecord(rel: ResolvedStandingRelationship) {
  const incoming = rel.direction === 'incoming';
  const scheme = incoming ? rel.subject_system : rel.object_system;
  const id = String(incoming ? rel.subject_identifier : rel.object_identifier).trim().toUpperCase();
  if (!((scheme === 'fec_committee' && /^C\d{8}$/.test(id)) ||
        (scheme === 'fec_candidate' && /^[HPS]\d[A-Z0-9]{7}$/.test(id)))) return null;
  return {scheme,id,url:externalEntityIdUrl(scheme,id)!};
}

function standingGroups(rows: ResolvedStandingRelationship[]) {
  const groups = new Map<string,ResolvedStandingRelationship[]>();
  for (const row of rows) {
    const key = JSON.stringify([row.counterparty_entity_id || row.relationship_key,fecRecord(row)?.id]);
    const group = groups.get(key) ?? [];
    group.push(row);
    groups.set(key,group);
  }
  return [...groups.entries()];
}

function RelationshipRow({rows,entityKind,disambiguate}:{
  rows: ResolvedStandingRelationship[]; entityKind: string; disambiguate: boolean;
}) {
  const first = rows[0], fec = fecRecord(first);
  const name = rows.find(row=>row.counterparty_name && row.counterparty_name !== row.counterparty_entity_id)?.counterparty_name ||
    (first.counterparty_kind === 'organization' ? 'Unnamed organization' : 'Unnamed person or entity');
  const descriptions = [...new Set(rows.map(row=>[
    relationshipTypeLabel(row.relationship_type,row.direction,entityKind),row.role_detail,formatRelationshipDates(row),
  ].filter(Boolean).join(' · ')))];
  return <li data-relationship-type={first.relationship_type} data-relationship-direction={first.direction}>
    <strong>{fec ? <a href={fec.url} target="_blank" rel="noreferrer" title="View filings with the Federal Election Commission">{name}</a> : name}</strong>
    {descriptions.map(text=><div className="archive-source-meta" key={text}>{text}</div>)}
    {disambiguate && fec && <span className="archive-source-meta">FEC registration {fec.id}</span>}
    {rows.some(row=>row.conflict) && <p className="archive-source-meta">Sources disagree about this relationship.</p>}
    <details><summary>Source {rows.length===1?'record':`records (${rows.length})`}</summary>
      <ul>{rows.map((row,i)=><li key={row.relationship_key+':'+i}>
        {row.counterparty_name && row.counterparty_name!==name && <strong>{row.counterparty_name} · </strong>}
        {[relationshipTypeLabel(row.relationship_type,row.direction,entityKind),row.role_detail,
          row.valid_from && 'From '+row.valid_from,row.valid_through && 'Through '+row.valid_through,
          row.is_current && (row.assumed_open ? 'Assumed open' : 'Marked current'),
          row.episode_count>1 && row.episode_count+' recorded episodes',row.asserted_by || 'Source unspecified',
          fecRecord(row)?.id || row.counterparty_entity_id].filter(Boolean).join(' · ')}
      </li>)}</ul>
    </details>
  </li>;
}

function EntityStandingRelationships({
  entity,
}: {
  entity: ResolvedSpicyEntity;
}) {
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

  const otherLimit = 10;
  const groups = standingGroups(otherRels);
  const shownOther = showAllOther ? groups : groups.slice(0, otherLimit);
  const names = new Map<string,number>();
  for (const [,rows] of groups) {
    const name = (rows[0].counterparty_name || '').trim().toLowerCase();
    names.set(name,(names.get(name) ?? 0)+1);
  }
  const campaigns = otherRels.length>0 && otherRels.every(row=>fecRecord(row)?.scheme === 'fec_committee');

  return (
    <div className="archive-spicyentities-relationships" data-spicyentities-relationships="true">
      {testifiedRels.length > 0 && <TestimonyGroups rows={testifiedRels} total={testifiedTotal} isOrg={isOrg}/>}

      {otherRels.length > 0 && (
        <div
          className="archive-spicyentities-rel-group"
          data-spicyentities-rel-group={isOrg ? 'institutional' : 'standing'}
        >
          <p className="archive-spicyentities-rel-heading">
            <strong>
              {campaigns ? 'Campaign committees' : 'Related people and organizations'} ({groups.length})
            </strong>
          </p>
          {otherTotal>otherRels.length && <p className="archive-source-meta">Based on {otherRels.length} of {otherTotal.toLocaleString()} relationship records.</p>}
          <ul className="archive-entity-list archive-relationship-list">
            {shownOther.map(([key,rows])=><RelationshipRow key={key} rows={rows} entityKind={entity.entity_kind}
              disambiguate={(names.get((rows[0].counterparty_name || '').trim().toLowerCase()) ?? 0)>1}/>)}
          </ul>
          {groups.length > otherLimit && (
            <div className="archive-pill-list" style={{marginTop: '0.25rem'}}>
              <button
                type="button"
                className="archive-measure-pill"
                onClick={() => setShowAllOther((v) => !v)}
              >
                {showAllOther
                  ? 'Show fewer relationships'
                  : `Show all ${groups.length}`}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function PreparedRelationships({entity}: {
  entity: ResolvedSpicyEntity;
}) {
  const [rows, setRows] = useState<ResolvedStandingRelationship[] | null>(null);
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const ref = entity.relationshipsRef;
  if (!ref || rows) return <EntityStandingRelationships entity={rows ? {...entity, relationships:rows} : entity}/>;
  const total = entity.relationshipsSummary.total;
  const testimonyOnly = entity.relationshipsSummary.byType.testified_representing === total;
  const label = testimonyOnly
    ? (entity.entity_kind === 'organization' ? 'Explore witnesses and testimony' : 'Explore organizations represented in testimony')
    : 'Explore relationships';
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
        total > 60 ? label+' (first 60 of '+total.toLocaleString()+' records)' : label}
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
}: {
  identifiers: readonly {readonly scheme: string; readonly value: string}[];
  witnessKeys?: readonly string[];
  entityKind?: 'person' | 'organization';
  manifestUrl?: string;
  publicationUrl?: string;
  initialResult?: SpicyEntitiesLookupResponse | null;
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
    <>
      <ProfileSources identifiers={validIds}
        entities={state.status === 'done' ? state.result.entities : []}
        witnessDecisions={state.status === 'done' ? state.result.witnessDecisions : []} />
      <div className="archive-entity-meta" data-spicyentities-live-lookup="true">
        {state.status === 'idle' && (
          <button type="button" className="archive-measure-pill" onClick={handleResolve}>
            Find related records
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
            {state.result.entities.map((ent) => (
              <div key={ent.entity_id} style={{marginTop: '0.35rem'}}>
                {state.result.entities.length > 1 && <strong>{ent.canonical_name}</strong>}
                {ent.resolution_status && ent.resolution_status !== 'current' && <p>{ent.canonical_name} · {ent.resolution_status}</p>}
                <PreparedRelationships key={ent.entity_id+String(ent.relationshipsRef?.[0] ?? '')} entity={ent} />
                {!state.result.relationshipsAvailable && <span className="archive-source-meta">Standing relationships unavailable.</span>}
              </div>
            ))}
            {state.result.lookupReleaseId && <details className="archive-source-meta archive-match-source">
              <summary>About the registry match</summary>
              <p>SpicyEntities · {state.result.asOf}</p>
              {state.result.entities.map(ent=><p key={ent.entity_id}>{ent.canonical_name}{ent.kind_detail && ' · '+ent.kind_detail.replaceAll('_',' ')}
                {ent.current_successor_entity_ids.length > 0 && ' · Successors: '+ent.current_successor_entity_ids.join(', ')}</p>)}
            </details>}
            {state.result.witnessDecisions.length > 0 && (
              <div style={{marginTop: '0.35rem'}}>
                <strong>Reviewed witness–lobbyist links:</strong>{' '}
                {state.result.witnessDecisions.map((decision, i) => (
                  <span key={i} className="archive-measure-pill" title={decision.rule ?? undefined}>{decision.decision}</span>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </>
  );
}

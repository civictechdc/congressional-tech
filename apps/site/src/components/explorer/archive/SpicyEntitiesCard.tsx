import {useEffect, useRef, useState} from 'react';
import {TestimonyGroups} from './TestimonyGroups.tsx';
import {ProfileSources} from './ProfileSources.tsx';
import {externalEntityIdUrl} from './entity-resolvers.ts';
import {readEnrichment} from './enrichment-assets.ts';
import {
  formatRelationshipDates,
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
      if (!entity.scopeHash || details?.scopeHash !== entity.scopeHash ||
          details?.entityId !== entity.entity_id || !Array.isArray(details.relationships) ||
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

export function SpicyEntitiesCard({identifiers,initialResult:result,nativeSources}: {
  nativeSources?:boolean;
  identifiers: readonly {readonly scheme: string; readonly value: string}[];
  initialResult?: SpicyEntitiesLookupResponse | null;
}) {
  // The registry itself cannot establish membership of this archive profile.
  // Only use the prepared answer selected with this record, even on retry.
  if (!result?.attribution) return nativeSources ? <ProfileSources identifiers={identifiers}/> : null;
  if (result.attribution === 'held') return <p className="archive-source-meta">
    We couldn’t verify this witness’s identity across sources. Hearing records and original documents are still available.
  </p>;
  if (result.attribution === 'unmapped') return null;
  const limited = result.attribution === 'partial';
  return <>
    {limited && result.entities.some(entity=>entity.relationshipsSummary.total>0) &&
      <p className="archive-source-meta">Only testimony linked to these appearances is shown.</p>}
    {!limited && <ProfileSources identifiers={identifiers} entities={result.entities} witnessDecisions={result.witnessDecisions}>
      {result.lookupReleaseId && <>
        <p>SpicyEntities{result.asOf && ' · '+result.asOf}</p>
        {!result.resolved && <p>No verified registry match for this profile.</p>}
        {result.entities.map(ent=><p key={ent.entity_id}>
          {ent.canonical_name}{ent.kind_detail && ' · '+ent.kind_detail.replaceAll('_',' ')}
          {ent.current_successor_entity_ids.length > 0 && ' · Successors: '+ent.current_successor_entity_ids.join(', ')}
        </p>)}
      </>}
      {result.witnessDecisions.map((review,i)=>
        <p key={i}>Lobbyist match review · {review.decision.replaceAll('_',' ')}{review.rule && ' · '+review.rule}</p>)}
    </ProfileSources>}
    {result.resolved && <div className="archive-entity-meta archive-spicyentities-results">
      {result.entities.map(ent=><div key={ent.entity_id} style={{marginTop:'0.35rem'}}>
        {result.entities.length > 1 && <strong>{ent.canonical_name}</strong>}
        {ent.resolution_status && ent.resolution_status !== 'current' &&
          <p>{ent.canonical_name} · {ent.resolution_status.replaceAll('_',' ')}</p>}
        <PreparedRelationships key={ent.entity_id+String(ent.relationshipsRef?.[0] ?? '')} entity={ent} />
        {!result.relationshipsAvailable && <span className="archive-source-meta">Related records are unavailable.</span>}
      </div>)}
    </div>}
  </>;
}

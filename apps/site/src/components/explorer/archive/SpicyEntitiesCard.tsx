import {useState} from 'react';
import {PublicLink} from './ArchiveRows.tsx';
import {
  lookupSpicyEntities,
  type SpicyEntitiesLookupResponse,
} from './spicyentities-lookup.ts';

export function SpicyEntitiesCard({
  identifiers,
  witnessKeys,
  manifestUrl,
}: {
  identifiers: readonly {readonly scheme: string; readonly value: string}[];
  witnessKeys?: readonly string[];
  manifestUrl?: string;
}) {
  const [state, setState] = useState<
    | {status: 'idle'}
    | {status: 'loading'}
    | {status: 'done'; result: SpicyEntitiesLookupResponse}
    | {status: 'error'; message: string}
  >({status: 'idle'});

  const validIds = identifiers.filter((i) => i.scheme.trim() && i.value.trim());
  const validWitnessKeys = (witnessKeys ?? []).filter((k) => k.trim());
  if (validIds.length === 0 && validWitnessKeys.length === 0) return null;

  async function handleResolve() {
    setState({status: 'loading'});
    try {
      const result = await lookupSpicyEntities(validIds, {
        witnessKeys: validWitnessKeys,
        ...(manifestUrl ? {manifestUrl} : {}),
      });
      setState({status: 'done', result});
    } catch (err) {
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
          Resolve canonical identity &amp; cross-system IDs
        </button>
      )}
      {state.status === 'loading' && <span>Resolving from published SpicyEntities pack…</span>}
      {state.status === 'error' && (
        <span>
          Lookup unavailable ({state.message}).{' '}
          <button type="button" className="archive-measure-pill" onClick={handleResolve}>
            Retry
          </button>
        </span>
      )}
      {state.status === 'done' && !state.result.resolved && (
        <span>No publishable match found in the current SpicyEntities release ({state.result.asOf ?? 'latest'}).</span>
      )}
      {state.status === 'done' && state.result.resolved && (
        <div className="archive-spicyentities-results">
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

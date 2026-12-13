// Page identities are shared by the publisher and the browser. Any extra
// filter must go to the query reader to preserve its full search semantics.
export const browseKinds = ['meetings','committees','witness_directory','organizations','members','subjects','bills','nominations'] as const;
export const guidedTopics = ['artificial intelligence','supply chain','water infrastructure','cybersecurity'];
export const churnKinds = ['all','removed','review','retired','recovered','identity_notes','multi_edition'] as const;
export const documentSorts = ['document_date','first_captured','filename'] as const;

export function browseKey(operation:string, args:Record<string,any> = {}):string | null {
  const values = Object.entries(args).filter(([,v])=>v!==undefined && v!=='' && !(Array.isArray(v)&&v.length===0));
  const only = (...names:string[]) => values.every(([k])=>names.includes(k));
  if(operation==='info' && args.view==='workspace' && only('view')) return 'info';
  const {offset=0, limit, kind, sort}=args;
  if(operation==='topOrganizations' && limit===20 && only('limit','topic','includeIdentifiers') && guidedTopics.includes(args.topic)) return 'topic/'+args.topic;
  if(limit!==30 || !Number.isSafeInteger(offset) || offset<0 || offset%30!==0) return null;
  if(operation==='entities' && args.view==='cards' && only('view','kind','limit','offset') && browseKinds.some(k=>k===kind)) return 'entities/'+kind+'/'+offset;
  if(operation==='accountability' && only('kind','limit','offset') && churnKinds.some(k=>k===kind)) return 'accountability/'+kind+'/'+offset;
  if(operation==='search' && only('sort','limit','offset') && documentSorts.some(k=>k===sort)) return 'search/'+sort+'/'+offset;
  return null;
}

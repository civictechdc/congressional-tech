import {formatRankedName,witnessLabel} from './witness-labels.ts';

// The publisher calls the same list operation in-process. This marker cannot arrive over postMessage.
export const publishAllDirectoryRows = Symbol('publish all directory rows');

export function directorySearchText(kind:string,item:any):string {
  return [
    item.title, item.short_title, item.description, item.name, item.display_name, formatRankedName(item.name, item.rank),
    item.rank, ...(Array.isArray(item.ranks) ? item.ranks : []), item.credentials, item.on_behalf_of,
    kind === 'witnesses' ? witnessLabel(item) : null, item.current_name, item.organization,
    ...(Array.isArray(item.name_variants) ? item.name_variants : []),
    ...(Array.isArray(item.organizations) ? item.organizations : []), item.position, ...(Array.isArray(item.positions) ? item.positions : []),
    item.subject_key, item.bill_id, item.public_law_number, item.nomination_id, item.citation, item.bioguide_id, item.matched_bioguide_id, item.person_key, item.org_id, item.kind, item.taxonomy_parent, item.taxonomy_category,
    ...(Array.isArray(item.bag_keys) ? item.bag_keys : []),
    ...(Array.isArray(item.string_keys) ? item.string_keys : []),
    ...(Array.isArray(item.organization_ids) ? item.organization_ids.map((id: any) => `${id?.scheme ?? ''} ${id?.value ?? ''}`) : []),
    item.committee_key, item.event_id,
    item.sponsor_name, item.policy_area, item.state, item.party,
  ].filter(Boolean).join(' ').toLowerCase();
}

import {witnessMember} from '../reader/witness-labels.ts';

export type IdentityProfileKind = 'person' | 'member' | 'witness' | 'organization';

export function identityInputs(kind: IdentityProfileKind, record: any) {
  if (kind === 'organization') {
    const ids = Array.isArray(record.organization_ids) ? record.organization_ids : [];
    return {
      entityKind: 'organization' as const,
      identifiers: ids.map((id: any) => ({
        scheme: String(id.scheme ?? id.id_scheme ?? '').trim(),
        value: String(id.value ?? id.id_value ?? '').trim(),
      })).filter((id: {scheme: string; value: string}) => id.scheme && id.value),
      witnessKeys: [] as string[],
    };
  }
  const bio = kind === 'witness' ? witnessMember(record)?.bioguide_id : record.bioguide_id;
  const appearances: any[] = Array.isArray(record.appearances) ? record.appearances : [];
  const keys = kind === 'member' ? [] : appearances
    .filter(row => kind !== 'person' || row?.witness_type !== 'member_statement')
    .map(row => String(row?.witness_key ?? '').trim()).filter(Boolean);
  if (kind === 'witness' && record.witness_key) keys.unshift(String(record.witness_key));
  return {
    entityKind: 'person' as const,
    identifiers: bio ? [{scheme: 'bioguide', value: String(bio)}] : [],
    witnessKeys: keys,
  };
}

export function isMemberCommitteeAssignment(kind: IdentityProfileKind, bioguideId: string, row: {
  direction: string; relationship_type: string; asserted_by: string | null;
  subject_system: string; subject_identifier: string;
}) {
  return kind === 'member' && row.direction === 'outgoing' && row.relationship_type === 'committee_member' &&
    row.asserted_by === 'congress:committee-assignments' && row.subject_system === 'bioguide' &&
    row.subject_identifier === bioguideId;
}

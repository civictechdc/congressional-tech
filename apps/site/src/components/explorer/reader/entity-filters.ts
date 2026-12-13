export const personFilterKeys = ['person_keys', 'person_key', 'person'];
export const memberFilterKeys = ['bioguide_ids', 'bioguide_id', 'member'];

export const toFilterList = (val: any): string[] =>
  val == null || val === '' ? [] : Array.isArray(val) ? val.flatMap(v => v != null && v !== '' ? [String(v)] : []) : [String(val)];

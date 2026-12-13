// Rows in a hearing's list that are not outside witnesses: they keep their place with this tag and stay out of the
// witness count. member_appearance is a sitting Member of Congress acting officially (ct-kw85).
const RECORD_ENTRY_LABELS = new Map([
  ['statement_for_record', 'Statement for the record'],
  ['written_statement', 'Written statement only'],
  ['member_statement', 'Member statement'],
  ['record_material', 'Record material'],
  ['member_appearance', 'Member'],
]);

export const witnessRecordEntryLabel = (kind: string) => RECORD_ENTRY_LABELS.get(kind);
// The Member a row links to: the archive's match when it has one (the publisher's ID when that names a known Member,
// else a name match, marked as such: a publisher typo such as KOOO395 stays published but is not linked), else the
// publisher's ID as published.
export const witnessMember = (w: any): { bioguide_id: string, name_matched: boolean } | null =>
  w?.matched_bioguide_id ? { bioguide_id: String(w.matched_bioguide_id), name_matched: w.match_basis !== 'publisher_id' }
    : w?.bioguide_id ? { bioguide_id: String(w.bioguide_id), name_matched: false } : null;
// An exact publisher match can support navigation even when registry claims are limited.
export const publisherMemberId = (w: any): string | null =>
  w?.match_basis === 'publisher_id' && w.bioguide_id && w.bioguide_id === w.matched_bioguide_id &&
    w.bioguide_id === w.person_key ? w.bioguide_id : null;

export const verifiedWitnessMember = (w: any) => {
  const identity = w?.preparedIdentity;
  if (identity?.attribution === 'verified') return witnessMember(w);
  if (identity?.attribution === 'partial' && identity.publisherMember &&
      identity.publisherMember === publisherMemberId(w)) return witnessMember(w);
  return null;
};
export const formatRankedName = (name: any, rank?: any): string => {
  const cleanName = String(name ?? '').trim();
  const cleanRank = String(rank ?? '').trim();
  if (!cleanName) return cleanRank;
  if (!cleanRank) return cleanName;
  const lowerName = cleanName.toLowerCase(), lowerRank = cleanRank.toLowerCase();
  if (lowerName === lowerRank || lowerName.startsWith(lowerRank + ' ') || lowerName.startsWith(lowerRank + '.')) {
    return cleanName;
  }
  return `${cleanRank} ${cleanName}`;
};

// A witness row's label: its name (with military rank before and credentials after when stated; ct-17op), else its
// record-entry kind, else the organization its line lists (a line that names only an organization keeps its row with
// no name, ct-rg34), and the key only when nothing else is stated.
export const witnessLabel = (w: any): string => {
  if (w?.name) {
    const base = formatRankedName(w.display_name || w.name, w.rank);
    if (!w.credentials) return base;
    const creds = String(w.credentials).trim();
    return creds ? (/^[(\[]/.test(creds) ? `${base} ${creds}` : `${base}, ${creds}`) : base;
  }
  return String(witnessRecordEntryLabel(w?.witness_type) || w?.organization || w?.witness_key || w?.name_key || '');
};

export const normalizePersonKey = (key: any): string => {
  const clean = String(key ?? '').trim();
  if (/^[a-z][0-9]{6}$/i.test(clean)) return clean.toUpperCase();
  if (/^[0-9a-f]{16}$/i.test(clean)) return clean.toLowerCase();
  return clean;
};

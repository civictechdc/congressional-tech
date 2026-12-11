const dateFormat = new Intl.DateTimeFormat('en-US', {
  month: 'long',
  day: 'numeric',
  year: 'numeric',
  timeZone: 'UTC',
});

export function hearingDateText(day: string) {
  const date = /^\d{4}-\d{2}-\d{2}$/.test(day) ? new Date(`${day}T00:00:00Z`) : null;
  return date && !Number.isNaN(date.getTime()) ? dateFormat.format(date) : day;
}

interface RosterPosition {
  panel_order?: number | null;
  display_order?: number | null;
}

export function orderHearingRoles<T extends {appearance: RosterPosition}>(roles: readonly T[]) {
  const order = (value: number | null | undefined) => value ?? Number.MAX_SAFE_INTEGER;
  return [...roles].sort((a, b) =>
    order(a.appearance.panel_order) - order(b.appearance.panel_order) ||
    order(a.appearance.display_order) - order(b.appearance.display_order));
}

const submissionActions = new Map([
  ['witness-statement', 'Read statement'],
  ['member-statement', 'Read member statement'],
  ['testimony', 'Read testimony'],
  ['witness-biography', 'Read biography'],
  ['testimony-disclosure', 'Read disclosure form'],
]);

const roleModifiers = new Set([
  'acting', 'assistant', 'associate', 'former', 'senior', 'states', 'united',
  'with',
]);

export function statementRoleQualifiers(positions: readonly (string | null | undefined)[]) {
  const words = positions.map(position => [...new Set(
    (position?.toLowerCase().match(/[\p{L}][\p{L}-]{3,}/gu) ?? [])
      .filter(word => !roleModifiers.has(word)),
  )]);
  const counts = new Map<string, number>();
  for (const roleWords of words) {
    for (const word of roleWords) counts.set(word, (counts.get(word) ?? 0) + 1);
  }
  return words.map(roleWords => roleWords.find(word => counts.get(word) === 1));
}

interface DocumentLabel {
  title: string;
  filename?: string | null;
  kinds?: readonly string[] | null;
}

export function hearingDocumentLabels(documents: readonly DocumentLabel[], statementRole?: string) {
  const candidates = documents.map(({title, filename, kinds}) =>
    title === filename?.trim() && kinds?.length === 1
      ? submissionActions.get(kinds[0]) ?? title
      : title);
  const counts = new Map<string, number>();
  for (const label of candidates) counts.set(label, (counts.get(label) ?? 0) + 1);
  return documents.map(({title}, index) => {
    const action = candidates[index];
    if (counts.get(action) !== 1) return title;
    return statementRole && action === 'Read statement' && action !== title
      ? `Read ${statementRole} statement`
      : action;
  });
}

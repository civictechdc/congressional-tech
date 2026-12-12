import {validUrl} from '../browse/provenance.ts';

export function committeePageLabel(url: unknown) {
  const slug = validUrl(url)?.pathname.match(/\/hearings?\/([a-z][a-z0-9-]*[a-z0-9])\/?$/i)?.[1];
  return slug?.replaceAll('-', ' ').replace(/^./, c => c.toUpperCase()) || 'Open committee hearing page';
}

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

interface HearingRole {
  position?: string | null;
  organization?: string | null;
  on_behalf_of?: string | null;
  panel?: string | number | null;
}

const roleField = (value?: string | null) =>
  String(value ?? '').normalize('NFKC').replace(/[‘’]/g, "'").trim().toLowerCase().replace(/\s+/g, ' ');

export function hearingRoleGroups(roles: readonly HearingRole[]) {
  const keys = roles.map(role => [role.position, role.organization, role.on_behalf_of].map(roleField));
  const identities = keys.map(parts => parts.some(Boolean) ? JSON.stringify(parts) : null);
  const counts = new Map<string, number>();
  for (const identity of identities) {
    if (identity) counts.set(identity, (counts.get(identity) ?? 0) + 1);
  }
  const distinct = [...counts.keys()];
  const colors = identities.map(identity => identity && counts.get(identity) === 1 && distinct.length > 1
    ? ['first', 'second'][distinct.indexOf(identity)]
    : undefined);
  return {identities, distinctCount: distinct.length, colors};
}

export function hearingStatementRoles(roles: readonly HearingRole[], identities: readonly (string | null)[], hasStatement: readonly boolean[]) {
  if (hasStatement.filter(Boolean).length < 2) return [];
  const qualifiers = statementRoleQualifiers(roles.map(role =>
    [role.position, role.on_behalf_of, role.organization].filter(Boolean).join(' ')));
  return roles.map((role, index) => {
    const matchingRoles = roles.filter((_, other) => hasStatement[other] && identities[other] === identities[index]);
    if (matchingRoles.length < 2) return {qualifier: qualifiers[index], preserveTitle: false};
    const panel = role.panel == null ? '' : String(role.panel).trim();
    const uniquePanel = panel && matchingRoles.filter(other => String(other.panel ?? '').trim() === panel).length === 1;
    return {qualifier: uniquePanel ? `Panel ${panel}` : undefined, preserveTitle: !uniquePanel};
  });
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
  kindLabel?: string;
  filename?: string | null;
  kinds?: readonly string[] | null;
}

export function hearingDocumentLabels(documents: readonly DocumentLabel[], statementRole?: string, preserveStatementTitle?: boolean) {
  const candidates = documents.map(({title, filename, kinds, kindLabel}) =>
    (title === filename?.trim() || title === kindLabel) && kinds?.length === 1
      ? submissionActions.get(kinds[0]) ?? title
      : title);
  const counts = new Map<string, number>();
  for (const label of candidates) counts.set(label, (counts.get(label) ?? 0) + 1);
  const labels = documents.map(({title}, index) => {
    const action = candidates[index];
    if (counts.get(action) !== 1) return title;
    if (preserveStatementTitle && action === 'Read statement') return title;
    return statementRole && action === 'Read statement' && action !== title
      ? `Read ${statementRole} statement`
      : action;
  });
  const repeated = new Map<string, number>();
  const seen = new Map<string, number>();
  for (const label of labels) repeated.set(label, (repeated.get(label) ?? 0) + 1);
  return labels.map(label => {
    const total = repeated.get(label) ?? 1;
    if (total === 1) return label;
    const ordinal = (seen.get(label) ?? 0) + 1;
    seen.set(label, ordinal);
    return `${label} · file ${ordinal} of ${total}`;
  });
}

import {normalizePersonKey, witnessLabel, witnessRecordEntryLabel} from './witness-labels.ts';

export const directoryColumns = {
  witnesses: [
    'witness_key',
    'name_key',
    'person_key',
    'superseded_by',
    'witness_type',
    'name',
    'display_name',
    'rank',
    'credentials',
    'organization',
    'organizations',
    'position',
    'positions',
    'on_behalf_of',
    'event_id',
    'occasion',
    'package_id',
    'appearances',
    'list_rows',
    'congress',
    'chamber',
    'committee_keys',
  ],
  people: ['person_key', 'name', 'display_name', 'rank', 'credentials', 'name_variants'],
  meetings: [
    'event_id',
    'meeting_key',
    'package_id',
    'transcripts',
    'congress',
    'chamber',
    'committee_keys',
    'committees',
  ],
};

export interface WitnessDirectoryRow {
  kind: 'person' | 'witness';
  key: string;
  label: string;
  organizations: string[];
  positions: string[];
  hearing_count: number;
  document_count: number;
}

interface Scope {
  congress?: number | null;
  chamber?: string | null;
  committee_keys?: string[];
}

interface Occurrence {
  scope: Scope;
  hearing: string | null;
  docs: number[];
  organizations: string[];
  positions: string[];
  search: string;
}

interface Group {
  kind: WitnessDirectoryRow['kind'];
  key: string;
  label: string;
  names: string;
  occurrences: Occurrence[];
  sharedDocuments?: {first: number; end: number; docs: number[]}[];
}

interface Filters {
  text: string;
  congress: number | null;
  chamber: string | null;
  committee: string | null;
}

function uniqueStrings(values: unknown[]): string[] {
  return [...new Set(values.filter((value): value is string => typeof value === 'string' && value.trim() !== ''))];
}

function searchText(values: unknown[]): string {
  return uniqueStrings(values).join('\n').toLowerCase();
}

function summarize(group: Group, filters: Filters): WitnessDirectoryRow | null {
  const hearings = new Set<string>(),
    docs = new Set<number>();
  const organizations = new Set<string>(),
    positions = new Set<string>();
  const nameMatches = !filters.text || group.names.includes(filters.text);
  let found = false;
  const matched = group.sharedDocuments ? new Set<number>() : null;
  for (let index = 0; index < group.occurrences.length; index++) {
    const item = group.occurrences[index];
    if (!nameMatches && !item.search.includes(filters.text)) continue;
    const {scope} = item;
    if (filters.congress !== null && scope.congress !== filters.congress) continue;
    if (filters.chamber && scope.chamber !== filters.chamber) continue;
    if (filters.committee && !scope.committee_keys?.includes(filters.committee)) continue;
    found = true;
    matched?.add(index);
    if (item.hearing) hearings.add(item.hearing);
    for (const doc of item.docs) docs.add(doc);
    for (const org of item.organizations) organizations.add(org);
    for (const role of item.positions) positions.add(role);
  }
  if (!found) return null;
  // Older records sometimes link documents to the whole record, without identifying an appearance.
  // Include them when every appearance of that record matched.
  for (const record of group.sharedDocuments ?? []) {
    let complete = true;
    for (let i = record.first; i < record.end; i++)
      if (!matched!.has(i)) {
        complete = false;
        break;
      }
    if (complete) for (const doc of record.docs) docs.add(doc);
  }
  return {
    kind: group.kind,
    key: group.key,
    label: group.label,
    hearing_count: hearings.size,
    document_count: docs.size,
    organizations: [...organizations],
    positions: [...positions],
  };
}

export function createWitnessDirectory(
  witnesses: any[],
  people: any[],
  meetings: any[],
  sources: {
    mode: 'people' | 'records';
    documentRows: (key: string) => number[];
    packageSummary: (id: string) => (Scope & {event_id: string | null}) | undefined;
  },
) {
  const peopleByKey = new Map(people.map((person) => [normalizePersonKey(person.person_key), person]));
  const eventScopes = new Map<string, Scope>(),
    packageEvents = new Map<string, string | null>();
  for (const meeting of meetings) {
    const event = String(meeting.event_id ?? meeting.meeting_key ?? '');
    if (!event) continue;
    const committees = meeting.committee_keys?.length
      ? meeting.committee_keys
      : (meeting.committees ?? []).map((item: any) =>
          typeof item === 'string' ? item : (item.committee_key ?? item.system_code),
        );
    eventScopes.set(event, {
      congress: meeting.congress == null ? null : Number(meeting.congress),
      chamber: meeting.chamber?.toLowerCase(),
      committee_keys: uniqueStrings(committees).map((key) => key.toLowerCase()),
    });
    for (const id of uniqueStrings([
      meeting.package_id,
      ...(meeting.transcripts ?? []).map((t: any) => t.package_id),
    ])) {
      const key = id.toLowerCase();
      // A shared print alone cannot select one of several meetings.
      if (!packageEvents.has(key)) packageEvents.set(key, event);
      else if (packageEvents.get(key) !== event) packageEvents.set(key, null);
    }
  }

  const groups = new Map<string, Group>();
  for (const witness of witnesses) {
    if (witness.superseded_by != null || witnessRecordEntryLabel(witness.witness_type)) continue;
    const rawKey = witness.witness_key ?? witness.name_key;
    const witnessKey =
      rawKey instanceof Uint8Array
        ? Array.from(rawKey, (byte) => byte.toString(16).padStart(2, '0')).join('')
        : String(rawKey ?? '');
    if (!witnessKey) throw new Error('Witness directory record has no witness key.');
    const personKey = normalizePersonKey(witness.person_key);
    const person = personKey ? peopleByKey.get(personKey) : undefined;
    const key = person ? personKey : witnessKey;
    const kind = person ? 'person' : 'witness';
    const groupKey = kind + '/' + key;
    let group = groups.get(groupKey);
    if (!group) {
      const label = witnessLabel(person ?? witness) || key;
      group = {
        key,
        kind,
        label,
        names: searchText([label, key, person?.name, ...(person?.name_variants ?? [])]),
        occurrences: [],
      };
      groups.set(groupKey, group);
    }

    for (const variant of uniqueStrings([witness.name, witness.display_name])) {
      const name = variant.toLowerCase();
      if (!group.names.includes(name)) group.names += '\n' + name;
    }
    const linkedDocs = sources.documentRows(witnessKey);
    const first = group.occurrences.length;
    const apps: any[] = witness.appearances?.length ? witness.appearances : [witness];
    for (const app of apps) {
      const occasion = app.occasion ?? witness.occasion;
      const pkgKey = String(app.package_id ?? witness.package_id ?? '').toLowerCase();
      const pkg = pkgKey ? sources.packageSummary(pkgKey) : undefined;
      const explicitEvent =
        app.event_id ??
        app.meeting_key ??
        witness.event_id ??
        (occasion?.startsWith('meeting:') ? occasion.slice(8) : null);
      const packageEvent = packageEvents.has(pkgKey) ? packageEvents.get(pkgKey) : pkg?.event_id;
      const event = explicitEvent == null ? packageEvent : String(explicitEvent);
      const meeting = event ? eventScopes.get(event) : undefined;
      const ambiguousPrint = packageEvents.has(pkgKey) && packageEvent === null;
      const otherEvent = explicitEvent != null && packageEvent != null && String(explicitEvent) !== packageEvent;
      const packageScope = !ambiguousPrint && !otherEvent ? pkg : undefined;
      const scopeCongress = app.congress ?? witness.congress ?? meeting?.congress ?? packageScope?.congress;
      const committees = app.committee_keys?.length
        ? app.committee_keys
        : witness.committee_keys?.length
          ? witness.committee_keys
          : (meeting?.committee_keys ?? packageScope?.committee_keys ?? []);
      const scope = {
        congress: scopeCongress == null ? null : Number(scopeCongress),
        chamber: (app.chamber ?? witness.chamber ?? meeting?.chamber ?? packageScope?.chamber)?.toLowerCase(),
        committee_keys: committees.map((code: string) => code.toLowerCase()),
      };
      const type = app.witness_type ?? witness.witness_type;
      // Match entity-people.sql: its public hearing_count counts distinct listed occasions.
      // Meeting/package joins supply filters; they cannot collapse two publisher occasions.
      const listedOccasion = occasion ?? (event ? 'meeting:' + event : pkgKey ? 'package:' + pkgKey : null);
      const hearing =
        type === 'directory_evidence' || type === 'postponed_listing' || witnessRecordEntryLabel(type)
          ? null
          : listedOccasion;
      const organizations = uniqueStrings([
        app.organization ?? witness.organization,
        ...(apps.length === 1 ? (witness.organizations ?? []) : []),
      ]);
      const positions = uniqueStrings([
        app.position ?? witness.position,
        ...(apps.length === 1 ? (witness.positions ?? []) : []),
      ]);
      const docs = [...(app.list_rows ?? [])];
      if (apps.length === 1) {
        if (app !== witness) docs.push(...(witness.list_rows ?? []));
        docs.push(...linkedDocs);
      }
      group.occurrences.push({
        scope,
        hearing,
        docs,
        organizations,
        positions,
        search: searchText([
          witnessKey,
          witness.name,
          witnessLabel(witness),
          app.rank,
          witness.rank,
          app.credentials,
          witness.credentials,
          app.on_behalf_of,
          witness.on_behalf_of,
          ...organizations,
          ...positions,
        ]),
      });
    }
    if (apps.length > 1 && (linkedDocs.length || witness.list_rows?.length)) {
      (group.sharedDocuments ??= []).push({
        first,
        end: group.occurrences.length,
        docs: [...linkedDocs, ...(witness.list_rows ?? [])],
      });
    }
  }
  // Keep the latest query so going to the next page only slices an already sorted directory.
  let previousFilters: string | undefined,
    rows: WitnessDirectoryRow[] = [];
  return {
    page(filters: Filters, offset: number, limit: number) {
      const filterKey = JSON.stringify(filters);
      if (filterKey !== previousFilters) {
        const matching: WitnessDirectoryRow[] = [];
        for (const group of groups.values()) {
          const row = summarize(group, filters);
          if (row) matching.push(row);
        }
        matching.sort(
          (a, b) =>
            b.hearing_count - a.hearing_count ||
            b.document_count - a.document_count ||
            a.label.localeCompare(b.label) ||
            a.kind.localeCompare(b.kind) ||
            a.key.localeCompare(b.key),
        );
        rows = matching;
        previousFilters = filterKey;
      }
      return {
        mode: sources.mode,
        total: rows.length,
        rows: rows.slice(offset, offset + limit),
        offset,
        next: offset + limit < rows.length ? offset + limit : null,
      };
    },
  };
}

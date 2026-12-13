import {jointHearings} from './joint-hearings.ts';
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
  people: ['person_key', 'name', 'display_name', 'rank', 'credentials', 'name_variants', 'hearing_count'],
  meetings: [
    'event_id',
    'meeting_key',
    'package_id',
    'transcripts',
    'meeting_date',
    'not_held',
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
  event: string | null;
  packageId: string;
  inferHearing: boolean;
  hearing: string | null;
  docs: number[];
  scopedDocs?: number[];
  organizations: string[];
  positions: string[];
  search: string;
}

interface Group {
  kind: WitnessDirectoryRow['kind'];
  key: string;
  label: string;
  names: string;
  foldedNames?: string;
  shortNames?: string[];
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
  return [
    ...new Set(values.filter((value): value is string => typeof value === 'string' && value.trim() !== '')),
  ];
}

function searchText(values: unknown[]): string {
  return uniqueStrings(values).join('\n').toLowerCase();
}

// Keep the published spelling for display. Normalize only personal names, never keys or affiliations.
export function foldName(lowerName: string): string {
  return lowerName
    .normalize('NFD')
    .replace(/(\p{Script=Latin})\p{M}+/gu, '$1')
    .replace(/(^|\s)(\p{L})\.(?=\s|$)/gu, '$1$2')
    .trim()
    .replace(/\s+/gu, ' ');
}

function indexName(group: Group, name: string) {
  const literal = name.toLowerCase();
  const line = ' ' + literal + ' \n';
  if (group.names.includes('\n' + line)) return;
  group.names += line;
  // Store the original substring index once. Only changed spellings need additional word-bounded entries.
  const full = foldName(literal);
  if (full !== literal && full) {
    const foldedLine = ' ' + full + ' \n';
    if (!group.foldedNames?.includes('\n' + foldedLine)) {
      group.foldedNames = (group.foldedNames ?? '\n') + foldedLine;
    }
  }
  // A bare single-character component represents an optional initial only for Latin spellings.
  const initials = /^([\p{L}'’-]+) \p{Script=Latin} ([\p{L}'’-]+)$/u.exec(full);
  if (initials) {
    const short = initials[1] + ' ' + initials[2];
    const shortNames = (group.shortNames ??= []);
    if (!shortNames.includes(short)) shortNames.push(short);
  }
}

export type SearchGroup = Pick<Group,'kind'|'key'|'label'|'names'|'foldedNames'|'shortNames'|'sharedDocuments'> & {
  occurrences: (Pick<Occurrence,'hearing'|'docs'|'organizations'|'positions'|'search'> & {scope?:Scope;scopedDocs?:number[]})[];
};

export function summarize(
  group: SearchGroup,
  filters: Filters,
  nameQuery: {folded: string; bounded: string},
): WitnessDirectoryRow | null {
  const hearings = new Set<string>(),
    docs = new Set<number>();
  const organizations = new Set<string>(),
    positions = new Set<string>();
  const nameMatches =
    group.names.includes(filters.text) ||
    (nameQuery.folded.length > 0 &&
      ((filters.text !== nameQuery.folded && group.names.includes(nameQuery.bounded)) ||
        group.foldedNames?.includes(nameQuery.bounded) ||
        group.shortNames?.includes(nameQuery.folded)));
  const scoped = filters.congress !== null || !!filters.chamber || !!filters.committee;
  let found = false;
  const matched = group.sharedDocuments ? new Set<number>() : null;
  for (let index = 0; index < group.occurrences.length; index++) {
    const item = group.occurrences[index];
    if (!nameMatches && !item.search.includes(filters.text)) continue;
    const scope = item.scope;
    if (filters.congress !== null && scope?.congress !== filters.congress) continue;
    if (filters.chamber && scope?.chamber !== filters.chamber) continue;
    if (filters.committee && !scope?.committee_keys?.includes(filters.committee)) continue;
    found = true;
    matched?.add(index);
    if (item.hearing) hearings.add(item.hearing);
    for (const doc of scoped ? (item.scopedDocs ?? item.docs) : item.docs) docs.add(doc);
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

function commonScope(scopes: Scope[]): Scope {
  const first = scopes[0];
  if (!first) return {};
  if (scopes.length === 1) return first;
  return {
    congress: scopes.every((s) => s.congress === first.congress) ? first.congress : null,
    chamber: scopes.every((s) => s.chamber === first.chamber) ? first.chamber : null,
    committee_keys: first.committee_keys?.filter((k) => scopes.every((s) => s.committee_keys?.includes(k))),
  };
}

export function createWitnessDirectory(
  witnesses: any[],
  people: any[],
  initialMeetings: any[] | undefined,
  sources: {
    mode: 'people' | 'records';
    documentRows: (key: string) => number[];
    documentScope?: (row: number) => Scope & {events: string[]};
    packageSummary: (id: string) => (Scope & {event_id: string | null}) | undefined;
  },
) {
  const peopleByKey = new Map(people.map((person) => [normalizePersonKey(person.person_key), person]));
  let requiresMeetingForCount = false;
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
        names: '\n',
        occurrences: [],
      };
      for (const variant of uniqueStrings([
        person?.name,
        person?.display_name,
        ...(person?.name_variants ?? []),
      ]))
        indexName(group, variant);
      groups.set(groupKey, group);
    }

    // A legacy row may carry just its display name, or repeat the organization's name there.
    const namedWitness =
      witness.name ||
      (witness.display_name &&
        !uniqueStrings([witness.organization, ...(witness.organizations ?? [])]).some(
          (org) =>
            org.trim().normalize('NFC').toLowerCase() ===
            witness.display_name.trim().normalize('NFC').toLowerCase(),
        ));
    if (namedWitness) {
      for (const variant of uniqueStrings([witness.name, witness.display_name])) indexName(group, variant);
    }
    const linkedDocs = sources.documentRows(witnessKey);
    const first = group.occurrences.length;
    const apps: any[] = witness.appearances?.length ? witness.appearances : [witness];
    for (const app of apps) {
      // Only a record describing one appearance can supply defaults for that appearance.
      const record = apps.length === 1 ? witness : undefined;
      const occasion = app.occasion ?? record?.occasion;
      const pkgKey = String(app.package_id ?? record?.package_id ?? '').toLowerCase();
      const explicitEvent =
        app.event_id ??
        app.meeting_key ??
        (occasion?.startsWith('meeting:') ? occasion.slice(8) : record?.event_id);
      const event = explicitEvent == null ? null : String(explicitEvent);
      const rawCongress = app.congress ?? record?.congress;
      const scope = {
        congress: rawCongress == null ? null : Number(rawCongress),
        chamber: (app.chamber ?? record?.chamber)?.toLowerCase(),
        committee_keys: (app.committee_keys ?? record?.committee_keys ?? []).map((k: string) =>
          k.toLowerCase(),
        ),
      };
      const type = app.witness_type ?? witness.witness_type;
      // Match entity-people.sql: its public hearing_count counts distinct listed occasions.
      // Confirmed cohosts of a joint session share one counting key below.
      const listedOccasion = occasion ?? (event ? 'meeting:' + event : pkgKey ? 'package:' + pkgKey : null);
      const hearing =
        type === 'directory_evidence' || type === 'postponed_listing' || witnessRecordEntryLabel(type)
          ? null
          : listedOccasion;
      const organizations = uniqueStrings([
        app.organization ?? record?.organization,
        ...(apps.length === 1 ? (witness.organizations ?? []) : []),
      ]);
      const positions = uniqueStrings([
        app.position ?? record?.position,
        ...(apps.length === 1 ? (witness.positions ?? []) : []),
      ]);
      const docs = [...(app.list_rows ?? [])];
      if (apps.length === 1) {
        if (app !== witness) docs.push(...(witness.list_rows ?? []));
        docs.push(...linkedDocs);
      }
      const inferHearing = !!hearing && !occasion && !event && !!pkgKey;
      requiresMeetingForCount ||= inferHearing;
      group.occurrences.push({
        scope,
        event,
        packageId: pkgKey,
        inferHearing,
        hearing,
        docs,
        organizations,
        positions,
        search: searchText([
          key,
          witnessKey,
          witness.name,
          witness.display_name,
          record ? witnessLabel(witness) : witness.name,
          app.rank,
          record?.rank,
          app.credentials,
          record?.credentials,
          app.on_behalf_of,
          record?.on_behalf_of,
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
  let scopesReady = false;
  // The people table already records how many sessions a person attended.
  // Only join event metadata for a count when that number could indicate
  // cohosts. Keep the witness occurrences for scoped searches and documents.
  for (const group of groups.values()) {
    if (requiresMeetingForCount) break;
    const count=group.kind==='person' ? peopleByKey.get(group.key)?.hearing_count : null;
    if (count!=null && count<group.occurrences.length &&
        new Set(group.occurrences.filter(row=>row.event && row.hearing).map(row=>row.event)).size>count)
      requiresMeetingForCount=true;
  }
  function applyMeetingScopes(meetings: any[]) {
    const joint=jointHearings();
    const eventScopes = new Map<string, Scope>(),
      packageEvents = new Map<string, Set<string>>();
    for (const meeting of meetings) {
      joint.index(meeting);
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
        const events = packageEvents.get(key) ?? new Set<string>();
        events.add(event);
        packageEvents.set(key, events);
      }
    }

    const sessions=new Map(joint.pairs().map(([a,b])=>[b,a]));
    for (const group of groups.values())
      for (const item of group.occurrences) {
        const docScopes = sources.documentScope ? item.docs.map(sources.documentScope) : [];
        const docEvents = uniqueStrings(docScopes.flatMap((scope) => scope.events));
        const pkg = item.packageId ? sources.packageSummary(item.packageId) : undefined;
        const printEvents = [...(packageEvents.get(item.packageId) ?? [])];
        if (!printEvents.length && pkg?.event_id) printEvents.push(pkg.event_id);
        // With no explicit event, require independently supplied print and document links to agree.
        // A disjoint set cannot identify which meeting this witness was listed for.
        const hasBoth = printEvents.length > 0 && docEvents.length > 0;
        const events = item.event
          ? [item.event]
          : hasBoth
            ? printEvents.filter((key) => docEvents.includes(key))
            : printEvents.length
              ? printEvents
              : docEvents;
        const conflict = hasBoth && !events.length;
        const event = events.length === 1 ? events[0] : undefined;
        const meeting = commonScope(events.map((key) => eventScopes.get(key) ?? {}));
        const congress = item.scope.congress ?? meeting.congress;
        const chamber = item.scope.chamber ?? meeting.chamber;
        const compatiblePrint = !item.event || !printEvents.length || printEvents.includes(item.event);
        const packageScope = !conflict && compatiblePrint && printEvents.length <= 1 ? pkg : undefined;
        // Preserve every original document in the unfiltered count. Scope a document to a listed
        // appearance only when its known event, congress and chamber agree with the appearance.
        const matchingDocs = docScopes.filter(
          (doc) =>
            !conflict &&
            (!events.length || !doc.events.length || doc.events.some((key) => events.includes(key))) &&
            (!congress || !doc.congress || congress === doc.congress) &&
            (!chamber || !doc.chamber || chamber === doc.chamber),
        );
        if (matchingDocs.length !== docScopes.length) {
          const accepted = new Set(matchingDocs);
          item.scopedDocs = item.docs.filter((_, index) => accepted.has(docScopes[index]));
        }
        const documentScope = events.length <= 1 ? commonScope(matchingDocs) : undefined;
        // A directly linked testimony file may identify both a subcommittee and its parent.
        const sameEventCommittees = event
          ? matchingDocs
              .filter((doc) => doc.events.length === 1 && doc.events[0] === event)
              .flatMap((doc) => doc.committee_keys ?? [])
          : [];
        const fallbackCommittees = meeting.committee_keys?.length
          ? meeting.committee_keys
          : documentScope?.committee_keys?.length
            ? documentScope.committee_keys
            : (packageScope?.committee_keys ?? []);
        item.scope = {
          congress: congress ?? documentScope?.congress ?? packageScope?.congress,
          chamber: chamber ?? documentScope?.chamber ?? packageScope?.chamber,
          committee_keys: uniqueStrings([
            ...(item.scope.committee_keys ?? []),
            ...fallbackCommittees,
            ...sameEventCommittees,
          ]),
        };
        if (event && (item.inferHearing || item.hearing==='meeting:'+event))
          item.hearing = 'meeting:' + (sessions.get(event)??event);
      }
    scopesReady = true;
  }
  if (initialMeetings) applyMeetingScopes(initialMeetings);
  // Keep the latest query so going to the next page only slices an already sorted directory.
  let previousFilters: string | undefined,
    rows: WitnessDirectoryRow[] = [];
  return {
    applyMeetingScopes,
    publicationGroups:()=>groups.values(),
    needsMeetings: (filters: Filters) =>
      !scopesReady &&
      (requiresMeetingForCount || filters.congress !== null || !!filters.chamber || !!filters.committee),
    page(filters: Filters, offset: number, limit: number) {
      const filterKey = JSON.stringify(filters);
      if (filterKey !== previousFilters) {
        const matching: WitnessDirectoryRow[] = [];
        const folded = foldName(filters.text.toLowerCase());
        const nameQuery = {folded, bounded: ' ' + folded + ' '};
        for (const group of groups.values()) {
          const row = summarize(group, filters, nameQuery);
          if (row) matching.push(row);
        }
        matching.sort(compareDirectoryRows);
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

export function compareDirectoryRows(a:WitnessDirectoryRow,b:WitnessDirectoryRow){
  return b.hearing_count-a.hearing_count || b.document_count-a.document_count || a.label.localeCompare(b.label) || a.kind.localeCompare(b.kind) || a.key.localeCompare(b.key);
}

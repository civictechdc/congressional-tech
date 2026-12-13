import {eventId,hearingSessions,publicationEvents,publicationId} from './hearing-timeline.ts';
import {publishedHearingPackageId} from '../reader/archive-entities.ts';

type ArchiveKey = string | number | null | undefined;

interface WitnessAppearance {
  event_id?: ArchiveKey;
  meeting_key?: ArchiveKey;
  occasion?: ArchiveKey;
  package_id?: ArchiveKey;
  page_url?: string | null;
  witness_key?: ArchiveKey;
  name?: string;
}

interface ArchiveDocument {
  list_row: number;
  meeting_keys?: readonly ArchiveKey[];
  witness_keys?: readonly ArchiveKey[];
  document_kind?: readonly string[];
  filename?: string;
  recorded_biography_name?: string;
}

const key = (value: ArchiveKey) => String(value ?? '').trim().toLowerCase();

function hearingKeys(appearance: WitnessAppearance) {
  const event = key(appearance.event_id ?? appearance.meeting_key);
  const packageId = key(appearance.package_id);
  return [
    event, event ? `meeting:${event}` : '',
    packageId, packageId ? `package:${packageId}` : '',
    key(appearance.occasion), key(appearance.page_url),
  ].filter(Boolean);
}

export function groupWitnessHearingDocuments<A extends WitnessAppearance, D extends ArchiveDocument>(
  appearances: readonly A[],
  documents: readonly D[],
  witnessKey?: string,
) {
  type Role = {appearance: A; witnessKey: string; documents: D[]};
  type Hearing = {
    key: string;
    keys: Set<string>;
    indexedEvent: boolean;
    roles: Role[];
    sharedDocuments: D[];
    hearingDocuments: D[];
  };

  const hearings = new Map<string, Hearing>();
  const byWitness = new Map<string, Set<Hearing>>();
  const byHearingKey = new Map<string, Set<Hearing>>();
  const session=hearingSessions(appearances);
  const eventFor=publicationEvents(appearances,documents,session);
  const indexed=new Set(appearances.map(eventId));
  for (const appearance of appearances) {
    const keys = hearingKeys(appearance);
    if (eventId(appearance)) keys.unshift(session(eventId(appearance)));
    const event=eventFor(publicationId(appearance));
    if (event && indexed.has(event) && !eventId(appearance) && !key(appearance.occasion).startsWith('package:')) keys.unshift(key(event));
    const hearingKey = keys[0] ?? `appearance:${hearings.size}`;
    const hearing = hearings.get(hearingKey) ?? {
      key: hearingKey, keys: new Set(), indexedEvent: false, roles: [], sharedDocuments: [], hearingDocuments: [],
    };
    hearings.set(hearingKey, hearing);
    const source = key(appearance.witness_key ?? witnessKey);
    hearing.roles.push({appearance, witnessKey: source, documents: []});
    hearing.indexedEvent ||= Boolean(key(appearance.event_id ?? appearance.meeting_key) || key(appearance.occasion).startsWith('meeting:'));
    for (const id of keys) {
      hearing.keys.add(id);
      if (!byHearingKey.has(id)) byHearingKey.set(id, new Set());
      byHearingKey.get(id)!.add(hearing);
    }
    if (source && keys.length) {
      if (!byWitness.has(source)) byWitness.set(source, new Set());
      byWitness.get(source)!.add(hearing);
    }
  }

  const otherDocuments: D[] = [];
  const seen = new Set<number>();
  for (const document of documents) {
    if (seen.has(document.list_row)) continue;
    seen.add(document.list_row);
    const sources = new Set((document.witness_keys ?? []).map(key).filter(Boolean));
    const meetingKeys = (document.meeting_keys ?? []).map(key).filter(Boolean).map(session);
    const hearingPrint = document.document_kind?.includes('published-hearing');
    const meetingMatches = new Set(meetingKeys.flatMap(id => [...(byHearingKey.get(id) ?? [])]));
    if (hearingPrint) {
      // Printed hearings cite the committee's proceedings. Participant keys do
      // not make the whole printed hearing an individual witness submission.
      const packageMatches = byHearingKey.get(key(publishedHearingPackageId(document.filename)));
      for (const hearing of packageMatches ?? []) {
        const volume = !hearing.indexedEvent && hearing.roles.some(
          role => key(role.appearance.occasion).startsWith('package:'),
        );
        if (volume || (!meetingKeys.length && packageMatches?.size === 1)) meetingMatches.add(hearing);
      }
      if (meetingMatches.size) {
        for (const hearing of meetingMatches) hearing.hearingDocuments.push(document);
      } else {
        otherDocuments.push(document);
      }
      continue;
    }

    const matching = new Map<Hearing, Set<string>>();
    for (const source of sources) {
      const candidates = byWitness.get(source);
      if (!candidates) continue;
      for (const hearing of candidates) {
        // Keep an exact, unique link to a committee-page appearance even
        // when the document describes that hearing by its indexed event ID.
        const explicit = meetingKeys.some(id => hearing.keys.has(id));
        const unique = candidates.size === 1 && (!meetingKeys.length || !hearing.indexedEvent);
        if (!explicit && !unique) continue;
        if (!matching.has(hearing)) matching.set(hearing, new Set());
        matching.get(hearing)!.add(source);
      }
    }
    for (const [hearing, sourceKeys] of matching) {
      const roles = hearing.roles.filter(role => sourceKeys.has(role.witnessKey));
      if (roles.length === 1) roles[0].documents.push(document);
      else hearing.sharedDocuments.push(document);
    }
    let attributed = matching.size > 0;
    for (const hearing of meetingMatches) {
      if (matching.has(hearing)) continue;
      const reusedBiography = document.recorded_biography_name &&
        hearing.roles.some(role => key(role.appearance.name) === document.recorded_biography_name);
      if (sources.size && !reusedBiography) continue;
      hearing.hearingDocuments.push(document);
      attributed = true;
    }
    if (!attributed) otherDocuments.push(document);
  }

  return {hearings: [...hearings.values()], otherDocuments};
}

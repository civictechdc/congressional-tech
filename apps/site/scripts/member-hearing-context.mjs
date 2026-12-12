import assert from 'node:assert/strict';
import {join} from 'node:path';
import {verifiedWitnessMember,witnessMember} from '../src/components/explorer/reader/witness-labels.ts';
import {memberDocumentHearings, memberHearingContext} from '../src/components/explorer/reader/member-hearing.ts';
import {verifiedArchiveManifest,verifiedRows} from './explorer-archive-inputs.mjs';

// The compact member page drops witness keys and combines duplicate events.
// Recover both directions from the same reviewed listings as the witness card.
export function memberLinks(witnesses, attribution) {
  const byMember = new Map();
  for (const row of witnesses.values()) {
    const member = witnessMember(row);
    if (!member || row.superseded_by || row.person_key !== member.bioguide_id) continue;
    const scope = attribution.scope('witness',row);
    if ((!scope.publisherMember && scope.status !== 'verified') || !scope.allowed.has(row.witness_key)) continue;
    const links = byMember.get(row.person_key) ?? {keys:new Map(),events:new Map()};
    byMember.set(row.person_key,links);
    const event = String(row.event_id ?? (row.occasion?.startsWith('meeting:') ? row.occasion.slice(8) : ''));
    links.keys.set(row.witness_key,{event,publisherMember:scope.publisherMember});
    // A publisher ID takes precedence over a possible match at the same event.
    if (event && (!links.events.has(event) || !member.name_matched)) links.events.set(event,member.name_matched);
  }
  function qualifyRoster(meeting) {
    for (const row of meeting.witnesses ?? []) {
      const link = byMember.get(row.person_key)?.keys.get(row.witness_key);
      delete row.preparedIdentity;
      if (link?.event !== String(meeting.event_id)) continue;
      const preparedIdentity = link.publisherMember
        ? {attribution:'partial',publisherMember:link.publisherMember} : {attribution:'verified'};
      if (verifiedWitnessMember({...row,preparedIdentity})?.bioguide_id === row.person_key)
        row.preparedIdentity = preparedIdentity;
    }
  }
  function qualifyMember(member) {
    const bio = member.bioguide_id;
    const links = byMember.get(bio);
    const hearings = member.hearings ?? [];
    member.hearings = hearings.filter(hearing=>{
      const event = String(hearing.event_id ?? hearing.meeting_key ?? '');
      if (!links?.events.has(event)) return false;
      hearing.name_matched = links.events.get(event);
      return true;
    });
    const documents = member.documents ?? [];
    member.documents = documents.filter(doc=>!doc.witness_keys?.length || doc.bioguide_ids?.includes(bio) ||
      doc.witness_keys.some(key=>links?.keys.has(attribution.current(key))));
    member.list_rows = member.documents.map(doc=>doc.list_row);
    member.preparedHearings = member.hearings.length < hearings.length || member.documents.length < documents.length
      ? 'partial' : 'verified';
    delete member.document_hearings;
  }
  // A member-only document can join a witness card and its search results
  // only if the roster supports that same member link in the other direction.
  return {qualifyRoster,qualifyMember,memberDocumentsAllowed:key=>byMember.has(key)};
}

// Rejoin compact member records to their own archive release, without fetching a meeting per card.
export async function prepareMemberHearings(root,dir) {
  assert(root.release_id, 'Missing archive release');
  const manifest = await verifiedArchiveManifest(dir,root.release_id);
  const part = manifest.files.find(f => f.name === 'meetings.parquet');
  assert(part, 'Missing meetings table');
  const rows = await verifiedRows(join(dir,part.name),{...part,bytes:part.size},
    ['event_id','meeting_date','title','committees','videos']);
  const meetings = new Map();
  for (const meeting of rows) {
    const event = String(meeting.event_id ?? '').toLowerCase();
    assert(event && !meetings.has(event), 'Expected one meeting per event ID');
    meetings.set(event,meeting);
  }
  function decorateMember(member) {
    for (const hearing of member.hearings ?? []) {
      const meeting = meetings.get(String(hearing.event_id ?? hearing.meeting_key ?? '').toLowerCase());
      if (meeting) Object.assign(hearing,memberHearingContext(hearing,meeting));
    }
    const linked = memberDocumentHearings(member, key => meetings.get(key));
    if (linked.length) member.document_hearings = linked;
    return member;
  }
  return {decorateMember,meetingFor:id=>meetings.get(String(id))};
}

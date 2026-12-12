import assert from 'node:assert/strict';
import {join} from 'node:path';
import {memberDocumentHearings, memberHearingContext} from '../src/components/explorer/reader/member-hearing.ts';
import {verifiedArchiveManifest,verifiedRows} from './explorer-archive-inputs.mjs';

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

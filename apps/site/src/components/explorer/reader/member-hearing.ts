import {archiveDay} from './archive-display.ts';

// An appearance can omit details carried by the meeting with this exact event ID.
export function memberHearingContext(appearance:any, meeting:any) {
  const committees = appearance.committee_keys?.length ? appearance.committee_keys :
    meeting?.committee_keys?.length ? meeting.committee_keys :
      (meeting?.committees ?? []).map((c:any) => typeof c === 'string' ? c : c.committee_key ?? c.system_code);
  return {
    title: appearance.title ?? meeting?.title ?? null,
    meeting_date: archiveDay(appearance.meeting_date ?? meeting?.meeting_date),
    committee_keys: [...new Set(committees.filter(Boolean).map((key:string) => key.toLowerCase()))],
  };
}

// A bill or amendment can link to a hearing where the member never testified.
// Keep those links separate from personal appearances.
export function memberDocumentHearings(member:any, findMeeting:(key:string)=>any) {
  const seen = new Set((member.hearings ?? []).map((h:any) => String(h.event_id ?? h.meeting_key)));
  const links: {event_id:string; title:string|null; meeting_date:string|null}[] = [];
  for (const doc of member.documents ?? []) {
    if (doc.meeting_keys?.length !== 1) continue;
    const event = String(doc.meeting_keys[0]).toLowerCase();
    if (seen.has(event)) continue;
    seen.add(event);
    const meeting = findMeeting(event);
    if (meeting) links.push({event_id:event,title:meeting.title ?? null,meeting_date:archiveDay(meeting.meeting_date)});
  }
  return links;
}

// A joint print may cover several sittings. Only a pair of non-conflicting
// transcript links on the same day establishes cohosts. Identical titles,
// shared documents, dates or participant names alone do not.
export function jointHearings() {
  const days=new Map<string,Set<string>>();
  function index(meeting:any) {
    const event=String(meeting.event_id??meeting.meeting_key??'');
    if (!event || meeting.meeting_date==null || meeting.not_held) return false;
    let found=false;
    for (const print of meeting.transcripts??[]) {
      const id=String(print.package_id??'');
      if (print.source!=='printed_hearing' || !/^CHRG-[0-9]+jhrg[0-9]+$/.test(id)) continue;
      const key=id+':'+meeting.meeting_date;
      const events=days.get(key)??new Set<string>();
      events.add(event);
      days.set(key,events);
      found=true;
    }
    return found;
  }
  function pairs() {
    const candidates=[...days.values()].filter(events=>events.size===2);
    const counts=new Map<string,number>();
    for (const events of candidates) for (const event of events) counts.set(event,(counts.get(event)??0)+1);
    return candidates.map(events=>[...events].sort()).filter(pair=>pair.every(event=>counts.get(event)===1));
  }
  return {index,pairs};
}

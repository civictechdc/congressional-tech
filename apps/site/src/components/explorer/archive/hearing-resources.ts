import {validUrl} from '../browse/provenance.ts';
import {govInfoBillFile} from './govinfo-bill-file.ts';

export function meetingStatusLabel(meeting:any):string {
  const status = meeting.publisher_status || meeting.status;
  if (meeting.outcome === 'held') return /^(canceled|postponed)$/i.test(status)
    ? 'Held despite a conflicting notice' : 'Held';
  if (meeting.outcome === 'canceled') return 'Canceled';
  return status ? 'Publisher notice · '+status : '';
}

// The recordings relation may supply only a platform ID. A YouTube ID
// defines a URL, unlike a Senate filename which also needs a committee.
export function recordingUrl(entry:any) {
  const id = /^youtube:([A-Za-z0-9_-]{11})$/.exec(entry.video_key ?? '')?.[1];
  return validUrl(entry.url)?.href ?? (id ? 'https://www.youtube.com/watch?v='+id : undefined);
}

// Compare player identities, retaining the original working URL for navigation.
// A publisher page without a player is not a recording.
function playerKey(location:URL | null | undefined) {
  if (!location) return;
  const host=location.hostname.replace(/^(?:www|m)\./,'');
  const id=host==='youtu.be' ? location.pathname.split('/')[1] :
    ['youtube.com','youtube-nocookie.com'].includes(host)
      ? location.searchParams.get('v') || /^\/(?:embed|live|shorts)\/([^/]+)/.exec(location.pathname)?.[1] : null;
  if (id && /^[\w-]{11}$/.test(id)) return 'youtube:'+id;
  if (host==='senate.gov' && /^\/isvp\/?$/.test(location.pathname)) {
    const file=location.searchParams.get('filename');
    const committee=location.searchParams.get('comm');
    if (file && committee) return 'senate-player:'+committee+':'+file;
  }
  return location.href;
}

// A meeting's publisher video list can include a landing page alongside a
// player. The same player can also supply archived captions in recordings.
export function hearingMedia(meeting:any) {
  const pages = new Map<string,any>();
  const players = new Map<string,any>();
  const aliases = new Map<string,string>();
  for (const entry of [...(meeting.videos ?? []), ...(meeting.recordings ?? [])]) {
    const location = validUrl(recordingUrl(entry));
    const url = location?.href;
    const host = location?.hostname.replace(/^www\./,'');
    if (host === 'congress.gov' && location?.pathname.startsWith('/event/')) {
      pages.set(location.pathname.toLowerCase(),{...entry,url,label:'Official meeting page'});
      continue;
    }
    const ids=[playerKey(location),entry.video_key].filter(Boolean) as string[];
    const key=ids.map(id=>aliases.get(id)).find(Boolean) ?? ids[0] ?? entry.video_id ?? 'unlinked-'+players.size;
    for (const id of ids) aliases.set(id,key);
    const prior = players.get(key);
    const tracks = entry.tracks ?? entry.transcripts ?? [];
    if (prior) {
      prior.tracks.push(...tracks);
      prior.url ||= url;
      prior.duration_seconds ??= entry.duration_seconds;
      prior.recording_scope ??= entry.recording_scope;
      continue;
    }
    players.set(key,{...entry,url,tracks:[...tracks]});
  }
  const rows:any[]=[], unavailable:any[]=[];
  for (const row of players.values()) (row.url || row.tracks.length ? rows : unavailable).push(row);
  const labels = new Map<string,number>();
  for (const rec of rows) {
    const location = validUrl(rec.url);
    const host = location?.hostname.replace(/^www\./,'');
    const label = host === 'senate.gov' && /^\/isvp\/?$/.test(location?.pathname??'') ? 'Open Senate video player'
      : host === 'youtube.com' || host === 'youtu.be' ? 'Open on YouTube'
      : !rec.url && rec.tracks.length ? 'Archived captions'
      : rec.title && rec.title !== meeting.title ? rec.title : (host ? 'Open on '+host : 'Recording');
    rec.label = label;
    labels.set(label,(labels.get(label) ?? 0)+1);
  }
  const numbers = new Map<string,number>();
  for (const rec of rows) if (labels.get(rec.label)!>1) {
    const index = (numbers.get(rec.label)??0)+1;
    numbers.set(rec.label,index);
    rec.label += ' · '+index+' of '+labels.get(rec.label);
  }
  return {players:rows,eventPages:[...pages.values()],unavailable};
}

export const subjectKey = (s:any) => String(s.subject_key || s.bill_id || s.nomination_id || '').toLowerCase();
export const isNomination = (s:any) => s.kind==='nomination' || Boolean(s.nomination_id) || /^(?:\d+-)?pn-/.test(subjectKey(s));

export function subjectHeadline(subject:any):string {
  const text = String(subject.short_title || subject.title || subject.description || '').trim();
  if (!isNomination(subject)) return text;
  // Only abbreviate the standard single-person nomination form. Groups and
  // other descriptions retain the official wording. Never derive IDs from names.
  const single = /^([^,]+(?:, (?:Jr\.|Sr\.|II|III|IV))?), of [^,]+, to be (.+)$/i.exec(text);
  if (!single) return text;
  const role = single[2].split(/, vice | for (?:a |the )?term | for the remainder of /i)[0].replace(/\.$/,'');
  return single[1]+' · '+role;
}

function documentName(url:unknown) {
  const path = validUrl(url)?.pathname;
  if (!path) return '';
  try { return decodeURIComponent(path.split('/').at(-1) ?? ''); } catch { return ''; }
}

// Resolve only against the subjects already linked to this event. A description
// shared by multiple nominations is not sufficient evidence to select one.
export function hearingDocuments(references:any[], subjects:any[], documents:any[]) {
  const titles = new Map<string,Set<string>>();
  const clean = (text:unknown) => String(text??'').replace(/\s+/g,' ').trim().toLowerCase();
  for (const s of subjects) {
    const key = subjectKey(s);
    if (!key || s.listing_status==='no_longer_listed') continue;
    for (const title of [s.description,s.short_title,s.title]) if (clean(title)) {
      const ids = titles.get(clean(title)) ?? new Set<string>();
      ids.add(key);
      titles.set(clean(title),ids);
    }
  }
  const archiveNames = new Set(documents.map(doc=>doc.filename).filter(Boolean));
  const citations = new Map<string,any[]>();
  const originals:any[] = [], remaining:any[] = [], unmatchedNominations:any[] = [];
  for (const ref of references) {
    const file = documentName(ref.url);
    const text = clean(ref.description || ref.name);
    const byTitle = titles.get(text);
    const bill = govInfoBillFile(file)?.billKey;
    const exact = bill && subjects.some(s=>subjectKey(s)===bill) ? bill
      : !ref.url && byTitle?.size===1 && (!ref.name || !ref.description || clean(ref.name)===text)
        ? [...byTitle][0] : null;
    if (ref.listing_status==='no_longer_listed') remaining.push(ref);
    else if (exact) {
      const group = citations.get(exact) ?? [];
      group.push(ref);
      citations.set(exact,group);
    } else if (!ref.url && ref.role==='Nomination' && text) unmatchedNominations.push(ref);
    else if (file && archiveNames.has(file)) originals.push(ref);
    else remaining.push(ref);
  }
  return {citations, originals, remaining, unmatchedNominations};
}

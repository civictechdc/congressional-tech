// A valid-looking key may be absent from the selected SpicyGov publication.
// Refresh with apps/site/scripts/generate-spicygov-coverage.py when either input changes.
import coverage from '../../../data/spicygov-coverage.json' with { type: 'json' };

const committeeCodes = new Set(coverage.committees);
const meetings: Record<string, (string | number)[]> = coverage.meetings;
const votes: Record<string, (string | number)[]> = coverage.votes;
const estimates: Record<string, string> = coverage.estimates;
const numeric = /^[1-9][0-9]*$/;

function inBitmap(group: (string | number)[] | undefined, number: string): boolean {
  if (!Array.isArray(group) || !numeric.test(number)) return false;
  const offset = Number(number) - Number(group[0]);
  const hex = String(group[1]);
  if (offset < 0 || offset >= hex.length * 4) return false;
  const byte = Math.floor(offset / 8) * 2;
  return (parseInt(hex.slice(byte, byte + 2), 16) & (1 << (offset % 8))) !== 0;
}

export function spicyGovMeetingKey(congress: string, chamber: string, eventId: string): Record<string, string> | null {
  const value = chamber === '' ? 'nochamber' : chamber;
  if (!inBitmap(meetings[congress + '-' + value], eventId)) return null;
  return {congress, chamber: value, event_id: eventId};
}

export function hasSpicyGovCommittee(code: string): boolean {
  return committeeCodes.has(code);
}

export function hasSpicyGovVote(voteId: string): boolean {
  const split = voteId.lastIndexOf('-');
  return split > 0 && inBitmap(votes[voteId.slice(0, split)], voteId.slice(split + 1));
}

// Each pair is sorted by bill number and then by publication ID. Decode only
// the requested Congress and bill type, including bills with multiple estimates.
const decoded = new Map<string, DataView>();
export function hasSpicyGovEstimate(billId: string, publicationId: string): boolean {
  const split = billId.lastIndexOf('-');
  const prefix = billId.slice(0, split);
  const number = billId.slice(split + 1);
  if (split < 1 || !Object.hasOwn(estimates, prefix) ||
      !numeric.test(number) || !numeric.test(publicationId)) return false;
  let view = decoded.get(prefix);
  if (!view) {
    const bytes = Uint8Array.from(atob(estimates[prefix]), c => c.charCodeAt(0));
    view = new DataView(bytes.buffer);
    decoded.set(prefix, view);
  }
  let low = 0, high = view.byteLength / 6;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    const order = view.getUint16(mid * 6) - Number(number) ||
      view.getUint32(mid * 6 + 2) - Number(publicationId);
    if (!order) return true;
    if (order < 0) low = mid + 1;
    else high = mid;
  }
  return false;
}

import {byteCache, sharedLoad} from '../reader/cache.ts';
import {withVerifiedBytes} from '../reader/startup.ts';

export type EnrichmentRef = readonly [string, number];
const maxBytes = 16 * 1024 * 1024;
const cached = byteCache<Uint8Array>(4 * 1024 * 1024, 1024 * 1024);
const pending = new Map<string, Promise<Uint8Array>>();

/** Detail references arrive inside an already verified record in the selected catalog. */
export async function readEnrichment(ref: EnrichmentRef, signal?: AbortSignal) {
  signal?.throwIfAborted();
  if (!Array.isArray(ref) || ref.length !== 2 || typeof ref[0] !== 'string' ||
      !/^[0-9a-f]{64}$/.test(ref[0]) || !Number.isSafeInteger(ref[1]) || ref[1] < 1 || ref[1] > maxBytes) {
    throw new Error('Invalid prepared profile reference.');
  }
  const [sha, size] = ref;
  const cacheKey = sha + '/' + size;
  const bytes = cached.get(cacheKey) ?? await sharedLoad(pending, cacheKey, async () => {
    const url = new URL('objects/' + sha + '.json', import.meta.env.PUBLIC_WITNESS_PILOT_URL);
    const data = await withVerifiedBytes({maxBytes, deadlineMs:30_000}, 'Profile details',
      read => read((input: RequestInfo | URL, init: RequestInit) => fetch(input, {...init, redirect:'error'}),
        url.href, sha, size, 'prepared profile details'));
    cached.set(cacheKey, data, data.byteLength);
    return data;
  }, signal);
  return JSON.parse(new TextDecoder().decode(bytes));
}

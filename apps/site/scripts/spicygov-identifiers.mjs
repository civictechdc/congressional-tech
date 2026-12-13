// Build-only index. Repeated candidate cycles share a single collection URL.
// Keep this outside src/ so the full key set never enters the Explorer bundle.
import index from './spicygov-identifiers.json' with {type: 'json'};

const agencies = new Set(index.agencies);
const candidates = new Set();
for (const [prefix, suffixes] of Object.entries(index.candidateSuffixes)) {
  for (const suffix of suffixes.split(' ')) candidates.add(prefix + suffix);
}

export function hasSpicyGovCandidate(candidateId) {
  return candidates.has(candidateId);
}

export function hasSpicyGovAgency(agencyCode) {
  return agencies.has(agencyCode);
}

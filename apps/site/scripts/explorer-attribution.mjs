// This is a private build input. Only its pins and the result for the current
// profile belong in the public catalog. CT alone defines profile membership.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {sha256} from './explorer-archive-inputs.mjs';
import {publisherMemberId} from '../src/components/explorer/reader/witness-labels.ts';
import {disclosureWitnessKeys} from '../src/components/explorer/archive/witness-profiles-lookup.ts';

export async function readAttribution(path, expected, releaseId, disclosureSha256) {
  const bytes = await readFile(path);
  assert.equal(sha256(bytes), expected, 'Witness attribution digest mismatch');
  const {profiles, witnesses, aliases, heldEntityIds, ...metadata} = JSON.parse(bytes);
  assert.equal(metadata.schema, 'ct-witness-attribution/1');
  assert.equal(metadata.releaseId, releaseId, 'Witness attribution release mismatch');
  const pins = {sha256:expected, disclosureSha256};
  for (const name of ['policySha256','ownersSha256','vetoSha256']) pins[name] = metadata[name];
  for (const [name, hash] of Object.entries(pins)) {
    const pattern = name === 'policySha256'
      ? /^(?:[0-9a-f]{64}|ct-witness-ownership-audit\/\d+)$/
      : /^[0-9a-f]{64}$/;
    assert.match(hash, pattern);
  }
  assert(profiles && witnesses && aliases && Array.isArray(heldEntityIds), 'Missing attribution evidence');
  const held = new Set(heldEntityIds);
  const current = key => aliases[key] ?? key;
  const generation = sha256(JSON.stringify(pins));

  function checkRegistry(provenance) {
    for (const field of ['asOf','sourceLockSha256','lookupManifestSha256','publicationManifestSha256']) {
      assert.equal(provenance[field], metadata[field], 'Witness attribution mismatch: '+field);
    }
  }
  // A registration must refer to this occurrence, not merely to another
  // person's occurrence that happens to share a registry ID.
  function approved(key, id) {
    const row = witnesses[current(key)];
    return row?.status === 'verified' && row.entityId === id && !held.has(id);
  }
  function memberKeys(bio, id) {
    const profile = profiles[bio];
    if (!id || profile?.status !== 'verified' || profile.shared || profile.entityId !== id) return new Set();
    return new Set(profile.witnessKeys.filter(key=>witnesses[key]?.personKey === bio && approved(key,id)));
  }
  function scope(kind, record) {
    if (kind !== 'person' && kind !== 'witness') return null;
    const person = record.person_key ?? null;
    const profile = person ? profiles[person] : null;
    const keys = disclosureWitnessKeys(kind, record);
    // Match the ownership audit's _unassigned_record rule. Supersession links a
    // statement to its preferred listing without identifying the speaker.
    if (kind === 'witness' && record.person_key === null && record.superseded_by &&
        ['statement_for_record', 'member_statement', 'record_material'].includes(record.witness_type)) {
      const target = record.superseded_by;
      assert(keys.length === 1 && Object.hasOwn(aliases, keys[0]) && aliases[keys[0]] === target && Object.hasOwn(witnesses, target),
        'Witness assignment mismatch: '+record.witness_key);
      return {kind, status:'held', keys, allowed:new Set(), id:null, publisherMember:null};
    }
    const currentKeys = new Set(keys.map(current));
    if (person) assert(profile, 'Missing profile in witness attribution: '+person);
    if (kind === 'person') {
      assert(profile && profile.witnessKeys.length === currentKeys.size &&
        profile.witnessKeys.every(key => currentKeys.has(key)), 'Profile membership mismatch: '+person);
    }
    for (const key of currentKeys) {
      assert.equal(witnesses[key]?.personKey, person, 'Witness assignment mismatch: '+key);
    }
    const subject = kind === 'person' ? profile : witnesses[current(record.witness_key)];
    assert(subject && ['held','verified','partial','unmapped'].includes(subject.status));
    const id = subject.entityId;
    const blocked = subject.status === 'held' || profile?.status === 'held' || held.has(id);
    const limited = !profile || profile.shared || profile.status !== 'verified';
    const status = blocked ? 'held' : !id ? 'unmapped' : limited ? 'partial' : 'verified';
    const allowed = new Set([...currentKeys].filter(key => !blocked && id && approved(key,id)));
    // Shared registry IDs limit claims. A separately confirmed publisher ID
    // applies only to the approved current occurrence, never the whole profile.
    const publisherMember = kind === 'witness' && profile?.shared && profile.status === 'verified' &&
      profile.entityId === id && !record.superseded_by && allowed.has(record.witness_key)
      ? publisherMemberId(record) : null;
    return {kind, status, keys, allowed, id:blocked ? null : id, publisherMember};
  }
  function scopeHash(kind, id, scope, bio) {
    return sha256(JSON.stringify([generation,kind,id,bio,scope?.status,scope && [...scope.allowed].sort()]));
  }
  return {pins, checkRegistry, held, current, approved, memberKeys, scope, scopeHash};
}

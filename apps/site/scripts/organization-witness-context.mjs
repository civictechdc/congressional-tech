import assert from 'node:assert/strict';
import {join} from 'node:path';
import {normalizePersonKey} from '../src/components/explorer/reader/witness-labels.ts';
import {verifiedArchiveManifest, verifiedRows} from './explorer-archive-inputs.mjs';

// Older organization records kept the listing key but discarded the resolved
// person and publication. Recover them only from this same archive release.
export async function prepareOrganizationWitnesses(root, dir) {
  assert(root.release_id, 'Missing archive release');
  const manifest = await verifiedArchiveManifest(dir, root.release_id);
  async function read(name, columns) {
    const part = manifest.files.find(f => f.name === name);
    assert(part, 'Missing ' + name);
    return verifiedRows(join(dir, name), {...part, bytes:part.size}, columns);
  }
  const people = new Set((await read('people.parquet', ['person_key'])).map(p => normalizePersonKey(p.person_key)));
  const witnesses = new Map();
  for (const row of await read('witnesses.parquet', ['witness_key','person_key','source','package_id','page_url','superseded_by',
    'event_id','occasion','bioguide_id','matched_bioguide_id','match_basis'])) {
    assert(row.witness_key && !witnesses.has(row.witness_key), 'Missing or duplicate witness key');
    witnesses.set(row.witness_key, row);
  }
  function personFor(key) {
    const witness = witnesses.get(key);
    assert(witness, 'Unknown witness');
    const person = normalizePersonKey(witness.person_key);
    assert(!person || people.has(person), 'Witness person is missing from this release');
    return person || null;
  }
  function decorateOrganization(organization) {
    for (const appearance of organization.appearances ?? []) {
      const listing = witnesses.get(appearance.witness_key);
      assert(listing, 'Unknown organization witness');
      let witness = listing;
      // Match the effective record already used by getOrganization for name and role.
      const seen = new Set();
      while (witness.superseded_by) {
        assert(!seen.has(witness.witness_key), 'Witness successor cycle');
        seen.add(witness.witness_key);
        witness = witnesses.get(witness.superseded_by);
        assert(witness, 'Unknown witness successor');
      }
      appearance.person_key = personFor(witness.witness_key);
      appearance.source = listing.source ?? null;
      appearance.package_id = witness.package_id ?? null;
      if (!appearance.event_id && !appearance.package_id && witness.page_url) appearance.page_url = witness.page_url;
    }
    return organization;
  }
  return {decorateOrganization,personFor,witnesses};
}

/** Check the reader against independent release-table membership.
 * --release DIR --output FILE [--baseline DIR --decisions FILE --controls FILE].
 * Decisions is a JSON array of the accepted per-witness merge decisions in this release.
 * Controls is a JSON array of {name, priorPersonKeys: [first, second]} distinct-person pairs.
 * Requires the DuckDB CLI on PATH. The archive server checks each file against its manifest.
 */
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {readFile, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {openArchive} from '../src/components/explorer/reader/archive.ts';
import {startArchiveServer} from './archive-server.mjs';
import {argumentsMap} from './archive-targets.mjs';

const args = argumentsMap(process.argv.slice(2));
assert(args.release && args.output && Boolean(args.baseline) === Boolean(args.decisions));
const eligibleSQL = `
    SELECT witness_key, person_key, witness_type, event_id, occasion, package_id
    FROM 'witnesses.parquet'
    WHERE superseded_by IS NULL
      AND coalesce(witness_type, '') NOT IN
        ('statement_for_record','record_material','member_statement','member_appearance')
`;
const populationSQL = `
WITH eligible AS (${eligibleSQL}), memberships AS (
    SELECT person_key, unnest(witness_keys) AS witness_key FROM 'people.parquet'
)
SELECT e.witness_key, e.person_key, e.witness_type, p.person_key AS profile_owner
FROM eligible e LEFT JOIN memberships p USING(witness_key)
ORDER BY e.witness_key
`;
// Assemble hearing identities from the release's own meeting and print evidence.
const countsSQL = `
WITH eligible AS (${eligibleSQL}),
docs AS (
  SELECT file_row_number AS doc, unnest(witness_keys) AS witness_key
  FROM read_parquet('list.parquet', file_row_number = true)
),
meeting_prints AS (
  SELECT event_id::varchar AS event_key, lower(unnest(transcripts).package_id) AS package_key
  FROM 'meetings.parquet'
),
print_links AS (
  SELECT package_key, CASE WHEN count(DISTINCT event_key) = 1 THEN min(event_key) END AS one_event
  FROM meeting_prints WHERE package_key IS NOT NULL GROUP BY package_key
),
document_meetings AS (
  SELECT lower(regexp_extract(filename, '(?i)\\bCHRG-[0-9]+[hsj]hrg[0-9]+\\b')) AS package_key,
         unnest(meeting_keys) AS event_key FROM 'list.parquet'
),
document_links AS (
  SELECT package_key, CASE WHEN count(DISTINCT event_key) = 1 THEN min(event_key) END AS one_event
  FROM document_meetings WHERE package_key <> '' GROUP BY package_key
),
occurrences AS (
  SELECT e.witness_key,
    CASE WHEN e.person_key IS NULL THEN 'witness/' || e.witness_key ELSE 'person/' || e.person_key END AS key,
    CASE WHEN coalesce(e.witness_type,'') NOT IN ('directory_evidence','postponed_listing') THEN
      coalesce('meeting:' || e.event_id::varchar,
        CASE WHEN e.occasion LIKE 'meeting:%' THEN e.occasion END,
        'meeting:' || CASE WHEN p.package_key IS NULL THEN d.one_event ELSE p.one_event END,
        e.occasion, 'package:' || lower(e.package_id))
    END AS hearing
  FROM eligible e
  LEFT JOIN print_links p ON p.package_key = lower(e.package_id)
  LEFT JOIN document_links d ON d.package_key = lower(e.package_id)
)
SELECT key, count(DISTINCT docs.doc) AS document_count, count(DISTINCT hearing) AS hearing_count
FROM occurrences LEFT JOIN docs USING(witness_key) GROUP BY key
`;
function query(path, sql) {
  return JSON.parse(execFileSync('duckdb', ['-json', '-c', sql], {
    cwd: resolve(path), encoding: 'utf8', maxBuffer: 64 * 1024 * 1024,
  }));
}
function population(path) {
  const records = query(path, populationSQL);
  const byWitness = new Map(), directoryKeys = new Set(), digest = createHash('sha256');
  for (const {witness_key: witness, person_key: person, profile_owner: owningProfile} of records) {
    assert(!byWitness.has(witness), 'Duplicate witness membership: ' + witness);
    assert.equal(owningProfile, person, 'Published person membership disagrees for ' + witness);
    byWitness.set(witness, person);
    const key = person ? 'person/' + person : 'witness/' + witness;
    directoryKeys.add(key);
    digest.update(witness + '\t' + key + '\n');
  }
  const countKind = kind => records.filter(r => r.witness_type === kind).length;
  return {byWitness, directoryKeys, digest: digest.digest('hex'), cards: countKind('directory_evidence'), postponed: countKind('postponed_listing')};
}
function compareChanges(before, after, decisions) {
  const targets = new Map();
  for (const d of decisions) {
    assert(d.action === 'accepted' && d.kind === 'merge');
    assert(!targets.has(d.witness_key), 'Duplicate assignment: ' + d.witness_key);
    targets.set(d.witness_key, d.target_key);
  }
  assert.equal(after.size, before.size, 'Directory witness population changed between releases.');
  const changed = [];
  for (const [witness, original] of before) {
    assert(after.has(witness), 'Absent witness: ' + witness);
    const target = after.get(witness);
    assert.equal(target, targets.get(witness) ?? original, 'Unexpected assignment for ' + witness);
    if (target !== original) changed.push([witness, original, target]);
  }
  assert.equal(changed.length, targets.size, 'Decisions contain an absent or already-targeted appearance.');
  return changed;
}

const server = await startArchiveServer({release: args.release});
try {
  const expected = population(args.release);
  const counts = new Map(query(args.release, countsSQL).map(row => [row.key, row]));
  const reader = await openArchive(server.pointerUrl);
  const seen = new Set();
  let offset = 0;
  do {
    const result = await reader.listEntities('witness_directory', {offset, limit: 1000});
    assert.equal(result.total, expected.directoryKeys.size);
    assert.equal(result.mode, 'people');
    for (const row of result.rows) {
      const key = row.kind + '/' + row.key;
      assert(expected.directoryKeys.has(key), 'Unexpected directory key: ' + key);
      assert(!seen.has(key), 'Repeated directory key: ' + key);
      const reference = counts.get(key);
      assert.equal(row.document_count, reference.document_count, 'Wrong document count: ' + key);
      assert.equal(row.hearing_count, reference.hearing_count, 'Wrong hearing count: ' + key);
      seen.add(key);
    }
    assert(result.next == null || result.next > offset);
    offset = result.next;
  } while (offset != null);
  assert.equal(seen.size, expected.directoryKeys.size, 'Directory pages omitted expected keys.');
  const receipt = {
    release: server.manifest.release_id,
    eligibleWitnesses: expected.byWitness.size,
    directoryRows: seen.size,
    documentCountsChecked: counts.size, hearingCountsChecked: counts.size,
    individualRows: [...seen].filter(key => key.startsWith('witness/')).length,
    directoryEvidence: expected.cards,
    postponedListings: expected.postponed,
    witnessMembershipSha256: expected.digest,
  };
  if (args.baseline) {
    const baseline = await startArchiveServer({release: args.baseline});
    try {
      receipt.baseline = baseline.manifest.release_id;
      const prior = population(args.baseline);
      const decisions = JSON.parse(await readFile(args.decisions, 'utf8'));
      receipt.changedMembership = compareChanges(prior.byWitness, expected.byWitness, decisions);
      if (args.controls) {
        receipt.identityControls = [];
        for (const {name, priorPersonKeys} of JSON.parse(await readFile(args.controls, 'utf8'))) {
          const descendants = priorPersonKeys.map(key => {
            const witnesses = [...prior.byWitness].filter(([, owner]) => owner === key).map(([wk]) => wk);
            assert(witnesses.length > 0, 'Missing prior witness group: ' + key);
            const owners = new Set(witnesses.map(wk => expected.byWitness.get(wk)));
            assert(!owners.has(null) && !owners.has(undefined), 'Lost person assignment: ' + key);
            return {witnesses, owners};
          });
          assert.equal(descendants.length, 2);
          for (const owner of descendants[0].owners) {
            assert(!descendants[1].owners.has(owner), 'Distinct people were combined: ' + name);
          }
          // Plant a wrong owner without changing row count and prove the comparison catches it.
          const planted = new Map(expected.byWitness);
          const changed = descendants[0].witnesses[0];
          planted.set(changed, [...descendants[1].owners][0]);
          assert.throws(() => compareChanges(prior.byWitness, planted, decisions), /Unexpected assignment/);
          receipt.identityControls.push({name, plantedWitnessDetected: changed});
        }
      }
    } finally {
      await baseline.close();
    }
  }
  await writeFile(args.output, JSON.stringify(receipt, null, 2) + '\n');
  console.log(JSON.stringify({...receipt, changedMembership: receipt.changedMembership?.length}));
} finally {
  await server.close();
}

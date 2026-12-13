// Extend the selected immutable record catalog. Only changed objects are staged.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdir, mkdtemp, readFile, rename, rm, writeFile} from 'node:fs/promises';
import {dirname, join, resolve} from 'node:path';
import {parseArgs} from 'node:util';
import {spicyGovNominationKey} from '../src/components/explorer/archive/spicygov-nomination-keys.ts';
import {testimonyEvidence} from './testimony-evidence.mjs';
import {prepareDocumentContext} from './committee-document-context.mjs';
import {refreshDocumentRelations} from './document-relations.mjs';
import {prepareOrganizationWitnesses} from './organization-witness-context.mjs';
import {hearingMaterials} from './hearing-materials.mjs';
import {memberLinks,prepareMemberHearings} from './member-hearing-context.mjs';
import {writeObject} from './archive-object.mjs';
import {readAttribution} from './explorer-attribution.mjs';
import {openIdentity} from './explorer-identity.mjs';
import {openDisclosures} from './explorer-disclosures.mjs';

const required = ['base','base-root','archive','identity','disclosures','output',
  'attribution','attribution-sha256','disclosures-sha256'];
const {values} = parseArgs({options:Object.fromEntries([...required,'reuse-objects'].map(name => [name,{type:'string'}]))});
for (const name of required) assert(values[name], 'Missing --' + name);
const base = resolve(values.base), output = resolve(values.output);
assert(![base, resolve(values.archive), resolve(values.identity), resolve(values.disclosures)].some(dir =>
  output === dir || output.startsWith(dir + '/')), 'Output overlaps input data');
const maxBytes = 16 * 1024 * 1024;
const hash = bytes => createHash('sha256').update(bytes).digest('hex');

async function readBase([sha, size]) {
  assert(/^[0-9a-f]{64}$/.test(sha) && Number.isSafeInteger(size) && size > 0 && size <= maxBytes);
  const bytes = await readFile(join(base, 'objects', sha + '.json'));
  assert(bytes.length === size && hash(bytes) === sha, 'Base object failed verification: ' + sha);
  return JSON.parse(bytes);
}

const selector = JSON.parse(await readFile(join(base, 'selector.json'), 'utf8'));
assert.equal(selector.scope, 'archive');
assert.equal(selector.root.sha256, values['base-root'], 'Unexpected base catalog');
const root = await readBase([selector.root.sha256, selector.root.size]);
assert(root.schema === 2 && root.release_id === selector.release_id);
assert(!root.enrichments, 'Use the original full record catalog as the base');
const attribution = await readAttribution(values.attribution, values['attribution-sha256'], root.release_id, values['disclosures-sha256']);
assert.equal(root.personAttribution,attribution.pins.sha256,'The base must use the same complete witness audit');
const {sortCommittee,refreshRetiredLinks} = await prepareDocumentContext(root, resolve(values.archive));
const {decorateOrganization,personFor,witnesses} = await prepareOrganizationWitnesses(root,resolve(values.archive));
const {qualifyRoster,qualifyMember} = memberLinks(witnesses,attribution);
const {decorateMember,meetingFor} = await prepareMemberHearings(root, resolve(values.archive));
const identity = await openIdentity(resolve(values.identity), wanted => testimonyEvidence(root, readBase, wanted), attribution);
const disclosures = await openDisclosures(resolve(values.disclosures), identity.forOrgBadge, resolve(values.archive), root.release_id, attribution);
await mkdir(dirname(output), {recursive:true});
const stage = await mkdtemp(join(dirname(output), '.explorer-enrichments-'));
const written = new Set();
const counts = {};
const materials = hearingMaterials();
let reused = 0;
async function put(value) {
  const bytes = Buffer.from(JSON.stringify(value));
  assert(bytes.length > 0 && bytes.length <= maxBytes, 'Prepared object exceeds reader limit');
  const sha = hash(bytes);
  if (!written.has(sha)) {
    if (await writeObject(join(stage,'objects'),sha+'.json',bytes,values['reuse-objects'])) reused++;
    written.add(sha);
  }
  return [sha, bytes.length];
}

// The outer indexes and archive record shapes stay compatible with the original reader.
async function enrichBuckets(kind, buckets) {
  const tally = counts[kind] = {profiles:0, identity:0, disclosures:0};
  for (const [suffix, dirRef] of Object.entries(buckets)) {
    const ranges = await readBase(dirRef);
    const newRanges = [];
    for (const [first, blockRef] of ranges) {
      const block = await readBase(blockRef);
      const keys = Object.keys(block).sort();
      assert.equal(keys[0], first);
      let group = {}, start, size = 2;
      for (const key of keys) {
        const row = block[key];
        const record = kind === 'person' ? (row.status === 'active' ? row.person : null) : row;
        if (record && !record.retired) {
          tally.profiles++;
          const scope = attribution.scope(kind,record);
          if (kind === 'organization') decorateOrganization(record);
          if (kind === 'member') {
            qualifyMember(record);
            decorateMember(record);
          }
          if (kind === 'meeting') {
            qualifyRoster(record);
            materials.index(record);
          } else if (kind === 'committee') {
            sortCommittee(record);
          } else if (kind === 'nomination') {
            // Only the exact published revision belongs on this record.
            const revision = spicyGovNominationKey(record.nomination_id, record.source_updated_at);
            if (revision) record.spicyGovRevision = revision;
          } else if (kind !== 'bill') {
            const prepared = await identity.prepare(kind, record, put, scope);
            if (prepared != null) { record.preparedIdentity = prepared; tally.identity++; }
          }
          materials.attach(record);
          if (kind === 'person' || kind === 'witness') {
            const data = await disclosures.prepare(scope, put);
            if (data != null) { record.preparedDisclosures = data; tally.disclosures++; }
          }
        }
        const entryBytes = Buffer.byteLength(JSON.stringify(key)) + Buffer.byteLength(JSON.stringify(row)) + 2;
        if (start !== undefined && size + entryBytes > 64 * 1024) {
          newRanges.push([start, await put(group)]);
          start = undefined; size = 2; group = {};
        }
        start ??= key;
        group[key] = row;
        size += entryBytes;
      }
      if (start !== undefined) newRanges.push([start, await put(group)]);
    }
    buckets[suffix] = await put(newRanges);
  }
  console.log(kind, JSON.stringify(tally));
}

try {
  await mkdir(join(stage, 'objects'));
  await refreshRetiredLinks(readBase,put);
  await refreshDocumentRelations(root,readBase,put,personFor,meetingFor);
  for (const kind of ['meeting','committee','member','organization','witness','bill','nomination']) {
    const buckets = await readBase(root.entities[kind]);
    await enrichBuckets(kind, buckets);
    if (kind==='meeting') materials.finish();
    root.entities[kind] = await put(buckets);
  }
  await enrichBuckets('person', root.people);
  root.enrichments = {baseRoot: values['base-root'], attribution:attribution.pins, identity:identity.provenance, disclosures:disclosures.provenance};
  const [sha256, size] = await put(root);
  selector.root = {path:'objects/' + sha256 + '.json', sha256, size};
  await writeFile(join(stage, 'selector.json'), JSON.stringify(selector));
  await writeFile(join(stage, 'receipt.json'), JSON.stringify({release:root.release_id, root:sha256,
    ...root.enrichments, counts, identityOutcomes:identity.stats, reused, stagedObjects:written.size}, null, 2));
  await rename(stage, output);
  console.log('Prepared catalog', sha256, 'in', output);
} finally {
  identity.close();
  await rm(stage, {recursive:true, force:true});
}

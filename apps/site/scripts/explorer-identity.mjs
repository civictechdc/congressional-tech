// Read the public inputs once, then resolve profiles with indexed point queries during publication.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {basename, join} from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {parquetMetadataAsync, parquetReadObjects} from 'hyparquet';
import {compressors} from 'hyparquet-compressors';
import {identityInputs, isMemberCommitteeAssignment} from '../src/components/explorer/archive/identity-inputs.ts';
import {
  identityLookupKeys, normalizeProjectedRelationshipRow, parseEmbeddedIdentifiers,
  parseEmbeddedIdentifiersTsv, resolvedIdentity, sortStandingRelationships,
  summarizeStandingRelationships, validatePublicationManifest,
} from '../src/components/explorer/archive/spicyentities-lookup.ts';
import {externalEntityIdUrl} from '../src/components/explorer/archive/entity-resolvers.ts';

const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const toJSON = row => JSON.stringify(row, (_, value) => typeof value === 'bigint' ? Number(value) : value);
const emptySummary = summarizeStandingRelationships([]);

async function eachRow(inputDir, name, meta, consume) {
  assert.equal(basename(name), name, 'Unsafe local identity input path');
  const raw = await readFile(join(inputDir, name));
  assert.equal(raw.length, meta.byteSize ?? meta.bytes, name + ' byte length');
  assert.equal(digest(raw), meta.sha256, name + ' SHA-256');
  const file = raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength);
  const metadata = await parquetMetadataAsync(file);
  assert.equal(Number(metadata.num_rows), meta.rows, name + ' row count');
  let rowStart = 0;
  for (const group of metadata.row_groups) {
    const rowEnd = rowStart + Number(group.num_rows);
    const rows = await parquetReadObjects({file, metadata, compressors, rowStart, rowEnd});
    assert.equal(rows.length, rowEnd - rowStart);
    for (const row of rows) consume(row);
    rowStart = rowEnd;
  }
}

// openIdentity never selects input data by name alone. All bytes have to match the
// two publishable manifests and both manifests have to describe the same source lock.
export async function openIdentity(inputDir, loadTestimony) {
  const packBytes = await readFile(join(inputDir, 'lookup-manifest.json'));
  const publicationBytes = await readFile(join(inputDir, 'publication.json'));
  const pack = JSON.parse(packBytes);
  const {manifest, relMeta} = validatePublicationManifest(JSON.parse(publicationBytes));
  assert.equal(pack.format, 'spicyentities-public-lookup-pack/1');
  assert.equal(pack.audience, 'publishable');
  assert.match(pack.sourceLockSha256, /^[0-9a-f]{64}$/);
  assert.equal(pack.sourceLockSha256, manifest.lockSha256, 'SpicyEntities source lock mismatch');
  assert.ok(pack.releaseId && manifest.releaseId && pack.asOf, 'Missing identity publication provenance');
  const provenance = {
    lookupRelease: pack.releaseId, asOf: pack.asOf, sourceLockSha256: pack.sourceLockSha256,
    relationshipsRelease: manifest.releaseId, publishedAt: manifest.publishedAt,
    lookupManifestSha256: digest(packBytes), publicationManifestSha256: digest(publicationBytes),
    tables: Object.fromEntries(Object.entries({...pack.files, projected_relationships: relMeta})
      .map(([key, row]) => [key, {sha256: row.sha256, rows: row.rows, bytes: row.byteSize ?? row.bytes}])),
  };

  // A private temporary SQLite file keeps the registry out of the archive builder's JS heap.
  const witnessSources = new Set();
  const db = new DatabaseSync('');
  try {
    db.exec(`
      PRAGMA journal_mode=OFF;
      PRAGMA synchronous=OFF;
      PRAGMA temp_store=FILE;
      CREATE TABLE entities (id TEXT PRIMARY KEY, data TEXT NOT NULL) WITHOUT ROWID;
      CREATE TABLE identifiers (system TEXT, value TEXT, id TEXT, is_primary INTEGER);
      CREATE TABLE decisions (witness TEXT, data TEXT);
      CREATE TABLE relationships (subject TEXT, object TEXT, data TEXT);
      BEGIN;
    `);
    const entity = db.prepare('INSERT INTO entities VALUES (?,?)');
    const identifier = db.prepare('INSERT INTO identifiers VALUES (?,?,?,?)');
    const decision = db.prepare('INSERT INTO decisions VALUES (?,?)');
    const relation = db.prepare('INSERT INTO relationships VALUES (?,?,?)');
    await eachRow(inputDir, pack.files.entities.path, pack.files.entities,
      row => entity.run(row.entity_id, toJSON(row)));
    await eachRow(inputDir, pack.files.identifiers.path, pack.files.identifiers,
      row => identifier.run(row.source_system, row.source_identifier, row.entity_id, Number(!!row.is_primary)));
    if (pack.files.witness_decisions) {
      await eachRow(inputDir, pack.files.witness_decisions.path, pack.files.witness_decisions, row => {
        const value = Object.fromEntries(['witness_key','lda_lobbyist_id','decision','rule','chamber','disposition','ruling']
          .map(key => [key, row[key] == null ? (key === 'decision' ? '' : null) : String(row[key])]));
        decision.run(row.witness_key, toJSON(value));
      });
    }
    await eachRow(inputDir, 'projected_relationships.parquet', relMeta, raw => {
      assert.equal(raw.audience, 'publishable', 'Non-publishable relationship');
      const row = normalizeProjectedRelationshipRow(raw);
      if (row?.relationship_type === 'testified_representing' && row.subject_system === 'ct_witness_appearance') {
        witnessSources.add(row.subject_identifier);
      }
      if (row) relation.run(row.subject_entity_id, row.object_entity_id, toJSON(row));
    });
    db.exec(`
      COMMIT;
      CREATE INDEX by_identifier ON identifiers (system,value);
      CREATE INDEX by_entity ON identifiers (id);
      CREATE INDEX by_witness ON decisions (witness);
      CREATE INDEX by_subject ON relationships (subject);
      CREATE INDEX by_object ON relationships (object);
    `);
  } catch (error) {
    db.close();
    throw error;
  }
  const entity = db.prepare('SELECT data FROM entities WHERE id=?');
  const lookup = db.prepare('SELECT id FROM identifiers WHERE system=? AND value=? ORDER BY rowid');
  const ids = db.prepare('SELECT system,value,is_primary FROM identifiers WHERE id=? ORDER BY rowid LIMIT 25');
  const committeeIds = db.prepare("SELECT value FROM identifiers WHERE id=? AND system='house_committee'");
  const decision = db.prepare('SELECT data FROM decisions WHERE witness=? ORDER BY rowid');
  const outgoing = db.prepare('SELECT data FROM relationships WHERE subject=? ORDER BY rowid');
  const incoming = db.prepare('SELECT data FROM relationships WHERE object=? ORDER BY rowid');

  function entityRow(id) {
    const found = entity.get(id);
    return found ? JSON.parse(found.data) : null;
  }
  function crossIds(row) {
    if (typeof row.identifiers_tsv === 'string') return parseEmbeddedIdentifiersTsv(row.identifiers_tsv);
    if (typeof row.identifiers_json === 'string') return parseEmbeddedIdentifiers(row.identifiers_json);
    return ids.all(row.entity_id).map(({system, value, is_primary}) => ({
      source_system: system, source_identifier: value, is_primary: !!is_primary,
      externalUrl: externalEntityIdUrl(system, value),
    }));
  }
  function relationships(id) {
    const all = [];
    for (const [direction, statement, endpoint] of [
      ['outgoing', outgoing, 'object'], ['incoming', incoming, 'subject'],
    ]) {
      const seen = new Set();
      for (const {data} of statement.iterate(id)) {
        const row = JSON.parse(data);
        if (seen.has(row.relationship_key)) continue;
        seen.add(row.relationship_key);
        all.push({...row, direction, counterparty_entity_id: row[endpoint+'_entity_id'],
          counterparty_kind: row[endpoint+'_kind'], counterparty_name: null, counterparty_kind_detail: null});
      }
    }
    return sortStandingRelationships(all);
  }

  const testimony = loadTestimony ? await loadTestimony(witnessSources) : new Map();
  const stats = {};
  const relationshipRefs = new Map();
  async function prepare(kind, record, put) {
    const {identifiers, entityKind, witnessKeys: inputKeys} = identityInputs(kind, record);
    const {entityIds, lookupPairs, witnessKeys} = identityLookupKeys(identifiers, inputKeys, entityKind, pack.schemeAliases);
    const counts = stats[kind] ??= {profiles:0, notApplicable:0, matched:0, noMatch:0, decisionOnly:0};
    counts.profiles++;
    if (!entityIds.size && !lookupPairs.length && !witnessKeys.length) {
      counts.notApplicable++;
      return null;
    }
    for (const {scheme, value} of lookupPairs) {
      if (entityIds.size >= 3) break;
      for (const row of lookup.iterate(scheme, value)) entityIds.add(row.id);
    }
    const witnessDecisions = witnessKeys.flatMap(key => decision.all(key).map(row => JSON.parse(row.data)));
    const entities = [];
    const memberAssignments = [];
    for (const id of [...entityIds].slice(0, 3)) {
      const row = entityRow(id);
      if (!row) continue;
      const items = [];
      for (const item of relationships(id)) {
        if (!isMemberCommitteeAssignment(kind, record.bioguide_id, item)) {
          items.push(item);
          continue;
        }
        const other = entityRow(item.counterparty_entity_id);
        // A single canonical committee code joins a projected history to the native roster.
        // Preserve unknown or ambiguous committees under their registry entity ID.
        const codes = new Set(committeeIds.all(item.counterparty_entity_id)
          .map(row => row.value.trim().toLowerCase()).filter(Boolean));
        memberAssignments.push({
          committeeCode: codes.size === 1 ? [...codes][0] : null,
          entityId: item.counterparty_entity_id, name: other?.canonical_name ?? null,
          relationshipKey: item.relationship_key, source: item.asserted_by, role: item.role_detail,
          from: item.valid_from, through: item.valid_through, current: item.is_current,
          episodes: item.episode_count, conflict: item.conflict, assumedOpen: item.assumed_open,
        });
      }
      const summary = summarizeStandingRelationships(items);
      // The live resolver returns the first 60 sorted relationships and a count of every row.
      const full = items.slice(0,60).map(item => {
        const other = entityRow(item.counterparty_entity_id);
        const source = item.relationship_type === 'testified_representing' && item.subject_system === 'ct_witness_appearance'
          ? testimony.get(item.subject_identifier) : undefined;
        return {...item, testimony:source, counterparty_name: other?.canonical_name ?? item.counterparty_entity_id,
          counterparty_kind_detail: other?.kind_detail ?? null};
      });
      const small = Buffer.byteLength(toJSON(full)) <= 2048;
      const result = resolvedIdentity(row, crossIds(row), small ? full : [], summary);
      if (!small) {
        const cacheKey = kind === 'member' ? 'member:'+record.bioguide_id+':'+id : id;
        let ref = relationshipRefs.get(cacheKey);
        if (!ref) {
          ref = await put({entityId:id, relationships:full});
          relationshipRefs.set(cacheKey, ref);
        }
        result.relationshipsRef = ref;
      }
      entities.push(result);
    }
    const resolved = !!(entities.length || witnessDecisions.length);
    counts[resolved ? 'matched' : 'noMatch']++;
    if (resolved && !entities.length) counts.decisionOnly++;
    return {resolved, asOf:pack.asOf, sourceLockSha256:pack.sourceLockSha256, lookupReleaseId:pack.releaseId,
      entities, witnessDecisions, ...(memberAssignments.length ? {memberAssignments} : {}), relationshipsAvailable:entityIds.size>0,
      relationshipsReleaseId:entityIds.size ? manifest.releaseId : null};
  }
  function forOrgBadge(id) {
    const row = entityRow(id);
    return {available:true, entity: row ? resolvedIdentity(row, crossIds(row), [], emptySummary) : null};
  }
  return {provenance, prepare, forOrgBadge, stats, close: () => db.close()};
}

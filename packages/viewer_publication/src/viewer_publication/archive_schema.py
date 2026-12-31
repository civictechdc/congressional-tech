"""Build release discovery metadata from the producer's existing schema registry.

Only small JSON definitions are read here. Native key checks join the existing
publication job; no Parquet rows or bodies are reread to produce documentation.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path

ROOT = Path(__file__).parents[4]
REGISTRY = ROOT / 'model/registries/release-schema.json'
REFERENCE = ROOT / 'docs/release-relationships.md'


def _parts(text):
    """Split the registry's existing nested type notation at top-level commas."""
    depth, start = 0, 0
    for index, character in enumerate(text):
        if character == '<':
            depth += 1
        elif character == '>':
            depth -= 1
        elif character == ',' and depth == 0:
            yield text[start:index]
            start = index + 1
    yield text[start:]


def field_types(table):
    """Expand declared field paths; [] explicitly denotes an element of a list."""
    paths = {}

    def visit(path, kind):
        paths[path] = kind
        if kind.startswith('list<'):
            visit(path + '[]', kind[5:-1])
        elif kind.startswith('struct<'):
            for field in _parts(kind[7:-1]):
                name, child = field.strip().split(' ', 1)
                visit(path + '.' + name, child)

    for column in table['columns'] + table.get('virtual_columns', []):
        visit(column['name'], column['type'])
    return paths


def _kind(kind):
    if kind in ('dict', 'string'):
        return 'string'
    if kind.startswith('int'):
        return 'integer'
    return kind


def validate_schema(schema):
    """Validate authored paths, identities and relationship compatibility."""
    if schema['relationships_version'] != 1:
        raise ValueError('Unsupported relationships_version')
    tables = {f['name'].removesuffix('.parquet'): f for f in schema['files']}
    if len(tables) != len(schema['files']):
        raise ValueError('Duplicate table definition')
    paths = {name: field_types(table) for name, table in tables.items()}

    def endpoint(value):
        name = value['table']
        if name not in tables:
            raise ValueError(f'Unknown relationship table: {name}')
        if not value['fields']:
            raise ValueError(f'No fields: {name}')
        for field in value['fields']:
            if field not in paths[name]:
                raise ValueError(f'Unknown field path: {name}.{field}')
        return [paths[name][field] for field in value['fields']]

    for name, table in tables.items():
        if not table.get('purpose') or not table.get('row_meaning'):
            raise ValueError(f'Missing table meaning: {name}')
        if 'description' in table and (not isinstance(table['description'], str) or not table['description'].strip()):
            raise ValueError(f'Invalid table description: {name}')
        identity = table['identity']
        kinds = endpoint(dict(table=name, fields=identity['fields']))
        if len(set(identity['fields'])) != len(identity['fields']):
            raise ValueError(f'Duplicate identity field: {name}')
        if any('[]' in field or '.' in field for field in identity['fields']):
            raise ValueError(f'Identity must use scalar row fields: {name}')
        if any(kind.startswith(('list<', 'struct<')) for kind in kinds):
            raise ValueError(f'Identity must use scalar row fields: {name}')
        if identity['kind'] not in ('row_position', 'primary_key'):
            raise ValueError(f'Unknown identity kind: {name}')
        undeclared = [column['name'] for column in table['columns'] if not isinstance(column.get('nullable'), bool)]
        if undeclared:
            raise ValueError(f'Column without a boolean nullable: {name}.{undeclared[0]}')
        if not table.get('nullability'):
            raise ValueError(f'Missing nullability basis: {name}')
        if identity['kind'] == 'primary_key' and any(
            column.get('nullable') for column in table['columns'] if column['name'] in identity['fields']
        ):
            raise ValueError(f'Nullable primary key: {name}')
        for path in table.get('notes', {}):
            if path not in paths[name]:
                raise ValueError(f'Unknown note field: {name}.{path}')
        # Words that name one kind (ct-isnv): readers filter each set as one, so a word in two sets is ambiguous.
        for path, sets in table.get('synonyms', {}).items():
            if path not in paths[name]:
                raise ValueError(f'Unknown synonym field: {name}.{path}')
            words = [word for words in sets for word in words] if isinstance(sets, list) and all(isinstance(s, list) for s in sets) else None
            if (words is None or any(len(s) < 2 for s in sets) or len(set(words)) != len(words)
                    or not all(isinstance(word, str) and word for word in words)):
                raise ValueError(f'Invalid synonyms: {name}.{path}')
    ids = set()
    for relationship in schema['relationships']:
        rid = relationship['id']
        if rid in ids:
            raise ValueError(f'Duplicate relationship: {rid}')
        ids.add(rid)
        source = endpoint(relationship['source'])
        if relationship['cardinality'] not in ('one-to-one', 'many-to-one', 'many-to-many'):
            raise ValueError(f'Invalid cardinality: {rid}')
        if not isinstance(relationship['nullable'], bool):
            raise ValueError(f'Invalid nullable: {rid}')
        if relationship['resolution'] not in ('required', 'unresolved_allowed', 'external'):
            raise ValueError(f'Invalid resolution: {rid}')
        target = relationship['target']
        if 'external' in target:
            if relationship['resolution'] != 'external' or not target['external']:
                raise ValueError(f'Invalid external reference: {rid}')
            continue
        destination = endpoint(target)
        destination_table = tables[target['table']]
        unique_keys = [destination_table['identity']['fields'], *([c['name']] for c in destination_table.get('virtual_columns', []))]
        if relationship['cardinality'] in ('one-to-one', 'many-to-one') and target['fields'] not in unique_keys:
            raise ValueError(f'Target is not a declared unique key: {rid}')
        if len(source) != len(destination):
            raise ValueError(f'Unequal join key lengths: {rid}')
        match = relationship['match']
        if match == 'decimal_string_to_integer':
            compatible = list(map(_kind, source)) == ['string'] and list(map(_kind, destination)) == ['integer']
        elif match in ('equal', 'shared_list_value'):
            compatible = list(map(_kind, source)) == list(map(_kind, destination))
        else:
            raise ValueError(f'Unknown match: {rid}')
        if not compatible:
            raise ValueError(f'Incompatible join types: {rid}')
    recipe_ids = set()
    for recipe in schema['recipes']:
        if recipe['id'] in recipe_ids:
            raise ValueError(f'Duplicate recipe: {recipe["id"]}')
        recipe_ids.add(recipe['id'])
        if set(recipe['requires']) - tables.keys() or set(recipe['relationships']) - ids:
            raise ValueError(f'Unknown recipe dependency: {recipe["id"]}')
        if recipe['dialect'] != 'duckdb' or not recipe['result_row']:
            raise ValueError(f'Invalid recipe description: {recipe["id"]}')
        if recipe['sql'].count('?') != len(recipe['parameters']):
            raise ValueError(f'Recipe parameter count: {recipe["id"]}')
    return schema


def _pin_upstream(relations, digests):
    """Name the pinned generation file; an unpinned family has no URL to invent."""
    for relation in relations:
        digest = (digests or {}).get(relation['family'])
        relation['available'] = digest is not None
        if digest is not None:
            relation['generation'] = digest
            relation['path'] = f"generations/{relation['family']}/{digest}/{relation['table']}.parquet"


def build_schema(available=None, *, registry=None, entity_digests=None):
    """Add release-specific availability without inventing absent table contents."""
    schema = validate_schema(deepcopy(registry) if registry is not None else json.loads(REGISTRY.read_text()))
    if available is None:
        return schema
    _pin_upstream(schema.get('upstream_relations', ()), entity_digests)
    available = {name.removesuffix('.parquet') for name in available}
    for table in schema['files']:
        table['available'] = table['name'].removesuffix('.parquet') in available
    for relationship in schema['relationships']:
        required = {relationship['source']['table']}
        if 'table' in relationship['target']:
            required.add(relationship['target']['table'])
        relationship['missing_tables'] = sorted(required - available)
        relationship['available'] = not relationship['missing_tables']
    for recipe in schema['recipes']:
        recipe['missing_tables'] = sorted(set(recipe['requires']) - available)
        recipe['available'] = not recipe['missing_tables']
    return schema


# Footer chunk sizes measure encoded data before compression. A row cap alone
# cannot bound a group containing long text or lists with many children.
MAX_RELEASE_ROW_GROUP_BYTES = 16 << 20
MAX_RELEASE_FOOTER_BYTES = 512 << 10
# A repeated value can encode to only a few bits while expanding to a JS
# array element. Count physical positions across repeated leaves as well.
MAX_REPEATED_VALUES_PER_GROUP = 1 << 20
# Arrow can omit a column index when a page's text bounds exceed its
# statistics size limit. Offset indexes still support seeking on these leaves.
LARGE_TEXT_LEAVES = {('detail', 'selected_text')}


def validate_parquet_fields(schema, paths, *, expected_rows=None):
    """Check key types, row counts and physical layout from the final footers."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    declarations = {f['name'].removesuffix('.parquet'): f for f in schema['files']}
    for path in paths:
        name = path.stem
        table = declarations[name]
        expected = field_types(table)
        required = set(table['identity']['fields'])
        required.update(field for r in schema['relationships'] for endpoint in (r['source'], r['target'])
                        if endpoint.get('table') == name for field in endpoint['fields'])
        actual = {}

        def visit(field, kind):
            if pa.types.is_dictionary(kind):
                kind = kind.value_type
            if pa.types.is_string(kind) or pa.types.is_large_string(kind):
                actual[field] = 'string'
            elif pa.types.is_integer(kind):
                actual[field] = 'integer'
            elif pa.types.is_fixed_size_binary(kind):
                actual[field] = f'fixed[{kind.byte_width}]'
            if pa.types.is_list(kind) or pa.types.is_large_list(kind):
                visit(field + '[]', kind.value_type)
            elif pa.types.is_struct(kind):
                for child in kind:
                    visit(field + '.' + child.name, child.type)

        parquet = pq.ParquetFile(path)
        if expected_rows is not None and parquet.metadata.num_rows != expected_rows[path.name]:
            raise ValueError(f'{path.name} encoded row count differs from its native export')
        for field in parquet.schema_arrow:
            visit(field.name, field.type)
        for column in table.get('virtual_columns', []):
            actual[column['name']] = _kind(column['type'])
        for field in sorted(required):
            if actual.get(field) != _kind(expected[field]):
                raise ValueError(f'Published key/reference type differs: {name}.{field}: {actual.get(field)} != {expected[field]}')
        if parquet.metadata.serialized_size >= MAX_RELEASE_FOOTER_BYTES:
            raise ValueError(f'{path.name} footer uses {parquet.metadata.serialized_size} bytes '
                             f'(limit below {MAX_RELEASE_FOOTER_BYTES})')
        repeated = {i for i in range(parquet.metadata.num_columns) if parquet.schema.column(i).max_repetition_level}
        for index in range(parquet.metadata.num_row_groups):
            group = parquet.metadata.row_group(index)
            size = group.total_byte_size
            if size > MAX_RELEASE_ROW_GROUP_BYTES:
                raise ValueError(f'{path.name} row group {index} uses {size} uncompressed bytes '
                                 f'(limit {MAX_RELEASE_ROW_GROUP_BYTES})')
            repeated_values = 0
            for leaf in range(group.num_columns):
                column = group.column(leaf)
                if leaf in repeated:
                    repeated_values += column.num_values
                if not column.has_offset_index:
                    raise ValueError(f'{path.name} row group {index} lacks an offset index for {column.path_in_schema}')
                if not column.has_column_index and (name, column.path_in_schema) not in LARGE_TEXT_LEAVES:
                    raise ValueError(f'{path.name} row group {index} lacks a column index for {column.path_in_schema}')
            if repeated_values > MAX_REPEATED_VALUES_PER_GROUP:
                raise ValueError(f'{path.name} row group {index} contains {repeated_values} repeated leaf positions '
                                 f'(limit {MAX_REPEATED_VALUES_PER_GROUP})')


def publication_checks(schema, auxiliary, published=None, *, keyed_documents=True, ordered_keys=None, input_names=None):
    """Check required columns, new entity keys and nested references in the native job.

    Core row positions, source/recovery ordinals, distinct lookup pairs and link
    keys already have one construction/validation owner in archive_format._core.
    Existing materialized export relations are reused, not exported files.

    The pinned native export sorts its order_by keys and rejects equal adjacent
    keys within and across batches before completing the file. When that exact
    order is the declared primary key, reuse this existing uniqueness owner;
    required-column checks still reject null keys. Other identities retain the
    grouped check. Only the actual output specifications may supply ordered_keys.

    A unique detail ``link_key`` follows from the model's same-body edge (data
    model 7.5). A converted legacy catalog has no such edge: its documents can
    share a saved body, the declared ``f0_shared_body_link`` loss, so it passes
    ``keyed_documents=False``.

    Every declared non-null column of every published file is counted in the
    relation that writes it, in the job that writes it, so a NULL refuses before
    the manifest exists. A published file whose required columns have no export
    relation is refused here rather than skipped. This cannot see empty strings
    or placeholder values, wrong in-domain values, NULLs nested inside list or
    struct elements, or NULLs in lake inputs that the model drops before export.
    """
    from viewer_publication.archive_format import CORE_RELATIONS
    checks = ['''(SELECT count(*) FROM details d WHERE d.link_key IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM links l WHERE l.link_key=d.link_key)) AS missing_primary_link''']
    if keyed_documents:
        checks.append('''(SELECT count(*) FROM (SELECT link_key FROM details WHERE link_key IS NOT NULL
        GROUP BY link_key HAVING count(*)>1)) AS duplicate_document_key''')
    required_counts = []
    published = None if published is None else {name.removesuffix('.parquet') for name in published}
    for table in schema['files']:
        name = table['name'].removesuffix('.parquet')
        relation = CORE_RELATIONS.get(name) or (f'{name}_export' if name in auxiliary else None)
        required = [column['name'] for column in table['columns'] if column['nullable'] is False]
        if relation is None:
            if required and published is not None and name in published:
                raise ValueError(f'Declared non-null column has no export relation: {name}.{required[0]}')
            continue
        if required:
            # One aggregate returns every required-column count, including zero
            # for an empty export. Scalar subqueries would rescan it per column.
            required_counts.append('SELECT ' + ','.join(
                f'count(*) FILTER (WHERE "{column}" IS NULL) AS null_{name}_{column}'
                for column in required) + f' FROM {relation}')
            checks.extend(f'null_{name}_{column}' for column in required)
    for table in schema['files']:
        name = table['name'].removesuffix('.parquet')
        if name not in auxiliary or name == 'url_state':
            continue  # url_state already has its own native uniqueness diagnostic.
        if (ordered_keys or {}).get(name) == table['identity']['fields']:
            # Every export must have succeeded before a manifest can be written.
            # Re-grouping ten million ballots would repeat the native writer's guarantee.
            checks.append(f'cast(0 AS BIGINT) AS invalid_{name}_key')
            continue
        fields = ','.join('"' + field + '"' for field in table['identity']['fields'])
        nulls = ' OR '.join('"' + field + '" IS NULL' for field in table['identity']['fields'])
        checks.append(f'(SELECT count(*) FROM (SELECT {fields} FROM {name}_export GROUP BY {fields} HAVING count(*)>1 OR {nulls})) AS invalid_{name}_key')
    if 'meetings' in auxiliary:
        checks.append('''(SELECT count(*) FROM (SELECT unnest(meeting_keys) AS key FROM ordered) refs
            WHERE key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM meetings_export m WHERE m.event_id=try_cast(refs.key AS BIGINT))) AS missing_document_meeting''')
        checks.append('''(SELECT count(*) FROM (SELECT unnest(transcripts) AS item FROM meetings_export) refs
            WHERE item['list_row'] IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ordered o WHERE o.list_row=refs.item['list_row'])) AS missing_transcript_document''')
    if 'recording_matches' in auxiliary:
        checks.append("""(SELECT count(*) FROM videos_export v RIGHT ANTI JOIN recording_matches_export m
            ON v.video_key=m.video_key WHERE m.video_key IS NOT NULL) AS missing_match_video""")
        if 'recordings' in auxiliary:
            checks.append("""(SELECT count(*) FROM recording_matches_export m LEFT JOIN recordings_export r
                ON m.recording_key=r.video_key WHERE m.recording_key IS NOT NULL AND
                (r.video_key IS NULL OR m.video_key IS NOT NULL OR starts_with(m.recording_key,'youtube:')))
                AS invalid_match_recording""")
    if 'recordings' in auxiliary and 'videos' in auxiliary:
        checks.append("""(SELECT count(*) FROM videos_export v RIGHT ANTI JOIN recordings_export r
            ON v.video_key=r.video_key WHERE starts_with(r.video_key,'youtube:')) AS missing_recording_video""")
    if 'historical_recording_matches' in auxiliary:
        checks.append("""(SELECT count(*) FROM historical_recording_matches_export h LEFT ANTI JOIN details d
            ON h.package_id=d.package_id) AS missing_historical_match_document""")
    if 'retired_links' in auxiliary:
        # Data model §8.2, Retired keys: a ledger key is never also published, and
        # every redirect lands on a published key.
        checks.append('''(SELECT count(*) FROM retired_links_export r
            WHERE EXISTS (SELECT 1 FROM links l WHERE l.link_key=r.link_key)) AS retired_key_still_published''')
        checks.append('''(SELECT count(*) FROM retired_links_export r WHERE r.successor_key IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM links l WHERE l.link_key=r.successor_key)) AS missing_retired_successor''')
    if 'witnesses' in auxiliary:
        checks.append('''(SELECT count(*) FROM (SELECT unnest(witness_keys) AS key FROM ordered) refs
            WHERE key IS NOT NULL AND NOT EXISTS (SELECT 1 FROM witnesses_export w WHERE w.witness_key=refs.key)) AS missing_document_witness''')
    if 'witnesses' in auxiliary and 'witness_key_map' in auxiliary:
        # An earlier key is never also published, every key it resolves to is, and the status says which
        # columns are set (ct-kb4w). One pass over each export: every key a map row names, published
        # exactly when it is not the row's old key.
        checks.append('''(SELECT count(*) FROM witnesses_export w RIGHT JOIN (SELECT m.old_key,unnest(array_concat(make_array(m.old_key),
                CASE WHEN m.witness_key IS NULL THEN m.candidate_keys ELSE array_append(m.candidate_keys,m.witness_key) END)) AS key
            FROM witness_key_map_export m) refs ON w.witness_key=refs.key
            WHERE (refs.key=refs.old_key)=(w.witness_key IS NOT NULL)) AS misplaced_witness_key_map_key''')
        checks.append('''(SELECT count(*) FROM witness_key_map_export
            WHERE (status='unambiguous') <> (witness_key IS NOT NULL) OR (status='unresolved') <> (basis IS NULL)
            OR (status='ambiguous') <> (coalesce(cardinality(candidate_keys),0)>1)
            OR status NOT IN ('unambiguous','ambiguous','unresolved')) AS inconsistent_witness_key_map''')
        if input_names and 'prior_witnesses' in input_names:
            prior_wk_sql = 'SELECT witness_key AS wk FROM prior_witnesses WHERE witness_key IS NOT NULL'
            if 'base_witness_key_map' in input_names:
                prior_wk_sql += ' UNION SELECT old_key AS wk FROM base_witness_key_map WHERE old_key IS NOT NULL'
            checks.append(f'''(SELECT count(*) FROM witness_key_map_export m RIGHT ANTI JOIN (
                witnesses_export w RIGHT ANTI JOIN ({prior_wk_sql}) pw ON w.witness_key=pw.wk
            ) ON m.old_key=pw.wk) AS lost_witness_keys''')
    if 'people' in auxiliary and 'witnesses' in auxiliary:
        if input_names and 'person_decisions' in input_names:
            from viewer_publication.person_decisions import mismatched_reviewed_sources_sql, unqualified_batch_sql
            review_check=mismatched_reviewed_sources_sql('prior_witnesses' in input_names)
            checks.append(f'({review_check}) AS mismatched_reviewed_person_sources')
            checks.append(f'({unqualified_batch_sql()}) AS unqualified_reviewed_person_assignments')
        checks.append('''(SELECT count(*) FROM people_export p RIGHT ANTI JOIN witnesses_export w ON p.person_key=w.person_key
            WHERE w.person_key IS NOT NULL) AS missing_witness_person''')
        checks.append('''(SELECT count(*) FROM witnesses_export w RIGHT ANTI JOIN (
            SELECT unnest(witness_keys) AS wk FROM people_export WHERE witness_keys IS NOT NULL
        ) pk ON w.witness_key=pk.wk WHERE pk.wk IS NOT NULL) AS missing_person_witness''')
    if 'people' in auxiliary and 'members' in auxiliary:
        checks.append('''(SELECT count(*) FROM members_export m RIGHT ANTI JOIN people_export p ON m.bioguide_id=p.bioguide_id
            WHERE p.bioguide_id IS NOT NULL) AS missing_person_member''')
    if 'people' in auxiliary and 'person_aliases' in auxiliary:
        checks.append('''(SELECT count(*) FROM people_export p RIGHT JOIN (SELECT a.old_person_key,unnest(array_concat(make_array(a.old_person_key),
                CASE WHEN a.person_key IS NULL THEN a.candidate_keys ELSE array_append(a.candidate_keys,a.person_key) END)) AS key
            FROM person_aliases_export a) refs ON p.person_key=refs.key
            WHERE (refs.key=refs.old_person_key)=(p.person_key IS NOT NULL)) AS misplaced_person_alias_key''')
        checks.append('''(SELECT count(*) FROM person_aliases_export
            WHERE (status='unambiguous') <> (person_key IS NOT NULL)
            OR (status='unresolved') <> (kind IS NULL)
            OR (status='ambiguous') <> (coalesce(cardinality(candidate_keys),0)>1)
            OR status NOT IN ('unambiguous','ambiguous','unresolved')) AS inconsistent_person_aliases''')
        if input_names and 'prior_people' in input_names:
            prior_pk_sql = 'SELECT person_key AS pk FROM prior_people WHERE person_key IS NOT NULL'
            if 'base_person_aliases' in input_names:
                prior_pk_sql += ' UNION SELECT old_person_key AS pk FROM base_person_aliases WHERE old_person_key IS NOT NULL'
            checks.append(f'''(SELECT count(*) FROM person_aliases_export a RIGHT ANTI JOIN (
                people_export p RIGHT ANTI JOIN ({prior_pk_sql}) pp ON p.person_key=pp.pk
            ) ON a.old_person_key=pp.pk) AS lost_person_keys''')
    if 'organizations' in auxiliary and 'witness_organizations' in auxiliary:
        checks.append('''(SELECT count(*) FROM organizations_export o RIGHT ANTI JOIN witness_organizations_export w
            ON o.org_id=w.org_id WHERE w.org_id IS NOT NULL) AS missing_witness_org_id''')
    if 'organizations' in auxiliary and 'organization_ids' in auxiliary:
        checks.append('''(SELECT count(*) FROM organizations_export o RIGHT ANTI JOIN organization_ids_export oi
            ON o.org_id=oi.org_id WHERE oi.org_id IS NOT NULL) AS missing_org_id_target''')
    if 'organizations' in auxiliary and 'organization_redirects' in auxiliary:
        checks.append('''(SELECT count(*) FROM organizations_export o RIGHT ANTI JOIN organization_redirects_export r
            ON o.org_id=r.org_id WHERE r.org_id IS NOT NULL) AS missing_redirect_target_org_id''')
        checks.append('''(SELECT count(*) FROM organizations_export o JOIN organization_redirects_export r
            ON o.org_id=r.old_org_id WHERE r.event<>'restored') AS non_one_hop_org_redirect''')
        if input_names and 'prior_organizations' in input_names:
            prior_ok_sql = 'SELECT org_id AS oid FROM prior_organizations WHERE org_id IS NOT NULL'
            if 'prior_organization_redirects' in input_names:
                prior_ok_sql += ' UNION SELECT old_org_id AS oid FROM prior_organization_redirects WHERE old_org_id IS NOT NULL'
            checks.append(f'''(SELECT count(*) FROM organization_redirects_export r RIGHT ANTI JOIN (
                organizations_export o RIGHT ANTI JOIN ({prior_ok_sql}) po ON o.org_id=po.oid
            ) ON r.old_org_id=po.oid) AS lost_org_keys''')
    counts = ' CROSS JOIN '.join(f'({sql}) required_{i}' for i, sql in enumerate(required_counts))
    sql = 'SELECT ' + ',\n'.join(checks) + (' FROM ' + counts if counts else '')
    return [dict(name='relationship_invariants', sql=sql)] if checks else []


def render_reference(schema):
    lines = ['# Published Congress data: keys and relationships', '',
        '<!-- Generated from model/registries/release-schema.json; do not edit. -->', '',
        'Regenerate with `.venv/bin/python -m viewer_publication.archive_schema`; use `--check` to detect drift.', '',
        'What changed between releases, including retired link keys and identifier changes, is in [release notes](releases/README.md).', '',
        'The producer publishes this metadata in each immutable release’s `schema.json`. The core archive schema remains version 1; relationship metadata has its own version 1. Older releases can lack this metadata. Availability describes tables actually published, not whether a reference resolves or whether external files can be fetched.', '',
        'Paths use `[]` for list elements. Cardinality describes the relationship across source and target rows, including all list elements. Nullable references can be absent. `unresolved_allowed` means that bounded or incomplete source coverage can leave an identifier without a local row. A null is unknown; an absent table is unavailable; a published empty table has zero rows.', '',
        'SQL examples use DuckDB and positional `?` parameters. They are guidance, never executed during discovery. Add `list_row` from zero-based physical position to list/detail, including shard offsets. Predicates such as `list_contains` preserve document grain; unnest only needed lists, and deduplicate before counting across multiple relationships.', '']
    for table in schema['files']:
        name = table['name'].removesuffix('.parquet')
        identity = table['identity']
        lines += [f'## `{name}` — {table["purpose"]}', '']
        if table.get('description'):
            lines += [table['description'], '']
        lines += [table['row_meaning'] + '.', '',
            f'Identity: `{", ".join(identity["fields"])}` ({identity["kind"]}; {identity["scope"]}).', '']
        if identity.get('note'):
            lines += [identity['note'], '']
        for gap in table['gaps']:
            lines += ['Coverage: ' + gap + '.', '']
        lines += ['| Field | Published type | Nullable | Meaning |', '| --- | --- | --- | --- |']
        for col in table['columns']:
            lines.append(f'| `{col["name"]}` | `{col["type"]}` | {"yes" if col["nullable"] else "no"} | {col["meaning"]} |')
        lines += ['', 'Nullability: ' + table['nullability'] + ' A required column is refused at write time.', '']
        for path, note in table.get('notes', {}).items():
            lines += [f'- `{path}`: {note}']
        for path, sets in table.get('synonyms', {}).items():
            lines += [f'- `{path}` synonyms: ' + '; '.join(' = '.join(f'`{word}`' for word in words) for words in sets) + '.']
        lines.append('')
        for direction in ('source', 'target'):
            selected = [r['id'] for r in schema['relationships'] if r[direction].get('table') == name]
            lines += [('Outgoing' if direction == 'source' else 'Incoming') + ': ' + (', '.join(f'`{x}`' for x in selected) or 'none') + '.', '']
    lines += ['## Relationships', '']
    for r in schema['relationships']:
        source, target = r['source'], r['target']
        dest = f'`{target["table"]}.{", ".join(target["fields"])}`' if 'table' in target else target['external']
        lines += [f'### `{r["id"]}`', '', f'`{source["table"]}.{", ".join(source["fields"])}` → {dest}. {r["meaning"]}', '',
            f'{r["cardinality"]}; match: `{r["match"]}`; nullable: {str(r["nullable"]).lower()}; resolution: `{r["resolution"]}`. Scope: {r["scope"]}.', '']
    lines += ['## Pinned upstream relations', '',
        'These are upstream source relations. A release names a relation\u2019s generation and path only when it states that family\u2019s digest. Locally published detail tables are listed above; a source pin alone does not make its rows locally queryable.', '',
        '| Relation | Family and table | Keys | Local joins | Row | Limits |', '| --- | --- | --- | --- | --- | --- |']
    for u in schema.get('upstream_relations', ()):
        joins = ', '.join(f'`{j["table"]}.{j["field"]}`' for j in u['joins']) or 'none'
        lines.append(f'| `{u["id"]}` | `{u["family"]}/{u["table"]}` | `{", ".join(u["key_columns"])}` | {joins} | {u["row_meaning"]} | {u["limits"]} |')
    lines.append('')
    lines += ['## Query recipes (DuckDB)', '']
    for recipe in schema['recipes']:
        lines += [f'### `{recipe["id"]}` — {recipe["title"]}', '',
            'Requires: ' + ', '.join(f'`{t}`' for t in recipe['requires']) + '.', '',
            'Result: ' + recipe['result_row'] + '.', '',
            'Parameters, in order: ' + ', '.join(f'`{p["name"]}` (example `{p["example"]}`)' for p in recipe['parameters']) + '.', '',
            '```sql', recipe['sql'], '```', '']
        lines += [note + '\n' for note in recipe['notes']]
    return '\n'.join(lines).rstrip() + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    generated = render_reference(build_schema())
    if args.check:
        if not REFERENCE.exists() or REFERENCE.read_text() != generated:
            parser.exit(1, f'{REFERENCE} differs; regenerate with python -m viewer_publication.archive_schema\n')
    else:
        REFERENCE.write_text(generated)


if __name__ == '__main__':
    main()

-- Apply active, record-SHA-pinned declarative overrides over selected_appearance_records_raw.
-- Emits selected_appearance_records with identical row columns and array element types so all
-- downstream consumers (appearance_people, person_given_tokens, appearance_occurrences) stay
-- aligned on (record_sha_hex, source, ordinal) without edits.
-- Held entries (status='held_pending_identity_review') are ignored here and never redirect
-- existing public profiles.
-- For patch_fields, non-null scalar fields overwrite base values while null leaves base intact;
-- a non-empty document_links list replaces base links, and an empty list preserves base links
-- (use replace_rows to explicitly clear fields or document_links).
-- When an active override splits a base row (replace_rows with >1 row) or suppresses a row,
-- display_order is renumbered sequentially by (base_ordinal, part_ordinal) across the record so
-- split parts stay contiguous and ordered ahead of subsequent untouched witnesses.
WITH active_overrides AS (
 SELECT override_id,source,record_sha,base_locator,action,rows
 FROM appearance_overrides
 WHERE status='active'
), affected_keys AS (
 SELECT DISTINCT source,record_sha AS record_sha_hex
 FROM active_overrides
), expanded_base AS (
 SELECT
  r.record_sha_hex,r.source,
  unnest(r.appearances) AS a,
  unnest(range(0,cast(array_length(r.appearances) AS BIGINT))) AS base_ordinal
 FROM affected_keys k
 JOIN selected_appearance_records_raw r
  ON r.source=k.source AND r.record_sha_hex=k.record_sha_hex
 WHERE r.status='completed' AND r.appearances IS NOT NULL AND coalesce(array_length(r.appearances),0)>0
), keyed_base AS (
 SELECT
  record_sha_hex,source,base_ordinal,
  coalesce(nullif(trim(a['source_locator']),''),source||':witness['||cast(base_ordinal+1 AS VARCHAR)||']') AS locator,
  a
 FROM expanded_base
), matched_base AS (
 SELECT
  b.record_sha_hex,b.source,b.base_ordinal,b.locator,b.a,
  ov.action,ov.rows
 FROM active_overrides ov
 RIGHT JOIN keyed_base b
  ON b.source=ov.source AND b.record_sha_hex=ov.record_sha AND b.locator=ov.base_locator
), renumber_keys AS (
 SELECT DISTINCT record_sha_hex,source
 FROM matched_base
 WHERE action='suppress'
  OR (action='replace_rows' AND coalesce(array_length(rows),0)>1)
), unchanged_affected AS (
 SELECT record_sha_hex,source,base_ordinal,cast(0 AS BIGINT) AS part_ordinal,
  locator AS source_locator,
  a['name_key'] AS name_key,
  a['name'] AS name,
  a['honorific'] AS honorific,
  a['given'] AS given,
  a['middle'] AS middle,
  a['family'] AS family,
  a['suffix'] AS suffix,
  a['position'] AS position,
  a['organization'] AS organization,
  a['on_behalf_of'] AS on_behalf_of,
  a['location'] AS location,
  a['panel'] AS panel,
  cast(a['panel_order'] AS INT) AS panel_order,
  cast(a['display_order'] AS INT) AS display_order,
  a['witness_type'] AS witness_type,
  a['testified'] AS testified,
  a['bioguide_id'] AS bioguide_id,
  coalesce(a['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_links,
  a['rank'] AS rank,
  a['credentials'] AS credentials
 FROM matched_base
 WHERE action IS NULL
), patched_affected AS (
 SELECT record_sha_hex,source,base_ordinal,cast(0 AS BIGINT) AS part_ordinal,
  coalesce(nullif(trim(ov_row['source_locator']),''),locator) AS source_locator,
  coalesce(ov_row['name_key'],a['name_key']) AS name_key,
  coalesce(ov_row['name'],a['name']) AS name,
  coalesce(ov_row['honorific'],a['honorific']) AS honorific,
  coalesce(ov_row['given'],a['given']) AS given,
  coalesce(ov_row['middle'],a['middle']) AS middle,
  coalesce(ov_row['family'],a['family']) AS family,
  coalesce(ov_row['suffix'],a['suffix']) AS suffix,
  coalesce(ov_row['position'],a['position']) AS position,
  coalesce(ov_row['organization'],a['organization']) AS organization,
  coalesce(ov_row['on_behalf_of'],a['on_behalf_of']) AS on_behalf_of,
  coalesce(ov_row['location'],a['location']) AS location,
  coalesce(ov_row['panel'],a['panel']) AS panel,
  cast(coalesce(ov_row['panel_order'],a['panel_order']) AS INT) AS panel_order,
  cast(coalesce(ov_row['display_order'],a['display_order']) AS INT) AS display_order,
  coalesce(ov_row['witness_type'],a['witness_type']) AS witness_type,
  coalesce(ov_row['testified'],a['testified']) AS testified,
  coalesce(ov_row['bioguide_id'],a['bioguide_id']) AS bioguide_id,
  CASE WHEN coalesce(array_length(ov_row['document_links']),0)>0 THEN ov_row['document_links'] ELSE coalesce(a['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) END AS document_links,
  coalesce(ov_row['rank'],a['rank']) AS rank,
  coalesce(ov_row['credentials'],a['credentials']) AS credentials
 FROM (
  SELECT record_sha_hex,source,base_ordinal,locator,a,unnest(rows) AS ov_row
  FROM matched_base
  WHERE action='patch_fields' AND rows IS NOT NULL AND coalesce(array_length(rows),0)>0
 )
), replaced_affected AS (
 SELECT record_sha_hex,source,base_ordinal,part_ordinal,
  ov_row['source_locator'] AS source_locator,
  ov_row['name_key'] AS name_key,
  ov_row['name'] AS name,
  ov_row['honorific'] AS honorific,
  ov_row['given'] AS given,
  ov_row['middle'] AS middle,
  ov_row['family'] AS family,
  ov_row['suffix'] AS suffix,
  ov_row['position'] AS position,
  ov_row['organization'] AS organization,
  ov_row['on_behalf_of'] AS on_behalf_of,
  ov_row['location'] AS location,
  ov_row['panel'] AS panel,
  cast(ov_row['panel_order'] AS INT) AS panel_order,
  cast(ov_row['display_order'] AS INT) AS display_order,
  ov_row['witness_type'] AS witness_type,
  ov_row['testified'] AS testified,
  ov_row['bioguide_id'] AS bioguide_id,
  coalesce(ov_row['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_links,
  ov_row['rank'] AS rank,
  ov_row['credentials'] AS credentials
 FROM (
  SELECT record_sha_hex,source,base_ordinal,
   unnest(rows) AS ov_row,
   unnest(range(0,cast(array_length(rows) AS BIGINT))) AS part_ordinal
  FROM matched_base
  WHERE action='replace_rows' AND rows IS NOT NULL AND coalesce(array_length(rows),0)>0
 )
), combined_affected AS (
 SELECT * FROM unchanged_affected
 UNION ALL
 SELECT * FROM patched_affected
 UNION ALL
 SELECT * FROM replaced_affected
), ordered_affected AS (
 SELECT
  c.record_sha_hex,c.source,c.base_ordinal,c.part_ordinal,
  named_struct(
    'source_locator',c.source_locator,
    'name_key',c.name_key,
    'name',c.name,
    'honorific',c.honorific,
    'given',c.given,
    'middle',c.middle,
    'family',c.family,
    'suffix',c.suffix,
    'position',c.position,
    'organization',c.organization,
    'on_behalf_of',c.on_behalf_of,
    'location',c.location,
    'panel',c.panel,
    'panel_order',c.panel_order,
    'display_order',CASE WHEN rk.record_sha_hex IS NOT NULL
      THEN cast(row_number() OVER (PARTITION BY c.record_sha_hex,c.source ORDER BY c.base_ordinal ASC,c.part_ordinal ASC) AS INT)
      ELSE c.display_order END,
    'witness_type',c.witness_type,
    'testified',c.testified,
    'bioguide_id',c.bioguide_id,
    'document_links',c.document_links,
    'rank',c.rank,
    'credentials',c.credentials
  ) AS a
 FROM renumber_keys rk
 RIGHT JOIN combined_affected c
  ON rk.source=c.source AND rk.record_sha_hex=c.record_sha_hex
), rebuilt_arrays AS (
 SELECT record_sha_hex,source,
  array_agg(a ORDER BY base_ordinal ASC,part_ordinal ASC) AS appearances
 FROM ordered_affected
 GROUP BY record_sha_hex,source
), affected_results AS (
 SELECT k.record_sha_hex,k.source,
  coalesce(ra.appearances,array_slice(make_array(named_struct(
   'source_locator',cast(NULL AS VARCHAR),
   'name_key',cast(NULL AS VARCHAR),
   'name',cast(NULL AS VARCHAR),
   'honorific',cast(NULL AS VARCHAR),
   'given',cast(NULL AS VARCHAR),
   'middle',cast(NULL AS VARCHAR),
   'family',cast(NULL AS VARCHAR),
   'suffix',cast(NULL AS VARCHAR),
   'position',cast(NULL AS VARCHAR),
   'organization',cast(NULL AS VARCHAR),
   'on_behalf_of',cast(NULL AS VARCHAR),
   'location',cast(NULL AS VARCHAR),
   'panel',cast(NULL AS VARCHAR),
   'panel_order',cast(NULL AS INT),
   'display_order',cast(NULL AS INT),
   'witness_type',cast(NULL AS VARCHAR),
   'testified',cast(NULL AS BOOLEAN),
   'bioguide_id',cast(NULL AS VARCHAR),
   'document_links',arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)'),
   'rank',cast(NULL AS VARCHAR),
   'credentials',cast(NULL AS VARCHAR)
  )),1,0)) AS appearances
 FROM rebuilt_arrays ra
 RIGHT JOIN affected_keys k ON k.source=ra.source AND k.record_sha_hex=ra.record_sha_hex
)
SELECT
 r.* EXCLUDE(appearances,collection_state),
 CASE
  WHEN ar.record_sha_hex IS NULL THEN r.collection_state
  WHEN coalesce(array_length(ar.appearances),0)=0 AND r.collection_state='present' THEN 'empty'
  WHEN coalesce(array_length(ar.appearances),0)>0 AND r.collection_state='empty' THEN 'present'
  ELSE r.collection_state
 END AS collection_state,
 coalesce(ar.appearances,r.appearances) AS appearances
FROM affected_results ar
RIGHT JOIN selected_appearance_records_raw r
 ON r.status='completed' AND r.source=ar.source AND r.record_sha_hex=ar.record_sha_hex

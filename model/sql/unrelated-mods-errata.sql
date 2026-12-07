-- A GovInfo package can be reused for an errata notice about another hearing.
-- Keep the source record. Exclude its body from hearing metadata only when
-- every titled hearing under that ID names a different sitting and committee.
WITH observations AS (
 SELECT trim(package_id) AS package_id,record_sha_hex,held_dates,committees,
  regexp_like(trim(title),'(?i)^\[?errata(?:\]|:|\s|$)') AS is_errata
 FROM selected_appearance_records
 WHERE source='mods' AND status='completed' AND starts_with(trim(package_id),'CHRG-')
  AND nullif(trim(title),'') IS NOT NULL
)
SELECT e.record_sha_hex
FROM observations e JOIN observations h ON h.package_id=e.package_id
WHERE e.is_errata AND NOT h.is_errata
GROUP BY e.record_sha_hex
HAVING bool_and(coalesce(cardinality(e.held_dates)>0 AND cardinality(h.held_dates)>0
 AND cardinality(array_intersect(e.held_dates,h.held_dates))=0
 AND cardinality(e.committees)>0 AND cardinality(h.committees)>0
 AND cardinality(array_intersect(e.committees,h.committees))=0,false))

-- Single declared `<link rel="canonical">` URL per Senate page body from html_metadata readings (hpc-q8aj).
-- Builds the small Senate body set first so selected_readings streams on the probe side.
WITH matched AS (
 SELECT sc.record_sha_hex,unnest(r.fields) AS f
 FROM (SELECT DISTINCT record_sha_hex,sha256 FROM senate_page_records) sc
 JOIN selected_readings r ON r.body_sha=sc.sha256
 WHERE r.parser='html_metadata' AND r.status='completed'
), canonical_values AS (
 SELECT DISTINCT record_sha_hex,trim(f['value']) AS canonical_url
 FROM matched
 WHERE starts_with(f['field'],'fact:declared_url /head_links/')
  AND trim(coalesce(f['value'],''))<>''
)
SELECT record_sha_hex,min(canonical_url) AS canonical_url
FROM canonical_values
GROUP BY record_sha_hex
HAVING count(*)=1

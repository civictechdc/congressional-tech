WITH source_matches AS (
SELECT m.component,w.witness_key,0 AS priority
FROM document_members m
JOIN copy_url_keys ck ON m.source_id=ck.source_id
JOIN document_witness_url_keys w ON ck.url_key=w.url_key
UNION ALL
SELECT r.component,w.witness_key,0 AS priority
FROM saved_recoveries r
JOIN recovery_original_keys rk ON r.id=rk.recovery_id
JOIN document_witness_url_keys w ON rk.url_key=w.url_key
UNION ALL
SELECT component,witness_key,0 AS priority FROM banking_statement_document_matches
UNION ALL
-- A vetted Banking hearing page supplies its own roster as well as links
-- to statements. Require the exact source bytes and address so a different
-- capture of the same URL cannot inherit this occurrence. If the selected
-- occurrence uses an alias, use the hearing address from its body/event link.
SELECT m.component,w.witness_key,0 AS priority
FROM (
 SELECT a.witness_key,a.record_sha_hex,
  coalesce(CASE WHEN regexp_like(a.page_url,'(?i)^https?://(?:www[.])?banking[.]senate[.]gov/hearings/')
   THEN a.page_url END,l.banking_hearing_url) AS hearing_url
 FROM appearance_records_resolved a
 LEFT JOIN senate_page_meeting_links l ON l.record_sha_hex=a.record_sha_hex AND l.event_id=a.event_id
 WHERE a.source='senate_page' AND a.event_id IS NOT NULL
  AND regexp_like(a.page_url,'(?i)^https?://(?:www[.])?banking[.]senate[.]gov/')
) w
JOIN source_files sf ON sf.body_sha=w.record_sha_hex AND sf.source_url=w.hearing_url
JOIN document_members m ON m.source_id=sf.source_id
UNION ALL
-- A reviewed House roster explicitly links the exact PDF to this witness
-- occurrence. Prefer a direct link from the ingested roster if it arrives.
-- A reviewed substitution establishes the author even if the Clerk later
-- associates the file with the substitute on the roster.
SELECT m.component,min(w.witness_key) AS witness_key,
 min(CASE WHEN a.speaker_record_sha IS NOT NULL THEN -1 ELSE 1 END) AS priority
FROM document_witness_attributions a
JOIN source_files sf ON sf.body_sha=a.body_sha AND sf.source_url=a.url
JOIN document_members m ON m.source_id=sf.source_id
JOIN appearance_records_resolved w ON w.event_id=a.event_id AND w.source=a.source
 AND w.record_sha_hex=a.record_sha AND w.source_locator=a.source_locator
 AND w.occasion='meeting:'||cast(a.event_id AS VARCHAR)
GROUP BY m.component
HAVING min(w.witness_key)=max(w.witness_key)
), preferred_matches AS (
 SELECT *,first_value(priority) OVER(PARTITION BY component ORDER BY priority
  ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS preferred
 FROM source_matches
)
SELECT DISTINCT m.component,m.witness_key
FROM document_witness_chrg_components c
RIGHT ANTI JOIN (SELECT component,witness_key FROM preferred_matches WHERE priority=preferred) m
 ON c.component=m.component

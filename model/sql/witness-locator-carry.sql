-- A re-fetch can change a source digest at the same time that a parser correction
-- changes the published fields. Compare both editions under today's parser and
-- overrides. Only a complete, identical ordered roster for the same event or print
-- can carry the old locator across digests. The export still cites the new bytes.
WITH previous AS (
 SELECT DISTINCT source,occasion,coalesce(package_id,'') AS package_key,lower(encode(record_sha,'hex')) AS old_sha
 FROM prior_witnesses
 WHERE source IN ('mods','congress_gov') AND coalesce(listing_status,'listed')='listed'
), changed AS (
 SELECT p.*,s.record_sha_hex AS new_sha
 FROM previous p JOIN appearance_ranked_sources s
  ON p.source=s.source AND p.occasion=s.occasion AND p.package_key=coalesce(s.package_id,'')
 WHERE s.effective_state='present' AND p.old_sha<>s.record_sha_hex
), refreshed AS (
 SELECT c.*
 FROM changed c
 JOIN selected_appearance_records a ON a.source=c.source AND a.record_sha_hex=c.old_sha
 JOIN selected_appearance_records b ON b.source=c.source AND b.record_sha_hex=c.new_sha
 WHERE a.status='completed' AND b.status='completed'
  AND ((c.source='mods' AND a.package_id=b.package_id AND a.package_id=c.package_key AND c.package_key<>'')
    OR (c.source='congress_gov' AND a.event_id=b.event_id AND c.occasion='meeting:'||cast(a.event_id AS VARCHAR)))
  AND array_length(a.appearances)>0 AND a.appearances=b.appearances
), prior_locators AS (
 SELECT p.source,coalesce(f.new_sha,lower(encode(p.record_sha,'hex'))) AS record_sha_hex,
  p.source_locator,p.witness_key
 FROM refreshed f RIGHT JOIN prior_witnesses p
  ON f.source=p.source AND f.occasion=p.occasion AND f.package_key=coalesce(p.package_id,'')
  AND f.old_sha=lower(encode(p.record_sha,'hex')) AND coalesce(p.listing_status,'listed')='listed'
 WHERE p.witness_key IS NOT NULL
), prior_t1 AS (
 SELECT source,record_sha_hex,source_locator,min(witness_key) AS witness_key
 FROM prior_locators
 WHERE record_sha_hex IS NOT NULL AND source_locator IS NOT NULL
 GROUP BY source,record_sha_hex,source_locator
 HAVING count(*)=1
), occ_t1 AS (
 SELECT source,record_sha_hex,source_locator,min(occ_id) AS occ_id
 FROM appearance_occurrences
 GROUP BY source,record_sha_hex,source_locator
 HAVING count(*)=1
)
SELECT o.occ_id,p.witness_key,'tier1' AS carry_tier
FROM prior_t1 p
JOIN occ_t1 o ON p.source=o.source AND p.record_sha_hex=o.record_sha_hex AND p.source_locator=o.source_locator

-- A card corroborates an existing roster entry only on the linked hearing page.
-- Collapse duplicate source rows through their canonical witness before testing uniqueness.
WITH card_links AS (
 SELECT DISTINCT witness_key,name_t,unnest(directory_urls) AS url
 FROM appearance_records_resolved WHERE witness_type='directory_evidence'
), hearing_witnesses AS (
 SELECT h.page_url,h.name_t,min(coalesce(p.superseded_by,h.witness_key)) AS witness_key
 FROM appearance_records_resolved h
 JOIN (SELECT DISTINCT url,name_t FROM card_links) c ON c.url=h.page_url AND c.name_t=h.name_t
 LEFT JOIN witness_precedence p ON p.witness_key=h.witness_key
 WHERE h.source='senate_page' AND coalesce(h.witness_type,'') NOT IN
  ('directory_evidence','postponed_listing','statement_for_record','member_statement','record_material')
 GROUP BY h.page_url,h.name_t
 HAVING count(DISTINCT coalesce(p.superseded_by,h.witness_key))=1
)
SELECT c.witness_key,array_agg(named_struct('url',c.url,'witness_key',h.witness_key) ORDER BY c.url) AS directory_hearings
FROM card_links c LEFT JOIN hearing_witnesses h ON h.page_url=c.url AND h.name_t=c.name_t
GROUP BY c.witness_key

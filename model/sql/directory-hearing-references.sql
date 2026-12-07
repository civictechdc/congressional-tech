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
 HAVING min(coalesce(p.superseded_by,h.witness_key))=max(coalesce(p.superseded_by,h.witness_key))
), hearing_statements AS (
 -- A statement requires the same reviewed Member on the publisher's actual hearing page.
 -- Keep a distinct target so a statement can never stand in for a roster entry.
 SELECT h.page_url,p.person_key,min(h.witness_key) AS statement_witness_key
 FROM appearance_records_resolved h
 JOIN witness_people p ON p.witness_key=h.witness_key AND p.grouping_basis='bioguide'
 WHERE h.source='senate_page' AND h.witness_type='member_statement'
  AND NOT EXISTS (
   SELECT 1 FROM witness_precedence wp WHERE wp.witness_key=h.witness_key AND wp.superseded_by IS NOT NULL
  )
 GROUP BY h.page_url,p.person_key
 HAVING min(h.witness_key)=max(h.witness_key)
)
SELECT c.witness_key,array_agg(named_struct(
 'url',c.url,'witness_key',h.witness_key,'statement_witness_key',s.statement_witness_key
) ORDER BY c.url) AS directory_hearings
FROM card_links c
LEFT JOIN hearing_witnesses h ON h.page_url=c.url AND h.name_t=c.name_t
LEFT JOIN witness_people p ON p.witness_key=c.witness_key
LEFT JOIN hearing_statements s ON s.page_url=c.url AND s.person_key=p.person_key
GROUP BY c.witness_key

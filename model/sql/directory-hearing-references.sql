-- A card corroborates an existing roster entry only on the linked hearing page.
-- Collapse duplicate source rows through their canonical witness before testing uniqueness.
WITH card_links AS (
 SELECT DISTINCT witness_key,name_t,unnest(directory_urls) AS url
 FROM appearance_records_resolved WHERE witness_type='directory_evidence'
), hearing_witnesses AS (
 SELECT h.page_url,h.name_t,min(coalesce(p.superseded_by,h.witness_key)) AS witness_key
 FROM witness_precedence p
 RIGHT JOIN (
  SELECT c.url AS page_url,c.name_t,h.witness_key
  FROM (SELECT DISTINCT url,name_t FROM card_links) c
  JOIN appearance_records_resolved h ON c.url=h.page_url AND c.name_t=h.name_t
  WHERE h.source='senate_page' AND coalesce(h.witness_type,'') NOT IN
   ('directory_evidence','written_statement','postponed_listing','statement_for_record','member_statement','record_material')
 ) h ON p.witness_key=h.witness_key
 GROUP BY h.page_url,h.name_t
 HAVING min(coalesce(p.superseded_by,h.witness_key))=max(coalesce(p.superseded_by,h.witness_key))
), hearing_statements AS (
 -- A statement requires the same reviewed Member on the publisher's actual hearing page.
 -- Keep a distinct target so a statement can never stand in for a roster entry.
 SELECT h.page_url,h.person_key,min(h.witness_key) AS statement_witness_key
 FROM (SELECT witness_key FROM witness_precedence WHERE superseded_by IS NOT NULL) wp
 RIGHT ANTI JOIN (
  SELECT h.page_url,p.person_key,h.witness_key
  FROM appearance_records_resolved h
  JOIN witness_people p ON p.witness_key=h.witness_key AND p.grouping_basis='bioguide'
  WHERE h.source='senate_page' AND h.witness_type='member_statement'
 ) h ON wp.witness_key=h.witness_key
 GROUP BY h.page_url,h.person_key
 HAVING min(h.witness_key)=max(h.witness_key)
)
SELECT c.witness_key,array_agg(named_struct(
 'url',c.url,'witness_key',h.witness_key,'statement_witness_key',s.statement_witness_key
) ORDER BY c.url) AS directory_hearings
FROM hearing_statements s
RIGHT JOIN (
 witness_people p
 RIGHT JOIN (
  hearing_witnesses h
  RIGHT JOIN card_links c ON h.page_url=c.url AND h.name_t=c.name_t
 ) ON p.witness_key=c.witness_key
) ON s.page_url=c.url AND s.person_key=p.person_key
GROUP BY c.witness_key

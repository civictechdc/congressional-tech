-- Assign person_key and grouping_basis to eligible witness rows (ct-ha10).
-- Tier 1: Members by Bioguide ID (matched_bioguide_id or valid publisher bioguide_id).
-- Tier 2: Non-Members by exact normalized name + full normalized organization with middle-initial
-- and suffix guards (min(x)=max(x) joins unstated rows to a single stated value and splits when
-- two stated values compete). Empty organization or unusable name falls back to a singleton key.
-- Superseded rows inherit their canonical witness's person_key; record entries and unmatched
-- member_appearance rows receive NULL (omitted from witness_people).
WITH active_decisions AS (
 SELECT d.witness_key,d.decision_id,d.kind,d.target_key,d.review_refs
 FROM person_decisions d
 WHERE d.action='accepted'
  AND NOT EXISTS (SELECT 1 FROM person_decisions r WHERE r.action='revoked' AND r.target_key=d.decision_id)
), reviewed_statement_members AS (
 SELECT d.witness_key,m.bioguide_id
 FROM active_decisions d JOIN (SELECT DISTINCT bioguide_id FROM spicy_members) m ON m.bioguide_id=d.target_key
 WHERE d.kind='merge'
 UNION
 SELECT f.witness_key,m.bioguide_id
 FROM banking_source_statements b
 JOIN (SELECT DISTINCT bioguide_id FROM spicy_members) m ON m.bioguide_id=b.author_bioguide_id
 JOIN witness_person_facts f ON f.record_sha_hex=b.record_sha AND f.source_locator=b.source_locator
  AND f.page_url=b.page_url AND f.source='senate_page'
 WHERE f.eff_witness_type='member_statement'
), shown_eligible AS (
 SELECT f.*,m.bioguide_id AS statement_author
 FROM reviewed_statement_members m RIGHT JOIN witness_person_facts f
  ON f.witness_key=m.witness_key AND f.eff_witness_type='member_statement'
 WHERE f.superseded_by IS NULL AND f.name IS NOT NULL
  AND (
   m.bioguide_id IS NOT NULL
   OR (
    coalesce(f.eff_witness_type,'') NOT IN ('statement_for_record','member_statement','record_material')
    AND NOT regexp_like(lower(trim(f.name)),
     '(^|\s)(white\s+paper|fact\s+sheet|policy\s+brief|issue\s+brief|briefing\s+paper|working\s+paper|position\s+paper|policy\s+paper|policy\s+resolution|executive\s+summary|survey\s+summary|press\s+release|news\s+release|table\s+of\s+contents|witness\s+list|hearing\s+transcript|bill\s+text|statement\s+for\s+the\s+record|testimony\s+for\s+the\s+record|questions?\s+for\s+the\s+record|responses?\s+to\s+questions?|submitted\s+materials?|additional\s+materials?|record\s+materials?|supplemental\s+materials?|additional\s+submissions?|gao\s+highlights?|internet\s+(link|links|address|addresses)\s+(to|for)|summary\s+of\s+subject\s+matter)(\b|$)'
     || '|\b(prepared|written|opening|closing|joint|supplemental|floor|executive|dissenting)\s+(joint\s+)?(written\s+)?(statement|testimony|remarks)\s+(of|by|from)\b'
     || '|^(prepared|preprared|written|opening|closing|joint|supplemental|dissenting)\s+(joint\s+)?(written\s+)?(statement|testimony|remarks)\b'
     || '|^(letter|memorandum|memo|report|article|newspaper\s+article|study|survey|analysis|chart|graph|table|map|resolution|petition|comments?|appendix|attachment|exhibit|addendum|briefing|summary|editorial|op-ed|paper|pamphlet|brochure|booklet|manual|handbook|guide|transcript|minutes|agenda|notice|proclamation|draft|final\s+report|final\s+alert\s+memorandum|supplement\s+to\s+testimony)\s+(from|to|by|of|on|for|dated|entitled|regarding|concerning|:|a\b|b\b|c\b|\d)'
     || '|^(appendix|memo|article|report|note|exhibit|attachment):'
     || '|^(access\s+to\s+report|response\s+to\s+report|rebuttal\s+to\s+testimony|testimony\s+of\s+the|statement\s+of\s+the|submitted\s+by|material\s+submitted|newspaper\s+article|gprepared\s+statement)\b'
     || '|\b(report|memorandum|article|resolution|attachment|exhibit|white\s+paper|fact\s+sheet|policy\s+brief|executive\s+summary|press\s+release|news\s+release)\s*$'
     || '|\b(annual|final|interim|staff|committee|technical|inspector\s+general|preparedness|oversight|gao|crs|cbo|aft)\s+report\b'
     || '|\b(association|institute|coalition|industry|council|initiative|initiatives|services|establishment|plan)\s+statement\s*$'
    )
   )
  )
), tier1_members AS (
 SELECT
  witness_key,
  coalesce(statement_author,member_bioguide_id) AS person_key,
  'bioguide' AS grouping_basis
 FROM shown_eligible
 WHERE statement_author IS NOT NULL OR member_bioguide_id IS NOT NULL
), tier2_pool AS (
 SELECT
  *,
  (
   name_key IS NOT NULL
   AND org_key NOT IN (
    '','self','none','na','n a','unknown','tbd','witness','witnesses','individual',
    'private citizen','citizen','inc','llc','llp','corp','ltd','pc','plc','pllc',
    'senator','u s senator','united states senator','representative','u s representative','member of congress'
   )
  ) AS is_mergeable
 FROM shown_eligible
 WHERE member_bioguide_id IS NULL AND statement_author IS NULL
  AND coalesce(eff_witness_type,'')<>'member_appearance'
), reviewed_targets AS (
 -- A new namesake can supply a middle initial or suffix. Keep the cited target's
 -- own spelling only when its name and organization still produce the reviewed
 -- key without that inference. Other appearances continue to group normally.
 SELECT DISTINCT ref['witness_key'] AS witness_key,ref['record_sha'] AS record_sha,
  ref['source_locator'] AS source_locator,target_key
 FROM (SELECT target_key,unnest(review_refs) AS ref FROM active_decisions WHERE kind='merge')
 WHERE ref['role']='target' AND ref['prior_person_key']=target_key
), tier2_mergeable AS (
 SELECT t.*,r.target_key IS NOT NULL AS reviewed_target
 FROM reviewed_targets r RIGHT JOIN tier2_pool t
  ON r.witness_key=t.witness_key AND r.record_sha=t.record_sha_hex AND r.source_locator=t.source_locator
  AND r.target_key=substr(encode(sha256(json_array(
   'person-v1',t.name_key,t.org_key,t.middle_norm,t.suffix_norm
  )),'hex'),1,16)
 WHERE t.is_mergeable
), mid_guarded AS (
 SELECT
  m.*,
  CASE
   WHEN m.reviewed_target THEN m.middle_norm
   WHEN min_mid IS NOT NULL AND min_mid=max_mid THEN min_mid
   ELSE m.middle_norm
  END AS eff_mid
 FROM (
  SELECT
   tm.*,
   min(nullif(tm.middle_norm,'')) OVER(PARTITION BY tm.name_key,tm.org_key) AS min_mid,
   max(nullif(tm.middle_norm,'')) OVER(PARTITION BY tm.name_key,tm.org_key) AS max_mid
  FROM tier2_mergeable tm
 ) m
), suf_guarded AS (
 SELECT
  s.witness_key,
  substr(encode(sha256(json_array(
   'person-v1',
   s.name_key,
   s.org_key,
   s.eff_mid,
   CASE
    WHEN s.reviewed_target THEN s.suffix_norm
    WHEN s.min_suf IS NOT NULL AND s.min_suf=s.max_suf THEN s.min_suf
    ELSE s.suffix_norm
   END
  )),'hex'),1,16) AS person_key,
  'name_organization' AS grouping_basis
 FROM (
  SELECT
   mg.*,
   min(nullif(mg.suffix_norm,'')) OVER(PARTITION BY mg.name_key,mg.org_key,mg.eff_mid) AS min_suf,
   max(nullif(mg.suffix_norm,'')) OVER(PARTITION BY mg.name_key,mg.org_key,mg.eff_mid) AS max_suf
  FROM mid_guarded mg
 ) s
), tier2_singletons AS (
 SELECT
  witness_key,
  substr(encode(sha256(json_array('person-singleton-v1',witness_key)),'hex'),1,16) AS person_key,
  'singleton' AS grouping_basis
 FROM tier2_pool
 WHERE NOT is_mergeable
), canonical_raw AS (
 SELECT * FROM tier1_members
 UNION ALL
 SELECT * FROM suf_guarded
 UNION ALL
 SELECT * FROM tier2_singletons
), canonical_assigned AS (
 SELECT
  c.witness_key,
  CASE
   WHEN d.kind='hide' THEN NULL
   WHEN d.kind IN ('merge','split') AND nullif(trim(d.target_key),'') IS NOT NULL THEN trim(d.target_key)
   ELSE c.person_key
  END AS person_key,
  CASE
   WHEN c.grouping_basis='bioguide' AND c.person_key=d.target_key THEN 'bioguide'
   WHEN d.kind IN ('merge','split') AND nullif(trim(d.target_key),'') IS NOT NULL THEN 'reviewed'
   ELSE c.grouping_basis
  END AS grouping_basis,
  d.decision_id,
  d.kind AS decision_kind
 FROM active_decisions d
 RIGHT JOIN canonical_raw c ON d.witness_key=c.witness_key
), held_profiles AS (
 -- A parser change can redirect a profile even when its override is inactive.
 -- Keep the witness citation, but withhold a changed assignment until review.
 -- Apply before superseded_inherited so a child row never inherits a withheld canonical assignment.
 SELECT p.witness_key,p.person_key
 FROM appearance_overrides h
 JOIN prior_witnesses p ON h.source=p.source AND h.record_sha=lower(encode(p.record_sha,'hex'))
  AND h.base_locator=p.source_locator
 WHERE h.status='held_pending_identity_review'
), canonical_kept AS (
 SELECT c.witness_key,c.person_key,c.grouping_basis,c.decision_id,c.decision_kind
 FROM held_profiles h RIGHT JOIN canonical_assigned c ON h.witness_key=c.witness_key
 WHERE c.person_key IS NOT NULL
  AND (h.witness_key IS NULL OR c.person_key=h.person_key)
), superseded_inherited AS (
 SELECT
  f.witness_key,
  ck.person_key,
  ck.grouping_basis,
  ck.decision_id,
  ck.decision_kind
 FROM witness_person_facts f
 JOIN canonical_kept ck ON ck.witness_key=f.superseded_by
 WHERE f.superseded_by IS NOT NULL
  AND coalesce(f.eff_witness_type,'') NOT IN ('statement_for_record','member_statement','record_material')
), assigned AS (
 SELECT * FROM canonical_kept
 UNION ALL
 SELECT * FROM superseded_inherited
)
SELECT a.*
FROM held_profiles h RIGHT JOIN assigned a ON h.witness_key=a.witness_key
WHERE h.witness_key IS NULL OR a.person_key=h.person_key

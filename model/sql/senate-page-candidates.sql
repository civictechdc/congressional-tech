-- Candidate (senate_page, meeting) pairs sharing parent committee and hearing date (ct-j2yo, ct-uul8).
-- Resolves symmetric/transitive canonical alias components per (parent_committee, page_date) before scoring
-- so historical captures without canonicals, flipped canonicals, and renamed slugs collapse cleanly (hpc-q8aj).
WITH stopwords AS (
 SELECT make_array(
  '','the','a','an','of','and','to','in','on','for','with','from','at','by','is','are','be','as','or','its','it','this','that',
  'hearing','hearings','subcommittee','committee','senate','united','states','congress','washington','full','open','closed',
  'session','examine','examining','review','oversight','part','http','https','www','gov','html','htm','imo','media','doc','pdf','download','watch','live'
 ) AS sw
), senate_pages_resolved AS (
 SELECT
  g.record_sha_hex,
  coalesce('canon:'||comp.component,coalesce(g.canon_page_key,g.raw_page_key)) AS page_key,
  g.banking_hearing_url,
  g.parent_committee,
  g.page_date,
  g.page_text
 FROM senate_page_components comp
 RIGHT JOIN senate_page_pages g
  ON comp.node=g.parent_committee||'|'||cast(g.page_date AS VARCHAR)||'|'||coalesce(g.canon_page_key,g.raw_page_key)
), senate_pages AS (
 SELECT
  g.record_sha_hex,
  g.page_key,
  g.banking_hearing_url,
  g.parent_committee,
  g.page_date,
  array_distinct(array_except(
   string_to_array(trim(regexp_replace(regexp_replace(lower(g.page_text),'[^a-z0-9]+',' ','g'),'\b(?:[a-z0-9]{1,2}|[0-9]+)\b',' ','g')),' '),
   sw.sw
  )) AS words,
  first_value(g.page_key) OVER (PARTITION BY g.page_date,g.parent_committee ORDER BY g.page_key ASC,g.record_sha_hex ASC)=
   first_value(g.page_key) OVER (PARTITION BY g.page_date,g.parent_committee ORDER BY g.page_key DESC,g.record_sha_hex ASC) AS single_page_on_date
 FROM stopwords sw
 CROSS JOIN senate_pages_resolved g
), meeting_committee_codes AS (
 SELECT event_id,meeting_date,title,chamber,substr(lower(c['system_code']),1,4)||'00' AS parent_committee
 FROM (
  SELECT event_id,meeting_date,title,chamber,unnest(committees) AS c
  FROM meetings_resolved
  WHERE (chamber IN ('senate','joint') OR chamber IS NULL) AND meeting_date IS NOT NULL
   AND NOT coalesce(not_held,false) AND committees IS NOT NULL
 )
 WHERE c['system_code'] IS NOT NULL AND trim(c['system_code'])<>''
 UNION ALL
 SELECT event_id,meeting_date,title,chamber,substr(lower(committee_key),1,4)||'00' AS parent_committee
 FROM meetings_resolved
 WHERE (chamber IN ('senate','joint') OR chamber IS NULL) AND meeting_date IS NOT NULL
  AND NOT coalesce(not_held,false) AND committee_key IS NOT NULL AND trim(committee_key)<>''
), raw_meeting_committees AS (
 -- The JEC site and reference data use both codes for the same committee.
 -- Keep that equivalence local to page matching, including source-backed
 -- events with no stated chamber. Require corroboration for those events.
 SELECT DISTINCT event_id,meeting_date,title,chamber IS NULL AS requires_overlap,
  CASE WHEN parent_committee='jsec00' THEN 'jjec00' ELSE parent_committee END AS parent_committee
 FROM meeting_committee_codes
 WHERE chamber IS NOT NULL OR parent_committee IN ('jjec00','jsec00')
), meeting_parent_committees AS (
 SELECT
  m.event_id,
  m.meeting_date,
  m.parent_committee,
  m.requires_overlap,
  -- Page tokens already exclude stopwords before the intersection.
  string_to_array(trim(regexp_replace(regexp_replace(lower(coalesce(m.title,'')),'[^a-z0-9]+',' ','g'),'\b(?:[a-z0-9]{1,2}|[0-9]+)\b',' ','g')),' ') AS words,
  first_value(m.event_id) OVER (PARTITION BY m.meeting_date,m.parent_committee ORDER BY m.event_id ASC,m.title ASC)=
   first_value(m.event_id) OVER (PARTITION BY m.meeting_date,m.parent_committee ORDER BY m.event_id DESC,m.title ASC) AS single_event_on_date
 FROM raw_meeting_committees m
), senate_people AS (
 SELECT record_sha_hex,array_distinct(array_agg(family)) AS families
 FROM appearance_people
 WHERE source='senate_page' AND family IS NOT NULL AND NOT statement
 GROUP BY record_sha_hex
)
SELECT
 s.record_sha_hex,
 s.page_key,
 s.banking_hearing_url,
 m.event_id,
 s.single_page_on_date,
 m.single_event_on_date,
 m.requires_overlap,
 cast(cardinality(array_intersect(s.words,m.words)) AS BIGINT) AS shared_words,
 sp.families
FROM senate_people sp
RIGHT JOIN (
 senate_pages s
 JOIN meeting_parent_committees m
  ON m.parent_committee=s.parent_committee AND m.meeting_date=s.page_date
) ON sp.record_sha_hex=s.record_sha_hex

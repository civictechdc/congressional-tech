-- Which meetings each print records (ct-dx22, ct-uul8), among the meetings held on one of its days:
-- 1. When both sides carry official witness rosters (house_xml or congress_gov), the people decide: at least
--    half of the shorter list (and two people when both list two or more) is the same person (as in
--    witness-precedence.sql: family name, then agreeing given names). For a House print and House
--    hearing with agreeing titles, use a recorded initial or a given name after Master Chief when
--    the family matches exactly. Prefer the primary name matches when choosing between same-day records.
--    A GovInfo <eventId> never vetoes (it is wrong on 29369's print) and titles are not consulted
--    ("PENDING LEGISLATION"; boilerplate Armed Services titles fit many hearings).
-- 2. When no official roster exists (Congress.gov lists no witnesses for Senate hearings), a resolved Senate
--    committee hearing page (senate_page_prelim_links) whose witnesses agree by the same rule corroborates
--    prints whose short GPO title ("LEGISLATIVE HEARING TO REVIEW S. 1462...") misses the long Daily Digest
--    statutory title, without vetoing nomination prints whose MODS lists only Congressional introducers.
-- 3. Otherwise the title decides: half the shorter title's substantive words (3+ characters, not stop
--    words) shared. "U.S. Cyber Diplomacy" shares only letters with "Assessing the U.S.-Qatar Relationship".
-- When a print agrees with several same-day meetings in one chamber, a meeting that did not sit (a superseded duplicate
-- such as 105066, re-entered as 105084) yields to one that did, and witness agreement beats title-only overlap.
-- named records whether the print states this meeting's eventId (null when it states none).
WITH reviewed_print_occurrences(package_id,event_id,day,reviewed) AS (
 -- The Clerk's 105539 transcript and GovInfo's print have identical proceedings text, including
 -- the 12:37 p.m. start in room 2154. GovInfo also names 105539. Both records describe the sitting
 -- also listed as 105583. Keep the direct Clerk attribution when the fuller roster ranks 105583 first.
 -- https://docs.house.gov/meetings/VR/VR10/20170216/105539/HHRG-115-VR10-Transcript-20170216.pdf
 -- https://www.govinfo.gov/content/pkg/CHRG-115hhrg29369/pdf/CHRG-115hhrg29369.pdf
 VALUES ('CHRG-115hhrg29369',cast(105539 AS BIGINT),'2017-02-16',true)
), prints_raw AS (
 SELECT package_id,unnest(held_dates) AS day,named_meetings,
  array_distinct(array_except(string_to_array(trim(regexp_replace(regexp_replace(lower(coalesce(title,'')),'[^a-z0-9]+',' ','g'),'\b[a-z0-9]{1,2}\b',' ','g')),' '),make_array('','the','a','an','of','and','to','in','on','for','with','from','at','by','is','are','be','as','or','its','it','this','that','hearing','hearings','subcommittee','committee','house','us','part','examining','examine','review','oversight','markup','meeting','full'))) AS words
 FROM package_mods_facts
), prints AS (
 SELECT package_id,day,named_meetings,words
 FROM (
  SELECT package_id,day,named_meetings,words,
   row_number() OVER(PARTITION BY package_id,day ORDER BY package_id) AS rn
  FROM prints_raw
  WHERE day IS NOT NULL
 )
 WHERE rn=1
), meetings AS (
 SELECT event_id,chamber,cast(meeting_date AS VARCHAR) AS day,coalesce(not_held,false) AS not_held,
  array_distinct(array_except(string_to_array(trim(regexp_replace(regexp_replace(lower(coalesce(title,'')),'[^a-z0-9]+',' ','g'),'\b[a-z0-9]{1,2}\b',' ','g')),' '),make_array('','the','a','an','of','and','to','in','on','for','with','from','at','by','is','are','be','as','or','its','it','this','that','hearing','hearings','subcommittee','committee','house','us','part','examining','examine','review','oversight','markup','meeting','full'))) AS words
 FROM meetings_resolved WHERE meeting_date IS NOT NULL
), candidates AS (
 SELECT p.package_id,m.event_id,m.chamber,m.day,m.not_held,p.named_meetings,
  least(cast(cardinality(p.words) AS BIGINT),cast(cardinality(m.words) AS BIGINT))>0
   AND 2*cast(cardinality(array_intersect(p.words,m.words)) AS BIGINT)>=least(cast(cardinality(p.words) AS BIGINT),cast(cardinality(m.words) AS BIGINT)) AS title_agrees,
  cast(cardinality(array_intersect(p.words,m.words)) AS DOUBLE)/cast(greatest(cast(1 AS BIGINT),least(cast(cardinality(p.words) AS BIGINT),cast(cardinality(m.words) AS BIGINT))) AS DOUBLE) AS title_score
 FROM prints p JOIN meetings m ON p.day=m.day
), print_people AS (
 SELECT package_id,family,given,given_canon,
  CASE WHEN min(roster_given)=max(roster_given) THEN min(roster_given) END AS roster_given
 FROM appearance_people
 WHERE source='mods' AND NOT statement AND family IS NOT NULL AND package_id IS NOT NULL
 GROUP BY package_id,family,given,given_canon
), all_meeting_people AS (
 SELECT
  CASE WHEN ap.source='senate_page' THEN l.l_event_id ELSE ap.event_id END AS event_id,
  CASE WHEN ap.source='senate_page' THEN 'senate' ELSE 'official' END AS kind,
  ap.family,ap.given,ap.given_canon,
  CASE WHEN min(ap.roster_given)=max(ap.roster_given) THEN min(ap.roster_given) END AS roster_given
 FROM (SELECT record_sha_hex,event_id AS l_event_id FROM senate_page_prelim_links) l
 RIGHT JOIN appearance_people ap ON ap.source='senate_page' AND ap.record_sha_hex=l.record_sha_hex
 WHERE NOT ap.statement AND ap.family IS NOT NULL
  AND (
   (ap.source IN ('house_xml','congress_gov') AND ap.event_id IS NOT NULL)
   OR (ap.source='senate_page' AND l.l_event_id IS NOT NULL)
  )
 GROUP BY 1,2,3,4,5
), print_counts AS (
 SELECT package_id AS pc_package_id,count(*) AS pc_n FROM print_people GROUP BY package_id
), all_meeting_counts AS (
 SELECT event_id AS mc_event_id,
  nullif(count(*) FILTER (WHERE kind='official'),0) AS mc_official_n,
  nullif(count(*) FILTER (WHERE kind='senate'),0) AS mc_senate_n
 FROM all_meeting_people GROUP BY event_id
), compared_print_people AS (
 SELECT f.package_id,f.event_id,f.kind,f.a_family,f.a_given,
  f.a_given IS NULL OR f.b_given IS NULL OR gm.left_given IS NOT NULL AS primary_match,
  f.same_family AND (f.a_roster_given=f.b_given OR f.b_roster_given=f.a_given) AS alternate_match
 FROM person_given_matches gm RIGHT JOIN (
  SELECT c.package_id,c.event_id,b.kind,a.family AS a_family,a.given AS a_given,b.given AS b_given,
   a.family=b.family AS same_family,a.roster_given AS a_roster_given,b.roster_given AS b_roster_given
  FROM candidates c
  JOIN print_people a ON a.package_id=c.package_id
  JOIN all_meeting_people b ON b.event_id=c.event_id
  JOIN person_same_family sf ON sf.left_family=a.family AND sf.right_family=b.family
 ) f ON gm.left_given=f.a_given AND gm.right_given=f.b_given
), matched_print_people AS (
 -- Count each matching print name once per roster, even when more than one spelling matches.
 SELECT package_id,event_id,kind,a_family,a_given,bool_or(primary_match) AS primary_match
 FROM compared_print_people
 WHERE primary_match OR (kind='official' AND alternate_match)
 GROUP BY package_id,event_id,kind,a_family,a_given
), shared_by_kind AS (
 SELECT package_id AS sbk_package_id,event_id AS sbk_event_id,
  count(*) FILTER (WHERE kind='official' AND primary_match) AS shared_official_n,
  count(*) FILTER (WHERE kind='official') AS shared_with_alternates_n,
  count(*) FILTER (WHERE kind='senate') AS shared_senate_n
 FROM matched_print_people GROUP BY package_id,event_id
), comparing AS (
 SELECT c.package_id,c.event_id,c.chamber,c.day,c.not_held,c.named_meetings,
  c.title_agrees,c.title_score,mc.mc_official_n,
  CASE WHEN pc.pc_n IS NOT NULL AND mc.mc_official_n IS NOT NULL
   THEN least(pc.pc_n,mc.mc_official_n) END AS official_n,
  CASE WHEN pc.pc_n IS NOT NULL AND mc.mc_senate_n IS NOT NULL
   THEN least(pc.pc_n,mc.mc_senate_n) END AS senate_n,
  coalesce(sbk.shared_official_n,0) AS shared_official_n,
  coalesce(sbk.shared_with_alternates_n,0) AS shared_with_alternates_n,
  coalesce(sbk.shared_senate_n,0) AS shared_senate_n
 FROM shared_by_kind sbk
 RIGHT JOIN (
  all_meeting_counts mc
  RIGHT JOIN (
   print_counts pc
   RIGHT JOIN candidates c ON pc.pc_package_id=c.package_id
  ) ON mc.mc_event_id=c.event_id
 ) ON sbk.sbk_package_id=c.package_id AND sbk.sbk_event_id=c.event_id
), ranked AS (
 SELECT *,
  -- Half the shorter list, and at least two when both lists have two.
  CASE WHEN official_n IS NOT NULL THEN
   CASE WHEN 2*shared_official_n>=official_n AND shared_official_n>=least(cast(2 AS BIGINT),official_n)
     THEN 2
    WHEN chamber='house' AND regexp_like(package_id,'(?i)^CHRG-[0-9]+hhrg[0-9]+$') AND title_agrees
     AND 2*shared_with_alternates_n>=official_n AND shared_with_alternates_n>=least(cast(2 AS BIGINT),official_n)
     THEN 1
    ELSE -1 END
   WHEN senate_n IS NOT NULL AND 2*shared_senate_n>=senate_n AND shared_senate_n>=least(cast(2 AS BIGINT),senate_n)
     THEN 2
   WHEN title_agrees THEN 0
   ELSE -1 END AS basis_rank
 FROM comparing
), agreeing AS (
 -- Ordered windows (first_value), not unbounded aggregates over the partition (join audit).
 SELECT package_id,event_id,chamber,day,not_held,named_meetings,basis_rank,title_agrees,
  mc_official_n>=2 AND shared_official_n=mc_official_n AS panel_agrees,
  CASE WHEN basis_rank>0 THEN 'witnesses' ELSE 'title' END AS basis,
  CASE
   WHEN basis_rank=2 AND official_n IS NOT NULL THEN cast(shared_official_n AS DOUBLE)/cast(official_n AS DOUBLE)
   WHEN basis_rank=2 THEN cast(shared_senate_n AS DOUBLE)/cast(senate_n AS DOUBLE)
   WHEN basis_rank=1 THEN cast(shared_with_alternates_n AS DOUBLE)/cast(official_n AS DOUBLE)
   ELSE coalesce(title_score,0.0)
  END AS score,
  NOT first_value(not_held) OVER(PARTITION BY package_id,day,coalesce(chamber,'unknown') ORDER BY not_held ASC,event_id ASC) AS some_sat
 FROM ranked WHERE basis_rank>=0
), sat AS (
 SELECT *,
  first_value(basis_rank) OVER best AS best_basis,
  first_value(score) OVER best AS best_score
 FROM agreeing WHERE NOT (not_held AND some_sat)
 WINDOW best AS (PARTITION BY package_id,day,coalesce(chamber,'unknown') ORDER BY basis_rank DESC,score DESC,event_id ASC)
)
-- The best match in each chamber keeps it; ties stay. A joint hearing can have a sitting on
-- each side, unlike a same-chamber hearing and markup of the same bills (100692 and 100693).
SELECT s.package_id,s.event_id,s.basis,s.panel_agrees,
 CASE WHEN coalesce(cast(cardinality(s.named_meetings) AS BIGINT),0)>0 THEN array_has(s.named_meetings,s.event_id) END AS named
FROM reviewed_print_occurrences r
RIGHT JOIN sat s ON r.package_id=s.package_id AND r.event_id=s.event_id AND r.day=s.day
WHERE (s.basis_rank=s.best_basis AND s.score=s.best_score)
 OR (r.reviewed AND NOT s.not_held AND s.basis='witnesses' AND s.title_agrees
    AND array_has(s.named_meetings,s.event_id))

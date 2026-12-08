-- ct-kw85: for each eligible witness row the Members sitting on its hearing date who share its family name and the
-- initial of a first name (witness_member_names), with the terms that cover the date and how the first names agree:
--  agrees     a word of the row's first names equals one of the Member's, or both are the same common name (Tom and
--             Thomas), or they share their first three letters, or it reads the Member's abbreviation ('William' for
--             'Wm.'); 'strict' marks an equal or common-name agreement, 'full_name' one longer than a letter;
--  initial    otherwise, one side is a bare initial ('C.' Cox, 'J. Smith') and the other starts with it.
-- A bare initial never agrees with a full first name: only the initial rule (witness_member_tiers) reads it, and it
-- counts every Member sharing the family name and initial, so the rest are kept too. Only Members in office on the
-- date are candidates, so a former namesake never blocks a sitting one.
WITH compared AS (
 SELECT p.id AS witness_key,p.member_id AS bioguide_id,p.given,
  coalesce(gm.strict,false) AS strict,
  coalesce(gm.full_match,false) OR coalesce(regexp_like(p.given,p.abbreviation),false) AS agrees,
  coalesce(gm.initial_match,false) AS initial
 FROM person_given_matches gm RIGHT JOIN (
  SELECT w.id,m.id AS member_id,w.given,m.given AS member_given,m.abbreviation
  FROM (SELECT id,family,given,abbreviation FROM witness_member_names WHERE side='member') m
   JOIN (SELECT id,family,given FROM witness_member_names WHERE side='witness') w
   ON m.family=w.family AND substr(m.given,1,1)=substr(w.given,1,1)
 ) p ON gm.left_given=p.given AND gm.right_given=p.member_given
 UNION ALL
 -- A common name whose short form starts with another letter (Bob and Robert).
 SELECT w.id AS witness_key,m.id AS bioguide_id,w.given,gm.strict,gm.full_match AS agrees,false AS initial
 FROM (SELECT id,family,given FROM witness_member_names WHERE side='member') m
  JOIN (SELECT id,family,given FROM witness_member_names WHERE side='witness') w
  ON m.family=w.family
  JOIN person_given_matches gm ON gm.left_given=w.given AND gm.right_given=m.given
 WHERE substr(m.given,1,1)<>substr(w.given,1,1)
), pairs AS (
 SELECT witness_key,bioguide_id,bool_or(strict) AS strict,bool_or(agrees) AS agrees,
  bool_or(agrees AND length(given)>1) AS full_name,bool_or(initial AND NOT agrees) AS initial
 FROM compared GROUP BY witness_key,bioguide_id
), witness_days AS (
 SELECT id AS witness_key,eligible,eligible_former,eligible_undated,chamber AS row_chamber,former_chamber,
  mid_init,suf_norm,unnest(CASE WHEN coalesce(cardinality(dates),0)>0 THEN dates ELSE make_array(cast(NULL AS VARCHAR)) END) AS day
 FROM witness_member_facts
 WHERE (eligible OR eligible_former OR eligible_undated) AND family IS NOT NULL
), member_guards AS (
 SELECT id AS bioguide_id,mid_init,suf_norm
 FROM witness_member_facts WHERE side='member' AND part='family'
), term_pairs AS (
 SELECT p.witness_key,p.bioguide_id,p.strict,p.agrees,p.full_name,p.initial,t.chamber,t.state,
  d.eligible,d.eligible_former,d.eligible_undated,d.row_chamber,d.former_chamber,
  d.mid_init AS w_mid,d.suf_norm AS w_suf,mg.mid_init AS m_mid,mg.suf_norm AS m_suf,
  d.day,t.start_date,t.end_date,
  (d.day IS NOT NULL AND t.start_date IS NOT NULL AND t.end_date IS NOT NULL
   AND cast(t.start_date AS VARCHAR)<=d.day AND d.day<=cast(t.end_date AS VARCHAR)) AS covers_day
 FROM member_guards mg
  JOIN member_terms t ON t.bioguide_id=mg.bioguide_id
  JOIN pairs p ON t.bioguide_id=p.bioguide_id
  JOIN witness_days d ON d.witness_key=p.witness_key
), flagged AS (
 SELECT *,bool_or(covers_day) OVER (PARTITION BY witness_key,bioguide_id) AS sitting_on_day
 FROM term_pairs
)
SELECT witness_key,bioguide_id,strict,agrees,full_name,initial,chamber,state,
 CASE WHEN eligible AND covers_day THEN 'sitting' WHEN eligible_former THEN 'former' ELSE 'undated' END AS match_mode
FROM flagged
WHERE (eligible AND covers_day)
 OR (
  eligible_former AND NOT sitting_on_day AND agrees AND full_name
  AND (former_chamber='either' OR chamber=former_chamber)
  AND (w_mid IS NULL OR m_mid IS NULL OR w_mid=m_mid)
  AND (w_suf IS NULL OR m_suf IS NULL OR w_suf=m_suf)
  AND day IS NOT NULL AND end_date IS NOT NULL AND cast(end_date AS VARCHAR)<day
 )
 OR (
  eligible_undated AND agrees AND full_name
  AND (row_chamber='either' OR chamber=row_chamber)
  AND (w_mid IS NULL OR m_mid IS NULL OR w_mid=m_mid)
  AND (w_suf IS NULL OR m_suf IS NULL OR w_suf=m_suf)
  AND start_date IS NOT NULL AND end_date IS NOT NULL
 )
GROUP BY witness_key,bioguide_id,strict,agrees,full_name,initial,chamber,state,
 CASE WHEN eligible AND covers_day THEN 'sitting' WHEN eligible_former THEN 'former' ELSE 'undated' END

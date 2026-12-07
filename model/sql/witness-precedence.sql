-- Precedence per person, not per source (red-f2). On a meeting, a witness row is superseded_by the same
-- person stated by a higher-ranked body (source priority, then record digest, then ordinal). The same person:
-- the same family name (one-letter slips in names of 5+ letters), and given names that agree as written, through a
-- one-way nickname, by a shared first three letters, or as an initial; a row with no given name matches only
-- when that family name is unique among the higher rows (red-f3: Barbara and Joan Smith are not Robert and
-- John Smith). Print entries labelled statements are matched too: a statement by someone the meeting's own
-- list names is that witness. Within one record, collapse repeats when the normalized name and appearance facts agree.
-- Its own step: as a CTE it re-ran the whole appearance resolution.
WITH people AS (
 SELECT w.witness_key,w.occasion,coalesce(w.listing_status,'listed')='listed' AS is_listed,s.priority,w.source,w.record_sha_hex,w.source_locator,w.ordinal,w.name_key,p.statement,p.family,p.given,p.given_canon,
  sha256(json_array(w.position,w.organization,w.on_behalf_of,w.location,w.panel,w.panel_order,
   w.witness_type,w.testified,w.bioguide_id,
   -- A directory card cites hearings instead of documents. Separate references are separate observations.
   array_sort(array_distinct(coalesce(w.directory_urls,w.document_urls))))) AS occurrence_facts
 FROM appearance_records_resolved w
 JOIN meeting_sources s ON s.kind='appearance' AND s.source=w.source
 JOIN appearance_people p ON p.record_sha_hex=w.record_sha_hex AND p.source=w.source AND p.ordinal=w.ordinal
 -- The publisher numbers Official Briefer slots and supplies no names for them.
 WHERE p.family IS NOT NULL AND NOT (w.source='senate_page' AND w.name_key='official briefer')
), family_pairs AS (
 SELECT
  a.witness_key,
  a.occasion,
  a.record_sha_hex AS source_record_sha,
  a.given AS a_given,
  b.given AS b_given,
  a.given IS NULL AS open_given,
  b.witness_key AS higher,
  b.is_listed,
  b.priority,
  b.record_sha_hex,
  b.ordinal,
  coalesce(b.family||'|'||substr(b.given_canon,1,3),b.witness_key) AS higher_person_key
 FROM people a JOIN people b ON a.occasion=b.occasion
  AND ((a.occasion LIKE 'meeting:%' AND ((b.is_listed AND NOT a.is_listed) OR (b.is_listed=a.is_listed AND (b.priority<a.priority OR (b.priority=a.priority AND b.record_sha_hex<a.record_sha_hex)))))
   -- A list can repeat a witness or list them in separate roles (ct-x78c). Keep distinct facts and statements.
   OR (b.source=a.source AND b.record_sha_hex=a.record_sha_hex AND b.is_listed=a.is_listed AND b.ordinal<a.ordinal
    AND b.name_key=a.name_key AND b.occurrence_facts=a.occurrence_facts AND NOT a.statement AND NOT b.statement
    -- Reviewed multi-date prints: equal names and affiliation do not identify the same listed position.
    AND NOT (a.source='mods' AND (
     (a.record_sha_hex='c19faf04fd9ff3e540201000432f1c2618171da2c9923a636da99e1ae2d002a7'
      AND a.source_locator='mods:witness[17]' AND b.source_locator='mods:witness[12]') -- Akaka: different nominations
     OR (a.record_sha_hex='756c789edf803c341270b65b47a0f270a2f3c9eb0bf3810429f94f12cc5af792'
      AND a.source_locator='mods:witness[79]' AND b.source_locator='mods:witness[26]') -- Torres Small: different companion lists
     OR (a.record_sha_hex='50015b69c0cc39055f21052eef025933b2bdf34f96be2ec3061ec91a8e909451'
      AND a.source_locator='mods:witness[86]' AND b.source_locator='mods:witness[53]') -- McCants: shared affiliation only
    ))))
 JOIN person_same_family sf ON sf.left_family=a.family AND sf.right_family=b.family
 WHERE (a.statement OR NOT b.statement)
), matched_pairs AS (
 SELECT fp.witness_key,fp.open_given,fp.higher,fp.higher_person_key,fp.is_listed,fp.priority,fp.record_sha_hex,fp.ordinal
 FROM witness_precedence_decisions d
 RIGHT JOIN family_pairs fp ON fp.witness_key=d.witness_key AND fp.higher=d.canonical_witness_key
  AND fp.occasion='meeting:'||cast(d.event_id AS VARCHAR)
  AND fp.source_record_sha=d.record_sha AND fp.record_sha_hex=d.canonical_record_sha
 WHERE fp.a_given IS NULL OR fp.b_given IS NULL OR d.witness_key IS NOT NULL
UNION ALL
 SELECT fp.witness_key,fp.open_given,fp.higher,fp.higher_person_key,fp.is_listed,fp.priority,fp.record_sha_hex,fp.ordinal
 FROM family_pairs fp
 JOIN person_given_matches gm ON gm.left_given=fp.a_given AND gm.right_given=fp.b_given
 WHERE fp.a_given IS NOT NULL AND fp.b_given IS NOT NULL
), pairs AS (
 SELECT
  mp.witness_key,
  mp.open_given,
  mp.higher,
  mp.higher_person_key,
  first_value(mp.higher) OVER (
   PARTITION BY mp.witness_key
   ORDER BY mp.is_listed DESC,mp.priority ASC,mp.record_sha_hex ASC,mp.ordinal ASC
  ) AS root_higher
 FROM matched_pairs mp
), direct_precedence AS (
 SELECT witness_key,min(root_higher) AS superseded_by
 FROM pairs
 GROUP BY witness_key
 -- An open given name names nobody in particular when the higher rows hold several distinct people of that family.
 HAVING NOT bool_or(open_given) OR min(higher_person_key)=max(higher_person_key)
)
SELECT a.witness_key,coalesce(b.superseded_by,a.superseded_by) AS superseded_by
FROM direct_precedence a
LEFT JOIN direct_precedence b ON a.superseded_by=b.witness_key


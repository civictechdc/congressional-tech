-- House filenames use the surname, sometimes followed by a given initial. The Clerk
-- has used both ASCII omission (Høeg -> Heg) and transliteration (Høeg -> Hoeg).
-- Some filenames use a leading initial even when the witness also gives a first name.
WITH roster_names AS (
 SELECT w.event_id,w.witness_key,
  regexp_replace(p.family,'[^a-z0-9]','','g') AS current_family,
  substr(p.given,1,1) AS current_initial,
  trim(split_part(regexp_replace(lower(coalesce(w.name,w.name_key,'')),'\([^)]*\)',' ','g'),',',1)) AS name
 FROM appearance_records_resolved w
 LEFT JOIN witness_precedence wp ON wp.witness_key=w.witness_key
 JOIN appearance_people p ON p.record_sha_hex=w.record_sha_hex AND p.source=w.source AND p.ordinal=w.ordinal
 WHERE w.event_id IS NOT NULL
  AND w.occasion='meeting:'||cast(w.event_id AS VARCHAR)
  AND wp.superseded_by IS NULL
  AND NOT p.statement
), clerk_names AS (
 SELECT event_id,witness_key,current_family,current_initial,name AS original,
  unnest(array_distinct(make_array(name,translate(name,f.accented,f.plain)))) AS name
 FROM name_fold f CROSS JOIN roster_names
), words AS (
 -- Preserve the historical Clerk-style tokens independently of identity changes.
 SELECT event_id,witness_key,current_family,current_initial,name=original AS historical,
  array_except(string_to_array(trim(regexp_replace(regexp_replace(name,'[^a-z \-]+','','g'),'[ \-]+',' ','g')),' '),
   make_array('','mr','mrs','ms','miss','mx','dr','hon','honorable','the','rev','reverend','sen','senator','rep','representative',
    'gen','general','lt','lieutenant','col','colonel','maj','major','adm','admiral','vadm','radm','ltg','mg','bg','vice','rear',
    'capt','captain','sgt','sergeant','brigadier','chief','ambassador','secretary','judge','governor','mayor','professor','prof',
    'commissioner','chairman','chairwoman','chair','ranking','member','congressman','congresswoman','delegate',
    'jr','sr','ii','iii','iv','phd','md','mph','jd','rn','mba','dvm','esq','cpa','edd','dds','mpa','mpp','msw','ret',
    'usa','usn','usaf','usmc','uscg','ussf')) AS t
 FROM clerk_names
), keyed AS (
 SELECT *,cast(cardinality(t) AS BIGINT) AS n FROM words
), parted AS (
 SELECT *,n>=2 AND t[n-1] IN ('del','de','della','van','von','la','le','di','da','du','st','mac','mc','dos','das') AS particle
 FROM keyed
), names AS (
 SELECT event_id,witness_key,current_family,current_initial,t,n,
  CASE WHEN historical AND particle THEN concat(t[n-1],t[n])
   WHEN historical AND (n>1 OR length(t[1])>1) THEN t[n] END AS historical_family,
  CASE WHEN (particle AND n>=3) OR (NOT particle AND n>=2) THEN substr(t[1],1,1) END AS clerk_initial
 FROM parted
), spellings AS (
 -- A Clerk filename can join the last two or three words after the given name
 -- (Smith-Jones, De La Cruz). Keep these guesses separate from established keys.
 SELECT event_id,witness_key,unnest(make_array(
  named_struct('family',current_family,'initial',current_initial,'priority',0),
  named_struct('family',historical_family,'initial',clerk_initial,'priority',1),
  named_struct('family',CASE WHEN n>=3 AND length(t[n-1])>1 THEN t[n-1]||t[n] END,
               'initial',clerk_initial,'priority',2),
  named_struct('family',CASE WHEN n>=4 AND length(t[n-2])>1 THEN t[n-2]||t[n-1]||t[n] END,
               'initial',clerk_initial,'priority',2)
 )) AS spelling
 FROM names
)
SELECT event_id,witness_key,spelling['family'] AS family,spelling['initial'] AS initial,
 min(spelling['priority']) AS priority
FROM spellings
WHERE spelling['family']<>''
GROUP BY event_id,witness_key,spelling['family'],spelling['initial']

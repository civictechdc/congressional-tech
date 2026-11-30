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
), words AS (
 -- Preserve the historical Clerk-style tokens independently of identity changes.
 SELECT event_id,witness_key,current_family,current_initial,
  array_except(string_to_array(trim(regexp_replace(regexp_replace(name,'[^a-z \-]+','','g'),'[ \-]+',' ','g')),' '),
   make_array('','mr','mrs','ms','miss','mx','dr','hon','honorable','the','rev','reverend','sen','senator','rep','representative',
    'gen','general','lt','lieutenant','col','colonel','maj','major','adm','admiral','vadm','radm','ltg','mg','bg','vice','rear',
    'capt','captain','sgt','sergeant','brigadier','chief','ambassador','secretary','judge','governor','mayor','professor','prof',
    'commissioner','chairman','chairwoman','chair','ranking','member','congressman','congresswoman','delegate',
    'jr','sr','ii','iii','iv','phd','md','mph','jd','rn','mba','dvm','esq','cpa','edd','dds','mpa','mpp','msw','ret',
    'usa','usn','usaf','usmc','uscg','ussf')) AS t
 FROM roster_names
), keyed AS (
 SELECT *,cast(cardinality(t) AS BIGINT) AS n FROM words
), parted AS (
 SELECT *,n>=2 AND t[n-1] IN ('del','de','della','van','von','la','le','di','da','du','st','mac','mc','dos','das') AS particle
 FROM keyed
), names AS (
 SELECT event_id,witness_key,current_family,current_initial,
  CASE WHEN particle THEN concat(t[n-1],t[n]) WHEN n>1 OR length(t[1])>1 THEN t[n] END AS historical_family,
  CASE WHEN (particle AND n>=3) OR (NOT particle AND n>=2) THEN substr(t[1],1,1) END AS historical_initial
 FROM parted
), slugs AS (
 SELECT event_id,witness_key,unnest(make_array(
  current_family,current_family||coalesce(current_initial,''),
  historical_family,historical_family||coalesce(historical_initial,''))) AS norm_slug
 FROM names
)
SELECT DISTINCT event_id,witness_key,norm_slug FROM slugs WHERE norm_slug<>''

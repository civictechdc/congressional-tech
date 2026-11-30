-- House filenames use the surname, sometimes followed by a given initial. The Clerk
-- has used both ASCII omission (Høeg -> Heg) and transliteration (Høeg -> Hoeg).
-- Some filenames use a leading initial even when the witness also gives a first name.
WITH roster_names AS (
 SELECT w.event_id,w.witness_key,w.source,
  trim(split_part(regexp_replace(lower(coalesce(w.name,w.name_key,'')),'\([^)]*\)',' ','g'),',',1)) AS name
 FROM appearance_records_resolved w
 LEFT JOIN witness_precedence wp ON wp.witness_key=w.witness_key
 JOIN appearance_people p ON p.record_sha_hex=w.record_sha_hex AND p.source=w.source AND p.ordinal=w.ordinal
 WHERE w.event_id IS NOT NULL
  AND w.occasion='meeting:'||cast(w.event_id AS VARCHAR)
  AND wp.superseded_by IS NULL
  AND NOT p.statement
), spellings AS (
 SELECT event_id,witness_key,source,unnest(make_array(false,true)) AS folded,
  unnest(make_array(name,translate(name,
   'áàâäãåāăąéèêëēėęěíìîïīįóòôöõøōőúùûüūůűñńçćčýÿšśžźżłđ',
   'aaaaaaaaaeeeeeeeeiiiiiioooooooouuuuuuunncccyysszzzld'))) AS name
 FROM roster_names
), prefixes AS (
 SELECT * EXCLUDE(name),CASE WHEN source='mods' AND folded THEN regexp_replace(
  regexp_replace(name,'^master\s+chief\s+|^page\s+((?:mr|mrs|ms|miss)[.]?\s+)|^(?:(?:associate|acting|deputy)\s+administrator|(?:assistant|under|deputy)\s+secretary)\s+','$1'),
  '^([a-z-]+)\s+(?:hon[.]?|honorable)\s+([a-z-]+)$','$2 $1') ELSE name END AS name
 FROM spellings
), layouts AS (
 SELECT * EXCLUDE(name),CASE WHEN source='mods' AND folded
  AND NOT regexp_like(name,'^(?:to|former)\s|\s+(?:associate|assistant|deputy|under)\s')
  THEN regexp_replace(name,'^([a-z][a-z''-]+(?:\s+[a-z][.]?)*\s+[a-z][a-z''-]+[.]?)\s+(?:acting\s+)?(?:coordinator|administrator|director|secretary|commissioner)\s+(?:for|of)\s+.+$','$1')
  ELSE name END AS name
 FROM prefixes
), words AS (
 SELECT event_id,witness_key,folded,
  array_except(string_to_array(trim(regexp_replace(regexp_replace(name,'[^a-z \-]+','','g'),'[ \-]+',' ','g')),' '),
   make_array('','mr','mrs','ms','miss','mx','dr','hon','honorable','the','rev','reverend','sen','senator','rep','representative',
    'gen','general','lt','lieutenant','col','colonel','maj','major','adm','admiral','vadm','radm','ltg','mg','bg','vice','rear',
    'capt','captain','sgt','sergeant','brigadier','chief','ambassador','secretary','judge','governor','mayor','professor','prof',
    'commissioner','chairman','chairwoman','chair','ranking','member','congressman','congresswoman','delegate',
    'jr','sr','ii','iii','iv','phd','md','mph','jd','rn','mba','dvm','esq','cpa','edd','dds','mpa','mpp','msw','ret',
    'usa','usn','usaf','usmc','uscg','ussf')) AS t
 FROM layouts
), keyed AS (
 SELECT *,cast(cardinality(t) AS BIGINT) AS n FROM words
), parted AS (
 SELECT *,n>=2 AND t[n-1] IN ('del','de','della','van','von','la','le','di','da','du','st','mac','mc','dos','das') AS particle
 FROM keyed
), names AS (
 SELECT event_id,witness_key,
  CASE WHEN particle THEN concat(t[n-1],t[n]) ELSE t[n] END AS family,
  CASE WHEN folded AND n>=CASE WHEN particle THEN 4 ELSE 3 END AND length(t[1])=1 AND length(t[2])>=2 THEN t[2]
   WHEN (particle AND n>=3) OR (NOT particle AND n>=2) THEN t[1] END AS given
 FROM parted
 WHERE n>0 AND (n>1 OR length(t[1])>1)
)
SELECT DISTINCT event_id,witness_key,unnest(make_array(family,family||substr(coalesce(given,''),1,1))) AS norm_slug
FROM names

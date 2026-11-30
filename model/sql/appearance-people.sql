-- One person key per stated appearance: family name and given name from the stated name, so two rows can be
-- judged the same person. Shared by print-to-meeting agreement and per-person witness precedence.
-- Built from the name, not name_key: a parenthetical ("(TX-27)") and everything after the first comma
-- (", M.D., M.P.H.", ", Jr.") are dropped, so credentials and districts never become keys (red-f3: Walke and
-- Marston both keyed "mph"). Honorifics, ranks, suffixes and credentials are dropped as words. A surname
-- particle belongs to the family name only before it ("Carlos Del Toro" -> del toro, carlos); a two-word
-- "Van Jackson" has no given name and the family "van jackson". Nicknames map one way to the formal name
-- (Bob -> Robert, never Barbara -> Robert).
WITH fold(accented,plain) AS (
 VALUES ('áàâäãåāăąéèêëēėęěíìîïīįóòôöõøōőúùûüūůűñńçćčýÿšśžźżłđ','aaaaaaaaaeeeeeeeeiiiiiioooooooouuuuuuunncccyysszzzld')
), rows AS (
 SELECT r.record_sha_hex,r.source,r.event_id,nullif(trim(r.package_id),'') AS print_id,
  unnest(r.appearances) AS a,unnest(range(0,cast(array_length(r.appearances) AS BIGINT))) AS ordinal
 FROM selected_appearance_records r
 WHERE r.status='completed' AND r.appearances IS NOT NULL AND coalesce(array_length(r.appearances),0)>0
), names AS (
 SELECT record_sha_hex,source,event_id,print_id,ordinal,a['witness_type'] AS witness_type,
  translate(trim(split_part(regexp_replace(lower(coalesce(a['name'],a['name_key'],'')),'\([^)]*\)',' ','g'),',',1)),f.accented,f.plain) AS name
 FROM fold f CROSS JOIN rows
), prefixes AS (
 -- Strip explicit leading titles, a stray "Page" before a courtesy title (56740),
 -- or reorder "family Hon. given" (57457). The published name remains verbatim.
 SELECT * EXCLUDE(name),regexp_like(name,'^master\s+chief\s+') AS master_chief,
  CASE WHEN source='mods' THEN regexp_replace(
  regexp_replace(name,'^master\s+chief\s+|^page\s+((?:mr|mrs|ms|miss)[.]?\s+)|^(?:(?:associate|acting|deputy)\s+administrator|(?:assistant|under|deputy)\s+secretary)\s+','$1'),
  '^([a-z-]+)\s+(?:hon[.]?|honorable)\s+([a-z-]+)$','$2 $1') ELSE name END AS name
 FROM names
), layouts AS (
 -- Require a complete name before an end title. Older MODS also interleave titles inside
 -- a name ("Robert Associate Director of Water Hirsch"); do not trim those tails.
 SELECT * EXCLUDE(name),
  CASE WHEN source='mods' AND NOT regexp_like(name,'^(?:to|former)\s|\s+(?:associate|assistant|deputy|under)\s')
   THEN regexp_replace(name,'^([a-z][a-z''-]+(?:\s+[a-z][.]?)*\s+[a-z][a-z''-]+[.]?)\s+(?:acting\s+)?(?:coordinator|administrator|director|secretary|commissioner)\s+(?:for|of)\s+.+$','$1')
   ELSE name END AS name
 FROM prefixes
), words AS (
 SELECT record_sha_hex,source,event_id,print_id,ordinal,witness_type,master_chief,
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
 SELECT *,n>=2 AND t[n-1] IN ('del','de','della','van','von','la','le','di','da','du','st','mac','mc','dos','das') AS particle FROM keyed
), named AS (
 SELECT record_sha_hex,source,event_id,print_id,ordinal,witness_type,
  -- Preserve the published initial and the given name after Master Chief for print roster checks.
  CASE WHEN length(t[1])=1 THEN t[1]
   WHEN master_chief AND t[1]='master' AND n>=3 THEN t[2] END AS roster_given,
  CASE WHEN n=0 OR (n=1 AND length(t[1])=1) THEN NULL
   WHEN particle THEN concat(t[n-1],' ',t[n]) ELSE t[n] END AS family,
  CASE WHEN n>=CASE WHEN particle THEN 4 ELSE 3 END AND length(t[1])=1 AND length(t[2])>=2 THEN t[2]
   WHEN (particle AND n>=3) OR (NOT particle AND n>=2) THEN t[1] END AS given
 FROM parted
)
SELECT n.record_sha_hex,n.source,n.event_id,n.print_id AS package_id,n.ordinal,
 coalesce(n.witness_type IN ('statement_for_record','member_statement','record_material'),false) AS statement,
 n.family,n.given,coalesce(k.formal,n.given) AS given_canon,
 CASE WHEN n.roster_given<>n.given THEN n.roster_given END AS roster_given
FROM person_nicknames k RIGHT JOIN named n ON k.nick=n.given

-- Materialize the distinct given-name vocabulary once before matching token pairs.
WITH fold(accented,plain) AS (
 VALUES ('áàâäãåāăąéèêëēėęěíìîïīįóòôöõøōőúùûüūůűñńçćčýÿšśžźżłđ','aaaaaaaaaeeeeeeeeiiiiiioooooooouuuuuuunncccyysszzzld')
), raw_tokens AS (
 SELECT DISTINCT given AS token FROM appearance_people WHERE given IS NOT NULL AND given<>''
 UNION
 SELECT DISTINCT unnest(string_to_array(trim(regexp_replace(translate(lower(
  regexp_replace(split_part(regexp_replace(coalesce(a['name'],a['name_key'],''),'\([^)]*\)',' ','g'),',',1),'[''’`]','','g')
 ),f.accented,f.plain),'[^a-z]+',' ','g')),' ')) AS token
 FROM fold f CROSS JOIN (
  SELECT unnest(appearances) AS a FROM selected_appearance_records WHERE status='completed' AND appearances IS NOT NULL
 ) r
 UNION
 SELECT DISTINCT unnest(string_to_array(trim(regexp_replace(translate(lower(
  regexp_replace(regexp_replace(coalesce(name_first,'')||' '||coalesce(name_nickname,'')||' '||coalesce(name_middle,'')||' '||coalesce(name_official_full,''),'[()]',' ','g'),'[''’`]','','g')
 ),f.accented,f.plain),'[^a-z]+',' ','g')),' ')) AS token
 FROM fold f CROSS JOIN spicy_members WHERE bioguide_id IS NOT NULL
)
SELECT t.token AS given,coalesce(k.formal,t.token) AS canon,
  substr(t.token,1,1) AS p1,
  CASE WHEN length(t.token)>=3 THEN substr(t.token,1,3) END AS p3,
  length(t.token) AS len
FROM person_nicknames k RIGHT JOIN (SELECT token FROM raw_tokens WHERE token IS NOT NULL AND token<>'') t ON k.nick=t.token

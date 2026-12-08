-- ct-kw85 / ct-eofd: what witness_members weighs, read once. One row per named witness row that is not a record entry
-- (part 'name'), and per Member up to three rows: the family name (part 'family', from name_last), the first names
-- (part 'given': name_first, a nickname it holds in parentheses, and the members data's own name_nickname), and any
-- middle or official full names (part 'middle': name_middle and name_official_full, from which witness_member_names
-- keeps multi-letter non-family words so bare middle initials like 'M.' never match a namesake). Every name is
-- read by the same rule: accents folded, a parenthetical and everything after the first comma dropped ('Bill
-- Cassidy, M.D.'), honorifics, ranks and suffixes dropped as words, trailing initials dropped ('M.D.'), repeats kept
-- once; 'JD' is a credential at the end of a witness's name and a first name at its start (JD Vance). A Member's first
-- name written as an abbreviation ('Wm.') is marked so it can be read in order.
-- A witness row also carries its hearing dates (the meeting's date, else the print's heldDates), its title and what
-- its own words say: former or a closed span of years, a state legislature, a House or Senate officer or staffer,
-- the person's own nomination ('to be ...', 'Nominee for', 'Nominated to be', or a nomination hearing whose title
-- names both of their names), the chamber ('U.S. Senator', 'Representative(s) in Congress', '(NM-01)', 'Rep.' alone,
-- 'Member of Congress'), a committee role ('ranking House Member' included), whether it may state a House seat ('3d
-- District', '(AR-2)', 'a Delegate'), the words of its name and first field a seat's holder may be named by, and
-- whether it is a name with no other field at a hearing whose title says Member Day ('Members' Day'; not 'Former
-- Members Day'), whether it says opening statement, and its meeting and print (witness_member_committees).
-- 'Representative of' or 'for' an organization is not the House. 'eligible' marks the rows the name and seat rules
-- read: dated, without the publisher's ID of a known Member, and with no words that keep them witnesses.
-- Its own step: the name, candidate, row, seat and decision steps read it.
WITH witness_rows AS (
 SELECT r.witness_key,coalesce(p.superseded_by,r.witness_key) AS person,p.superseded_by IS NOT NULL AS is_superseded,
  r.bioguide_id AS publisher_id,
  k.bioguide_id IS NOT NULL AS publisher_member,r.event_id,r.package_id,r.name,
  concat_ws(' ',r.honorific,r.name) AS titled_name,
  concat_ws(' | ',r.position,r.organization,r.on_behalf_of,r.location) AS fields,
  concat_ws(chr(10),r.honorific,r.name,r.position,r.organization,r.on_behalf_of,r.location) AS name_lines,
  concat_ws(chr(10),r.position,r.organization,r.on_behalf_of,r.location) AS field_lines,
  CASE WHEN m.meeting_date IS NOT NULL THEN make_array(cast(m.meeting_date AS VARCHAR)) ELSE f.held_dates END AS dates,
  coalesce(m.title,f.title) AS title
 FROM (SELECT DISTINCT bioguide_id FROM spicy_members WHERE bioguide_id IS NOT NULL) k RIGHT JOIN (package_mods_facts f
  RIGHT JOIN (meetings_resolved m RIGHT JOIN ((SELECT witness_key,promote FROM witness_transcript_facts WHERE promote) t
  RIGHT JOIN (witness_precedence p RIGHT JOIN appearance_records_resolved r ON p.witness_key=r.witness_key)
  ON t.witness_key=r.witness_key) ON m.event_id=r.event_id) ON f.package_id=r.package_id) ON k.bioguide_id=r.bioguide_id
 -- A record entry the print's transcript shows was a testimony (witness_transcript_facts.promote, ct-sfra) is read too.
 -- Tested by the facts' own column: a test of the outer join's key (t.witness_key IS NOT NULL) let every typed row
 -- through in a Parquet-input run of the pinned engine (ct-sfra sample harness, 2026-11-11), not in the hand-row test.
 WHERE r.name IS NOT NULL
  AND (coalesce(r.witness_type,'') NOT IN ('statement_for_record','member_statement','record_material') OR coalesce(t.promote,false))
), named AS (
 SELECT 'witness' AS side,'name' AS part,witness_key AS id,person,is_superseded,publisher_id,publisher_member,event_id,package_id,name AS raw,titled_name AS titled_raw,fields,name_lines,field_lines,dates,title,
  cast(NULL AS VARCHAR) AS member_middle,cast(NULL AS VARCHAR) AS member_suffix,false AS abbreviated
 FROM witness_rows
 UNION ALL
 SELECT 'member' AS side,'family' AS part,bioguide_id AS id,cast(NULL AS VARCHAR) AS person,false AS is_superseded,cast(NULL AS VARCHAR) AS publisher_id,
  false AS publisher_member,cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS package_id,name_last AS raw,name_last AS titled_raw,cast(NULL AS VARCHAR) AS fields,cast(NULL AS VARCHAR) AS name_lines,cast(NULL AS VARCHAR) AS field_lines,
  arrow_cast(NULL,'List(Utf8)') AS dates,cast(NULL AS VARCHAR) AS title,name_middle AS member_middle,name_suffix AS member_suffix,false AS abbreviated
 FROM spicy_members WHERE bioguide_id IS NOT NULL
 UNION ALL
 SELECT 'member' AS side,'given' AS part,bioguide_id AS id,cast(NULL AS VARCHAR) AS person,false AS is_superseded,cast(NULL AS VARCHAR) AS publisher_id,
  false AS publisher_member,cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS package_id,regexp_replace(coalesce(name_first,''),'[()]',' ','g')||' '||coalesce(name_nickname,'') AS raw,regexp_replace(coalesce(name_first,''),'[()]',' ','g')||' '||coalesce(name_nickname,'') AS titled_raw,cast(NULL AS VARCHAR) AS fields,
  cast(NULL AS VARCHAR) AS name_lines,cast(NULL AS VARCHAR) AS field_lines,arrow_cast(NULL,'List(Utf8)') AS dates,
  cast(NULL AS VARCHAR) AS title,cast(NULL AS VARCHAR) AS member_middle,cast(NULL AS VARCHAR) AS member_suffix,coalesce(regexp_like(name_first,'^\s*[A-Za-z]{2,4}\.\s*$'),false) AS abbreviated
 FROM spicy_members WHERE bioguide_id IS NOT NULL
 UNION ALL
 SELECT 'member' AS side,'middle' AS part,bioguide_id AS id,cast(NULL AS VARCHAR) AS person,false AS is_superseded,cast(NULL AS VARCHAR) AS publisher_id,
  false AS publisher_member,cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS package_id,regexp_replace(coalesce(name_middle,'')||' '||coalesce(name_official_full,''),'[()]',' ','g') AS raw,regexp_replace(coalesce(name_middle,'')||' '||coalesce(name_official_full,''),'[()]',' ','g') AS titled_raw,cast(NULL AS VARCHAR) AS fields,
  cast(NULL AS VARCHAR) AS name_lines,cast(NULL AS VARCHAR) AS field_lines,arrow_cast(NULL,'List(Utf8)') AS dates,
  cast(NULL AS VARCHAR) AS title,cast(NULL AS VARCHAR) AS member_middle,cast(NULL AS VARCHAR) AS member_suffix,false AS abbreviated
 FROM spicy_members WHERE bioguide_id IS NOT NULL AND (name_middle IS NOT NULL OR name_official_full IS NOT NULL)
), folded AS (
 SELECT n.*,translate(lower(n.raw),f.accented,f.plain) AS raw_folded,
  translate(lower(n.titled_raw||' | '||n.fields),f.accented,f.plain) AS full_text,
  translate(lower(n.fields),f.accented,f.plain) AS field_text,
  translate(lower(n.name_lines),f.accented,f.plain) AS name_lines_folded,
  translate(lower(n.field_lines),f.accented,f.plain) AS field_lines_folded,
  ' '||regexp_replace(translate(lower(n.title),f.accented,f.plain),'[^a-z]+',' ','g')||' ' AS title_words,
  -- The words of the name and the first field: a seat's holder may be named in either ('Page Pomeroy | The Honorable Earl').
  translate(lower(regexp_replace(n.titled_raw||' '||coalesce(split_part(n.fields,' | ',1),''),'[''’`]','','g')),f.accented,f.plain) AS seat_text,
  nullif((regexp_match(translate(lower(coalesce(n.member_middle,'')),f.accented,f.plain),'([a-z])'))[1],'') AS member_mid_init,
  nullif((regexp_match(lower(coalesce(n.member_suffix,'')),'\b(jr|sr|ii|iii|iv)\b'))[1],'') AS member_suf_norm
 FROM name_fold f CROSS JOIN named n
), tokened AS (
 SELECT *,array_except(string_to_array(regexp_replace(trim(regexp_replace(translate(regexp_replace(regexp_replace(
   split_part(regexp_replace(raw_folded,'\([^)]*\)',' ','g'),',',1),'[''’`]','','g'),'[^a-z .\-]+',' ','g'),'.-','  '),
   -- Trailing initials or 'JD' are a witness's credentials ('M.D.'); in a Member's first names they are a nickname
   -- ('G.K.'), and a leading 'JD' is a first name (JD Vance).
   CASE WHEN part='name' THEN '(\s+[a-z]){2,}\s*$|\s+jd\s*$' ELSE '^$' END,'')),'\s+',' ','g'),' '),
  make_array('','mr','mrs','ms','miss','mx','dr','hon','honorable','the','rev','reverend','sen','senator','rep','representative','gen','general','lt','lieutenant','col','colonel','maj','major','adm','admiral','vadm','radm','ltg','mg','bg','vice','rear','capt','captain','sgt','sergeant','brigadier','chief','ambassador','secretary','judge','governor','mayor','professor','prof','commissioner','chairman','chairwoman','chair','ranking','member','congressman','congresswoman','delegate','jr','sr','ii','iii','iv','phd','md','mph','rn','mba','dvm','esq','cpa','edd','dds','mpa','mpp','msw','ret','usa','usn','usaf','usmc','uscg','ussf')) AS toks
 FROM folded
), flags AS (
 SELECT *,
  coalesce(regexp_like(full_text,'\b(former|retired)\b|\bex-\s*[a-z]|\b(19|20)\d\d\s*[-–]\s*(19|20)\d\d\b'),false) AS says_former,
  -- A legislature named by its state ('Utah House of Representatives') is read with the states in witness_member_mentions.
  -- Foreign legislatures and territorial senates ('Senate of Puerto Rico', 'Senator of Puerto Rico', 'At-Large-Senator',
  -- 'Senate of Canada', 'Mexican Congresswoman') are also excluded from U.S. Congress matching.
  coalesce(regexp_like(full_text,'\bstate (senator|senate|representative|house|legislat\w*|assembl\w*)\b|\bassembly(man|woman|member)\b|\bstatehood (senator|representative)\b|\bshadow (senator|representative)\b|\b(senator|representative|senate|house),? (\w+ ){0,2}(legislature|general assembly)\b|\blegislative district\b|\bsenate of puerto rico\b|\bsenator\s+(of|from|in)\s+(the\s+commonwealth\s+of\s+)?puerto\s+rico\b|\bat-large-senator\b|\bsenate\s+of\s+(canada|mexico|australia|france|italy|spain|ireland|poland|brazil|argentina|chile|colombia|philippines|nigeria|kenya|pakistan|malaysia|thailand|belgium|netherlands|czech|romania|japan|india)\b|\b(mexican|canadian|british|european|french|german|japanese|australian|indian|nigerian|colombian|brazilian|filipino|israeli|russian|chinese|korean|italian|spanish|irish|polish|argentine|chilean|belgian|dutch|romanian|kenyan|pakistani|thai)\s+(senate|senator|congress(wo)?man|representative|parliament)\b'),false) AS says_state_legislature,
  coalesce(field_text IS NOT NULL AND regexp_like(field_text,'\b(clerk|chief administrative officer|sergeant at arms|doorkeeper|parliamentarian|legislative counsel|law revision counsel|inspector general|chaplain|historian|secretary of the senate|staff\w*|counsel|office of (the )?(senator|representative|congress\w*))\b'),false) AS says_officer,
  -- Narrower congressional-officer check for former Members: blocks Senate/House officers, staffers, and committee
  -- counsels without rejecting former Members who later hold private-practice 'Senior/Special/Of Counsel' titles.
  coalesce(field_text IS NOT NULL AND regexp_like(field_text,'\b(clerk|chief administrative officer|sergeant at arms|doorkeeper|parliamentarian|legislative counsel|law revision counsel|inspector general|chaplain|historian|secretary of the senate|democratic secretary|republican secretary|staff\w*|office of (the )?(senator|representative|congress\w*))\b|\b(chief|general|special|republican|democratic|committee|subcommittee|senate|house)\s+(republican\s+|democratic\s+)?counsel\s+(to|for|at|of)\s+(the\s+)?(u\.\s?s\.?\s+)?(senate|house|committee|subcommittee)\b|\b(chief|special|republican|democratic)\s+counsel\b[^|]*\b(u\.\s?s\.?\s+)?(senate|house)\s+committee\b'),false) AS says_congressional_officer,
  coalesce(
   regexp_like(field_text,'(^|\|\s*)((nominee|nominated) (to be|for)\b|(of [a-z .]+, )?to be\b)|\bto be introduced by\b')
   OR (coalesce(regexp_like(title,'nominat','i'),false) AND cardinality(toks)>=2
    -- The nomination hearing names this person, given and family name: a Member introducing a namesake is not it.
    AND strpos(title_words,' '||toks[cast(cardinality(toks) AS BIGINT)]||' ')>0
    AND cardinality(array_except(array_slice(toks,1,cast(cardinality(toks) AS BIGINT)-1),
     string_to_array(trim(title_words),' ')))<cardinality(toks)-1),
   false
  ) AS says_nominee,
  -- Non-congressional Representative titles (UN, Conference on Disarmament, Trade Representative, Permanent/Special/
  -- Personal/Alternate Representative, Representative of/for/from/to/on/at <org>) never match the U.S. House.
  coalesce(
   regexp_like(full_text,'\b(permanent|special|personal|alternate|trade|legislative|union|field|regional|washington|sales|customer|board|council|area|tribal|cemetery|fishing|government\s+affairs|pension|country|circuit|service|office)\s+representative\b|\boffice\s+of\s+the\s+(u\.\s?s\.?|united\s+states|us)\s+trade\s+representative\b|\brepresentative\s+of\s+the\s+united\s+states(\s+of\s+america)?\s+(to|on|at|for|in)\b')
   OR (regexp_like(full_text,'\brepresentative\s+(to|on|at)\s+')
    AND NOT regexp_like(full_text,'\brepresentative\s+(to|on|at)\s+(the\s+)?(u\.\s?s\.\s?|united\s+states\s+)?congress\b'))
   OR (regexp_like(full_text,'\brepresentative\s+(of|for|from)\s+')
    AND NOT regexp_like(full_text,'\brepresentative\s+(of|for|from)\s+((the\s+)?(state|commonwealth|territory)\s+of\s+|(the\s+)?(u\.\s?s\.\s?|united\s+states\s+)?congress\b|(the\s+)?(district\s+of\s+columbia|northern\s+mariana\s+islands|(u\.\s?s\.\s+)?virgin\s+islands)\b|(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new\s+hampshire|new\s+jersey|new\s+mexico|new\s+york|north\s+carolina|north\s+dakota|ohio|oklahoma|oregon|pennsylvania|rhode\s+island|south\s+carolina|south\s+dakota|tennessee|texas|utah|vermont|virginia|washington|west\s+virginia|wisconsin|wyoming|american\s+samoa|guam|puerto\s+rico)\b|[a-z]{2}-(\d+|al|at[- ]large)\b|(the\s+)?\d+(st|nd|rd|th|d)?\s+(congressional\s+)?district\b)')),
   false
  ) AS says_non_congressional_rep,
  coalesce(
   regexp_like(full_text,'\b(u\.\s?s\.?|united\s+states|unites\s+states|us)\s+(senator|senate|representative|house(\s+of\s+representatives)?|congress)\b|\bcongress(wo)?man\b|\brepresentatives?\s+in\s+congress\b|\bmembers?\s+of\s+(the\s+)?(u\.\s?s\.?\s+|united\s+states\s+)?congress\b|\bcongressional\s+district\b|\bdelegate\s+(in|to|from|of|for)\b|\bresident\s+commissioner\b|\([a-z]{2}[- ](\d+|al|at[- ]large)\)|\([dri]\s*[-–]\s*[a-z]{2}\)')
   OR regexp_like(titled_raw||' | '||fields,'\b[DRI]\s*[-–]\s*[A-Z]{2}\b'),
   false
  ) AS says_federal_congress,
  -- Strip former/retired/closed-span congressional titles so a current sitting office ('U.S. Senator, Former U.S.
  -- Representative') is detected and never routed through eligible_former.
  regexp_replace(
   regexp_replace(
    full_text,
    '\b(?:(?:former|retired)\s+|ex-)\s*(?:u\.\s?s\.?\s+states|u\.\s?s\.?|united\s+states|us)?\s*(?:senator|representative(?:s?\s+(?:in|to)\s+(?:the\s+)?(?:u\.\s?s\.?\s+|united\s+states\s+|us\s+)?congress)?|congress(?:wo)?man|members?\s+of\s+(?:the\s+)?(?:u\.\s?s\.?\s+|united\s+states\s+|us\s+)?congress|delegate|resident\s+commissioner|speaker\s+of\s+the\s+(?:u\.\s?s\.?\s+)?house|(?:u\.\s?s\.?\s+|united\s+states\s+|us\s+)?(?:senate|house)\s+(?:majority|minority)\s+(?:leader|whip)|(?:u\.\s?s\.?\s+|united\s+states\s+|us\s+)?senate\s+member)(?:\s+and\s+(?:(?:former|retired)\s+|ex-)?(?:u\.\s?s\.?|united\s+states|us)?\s*(?:senator|representative(?:s?\s+in\s+congress)?|congress(?:wo)?man|members?\s+of\s+(?:the\s+)?congress))?\b',
    ' ',
    'g'
   ),
   '\b(?:u\.\s?s\.?|united\s+states|us)\s+(?:senator|representative|congress(?:wo)?man)\b[^|]*(?:\b(?:ret\.?|retired)\b|\b(?:19|20)\d\d\s*[-–]\s*(?:19|20)\d\d\b)|\b(?:u\.\s?s\.?|united\s+states|us)\s+senator\b[^|]*\|\s*retired\b|\bmembers?\s+of\s+(?:the\s+)?(?:u\.\s?s\.?\s+|united\s+states\s+|us\s+)?congress\b[^|]*(?:\b(?:ret\.?|retired)\b|\b(?:19|20)\d\d\s*[-–]\s*(?:19|20)\d\d\b)',
   ' ',
   'g'
  ) AS non_former_text
 FROM tokened
), facts AS (
SELECT side,part,id,person,is_superseded,publisher_id,publisher_member,event_id,package_id,toks,abbreviated,
 part='name' AND regexp_like(full_text,'\bopening statement') AS says_opening,
 part='name' AND trim(fields)='' AND regexp_like(title_words,'\smembers?\s(s\s)?day\s')
  AND NOT regexp_like(title_words,'\sformer\smembers?\s(s\s)?day\s') AS member_day_name_only,
 CASE WHEN part='name' THEN string_to_array(trim(regexp_replace(seat_text,'[^a-z]+',' ','g')),' ') END AS seat_words,
 regexp_like(full_text,'\d(st|nd|rd|th|d)? (congressional )?district\b|\bdistrict,? \d|\([a-z]{2}[- ](\d+|at[- ]large|al)\)|\bdelegate\b|resident commissioner|at[- ]large') AS seat_cue,
 CASE WHEN part='name' AND cardinality(toks)>=2 THEN toks[cast(cardinality(toks) AS BIGINT)] END AS family,
 CASE WHEN part='name' AND cardinality(toks)>=2 THEN array_slice(toks,1,cast(cardinality(toks) AS BIGINT)-1) END AS givens,
 CASE
  WHEN part='name' AND cardinality(toks)=3 AND length(toks[1])>=2 AND length(toks[2])=1 THEN toks[2]
  WHEN side='member' AND part='family' THEN member_mid_init
 END AS mid_init,
 CASE
  WHEN part='name' THEN nullif((regexp_match(raw_folded,'\b(jr|sr|ii|iii|iv)\b'))[1],'')
  WHEN side='member' AND part='family' THEN member_suf_norm
 END AS suf_norm,
 dates,full_text,field_text,titled_raw||' | '||fields AS raw_text,
 says_former,says_state_legislature,says_officer,says_congressional_officer,says_nominee,says_non_congressional_rep,says_federal_congress,
 coalesce(
  regexp_like(non_former_text,'\b(u\.\s?s\.?|united\s+states|us)\s+(senator|congress(wo)?man)\b|\bcongress(wo)?man\b|\brepresentatives?\s+in\s+congress\b|\bmembers?\s+of\s+(the\s+)?(u\.\s?s\.?\s+|united\s+states\s+|us\s+)?congress\b')
  OR (NOT says_non_congressional_rep AND regexp_like(non_former_text,'\b(u\.\s?s\.?|united\s+states|us)\s+representative\b')),
  false
 ) AS says_current_congress_office,
 CASE WHEN regexp_like(full_text,'\bsenator\b|\bunited states senate\b|\bu\.\s?s\.\s?senate\b')
   OR regexp_like(field_lines_folded,'(?m)^\W*sen\.?\W*$')
   OR regexp_like(name_lines_folded,'(?m)^\W*(?:the\s+hon(?:orable|\.)?\s+)?sen\.?\W*$') THEN 'senate'
  WHEN NOT says_non_congressional_rep
   AND regexp_like(name_lines_folded,'(?m)\brepresentatives? in congress\b|\b(u\.\s?s\.?|united states|us)\s+(house of )?representatives?\b|\bcongress(wo)?man\b|\bdelegate (in|to|from|of|for)\b|\bresident commissioner\b|^\W*(?:the\s+hon(?:orable|\.)?\s+)?representative\s*($|,|\(|from\b|in\b)|\brepresentative\s*(\(|from\b)|\bcongressional district\b|^\W*(?:the\s+hon(?:orable|\.)?\s+)?rep\.?\W*$|\([a-z]{2}-(\d+|al|at[- ]large)\)') THEN 'house'
  WHEN regexp_like(full_text,'\b(member of (the )?(united states |u\.\s?s\.\s?)?congress|members? of congress)\b') THEN 'either' END AS chamber,
 CASE WHEN NOT (says_state_legislature OR says_congressional_officer OR says_nominee) THEN
  CASE
   WHEN regexp_like(full_text,'\b(?:(?:former|retired)\s+|ex-)\s*(u\.\s?s\.?\s+states|u\.\s?s\.?|united\s+states|us)?\s*senator\b|\b(u\.\s?s\.?|united\s+states|us)\s+(senator|senate)\b[^|]*[\(,|]?\s*\b(ret\.?|retired)\b|\b(u\.\s?s\.?|united\s+states|us)\s+senator\b[^|]*\|\s*retired\b|\b(?:former\s+|ex-)\s*(u\.\s?s\.?\s+|united\s+states\s+|us\s+)?senate\s+(majority|minority)\s+(leader|whip)\b|\b(?:former\s+|ex-)\s*(u\.\s?s\.?\s+|united\s+states\s+|us\s+)?senate\s+member\b|\bformer\s+(chair(man|woman|person)?|ranking\s+member)\b[^|]*\b(u\.\s?s\.?\s+|united\s+states\s+)?senate\b[^|]*\bcommittee\b|\bformer\s+(chair(man|woman|person)?|ranking\s+member)\s*\|\s*committee\b[^|]*\b(u\.\s?s\.?\s+|united\s+states\s+)?senate\b')
    OR (regexp_like(full_text,'\b(u\.\s?s\.?|united\s+states|us)\s+senator\b') AND regexp_like(full_text,'\b(19|20)\d\d\s*[-–]\s*(19|20)\d\d\b')) THEN 'senate'
   WHEN NOT says_non_congressional_rep AND (
    regexp_like(full_text,'\b(?:(?:former|retired)\s+|ex-)\s*(u\.\s?s\.?|united\s+states|us)?\s*(congress(wo)?man|representatives?\s+(in|to)\s+(the\s+)?(u\.\s?s\.?\s+|united\s+states\s+)?congress|member\s+of\s+the\s+(u\.\s?s\.?|united\s+states|us)\s+house\s+of\s+representatives)\b|\b(?:(?:former|retired)\s+|ex-)\s*(u\.\s?s\.?|united\s+states|us)\s+representatives?\b|\b(?:(?:former|retired)\s+|ex-)\s*representative(?:\s+(?:from|for|in)|,)\s+((the\s+)?(state|commonwealth|territory)\s+of\s+|(the\s+)?(u\.\s?s\.?\s+|united\s+states\s+)?congress\b|(the\s+)?(district\s+of\s+columbia|northern\s+mariana\s+islands|(u\.\s?s\.\s+)?virgin\s+islands)\b|(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new\s+hampshire|new\s+jersey|new\s+mexico|new\s+york|north\s+carolina|north\s+dakota|ohio|oklahoma|oregon|pennsylvania|rhode\s+island|south\s+carolina|south\s+dakota|tennessee|texas|utah|vermont|virginia|washington|west\s+virginia|wisconsin|wyoming|american\s+samoa|guam|puerto\s+rico)\b|[a-z]{2}-(\d+|al|at[- ]large)\b|(the\s+)?\d+(st|nd|rd|th|d)?\s+(congressional\s+)?district\b)|\b(?:(?:former|retired)\s+|ex-)\s*representative\s*\(([dri]\s*[-–]\s*[a-z]{2}|[a-z]{2}[- ](\d+|al|at[- ]large)|[a-z]{2})\)|\b(u\.\s?s\.?|united\s+states|us)\s+(representative|congress(wo)?man|house\s+of\s+representatives)\b[^|]*[\(,|]?\s*\b(ret\.?|retired)\b|\b(?:(?:former|retired)\s+|ex-)\s*(u\.\s?s\.?\s+)?(delegate\s+(from|to|in)\b|resident\s+commissioner\b)|\b(?:former\s+|ex-)\s*(speaker\s+of\s+the\s+(u\.\s?s\.?\s+)?house|house\s+(majority|minority)\s+(leader|whip))\b|\bformer\s+(chair(man|woman|person)?|ranking\s+member)\b[^|]*\b(u\.\s?s\.?\s+|united\s+states\s+)?house\b[^|]*\bcommittee\b')
    OR (regexp_like(full_text,'\b(u\.\s?s\.?|united\s+states|us)\s+(representative|congress(wo)?man)\b|\brepresentatives?\s+in\s+congress\b') AND regexp_like(full_text,'\b(19|20)\d\d\s*[-–]\s*(19|20)\d\d\b'))
   ) THEN 'house'
   WHEN regexp_like(full_text,'\b(?:(?:former|retired)\s+|ex-)\s*(u\.\s?s\.?|united\s+states|us)?\s*members?\s+of\s+(the\s+)?(u\.\s?s\.?|united\s+states|us)?\s*congress\b|\bmembers?\s+of\s+(the\s+)?(u\.\s?s\.?|united\s+states|us)?\s*congress\s*[\(,|]?\s*(ret\.?|retired)\b')
    OR (regexp_like(full_text,'\bmembers?\s+of\s+(the\s+)?(u\.\s?s\.?|united\s+states|us)?\s*congress\b') AND regexp_like(full_text,'\b(19|20)\d\d\s*[-–]\s*(19|20)\d\d\b')) THEN 'either'
  END
 END AS former_chamber,
 -- A congressional role opening a field, with a full first name (witness_member_tiers): chair or ranking member of a
 -- committee, subcommittee, caucus or conference; a committee member; a leadership office. A commission counts only
 -- when the congressional_commissions registry lists it (witness_member_mentions).
 regexp_like(field_lines_folded,'(?m)^\W*(chair(man|woman|person)?|ranking (minority |house |senate )?member|vice[- ]chair\w*|co-?chair\w*)\b[^|]*?(\|[^|]*?)?\b(committee|subcommittee|caucus|conference)\b|\bmember of the (house |senate )?(permanent |special )?(select |joint )?committee\b|\b(speaker of the house|majority leader|minority leader|majority whip|minority whip|democratic leader|republican leader)\b') AS says_role
FROM flags
)
SELECT *,
 side='witness' AND NOT publisher_member AND coalesce(cardinality(dates),0)>0 AND former_chamber IS NULL
  AND NOT (says_former OR says_state_legislature OR says_officer) AS eligible,
 side='witness' AND NOT publisher_member AND NOT is_superseded AND coalesce(cardinality(dates),0)>0
  AND former_chamber IS NOT NULL AND NOT says_current_congress_office
  AND NOT (says_state_legislature OR says_congressional_officer OR says_nominee) AS eligible_former,
 side='witness' AND NOT publisher_member AND NOT is_superseded AND coalesce(cardinality(dates),0)=0
  AND chamber IS NOT NULL AND former_chamber IS NULL AND says_federal_congress
  AND NOT (says_former OR says_state_legislature OR says_officer OR says_nominee OR says_non_congressional_rep) AS eligible_undated
FROM facts

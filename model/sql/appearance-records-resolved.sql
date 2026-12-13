-- Carry live witness_key forward from prior_witnesses by Tier 1 (source, record_sha, source_locator) and
-- Tier 2 (source, occasion, print, normalized name/organization/position, occurrence_ordinal); mint witness-appearance-v3
-- only for genuinely new or re-keyed entries (ct-46f3, ct-960v).
WITH prior_norm AS (
 SELECT
  witness_key,
  occasion,
  source,
  coalesce(package_id,'') AS package_key,
  lower(encode(record_sha,'hex')) AS record_sha_hex,
  source_locator,
  panel_order,
  display_order,
  coalesce(listing_status,'listed') AS listing_status,
  coalesce(trim(regexp_replace(lower(name),'[^\p{L}\p{N}]+',' ','g')),'') AS name_t,
  coalesce(trim(regexp_replace(lower(organization),'[^\p{L}\p{N}]+',' ','g')),'') AS organization_t,
  coalesce(trim(regexp_replace(lower(position),'[^\p{L}\p{N}]+',' ','g')),'') AS position_t
 FROM prior_witnesses
 WHERE witness_key IS NOT NULL
), prior_t1 AS (
 SELECT source,record_sha_hex,source_locator,min(witness_key) AS witness_key
 FROM prior_norm
 WHERE record_sha_hex IS NOT NULL AND source_locator IS NOT NULL
 GROUP BY source,record_sha_hex,source_locator
 HAVING count(*)=1
), occ_t1 AS (
 SELECT source,record_sha_hex,source_locator,min(occ_id) AS occ_id
 FROM appearance_occurrences
 GROUP BY source,record_sha_hex,source_locator
 HAVING count(*)=1
), tier1_carry AS (
 SELECT o.occ_id,p.witness_key,'tier1' AS carry_tier
 FROM prior_t1 p
 JOIN occ_t1 o ON p.source=o.source AND p.record_sha_hex=o.record_sha_hex AND p.source_locator=o.source_locator
), rem_prior AS (
 SELECT p.*
 FROM tier1_carry t1
 RIGHT ANTI JOIN prior_norm p ON t1.witness_key=p.witness_key
), rem_occ AS (
 SELECT o.*
 FROM tier1_carry t1
 RIGHT ANTI JOIN appearance_occurrences o ON t1.occ_id=o.occ_id
), numbered_rem_prior AS (
 SELECT witness_key,source,occasion,package_key,name_t,organization_t,position_t,
  row_number() OVER(
   PARTITION BY source,occasion,package_key,name_t,organization_t,position_t
   ORDER BY (listing_status='listed') DESC,panel_order ASC NULLS LAST,display_order ASC NULLS LAST,source_locator ASC,witness_key ASC
  ) AS grp_rn
 FROM rem_prior
 WHERE name_t<>''
), rem_prior_counts AS (
 SELECT source,occasion,package_key,name_t,organization_t,position_t,max(grp_rn) AS p_grp_cnt
 FROM numbered_rem_prior
 GROUP BY source,occasion,package_key,name_t,organization_t,position_t
), numbered_rem_occ AS (
 SELECT occ_id,source,occasion,package_key,name_t,organization_t,position_t,
  row_number() OVER(
   PARTITION BY source,occasion,package_key,name_t,organization_t,position_t
   ORDER BY (listing_status='listed') DESC,panel_order ASC NULLS LAST,display_order ASC NULLS LAST,source_locator ASC,record_sha_hex ASC
  ) AS grp_rn
 FROM rem_occ
 WHERE name_t<>''
), rem_occ_counts AS (
 SELECT source,occasion,package_key,name_t,organization_t,position_t,max(grp_rn) AS o_grp_cnt
 FROM numbered_rem_occ
 GROUP BY source,occasion,package_key,name_t,organization_t,position_t
), matched_tier2_groups AS (
 SELECT pc.source,pc.occasion,pc.package_key,pc.name_t,pc.organization_t,pc.position_t
 FROM rem_prior_counts pc
 JOIN rem_occ_counts oc
  ON pc.source=oc.source AND pc.occasion=oc.occasion AND pc.package_key=oc.package_key
  AND pc.name_t=oc.name_t AND pc.organization_t=oc.organization_t AND pc.position_t=oc.position_t
  AND pc.p_grp_cnt=oc.o_grp_cnt
), tier2_carry AS (
 SELECT o.occ_id,p.witness_key,'tier2' AS carry_tier
 FROM (matched_tier2_groups g JOIN numbered_rem_prior p
  ON g.source=p.source AND g.occasion=p.occasion AND g.package_key=p.package_key
  AND g.name_t=p.name_t AND g.organization_t=p.organization_t AND g.position_t=p.position_t)
 JOIN numbered_rem_occ o
  ON p.source=o.source AND p.occasion=o.occasion AND p.package_key=o.package_key
  AND p.name_t=o.name_t AND p.organization_t=o.organization_t AND p.position_t=o.position_t
  AND p.grp_rn=o.grp_rn
), carried AS (
 SELECT * FROM tier1_carry
 UNION ALL
 SELECT * FROM tier2_carry
), reserved_keys AS (
 SELECT DISTINCT witness_key AS key FROM prior_witnesses WHERE witness_key IS NOT NULL
 UNION
 SELECT DISTINCT old_key AS key FROM base_witness_key_map WHERE old_key IS NOT NULL
 UNION
 SELECT DISTINCT old_key AS key FROM historical_witness_keys WHERE old_key IS NOT NULL
), with_witness_key AS (
 SELECT
  CASE
   WHEN c.witness_key IS NOT NULL THEN c.witness_key
   WHEN rk.key IS NULL THEN o.v3_key
   ELSE substr(encode(sha256(json_array('witness-appearance-v3-rekey',o.occasion,o.source,o.package_key,o.name_t,o.organization_t,o.position_t,o.occurrence_ordinal,o.record_sha_hex,o.source_locator)),'hex'),1,16)
  END AS witness_key,
  coalesce(c.carry_tier,'minted') AS carry_tier,
  o.*
 FROM reserved_keys rk
 RIGHT JOIN (carried c RIGHT JOIN appearance_occurrences o ON c.occ_id=o.occ_id)
  ON rk.key=o.v3_key
), panel_names AS (
 -- A volume's held dates identify its proceedings, not the day of each
 -- individual witness. Only accept a unique, complete printed name repeated
 -- on a vetted committee roster alongside another agreeing person. No
 -- inference from single surnames, dates, titles or ambiguous repeat visits.
 SELECT p.package_id,h.event_id,m.meeting_date,p.name_t,min(p.occ_id) AS occ_id
 FROM package_meeting_links h
 JOIN meetings_resolved m ON m.event_id=h.event_id
 JOIN appearance_occurrences p ON p.package_id=h.package_id
 JOIN appearance_occurrences a ON a.event_id=h.event_id AND a.name_t=p.name_t
 WHERE NOT h.witness_eligible AND p.source='mods' AND p.event_id IS NULL
  AND p.witness_type IS NULL AND regexp_like(p.name_t,'^[a-z]{2,} .*?[a-z]{2,}$')
  AND a.source IN ('house_xml','congress_gov') AND a.listing_status='listed' AND a.testified IS NOT FALSE
  AND m.meeting_date IS NOT NULL
 GROUP BY p.package_id,h.event_id,m.meeting_date,p.name_t
 HAVING min(p.occ_id)=max(p.occ_id)
), panel_bounds AS (
 -- Aggregate one panel at a time. Keep singletons in the date and
 -- ambiguity checks even though they cannot qualify an occurrence.
 SELECT package_id,event_id,meeting_date,unnest(array_agg(occ_id)) AS occ_id,
  min(name_t)<>max(name_t) AS corroborated
 FROM panel_names
 GROUP BY package_id,event_id,meeting_date
), print_occurrences AS (
 -- When two cohosts file the same joint print, use the lowest matching
 -- event key for precedence only. Retain every linked event on the print.
 SELECT occ_id,min(event_id) AS event_id FROM panel_bounds
 GROUP BY occ_id,package_id
 HAVING min(meeting_date)=max(meeting_date) AND bool_and(corroborated)
  AND (min(event_id)=max(event_id) OR regexp_like(package_id,'^CHRG-[0-9]+jhrg[0-9]+$'))
), reviewed_roles AS (
 -- A speaker can deliver a statement prepared by a different listed person.
 -- Require both occurrences on the same event and bind the decision to both
 -- publisher records. The document match separately verifies the saved PDF.
 SELECT unnest(make_array(a.occ_id,s.occ_id)) AS occ_id,unnest(make_array(false,true)) AS spoke
 FROM document_witness_attributions d
 JOIN appearance_occurrences a ON a.event_id=d.event_id AND a.source=d.source
  AND a.record_sha_hex=d.record_sha AND a.source_locator=d.source_locator
 JOIN appearance_occurrences s ON s.event_id=d.event_id AND s.source='mods'
  AND s.record_sha_hex=d.speaker_record_sha AND s.source_locator=d.speaker_locator
 WHERE d.speaker_record_sha IS NOT NULL AND a.testified IS NULL AND s.testified IS NULL
), speaker_status AS (
 SELECT occ_id,bool_or(spoke) AS spoke FROM reviewed_roles GROUP BY occ_id HAVING bool_and(spoke)=bool_or(spoke)
), raw_link_rows AS (
 SELECT
  witness_key,
  resolved_base,
  unnest(document_links) AS raw_link,
  unnest(range(0,cast(array_length(document_links) AS BIGINT))) AS link_idx
 FROM with_witness_key
 WHERE document_links IS NOT NULL AND coalesce(array_length(document_links),0)>0
), resolved_link_rows AS (
 SELECT
  witness_key,
  link_idx,
  CASE
   WHEN resolved_base IS NOT NULL THEN url_resolve(trim(raw_link),resolved_base)
   WHEN regexp_like(trim(raw_link),'(?i)^https?://') THEN trim(raw_link)
  END AS resolved_url
 FROM raw_link_rows
 WHERE raw_link IS NOT NULL AND trim(raw_link)<>''
), aggregated_links AS (
 SELECT
  witness_key,
  array_agg(resolved_url ORDER BY link_idx) AS document_urls
 FROM resolved_link_rows
 WHERE resolved_url IS NOT NULL AND regexp_like(resolved_url,'(?i)^https?://')
 GROUP BY witness_key
)
SELECT
 w.witness_key,
 coalesce('meeting:'||cast(po.event_id AS VARCHAR),w.occasion) AS occasion,
 w.source,
 arrow_cast(decode(w.record_sha_hex,'hex'),'FixedSizeBinary(32)') AS record_sha,
 w.record_sha_hex,
 w.source_locator,
 w.context_key,
 coalesce(po.event_id,w.event_id) AS event_id,
 w.package_id,
 w.package_key,
 w.page_url,
 w.name_key,
 w.name,
 CASE WHEN w.source='senate_page' AND w.witness_type='directory_evidence'
   AND regexp_like(w.name,'(?i),\s*retired$')
  THEN 'retired' END AS retirement_status,
 CASE WHEN w.source='senate_page' AND w.witness_type='directory_evidence'
   AND regexp_like(w.name,'(?i),\s*retired$')
  THEN regexp_replace(w.name,'(?i),\s*retired$','') END AS display_name,
 w.rank,
 w.credentials,
 w.honorific,
 w.given,
 w.middle,
 w.family,
 w.suffix,
 CASE WHEN c.name IS NULL THEN w.position ELSE c.position END AS position,
 CASE WHEN c.name IS NULL THEN w.organization ELSE c.organization END AS organization,
 CASE WHEN c.name IS NULL THEN w.on_behalf_of ELSE c.on_behalf_of END AS on_behalf_of,
 w.location,
 w.panel,
 w.panel_order,
 w.display_order,
 CASE WHEN postponed.record_sha IS NOT NULL AND w.witness_type IS NULL AND w.testified IS NULL
      THEN 'postponed_listing'
      WHEN sr.spoke=false THEN 'written_statement'
      ELSE w.witness_type END AS witness_type,
 coalesce(sr.spoke,w.testified) AS testified,
 w.bioguide_id,
 CASE WHEN w.witness_type='directory_evidence' THEN al.document_urls END AS directory_urls,
 coalesce(CASE WHEN coalesce(w.witness_type,'')<>'directory_evidence' THEN al.document_urls END,
  arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_urls,
 w.ordinal,
 w.occurrence_ordinal,
 w.name_t,
 -- Keep original normalized fields for historical witness key resolution.
 w.organization_t,
 w.position_t,
 w.carry_tier,
 w.listing_status,
 w.last_listed_on,
 w.unlisted_since,
 w.unlisted_by_record_sha
FROM print_occurrences po RIGHT JOIN (speaker_status sr RIGHT JOIN (postponed_hearing_pages postponed
RIGHT JOIN (aggregated_links al
 RIGHT JOIN (witness_affiliation_corrections c RIGHT JOIN with_witness_key w
  ON c.source=w.source AND c.name=w.name
  AND c.original_position IS NOT DISTINCT FROM w.position
  AND c.original_organization IS NOT DISTINCT FROM w.organization
  AND c.original_on_behalf_of IS NOT DISTINCT FROM w.on_behalf_of) ON w.witness_key=al.witness_key)
 ON w.source='senate_page' AND w.record_sha_hex=postponed.record_sha AND w.page_url=postponed.page_url) ON sr.occ_id=w.occ_id) ON po.occ_id=w.occ_id

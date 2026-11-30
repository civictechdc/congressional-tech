WITH hhrg_slugs AS (
 SELECT DISTINCT
  dm.component,
  smc.event_id,
  regexp_replace(
   lower((regexp_match(sf.filename,'(?i)^(?:[0-9a-f]{64}[.])?(?:HHRG|HMTG)-[0-9]+-[A-Z0-9]+-(?:Wstate|TTF|Bio)-([A-Za-z0-9''-]+)-[0-9]{8}'))[1]),
   '[^a-z0-9]','','g'
  ) AS norm_slug
 FROM document_members dm
 JOIN source_files sf ON sf.source_id=dm.source_id
 JOIN document_witness_single_meeting_components smc ON smc.component=dm.component
 WHERE NOT EXISTS (SELECT 1 FROM document_witness_chrg_components c WHERE c.component=dm.component)
  AND NOT EXISTS (SELECT 1 FROM document_witness_url_matches u WHERE u.component=dm.component)
  AND regexp_like(sf.filename,'(?i)^(?:[0-9a-f]{64}[.])?(?:HHRG|HMTG)-[0-9]+-[A-Z0-9]+-(?:Wstate|TTF|Bio)-[A-Za-z0-9''-]+-[0-9]{8}')
 UNION
 SELECT DISTINCT
  r.component,
  smc.event_id,
  regexp_replace(
   lower((regexp_match(n.filename,'(?i)^(?:[0-9a-f]{64}[.])?(?:HHRG|HMTG)-[0-9]+-[A-Z0-9]+-(?:Wstate|TTF|Bio)-([A-Za-z0-9''-]+)-[0-9]{8}'))[1]),
   '[^a-z0-9]','','g'
  ) AS norm_slug
 FROM saved_recoveries r
 JOIN effective_filenames n ON n.input_id='recovery:'||r.id
 JOIN document_witness_single_meeting_components smc ON smc.component=r.component
 WHERE NOT EXISTS (SELECT 1 FROM document_witness_chrg_components c WHERE c.component=r.component)
  AND NOT EXISTS (SELECT 1 FROM document_witness_url_matches u WHERE u.component=r.component)
  AND regexp_like(n.filename,'(?i)^(?:[0-9a-f]{64}[.])?(?:HHRG|HMTG)-[0-9]+-[A-Z0-9]+-(?:Wstate|TTF|Bio)-[A-Za-z0-9''-]+-[0-9]{8}')
), modern_family_claims AS (
 -- The modern rule uses a surname alone only when it names one witness.
 -- Retain the ambiguous surname as a claim so it also blocks the fallback.
 SELECT event_id,norm_family AS norm_slug,
  CASE WHEN min(witness_key)=max(witness_key) THEN min(witness_key) END AS witness_key
 FROM document_witness_meeting_witnesses
 WHERE norm_family<>''
 GROUP BY event_id,norm_family
), modern_candidates AS (
 SELECT event_id,norm_family_init AS norm_slug,witness_key
 FROM document_witness_meeting_witnesses
 WHERE norm_family_init<>''
 UNION ALL
 SELECT event_id,norm_slug,witness_key FROM modern_family_claims
), historical_candidates AS (
 SELECT event_id,witness_key,unnest(make_array(historical_family,historical_family_init)) AS norm_slug
 FROM document_witness_meeting_witnesses
), slug_claims AS (
 SELECT event_id,norm_slug,0 AS priority,
  CASE WHEN min(witness_key)=max(witness_key) THEN min(witness_key) END AS witness_key
 FROM modern_candidates
 GROUP BY event_id,norm_slug
 UNION ALL
 SELECT event_id,norm_slug,1 AS priority,
  CASE WHEN min(witness_key)=max(witness_key) THEN min(witness_key) END AS witness_key
 FROM historical_candidates
 WHERE norm_slug<>''
 GROUP BY event_id,norm_slug
), component_claims AS (
 -- Several Clerk filenames can serve the same joint statement. Rank spellings for each filename.
 SELECT h.component,c.witness_key,c.priority,
  first_value(c.priority) OVER(PARTITION BY h.component,h.norm_slug ORDER BY c.priority
   ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS preferred
 FROM slug_claims c
 JOIN hhrg_slugs h ON c.event_id=h.event_id AND c.norm_slug=h.norm_slug
), slug_matched_members AS (
 SELECT DISTINCT component,witness_key
 FROM component_claims
 WHERE priority=preferred AND witness_key IS NOT NULL
), chrg_packages AS (
 SELECT DISTINCT component,package_id FROM document_packages WHERE regexp_like(package_id,'(?i)^CHRG-')
 UNION
 SELECT DISTINCT r.component,a.package_id
 FROM saved_recoveries r
 JOIN effective_filenames n ON n.input_id='recovery:'||r.id
 JOIN source_files f ON f.body_sha IS NULL AND f.source_url=r.original_url AND f.filename=n.filename
 JOIN source_annotations a ON f.source_id=a.source_id
 WHERE regexp_like(a.package_id,'(?i)^CHRG-')
)
SELECT component,witness_key FROM document_witness_url_matches
UNION
SELECT component,witness_key FROM slug_matched_members
UNION
SELECT DISTINCT p.component,w.witness_key
FROM chrg_packages p
JOIN appearance_records_resolved w ON w.package_id=p.package_id
WHERE w.package_id IS NOT NULL

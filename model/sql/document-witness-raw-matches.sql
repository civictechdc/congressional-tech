WITH clerk_files AS (
 SELECT dm.component,sf.filename
 FROM document_members dm
 JOIN source_files sf ON sf.source_id=dm.source_id
 UNION ALL
 SELECT r.component,n.filename
 FROM saved_recoveries r
 JOIN effective_filenames n ON n.input_id='recovery:'||r.id
), parsed AS (
 SELECT f.component,smc.event_id,smc.single_meeting,
  regexp_match(f.filename,'(?i)^(?:[0-9a-f]{64}[.])?(?:HHRG|HMTG)-[0-9]+-[A-Z0-9]+-(?:Wstate|TTF|Bio)-([A-Za-z0-9''’ -]+)-[0-9]{8}(.*)$') AS parts
 FROM clerk_files f
 JOIN document_witness_single_meeting_components smc ON smc.component=f.component
 WHERE NOT EXISTS (SELECT 1 FROM document_witness_chrg_components c WHERE c.component=f.component)
  AND NOT EXISTS (SELECT 1 FROM document_witness_url_matches u WHERE u.component=f.component)
), hhrg_slugs AS (
 SELECT DISTINCT component,event_id,regexp_replace(parts[1],'[^A-Za-z0-9]','','g') AS slug,
  NOT regexp_like(parts[1],'[’ ]') AS original_format,
  single_meeting AND regexp_like(parts[2],'(?i)^(?:-U[0-9]+)?[.]pdf$') AS primary_pdf
 FROM parsed WHERE parts[1] IS NOT NULL
), endings AS (
 -- Compare only to this hearing's roster. Keep the case of the remainder:
 -- the MA in CastroMA is a credential, the ma in Obama is not.
 SELECT h.component,h.event_id,h.slug,h.original_format,h.primary_pdf,w.witness_key,w.priority,w.initial,
  substr(h.slug,length(w.family)+1) AS tail,
  substr(h.slug,length(w.family),1) AS boundary
 FROM document_witness_meeting_witnesses w
 JOIN hhrg_slugs h ON w.event_id=h.event_id AND starts_with(lower(h.slug),w.family)
), candidates AS (
 SELECT component,event_id,slug,witness_key,
  CASE WHEN priority<2 AND original_format AND (tail='' OR lower(tail)=initial) THEN priority
   WHEN primary_pdf AND (tail='' OR lower(tail)=initial OR (
    regexp_like(boundary,'[a-z]') AND
    lower(regexp_replace(tail,
     '^(?:PhD|PHD|MD|JD|MPH|RN|PE|Esq|ESQ|MBA|CPA|EdD|EDD|DVM|DDS|DO|DrPH|MA|MSc|MSN|MS|BS|BA|Jr|Sr|JR|SR|III|II|IV|MPA|MPP|MSW|FACS|FACP|FAAP|MEd|DNP|ScD|PharmD|LCSW|PsyD)+','')) IN ('',initial)
   )) THEN 2 END AS priority
 FROM endings
), claims AS (
 -- Joint statements can have several already identified authors, one per
 -- filename. Pool all new spellings across the document before testing uniqueness.
 SELECT component,CASE WHEN priority<2 THEN lower(slug) END AS exact_slug,priority,
  CASE WHEN min(witness_key)=max(witness_key) THEN min(witness_key) END AS witness_key
 FROM candidates WHERE priority IS NOT NULL
 GROUP BY component,event_id,CASE WHEN priority<2 THEN lower(slug) END,priority
), ranked AS (
 -- An ambiguous original spelling still blocks fallback. A new filename
 -- must never add another author to an already identified document.
 SELECT *,first_value(priority) OVER(PARTITION BY component,exact_slug ORDER BY priority
   ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS preferred,
  first_value(priority) OVER(PARTITION BY component ORDER BY priority
   ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS best
 FROM claims
), slug_matched_members AS (
 SELECT DISTINCT component,witness_key
 FROM ranked
 WHERE priority=preferred AND (priority<2 OR best=2) AND witness_key IS NOT NULL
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

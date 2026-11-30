-- A meeting's jacket names a package; a package named anywhere we hold (annotations, document
-- packages, appearance records or a capture address) links when its congress, chamber and jacket match.
-- Joint prints and cross-chamber links need agreement for the specific co-host's sitting.
-- A cross-chamber title match must name the co-hosts, not merely say "joint".
-- Capture addresses are parsed per row and joined to the meetings' small jacket set before any
-- DISTINCT (AGENTS.md candidate rule): DISTINCT over all captures exhausts the aggregate memory cap.
WITH meeting_jackets AS (
 SELECT event_id,congress,unnest(transcript_jackets) AS jacket
 FROM meetings_resolved
 WHERE transcript_jackets IS NOT NULL
), named_packages AS (
 SELECT package_id FROM source_annotations WHERE package_id IS NOT NULL
 UNION ALL
 SELECT package_id FROM document_packages WHERE package_id IS NOT NULL
 UNION ALL
 SELECT nullif(trim(r.package_id),'') AS package_id
 FROM selected_appearance_records r
 WHERE r.status='completed' AND r.package_id IS NOT NULL AND trim(r.package_id)<>''
 UNION ALL
 SELECT (regexp_match(coalesce(c.url,c.requested_url,c.context_url,c.member_path,''),'(?i)(CHRG-[0-9]+[hsj]hrg[0-9]+)'))[1] AS package_id
 FROM captures c
 WHERE regexp_like(coalesce(c.url,c.requested_url,c.context_url,c.member_path,''),'(?i)CHRG-[0-9]+[hsj]hrg[0-9]+')
), parsed_packages AS (
 SELECT package_id,
  try_cast((regexp_match(package_id,'(?i)^CHRG-([0-9]+)([hsj])hrg0*([0-9]+)$'))[1] AS INT) AS congress,
  try_cast((regexp_match(package_id,'(?i)^CHRG-([0-9]+)([hsj])hrg0*([0-9]+)$'))[3] AS BIGINT) AS jacket
 FROM named_packages
 WHERE regexp_like(package_id,'(?i)^CHRG-[0-9]+[hsj]hrg[0-9]+$')
), linked_print_meetings AS (
 SELECT DISTINCT dp.package_id,try_cast(mk.meeting_key AS BIGINT) AS event_id
 FROM document_packages dp
 JOIN (SELECT component,unnest(meeting_keys) AS meeting_key FROM document_metadata WHERE coalesce(cardinality(meeting_keys),0)>0) mk
  ON mk.component=dp.component
 WHERE regexp_like(dp.package_id,'(?i)^CHRG-[0-9]+[hsj]hrg[0-9]+$')
), proposed AS (
 SELECT DISTINCT p.package_id,m.event_id,false AS needs_agreement
 FROM meeting_jackets m
 JOIN parsed_packages p ON p.congress=m.congress AND p.jacket=m.jacket
 UNION ALL
 SELECT package_id,event_id,true FROM meeting_mods_links
 UNION ALL
 SELECT package_id,event_id,true FROM linked_print_meetings
), candidates AS (
 SELECT l.*,m.meeting_date,m.chamber,m.title,
  lower((regexp_match(l.package_id,'(?i)^CHRG-[0-9]+([hsj])hrg[0-9]+$'))[1]) AS chamber_letter
 FROM proposed l JOIN meetings_resolved m ON m.event_id=l.event_id
)
SELECT DISTINCT m.package_id,m.event_id,m.meeting_date,m.chamber
FROM print_meeting_agreement a
RIGHT JOIN candidates m ON a.package_id=m.package_id AND a.event_id=m.event_id
-- Use a non-key column to distinguish an absent agreement after the outer join.
WHERE (NOT m.needs_agreement OR a.basis IS NOT NULL)
 AND (m.chamber IS NULL OR m.chamber_letter IS NULL
   OR (m.chamber='house' AND m.chamber_letter='h')
   OR (m.chamber='senate' AND m.chamber_letter='s')
   OR (m.chamber_letter='j' AND (m.chamber='joint'
       OR (m.chamber IN ('house','senate') AND a.basis IS NOT NULL)))
   OR (a.basis IS NOT NULL
       AND ((m.chamber='house' AND m.chamber_letter='s') OR (m.chamber='senate' AND m.chamber_letter='h'))
       AND (a.basis='witnesses'
         OR (a.basis='title' AND (
           regexp_like(coalesce(m.title,''),'(?i)\b(?:joint\s+house\s+and\s+senate|house\s+and\s+senate\s+(?:vso\s+)?joint|hvac\s*/\s*svac\s+joint)\b')
           OR (m.chamber='house' AND regexp_like(coalesce(m.title,''),
               '(?i)\bjoint\s+[\w\s,]{0,40}\bwith\s+(?:the\s+)?(?:u[.]?s[.]?\s+)?senate\b'))
           OR (m.chamber='senate' AND regexp_like(coalesce(m.title,''),
               '(?i)\bjoint\s+[\w\s,]{0,40}\bwith\s+(?:the\s+)?(?:u[.]?s[.]?\s+)?house\b')))))))

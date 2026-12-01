WITH base_meeting_coverage AS (
{{base_meeting_coverage}}
)
, reviewed_prints(event_id,meeting_day,package_id,body_sha) AS (
 -- These proceedings name witnesses for these sittings. The first two use compilation titles in
 -- MODS, and 80849's cover and MODS give June 25 while the proceedings record July 25.
 -- https://www.govinfo.gov/content/pkg/CHRG-112hhrg72541/pdf/CHRG-112hhrg72541.pdf#page=207
 -- https://www.govinfo.gov/content/pkg/CHRG-112hhrg76517/pdf/CHRG-112hhrg76517.pdf#page=81
 -- https://www.govinfo.gov/content/pkg/CHRG-112hhrg80849/pdf/CHRG-112hhrg80849.pdf#page=5
 VALUES
 (100045,DATE '2011-06-15','CHRG-112hhrg72541','964f8948c31f625c885e19a38244fd32c4740691f294a9e9cd9e2f35a0ef2bdd'),
 (100053,DATE '2012-06-20','CHRG-112hhrg76517','adccca828bb5d90c428dcac5b4863f3de1c6912b41c06a618acfa77865ea330a'),
 (100054,DATE '2012-07-25','CHRG-112hhrg80849','a600af79338071e29eba24fcb61977e89635fc0e6c1de7948013cddb3fe95749')
), verified_sittings AS (
 SELECT DISTINCT m.event_id,true AS witnesses_stated
 FROM reviewed_prints p
 JOIN meetings_export m ON m.event_id=p.event_id AND m.meeting_date=p.meeting_day
 JOIN details d ON d.package_id=p.package_id AND d.saved_body=arrow_cast(decode(p.body_sha,'hex'),'FixedSizeBinary(32)')
 WHERE m.chamber='house' AND m.not_held IS NOT TRUE
)
-- Keep this evidence in coverage until individual witnesses can be assigned to the sitting.
SELECT c.event_id,c.aspect,
 CASE WHEN v.witnesses_stated THEN 'unknown' ELSE c.state END AS state,c.basis,c.count,
 CASE WHEN v.witnesses_stated THEN 'package_witnesses_unattached' ELSE c.reason END AS reason
FROM base_meeting_coverage c
LEFT JOIN verified_sittings v ON c.event_id=v.event_id AND c.aspect='witnesses' AND c.state='not_stated'

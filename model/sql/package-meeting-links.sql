-- A package's video and print stand for a meeting only when its own print records that meeting
-- (print_meeting_agreement: held that day, the same witnesses or, without lists, an agreeing title). A jacket
-- list or a GovInfo eventId alone cannot decide: GPO puts one eventId on several same-day hearings or on the
-- wrong event (330128, 326063), and Congress.gov lists same-day jackets of other hearings (330128 -> 52109).
-- A multi-day print stands for each day's meeting. Its flat witness list supplies
-- event-level evidence only when the print covers one day and one vetted event.
WITH vetted AS (
 SELECT DISTINCT l.package_id,l.event_id
 FROM meeting_transcript_links l
 JOIN print_meeting_agreement a ON a.package_id=l.package_id AND a.event_id=l.event_id
 UNION
 -- A compilation may name only its first event. The complete official
 -- panel (at least two witnesses) on another declared day can establish a
 -- volume link. It does not identify the date or committees of each file.
 SELECT a.package_id,a.event_id
 FROM print_meeting_agreement a
 JOIN meetings_resolved m ON m.event_id=a.event_id
 JOIN package_mods_facts f ON f.package_id=a.package_id
 WHERE cardinality(f.held_dates)>1 AND NOT coalesce(m.not_held,false)
  AND m.chamber='house' AND regexp_like(a.package_id,'^CHRG-[0-9]+hhrg[0-9]+$')
  AND a.panel_agrees
)
SELECT v.package_id,unnest(array_agg(v.event_id)) AS event_id,
 coalesce(count(*)=1 AND bool_or(cardinality(f.held_dates)=1),false) AS witness_eligible
FROM vetted v
LEFT JOIN package_mods_facts f ON f.package_id=v.package_id
GROUP BY v.package_id

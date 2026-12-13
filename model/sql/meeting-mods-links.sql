-- A package whose own MODS names a meeting links to it, as a jacket listed by the meeting does, but only
-- where the print records that meeting (held that day under an agreeing title): GPO's eventId alone is
-- sometimes another same-day hearing's or the wrong event's.
SELECT DISTINCT a.package_id,m.event_id,m.meeting_date,m.chamber
FROM print_meeting_agreement a
JOIN meetings_resolved m ON m.event_id=a.event_id
JOIN package_mods_facts f ON f.package_id=a.package_id
WHERE a.named
 -- A compilation often names only its first sitting. Recover other House
 -- dates only on full agreement with a panel (at least two witnesses), on
 -- a day the print explicitly covers, with no countervailing cancellation.
 OR (cardinality(f.held_dates)>1 AND NOT coalesce(m.not_held,false)
     AND m.chamber='house' AND regexp_like(a.package_id,'^CHRG-[0-9]+hhrg[0-9]+$')
     AND a.panel_agrees)

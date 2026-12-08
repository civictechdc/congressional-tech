-- Deterministic crosswalk from witness_organizations -> organizations.anchor -> spicyentities org_id.
-- Maps authoritative non-conflicted anchor prefixes to canonical SpicyEntities organization identifier
-- systems without fuzzy guessing:
--   fr_agency:<id>                                      -> federal_register_agency
--   wikidata:<QID>                                      -> wikidata_org
--   refspec_target:urn:ref:opm-ehri-agency-subelement:* -> opm_subelement
--   refspec_target:urn:ref:federal-hierarchy-org:*      -> federal_hierarchy_org
-- Standalone builds (empty spicyentities_entity_identifiers) still expose deterministic anchor_system
-- and anchor_identifier columns so downstream consumers can join directly to SpicyEntities seed-v31/v32+.
WITH raw_anchored_orgs AS (
 SELECT
  o.org_id,
  o.display_name,
  o.anchor,
  coalesce(o.has_conflict,false) AS has_conflict,
  CASE
   WHEN coalesce(o.has_conflict,false) THEN cast(NULL AS VARCHAR)
   WHEN starts_with(o.anchor,'fr_agency:') THEN 'federal_register_agency'
   WHEN starts_with(o.anchor,'wikidata:') THEN 'wikidata_org'
   WHEN starts_with(o.anchor,'refspec_target:urn:ref:opm-ehri-agency-subelement:') THEN 'opm_subelement'
   WHEN starts_with(o.anchor,'refspec_target:urn:ref:federal-hierarchy-org:') THEN 'federal_hierarchy_org'
   ELSE cast(NULL AS VARCHAR)
  END AS raw_anchor_system,
  CASE
   WHEN coalesce(o.has_conflict,false) THEN cast(NULL AS VARCHAR)
   WHEN starts_with(o.anchor,'fr_agency:') THEN nullif(trim(substr(o.anchor,length('fr_agency:')+1)),'')
   WHEN starts_with(o.anchor,'wikidata:') THEN nullif(trim(substr(o.anchor,length('wikidata:')+1)),'')
   WHEN starts_with(o.anchor,'refspec_target:urn:ref:opm-ehri-agency-subelement:')
    THEN nullif(trim(substr(o.anchor,length('refspec_target:urn:ref:opm-ehri-agency-subelement:')+1)),'')
   WHEN starts_with(o.anchor,'refspec_target:urn:ref:federal-hierarchy-org:')
    THEN nullif(trim(substr(o.anchor,length('refspec_target:urn:ref:federal-hierarchy-org:')+1)),'')
   ELSE cast(NULL AS VARCHAR)
  END AS anchor_identifier
 FROM organizations o
), anchored_orgs AS (
 SELECT
  org_id,
  display_name,
  anchor,
  has_conflict,
  CASE WHEN anchor_identifier IS NOT NULL THEN raw_anchor_system ELSE cast(NULL AS VARCHAR) END AS anchor_system,
  anchor_identifier
 FROM raw_anchored_orgs
), se_org_raw AS (
 SELECT
  source_system,
  source_identifier,
  org_id AS spicyentities_org_id,
  valid_through IS NULL AS is_active
 FROM spicyentities_entity_identifiers
 WHERE entity_kind='organization'
  AND org_id IS NOT NULL
  AND source_system IN ('federal_register_agency','wikidata_org','opm_subelement','federal_hierarchy_org')
  AND source_identifier IS NOT NULL
), se_org_keys AS (
 SELECT
  source_system,
  source_identifier,
  CASE
   WHEN count(DISTINCT spicyentities_org_id) FILTER (WHERE is_active)=1
    THEN min(spicyentities_org_id) FILTER (WHERE is_active)
   WHEN count(DISTINCT spicyentities_org_id) FILTER (WHERE is_active)=0
    AND count(DISTINCT spicyentities_org_id)=1
    THEN min(spicyentities_org_id)
   ELSE cast(NULL AS VARCHAR)
  END AS spicyentities_org_id,
  CASE
   WHEN count(DISTINCT spicyentities_org_id) FILTER (WHERE is_active)>1
    OR (count(DISTINCT spicyentities_org_id) FILTER (WHERE is_active)=0
     AND count(DISTINCT spicyentities_org_id)>1)
    THEN true
   ELSE false
  END AS is_ambiguous
 FROM se_org_raw
 GROUP BY source_system,source_identifier
), org_crosswalk AS (
 SELECT
  ao.org_id,
  ao.display_name,
  ao.anchor,
  ao.anchor_system,
  ao.anchor_identifier,
  se.spicyentities_org_id,
  CASE
   WHEN ao.anchor_system IS NULL OR ao.anchor_identifier IS NULL THEN 'unanchored'
   WHEN coalesce(se.is_ambiguous,false) THEN 'ambiguous_spicyentities'
   WHEN se.spicyentities_org_id IS NOT NULL THEN 'matched_spicyentities'
   ELSE 'anchor_only'
  END AS crosswalk_status
 FROM se_org_keys se
 RIGHT JOIN anchored_orgs ao
  ON se.source_system=ao.anchor_system AND se.source_identifier=ao.anchor_identifier
)
SELECT
 wo.witness_key,
 wo.field,
 wo.org_id,
 oc.display_name,
 oc.anchor,
 oc.anchor_system,
 oc.anchor_identifier,
 oc.spicyentities_org_id,
 oc.crosswalk_status,
 wo.method,
 wo.score,
 wo.evidence
FROM org_crosswalk oc
JOIN witness_organizations wo ON wo.org_id=oc.org_id

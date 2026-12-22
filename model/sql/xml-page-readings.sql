-- Narrow XML-only projection materialized before pinned_readings releases at page_facts,
-- so final entity_profile_completeness never pins wide readings until job teardown.
SELECT body_sha,parser,status,xml_root
FROM pinned_readings
WHERE parser='xml' AND status IN ('completed','error','size_limit')

-- These exact appearance readers distinguish detail bodies from list pages with no
-- fallback event_id in staging. The SpicyDocs label classifier runs after the
-- reader establishes event_id and collection_state. The retained replay and
-- mainline reader preserve both. Keep earlier pins for retained evidence.
WITH expanded AS (
 SELECT record_sha_hex,parser_version,unnest(meetings) AS m
 FROM selected_meeting_records WHERE source='congress_gov' AND status='completed'
), events AS (
 SELECT decode(record_sha_hex,'hex') AS sha256,parser_version,
  cast(m['congress'] AS INT) AS congress,
  CASE lower(m['chamber']) WHEN 'nochamber' THEN 'joint' ELSE lower(m['chamber']) END AS chamber,
  try_cast(m['event_id'] AS BIGINT) AS event_id
 FROM expanded
), bound AS (
 SELECT c.congress,c.chamber,coalesce(c.event_id,m.event_id) AS event_id,
  c.receipt_key,c.receipt_line,c.capture_index,c.requested_url,c.retrieved_at,
  c.http_status,c.outcome,encode(c.sha256,'hex') AS body_sha256,
  m.parser_version AS meeting_parser_version,a.parser_version AS proof_parser_version,
  c.event_id IS NOT NULL AS detail_attempt,
  CASE
   WHEN c.complete AND c.outcome IN ('stored','unchanged') AND c.http_status BETWEEN 200 AND 299
    AND c.http_status<>202 AND c.route=c.final_route AND m.event_id IS NOT NULL
    AND c.event_id=a.event_id THEN 'successful'
   -- A normal 304 revalidates earlier bytes; it supplies neither new detail proof nor a failure.
   WHEN c.event_id IS NOT NULL AND (c.outcome IN ('failed','request_failed','retry_later','size_limit')
    OR (c.http_status NOT BETWEEN 200 AND 299 AND c.http_status<>304) OR c.complete=false) THEN 'failed'
   WHEN c.event_id IS NULL AND c.complete AND c.outcome IN ('stored','unchanged')
    AND c.http_status BETWEEN 200 AND 299 AND c.http_status<>202 AND c.route=c.final_route
    AND a.parser_version IS NOT NULL AND a.event_id IS NULL AND a.collection_state='absent'
    AND m.event_id IS NOT NULL THEN 'listing'
   ELSE 'unknown'
  END AS state
 FROM congress_gov_routes c
 LEFT JOIN events m ON c.sha256=m.sha256 AND c.congress=m.congress AND c.chamber=m.chamber
  AND (c.event_id IS NULL OR c.event_id=m.event_id)
 LEFT JOIN selected_appearance_records a ON c.sha256=decode(a.record_sha_hex,'hex')
  AND a.source='congress_gov' AND a.status='completed'
  AND a.parser_version IN (
   '4333449972204344c14964786aa9f62337c343f6e61573343bb3ea8678a60a3c',
   '619bf54e299b60434dfe48d2a4600bf670d82c0350d55d2e3270d4aaaa75d55a',
   'c68927acf13bb77322c0d7187cf7ab9f85de6e7bc9104d2d5cc61426d5880d81',
   '6d9460f5ec203c24c508846092505a875710f565e1ff026479b542c7555e7d48',
   'f306c3df6098936b7a336e31e434805d927d4e60c126a5cf3b68a0bc75c831b7',
   '9a23779b06167b68be024096766723ebe46724067d8a7a6eb4faaf573cef3ad3'
  )
)
SELECT DISTINCT * FROM bound WHERE event_id IS NOT NULL

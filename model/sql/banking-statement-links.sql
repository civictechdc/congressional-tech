-- Each retained publisher wrapper and the exact file reached by its reviewed action.
WITH held_wrappers AS (
 SELECT DISTINCT b.wrapper_url,b.file_url,b.file_body_sha,b.review_status,b.review_reason
 FROM banking_statement_documents b
 JOIN good_fetches g ON g.sha256=arrow_cast(decode(b.wrapper_body_sha,'hex'),'FixedSizeBinary(32)') AND g.url=b.wrapper_url
 WHERE g.member_path IS NULL
), statement_urls AS (
 SELECT witness_key,unnest(document_urls) AS wrapper_url
 FROM appearance_records_resolved
 WHERE source='senate_page' AND witness_type='member_statement'
)
SELECT DISTINCT w.witness_key,b.*
FROM statement_urls w JOIN held_wrappers b ON b.wrapper_url=w.wrapper_url

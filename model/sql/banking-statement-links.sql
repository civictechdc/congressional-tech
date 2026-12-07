-- Each retained publisher wrapper and the exact file reached by its reviewed action.
WITH held_wrappers AS (
 SELECT DISTINCT b.wrapper_url,b.file_url,b.file_body_sha,b.review_status,b.review_reason,
  b.hearing_url,b.hearing_body_sha,b.source_locator,b.author_label
 FROM banking_statement_documents b
 JOIN captures c ON c.sha256=arrow_cast(decode(b.wrapper_body_sha,'hex'),'FixedSizeBinary(32)') AND c.url=b.wrapper_url
 WHERE c.mode='fetch' AND c.complete AND c.outcome IN ('stored','unchanged')
  AND c.http_status BETWEEN 200 AND 299 AND c.member_path IS NULL
), statement_urls AS (
 SELECT witness_key,page_url,record_sha_hex,source_locator,name,unnest(document_urls) AS wrapper_url
 FROM appearance_records_resolved
 WHERE source='senate_page' AND witness_type='member_statement'
)
SELECT DISTINCT w.witness_key,b.wrapper_url,b.file_url,b.file_body_sha,b.review_status,b.review_reason
FROM statement_urls w JOIN held_wrappers b ON b.wrapper_url=w.wrapper_url
 AND b.hearing_url=w.page_url AND b.hearing_body_sha=w.record_sha_hex
 AND b.source_locator=w.source_locator AND b.author_label=w.name

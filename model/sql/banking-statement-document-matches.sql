-- The reviewed wrapper action led to this exact publisher file. Verify both
-- bodies are in the selected archive and require an explicit member-statement card.
WITH held_wrappers AS (
 SELECT DISTINCT b.wrapper_url,b.file_url,b.file_body_sha
 FROM banking_statement_documents b
 JOIN good_fetches g ON g.sha256=arrow_cast(decode(b.wrapper_body_sha,'hex'),'FixedSizeBinary(32)') AND g.url=b.wrapper_url
 WHERE g.member_path IS NULL
), statement_urls AS (
 SELECT witness_key,unnest(document_urls) AS wrapper_url
 FROM appearance_records_resolved
 WHERE source='senate_page' AND witness_type='member_statement'
)
SELECT min(w.witness_key) AS witness_key,b.wrapper_url,min(m.component) AS component
FROM statement_urls w
JOIN held_wrappers b ON b.wrapper_url=w.wrapper_url
JOIN source_files f ON f.source_url=b.file_url AND f.body_sha=b.file_body_sha AND f.is_real_file
JOIN document_members m ON m.source_id=f.source_id
GROUP BY b.wrapper_url
HAVING min(m.component)=max(m.component) AND min(w.witness_key)=max(w.witness_key)

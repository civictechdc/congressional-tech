-- Publisher links can point to unrelated files. Attach the exact admitted
-- file only when its own content corroborates the author and the hearing.
SELECT min(b.witness_key) AS witness_key,b.wrapper_url,min(m.component) AS component
FROM banking_statement_links b
JOIN source_files f ON f.source_url=b.file_url AND f.body_sha=b.file_body_sha AND f.is_real_file
JOIN document_members m ON m.source_id=f.source_id
WHERE b.review_status='corroborated'
GROUP BY b.wrapper_url
HAVING min(m.component)=max(m.component) AND min(b.witness_key)=max(b.witness_key)

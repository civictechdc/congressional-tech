WITH witness_doc_urls AS (
 SELECT witness_key,source,witness_type,unnest(document_urls) AS doc_url
 FROM appearance_records_resolved
 WHERE source<>'mods' AND document_urls IS NOT NULL
)
SELECT DISTINCT w.witness_key,k.url_key
FROM witness_doc_urls w
JOIN appearance_url_keys k ON w.doc_url=k.url
WHERE k.error IS NULL AND k.url_key IS NOT NULL
 AND NOT (w.source='senate_page' AND coalesce(w.witness_type,'')='member_statement'
  AND EXISTS (SELECT 1 FROM banking_statement_documents b WHERE b.wrapper_url=w.doc_url))

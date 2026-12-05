SELECT witness_key,array_agg(named_struct('url',wrapper_url,'status',review_status,'reason',review_reason)
 ORDER BY wrapper_url) AS statement_document_reviews
FROM banking_statement_links
GROUP BY witness_key

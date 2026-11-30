-- ct-w0v2. Give each accepted alias at most one verified destination.
SELECT 'c:'||c.component AS left_node,'c:'||a.component AS right_node
FROM (
 SELECT recovered_url,body_sha,bytes,kind,min(component) AS component
 FROM recovery_alias_candidates WHERE is_anchor
 GROUP BY recovered_url,body_sha,bytes,kind HAVING count(*)=1
) a JOIN recovery_alias_candidates c USING (recovered_url,body_sha,bytes,kind)
WHERE c.is_alias

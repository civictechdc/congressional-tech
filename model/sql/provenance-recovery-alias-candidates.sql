-- Repeated receipts for one copy are evidence of the same file. Require a
-- recovery-only component with one original URL and one recovered file.
WITH copies AS (
 SELECT r.component,min(r.original_url) AS original_url,min(r.recovered_url) AS recovered_url,
  min(r.body_sha) AS body_sha,min(r.bytes) AS bytes,min(r.kind) AS kind,
  bool_and((r.recovery_identity_basis='user_accepted_url_variant' AND r.original_url<>r.recovered_url) IS TRUE) AS is_alias,
  bool_and((r.recovery_identity_basis<>'user_accepted_url_variant') IS TRUE) AS is_anchor
 FROM recovered_file_roles v RIGHT JOIN recovery_attachments r
  ON v.original_url=r.original_url AND v.body_sha=r.body_sha
 WHERE {{NON_ARCHIVE_RECOVERY_FILTER}}
 GROUP BY r.component
 HAVING min(r.original_url)=max(r.original_url) AND min(r.recovered_url)=max(r.recovered_url)
  AND min(r.bytes)=max(r.bytes) AND min(r.body_sha)=max(r.body_sha) AND min(r.kind)=max(r.kind)
  AND bool_and((r.original_url IS NOT NULL AND r.recovered_url IS NOT NULL AND r.body_sha IS NOT NULL
   AND r.bytes>0 AND r.kind IN ('recovered_document','full_recording_recovered')) IS TRUE)
  AND bool_and(v.role IS NULL OR v.role='same_document')
), recovery_only AS (
 -- Each surviving group is one component. The original URL cannot point at
 -- another recovery-only component, even if its recovered file differs.
 SELECT min(c.component) AS component,min(c.recovered_url) AS recovered_url,
  min(c.body_sha) AS body_sha,min(c.bytes) AS bytes,min(c.kind) AS kind,
  bool_and(c.is_alias) AS is_alias,bool_and(c.is_anchor) AS is_anchor
 FROM copies c
 LEFT ANTI JOIN (SELECT component FROM component_members WHERE is_real_file) m ON m.component=c.component
 GROUP BY c.original_url HAVING count(*)=1
)
SELECT c.*
FROM recovery_only c JOIN body_evidence b ON b.body_sha=c.body_sha AND b.original_size=c.bytes
LEFT ANTI JOIN unusable_downloads u ON u.body_sha=c.body_sha
WHERE c.is_alias OR c.is_anchor

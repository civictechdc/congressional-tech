-- Same-person given-name agreement shared by print_meeting_agreement, witness_precedence, witness_key_map,
-- and witness_member_candidates (ct-kw85):
--   strict:        equal as written or through person_nicknames (Tom / Thomas, Bob / Robert)
--   full_match:    strict, shared first three letters, or one edit when both have 6+ characters
--   initial_match: not full_match, and one side is a single-letter initial matching the other's first letter
WITH edit_keys AS (
 -- Disjoint 3-letter ends guarantee that a one-edit pair of long names shares a bucket.
 SELECT given,len,
  unnest(make_array('p3:'||p3,'s3:'||substr(given,len-2,3))) AS key
 FROM person_given_tokens WHERE len>=6
), raw_pairs AS (
 SELECT a.given AS left_given,b.given AS right_given,true AS strict,true AS full_match,false AS initial_match
 FROM person_given_tokens a JOIN person_given_tokens b ON a.canon=b.canon
 UNION ALL
 SELECT a.given,b.given,false AS strict,true AS full_match,false AS initial_match
 FROM (SELECT given,p3 FROM person_given_tokens WHERE p3 IS NOT NULL) a
 JOIN (SELECT given,p3 FROM person_given_tokens WHERE p3 IS NOT NULL) b ON a.p3=b.p3
 UNION ALL
 SELECT a.given,b.given,false AS strict,true AS full_match,false AS initial_match
 FROM edit_keys a
 JOIN (SELECT given,key,unnest(make_array(len-1,len,len+1)) AS target_len FROM edit_keys) b
 ON a.key=b.key AND a.len=b.target_len AND a.given<>b.given
 WHERE levenshtein(a.given,b.given)<=1
 UNION ALL
 SELECT a.given,b.given,false AS strict,false AS full_match,true AS initial_match
 FROM (SELECT given,p1 FROM person_given_tokens WHERE len=1) a JOIN person_given_tokens b ON a.p1=b.p1
 UNION ALL
 SELECT a.given,b.given,false AS strict,false AS full_match,true AS initial_match
 FROM (SELECT given,p1 FROM person_given_tokens WHERE len=1) b JOIN person_given_tokens a ON a.p1=b.p1
)
SELECT left_given,right_given,
 bool_or(strict) AS strict,
 bool_or(full_match) AS full_match,
 bool_or(initial_match) AND NOT bool_or(full_match) AS initial_match
FROM raw_pairs
GROUP BY left_given,right_given

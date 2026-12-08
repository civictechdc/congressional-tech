-- C5 attachment rule (ct-8pbz): which appearance, if any, a document's verified claims describe.
-- Runs in the pinned DocSpec engine after the shared CT name steps (person-nicknames, appearance-people,
-- person-given-tokens, person-same-family, person-given-matches), which attach.py loads unchanged from
-- model/sql. Inputs: links (document -> witness_key, from detail.witness_keys or a planted control),
-- subjects and claims (verifier output), and the release's witnesses, meetings and detail tables.
-- Only the model's input text and its verified quotes count as evidence about the subject; filename and
-- link metadata only say which appearance to test.

-- step: appearances
-- Each linked witness_key followed through superseded_by (CT's carried-key redirect) to its live row.
-- The appearance date is its meeting's date, else the date of the hearing print of its package.
WITH linked AS (SELECT DISTINCT witness_key FROM links),
w AS (
 SELECT w.witness_key, w.superseded_by, w.name, w.organization, w.position, w.source, w.occasion,
  w.event_id, w.package_id, w.person_key, w.record_sha, w.source_locator
 FROM release_witnesses w
), resolved AS (
 SELECT l.witness_key AS linked_key, coalesce(w1.superseded_by, l.witness_key) AS witness_key
 FROM linked l LEFT JOIN w w1 ON w1.witness_key = l.witness_key
), print_dates AS (
 SELECT package_id, min(document_date) AS print_date FROM release_detail
 WHERE package_id IS NOT NULL AND array_has(document_kind, 'published-hearing') GROUP BY package_id
)
SELECT r.linked_key, w.witness_key, w.name, w.organization, w.position, w.source, w.occasion, w.person_key,
 encode(w.record_sha, 'hex') AS record_sha, w.source_locator,
 coalesce(m.meeting_date, p.print_date) AS appearance_date
FROM resolved r
JOIN w ON w.witness_key = r.witness_key
LEFT JOIN release_meetings m ON m.event_id = w.event_id
LEFT JOIN print_dates p ON p.package_id = w.package_id

-- step: selected_appearance_records
-- Shape the two name sources the shared appearance_people step parses: each appearance's published name
-- (under its own source, so the MODS layout rules apply as they do in CT) and each grounded subject quote,
-- its line breaks collapsed to spaces (the shared step deletes a newline, joining "Mark\nWallace").
SELECT 'w:' || witness_key AS record_sha_hex, source, CAST(NULL AS BIGINT) AS event_id,
 CAST(NULL AS VARCHAR) AS package_id, 'completed' AS status,
 make_array(named_struct('name', name, 'name_key', CAST(NULL AS VARCHAR), 'witness_type', CAST(NULL AS VARCHAR))) AS appearances
FROM (SELECT DISTINCT witness_key, source, name FROM appearances WHERE name IS NOT NULL)
UNION ALL
SELECT 's:' || body_sha || ':' || CAST(subject_index AS VARCHAR), 'subject', CAST(NULL AS BIGINT),
 CAST(NULL AS VARCHAR), 'completed',
 make_array(named_struct('name', regexp_replace(verbatim, '\s+', ' ', 'g'), 'name_key', CAST(NULL AS VARCHAR),
  'witness_type', CAST(NULL AS VARCHAR)))
FROM subjects WHERE grounded

-- step: spicy_members
SELECT CAST(NULL AS VARCHAR) AS bioguide_id, CAST(NULL AS VARCHAR) AS name_first,
 CAST(NULL AS VARCHAR) AS name_nickname, CAST(NULL AS VARCHAR) AS name_middle,
 CAST(NULL AS VARCHAR) AS name_official_full
WHERE false

-- step: stated_marks
-- Stated middle initials and generational suffixes, the two marks CT's person rule refuses to join across
-- (witness-person-facts.sql middle_norm/suffix_norm). Only a stated pair that differs is a clash.
WITH raw AS (
 SELECT 'w:' || witness_key AS id, name FROM (SELECT DISTINCT witness_key, name FROM appearances)
 UNION ALL
 SELECT 's:' || body_sha || ':' || CAST(subject_index AS VARCHAR), verbatim FROM subjects WHERE grounded
), cleaned AS (
 -- Accents fold first (the appearance-people fold), so "Fermín" never leaves a one-letter "n" behind.
 SELECT id,
  regexp_replace(translate(lower(regexp_replace(coalesce(name, ''), '\([^)]*\)', ' ', 'g')),
   'áàâäãåāăąéèêëēėęěíìîïīįóòôöõøōőúùûüūůűñńçćčýÿšśžźżłđ', 'aaaaaaaaaeeeeeeeeiiiiiioooooooouuuuuuunncccyysszzzld'),
   '[^a-z ,]+', ' ', 'g') AS n
 FROM raw
), toks AS (
 SELECT id, n,
  array_except(string_to_array(trim(regexp_replace(split_part(n, ',', 1), '\s+', ' ', 'g')), ' '),
   make_array('', 'mr', 'mrs', 'ms', 'miss', 'mx', 'dr', 'hon', 'honorable', 'the', 'rev', 'jr', 'sr', 'ii', 'iii',
    'iv', 'md', 'phd', 'esq', 'ret')) AS t
 FROM cleaned
)
SELECT id,
 CASE WHEN regexp_like(n, '\b(jr|junior)\b') THEN 'jr' WHEN regexp_like(n, '\b(sr|senior)\b') THEN 'sr'
  WHEN regexp_like(n, '\biii\b') THEN 'iii' WHEN regexp_like(n, '\bii\b') THEN 'ii'
  WHEN regexp_like(n, '\biv\b') THEN 'iv' END AS suffix,
 CASE WHEN cardinality(t) >= 3 THEN nullif(regexp_replace(regexp_replace(
  array_to_string(array_slice(t, 2, CAST(cardinality(t) AS BIGINT) - 1), ' '), '\b\w{2,}\b', ' ', 'g'), '\s+', '', 'g'), '') END AS middle
FROM toks

-- step: name_agreement
-- Subject quote vs appearance name, judged by the shared steps: family names agree (equal, or one edit
-- in 5+ letters), given names agree in full or one is a matching initial, and no stated mark clashes.
WITH pairs AS (
 SELECT DISTINCT l.body_sha, s.subject_index, a.linked_key, a.witness_key
 FROM links l JOIN appearances a ON a.linked_key = l.witness_key
 JOIN subjects s ON s.body_sha = l.body_sha AND s.grounded
), joined AS (
 SELECT p.*, sp.family AS s_family, sp.given AS s_given, ap.family AS a_family, ap.given AS a_given,
  sm.middle AS s_middle, sm.suffix AS s_suffix, am.middle AS a_middle, am.suffix AS a_suffix
 FROM pairs p
 LEFT JOIN appearance_people sp ON sp.record_sha_hex = 's:' || p.body_sha || ':' || CAST(p.subject_index AS VARCHAR)
 LEFT JOIN appearance_people ap ON ap.record_sha_hex = 'w:' || p.witness_key
 LEFT JOIN stated_marks sm ON sm.id = 's:' || p.body_sha || ':' || CAST(p.subject_index AS VARCHAR)
 LEFT JOIN stated_marks am ON am.id = 'w:' || p.witness_key
)
SELECT j.body_sha, j.subject_index, j.linked_key, j.witness_key,
 (f1.left_family IS NOT NULL OR f2.left_family IS NOT NULL) AS family_ok,
 coalesce(g.full_match OR g.initial_match, false) AS given_ok,
 coalesce(j.s_middle <> j.a_middle, false) AS middle_clash,
 coalesce(j.s_suffix <> j.a_suffix, false) AS suffix_clash
FROM joined j
LEFT JOIN person_same_family f1 ON f1.left_family = j.s_family AND f1.right_family = j.a_family
LEFT JOIN person_same_family f2 ON f2.left_family = j.a_family AND f2.right_family = j.s_family
LEFT JOIN person_given_matches g ON g.left_given = j.s_given AND g.right_given = j.a_given

-- step: org_tokens
-- Organisation strings as content-word sets. A parenthetical acronym is dropped; a bare acronym (the whole
-- string is 2-8 capitals) is marked and never agrees with anything, so "ABA" decides nothing.
WITH raw AS (
 SELECT 'a:' || witness_key AS id, coalesce(nullif(trim(organization), ''), position) AS org
 FROM (SELECT DISTINCT witness_key, organization, position FROM appearances)
 UNION ALL
 -- A parenthetical common name that is not an acronym ("(Amtrak)") is a second form of the same name.
 SELECT 'p:' || witness_key, regexp_match(organization, '\(([^)]*)\)')[1]
 FROM (SELECT DISTINCT witness_key, organization FROM appearances)
 WHERE regexp_like(organization, '\([^)]*[a-z][^)]*\)')
 UNION ALL
 SELECT DISTINCT 'c:' || body_sha || ':' || CAST(claim_index AS VARCHAR),
  coalesce(nullif(trim(normalized_organization), ''), organization)
 FROM claims
 WHERE verified AND type IN ('employment', 'represented_entity')
  AND coalesce(nullif(trim(normalized_organization), ''), organization) IS NOT NULL
 UNION ALL
 SELECT DISTINCT 'cp:' || body_sha || ':' || CAST(claim_index AS VARCHAR), normalized_parent_body
 FROM claims
 WHERE verified AND type IN ('employment', 'represented_entity') AND nullif(trim(normalized_parent_body), '') IS NOT NULL
)
SELECT id, regexp_like(trim(coalesce(org, '')), '^[A-Z][A-Z&. ]{1,7}$') AS bare_acronym,
 array_distinct(array_except(string_to_array(trim(regexp_replace(lower(regexp_replace(coalesce(org, ''),
  '\([^)]*\)', ' ', 'g')), '[^a-z0-9]+', ' ', 'g')), ' '),
  make_array('', 'the', 'of', 'and', 'for', 'on', 'in', 'at', 'to', 'a', 'an', 'u', 's', 'us', 'inc', 'llc', 'llp'))) AS t
FROM raw

-- step: doc_tokens
-- The words of each document's text, for the text-presence test below.
SELECT DISTINCT body_sha, tok FROM (
 SELECT body_sha, unnest(string_to_array(regexp_replace(lower(text), '[^a-z0-9]+', ' ', 'g'), ' ')) AS tok FROM texts
) WHERE tok <> ''

-- step: org_agreement
-- Is the appearance's committee-asserted affiliation (organisation, else position) corroborated by the
-- document? Either (a) a verified employment or represented-entity claim agrees with it -- equal word sets,
-- containment with 2+ shared words, or Jaccard >= 0.6 with 2+ shared words -- or (b) every content word of
-- it occurs in the document's own text (2+ words, or one word of 4+ letters). A bare acronym never agrees.
WITH linked AS (
 SELECT DISTINCT n.body_sha, n.witness_key FROM name_agreement n
), claim_pairs AS (
 SELECT DISTINCT l.body_sha, l.witness_key, c.claim_index, 'c:' || c.body_sha || ':' || CAST(c.claim_index AS VARCHAR) AS claim_org_id
 FROM linked l JOIN claims c ON c.body_sha = l.body_sha AND c.verified
  AND c.type IN ('employment', 'represented_entity')
  AND coalesce(nullif(trim(c.normalized_organization), ''), c.organization) IS NOT NULL
 UNION ALL
 SELECT DISTINCT l.body_sha, l.witness_key, c.claim_index, 'cp:' || c.body_sha || ':' || CAST(c.claim_index AS VARCHAR) AS claim_org_id
 FROM linked l JOIN claims c ON c.body_sha = l.body_sha AND c.verified
  AND c.type IN ('employment', 'represented_entity')
  AND nullif(trim(c.normalized_parent_body), '') IS NOT NULL
), scored AS (
 SELECT p.*, a.bare_acronym OR b.bare_acronym AS acronym,
  cardinality(array_intersect(a.t, b.t)) AS inter, cardinality(array_union(a.t, b.t)) AS uni,
  least(cardinality(a.t), cardinality(b.t)) AS smaller
 FROM claim_pairs p
 JOIN org_tokens a ON a.id = 'a:' || p.witness_key
 JOIN org_tokens b ON b.id = p.claim_org_id
), by_claim AS (
 SELECT body_sha, witness_key, claim_index,
  bool_or(NOT acronym AND smaller >= 1 AND (
   (inter = uni) OR (inter = smaller AND inter >= 2) OR (inter >= 2 AND 10 * inter >= 6 * uni))) AS ok
 FROM scored
 GROUP BY body_sha, witness_key, claim_index
), aff_words AS (
 SELECT l.body_sha, l.witness_key, a.id AS form, a.bare_acronym, a.t, unnest(a.t) AS w
 FROM linked l JOIN org_tokens a ON a.id IN ('a:' || l.witness_key, 'p:' || l.witness_key) WHERE cardinality(a.t) > 0
), by_form AS (
 SELECT f.body_sha, f.witness_key, f.form,
  bool_and(d.tok IS NOT NULL) AND NOT bool_or(f.bare_acronym)
   AND (max(cardinality(f.t)) >= 2 OR max(length(f.w)) >= 4) AS ok
 FROM aff_words f LEFT JOIN doc_tokens d ON d.body_sha = f.body_sha AND d.tok = f.w
 GROUP BY f.body_sha, f.witness_key, f.form
), by_text AS (
 SELECT body_sha, witness_key, bool_or(ok) AS text_ok FROM by_form GROUP BY body_sha, witness_key
)
SELECT l.body_sha, l.witness_key,
 coalesce(c.claim_ok, false) OR coalesce(t.text_ok, false) AS org_ok,
 coalesce(c.claim_ok, false) AS org_ok_by_claim, coalesce(t.text_ok, false) AS org_ok_by_text, c.agreeing_claims
FROM linked l
LEFT JOIN (SELECT body_sha, witness_key, bool_or(ok) AS claim_ok,
           array_agg(claim_index ORDER BY claim_index) FILTER (WHERE ok) AS agreeing_claims
           FROM by_claim GROUP BY body_sha, witness_key) c ON c.body_sha = l.body_sha AND c.witness_key = l.witness_key
LEFT JOIN by_text t ON t.body_sha = l.body_sha AND t.witness_key = l.witness_key

-- step: dispositions
-- One disposition per (document, linked appearance, control). Order of reasons: no usable subject, more
-- than one subject, name disagreement or a stated-mark clash, no committee organisation to corroborate,
-- organisation not corroborated, document dated more than 45 days from the appearance.
WITH doc AS (
 SELECT body_sha, max(document_type) AS document_type, sum(CASE WHEN grounded THEN 1 ELSE 0 END) AS n_grounded
 FROM subjects GROUP BY body_sha
), base AS (
 SELECT l.link_id, l.control_id, l.body_sha, l.link_key, l.witness_key AS linked_key, l.document_date,
  a.witness_key, a.name, a.organization, a.position, a.source, a.occasion, a.person_key, a.record_sha,
  a.source_locator, a.appearance_date, d.document_type, coalesce(d.n_grounded, 0) AS n_grounded
 FROM links l LEFT JOIN appearances a ON a.linked_key = l.witness_key LEFT JOIN doc d ON d.body_sha = l.body_sha
), named AS (
 SELECT b.*, n.subject_index, coalesce(n.family_ok, false) AS family_ok, coalesce(n.given_ok, false) AS given_ok,
  coalesce(n.middle_clash, false) AS middle_clash, coalesce(n.suffix_clash, false) AS suffix_clash,
  coalesce(o.org_ok, false) AS org_ok, o.org_ok_by_claim, o.org_ok_by_text, o.agreeing_claims
 FROM base b
 LEFT JOIN name_agreement n ON n.body_sha = b.body_sha AND n.linked_key = b.linked_key AND b.n_grounded = 1
 LEFT JOIN org_agreement o ON o.body_sha = b.body_sha AND o.witness_key = b.witness_key
)
SELECT link_id, control_id, body_sha, link_key, linked_key, witness_key, person_key, name, organization, position,
 source, occasion, record_sha, source_locator, CAST(appearance_date AS VARCHAR) AS as_of,
 CAST(document_date AS VARCHAR) AS document_date, subject_index, agreeing_claims, org_ok_by_claim, org_ok_by_text,
 CASE
  WHEN witness_key IS NULL THEN 'unresolved_subject'
  WHEN n_grounded = 0 OR document_type = 'other' THEN 'unresolved_subject'
  WHEN n_grounded > 1 THEN 'unresolved_multiple_subjects'
  WHEN NOT (family_ok AND given_ok) OR middle_clash OR suffix_clash THEN 'unresolved_subject'
  WHEN nullif(trim(coalesce(nullif(trim(organization), ''), position, '')), '') IS NULL THEN 'unresolved_subject'
  WHEN NOT org_ok THEN 'unresolved_subject'
  WHEN appearance_date IS NULL OR document_date IS NULL
   OR abs(date_part('epoch', CAST(document_date AS TIMESTAMP)) - date_part('epoch', CAST(appearance_date AS TIMESTAMP))) > 45 * 86400
   THEN 'unresolved_subject'
  ELSE 'accepted_at_appearance' END AS disposition,
 CASE
  WHEN witness_key IS NULL THEN 'appearance_not_in_release'
  WHEN n_grounded = 0 THEN 'no_grounded_subject'
  WHEN document_type = 'other' THEN 'not_a_biography_or_form'
  WHEN n_grounded > 1 THEN 'several_subjects'
  WHEN middle_clash THEN 'middle_initial_clash'
  WHEN suffix_clash THEN 'suffix_clash'
  WHEN NOT family_ok THEN 'family_name_differs'
  WHEN NOT given_ok THEN 'given_name_differs'
  WHEN nullif(trim(coalesce(nullif(trim(organization), ''), position, '')), '') IS NULL THEN 'no_committee_affiliation'
  WHEN NOT org_ok THEN 'organization_not_corroborated'
  WHEN appearance_date IS NULL OR document_date IS NULL THEN 'date_unknown'
  WHEN abs(date_part('epoch', CAST(document_date AS TIMESTAMP)) - date_part('epoch', CAST(appearance_date AS TIMESTAMP))) > 45 * 86400
   THEN 'document_date_far_from_appearance'
  END AS reason
FROM named

-- step: claim_dispositions
-- Every proposed claim gets one disposition per (document, appearance): verified claims inherit the
-- document's; a claim the verifier rejected is rejected_ungrounded whatever the attachment.
SELECT d.link_id, d.control_id, d.witness_key, d.as_of, c.body_sha, c.claim_index,
 CASE WHEN NOT c.verified THEN 'rejected_ungrounded' ELSE d.disposition END AS disposition,
 CASE WHEN NOT c.verified THEN array_to_string(c.reasons, ',') ELSE d.reason END AS reason
FROM dispositions d JOIN claims c ON c.body_sha = d.body_sha

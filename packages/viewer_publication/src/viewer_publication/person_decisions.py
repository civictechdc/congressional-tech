"""Evidence bindings for the reviewed SpicyEntities v41 appearance assignments."""

import hashlib
import json
import re


PREFIX = "ct-spicyentities-v41-"
POLICY = "person-spicyentities-v41"
# Independently reproduced from the pinned hearings, SpicyEntities v41 and reviewed originals
# by scripts/measure/witness_directory_identity.py. Historical decisions use their own policies.
QUALIFIED_V41_SHA256 = (
    "b55943ccfb7de98c189b8f2151a896bac4420990973f4683f22f3f9e9626ea82"
)
QUALIFIED_FIELDS = ("decision_id", "witness_key", "target_key", "candidate_digest")
REFERENCE_ROLES = {"appearance", "source", "target"}


def decision_digest(row):
    data = {field: value for field, value in row.items() if field != "candidate_digest"}
    canonical = json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def validate_qualified_batch(rows):
    # Pin the originally accepted evidence. A later explicit revocation can retire an assignment.
    reviewed = sorted(
        (
            r
            for r in rows
            if r.get("action") == "accepted" and r.get("policy_version") == POLICY
        ),
        key=lambda r: r["decision_id"],
    )
    lines = ["|".join(row[field] for field in QUALIFIED_FIELDS) for row in reviewed]
    if hashlib.sha256("\n".join(lines).encode()).hexdigest() != QUALIFIED_V41_SHA256:
        raise ValueError(
            "SpicyEntities v41 assignments differ from the independently qualified batch"
        )


def unqualified_batch_sql():
    fields = "||'|'||".join(QUALIFIED_FIELDS)
    return f"""SELECT CASE WHEN encode(sha256(coalesce(
        string_agg({fields}, chr(10) ORDER BY decision_id), '')), 'hex') = '{QUALIFIED_V41_SHA256}'
        THEN 0 ELSE 1 END FROM person_decisions WHERE policy_version='{POLICY}' AND action='accepted'"""


def validate_bound_decision(row):
    refs = row.get("review_refs")
    if (
        row.get("decision_id") != PREFIX + str(row.get("witness_key"))
        or row.get("policy_version") != POLICY
        or row.get("action") != "accepted"
        or row.get("kind") != "merge"
        or not isinstance(refs, list)
        or len(refs) != 3
        or row.get("candidate_digest") != decision_digest(row)
    ):
        raise ValueError(
            "Invalid evidence digest or binding for reviewed witness assignment"
        )
    keyed = {}
    for ref in refs:
        if (
            not isinstance(ref, dict)
            or set(ref)
            != {
                "role",
                "witness_key",
                "prior_person_key",
                "record_sha",
                "source_locator",
            }
            or not re.fullmatch(r"[0-9a-f]{16}", str(ref["witness_key"]))
            or not re.fullmatch(
                r"(?:[0-9a-f]{16}|[A-Z][0-9]{6})", str(ref["prior_person_key"])
            )
            or not re.fullmatch(r"[0-9a-f]{64}", str(ref["record_sha"]))
            or not isinstance(ref["source_locator"], str)
            or not ref["source_locator"].strip()
        ):
            raise ValueError("Invalid source reference for reviewed witness assignment")
        keyed[ref["role"]] = ref
    if (
        set(keyed) != REFERENCE_ROLES
        or keyed["appearance"]["witness_key"] != row["witness_key"]
        or keyed["appearance"]["prior_person_key"]
        != keyed["source"]["prior_person_key"]
        or keyed["target"]["prior_person_key"] != row.get("target_key")
        or keyed["appearance"]["prior_person_key"] == row.get("target_key")
    ):
        raise ValueError(
            "Reviewed witness references disagree with the source or target assignment"
        )


def mismatched_reviewed_sources_sql(with_prior):
    # A partial archive can omit an entire reviewed group. If any reference occurs in this
    # archive or its prior release, every source citation and its resulting assignment must agree.
    prior_join = (
        "LEFT JOIN prior_witnesses p ON p.witness_key=r.ref['witness_key']"
        if with_prior
        else ""
    )
    prior_mismatch = (
        " OR (p.person_key IS NOT NULL AND p.person_key<>r.ref['prior_person_key'] "
        "AND p.person_key<>r.target_key)"
        if with_prior
        else ""
    )
    observed = " OR p.witness_key IS NOT NULL" if with_prior else ""
    return f"""SELECT count(*) FROM (
        SELECT r.decision_id
        FROM (
            SELECT d.decision_id,d.target_key,unnest(d.review_refs) AS ref FROM person_decisions d
            WHERE d.policy_version='{POLICY}' AND d.action='accepted'
              AND NOT EXISTS (SELECT 1 FROM person_decisions rev WHERE rev.action='revoked' AND rev.target_key=d.decision_id)
        ) r LEFT JOIN witnesses_export w ON w.witness_key=r.ref['witness_key'] {prior_join}
        GROUP BY r.decision_id
        HAVING bool_or(w.witness_key IS NOT NULL{observed}) AND bool_or(
            w.witness_key IS NULL OR w.person_key IS DISTINCT FROM r.target_key OR w.superseded_by IS NOT NULL
            OR encode(w.record_sha,'hex') IS DISTINCT FROM r.ref['record_sha']
            OR w.source_locator IS DISTINCT FROM r.ref['source_locator']{prior_mismatch})
    ) invalid_reviews"""

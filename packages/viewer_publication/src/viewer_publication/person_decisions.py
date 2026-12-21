"""Evidence bindings for independently qualified witness appearance assignments."""

import hashlib
import json
import re
from pathlib import Path


PREFIX = "ct-spicyentities-v41-"
POLICY = "person-spicyentities-v41"
PAIRS_PREFIX = "ct-reviewed-witness-pairs-"
PAIRS_POLICY = "person-reviewed-witness-pairs-v1"
CLEARED_POLICY = "person-reviewed-witness-pairs-v2"
MEASURE = Path(__file__).resolve().parents[4] / "scripts/measure"
CLEARANCE_FILE_SHA256 = (
    "a45f6851c35746196b4e02da3b7c9284559f6cf92282386aae65eb39adf9a7a7"
)
# Independently reproduced from the pinned hearings, SpicyEntities v41 and reviewed originals
# by scripts/measure/witness_directory_identity.py. Historical decisions use their own policies.
QUALIFIED_V41_SHA256 = (
    "b55943ccfb7de98c189b8f2151a896bac4420990973f4683f22f3f9e9626ea82"
)
QUALIFIED_PAIRS_SHA256 = (
    "d2a24086ceb85cc9efa5cdc23e8fcfb3c21f3a50e5467ede240c003ae756792c"
)
QUALIFIED_BATCHES = {
    POLICY: (PREFIX, QUALIFIED_V41_SHA256, 276),
    PAIRS_POLICY: (PAIRS_PREFIX, QUALIFIED_PAIRS_SHA256, 5),
    # Individual source, roster and destination references for contextual reviews.
    "person-reviewed-context-v1": (
        "ct-reviewed-context-",
        "66e3c48c38537f00936e1d464f713fd7a97235fade91b73f4f31951ea957216c",
        27,
    ),
    # Independent clearance and original evidence for the Whelan roster entries.
    CLEARED_POLICY: (
        "ct-reviewed-witness-v2-",
        "54b3791a937d0c94576230d70d52789926a925e0cffd0b1499f0ace9510303ae",
        1,
    ),
}
QUALIFIED_FIELDS = ("decision_id", "witness_key", "target_key", "candidate_digest")
REFERENCE_ROLES = {"appearance", "source", "target"}


def decision_digest(row):
    data = {field: value for field, value in row.items() if field != "candidate_digest"}
    canonical = json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _clearance():
    """Verify the tracked receipt without exposing private audit inputs on the publisher."""
    try:
        data = (MEASURE / "fixtures/reviewed-witness-pairs-v2.json").read_bytes()
        # Match witness_ownership_audit.policy_digest without importing scripts under -I.
        policy = hashlib.sha256()
        for module in ("witness_ownership_audit.py", "witness_directory_identity.py"):
            policy.update(
                hashlib.sha256((MEASURE / module).read_bytes()).hexdigest().encode()
            )
    except OSError as exc:
        raise ValueError("Missing witness clearance receipt or policy") from exc
    if hashlib.sha256(data).hexdigest() != CLEARANCE_FILE_SHA256:
        raise ValueError("Unqualified witness clearance receipt")
    review = json.loads(data)
    pins = review["clearance"]
    if (
        review["policy_version"] != CLEARED_POLICY
        or pins["policySha256"] != policy.hexdigest()
        or pins["releaseId"] != review["ct_release"]
    ):
        raise ValueError("Stale witness clearance policy or release")
    digest = hashlib.sha256(
        json.dumps(pins, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return review, f" Ownership and source clearance SHA-256 {digest}."


def validate_qualified_batch(rows):
    _, suffix = _clearance()
    for row in rows:
        if (
            row.get("policy_version") == CLEARED_POLICY
            and row.get("action") == "accepted"
            and not row.get("evidence", "").endswith(suffix)
        ):
            raise ValueError("Missing witness clearance binding")
    # Pin the originally accepted evidence. A later explicit revocation can retire an assignment.
    for policy, (_, expected, _) in QUALIFIED_BATCHES.items():
        if qualified_batch_digest(rows, policy) != expected:
            raise ValueError(
                f"{policy} assignments differ from the independently qualified batch"
            )


def qualified_batch_digest(rows, policy):
    reviewed = sorted(
        (
            r
            for r in rows
            if r.get("action") == "accepted" and r.get("policy_version") == policy
        ),
        key=lambda r: r["decision_id"],
    )
    lines = ["|".join(row[field] for field in QUALIFIED_FIELDS) for row in reviewed]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def requires_bound_decision(row):
    return row.get("review_refs") is not None or (
        row.get("action") == "accepted"
        and (
            row.get("policy_version") in QUALIFIED_BATCHES
            or row["decision_id"].startswith(
                tuple(prefix for prefix, _, _ in QUALIFIED_BATCHES.values())
            )
        )
    )


def unqualified_batch_sql():
    _, suffix = _clearance()
    fields = "||'|'||".join(QUALIFIED_FIELDS)
    roles = ("appearance", "source", "target")
    refs = " AND ".join(
        f"array_element(review_refs,{position})['role']='{role}'"
        for position, role in enumerate(roles, start=1)
    )
    checks = [
        f"""count(*) FILTER (WHERE policy_version='{policy}') = {size}
          AND encode(sha256(coalesce(string_agg(
            CASE WHEN policy_version='{policy}' AND array_length(review_refs)=3 AND {refs}
                THEN {fields} END,
            chr(10) ORDER BY decision_id), '')), 'hex') = '{expected}'"""
        for policy, (_, expected, size) in QUALIFIED_BATCHES.items()
    ]
    checks.append(f"""count(*) FILTER (WHERE policy_version='{CLEARED_POLICY}'
        AND (kind IS DISTINCT FROM 'merge' OR right(evidence,{len(suffix)}) IS DISTINCT FROM '{suffix}')) = 0""")
    return f"""SELECT CASE WHEN {' AND '.join(checks)}
        THEN 0 ELSE 1 END FROM person_decisions WHERE action='accepted'"""


def validate_bound_decision(row):
    refs = row.get("review_refs")
    policy = QUALIFIED_BATCHES.get(row.get("policy_version"))
    if (
        not policy
        or row.get("decision_id") != policy[0] + str(row.get("witness_key"))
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


def _uncleared_roster_sql(with_prior):
    """The v2 approval covers both entire profiles, including their inherited rows."""
    review, _ = _clearance()
    (pair,) = review["reviews"]
    (bio,) = pair["biographies"]
    current = bio["appearances"]
    inherited = review["superseded"] | review["destination_superseded"]
    roster = dict.fromkeys(current) | inherited
    target = pair["destination"]
    keys = ", ".join(f"'{key}'" for key in roster)
    profiles = ", ".join(f"'{row['person_key']}'" for row in current.values())
    scope = f"witness_key IN ({keys}) OR person_key IN ({profiles})"
    # A count alone misses a duplicate replacing a previously reviewed appearance.
    matches, previous = [], []
    for key, successor in roster.items():
        link = f"= '{successor}'" if successor else "IS NULL"
        matches.append(f"""count(*) FILTER (WHERE witness_key='{key}' AND person_key='{target}'
                             AND superseded_by {link}) = 1""")
        owner = current[successor or key]["person_key"]
        previous.append(f"""count(*) FILTER (WHERE witness_key='{key}'
                            AND person_key='{owner}' AND superseded_by {link}) = 1""")

    def mismatch(table, *allowed):
        alternatives = " OR ".join(
            "(" + " AND ".join(predicates) + ")" for predicates in allowed
        )
        return f"""EXISTS (
            SELECT 1 FROM {table} WHERE {scope} OR superseded_by IN ({keys})
            HAVING count(*) > 0 AND NOT (count(*) = {len(roster)} AND ({alternatives}))
        )"""

    invalid = mismatch("witnesses_export", matches)
    if with_prior:
        # First publication has the entire original roster. Later releases have
        # the entire corrected roster. Never allow a mixture or a new successor.
        invalid += " OR " + mismatch("prior_witnesses", previous, matches)
    return f"""SELECT d.decision_id FROM person_decisions d
        WHERE d.policy_version='{CLEARED_POLICY}' AND d.action='accepted'
          AND NOT EXISTS (SELECT 1 FROM person_decisions rev WHERE rev.action='revoked' AND rev.target_key=d.decision_id)
          AND ({invalid})"""


def _reviewed_successors():
    """Only admit independently reviewed roster citations for superseded print rows."""
    data = (MEASURE / "fixtures/reviewed-witness-successors.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != "36dde72f4b94a271172e530e2af9dc662f017bc9835f4a569ce76f508c6d71f1":
        raise ValueError("Unqualified hearing roster succession")
    # The original citation is checked separately against the pinned decision.
    return " OR ".join(
        f"""(w.witness_key='{row["original"]}' AND w.event_id={row["event_id"]}
          AND s.witness_key='{row["successor"]}' AND s.source_locator='{row["source_locator"]}'
          AND encode(s.record_sha,'hex')='{row["record_sha"]}')"""
        for row in json.loads(data)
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
    policies = ", ".join(f"'{policy}'" for policy in QUALIFIED_BATCHES)
    return f"""SELECT count(*) FROM (
        SELECT r.decision_id
        FROM (
            SELECT d.decision_id,d.target_key,unnest(d.review_refs) AS ref FROM person_decisions d
            WHERE d.policy_version IN ({policies}) AND d.action='accepted'
              AND NOT EXISTS (SELECT 1 FROM person_decisions rev WHERE rev.action='revoked' AND rev.target_key=d.decision_id)
        ) r LEFT JOIN witnesses_export w ON w.witness_key=r.ref['witness_key'] {prior_join}
        LEFT JOIN witnesses_export s ON s.witness_key=w.superseded_by
          AND s.event_id=w.event_id AND s.person_key=w.person_key AND s.superseded_by IS NULL
        GROUP BY r.decision_id
        HAVING bool_or(w.witness_key IS NOT NULL{observed}) AND bool_or(
            w.witness_key IS NULL OR w.person_key IS DISTINCT FROM r.target_key
            OR (w.superseded_by IS NOT NULL AND NOT coalesce(({_reviewed_successors()}),false))
            OR encode(w.record_sha,'hex') IS DISTINCT FROM r.ref['record_sha']
            OR w.source_locator IS DISTINCT FROM r.ref['source_locator']{prior_mismatch})
        UNION ALL
        {_uncleared_roster_sql(with_prior)}
    ) invalid_reviews"""

"""Replay scoped witness assignments against the pinned archive and public ownership.

Run as a module from the checkout with --ct, --entities and --out.
The checked-in review records establish source facts. The archive verifies
which appearance each biography and hearing record supports.
"""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import duckdb
from viewer_publication.archive_format import release_identity
from viewer_publication.person_decisions import (
    PAIRS_POLICY,
    PAIRS_PREFIX,
    QUALIFIED_BATCHES,
    decision_digest,
    qualified_batch_digest,
)

from scripts.measure.witness_directory_identity import (
    EXCLUDED,
    LOCK,
    REGISTRY,
    checked,
    identifiers,
    rows,
    write_json,
)

REVIEWS = Path(__file__).parent / "fixtures/reviewed-witness-pairs.json"
CURRENT_POLICY = "person-reviewed-witness-pairs-v2"
CURRENT_PREFIX = "ct-reviewed-witness-v2-"
HEARING_FIELDS = {
    "person_key",
    "event_id",
    "source_locator",
    "record_sha",
    "organization",
    "position",
}


def reference(role, row):
    return dict(
        role=role,
        witness_key=row["witness_key"],
        prior_person_key=row["person_key"],
        record_sha=row["record_sha"],
        source_locator=row["source_locator"],
    )


def assignments(reviews, witnesses, biographies, owners, protected, *, clearance=None):
    """Consider each reviewed set independently. Crossing documents requires a separate finding."""
    current = defaultdict(set)
    for key, row in witnesses.items():
        if row["person_key"] and not row["superseded_by"]:
            current[row["person_key"]].add(key)

    result = []
    used_groups = set()
    for review in reviews:
        subject, owner, destination = (
            review["subject"],
            review["external_owner"],
            review["destination"],
        )
        covered = {}
        docs = review["biographies"]
        bridge = review.get("cross_document_finding", "").strip()
        bodies = {doc["body_sha"] for doc in docs}
        if len(bodies) != len(docs) or not bodies or (len(docs) > 1 and not bridge):
            raise ValueError(
                f"Separate biography records require an explicit bridge for {subject}"
            )
        for doc in docs:
            body = doc["body_sha"]
            appearances = doc["appearances"]
            if (
                not doc["finding"].strip()
                or not doc["pages"]
                or not appearances
                or biographies.get(body) != set(appearances)
            ):
                raise ValueError(f"Reviewed biography membership changed for {body}")
            for key, expected in appearances.items():
                row = witnesses[key]
                if (
                    key in covered
                    or row["superseded_by"]
                    or row["witness_type"] in EXCLUDED
                    or row["name"] != subject
                    or owners.get(key) != {owner}
                    or set(expected) != HEARING_FIELDS
                    or any(row[field] != value for field, value in expected.items())
                ):
                    raise ValueError(f"Reviewed occurrence evidence changed for {key}")
                covered[key] = doc

        groups = {witnesses[key]["person_key"] for key in covered}
        if destination not in groups or len(groups) < 2:
            raise ValueError(
                f"Missing reviewed destination or departing group for {subject}"
            )
        if groups & used_groups:
            raise ValueError(
                f"Overlapping review sets require an explicit bridge for {subject}"
            )
        used_groups.update(groups)

        for group in groups:
            if any(owners.get(key, set()) - {owner} for key in current[group]):
                raise ValueError(f"Competing public owners on CT person {group}")
            if group != destination and (
                len(group) != 16 or current[group] & protected
            ):
                raise ValueError(
                    f"Departing CT person {group} has a protected assignment"
                )

        target = witnesses[review["destination_witness"]]
        if target["witness_key"] not in covered or target["person_key"] != destination:
            raise ValueError(f"Destination hearing evidence changed for {subject}")
        target_doc = covered[target["witness_key"]]

        for key, doc in covered.items():
            row = witnesses[key]
            if row["person_key"] == destination:
                continue
            evidence = (
                f"SpicyEntities seed-v41 ({LOCK[:12]}) publishes {owner} for both cited appearances. "
                f"House biography {doc['body_sha']} (pages {doc['pages']}). {doc['finding']} "
            )
            if target_doc["body_sha"] != doc["body_sha"]:
                evidence += (
                    f"House biography {target_doc['body_sha']} (pages {target_doc['pages']}). "
                    f"{target_doc['finding']} {bridge} "
                )
            evidence += (
                f"This appearance: {row['source_locator']} on {row['record_sha']}. "
                f"Destination appearance: {target['source_locator']} on {target['record_sha']}."
            )
            if clearance is not None:
                evidence += f" Ownership and source clearance SHA-256 {clearance}."
            decision = dict(
                decision_id=(CURRENT_PREFIX if clearance else PAIRS_PREFIX) + key,
                policy_version=CURRENT_POLICY if clearance else PAIRS_POLICY,
                action="accepted",
                kind="merge",
                witness_key=key,
                target_key=destination,
                evidence=evidence,
                review_refs=[
                    reference("appearance", row),
                    reference("source", row),
                    reference("target", target),
                ],
            )
            decision["candidate_digest"] = decision_digest(decision)
            result.append(decision)
    return sorted(result, key=lambda r: r["witness_key"])


def checked_release_manifest(ct, expected_id):
    manifest = json.loads((ct / "manifest.json").read_text())
    if (
        manifest["release_id"] != expected_id
        or release_identity(manifest["schema_version"], manifest["files"])
        != expected_id
    ):
        raise ValueError(f"Manifest does not identify release {expected_id}")
    return {f["name"]: f["sha256"] for f in manifest["files"]}


def linked_biographies(db, detail, documents, witnesses):
    bodies = [doc["body_sha"] for doc in documents]
    observed_links = set()
    biographies = defaultdict(set)
    for row in rows(
        db,
        """
        SELECT lower(hex(link_key)) AS link_key,lower(hex(saved_body)) AS body,
            unnest(witness_keys) AS witness_key
        FROM read_parquet(?) WHERE list_contains(document_kind, 'witness-biography')
          AND lower(hex(saved_body)) IN (SELECT unnest(?))
        """,
        [str(detail), bodies],
    ):
        observed_links.add((row["link_key"], row["body"]))
        key = row["witness_key"]
        if key in witnesses and not witnesses[key]["superseded_by"]:
            biographies[row["body"]].add(key)
    for doc in documents:
        if (doc["link_key"], doc["body_sha"]) not in observed_links:
            raise ValueError(
                f"Reviewed biography link does not identify body {doc['body_sha']}"
            )
    return biographies


def verify_clearance(review, attribution, veto, disclosures):
    """Reproduce the private checks for a reviewed batch without publishing private records."""
    if not all((attribution, veto, disclosures)):
        raise ValueError(
            "Current review requires attribution, veto and disclosure evidence"
        )
    from scripts.measure.witness_ownership_audit import (
        PUBLICATION_SHA,
        LOOKUP_SHA,
        policy_digest,
    )

    pins = review["clearance"]
    if (
        pins["policySha256"] != policy_digest()
        or pins["publicationManifestSha256"] != PUBLICATION_SHA
        or pins["lookupManifestSha256"] != LOOKUP_SHA
    ):
        raise ValueError("Stale ownership policy or publication")
    checked(veto, pins["vetoSha256"])
    checked(attribution, pins["attributionSha256"])
    pointer = disclosures / "pointer.json"
    checked(pointer, pins["disclosurePointerSha256"])
    files = json.loads(pointer.read_text())["files"]
    for table in ("witness_career_claims.parquet", "witness_grant_disclosures.parquet"):
        checked(disclosures / table, files[table]["sha256"])
    audit = json.loads(attribution.read_text())
    if (
        audit["schema"] != "ct-witness-attribution/1"
        or audit["releaseId"] != review["ct_release"]
        or audit["sourceLockSha256"] != LOCK
        or any(
            audit[field] != pins[field]
            for field in (
                "releaseId",
                "publicationManifestSha256",
                "asOf",
                "sourceLockSha256",
                "lookupManifestSha256",
                "policySha256",
                "ownersSha256",
                "vetoSha256",
            )
        )
    ):
        raise ValueError("Ownership clearance and dated release differ")
    for item in review["reviews"]:
        for doc in item["biographies"]:
            for key, cited in doc["appearances"].items():
                profile = audit["profiles"][cited["person_key"]]
                row = audit["witnesses"][key]
                if (
                    profile["status"] != "verified"
                    or row["status"] != "verified"
                    or profile["entityId"] != item["external_owner"]
                    or row["entityId"] != item["external_owner"]
                    or row["personKey"] != cited["person_key"]
                    or key not in profile["witnessKeys"]
                ):
                    raise ValueError(f"Appearance {key} lacks positive clearance")
    return hashlib.sha256(
        json.dumps(pins, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def replay(
    ct,
    entities,
    review_file,
    registry,
    *,
    attribution=None,
    veto=None,
    disclosures=None,
):
    review = json.loads(review_file.read_text())
    policy = review.get("policy_version", PAIRS_POLICY)
    if policy not in (PAIRS_POLICY, CURRENT_POLICY):
        raise ValueError("Unknown witness review policy")
    if policy == PAIRS_POLICY and (
        "clearance" in review or any((attribution, veto, disclosures))
    ):
        raise ValueError("Historical replay cannot consume current clearance")
    clearance = (
        verify_clearance(review, attribution, veto, disclosures)
        if policy == CURRENT_POLICY
        else None
    )
    files = checked_release_manifest(ct, review["ct_release"])
    publication = entities.parent.parent / "publication.v1.json"
    if policy == CURRENT_POLICY:
        checked(publication, review["clearance"]["publicationManifestSha256"])
    pub = json.loads(publication.read_text())
    if pub["lockSha256"] != LOCK:
        raise ValueError("Unexpected SpicyEntities release")
    for filename in ("witnesses.parquet", "witness_key_map.parquet", "detail.parquet"):
        checked(ct / filename, files[filename])
    for name in ("entity_identifiers", "entity_resolution"):
        checked(entities / (name + ".parquet"), pub["tables"][name]["sha256"])

    with duckdb.connect(config={"threads": "2"}) as db:
        witnesses = {
            row["witness_key"]: row
            for row in rows(
                db,
                """
                SELECT witness_key,person_key,superseded_by,witness_type,name,organization,
                    position,event_id,source_locator,lower(hex(record_sha)) AS record_sha
                FROM read_parquet(?)
            """,
                [str(ct / "witnesses.parquet")],
            )
        }
        redirects = {
            row["old_key"]: row["witness_key"]
            for row in rows(
                db,
                """
                SELECT old_key,witness_key FROM read_parquet(?) WHERE status='unambiguous'
            """,
                [str(ct / "witness_key_map.parquet")],
            )
        }
        owners = defaultdict(set)
        for claim in identifiers(db, entities):
            original = claim["original"]
            key = original if original in witnesses else redirects.get(original)
            if key in witnesses:
                current = witnesses[key]["superseded_by"] or key
                owners[current].add(claim["external"])

        documents = [bio for item in review["reviews"] for bio in item["biographies"]]
        biographies = linked_biographies(
            db, ct / "detail.parquet", documents, witnesses
        )

    revoked = {r["target_key"] for r in registry if r["action"] == "revoked"}
    protected = {
        r["witness_key"]
        for r in registry
        if r["action"] == "accepted"
        and r["decision_id"] not in revoked
        and r["policy_version"] != policy
    }
    decisions = assignments(
        review["reviews"],
        witnesses,
        biographies,
        owners,
        protected,
        clearance=clearance,
    )
    targets = {
        decision["witness_key"]: decision["target_key"] for decision in decisions
    }
    superseded = {
        key: row["superseded_by"]
        for key, row in witnesses.items()
        if row["superseded_by"] in targets
    }
    if policy == CURRENT_POLICY:
        destinations = {item["destination_witness"] for item in review["reviews"]}
        inherited = {
            key: row["superseded_by"]
            for key, row in witnesses.items()
            if row["superseded_by"] in destinations
        }
        if inherited != review["destination_superseded"]:
            raise ValueError("Changed destination history requires source review")
    if superseded != review["superseded"]:
        raise ValueError(
            "Changed superseded appearance membership requires source review"
        )
    history = [
        {
            **reference("superseded", witnesses[key]),
            "superseded_by": canonical,
            "target_key": targets[canonical],
        }
        for key, canonical in sorted(superseded.items())
    ]
    alias_keys = {
        key: wk
        for key, wk in sorted(redirects.items())
        if wk in targets or wk in superseded
    }
    return decisions, dict(superseded=history, historical_appearance_keys=alias_keys)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ct", "entities", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--review-file", type=Path, default=REVIEWS)
    parser.add_argument("--verify-registry", action="store_true")
    for name in ("attribution", "veto", "disclosures"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    registry = json.loads(REGISTRY.read_text())
    decisions, history = replay(
        args.ct,
        args.entities,
        args.review_file,
        registry,
        attribution=args.attribution,
        veto=args.veto,
        disclosures=args.disclosures,
    )
    policy = json.loads(args.review_file.read_text()).get(
        "policy_version", PAIRS_POLICY
    )
    digest = qualified_batch_digest(decisions, policy)
    if args.verify_registry:
        stored = sorted(
            (
                r
                for r in registry
                if r["policy_version"] == policy and r["action"] == "accepted"
            ),
            key=lambda r: r["witness_key"],
        )
        revoked = {r["target_key"] for r in registry if r["action"] == "revoked"}
        if decisions != stored or digest != QUALIFIED_BATCHES[policy][1]:
            raise ValueError(
                "Registry decisions and source evidence differ from the reviewed replay"
            )
        if revoked.intersection(r["decision_id"] for r in decisions):
            raise ValueError("A proposed assignment has been revoked")
    args.out.mkdir(exist_ok=True, parents=True)
    write_json(args.out / "person-decisions.json", decisions)
    write_json(args.out / "history.json", history)
    print(
        f"{len(decisions)} direct assignments, {len(history['superseded'])} superseded rows, SHA-256 {digest}"
    )


if __name__ == "__main__":
    main()

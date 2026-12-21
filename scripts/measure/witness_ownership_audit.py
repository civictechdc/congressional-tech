"""Audit every current and historical witness key before preparing Explorer profiles.

--ct ARCHIVE --entities PUBLIC/releases/RELEASE --lookup LOOKUP_DIR
--veto PRIVATE_VETO --veto-sha256 REVIEWED_DIGEST --out NEW_LOCAL_DIR

All outputs are private build inputs. A match scopes attribution on an existing
profile. Only a separately reviewed registry decision can move an appearance.
"""

import argparse
import hashlib
import json
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

import duckdb

from scripts.measure.reviewed_witness_pairs import checked_release_manifest
from scripts.measure.witness_directory_identity import (
    EXCLUDED,
    REFERENCES,
    LOCK,
    REGISTRY,
    checked,
    identifiers,
    rows,
)


# Publication and UI lookup are separate products. Verify each before comparing
# their dated identifier sets. A new release needs independent requalification.
PUBLICATION_SHA = "0cf5f4a928de32dd4fae692adf887a1b2162e6bd916a655fdea89d0b23571a7d"
LOOKUP_SHA = "4eca6007cb2958b6942fffae0cbb213761f4cd16a93d83c23315b59d37cee8da"

# Replaying the original Whelan decision requires v41. Each later generation
# must qualify its own public export and independent lookup pack together.
REGISTRY_PINS = {
    LOCK: (PUBLICATION_SHA, LOOKUP_SHA),
    "39c25a2dd5402148738ea9c870983695e0c54e0269aef3d6ecd780755758d4b2": (
        "95b83c1f752d3e9b812b74582dcee1afe829b59515f40c3ab0a68e0918a91517",
        "4506fbf87d40e4d38b2240fb01b35998575f1b049206440948f2bb15993a22a0",
    ),
}


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def policy_digest():
    policy = hashlib.sha256()
    for path in (
        Path(__file__),
        Path(__file__).with_name("witness_directory_identity.py"),
    ):
        policy.update(digest(path).encode())
    return policy.hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")
    return digest(path)


def dated_owners(db, entities, lookup, as_of):
    resolution = str(entities / "entity_resolution.parquet")
    if db.execute(
        "SELECT DISTINCT as_of::VARCHAR FROM read_parquet(?)", [resolution]
    ).fetchall() != [(as_of,)]:
        raise ValueError("Mismatched registry resolution date")
    claims = identifiers(db, entities)
    witness = {r["original"]: r["external"] for r in claims}
    if len(claims) != len(witness):
        raise ValueError("Multiple dated owners for the same appearance")
    members = db.execute(
        """
        SELECT i.source_identifier, r.current_entity_id
        FROM read_parquet(?) i JOIN read_parquet(?) r ON r.entity_id=i.person_id
        WHERE i.source_system='bioguide' AND i.entity_kind='person'
          AND r.entity_kind='person' AND r.audience='publishable'
          AND r.current_entity_id IS NOT NULL
          AND (i.valid_from IS NULL OR i.valid_from<=r.as_of)
          AND (i.valid_through IS NULL OR r.as_of<=i.valid_through)
        """,
        [str(entities / "entity_identifiers.parquet"), resolution],
    ).fetchall()
    bio = dict(members)
    if len(bio) != len(members):
        raise ValueError("Conflicting Bioguide assignments")
    # Neither a stale current ID nor an omitted identifier can silently pass.
    for scheme, expected in (("ct_witness_appearance", witness), ("bioguide", bio)):
        public = db.execute(
            """
            SELECT source_identifier,entity_id FROM read_parquet(?)
            WHERE source_system=? AND entity_kind='person'
              AND (valid_from IS NULL OR valid_from<=?)
              AND (valid_through IS NULL OR valid_through>=?)
            """,
            [str(lookup / "identifiers.parquet"), scheme, as_of, as_of],
        ).fetchall()
        if len(public) != len(expected) or dict(public) != expected:
            raise ValueError(f"{scheme} lookup differs from public owners")
    return witness, bio


def inputs(ct, entities, lookup, veto_path, expected):
    checked(veto_path, expected)
    veto = json.loads(veto_path.read_text())
    publication = entities.parent.parent / "publication.v1.json"
    lock = veto["source_lock_sha256"]
    if lock not in REGISTRY_PINS:
        raise ValueError("Unqualified registry generation")
    publication_sha, lookup_sha = REGISTRY_PINS[lock]
    checked(publication, publication_sha)
    checked(lookup / "lookup-manifest.json", lookup_sha)
    pub = json.loads(publication.read_text())
    pack = json.loads((lookup / "lookup-manifest.json").read_text())
    if not (
        veto["schema"] == "ct-witness-veto/1"
        and veto["source_lock_sha256"]
        == lock
        == pub["lockSha256"]
        == pack["sourceLockSha256"]
        and pack["audience"] == "publishable"
        and veto["as_of"] == pack["asOf"]
    ):
        raise ValueError("Veto evidence is not bound to this registry generation")
    files = checked_release_manifest(ct, veto["ct_release"])
    for name in (
        "witnesses.parquet",
        "witness_key_map.parquet",
        "people.parquet",
        "detail.parquet",
    ):
        if (
            name in ("witnesses.parquet", "witness_key_map.parquet")
            and veto["inputs"][name] != files[name]
        ):
            raise ValueError("Veto evidence uses different appearances")
        checked(ct / name, files[name])
    for name in ("entity_identifiers", "entity_resolution"):
        checked(entities / (name + ".parquet"), pub["tables"][name]["sha256"])
    checked(lookup / "identifiers.parquet", pack["files"]["identifiers"]["sha256"])
    return veto


def _unassigned_record(row):
    # A statement can point to the preferred listing without identifying its
    # speaker. Older releases can have equal, assigned keys at both ends.
    return row["person_key"] is None and row["witness_type"] in {
        "statement_for_record", "member_statement", "record_material",
    }


def routes(witnesses, history):
    """One former-key mapping and one supersession, in that order."""
    aliases = {}
    for key, row in witnesses.items():
        target = row["superseded_by"]
        if target:
            if target not in witnesses or witnesses[target]["superseded_by"]:
                raise ValueError(f"Broken or chained supersession at {key}")
            if witnesses[target]["person_key"] != row["person_key"] and not _unassigned_record(row):
                raise ValueError(f"Superseded appearance changed person at {key}")
            aliases[key] = target
    for key, row in history.items():
        if key in witnesses:
            raise ValueError(f"Historical key overlaps a current record at {key}")
        if row["status"] == "unambiguous":
            target = row["witness_key"]
            if target not in witnesses:
                raise ValueError(f"Broken or chained historical key at {key}")
            aliases[key] = aliases.get(target, target)
        elif row["status"] not in ("ambiguous", "unresolved"):
            raise ValueError(f"Unknown key status at {key}")
    return aliases


def register_member_ids(db):
    """Compare normalized House identifiers while preserving the published field.

    House XML sometimes substitutes a letter O in a numeric position. Require
    independent roster resolution to the same identifier. Never reinterpret
    another valid member ID, infer an initial, or rewrite the source URL.
    """
    db.execute("""
        CREATE TEMP MACRO reviewed_member_id(source_kind, published, matched) AS
        CASE WHEN source_kind='house_xml'
              AND regexp_full_match(published, '[A-Z][0-9O]{6}')
              AND regexp_full_match(matched, '[A-Z][0-9]{6}')
              AND substr(published,1,1) || replace(substr(published,2),'O','0') = matched
             THEN matched ELSE published END
    """)


def distribution(groups, owners, *, directory=False):
    counts = Counter()
    all_mapped = Counter()
    single = Counter()
    for group in groups.values():
        keys = [
            k
            for k, r in group.items()
            if not directory or r["witness_type"] not in EXCLUDED
        ]
        if not keys:
            continue
        ids = {owner for k in keys for owner in owners.get(k, ())}
        complete = all(owners.get(k) for k in keys)
        if len(ids) == 1:
            (owner,) = ids
            single[owner] += 1
            if complete:
                all_mapped[owner] += 1
        counts[
            "multiple"
            if len(ids) > 1
            else "none"
            if not ids
            else "complete"
            if complete
            else "partial"
        ] += 1

    def overlap(entries):
        shared = [n for n in entries.values() if n > 1]
        return {"ids": len(shared), "profiles": sum(shared)}

    return {
        "profiles": sum(counts.values()),
        **counts,
        "overlap": overlap(single),
        "completeOverlap": overlap(all_mapped),
    }


def attribution(witnesses, history, claims, members, veto):
    aliases = routes(witnesses, history)
    owners = defaultdict(set)
    unresolved = {}
    for key, owner in claims.items():
        current = aliases.get(key, key)
        if key in aliases:
            # Check the actual source of a historical claim before collapsing
            # its supersession. Navigation and vetoes still follow the alias.
            source = history[key]["witness_key"] if key in history else key
            if source != current and _unassigned_record(witnesses[source]):
                raise ValueError(f"Claim through an unassigned record at {key}")
        if current in witnesses:
            owners[current].add(owner)
        else:
            unresolved[key] = owner

    # Keep member-only profiles and postings outside the directory in the
    # conflict screen. Standalone listings must remain independent.
    groups = defaultdict(dict)
    for k, row in witnesses.items():
        if not row["superseded_by"]:
            groups[row["person_key"] or "witness/" + k][k] = row
    standalone = {k for k in groups if k.startswith("witness/")}
    population = {k: v for k, v in groups.items() if k not in standalone}
    stats = {
        "current": distribution(population, owners),
        "references": {
            kind: dict(Counter(
                "assigned" if owners.get(key) else "unassigned"
                for group in population.values()
                for key, row in group.items() if row["witness_type"] == kind
            ))
            for kind in sorted(REFERENCES)
        },
        "directory": distribution(population, owners, directory=True),
        "standalone": sum(
            next(iter(groups[k].values()))["witness_type"] not in EXCLUDED
            for k in standalone
        ),
        "keyMap": dict(Counter(r["status"] for r in history.values())),
        "unresolvedClaims": len(unresolved),
    }
    blocked = {aliases.get(key, key) for key in veto["blocked_keys"]}
    negative = [set(pair) for pair in veto["pairs"]]
    profiles, listings = {}, {}
    holds = defaultdict(set)
    used = defaultdict(set)
    disputed = set()
    for person, group in groups.items():
        ids = {owner for key in group for owner in owners.get(key, ())}
        bioguide = {
            value
            for r in group.values()
            for value in (
                r["bioguide_id"],
                r["matched_bioguide_id"],
                r["profile_bioguide"],
            )
            if value
        }
        ids.update(members[b] for b in bioguide if b in members)
        for owner in ids:
            used[owner].add(person)
            evidence = veto["owners"].get(owner)
            if not evidence or not isinstance(evidence["vetoes"], list):
                raise ValueError(f"Missing eligibility evidence for {owner}")
            if evidence["vetoes"]:
                holds[person].add("registry_veto")
            if bioguide and set(evidence["bioguide"]) != bioguide:
                holds[person].add("bioguide_conflict")
        if len(bioguide) > 1 or bioguide - members.keys():
            holds[person].add("bioguide_conflict")
        if len(ids) > 1:
            holds[person].add("multiple_owners")
            if any(pair <= ids for pair in negative):
                holds[person].add("negative_pair")
        if blocked.intersection(group):
            holds[person].add("blocked_key")
        if holds.get(person):
            disputed.update(ids)
        owner = next(iter(ids)) if len(ids) == 1 else None
        # Resolve every conflicting owner above, including notice-only claims.
        # Do not let references create verification by vacuous completeness.
        roster = [k for k, row in group.items() if row["witness_type"] not in REFERENCES]
        complete = bool(roster) and all(owners.get(k) for k in roster)
        status = (
            "unmapped"
            if not owner
            else "verified"
            if complete or bioguide
            else "partial"
        )
        profiles[person] = dict(
            status=status, entityId=owner, witnessKeys=sorted(group)
        )

    for person, profile in profiles.items():
        owner = profile["entityId"]
        profile["shared"] = bool(owner and len(used[owner]) > 1)
        if owner in disputed and not holds.get(person):
            holds[person].add("related_owner_conflict")
        if holds.get(person):
            profile.update(status="held", entityId=None)
        for key in profile["witnessKeys"]:
            row = witnesses[key]
            linked = bool(
                owners.get(key) or row["bioguide_id"] or row["matched_bioguide_id"]
            )
            status = (
                "held"
                if holds.get(person) and (linked or key in blocked)
                else "verified"
                if linked
                else "unmapped"
            )
            listings[key] = dict(
                status=status,
                personKey=row["person_key"],
                entityId=owner if status == "verified" else None,
            )
    for k in standalone:
        del profiles[k]
    stats.update(
        status=dict(Counter(p["status"] for p in profiles.values())),
        holds=dict(Counter(reason for reasons in holds.values() for reason in reasons)),
    )
    return (
        dict(
            profiles=profiles, witnesses=listings, aliases=aliases,
            heldEntityIds=sorted(disputed),
        ),
        stats,
        owners,
        holds,
        unresolved,
    )


def read_keys(db, ct):
    def indexed(query, column):
        result = {}
        for row in rows(db, query):
            key = row.pop(column)
            if not key or key in result:
                raise ValueError(f"Missing or repeated {column}")
            result[key] = row
        return result

    for name in ("witnesses", "people", "witness_key_map", "detail"):
        db.read_parquet(str(ct / (name + ".parquet"))).create_view(name)
    register_member_ids(db)
    witnesses = indexed(
        """
        SELECT w.witness_key, w.person_key, w.superseded_by, w.witness_type,
               w.bioguide_id AS published_bioguide_id,
               reviewed_member_id(w.source,w.bioguide_id,w.matched_bioguide_id) AS bioguide_id,
               w.matched_bioguide_id, p.bioguide_id AS profile_bioguide,
               lower(hex(w.record_sha)) AS record_sha, w.source_locator, w.event_id
        FROM witnesses w LEFT JOIN people p USING(person_key)
        """,
        "witness_key",
    )
    history = indexed(
        "SELECT old_key,witness_key,status FROM witness_key_map", "old_key"
    )
    return witnesses, history


def evidence(db, registry):
    biographies = defaultdict(list)
    for key, link, body in db.execute("""
        SELECT unnest(witness_keys), lower(hex(link_key)), lower(hex(saved_body))
        FROM detail WHERE list_contains(document_kind,'witness-biography')
          AND saved_body IS NOT NULL AND NOT hidden
        """).fetchall():
        biographies[key].append([link, body])
    revoked = {r["target_key"] for r in registry if r["action"] == "revoked"}
    protected = defaultdict(list)
    for r in registry:
        if r["action"] == "accepted" and r["decision_id"] not in revoked:
            protected[r["witness_key"]].append(r["decision_id"])
    return biographies, protected


def audit(ct, entities, lookup, veto_path, veto_sha, out, review_file=None):
    veto = inputs(ct, entities, lookup, veto_path, veto_sha)
    proposals = {}
    if review_file:
        review = json.loads(review_file.read_text())
        if review["ct_release"] != veto["ct_release"]:
            raise ValueError("Review file belongs to another archive release")
        for group in review["reviews"]:
            for bio in group["biographies"]:
                for key in bio["appearances"]:
                    if key in proposals:
                        raise ValueError("Duplicate review proposal")
                    proposals[key] = group["destination"]
    with duckdb.connect(config={"threads": "2"}) as db:
        claims, members = dated_owners(db, entities, lookup, veto["as_of"])
        witnesses, history = read_keys(db, ct)
        biographies, protected = evidence(db, json.loads(REGISTRY.read_text()))
    data, stats, owners, holds, unresolved = attribution(
        witnesses, history, claims, members, veto
    )
    if not proposals.keys() <= data["witnesses"].keys():
        raise ValueError("Proposal references an absent or superseded key")
    pins = dict(
        schema="ct-witness-attribution/1",
        releaseId=veto["ct_release"],
        sourceLockSha256=veto["source_lock_sha256"],
        asOf=veto["as_of"],
        lookupManifestSha256=REGISTRY_PINS[veto["source_lock_sha256"]][1],
        publicationManifestSha256=REGISTRY_PINS[veto["source_lock_sha256"]][0],
        vetoSha256=veto_sha,
        policySha256=policy_digest(),
        ownersSha256=hashlib.sha256(
            json.dumps(
                [claims, members], sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest(),
    )
    if out.exists():
        raise ValueError("Use a new output directory")
    with tempfile.TemporaryDirectory(dir=out.parent) as stage:
        folder = Path(stage)
        public = write(folder / "attribution.json", dict(**pins, **data))
        # Include every historical mapping, even absent or ambiguous claims.
        # Proposed destinations are for independent replay, never an approval.
        path = folder / "appearances.jsonl"
        with path.open("w") as stream:
            for key in sorted(witnesses):
                row = witnesses[key]
                current = row["superseded_by"] or key
                person = row["person_key"] or "witness/" + current
                reasons = sorted(holds.get(person, ()))
                if key != current:
                    reasons.append("superseded")
                elif row["witness_type"] in EXCLUDED:
                    reasons.append("excluded")
                elif protected.get(key):
                    reasons.append("prior_assignment")
                elif not owners.get(key):
                    reasons.append("no_appearance_owner")
                if not reasons:
                    reasons.append(
                        "source_review_required"
                        if biographies.get(key)
                        else "no_direct_biography"
                    )
                record = dict(
                    witness_key=key,
                    **row,
                    owners=sorted(owners.get(current, ())),
                    disposition=data["witnesses"][current]["status"],
                    prior_decisions=sorted(protected.get(key, ())),
                    biographies=sorted(biographies.get(key, ())),
                    proposed_destination=proposals.get(key),
                    holds=reasons,
                )
                stream.write(
                    json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
                )
        historical = write(
            folder / "history.json", dict(history=history, unresolvedClaims=unresolved)
        )
        summary = dict(
            **pins,
            **stats,
            attributionSha256=public,
            registrySha256=digest(REGISTRY),
            historicalSha256=historical,
            appearancesSha256=digest(path),
            reviewSha256=digest(review_file) if review_file else None,
        )
        write(folder / "summary.json", summary)
        folder.rename(out)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ct", "entities", "lookup", "veto", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--veto-sha256", required=True)
    parser.add_argument("--review-file", type=Path)
    args = parser.parse_args()
    result = audit(
        args.ct,
        args.entities,
        args.lookup,
        args.veto,
        args.veto_sha256,
        args.out,
        args.review_file,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

"""Reconcile published SpicyEntities person identifiers to Congressional Tech witness appearances.

Run with --ct <archive-release> --entities <public/release> --out <evidence>.
The output decisions can be compared with the ct-spicyentities-v41 entries in the registry.
The report includes every current public claim, even when its appearance is no longer resolvable.
"""

import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import duckdb

CT_RELEASE = "30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c"
LOCK = "e94d2b00ed884d066507e91f2801f1c047c2b10c0cdfd281b252ee5af500ed4a"
PREFIX = "ct-spicyentities-v41-"
EXCLUDED = {
    "statement_for_record",
    "member_statement",
    "record_material",
    "member_appearance",
}
REGISTRY = (
    Path(__file__).resolve().parents[2] / "model/registries/person-decisions.json"
)

# The original hearing rosters name the campaign in both Bill Browder appearances.
# The two House biographies identify both Zeldin offices and his congressional district.
# Each entry is one reviewed appearance, with its selected release record digest.
BROWDER = "person:00184b7d77c244c5"
ZELDIN = "person:def51b1c75e27b23"
REVIEWED = {
    "347eca5b7442d22b": (
        BROWDER,
        "0e5ba6ea5bc5572fc4ef08d89a572d824063af9af86dbbd1158352186cab6e46",
        "GovInfo CHRG-118jhrg52924, mods:witness[1], names Bill Browder of the Global Magnitsky Justice Campaign.",
    ),
    "db2cb2c2a6585938": (
        BROWDER,
        "a64b9820a4dc668efc6de490b5dc9cad7d36eeed6f8e11c52ca5a3405f111722",
        "GovInfo CHRG-117jhrg55533, mods:witness[3], names Bill Browder as head of the Global Magnitsky Justice Campaign.",
    ),
    "6fbcb86fe04c88ed": (
        ZELDIN,
        "ba1c1e9598167bfd0f5ec1144f8f5cd4606a9034d632ae093c4e47353d16dbba",
        "House hearing 118218 biography 72d7192d7fb04dbf names Lee Zeldin as EPA Administrator, sworn in January 29, 2025, and former New York District 1 representative, 2015–2023.",
    ),
    "ce46bba22916c0f2": (
        ZELDIN,
        "3eb1ca426009083a9bee6af62924414c8c0af8e589e4961ef05d7efd9f2dae66",
        "House hearing 119227 biography 25a645a1ffa8cb79 records the same name, EPA office, swearing-in date and New York District 1 congressional tenure.",
    ),
    "ed57be4f8ab5f01c": (
        ZELDIN,
        "eef945a547e606b0b2455cd90b39bedaf583ee631faa638eeefab9a19b3479a8",
        "Senate hearing 338391, senate_page:witness[1], names Lee Zeldin as Administrator, Environmental Protection Agency. House biographies 72d7192d7fb04dbf and 25a645a1ffa8cb79 identify the holder and prior congressional service.",
    ),
}


def checked(path, expected):
    with path.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"{path.name} differs from its release manifest")
    return actual


def rows(db, query, args=()):
    result = db.execute(query, args)
    fields = [column[0] for column in result.description]
    return (dict(zip(fields, values)) for values in result.fetchall())


def identifiers(db, entities):
    return list(
        rows(
            db,
            """
        SELECT i.source_identifier AS original, r.current_entity_id AS external
        FROM read_parquet(?) i JOIN read_parquet(?) r ON r.entity_id=i.person_id
        WHERE i.source_system='ct_witness_appearance' AND i.entity_kind='person'
          AND r.entity_kind='person' AND r.audience='publishable' AND r.current_entity_id IS NOT NULL
          AND (i.valid_from IS NULL OR i.valid_from<=r.as_of)
          AND (i.valid_through IS NULL OR r.as_of<=i.valid_through)
        ORDER BY original
    """,
            [
                str(entities / "entity_identifiers.parquet"),
                str(entities / "entity_resolution.parquet"),
            ],
        )
    )


def proof_records(db, ct, entities, witnesses, owners):
    """Pair each dated judgement with the exact hearing it cites and the current public identifier owner."""
    proofs = {}
    meeting_dates = {
        r["event_id"]: str(r["meeting_date"])
        for r in rows(
            db,
            "SELECT event_id, meeting_date FROM read_parquet(?)",
            [str(ct / "meetings.parquet")],
        )
    }
    query = """
        WITH orientation AS (
            SELECT *, CASE WHEN left_source_system='ct_witness_appearance' THEN left_source_identifier ELSE right_source_identifier END AS witness,
                      CASE WHEN left_source_system='ct_witness_appearance' THEN right_source_system ELSE left_source_system END AS scheme,
                      CASE WHEN left_source_system='ct_witness_appearance' THEN right_source_identifier ELSE left_source_identifier END AS anchor
            FROM read_parquet(?) WHERE left_source_system='ct_witness_appearance' OR right_source_system='ct_witness_appearance'
        )
        SELECT j.judgement_id, j.witness, j.anchor, j.rationale, j.method_version, j.scheme, r.current_entity_id AS external
        FROM orientation j JOIN read_parquet(?) i
          ON j.scheme=i.source_system AND j.anchor=i.source_identifier
        JOIN read_parquet(?) r ON i.person_id=r.entity_id
        WHERE j.retracted_at IS NULL AND j.judgement='positive' AND j.audience='publishable'
          AND i.entity_kind='person'
          AND r.audience='publishable' AND r.current_entity_id IS NOT NULL
          AND (i.valid_from IS NULL OR i.valid_from<=r.as_of)
          AND (i.valid_through IS NULL OR r.as_of<=i.valid_through)
          AND ((j.evidence_grade='E5' AND j.scheme='lda_lobbyist')
            OR (j.evidence_grade='E2' AND j.scheme='bioguide'))
        ORDER BY j.judgement_id
    """
    for item in rows(
        db,
        query,
        [
            str(entities / f"{name}.parquet")
            for name in ("entity_judgements", "entity_identifiers", "entity_resolution")
        ],
    ):
        key = item["witness"]
        witness = witnesses.get(key)
        if not witness or owners.get(key) != item["external"]:
            continue
        method = item["method_version"]
        if item["scheme"] == "bioguide":
            if (
                witness["bioguide_id"] != item["anchor"]
                or witness["match_basis"] != "publisher_id"
            ):
                continue
            detail = f"publisher-supplied Bioguide ID {item['anchor']}"
        else:
            cite = f"ct:witness:{key}#{witness['source_locator']}"
            if method == "spicy-regs-person-identity-review@2":
                text = item["rationale"].partition("Evidence: ")[2]
                if not text.startswith("{"):
                    continue
                evidence, _ = json.JSONDecoder().raw_decode(text)

                def norm(value):
                    return " ".join(re.findall(r"[^\W_]+", (value or "").casefold()))

                if not (
                    norm(witness["organization"])
                    and norm(witness["organization"])
                    == norm(evidence.get("lda_matched_org"))
                    and meeting_dates.get(witness["event_id"])
                    == evidence.get("hearing_date")
                    and evidence.get("hearing_date")
                ):
                    continue
                detail = f"reviewed hearing on {evidence['hearing_date']} with the same stated organization as LDA lobbyist {item['anchor']}"
            else:
                if (
                    f'"locator":"{cite}"' not in item["rationale"]
                    or f'"sha256":"sha256:{witness["sha"]}"' not in item["rationale"]
                ):
                    continue
                detail = f"reviewed hearing link to LDA lobbyist {item['anchor']}"
        anchor = f"{item['scheme']}:{item['anchor']}"
        proofs[(key, anchor)] = f"{item['judgement_id']} ({method}), {detail}."
    for key, (person, digest, source) in REVIEWED.items():
        if owners.get(key) != person or witnesses[key]["sha"] != digest:
            raise ValueError(f"Reviewed hearing evidence changed for {key}")
        anchor = (
            "bioguide:Z000017"
            if person == ZELDIN
            else "review:Global Magnitsky Justice Campaign"
        )
        proofs[(key, anchor)] = source
    bios = json.loads(
        (
            Path(__file__).parent
            / "fixtures/witness-directory-reviewed-biographies.json"
        ).read_text()
    )
    published_docs = defaultdict(set)
    for row in rows(
        db,
        """
        SELECT lower(hex(saved_body)) AS body_sha, unnest(witness_keys) AS wk
        FROM read_parquet(?) WHERE list_contains(document_kind, 'witness-biography')
    """,
        [str(ct / "detail.parquet")],
    ):
        published_docs[row["body_sha"]].add(row["wk"])
    for bio in bios:
        body = bio["body_sha"]
        current_keys = {
            wk
            for wk in published_docs[body]
            if wk in witnesses and not witnesses[wk]["superseded_by"]
        }
        if (
            current_keys != set(bio["witness_keys"])
            or len({owners.get(wk) for wk in current_keys}) != 1
        ):
            raise ValueError(f"Reviewed biography membership changed for {body}")
        for wk in current_keys:
            proofs[(wk, "biography:" + body)] = (
                f"House biography {body}, text {bio['text_sha256']}. {bio['finding']}"
            )
    return proofs


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ct", "entities", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--verify-registry",
        action="store_true",
        help="Fail unless every stored v41 decision and evidence digest exactly matches this independent replay.",
    )
    args = parser.parse_args()
    ct, entities, out = args.ct, args.entities, args.out
    out.mkdir(exist_ok=True, parents=True)
    ctmeta = json.loads((ct / "manifest.json").read_text())
    pub = json.loads((entities.parent.parent / "publication.v1.json").read_text())
    if ctmeta["release_id"] != CT_RELEASE or pub["lockSha256"] != LOCK:
        raise ValueError("Unexpected selected releases")
    files = {f["name"]: f for f in ctmeta["files"]}
    pins = {
        name: checked(ct / name, files[name]["sha256"])
        for name in (
            "witnesses.parquet",
            "witness_key_map.parquet",
            "people.parquet",
            "detail.parquet",
            "meetings.parquet",
        )
    }
    for name in ("entity_identifiers", "entity_resolution", "entity_judgements"):
        pins[name] = checked(
            entities / (name + ".parquet"), pub["tables"][name]["sha256"]
        )
    db = duckdb.connect()
    db.execute("SET threads=2")
    witnesses = {
        r["witness_key"]: r
        for r in rows(
            db,
            """
        SELECT witness_key,person_key,superseded_by,witness_type,name,organization,position,
               event_id,source_locator,lower(hex(record_sha)) AS sha,bioguide_id,match_basis
        FROM read_parquet(?)
    """,
            [str(ct / "witnesses.parquet")],
        )
    }
    people = {
        r["person_key"]
        for r in rows(
            db, "SELECT person_key FROM read_parquet(?)", [str(ct / "people.parquet")]
        )
    }
    aliases = {
        r["old_key"]: r
        for r in rows(
            db,
            "SELECT old_key,status,witness_key FROM read_parquet(?)",
            [str(ct / "witness_key_map.parquet")],
        )
    }
    claims = identifiers(db, entities)
    owners = {r["original"]: r["external"] for r in claims}
    if len(owners) != len(claims):
        raise ValueError("Public appearance identifier has competing current owners")
    proofs = proof_records(db, ct, entities, witnesses, owners)
    by_witness = defaultdict(list)
    for (wk, anchor), evidence in proofs.items():
        by_witness[wk].append((anchor, evidence))
    ext_by_person, person_by_ext, original_by_current = (
        defaultdict(set),
        defaultdict(set),
        defaultdict(list),
    )
    eligible = {
        key
        for key, w in witnesses.items()
        if not w["superseded_by"] and w["witness_type"] not in EXCLUDED
    }
    ct_members = defaultdict(set)
    for key, w in witnesses.items():
        if w["person_key"] and not w["superseded_by"]:
            if w["person_key"] not in people:
                raise ValueError("Witness refers to missing CT person")
            ct_members[w["person_key"]].add(key)
    for r in claims:
        wk = r["original"]
        alias = aliases.get(wk, {})
        current = (
            wk
            if wk in witnesses
            else alias.get("witness_key")
            if alias.get("status") == "unambiguous"
            else None
        )
        if current is not None:
            w = witnesses[current]
            current = w["superseded_by"] or current
            if witnesses[current]["superseded_by"]:
                raise ValueError("Appearance precedence requires more than one hop")
        r["current"] = current
        r["key_status"] = (
            "direct"
            if current == wk
            else "superseded"
            if wk in witnesses
            else alias.get("status", "missing")
        )
        r["ct_person"] = witnesses[current]["person_key"] if current else None
        r["in_directory"] = current in eligible
        if current:
            original_by_current[current].append(wk)
        if r["ct_person"]:
            ext_by_person[r["ct_person"]].add(r["external"])
            person_by_ext[r["external"]].add(r["ct_person"])
    directory_by_ext = defaultdict(set)
    for r in claims:
        if r["in_directory"] and r["ct_person"]:
            directory_by_ext[r["external"]].add(r["ct_person"])
    registry = json.loads(REGISTRY.read_text())
    old = [r for r in registry if not r["decision_id"].startswith(PREFIX)]
    revoked = {r["target_key"] for r in old if r["action"] == "revoked"}
    protected = {
        r["witness_key"]
        for r in old
        if r["action"] == "accepted" and r["decision_id"] not in revoked
    }
    decisions, ledger, coverage = [], [], {}
    accepted_anchors = {}
    if len({r["decision_id"] for r in registry}) != len(registry):
        raise ValueError("Registry has duplicate decision IDs")
    for external in sorted(set(owners.values())):
        groups = sorted(person_by_ext[external])
        directory_groups = directory_by_ext[external]
        if len(directory_groups) < 2:
            continue
        group_proofs = {}
        conflict = any(len(ext_by_person[g]) != 1 for g in groups)
        for g in groups:
            witnesses_with_anchor = defaultdict(list)
            missing = []
            for wk in sorted(ct_members[g]):
                original = original_by_current[wk]
                if not original:
                    missing.append(wk)
                # A prior or superseded key may establish ownership but cannot silently transfer its hearing evidence.
                for anchor, evidence in by_witness.get(wk, []):
                    witnesses_with_anchor[anchor].append((wk, evidence))
            group_proofs[g] = (witnesses_with_anchor, missing)
        anchors = sorted(
            {
                a
                for proof, missing in group_proofs.values()
                if not missing
                for a in proof
            }
        )
        candidates = []
        for anchor in anchors:
            connected = [
                g
                for g in groups
                if not group_proofs[g][1] and anchor in group_proofs[g][0]
            ]
            if len(set(connected) & directory_groups) < 2:
                continue
            protected_keys = [
                g
                for g in connected
                if re.fullmatch(r"[A-Z][0-9]{6}", g) or ct_members[g] & protected
            ]
            if len(protected_keys) > 1:
                continue
            survivor = (
                protected_keys
                or sorted(connected, key=lambda g: (-len(ct_members[g]), g))
            )[0]
            candidates.append((anchor, connected, survivor))
        # Several sources can corroborate the same grouping. A single source must span every
        # accepted group. Separate bridges cannot turn a chain into checked identity.
        union = {g for _, connected, _ in candidates for g in connected}
        covering = [c for c in candidates if set(c[1]) == union]
        ambiguous = bool(candidates) and not covering
        candidates = covering[:1]
        accepted = set()
        if not conflict and not ambiguous:
            for anchor, connected, survivor in candidates:
                accepted.update(connected)
                accepted_anchors[external] = anchor.split(":", 1)[0]
                cluster_proofs = {g: group_proofs[g][0][anchor][0] for g in connected}
                for g in connected:
                    if g == survivor:
                        continue
                    for wk in sorted(ct_members[g]):
                        review = []
                        for p in (g, survivor):
                            key, note = cluster_proofs[p]
                            raw = witnesses[key]
                            review.append(
                                f"{key}, {raw['source_locator']} on {raw['sha']}: {note}"
                            )
                        source = witnesses[wk]
                        evidence = (
                            f"SpicyEntities seed-v41 ({LOCK[:12]}) links this appearance and its CT group "
                            f"to {external}. "
                            + " ".join(review)
                            + f" This appearance: {source['source_locator']} on {source['sha']}."
                        )
                        digest = hashlib.sha256(
                            json.dumps(
                                [
                                    CT_RELEASE,
                                    LOCK,
                                    external,
                                    anchor,
                                    connected,
                                    survivor,
                                    wk,
                                    source["sha"],
                                    review,
                                ]
                            ).encode()
                        ).hexdigest()
                        decisions.append(
                            dict(
                                decision_id=PREFIX + wk,
                                policy_version="person-v1",
                                action="accepted",
                                kind="merge",
                                witness_key=wk,
                                target_key=survivor,
                                candidate_digest=digest,
                                evidence=evidence,
                            )
                        )
        for group in groups:
            proof, missing = group_proofs[group]
            if conflict:
                reason = "competing public owners on a CT person in this component"
            elif ambiguous:
                reason = (
                    "verified anchors cover different groups without a common bridge"
                )
            elif group in accepted:
                reason = (
                    "verified shared anchor and complete public appearance coverage"
                )
            elif missing:
                reason = "current CT person has appearances without a public identifier"
            elif proof:
                reason = "no second eligible CT person with the same verified anchor, or competing protected targets"
            else:
                reason = "no independently matched hearing citation or reviewed primary-source bridge"
            status = (
                "accepted"
                if group in accepted
                else "conflicting"
                if conflict
                else "unresolved"
            )
            coverage[(external, group)] = status
            ledger.append(
                dict(
                    external=external,
                    ct_person=group,
                    in_directory=group in directory_groups,
                    status=status,
                    reason=reason,
                    competing_owners=sorted(ext_by_person[group] - {external}),
                    missing_public_appearance_keys=missing,
                    verified_anchors=dict(proof),
                    current_appearance_keys=sorted(ct_members[group]),
                )
            )
    decisions.sort(key=lambda r: r["witness_key"])
    if len({r["witness_key"] for r in decisions}) != len(decisions):
        raise ValueError("More than one new decision for the same appearance")
    if protected & {r["witness_key"] for r in decisions}:
        raise ValueError("New assignment would supersede an existing review")
    if args.verify_registry:
        stored = sorted(
            (r for r in registry if r["decision_id"].startswith(PREFIX)),
            key=lambda r: r["witness_key"],
        )
        if stored != decisions:
            raise ValueError(
                "Registry v41 decisions, source evidence or candidate digests differ from the pinned inputs"
            )
    write_json(out / "person-decisions.json", decisions)
    with (out / "candidates.jsonl").open("w") as output:
        for item in ledger:
            print(json.dumps(item, ensure_ascii=False, sort_keys=True), file=output)
    with (out / "appearance-claims.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=[*claims[0], "disposition"])
        writer.writeheader()
        for r in claims:
            state = coverage.get((r["external"], r["ct_person"]))
            if not state:
                if not r["current"]:
                    state = "historical appearance " + r["key_status"]
                elif r["ct_person"] and len(ext_by_person[r["ct_person"]]) > 1:
                    state = "competing public owners on CT person"
                elif not r["in_directory"]:
                    state = "outside directory"
                elif not r["ct_person"]:
                    state = "individual listing without CT person"
                else:
                    state = "already one directory person"
            writer.writerow(dict(r, disposition=state))
    grades_by_external = defaultdict(set)
    for j in rows(
        db,
        """
        SELECT left_source_system,right_source_system,left_source_identifier,right_source_identifier,evidence_grade
        FROM read_parquet(?) WHERE retracted_at IS NULL AND judgement='positive' AND audience='publishable'
          AND (left_source_system='ct_witness_appearance' OR right_source_system='ct_witness_appearance')
    """,
        [str(entities / "entity_judgements.parquet")],
    ):
        for side in ("left", "right"):
            owner = (
                owners.get(j[side + "_source_identifier"])
                if j[side + "_source_system"] == "ct_witness_appearance"
                else None
            )
            if owner in accepted_anchors:
                grades_by_external[owner].add(j["evidence_grade"])
    report = dict(
        ct_release=CT_RELEASE,
        spicyentities_lock=LOCK,
        pinned_files=pins,
        public_claims=len(claims),
        key_status=dict(Counter(r["key_status"] for r in claims)),
        directory_entries=len(eligible),
        external_candidates=len({r["external"] for r in ledger}),
        person_group_dispositions=dict(Counter(r["status"] for r in ledger)),
        external_ids_with_verified_merges=len(
            {r["external"] for r in ledger if r["status"] == "accepted"}
        ),
        accepted_sources=dict(Counter(accepted_anchors.values())),
        accepted_public_judgement_grades=dict(
            Counter(
                "+".join(sorted(grades_by_external[e])) or "no annotated judgement"
                for e in accepted_anchors
            )
        ),
        new_per_appearance_assignments=len(decisions),
    )
    write_json(out / "report.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

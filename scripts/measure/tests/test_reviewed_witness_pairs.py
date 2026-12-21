import copy
import json

import duckdb
import pytest

from scripts.measure.reviewed_witness_pairs import (
    HEARING_FIELDS,
    REVIEWS,
    assignments,
    checked_release_manifest,
    linked_biographies,
)
from viewer_publication.archive_format import release_identity


def fixture():
    reviews = json.loads(REVIEWS.read_text())["reviews"]
    witnesses = {}
    biographies = {}
    owners = {}
    for review in reviews:
        for doc in review["biographies"]:
            appearances = doc["appearances"]
            biographies[doc["body_sha"]] = set(appearances)
            for key, hearing in appearances.items():
                witnesses[key] = dict(
                    **hearing,
                    witness_key=key,
                    name=review["subject"],
                    superseded_by=None,
                    witness_type="witness",
                )
                owners[key] = {review["external_owner"]}
    return reviews, witnesses, biographies, owners


def test_modified_manifest_cannot_keep_the_original_release_id(tmp_path):
    files = [dict(name="detail.parquet", sha256="f" * 64, size=1, rows=1)]
    expected = release_identity(1, files)
    manifest = tmp_path / "manifest.json"
    original = dict(release_id=expected, schema_version=1, files=files)
    manifest.write_text(json.dumps(original))
    assert checked_release_manifest(tmp_path, expected) == {"detail.parquet": "f" * 64}
    files[0]["rows"] = 2
    manifest.write_text(json.dumps(original))
    with pytest.raises(ValueError, match="does not identify release"):
        checked_release_manifest(tmp_path, expected)


def test_biography_link_must_identify_the_reviewed_body(tmp_path):
    detail = tmp_path / "detail.parquet"
    body = "ab" * 32
    document = dict(body_sha=body, link_key="ab" * 8)
    witnesses = {"alice": {"superseded_by": None}}
    with duckdb.connect() as db:
        db.execute(
            """
            CREATE TABLE detail AS SELECT from_hex(?) AS saved_body,
            from_hex(?) AS link_key, ['alice'] AS witness_keys,
            ['witness-biography'] AS document_kind
        """,
            [body, document["link_key"]],
        )
        db.table("detail").write_parquet(str(detail))
        assert linked_biographies(db, detail, [document], witnesses) == {
            body: {"alice"}
        }
        document["link_key"] = "cd" * 8
        with pytest.raises(ValueError, match="link does not identify body"):
            linked_biographies(db, detail, [document], witnesses)


def test_reviewed_moves_leave_unowned_and_uncorroborated_appearances_in_place():
    reviews, witnesses, biographies, owners = fixture()
    witnesses["d485123ae7a15ab8"] = {
        **witnesses["db779668e63d56bb"],
        "witness_key": "d485123ae7a15ab8",
    }
    witnesses["4d5fb73ec8f12d59"] = {
        **witnesses["4eecd290d4a63402"],
        "witness_key": "4d5fb73ec8f12d59",
    }
    owners["4d5fb73ec8f12d59"] = owners["4eecd290d4a63402"]
    actual = assignments(reviews, witnesses, biographies, owners, set())
    assert {r["witness_key"]: r["target_key"] for r in actual} == {
        "2327dd10a7d72c9f": "012ef4bfddf4f8c6",
        "2a0208241fb6a49d": "ea56fc31f49abfb6",
        "4eecd290d4a63402": "012ef4bfddf4f8c6",
        "ed09233e921d64d1": "012ef4bfddf4f8c6",
        "f2792a104f7412b9": "012ef4bfddf4f8c6",
    }
    assert (
        "WHEC-718"
        in next(r for r in actual if r["witness_key"] == "ed09233e921d64d1")["evidence"]
    )


def test_disjoint_pairs_can_stand_independently_but_cannot_merge_without_a_bridge():
    reviews, witnesses, biographies, owners = fixture()
    barlet = reviews[0]
    sva, vfw = barlet["biographies"]
    sva_review = {
        **barlet,
        "biographies": [sva],
        "destination": "e0e691267ddd6927",
        "destination_witness": "4eecd290d4a63402",
    }
    vfw_review = {**barlet, "biographies": [vfw]}
    for review in (sva_review, vfw_review):
        del review["cross_document_finding"]
    actual = assignments(
        [sva_review, vfw_review], witnesses, biographies, owners, set()
    )
    assert {r["witness_key"]: r["target_key"] for r in actual} == {
        "2327dd10a7d72c9f": "012ef4bfddf4f8c6",
        "ed09233e921d64d1": "e0e691267ddd6927",
        "f2792a104f7412b9": "012ef4bfddf4f8c6",
    }
    with pytest.raises(ValueError, match="Overlapping review sets"):
        assignments([sva_review, barlet], witnesses, biographies, owners, set())
    del barlet["cross_document_finding"]
    with pytest.raises(ValueError, match="explicit bridge"):
        assignments([barlet], witnesses, biographies, owners, set())


def test_competing_owner_lost_evidence_and_protected_moves_are_refused():
    reviews, witnesses, biographies, owners = fixture()
    allen = reviews[1]
    extra = "d485123ae7a15ab8"
    witnesses[extra] = {**witnesses["db779668e63d56bb"], "witness_key": extra}
    with pytest.raises(ValueError, match="Competing public owners"):
        assignments(
            [allen], witnesses, biographies, {**owners, extra: {"other"}}, set()
        )
    mover = "2a0208241fb6a49d"
    with pytest.raises(ValueError, match="protected assignment"):
        assignments([allen], witnesses, biographies, owners, {mover})
    changed = copy.deepcopy(witnesses)
    changed[mover]["source_locator"] = "house_xml:panel[1]/witness[18]"
    with pytest.raises(ValueError, match="occurrence evidence changed"):
        assignments([allen], changed, biographies, owners, set())


def test_multi_person_kennedy_breyer_pdf_cannot_be_an_identity_bridge():
    body = "37856394035008ea466583fd5264025deeb8649473ed8da4d0b8423268d9ff3e"
    kennedy, breyer = "43e2ae269173c179", "0dceaba805d47538"
    roster = "f320121a13cdd39ac5f4b0c22db4c051cb918bb9103981e81c8538c88f38271a"
    witnesses = {
        key: dict(
            witness_key=key,
            person_key=group,
            name=name,
            record_sha=roster,
            source_locator=f"house_xml:panel[1]/witness[{position}]",
            event_id=103190,
            organization="Supreme Court of the United States",
            position="Associate Justice",
            superseded_by=None,
            witness_type="witness",
        )
        for position, (key, group, name) in enumerate(
            (
                (kennedy, "fe7c4d8f22190c16", "Anthony M. Kennedy"),
                (breyer, "4e2040a65ce07c1e", "Stephen G. Breyer"),
            ),
            start=1,
        )
    }
    biographies = {body: set(witnesses)}
    # Plant a common owner to exercise the original subject check independently of ownership.
    owners = dict.fromkeys(witnesses, {"external:wrongly-shared"})
    review = dict(
        subject="Anthony M. Kennedy",
        external_owner="external:wrongly-shared",
        destination=witnesses[kennedy]["person_key"],
        destination_witness=kennedy,
        biographies=[
            dict(
                body_sha=body,
                pages="1–2",
                finding="Both biographies appear in the same PDF.",
                appearances={
                    key: {f: row[f] for f in HEARING_FIELDS}
                    for key, row in witnesses.items()
                },
            )
        ],
    )
    with pytest.raises(ValueError, match=f"occurrence evidence changed for {breyer}"):
        assignments([review], witnesses, biographies, owners, set())


def test_publisher_accepts_the_tracked_clearance_and_rejects_a_detached_claim():
    from scripts.measure.witness_directory_identity import REGISTRY
    from viewer_publication.person_decisions import (
        CLEARED_POLICY,
        validate_qualified_batch,
    )

    rows = json.loads(REGISTRY.read_text())
    validate_qualified_batch(rows)
    claim = next(
        row
        for row in rows
        if row["policy_version"] == CLEARED_POLICY and row["action"] == "accepted"
    )
    claim["evidence"] = ""
    with pytest.raises(ValueError, match="Missing witness clearance binding"):
        validate_qualified_batch(rows)


def test_clearance_requires_live_matching_evidence(tmp_path):
    import hashlib
    from scripts.measure.reviewed_witness_pairs import verify_clearance
    from scripts.measure.witness_ownership_audit import (
        LOCK,
        LOOKUP_SHA,
        PUBLICATION_SHA,
        policy_digest,
    )

    def save(name, content):
        data = json.dumps(content).encode()
        (tmp_path / name).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    files = {
        name: {"sha256": save(name, [])}
        for name in (
            "witness_career_claims.parquet",
            "witness_grant_disclosures.parquet",
        )
    }
    pins = dict(
        policySha256=policy_digest(),
        releaseId="r",
        asOf="2026-11-22",
        lookupManifestSha256=LOOKUP_SHA,
        sourceLockSha256=LOCK,
        publicationManifestSha256=PUBLICATION_SHA,
        ownersSha256="o",
        vetoSha256=save("veto", {}),
    )
    profile = dict(status="verified", entityId="id", witnessKeys=["key"])
    row = dict(status="verified", entityId="id", personKey="p")
    audit = dict(
        **pins,
        schema="ct-witness-attribution/1",
        profiles={"p": profile},
        witnesses={"key": row},
    )
    pins.update(
        attributionSha256=save("audit", audit),
        disclosurePointerSha256=save("pointer.json", dict(files=files)),
    )
    item = dict(
        external_owner="id",
        biographies=[dict(appearances={"key": dict(person_key="p")})],
    )
    review = dict(clearance=pins, ct_release="r", reviews=[item])
    args = (tmp_path / "audit", tmp_path / "veto", tmp_path)
    assert len(verify_clearance(review, *args)) == 64
    historical = copy.deepcopy(review)
    historical_audit = copy.deepcopy(audit)
    historical["clearance"]["policySha256"] = "0" * 64
    historical_audit["policySha256"] = "0" * 64
    historical["clearance"]["attributionSha256"] = save(
        "historical_audit", historical_audit
    )
    assert (
        len(
            verify_clearance(
                historical,
                tmp_path / "historical_audit",
                tmp_path / "veto",
                tmp_path,
            )
        )
        == 64
    )
    with pytest.raises(ValueError, match="requires"):
        verify_clearance(review, None, None, None)
    for field in (
        "releaseId",
        "publicationManifestSha256",
        "policySha256",
        "lookupManifestSha256",
        "ownersSha256",
        "vetoSha256",
        "attributionSha256",
        "disclosurePointerSha256",
    ):
        changed = copy.deepcopy(review)
        changed["clearance"][field] = "f" * 64
        with pytest.raises(ValueError):
            verify_clearance(changed, *args)
    for target in (profile, row):
        target["status"] = "held"
        pins["attributionSha256"] = save("audit", audit)
        with pytest.raises(ValueError, match="lacks positive"):
            verify_clearance(review, *args)
        target["status"] = "verified"
    save("witness_career_claims.parquet", [1])
    with pytest.raises(ValueError, match="differs"):
        verify_clearance(review, *args)

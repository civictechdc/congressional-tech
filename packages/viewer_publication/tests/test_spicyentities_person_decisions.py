import copy
import json
import os
from pathlib import Path

import pytest

from congress_api.retention.provenance import json_input, run_job
from docspec_client.client import NativeDatasets
from viewer_publication.archive_model import (
    REGISTRIES,
    REVIEWED_REGISTRIES,
    _validate_person_decisions,
)
from viewer_publication.person_decisions import (
    decision_digest,
    mismatched_reviewed_sources_sql,
    unqualified_batch_sql,
)


def registry():
    path = (
        Path(__file__).resolve().parents[3] / "model/registries/person-decisions.json"
    )
    return json.loads(path.read_text())


def reviewed():
    return next(
        r
        for r in registry()
        if r["decision_id"] == "ct-spicyentities-v41-db2cb2c2a6585938"
    )


def test_review_binds_evidence_target_and_single_active_assignment():
    valid = reviewed()
    _validate_person_decisions([valid])
    for field, value in [
        ("candidate_digest", "malformed"),
        ("target_key", "1234567890abcdef"),
        ("evidence", "different evidence"),
    ]:
        with pytest.raises(ValueError, match="binding"):
            _validate_person_decisions([{**valid, field: value}])
    bad = copy.deepcopy(valid)
    target = next(r for r in bad["review_refs"] if r["role"] == "target")
    target["prior_person_key"] = "1234567890abcdef"
    bad["candidate_digest"] = decision_digest(bad)
    with pytest.raises(ValueError, match="references disagree"):
        _validate_person_decisions([bad])
    # Historical records can retain their original digest policy. Only one active decision may apply.
    old = dict(
        decision_id="prior-decision",
        policy_version="person-v1",
        kind="merge",
        action="accepted",
        witness_key=valid["witness_key"],
        target_key="old",
        evidence="archived review",
    )
    with pytest.raises(ValueError, match="Competing"):
        _validate_person_decisions([valid, old])
    revocation = {
        **old,
        "action": "revoked",
        "target_key": old["decision_id"],
        "decision_id": "revoke-prior",
    }
    _validate_person_decisions([valid, old, revocation])


def test_archive_model_checks_observed_source_and_survivor(tmp_path):
    valid = reviewed()
    engine = NativeDatasets.from_config(os.environ["DOCSPEC_JOB_CONFIG"])
    refs = {ref["witness_key"]: ref for ref in valid["review_refs"]}
    base = [
        dict(
            witness_key=wk,
            person_key=valid["target_key"],
            prior=ref["prior_person_key"],
            digest=ref["record_sha"],
            source_locator=ref["source_locator"],
        )
        for wk, ref in refs.items()
    ]
    inputs = [
        json_input(
            tmp_path, "person_decisions", [valid], **REGISTRIES["person_decisions"]
        )
    ]
    steps, queries = [], []
    mutations = {
        "correct": {},
        "changed_record": {"digest": "0" * 64},
        "wrong_prior": {"prior": "c" * 16},
        "wrong_survivor": {"person_key": "b" * 16},
        "wrong_locator": {"source_locator": "different"},
    }
    for name, change in mutations.items():
        observed = "observed_" + name
        records = [
            {**original, **change} if idx == 0 else original
            for idx, original in enumerate(base)
        ]
        inputs.append(
            json_input(
                tmp_path,
                observed,
                records,
                witness_key="Utf8",
                person_key="Utf8",
                prior="Utf8",
                digest="Utf8",
                source_locator="Utf8",
            )
        )
        prior, current = "prior_" + name, "current_" + name
        steps.extend(
            [
                dict(
                    name=prior,
                    sql=f"SELECT witness_key,prior AS person_key, cast(NULL AS VARCHAR) AS superseded_by FROM {observed}",
                ),
                dict(
                    name=current,
                    sql=f"""SELECT witness_key,person_key,cast(NULL AS BIGINT) AS event_id,decode(digest,'hex') AS record_sha,
                          source_locator,cast(NULL AS VARCHAR) AS superseded_by FROM {observed}""",
                ),
            ]
        )
        sql = (
            mismatched_reviewed_sources_sql(True)
            .replace("prior_witnesses", prior)
            .replace("witnesses_export", current)
        )
        queries.append(dict(name=name, sql=f"SELECT ({sql}) AS violations"))
    actual = run_job(
        tmp_path / "job",
        engine,
        inputs=inputs,
        steps=steps,
        outputs=[],
        queries=queries,
    )
    assert actual["correct"][0]["violations"] == 0
    assert all(
        actual[name][0]["violations"] > 0 for name in mutations if name != "correct"
    )


@pytest.mark.parametrize("change", ["missing", "policy", "receipt", "release"])
def test_v2_requires_frozen_clearance_at_registry_and_native_admission(
    tmp_path, monkeypatch, change
):
    import hashlib
    from viewer_publication import person_decisions

    measure = Path(__file__).resolve().parents[3] / "scripts/measure"
    receipt = "fixtures/reviewed-witness-pairs-v2.json"
    for path in (
        receipt,
        "fixtures/reviewed-witness-successors.json",
        "witness_ownership_audit.py",
        "witness_directory_identity.py",
    ):
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_bytes((measure / path).read_bytes())
    monkeypatch.setattr(person_decisions, "MEASURE", tmp_path)
    if change == "policy":
        (tmp_path / "witness_ownership_audit.py").write_text("# edited policy")
        (tmp_path / "witness_directory_identity.py").write_text("# edited identity")
        REVIEWED_REGISTRIES["person_decisions"](registry())
        assert "person-reviewed-witness-pairs-v2" in unqualified_batch_sql()
        assert "person-reviewed-witness-pairs-v2" in mismatched_reviewed_sources_sql(
            False
        )
        return
    if change == "missing":
        (tmp_path / receipt).unlink()
    elif change == "receipt":
        review = json.loads((tmp_path / receipt).read_text())
        review["clearance"]["vetoSha256"] = "0" * 64
        (tmp_path / receipt).write_text(json.dumps(review))
    else:
        review = json.loads((tmp_path / receipt).read_text())
        review["clearance"]["releaseId"] = "other-release"
        payload = json.dumps(review).encode()
        (tmp_path / receipt).write_bytes(payload)
        monkeypatch.setattr(
            person_decisions,
            "CLEARANCE_FILE_SHA256",
            hashlib.sha256(payload).hexdigest(),
        )
    with pytest.raises(ValueError, match="clearance"):
        REVIEWED_REGISTRIES["person_decisions"](registry())
    with pytest.raises(ValueError, match="clearance"):
        unqualified_batch_sql()
    with pytest.raises(ValueError, match="clearance"):
        mismatched_reviewed_sources_sql(False)


def test_v2_refuses_unreviewed_profile_membership(tmp_path):
    row = next(
        r
        for r in registry()
        if r["policy_version"] == "person-reviewed-witness-pairs-v2"
    )
    source, _, target = row["review_refs"]
    base = [
        dict(
            witness_key=ref["witness_key"],
            person_key=row["target_key"],
            digest=ref["record_sha"],
            source_locator=ref["source_locator"],
            superseded_by=None,
        )
        for ref in (source, target)
    ]
    for key, successor in (
        ("8b187f2770262b41", source),
        ("b49b1f60ab1746e3", source),
        ("bc7bebb489041cc8", target),
    ):
        base.append(
            dict(base[0], witness_key=key, superseded_by=successor["witness_key"])
        )

    inputs = [
        json_input(
            tmp_path, "person_decisions", [row], **REGISTRIES["person_decisions"]
        )
    ]
    revocation = dict(
        decision_id="withdraw-v2",
        policy_version="person-v1",
        action="revoked",
        kind="merge",
        target_key=row["decision_id"],
        evidence="withdrawn",
    )
    inputs.append(
        json_input(
            tmp_path, "withdrawn", [row, revocation], **REGISTRIES["person_decisions"]
        )
    )
    steps, queries = [], []
    new = dict(base[0], witness_key="e" * 16)
    for name, records in {
        "exact": base,
        "before": [
            dict(record, person_key=source["prior_person_key"])
            if record["witness_key"] == source["witness_key"]
            or record["superseded_by"] == source["witness_key"]
            else record
            for record in base
        ],
        "absent": [dict(new, person_key="f" * 16)],
        "extra_target": [*base, new],
        "extra_source": [*base, dict(new, person_key=source["prior_person_key"])],
        "mixed_prior": [
            *base[:2],
            dict(base[2], person_key=source["prior_person_key"]),
            *base[3:],
        ],
        "missing_history": base[:-1],
        "wrong_successor": [
            *base[:-1],
            dict(base[-1], superseded_by=source["witness_key"]),
        ],
        "duplicate": [*base[:-1], base[-2]],
    }.items():
        inputs.append(
            json_input(
                tmp_path,
                f"rows_{name}",
                records,
                witness_key="Utf8",
                person_key="Utf8",
                digest="Utf8",
                source_locator="Utf8",
                superseded_by="Utf8",
            )
        )
        steps.append(
            dict(
                name=f"current_{name}",
                sql=f"""
            SELECT witness_key,person_key,cast(NULL AS BIGINT) AS event_id,decode(digest,'hex') AS record_sha,
                   source_locator,superseded_by FROM rows_{name}""",
            )
        )
        sql = mismatched_reviewed_sources_sql(False).replace(
            "witnesses_export", f"current_{name}"
        )
        queries.append(dict(name=name, sql=f"SELECT ({sql}) AS violations"))
    for name in (
        "before",
        "exact",
        "missing_history",
        "extra_source",
        "mixed_prior",
        "wrong_successor",
    ):
        sql = (
            mismatched_reviewed_sources_sql(True)
            .replace("witnesses_export", "current_exact")
            .replace("prior_witnesses", f"current_{name}")
        )
        queries.append(dict(name="prior_" + name, sql=f"SELECT ({sql}) AS violations"))
    sql = (
        mismatched_reviewed_sources_sql(False)
        .replace("witnesses_export", "current_before")
        .replace("person_decisions", "withdrawn")
    )
    queries.append(dict(name="revocation", sql=f"SELECT ({sql}) AS violations"))
    actual = run_job(
        tmp_path / "job",
        NativeDatasets.from_config(os.environ["DOCSPEC_JOB_CONFIG"]),
        inputs=inputs,
        steps=steps,
        outputs=[],
        queries=queries,
    )
    assert {name for name, result in actual.items() if not result[0]["violations"]} == {
        "exact",
        "absent",
        "prior_before",
        "prior_exact",
        "revocation",
    }


def test_v2_requires_the_receipt_on_the_actual_decision(tmp_path):
    rows = registry()
    reviewed_row = next(
        r for r in rows if r["policy_version"] == "person-reviewed-witness-pairs-v2"
    )
    reviewed_row["evidence"] = "missing clearance"
    # Even if the batch digest column has not changed, native admission checks the evidence.
    result = run_job(
        tmp_path / "job",
        NativeDatasets.from_config(os.environ["DOCSPEC_JOB_CONFIG"]),
        inputs=[
            json_input(
                tmp_path, "person_decisions", rows, **REGISTRIES["person_decisions"]
            )
        ],
        steps=[],
        outputs=[],
        queries=[
            dict(name="batch", sql=f"SELECT ({unqualified_batch_sql()}) AS violations")
        ],
    )
    assert result["batch"][0]["violations"] == 1
    reviewed_row["candidate_digest"] = decision_digest(reviewed_row)
    with pytest.raises(ValueError, match="clearance"):
        REVIEWED_REGISTRIES["person_decisions"](rows)


def test_normal_publication_refuses_rebound_genuine_anchor(tmp_path):
    correct = registry()
    forged = copy.deepcopy(correct)
    browder = next(
        r for r in forged if r["decision_id"] == "ct-spicyentities-v41-db2cb2c2a6585938"
    )
    silva = next(
        r
        for r in correct
        if r["target_key"] == "3c0e10d053f084b5" and r.get("review_refs")
    )
    browder["target_key"] = silva["target_key"]
    for i, ref in enumerate(browder["review_refs"]):
        if ref["role"] == "target":
            browder["review_refs"][i] = next(
                r for r in silva["review_refs"] if r["role"] == "target"
            )
    browder["candidate_digest"] = decision_digest(browder)
    forged_pair = copy.deepcopy(correct)
    allen = next(
        r
        for r in forged_pair
        if r["decision_id"] == "ct-reviewed-witness-pairs-2a0208241fb6a49d"
    )
    allen["target_key"] = silva["target_key"]
    allen["review_refs"][-1] = next(
        r for r in silva["review_refs"] if r["role"] == "target"
    )
    allen["candidate_digest"] = decision_digest(allen)
    extra_null = {
        **allen,
        "decision_id": "ct-reviewed-witness-pairs-d485123ae7a15ab8",
        "witness_key": "d485123ae7a15ab8",
        "candidate_digest": None,
        "review_refs": None,
    }
    missing_refs = copy.deepcopy(correct)
    pairs_record = next(
        r for r in missing_refs if r["decision_id"] == allen["decision_id"]
    )
    pairs_record["review_refs"] = None
    wrong_roles = copy.deepcopy(correct)
    pairs_record = next(
        r for r in wrong_roles if r["decision_id"] == allen["decision_id"]
    )
    pairs_record["review_refs"][-1]["role"] = "source"
    # All three anchors and the recomputed decision digest are individually well formed.
    _validate_person_decisions(forged)
    _validate_person_decisions(forged_pair)
    admit = REVIEWED_REGISTRIES["person_decisions"]
    admit(correct)
    with pytest.raises(ValueError, match="qualified batch"):
        admit(forged)
    with pytest.raises(ValueError, match="qualified batch"):
        admit(forged_pair)
    without_review = [r for r in correct if not r.get("review_refs")]
    with pytest.raises(ValueError, match="qualified batch"):
        admit(without_review)
    # The original accepted evidence remains in the ledger after a legitimate revocation.
    admit(
        [
            *correct,
            dict(
                decision_id="revoke-reviewed-record",
                policy_version="person-v1",
                action="revoked",
                kind="merge",
                target_key=browder["decision_id"],
                evidence="review corrected",
            ),
        ]
    )

    inputs, queries = [], []
    for name, rows in (
        ("correct", correct),
        ("forged", forged),
        ("forged_pair", forged_pair),
        ("omitted", without_review),
        ("extra_null", [*correct, extra_null]),
        ("missing_refs", missing_refs),
        ("wrong_roles", wrong_roles),
    ):
        inputs.append(
            json_input(tmp_path, name, rows, **REGISTRIES["person_decisions"])
        )
        sql = unqualified_batch_sql().replace("FROM person_decisions", f"FROM {name}")
        queries.append(dict(name=name + "_result", sql=f"SELECT ({sql}) AS violations"))
    actual = run_job(
        tmp_path / "job",
        NativeDatasets.from_config(os.environ["DOCSPEC_JOB_CONFIG"]),
        inputs=inputs,
        steps=[],
        outputs=[],
        queries=queries,
    )
    assert {name: result[0]["violations"] for name, result in actual.items()} == {
        "correct_result": 0,
        "forged_result": 1,
        "forged_pair_result": 1,
        "omitted_result": 1,
        "extra_null_result": 1,
        "missing_refs_result": 1,
        "wrong_roles_result": 1,
    }


def test_superseded_print_requires_exact_active_roster_citation(tmp_path):
    review = next(
        r
        for r in registry()
        if r["decision_id"] == "ct-spicyentities-v41-fc025aa47045c6e6"
    )
    receipt = (
        Path(__file__).resolve().parents[3]
        / "scripts/measure/fixtures/reviewed-witness-successors.json"
    )
    roster = next(
        r
        for r in json.loads(receipt.read_bytes())
        if r["original"] == review["witness_key"]
    )
    refs = {ref["witness_key"]: ref for ref in review["review_refs"]}
    refs[roster["successor"]] = roster
    rows = [
        dict(
            witness_key=key,
            event_id=roster["event_id"],
            person_key=review["target_key"],
            source_locator=ref["source_locator"],
            digest=ref["record_sha"],
            superseded_by=roster["successor"] if key == roster["original"] else None,
        )
        for key, ref in refs.items()
    ]
    inputs = [
        json_input(
            tmp_path, "person_decisions", [review], **REGISTRIES["person_decisions"]
        )
    ]
    steps, queries = [], []
    for name, change in {
        "qualified": {},
        "missing": {"witness_key": "d" * 16},
        "different_session": {"event_id": 1},
        "different_owner": {"person_key": "f" * 16},
        "changed_bytes": {"digest": "0" * 64},
        "changed_locator": {"source_locator": "different"},
        "chain": {"superseded_by": "f" * 16},
    }.items():
        inputs.append(
            json_input(
                tmp_path,
                "rows_" + name,
                [*rows[:-1], rows[-1] | change],
                witness_key="Utf8",
                event_id="Int64",
                person_key="Utf8",
                digest="Utf8",
                source_locator="Utf8",
                superseded_by="Utf8",
            )
        )
        steps.append(
            dict(
                name="current_" + name,
                sql=f"SELECT *,decode(digest,'hex') AS record_sha FROM rows_{name}",
            )
        )
        sql = mismatched_reviewed_sources_sql(False).replace(
            "witnesses_export", "current_" + name
        )
        queries.append(dict(name=name, sql=f"SELECT ({sql}) AS violations"))
    result = run_job(
        tmp_path / "job",
        NativeDatasets.from_config(os.environ["DOCSPEC_JOB_CONFIG"]),
        inputs=inputs,
        steps=steps,
        outputs=[],
        queries=queries,
    )
    assert {k for k, rows in result.items() if not rows[0]["violations"]} == {
        "qualified"
    }

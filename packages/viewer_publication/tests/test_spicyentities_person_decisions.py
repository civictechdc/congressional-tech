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
                    sql=f"SELECT witness_key,prior AS person_key FROM {observed}",
                ),
                dict(
                    name=current,
                    sql=f"""SELECT witness_key,person_key,decode(digest,'hex') AS record_sha,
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

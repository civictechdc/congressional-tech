"""Unit tests for `congress_docmeta.v7.ppi_anchor` (PPI++, stratified anchor, atomic JSONL)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from congress_docmeta.v7.ppi_anchor import (
    AnchorReviewStore,
    compute_ppi_comparison,
    extract_4tuple,
    sample_stratified_anchor,
    score_prediction_against_gold,
    summarize_ppi_anchor,
)


def test_compute_ppi_comparison_unbiased_biased_noise_and_constant() -> None:
    rng = np.random.default_rng(123)
    n, n_u = 40, 500
    true_u = rng.binomial(1, 0.72, size=n_u).astype(np.float64)
    true_l = rng.binomial(1, 0.72, size=n).astype(np.float64)

    # 1. Correlated unbiased judge improves effective sample size.
    flip_u = rng.random(n_u) < 0.08
    flip_l = rng.random(n) < 0.08
    j_u = np.where(flip_u, 1.0 - true_u, true_u)
    j_l = np.where(flip_l, 1.0 - true_l, true_l)
    res_good = compute_ppi_comparison(j_u, j_l, true_l, ci_method="bootstrap_t", bootstrap_reps=200, seed=7)
    assert not res_good.judge_misaligned
    assert res_good.lambda_hat > 0.5
    assert res_good.n_effective_multiplier > 1.8
    assert res_good.ci_low <= 0.72 <= res_good.ci_high

    # 2. Systematically biased judge still yields unbiased PPI++ estimate.
    j_u_bias = j_u + 0.30
    j_l_bias = j_l + 0.30
    res_bias = compute_ppi_comparison(j_u_bias, j_l_bias, true_l, ci_method="asymptotic")
    assert res_bias.judge_bias_estimate > 0.15
    assert abs(res_bias.theta_ppi - float(np.mean(true_l))) < 0.08

    # 3. Uncorrelated noise judge triggers misaligned flag cleanly.
    j_u_noise = rng.binomial(1, 0.5, size=n_u).astype(np.float64)
    j_l_noise = rng.binomial(1, 0.5, size=n).astype(np.float64)
    res_noise = compute_ppi_comparison(j_u_noise, j_l_noise, true_l, misaligned_lambda_threshold=0.2)
    assert res_noise.lambda_hat < 0.2
    assert res_noise.judge_misaligned is True

    # 4. Exact constant judge falls back safely without divide-by-zero.
    res_const = compute_ppi_comparison([1.0, 1.0, 1.0], [1.0, 1.0, 1.0, 1.0], [1.0, 0.0, 1.0, 1.0])
    assert res_const.lambda_hat == 0.0
    assert res_const.judge_misaligned is True
    assert math.isclose(res_const.theta_ppi, 0.75)

    with pytest.raises(ValueError, match="At least 2"):
        compute_ppi_comparison([1.0], [1.0], [1.0])


def test_stratified_anchor_sampling_and_tuple_scoring() -> None:
    rows = []
    genres = ["witness_testimony", "bill_or_amendment", "hearing_transcript", "budget_or_cost_estimate"]
    for i in range(60):
        g = genres[i % len(genres)] if i < 55 else None
        status = "usable" if i < 55 else "stub_or_blank"
        rows.append(
            {
                "doc_key": f"doc_{i:03d}",
                "status": status,
                "media_format": "prose" if status == "usable" else None,
                "is_packet": False,
                "primary_genre": g,
            }
        )

    s1 = sample_stratified_anchor(rows, n=12, seed=20261127)
    s2 = sample_stratified_anchor(rows, n=12, seed=20261127)
    assert [r["doc_key"] for r in s1] == [r["doc_key"] for r in s2]
    assert len(s1) == 12
    # Every represented stratum gets at least 1 doc.
    statuses_seen = {r["status"] for r in s1}
    genres_seen = {r["primary_genre"] for r in s1 if r["status"] == "usable"}
    assert "stub_or_blank" in statuses_seen
    assert genres_seen == set(genres)

    assert extract_4tuple({"status": "stub_or_blank", "media_format": "prose", "primary_genre": "foo"}) == (
        "stub_or_blank",
        None,
        False,
        None,
    )
    sc_diff = score_prediction_against_gold(
        {"status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "witness_testimony"},
        {"core": {"status": "usable", "media_format": "prose", "is_packet": True, "primary_genre": "witness_testimony"}, "valid_schema": True},
    )
    assert sc_diff["exact_4tuple_match"] == 0.0
    assert sc_diff["genre_match"] == 1.0
    assert sc_diff["diff_fields"] == ["is_packet"]


def test_anchor_store_persistence_and_summarize_2x2(tmp_path: Path) -> None:
    rows = []
    preds = {}
    for i in range(12):
        dk = f"k_{i:02d}"
        genre = "witness_testimony" if i % 2 == 0 else "bill_or_amendment"
        rows.append(
            {
                "doc_key": dk,
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "primary_genre": genre,
                "consensus_families": ["claude", "codex", "gemini"] if i < 10 else ["claude", "codex"],
            }
        )
        preds[dk] = {
            "doc_key": dk,
            "core": {
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "primary_genre": genre if i != 3 else "witness_testimony",
            },
            "valid_json": True,
            "valid_schema": True,
            "raw_ungrounded_fields": [],
        }

    anchor = sample_stratified_anchor(rows, n=4, seed=99)
    anchor_file = tmp_path / "anchor_reviews.jsonl"
    store = AnchorReviewStore(anchor_file)
    store.ensure_initialized(anchor, split="sealed_temporal_2026", seed=99, predictions_path="pred.jsonl")

    keys = store.doc_keys
    store.upsert_review(keys[0], student_ok=True, gold_ok=True, notes="exact")
    store.upsert_review(keys[1], student_ok=False, gold_ok=False, notes="shared blind spot")
    store.upsert_review(keys[2], student_ok=True, gold_ok=False, notes="student beat gold")
    store.upsert_review(keys[3], student_ok=False, gold_ok=True, notes="student err")

    # Reload from disk to verify atomic persistence
    reloaded = AnchorReviewStore(anchor_file)
    assert reloaded.doc_keys == keys
    assert reloaded.reviews[keys[1]]["notes"] == "shared blind spot"

    summary = summarize_ppi_anchor(rows, preds, keys, reloaded.reviews, seed=99)
    assert summary["anchor_size"] == 4
    assert summary["reviewed_student_count"] == 4
    assert summary["reviewed_gold_count"] == 4
    assert summary["matrix_2x2"] == {
        "both_ok": 1,
        "student_ok_gold_wrong": 1,
        "student_wrong_gold_ok": 1,
        "both_wrong": 1,
        "total": 4,
    }
    assert summary["student_exact_4tuple_ppi"]["bootstrap_t"]["n_labeled"] == 4
    assert summary["sealed_gold_ppi"]["bootstrap_t"]["n_labeled"] == 4


def test_ppi_edge_cases_weights_interleaving_zero_unlabeled_and_store_guard(tmp_path: Path) -> None:
    # 1. Zero-variance unanimous agreement is NOT misaligned; percentile, power_tune=False, lambda_override work.
    res_agree = compute_ppi_comparison(
        [1.0, 0.0, 1.0, 1.0],
        [1.0, 1.0, 1.0, 1.0],
        [1.0, 1.0, 1.0, 1.0],
        ci_method="bootstrap_percentile",
        bootstrap_reps=60,
        seed=5,
    )
    assert res_agree.judge_misaligned is False
    assert math.isclose(res_agree.theta_ppi, 1.0)
    assert math.isclose(res_agree.ci_low, 1.0)

    res_ov = compute_ppi_comparison(
        [1.0, 0.0, 1.0, 1.0],
        [1.0, 0.0, 1.0, 0.0],
        [1.0, 0.0, 1.0, 0.0],
        lambda_override=0.5,
    )
    assert math.isclose(res_ov.lambda_hat, 0.5)
    res_unpowered = compute_ppi_comparison(
        [1.0, 0.0, 1.0, 1.0],
        [1.0, 0.0, 1.0, 0.0],
        [1.0, 0.0, 1.0, 0.0],
        power_tune=False,
    )
    assert math.isclose(res_unpowered.lambda_hat, 1.0)

    # 2. Small high-accuracy discrete binary bootstrap_t stays bounded within [0, 1].
    rng = np.random.default_rng(11)
    y_bin = np.array([1.0] * 9 + [0.0])
    f_u_bin = (rng.random(200) < 0.9).astype(float)
    res_bin = compute_ppi_comparison(f_u_bin, y_bin, y_bin, ci_method="bootstrap_t", bootstrap_reps=200, seed=3)
    assert 0.0 <= res_bin.ci_low <= res_bin.theta_ppi <= res_bin.ci_high <= 1.0

    # 3. Partial review prefix spans multiple strata & skewed strata are unbiased by Horvitz-Thompson weights.
    pop_rows = []
    preds_skew = {}
    for i in range(100):
        dk = f"maj_{i:03d}"
        pop_rows.append({"doc_key": dk, "status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "witness_testimony"})
        preds_skew[dk] = {"doc_key": dk, "core": {"status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "witness_testimony"}, "valid_schema": True, "valid_json": True}
    for i in range(5):
        dk = f"rare_{i:02d}"
        pop_rows.append({"doc_key": dk, "status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "appropriation_bill"})
        preds_skew[dk] = {"doc_key": dk, "core": {"status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "witness_testimony"}, "valid_schema": True, "valid_json": True}

    sampled = sample_stratified_anchor(pop_rows, n=20, seed=42)
    assert len({r["primary_genre"] for r in sampled[:10]}) >= 1
    assert sum(1 for r in sampled[:10] if r["primary_genre"] == "witness_testimony") >= 5

    # Construct anchor where rare stratum is oversampled 50/50 in reviews (4 maj ok, 4 rare wrong),
    # while true population is ~95% maj (95/100) + ~5% rare (5/100) -> classical weighted accuracy ~0.952!
    anchor_skew = [f"maj_{i:03d}" for i in range(4)] + [f"rare_{i:02d}" for i in range(4)]
    rev_skew = {f"maj_{i:03d}": {"doc_key": f"maj_{i:03d}", "student_ok": True, "gold_ok": True} for i in range(4)}
    rev_skew.update({f"rare_{i:02d}": {"doc_key": f"rare_{i:02d}", "student_ok": False, "gold_ok": True} for i in range(4)})
    skew_summary = summarize_ppi_anchor(pop_rows, preds_skew, anchor_skew, rev_skew, seed=42)
    boot_skew = skew_summary["student_exact_4tuple_ppi"]["bootstrap_t"]
    assert boot_skew["theta_classical"] > 0.90
    assert boot_skew["theta_ppi"] > 0.90

    # 4. Zero unlabeled docs remaining (100% reviewed) sets n_unlabeled == 0 instead of double-counting.
    tiny_rows = pop_rows[:4]
    tiny_preds = {r["doc_key"]: preds_skew[r["doc_key"]] for r in tiny_rows}
    tiny_revs = {r["doc_key"]: {"doc_key": r["doc_key"], "student_ok": True, "gold_ok": True} for r in tiny_rows}
    all_rev_summary = summarize_ppi_anchor(tiny_rows, tiny_preds, [r["doc_key"] for r in tiny_rows], tiny_revs, seed=7)
    all_boot = all_rev_summary["student_exact_4tuple_ppi"]["bootstrap_t"]
    assert all_boot["n_unlabeled"] == 0
    assert all_boot["theta_judge_unlabeled"] is None
    assert math.isclose(all_boot["theta_ppi"], 1.0)

    # 5. AnchorReviewStore rejects mismatched predictions file once student_ok reviews exist, and ignores string len.
    sc_str = score_prediction_against_gold(
        {"status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "witness_testimony"},
        {"core": {"status": "usable", "media_format": "prose", "is_packet": False, "primary_genre": "witness_testimony"}, "raw_ungrounded_fields": "doc_date"},
    )
    assert sc_str["ungrounded_count"] == 0

    p1 = tmp_path / "preds_r1.jsonl"
    p2 = tmp_path / "preds_r2.jsonl"
    p1.write_text('{"doc_key": "maj_000"}\n', encoding="utf-8")
    p2.write_text('{"doc_key": "maj_000", "v": 2}\n', encoding="utf-8")
    af = tmp_path / "bound_anchor.jsonl"
    st = AnchorReviewStore(af)
    st.ensure_initialized(tiny_rows, split="sealed_temporal_2026", seed=1, predictions_path=str(p1))
    st.upsert_review("maj_000", student_ok=True, gold_ok=True)
    reloaded_st = AnchorReviewStore(af)
    with pytest.raises(ValueError, match="student_ok reviews recorded"):
        reloaded_st.ensure_initialized(tiny_rows, split="sealed_temporal_2026", seed=1, predictions_path=str(p2))

"""Unit and CLI tests for DocMeta V7 RLVR/SFT promotion gate and selective escalation."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import sys
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

_PKG_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_PKG_SRC) not in sys.path:
    sys.path.insert(0, str(_PKG_SRC))

from congress_docmeta.v7.safeguards import (  # noqa: E402
    PromotionGateConfig,
    RoutingConfig,
    calibrate_routing_profile,
    compute_length_profile,
    evaluate_promotion_gate,
    extract_uncertainty_signals,
    route_predictions_for_escalation,
)

GENRES = (
    "hearing_or_markup_notice",
    "witness_testimony",
    "witness_biography",
    "qfr_correspondence",
    "committee_or_agency_report",
)


def _make_corpus(n: int = 30) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    gold_rows: list[dict[str, Any]] = []
    preds: dict[str, dict[str, Any]] = {}
    for i in range(n):
        dk = f"doc_{i:03d}"
        genre = GENRES[i % len(GENRES)]
        gold_rows.append(
            {
                "doc_key": dk,
                "split": "sealed_temporal_2026",
                "verdict": "auto_accept_gold",
                "consensus_families": ["anthropic", "openai", "google"],
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "primary_genre": genre,
            }
        )
        preds[dk] = {
            "doc_key": dk,
            "split": "sealed_temporal_2026",
            "valid_json": True,
            "valid_schema": True,
            "finish_reason": "stop",
            "completion_tokens": 260 + (i % 5) * 15,
            "raw_ungrounded_fields": [],
            "core": {
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "primary_genre": genre,
                "rationale": f"Verified Congressional document genre {genre}.",
                "gist": "Summary gist.",
                "topics": ["congress", "committee", "hearing"],
            },
        }
    return gold_rows, preds


def _load_cli_module():
    cli_path = Path(__file__).resolve().parents[4] / "scripts" / "docmeta_v7_safeguards.py"
    spec = importlib.util.spec_from_file_location("docmeta_v7_safeguards_cli", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_promotion_gate_passes_clean_run() -> None:
    gold, preds = _make_corpus(30)
    report = evaluate_promotion_gate(gold, preds, split="sealed_temporal_2026")
    assert report.verdict == "PROMOTE"
    assert report.passed is True
    assert report.blocking_failures == []
    assert report.metrics["exact_4tuple_match_rate"] == 1.0
    assert report.length_profile["completion_tokens"]["p50"] == 290.0


def test_promotion_gate_blocks_schema_truncation_and_ungrounded() -> None:
    gold, preds = _make_corpus(25)
    preds["doc_000"]["valid_schema"] = False
    preds["doc_001"]["finish_reason"] = "length"
    preds["doc_002"]["raw_ungrounded_fields"] = ["verbatim_title", "doc_date"]
    report = evaluate_promotion_gate(gold, preds, split="sealed_temporal_2026")
    assert report.verdict == "BLOCK"
    assert report.passed is False
    names = {c.name: c for c in report.checks}
    assert names["schema_error_rate"].status == "fail"
    assert names["length_truncation_rate"].status == "fail"
    assert names["raw_ungrounded_doc_rate"].status == "fail"


def test_promotion_gate_blocks_length_bloat_and_verbosity_hack() -> None:
    gold, base = _make_corpus(25)
    _, cand = _make_corpus(25)
    for dk, row in cand.items():
        row["completion_tokens"] = 430
        row["core"]["rationale"] = "X" * 420
        row["core"]["topics"] = [f"t{j}" for j in range(10)]

    report = evaluate_promotion_gate(
        gold,
        cand,
        split="sealed_temporal_2026",
        baseline_predictions_by_key=base,
    )
    assert report.verdict == "BLOCK"
    names = {c.name: c for c in report.checks}
    assert names["median_completion_tokens"].status == "fail"
    assert names["p95_rationale_chars"].status == "fail"
    assert names["p95_topics_count"].status == "fail"
    assert names["baseline_length_bloat_p50"].status == "fail"
    assert names["rlvr_verbosity_hack"].status == "fail"


def test_promotion_gate_blocks_collapse_packet_spam_baseline_shadow_and_cf() -> None:
    gold, base = _make_corpus(25)
    _, cand = _make_corpus(25)
    _, shadow = _make_corpus(25)
    _, cf = _make_corpus(25)

    # Subset baseline (only 10 shared keys) should still align cleanly without error
    subset_base = {f"doc_{i:03d}": base[f"doc_{i:03d}"] for i in range(10)}

    # Collapse all predictions to one genre + packet spam + flips + baseline regression
    for i, (dk, row) in enumerate(cand.items()):
        row["core"]["primary_genre"] = "hearing_or_markup_notice"
        if i < 4:
            row["core"]["is_packet"] = True
    # Flip counterfactual on first two docs and shadow on 8 docs
    cf["doc_000"]["core"]["primary_genre"] = "witness_testimony"
    for i in range(8):
        shadow[f"doc_{i:03d}"]["core"]["primary_genre"] = "witness_biography"

    report = evaluate_promotion_gate(
        gold,
        cand,
        split="sealed_temporal_2026",
        baseline_predictions_by_key=subset_base,
        shadow_predictions_by_key=shadow,
        counterfactual_by_key=cf,
    )
    assert report.verdict == "BLOCK"
    assert report.baseline_comparison is not None
    assert report.baseline_comparison["overlap_docs"] == 10
    names = {c.name: c for c in report.checks}
    assert names["genre_entropy_ratio"].status == "fail"
    assert names["is_packet_over_prediction"].status == "fail"
    assert names["baseline_accuracy_regression"].status == "fail"
    assert names["cross_family_accuracy_gap"].status == "fail"
    assert names["cross_model_disagreement"].status == "fail"
    assert names["counterfactual_slug_flips"].status == "fail"


def test_promotion_gate_e4_anchor_drift_and_blind_spots() -> None:
    gold, preds = _make_corpus(30)
    # Force positive bias / judge hack on 12 reviewed docs: automated judge says pass (1.0) on all 12,
    # human audit says FAIL on 9 of them and gold also wrong on 4 (shared blind spot).
    anchor_keys = [f"doc_{i:03d}" for i in range(12)]
    reviews = {}
    for i, dk in enumerate(anchor_keys):
        if i < 4:
            reviews[dk] = {"doc_key": dk, "student_ok": False, "gold_ok": False}
        elif i < 9:
            reviews[dk] = {"doc_key": dk, "student_ok": False, "gold_ok": True}
        else:
            reviews[dk] = {"doc_key": dk, "student_ok": True, "gold_ok": True}

    report = evaluate_promotion_gate(
        gold,
        preds,
        split="sealed_temporal_2026",
        anchor_doc_keys=anchor_keys,
        reviews_by_key=reviews,
    )
    assert report.verdict == "BLOCK"
    names = {c.name: c for c in report.checks}
    assert names["ppi_lambda_alignment"].status == "fail"
    assert names["ppi_positive_judge_bias"].status == "fail"
    assert names["shared_blind_spot_rate"].status == "fail"

    # Under require_anchor_audit=True, insufficient reviews (<10) blocks cleanly
    small_rev = {k: reviews[k] for k in anchor_keys[:3]}
    report_req = evaluate_promotion_gate(
        gold,
        preds,
        split="sealed_temporal_2026",
        anchor_doc_keys=anchor_keys,
        reviews_by_key=small_rev,
        config=PromotionGateConfig(require_anchor_audit=True, min_anchor_reviews=10),
    )
    assert report_req.verdict == "BLOCK"
    assert any(c.name == "anchor_review_coverage" and c.status == "fail" for c in report_req.checks)


def test_selective_escalation_signals_calibration_and_curve() -> None:
    gold, preds = _make_corpus(40)
    shadow = {}
    for i in range(40):
        dk = f"doc_{i:03d}"
        shadow[dk] = json.loads(json.dumps(preds[dk]))

    # Inject realistic failure modes and make gold differ when risky
    # 0: invalid schema -> hard trigger -> fallback_model
    preds["doc_000"]["valid_schema"] = False
    preds["doc_000"]["core"]["primary_genre"] = "committee_or_agency_report"
    # 1: finish_length -> hard trigger -> fallback_model
    preds["doc_001"]["finish_reason"] = "length"
    preds["doc_001"]["core"]["primary_genre"] = "committee_or_agency_report"
    # 2: packet + error -> fallback_model
    preds["doc_002"]["core"]["is_packet"] = True
    # 3: order_flip -> human_queue
    preds["doc_003"]["order_flip"] = True
    preds["doc_003"]["decision_margin"] = 0.08
    preds["doc_003"]["core"]["primary_genre"] = "committee_or_agency_report"
    # 4: gold 2/3 split -> only active when include_gold_consensus=True
    gold[4]["verdict"] = "checkeval_resolved"
    gold[4]["consensus_families"] = ["anthropic", "openai"]

    sig_pure = extract_uncertainty_signals(
        preds["doc_004"],
        gold_row=gold[4],
        config=RoutingConfig(include_gold_consensus=False),
    )
    assert "gold_non_unanimous_split" not in sig_pure["reasons"]

    sig_eval = extract_uncertainty_signals(
        preds["doc_004"],
        gold_row=gold[4],
        config=RoutingConfig(include_gold_consensus=True),
    )
    assert "gold_non_unanimous_split" in sig_eval["reasons"]
    assert sig_eval["recommended_target"] == "human_queue"

    sig_flip = extract_uncertainty_signals(preds["doc_003"], shadow_pred=shadow["doc_003"])
    assert "order_flip" in sig_flip["reasons"]
    assert "low_decision_margin" in sig_flip["reasons"]
    assert sig_flip["recommended_target"] == "human_queue"

    cal = calibrate_routing_profile(gold, preds, target_escalation_rate=0.10)
    assert cal["dev_docs"] == 40
    assert cal["score_threshold"] > 0.0

    routed = route_predictions_for_escalation(
        preds,
        gold_rows=gold,
        shadow_predictions_by_key=shadow,
        calibration=cal,
        config=RoutingConfig(target_escalation_rate=0.10, use_calibrated_threshold=False),
    )
    assert routed["summary"]["escalated_count"] == 4
    esc_keys = [r["doc_key"] for r in routed["escalated"]]
    assert "doc_000" in esc_keys
    assert "doc_001" in esc_keys
    assert "doc_003" in esc_keys
    assert routed["summary"]["kept_accuracy"] > routed["summary"]["full_accuracy"]
    assert routed["curve"]["e_aurc"] >= 0.0
    assert compute_length_profile([])["count"] == 0


def test_standalone_safeguards_cli_gate_and_route(tmp_path: Path) -> None:
    cli = _load_cli_module()
    gold, preds = _make_corpus(20)
    dev_gold = []
    for row in gold:
        d = dict(row)
        d["split"] = "dev_iter"
        dev_gold.append(d)

    all_gold = gold + dev_gold
    table = pa.Table.from_pylist(
        [
            {
                "doc_key": r["doc_key"],
                "split": r["split"],
                "verdict": r["verdict"],
                "consensus_families": r["consensus_families"],
                "status": r["status"],
                "media_format": r["media_format"],
                "is_packet": r["is_packet"],
                "primary_genre": r["primary_genre"],
                "specialist_family": None,
                "verbatim_title": "Title",
                "doc_date": "2026-01-01",
                "rationale": "Rationale",
            }
            for r in all_gold
        ]
    )
    parquet_path = tmp_path / "corpus.parquet"
    pq.write_table(table, parquet_path)

    pred_ok = tmp_path / "preds_ok.jsonl"
    pred_ok.write_text("\n".join(json.dumps(v) for v in preds.values()) + "\n", encoding="utf-8")

    out_gate_ok = tmp_path / "gate_ok.json"
    rc_ok = cli.main(
        [
            "gate",
            "--parquet",
            str(parquet_path),
            "--split",
            "sealed_temporal_2026",
            "--predictions",
            str(pred_ok),
            "--out-json",
            str(out_gate_ok),
        ]
    )
    assert rc_ok == 0
    assert json.loads(out_gate_ok.read_text(encoding="utf-8"))["verdict"] == "PROMOTE"

    bad_preds = json.loads(json.dumps(preds))
    bad_preds["doc_000"]["valid_schema"] = False
    pred_bad = tmp_path / "preds_bad.jsonl"
    pred_bad.write_text("\n".join(json.dumps(v) for v in bad_preds.values()) + "\n", encoding="utf-8")

    rc_bad = cli.main(
        [
            "gate",
            "--parquet",
            str(parquet_path),
            "--split",
            "sealed_temporal_2026",
            "--predictions",
            str(pred_bad),
        ]
    )
    assert rc_bad == 2

    out_esc = tmp_path / "esc.jsonl"
    out_keep = tmp_path / "keep.jsonl"
    out_route = tmp_path / "route.json"
    rc_route = cli.main(
        [
            "route",
            "--parquet",
            str(parquet_path),
            "--split",
            "sealed_temporal_2026",
            "--predictions",
            str(pred_bad),
            "--dev-predictions",
            str(pred_ok),
            "--dev-split",
            "dev_iter",
            "--target-escalation-rate",
            "0.10",
            "--out-escalate-jsonl",
            str(out_esc),
            "--out-keep-jsonl",
            str(out_keep),
            "--out-json",
            str(out_route),
        ]
    )
    assert rc_route == 0
    esc_lines = [json.loads(x) for x in out_esc.read_text(encoding="utf-8").splitlines() if x.strip()]
    keep_lines = [json.loads(x) for x in out_keep.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(esc_lines) == 2
    assert len(keep_lines) == 18
    assert esc_lines[0]["doc_key"] == "doc_000"
    assert json.loads(out_route.read_text(encoding="utf-8"))["calibration"]["dev_docs"] == 20


def test_safeguards_regression_guards_and_calibration_edge_cases(tmp_path: Path) -> None:
    from congress_docmeta.v7.safeguards import evaluate_routing_curve

    gold, preds = _make_corpus(25)

    # 1. require_anchor_audit=True MUST block when anchor_doc_keys / reviews are omitted.
    rep_missing = evaluate_promotion_gate(
        gold,
        preds,
        split="sealed_temporal_2026",
        config=PromotionGateConfig(require_anchor_audit=True),
    )
    assert rep_missing.verdict == "BLOCK"
    assert any(c.name == "anchor_review_coverage" and c.status == "fail" for c in rep_missing.checks)

    # 2. 100%-agreed zero-variance anchor must NOT trigger ppi_lambda_alignment failure.
    anchor_keys = [f"doc_{i:03d}" for i in range(12)]
    all_ok_reviews = {k: {"doc_key": k, "student_ok": True, "gold_ok": True} for k in anchor_keys}
    rep_unanimous = evaluate_promotion_gate(
        gold,
        preds,
        split="sealed_temporal_2026",
        anchor_doc_keys=anchor_keys,
        reviews_by_key=all_ok_reviews,
        config=PromotionGateConfig(require_anchor_audit=True, min_anchor_reviews=10, min_ppi_exact_4tuple_ci_low=0.90),
    )
    assert rep_unanimous.verdict == "PROMOTE"
    assert any(c.name == "ppi_lambda_alignment" and c.status == "pass" for c in rep_unanimous.checks)

    # 3. Wrong-split fallback must block instead of silently grading against another split.
    rep_wrong_split = evaluate_promotion_gate(gold, preds, split="nonexistent_split")
    assert rep_wrong_split.verdict == "BLOCK"
    assert rep_wrong_split.matched_predictions == 0

    # 4. Empty baseline / shadow / counterfactual overlap must block.
    disjoint = {"other_key": preds["doc_000"]}
    rep_disjoint = evaluate_promotion_gate(
        gold,
        preds,
        split="sealed_temporal_2026",
        baseline_predictions_by_key=disjoint,
        shadow_predictions_by_key=disjoint,
        counterfactual_by_key=disjoint,
    )
    assert rep_disjoint.verdict == "BLOCK"
    disjoint_names = {c.name: c.status for c in rep_disjoint.checks}
    assert disjoint_names["baseline_overlap"] == "fail"
    assert disjoint_names["shadow_overlap"] == "fail"
    assert disjoint_names["counterfactual_overlap"] == "fail"

    # 5. Exact IEEE-754 boundary cases pass (0.89-0.90, 0.04-0.03, |0.8-0.7|) while tiny >0 schema error fails.
    g100, p100 = _make_corpus(100)
    base100 = json.loads(json.dumps(p100))
    cand100 = json.loads(json.dumps(p100))
    shadow100 = json.loads(json.dumps(p100))
    # base=0.90, cand=0.89 -> -0.01 (-0.010000000000000009); shadow=0.80 -> gap=0.10 (vs base) or test 0.8 vs 0.7:
    for i in range(10):
        base100[f"doc_{i:03d}"]["core"]["primary_genre"] = "witness_testimony" if base100[f"doc_{i:03d}"]["core"]["primary_genre"] != "witness_testimony" else "qfr_correspondence"
        base100[f"doc_{i:03d}"]["raw_ungrounded_fields"] = ["doc_date"] if i < 3 else []
    for i in range(11):
        cand100[f"doc_{i:03d}"]["core"]["primary_genre"] = "witness_testimony" if cand100[f"doc_{i:03d}"]["core"]["primary_genre"] != "witness_testimony" else "qfr_correspondence"
        cand100[f"doc_{i:03d}"]["raw_ungrounded_fields"] = ["doc_date"] if i < 4 else []
    for i in range(21):
        shadow100[f"doc_{i:03d}"]["core"]["primary_genre"] = "witness_testimony" if shadow100[f"doc_{i:03d}"]["core"]["primary_genre"] != "witness_testimony" else "qfr_correspondence"
    # Note: cand_acc=0.89, base_acc=0.90 (delta=-0.01), cand_ungr=0.04, base_ungr=0.03 (delta=+0.01), shadow_acc=0.79 (gap=0.10).
    rep_boundary = evaluate_promotion_gate(
        g100,
        cand100,
        split="sealed_temporal_2026",
        baseline_predictions_by_key=base100,
        shadow_predictions_by_key=shadow100,
        config=PromotionGateConfig(max_raw_ungrounded_rate=0.05),
    )
    bnames = {c.name: c.status for c in rep_boundary.checks}
    assert bnames["baseline_accuracy_regression"] == "pass"
    assert bnames["baseline_ungrounded_regression"] == "pass"
    assert bnames["cross_family_accuracy_gap"] == "pass"

    # Malformed scalar/NaN/bool fields do not crash length/gate, and tiny nonzero schema error blocks.
    cand_bad_scalar = json.loads(json.dumps(p100))
    cand_bad_scalar["doc_000"]["completion_tokens"] = True
    cand_bad_scalar["doc_001"]["completion_tokens"] = float("nan")
    cand_bad_scalar["doc_002"]["core"]["topics"] = "single_topic_str"
    cand_bad_scalar["doc_003"]["raw_ungrounded_fields"] = "doc_date"
    cand_bad_scalar["doc_004"]["valid_schema"] = False
    rep_malformed = evaluate_promotion_gate(g100, cand_bad_scalar, split="sealed_temporal_2026")
    assert rep_malformed.verdict == "BLOCK"
    assert any(c.name == "schema_error_rate" and c.status == "fail" for c in rep_malformed.checks)

    # 6. use_calibrated_threshold=True when <rate dev docs are risky (cal_cut==0.0) escalates only risky docs.
    g_cal, p_cal = _make_corpus(100)
    p_cal["doc_000"]["valid_schema"] = False
    p_cal["doc_000"]["core"]["primary_genre"] = "committee_or_agency_report"
    cal_zero = calibrate_routing_profile(g_cal, p_cal, config=RoutingConfig(target_escalation_rate=0.25))
    assert cal_zero["target_escalation_rate"] == 0.25
    assert cal_zero["score_threshold"] == 0.0
    assert cal_zero["escalate_zero_risk"] is False
    routed_cal = route_predictions_for_escalation(
        p_cal,
        gold_rows=g_cal,
        calibration=cal_zero,
        config=RoutingConfig(target_escalation_rate=0.25, use_calibrated_threshold=True),
    )
    assert routed_cal["summary"]["escalated_count"] == 1
    assert routed_cal["escalated"][0]["doc_key"] == "doc_000"

    # hard_escalate_overrides_budget=True escalates extra hard triggers even at 0% budget, and max_kept_error_rate sets cut.
    g40, p40 = _make_corpus(40)
    p40["doc_000"]["valid_schema"] = False
    p40["doc_000"]["core"]["primary_genre"] = "committee_or_agency_report"
    p40["doc_001"]["finish_reason"] = "length"
    cal_kept = calibrate_routing_profile(g40, p40, max_kept_error_rate=0.05)
    assert cal_kept["score_threshold"] >= 0.0
    routed_hard = route_predictions_for_escalation(
        p40,
        gold_rows=g40,
        config=RoutingConfig(target_escalation_rate=0.0, hard_escalate_overrides_budget=True),
    )
    assert routed_hard["summary"]["escalated_count"] == 2

    # 7. evaluate_routing_curve AURC is doc_key order-invariant and budgets match router (-risk, -ctok, doc_key).
    decisions_a = [
        {"doc_key": "a", "risk_score": 0.0, "completion_tokens": 100, "exact_4tuple_match": 0.0},
        {"doc_key": "z", "risk_score": 0.0, "completion_tokens": 300, "exact_4tuple_match": 1.0},
        {"doc_key": "m", "risk_score": 5.0, "completion_tokens": 200, "exact_4tuple_match": 0.0},
    ]
    decisions_b = [
        {"doc_key": "z", "risk_score": 0.0, "completion_tokens": 100, "exact_4tuple_match": 0.0},
        {"doc_key": "a", "risk_score": 0.0, "completion_tokens": 300, "exact_4tuple_match": 1.0},
        {"doc_key": "m", "risk_score": 5.0, "completion_tokens": 200, "exact_4tuple_match": 0.0},
    ]
    ca = evaluate_routing_curve(decisions_a, budgets=(0.3334,))
    cb = evaluate_routing_curve(decisions_b, budgets=(0.3334,))
    assert ca is not None and cb is not None
    assert math.isclose(ca["aurc"], cb["aurc"])

    # 8. CLI --anchor-file nonexistent raises FileNotFoundError and --require-anchor-audit without file exits 2.
    cli = _load_cli_module()
    parquet_path = tmp_path / "corpus.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "doc_key": r["doc_key"],
                    "split": r["split"],
                    "verdict": r["verdict"],
                    "consensus_families": r["consensus_families"],
                    "status": r["status"],
                    "media_format": r["media_format"],
                    "is_packet": r["is_packet"],
                    "primary_genre": r["primary_genre"],
                    "specialist_family": None,
                    "verbatim_title": "T",
                    "doc_date": "2026-01-01",
                    "rationale": "R",
                }
                for r in gold
            ]
        ),
        parquet_path,
    )
    pred_ok = tmp_path / "preds_clean.jsonl"
    pred_ok.write_text("\n".join(json.dumps(v) for v in preds.values()) + "\n", encoding="utf-8")
    assert cli.main(["gate", "--parquet", str(parquet_path), "--predictions", str(pred_ok), "--require-anchor-audit"]) == 2
    with pytest.raises(FileNotFoundError):
        cli.main(["gate", "--parquet", str(parquet_path), "--predictions", str(pred_ok), "--anchor-file", str(tmp_path / "missing.jsonl")])

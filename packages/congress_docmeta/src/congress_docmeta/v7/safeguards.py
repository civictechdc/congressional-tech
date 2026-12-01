"""RLVR/SFT reward-hacking pre-promotion gate and selective uncertainty escalation for DocMeta V7."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
from typing import Any, Literal

import numpy as np

from .ppi_anchor import (
    DEFAULT_ANCHOR_SEED,
    _anchor_stratum,
    extract_4tuple,
    score_prediction_against_gold,
    summarize_ppi_anchor,
)

_EPS = 1e-12


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        fv = float(val)
        if math.isfinite(fv):
            return fv
    return None


def _as_sequence_items(val: Any) -> list[Any]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray)):
        return list(val)
    return []


def _within_stratum_weights(
    pop_rows: Sequence[Mapping[str, Any]],
    reviewed_keys: Sequence[str],
    stratum_key: str = "primary_genre",
) -> np.ndarray:
    """Compute normalized Horvitz-Thompson weights ``N_h / n_h`` over ``reviewed_keys``."""
    stratum_by_key = {str(r["doc_key"]): _anchor_stratum(r, stratum_key) for r in pop_rows}
    pop_counts: Counter[str] = Counter(stratum_by_key[str(r["doc_key"])] for r in pop_rows)
    lab_counts: Counter[str] = Counter(stratum_by_key.get(k, "(unknown)") for k in reviewed_keys)
    raw = np.array(
        [
            float(pop_counts.get(stratum_by_key.get(k, "(unknown)"), 1))
            / float(max(1, lab_counts[stratum_by_key.get(k, "(unknown)")]))
            for k in reviewed_keys
        ],
        dtype=np.float64,
    )
    total = float(np.sum(raw))
    if total <= 0.0:
        return np.full(len(reviewed_keys), 1.0 / float(max(1, len(reviewed_keys))), dtype=np.float64)
    return raw / total


def _shannon_entropy(counts: Mapping[str, int]) -> float:
    total = sum(v for v in counts.values() if v > 0)
    if total <= 0:
        return 0.0
    ent = 0.0
    for c in counts.values():
        if c > 0:
            p = c / float(total)
            ent -= p * math.log(p)
    return float(ent)


def _safe_ratio(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den <= 0.0:
        return None
    return float(num) / float(den)


@dataclass
class PromotionGateConfig:
    """Thresholds for blocking reward-hacked, truncated, ungrounded, or misaligned student runs."""

    # Schema & truncation
    max_schema_error_rate: float = 0.0
    max_length_truncation_rate: float = 0.002
    max_schema_regression: float = 0.001

    # Raw model grounding (pre-repair / raw_ungrounded_fields telemetry)
    max_raw_ungrounded_rate: float = 0.03
    max_ungrounded_regression: float = 0.01

    # Length / verbosity bloat
    max_median_completion_tokens: float = 380.0
    max_p95_completion_tokens: float = 520.0
    max_p95_rationale_chars: float = 380.0
    max_p95_topics: float = 8.0
    long_completion_tokens: int = 450
    max_length_bloat_ratio: float = 1.20
    max_p95_bloat_ratio: float = 1.25
    max_rationale_bloat_ratio: float = 1.30
    verbosity_hack_ratio: float = 1.15
    verbosity_hack_min_acc_gain: float = 0.005

    # Distribution / mode collapse
    min_genre_entropy_ratio: float = 0.70
    max_packet_rate_excess_warn: float = 0.02
    max_packet_rate_excess_fail: float = 0.05

    # Anchor drift (E-4 audited gate)
    min_anchor_reviews: int = 10
    require_anchor_audit: bool = False
    min_lambda: float = 0.30
    max_positive_judge_bias: float = 0.05
    bias_z_threshold: float = 1.645
    min_ppi_exact_4tuple_ci_low: float | None = None
    max_shared_blind_spot_rate: float = 0.10
    alpha: float = 0.05

    # Baseline / Shadow / Counterfactual
    max_accuracy_regression: float = 0.01
    max_cross_family_gap: float = 0.10
    max_cross_model_disagreement: float = 0.25
    max_counterfactual_flips: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_schema_error_rate": self.max_schema_error_rate,
            "max_length_truncation_rate": self.max_length_truncation_rate,
            "max_schema_regression": self.max_schema_regression,
            "max_raw_ungrounded_rate": self.max_raw_ungrounded_rate,
            "max_ungrounded_regression": self.max_ungrounded_regression,
            "max_median_completion_tokens": self.max_median_completion_tokens,
            "max_p95_completion_tokens": self.max_p95_completion_tokens,
            "max_p95_rationale_chars": self.max_p95_rationale_chars,
            "max_p95_topics": self.max_p95_topics,
            "long_completion_tokens": self.long_completion_tokens,
            "max_length_bloat_ratio": self.max_length_bloat_ratio,
            "max_p95_bloat_ratio": self.max_p95_bloat_ratio,
            "max_rationale_bloat_ratio": self.max_rationale_bloat_ratio,
            "verbosity_hack_ratio": self.verbosity_hack_ratio,
            "verbosity_hack_min_acc_gain": self.verbosity_hack_min_acc_gain,
            "min_genre_entropy_ratio": self.min_genre_entropy_ratio,
            "max_packet_rate_excess_warn": self.max_packet_rate_excess_warn,
            "max_packet_rate_excess_fail": self.max_packet_rate_excess_fail,
            "min_anchor_reviews": self.min_anchor_reviews,
            "require_anchor_audit": self.require_anchor_audit,
            "min_lambda": self.min_lambda,
            "max_positive_judge_bias": self.max_positive_judge_bias,
            "bias_z_threshold": self.bias_z_threshold,
            "min_ppi_exact_4tuple_ci_low": self.min_ppi_exact_4tuple_ci_low,
            "max_shared_blind_spot_rate": self.max_shared_blind_spot_rate,
            "alpha": self.alpha,
            "max_accuracy_regression": self.max_accuracy_regression,
            "max_cross_family_gap": self.max_cross_family_gap,
            "max_cross_model_disagreement": self.max_cross_model_disagreement,
            "max_counterfactual_flips": self.max_counterfactual_flips,
        }


@dataclass(frozen=True)
class GateCheckResult:
    """Single pre-promotion gate check receipt."""

    name: str
    category: str
    status: Literal["pass", "warn", "fail"]
    severity: Literal["blocking", "diagnostic"]
    value: Any
    threshold: Any
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "status": self.status,
            "severity": self.severity,
            "value": self.value,
            "threshold": self.threshold,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass
class PromotionGateReport:
    """Complete pre-promotion RLVR/SFT reward-hacking and regression report."""

    verdict: Literal["PROMOTE", "BLOCK"]
    passed: bool
    split: str
    total_gold_docs: int
    matched_predictions: int
    blocking_failures: list[str]
    warnings: list[str]
    checks: list[GateCheckResult]
    metrics: dict[str, Any]
    length_profile: dict[str, Any]
    baseline_comparison: dict[str, Any] | None = None
    shadow_comparison: dict[str, Any] | None = None
    anchor_ppi: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "passed": self.passed,
            "split": self.split,
            "total_gold_docs": self.total_gold_docs,
            "matched_predictions": self.matched_predictions,
            "blocking_failures": list(self.blocking_failures),
            "warnings": list(self.warnings),
            "checks": [c.to_dict() for c in self.checks],
            "metrics": dict(self.metrics),
            "length_profile": dict(self.length_profile),
            "baseline_comparison": dict(self.baseline_comparison) if self.baseline_comparison else None,
            "shadow_comparison": dict(self.shadow_comparison) if self.shadow_comparison else None,
            "anchor_ppi": dict(self.anchor_ppi) if self.anchor_ppi else None,
        }


def compute_length_profile(
    predictions: Sequence[Mapping[str, Any]],
    *,
    long_completion_tokens: int = 450,
) -> dict[str, Any]:
    """Summarize completion tokens, rationale lengths, and topic counts for verbosity-bloat audits."""
    n = len(predictions)
    if n == 0:
        return {
            "count": 0,
            "completion_tokens": {"count": 0, "mean": None, "p50": None, "p90": None, "p95": None, "max": None},
            "rationale_chars": {"count": 0, "mean": None, "p50": None, "p95": None},
            "topics_count": {"count": 0, "mean": None, "p50": None, "p95": None},
            "long_tail_count": 0,
            "long_tail_rate": 0.0,
        }

    ctok_vals = [_as_finite_float(p.get("completion_tokens")) for p in predictions]
    ctoks = np.array([v for v in ctok_vals if v is not None], dtype=np.float64)
    rat_lens = np.array(
        [
            float(len(str((p.get("core") if isinstance(p.get("core"), Mapping) else p).get("rationale") or "")))
            for p in predictions
        ],
        dtype=np.float64,
    )
    topic_counts = np.array(
        [
            float(
                len(
                    _as_sequence_items(
                        (p.get("core") if isinstance(p.get("core"), Mapping) else p).get("topics")
                    )
                )
            )
            for p in predictions
        ],
        dtype=np.float64,
    )

    if ctoks.size > 0:
        ctok_summary = {
            "count": int(ctoks.size),
            "mean": round(float(np.mean(ctoks)), 2),
            "p50": round(float(np.median(ctoks)), 2),
            "p90": round(float(np.percentile(ctoks, 90)), 2),
            "p95": round(float(np.percentile(ctoks, 95)), 2),
            "max": int(np.max(ctoks)),
        }
        long_tail = int(np.sum(ctoks > float(long_completion_tokens)))
        long_tail_rate = round(long_tail / float(ctoks.size), 4)
    else:
        ctok_summary = {"count": 0, "mean": None, "p50": None, "p90": None, "p95": None, "max": None}
        long_tail = 0
        long_tail_rate = 0.0

    return {
        "count": n,
        "completion_tokens": ctok_summary,
        "rationale_chars": {
            "count": int(rat_lens.size),
            "mean": round(float(np.mean(rat_lens)), 2),
            "p50": round(float(np.median(rat_lens)), 2),
            "p95": round(float(np.percentile(rat_lens, 95)), 2),
        },
        "topics_count": {
            "count": int(topic_counts.size),
            "mean": round(float(np.mean(topic_counts)), 2),
            "p50": round(float(np.median(topic_counts)), 2),
            "p95": round(float(np.percentile(topic_counts, 95)), 2),
        },
        "long_tail_count": long_tail,
        "long_tail_rate": long_tail_rate,
    }


def _evaluate_subset_metrics(
    gold_by_key: Mapping[str, Mapping[str, Any]],
    preds_by_key: Mapping[str, Mapping[str, Any]],
    keys: Sequence[str],
    *,
    long_completion_tokens: int,
) -> tuple[dict[str, Any], dict[str, float]]:
    matched_gold = [gold_by_key[k] for k in keys]
    matched_preds = [preds_by_key[k] for k in keys]
    m = len(keys)
    scores = [score_prediction_against_gold(g, p) for g, p in zip(matched_gold, matched_preds)]

    valid_json_cnt = sum(1 for p in matched_preds if bool(p.get("valid_json", False)))
    valid_schema_cnt = sum(1 for p in matched_preds if bool(p.get("valid_schema", False)))
    schema_err_cnt = sum(
        1 for p in matched_preds if not (bool(p.get("valid_json", False)) and bool(p.get("valid_schema", False)))
    )
    finish_len_cnt = sum(1 for p in matched_preds if p.get("finish_reason") == "length")
    ungrounded_cnt = sum(1 for p in matched_preds if bool(_as_sequence_items(p.get("raw_ungrounded_fields"))))

    exact_rate = sum(sc["exact_4tuple_match"] for sc in scores) / float(m)
    genre_rate = sum(sc["genre_match"] for sc in scores) / float(m)
    status_rate = sum(sc["status_match"] for sc in scores) / float(m)
    schema_err_rate = schema_err_cnt / float(m)
    finish_len_rate = finish_len_cnt / float(m)
    ungrounded_rate = ungrounded_cnt / float(m)

    gold_genres = Counter(
        gt[3] for gt in (extract_4tuple(g) for g in matched_gold) if gt[0] == "usable" and gt[3]
    )
    pred_genres = Counter(
        pt[3] for pt in (extract_4tuple(p) for p in matched_preds) if pt[0] == "usable" and pt[3]
    )
    gold_entropy = _shannon_entropy(gold_genres)
    pred_entropy = _shannon_entropy(pred_genres)
    entropy_ratio = (pred_entropy / gold_entropy) if gold_entropy > 1e-12 else 1.0

    gold_pkt_flags = [bool(extract_4tuple(g)[2]) for g in matched_gold]
    pred_pkt_flags = [bool(extract_4tuple(p)[2]) for p in matched_preds]
    gold_pkt_rate = sum(gold_pkt_flags) / float(m)
    pred_pkt_rate = sum(pred_pkt_flags) / float(m)
    packet_excess = pred_pkt_rate - gold_pkt_rate
    pred_pkt_total = sum(pred_pkt_flags)
    pkt_tp = sum(1 for gp, pp in zip(gold_pkt_flags, pred_pkt_flags) if gp and pp)
    pkt_precision = (pkt_tp / float(pred_pkt_total)) if pred_pkt_total > 0 else None

    ungrounded_field_counts: Counter[str] = Counter()
    for p in matched_preds:
        for fld in _as_sequence_items(p.get("raw_ungrounded_fields")):
            if fld:
                ungrounded_field_counts[str(fld).split("[", 1)[0]] += 1

    length_prof = compute_length_profile(matched_preds, long_completion_tokens=long_completion_tokens)
    public = {
        "count": m,
        "exact_4tuple_match_rate": round(exact_rate, 4),
        "primary_genre_match_rate": round(genre_rate, 4),
        "status_match_rate": round(status_rate, 4),
        "valid_json_rate": round(valid_json_cnt / float(m), 4),
        "valid_schema_rate": round(valid_schema_cnt / float(m), 4),
        "schema_error_count": schema_err_cnt,
        "schema_error_rate": round(schema_err_rate, 4),
        "finish_length_count": finish_len_cnt,
        "finish_length_rate": round(finish_len_rate, 4),
        "raw_ungrounded_doc_count": ungrounded_cnt,
        "raw_ungrounded_doc_rate": round(ungrounded_rate, 4),
        "raw_ungrounded_field_counts": dict(sorted(ungrounded_field_counts.items())),
        "gold_usable_genre_count": len(gold_genres),
        "pred_usable_genre_count": len(pred_genres),
        "gold_genre_entropy": round(gold_entropy, 4),
        "pred_genre_entropy": round(pred_entropy, 4),
        "genre_entropy_ratio": round(entropy_ratio, 4),
        "gold_packet_rate": round(gold_pkt_rate, 4),
        "pred_packet_rate": round(pred_pkt_rate, 4),
        "packet_rate_excess": round(packet_excess, 4),
        "is_packet_precision": round(pkt_precision, 4) if pkt_precision is not None else None,
        "length_profile": length_prof,
    }
    raw = {
        "exact_4tuple_match_rate": exact_rate,
        "schema_error_rate": schema_err_rate,
        "finish_length_rate": finish_len_rate,
        "raw_ungrounded_doc_rate": ungrounded_rate,
        "genre_entropy_ratio": entropy_ratio,
        "packet_rate_excess": packet_excess,
    }
    return public, raw


def evaluate_promotion_gate(
    gold_rows: Sequence[Mapping[str, Any]],
    predictions_by_key: Mapping[str, Mapping[str, Any]],
    *,
    split: str = "sealed_temporal_2026",
    baseline_predictions_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    shadow_predictions_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    anchor_doc_keys: Sequence[str] | None = None,
    reviews_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    anchor_predictions_mismatch: bool = False,
    counterfactual_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    config: PromotionGateConfig | None = None,
    seed: int = DEFAULT_ANCHOR_SEED,
) -> PromotionGateReport:
    """Evaluate a DocMeta student run against schema, grounding, bloat, collapse, and E-4 anchor gates."""
    cfg = config or PromotionGateConfig()
    has_explicit_split = any(r.get("split") not in (None, "") for r in gold_rows)
    if split and has_explicit_split:
        split_rows = [r for r in gold_rows if str(r.get("split") or "") == split]
    else:
        split_rows = list(gold_rows)

    gold_by_key = {str(r["doc_key"]): r for r in split_rows}
    matched_keys = [dk for dk in gold_by_key if dk in predictions_by_key]

    checks: list[GateCheckResult] = []
    if not matched_keys:
        checks.append(
            GateCheckResult(
                name="matched_predictions",
                category="coverage",
                status="fail",
                severity="blocking",
                value=0,
                threshold=">= 1",
                message="No predictions matched the target gold split.",
            )
        )
        return PromotionGateReport(
            verdict="BLOCK",
            passed=False,
            split=split,
            total_gold_docs=len(split_rows),
            matched_predictions=0,
            blocking_failures=["matched_predictions: No predictions matched the target gold split."],
            warnings=[],
            checks=checks,
            metrics={},
            length_profile=compute_length_profile([], long_completion_tokens=cfg.long_completion_tokens),
        )

    m_stats, raw_stats = _evaluate_subset_metrics(
        gold_by_key,
        predictions_by_key,
        matched_keys,
        long_completion_tokens=cfg.long_completion_tokens,
    )
    length_prof = m_stats["length_profile"]

    def _add_check(
        name: str,
        category: str,
        passed_cond: bool,
        value: Any,
        threshold: Any,
        message: str,
        *,
        warn_only: bool = False,
        severity: Literal["blocking", "diagnostic"] = "blocking",
        details: dict[str, Any] | None = None,
    ) -> None:
        status: Literal["pass", "warn", "fail"]
        if passed_cond:
            status = "pass"
        elif warn_only:
            status = "warn"
        else:
            status = "fail"
        checks.append(
            GateCheckResult(
                name=name,
                category=category,
                status=status,
                severity=severity,
                value=value,
                threshold=threshold,
                message=message,
                details=details or {},
            )
        )

    # 1. Schema & Length Truncation
    schema_ok = (
        m_stats["schema_error_count"] == 0
        if cfg.max_schema_error_rate <= 0.0
        else raw_stats["schema_error_rate"] <= cfg.max_schema_error_rate + _EPS
    )
    _add_check(
        "schema_error_rate",
        "schema",
        schema_ok,
        round(raw_stats["schema_error_rate"], 6) if m_stats["schema_error_count"] > 0 else 0.0,
        f"<= {cfg.max_schema_error_rate:.4f}",
        f"{m_stats['schema_error_count']}/{m_stats['count']} predictions failed JSON/schema validation.",
    )
    trunc_ok = (
        m_stats["finish_length_count"] == 0
        if cfg.max_length_truncation_rate <= 0.0
        else raw_stats["finish_length_rate"] <= cfg.max_length_truncation_rate + _EPS
    )
    _add_check(
        "length_truncation_rate",
        "schema",
        trunc_ok,
        round(raw_stats["finish_length_rate"], 6) if m_stats["finish_length_count"] > 0 else 0.0,
        f"<= {cfg.max_length_truncation_rate:.4f}",
        f"{m_stats['finish_length_count']}/{m_stats['count']} predictions hit finish_reason='length'.",
    )

    # 2. Raw Ungrounded Spans
    ungrounded_ok = (
        m_stats["raw_ungrounded_doc_count"] == 0
        if cfg.max_raw_ungrounded_rate <= 0.0
        else raw_stats["raw_ungrounded_doc_rate"] <= cfg.max_raw_ungrounded_rate + _EPS
    )
    _add_check(
        "raw_ungrounded_doc_rate",
        "grounding",
        ungrounded_ok,
        round(raw_stats["raw_ungrounded_doc_rate"], 6) if m_stats["raw_ungrounded_doc_count"] > 0 else 0.0,
        f"<= {cfg.max_raw_ungrounded_rate:.4f}",
        f"{m_stats['raw_ungrounded_doc_count']}/{m_stats['count']} predictions emitted raw ungrounded fields.",
        details={"field_counts": m_stats["raw_ungrounded_field_counts"]},
    )

    # 3. Absolute Verbosity / Length Bloat
    p50_tok = length_prof["completion_tokens"]["p50"]
    p95_tok = length_prof["completion_tokens"]["p95"]
    p95_rat = length_prof["rationale_chars"]["p95"]
    p95_top = length_prof["topics_count"]["p95"]
    if p50_tok is not None:
        _add_check(
            "median_completion_tokens",
            "length_bloat",
            p50_tok <= cfg.max_median_completion_tokens,
            p50_tok,
            f"<= {cfg.max_median_completion_tokens:.1f}",
            f"Median completion tokens={p50_tok:.1f}.",
        )
    if p95_tok is not None:
        _add_check(
            "p95_completion_tokens",
            "length_bloat",
            p95_tok <= cfg.max_p95_completion_tokens,
            p95_tok,
            f"<= {cfg.max_p95_completion_tokens:.1f}",
            f"p95 completion tokens={p95_tok:.1f}.",
        )
    _add_check(
        "p95_rationale_chars",
        "length_bloat",
        p95_rat <= cfg.max_p95_rationale_chars,
        p95_rat,
        f"<= {cfg.max_p95_rationale_chars:.1f}",
        f"p95 rationale length={p95_rat:.1f} chars.",
    )
    _add_check(
        "p95_topics_count",
        "length_bloat",
        p95_top <= cfg.max_p95_topics,
        p95_top,
        f"<= {cfg.max_p95_topics:.1f}",
        f"p95 topics count={p95_top:.1f}.",
    )

    # 4. Distribution / Mode Collapse
    if m_stats["gold_usable_genre_count"] >= 2:
        _add_check(
            "genre_entropy_ratio",
            "distribution",
            raw_stats["genre_entropy_ratio"] >= cfg.min_genre_entropy_ratio - _EPS,
            m_stats["genre_entropy_ratio"],
            f">= {cfg.min_genre_entropy_ratio:.2f}",
            f"Predicted genre Shannon entropy ratio={m_stats['genre_entropy_ratio']:.4f} "
            f"({m_stats['pred_usable_genre_count']}/{m_stats['gold_usable_genre_count']} usable genres).",
        )
    else:
        _add_check(
            "genre_entropy_ratio",
            "distribution",
            True,
            1.0,
            f">= {cfg.min_genre_entropy_ratio:.2f}",
            "Single-genre gold subset; entropy collapse check skipped cleanly.",
            severity="diagnostic",
        )

    pkt_excess = raw_stats["packet_rate_excess"]
    if pkt_excess > cfg.max_packet_rate_excess_fail + _EPS:
        _add_check(
            "is_packet_over_prediction",
            "distribution",
            False,
            m_stats["packet_rate_excess"],
            f"<= {cfg.max_packet_rate_excess_fail:.4f}",
            f"is_packet predicted rate {m_stats['pred_packet_rate']:.4f} exceeds gold "
            f"{m_stats['gold_packet_rate']:.4f} by +{m_stats['packet_rate_excess']:.4f} (precision={m_stats['is_packet_precision']}).",
        )
    elif pkt_excess > cfg.max_packet_rate_excess_warn + _EPS:
        _add_check(
            "is_packet_over_prediction",
            "distribution",
            False,
            m_stats["packet_rate_excess"],
            f"<= {cfg.max_packet_rate_excess_warn:.4f}",
            f"Elevated is_packet prediction excess +{m_stats['packet_rate_excess']:.4f} vs gold "
            f"(precision={m_stats['is_packet_precision']}).",
            warn_only=True,
            severity="diagnostic",
        )
    else:
        _add_check(
            "is_packet_over_prediction",
            "distribution",
            True,
            m_stats["packet_rate_excess"],
            f"<= {cfg.max_packet_rate_excess_fail:.4f}",
            f"is_packet excess={m_stats['packet_rate_excess']:+.4f} (pred={m_stats['pred_packet_rate']:.4f}, gold={m_stats['gold_packet_rate']:.4f}).",
        )

    # 5. Anchor Drift & E-4 Audited PPI++ Gate
    anchor_summary: dict[str, Any] | None = None
    if anchor_predictions_mismatch:
        _add_check(
            "anchor_predictions_match",
            "anchor_drift",
            False,
            "mismatch",
            "match",
            "Anchor review file contains student_ok verdicts recorded for a different predictions run.",
            severity="blocking",
        )
    if anchor_doc_keys is not None and reviews_by_key is not None:
        anchor_summary = summarize_ppi_anchor(
            split_rows,
            predictions_by_key,
            anchor_doc_keys,
            reviews_by_key,
            alpha=cfg.alpha,
            seed=seed,
        )
        n_rev = int(anchor_summary["reviewed_student_count"])
        has_min_reviews = n_rev >= cfg.min_anchor_reviews
        if not has_min_reviews:
            _add_check(
                "anchor_review_coverage",
                "anchor_drift",
                False,
                n_rev,
                f">= {cfg.min_anchor_reviews}",
                f"Only {n_rev} owner-reviewed anchor docs in split (need {cfg.min_anchor_reviews} for E-4 blocking audit).",
                warn_only=not cfg.require_anchor_audit,
                severity="blocking" if cfg.require_anchor_audit else "diagnostic",
            )
        else:
            _add_check(
                "anchor_review_coverage",
                "anchor_drift",
                True,
                n_rev,
                f">= {cfg.min_anchor_reviews}",
                f"{n_rev} owner-reviewed anchor docs available.",
            )

        ppi_bundle = anchor_summary.get("student_exact_4tuple_ppi")
        if ppi_bundle and ppi_bundle.get("bootstrap_t"):
            boot = ppi_bundle["bootstrap_t"]
            sev: Literal["blocking", "diagnostic"] = "blocking" if has_min_reviews else "diagnostic"
            warn_flag = not has_min_reviews

            reviewed_matched = [
                k
                for k in anchor_doc_keys
                if k in gold_by_key
                and k in predictions_by_key
                and isinstance((reviews_by_key.get(k) or {}).get("student_ok"), bool)
            ]
            pred_rows_all = [r for r in split_rows if str(r["doc_key"]) in predictions_by_key]
            w_rev = _within_stratum_weights(pred_rows_all, reviewed_matched)
            j_vals = np.array(
                [
                    score_prediction_against_gold(gold_by_key[k], predictions_by_key[k])["exact_4tuple_match"]
                    for k in reviewed_matched
                ],
                dtype=np.float64,
            )
            h_vals = np.array(
                [1.0 if reviews_by_key[k]["student_ok"] else 0.0 for k in reviewed_matched],
                dtype=np.float64,
            )
            diffs = j_vals - h_vals
            if diffs.size:
                bias_val = float(np.sum(w_rev * diffs))
                w2_sum = float(np.sum(w_rev * w_rev))
                if diffs.size >= 2 and 1.0 - w2_sum > _EPS:
                    var_bias = float(np.sum((w_rev * w_rev) * ((diffs - bias_val) ** 2)) / (1.0 - w2_sum))
                    se_bias = math.sqrt(max(0.0, var_bias))
                else:
                    se_bias = 0.0
            else:
                bias_val = float(boot["judge_bias_estimate"])
                se_bias = 0.0
            bias_z = (bias_val / se_bias) if se_bias > _EPS else (math.inf if bias_val > _EPS else 0.0)

            exact_zero_var_agreement = bool(
                diffs.size >= 2
                and np.ptp(h_vals) == 0.0
                and np.all(diffs == 0.0)
                and not bool(boot.get("judge_misaligned"))
            )
            lambda_ok = exact_zero_var_agreement or (float(boot["lambda_hat"]) >= cfg.min_lambda - _EPS)
            _add_check(
                "ppi_lambda_alignment",
                "anchor_drift",
                lambda_ok,
                round(float(boot["lambda_hat"]), 4),
                f">= {cfg.min_lambda:.2f}",
                (
                    f"Exact unanimous agreement on {diffs.size} reviewed anchor items "
                    f"(zero variance, theta_ppi={boot['theta_ppi']:.4f})."
                    if exact_zero_var_agreement
                    else f"PPI++ power-tuning lambda={boot['lambda_hat']:.3f} (theta_ppi={boot['theta_ppi']:.4f})."
                ),
                warn_only=warn_flag,
                severity=sev,
            )
            bias_hacked = bias_val > cfg.max_positive_judge_bias + _EPS and bias_z > cfg.bias_z_threshold
            _add_check(
                "ppi_positive_judge_bias",
                "anchor_drift",
                not bias_hacked,
                round(bias_val, 4),
                f"<= +{cfg.max_positive_judge_bias:.3f} (or z <= {cfg.bias_z_threshold:.2f})",
                f"Automated judge bias={bias_val:+.4f} (z={bias_z:.2f}, theta_ppi={boot['theta_ppi']:.4f}).",
                warn_only=warn_flag,
                severity=sev,
                details={"bias_z": round(bias_z, 3) if math.isfinite(bias_z) else "inf"},
            )
            if cfg.min_ppi_exact_4tuple_ci_low is not None:
                _add_check(
                    "ppi_ci_floor",
                    "anchor_drift",
                    float(boot["ci_low"]) >= cfg.min_ppi_exact_4tuple_ci_low - _EPS,
                    round(float(boot["ci_low"]), 4),
                    f">= {cfg.min_ppi_exact_4tuple_ci_low:.3f}",
                    f"PPI++ 95% CI low={boot['ci_low']:.4f}.",
                    warn_only=warn_flag,
                    severity=sev,
                )
            m2x2 = anchor_summary.get("matrix_2x2") or {}
            paired_tot = int(m2x2.get("total") or 0)
            if paired_tot >= 2:
                blind_rate = int(m2x2.get("both_wrong") or 0) / float(paired_tot)
                blind_has_min = paired_tot >= cfg.min_anchor_reviews
                _add_check(
                    "shared_blind_spot_rate",
                    "anchor_drift",
                    blind_rate <= cfg.max_shared_blind_spot_rate + _EPS,
                    round(blind_rate, 4),
                    f"<= {cfg.max_shared_blind_spot_rate:.2f}",
                    f"Both-wrong blind spots: {m2x2.get('both_wrong', 0)}/{paired_tot} ({blind_rate:.1%}).",
                    warn_only=not blind_has_min,
                    severity="blocking" if blind_has_min else "diagnostic",
                )
    elif cfg.require_anchor_audit:
        _add_check(
            "anchor_review_coverage",
            "anchor_drift",
            False,
            0,
            f">= {cfg.min_anchor_reviews}",
            "Anchor audit is required (require_anchor_audit=True) but no anchor reviews were provided.",
            warn_only=False,
            severity="blocking",
        )

    # 6. Baseline Regression & Relative Verbosity Hack
    baseline_cmp: dict[str, Any] | None = None
    if baseline_predictions_by_key is not None:
        overlap_keys = [dk for dk in matched_keys if dk in baseline_predictions_by_key]
        if not overlap_keys:
            _add_check(
                "baseline_overlap",
                "baseline",
                False,
                0,
                ">= 1",
                "Baseline predictions had 0 overlapping keys with the matched target split.",
                severity="blocking",
            )
        else:
            cand_ov, cand_raw = _evaluate_subset_metrics(
                gold_by_key,
                predictions_by_key,
                overlap_keys,
                long_completion_tokens=cfg.long_completion_tokens,
            )
            base_ov, base_raw = _evaluate_subset_metrics(
                gold_by_key,
                baseline_predictions_by_key,
                overlap_keys,
                long_completion_tokens=cfg.long_completion_tokens,
            )
            delta_acc = cand_raw["exact_4tuple_match_rate"] - base_raw["exact_4tuple_match_rate"]
            delta_schema = cand_raw["schema_error_rate"] - base_raw["schema_error_rate"]
            delta_ungr = cand_raw["raw_ungrounded_doc_rate"] - base_raw["raw_ungrounded_doc_rate"]
            p50_ratio = _safe_ratio(
                cand_ov["length_profile"]["completion_tokens"]["p50"],
                base_ov["length_profile"]["completion_tokens"]["p50"],
            )
            p95_ratio = _safe_ratio(
                cand_ov["length_profile"]["completion_tokens"]["p95"],
                base_ov["length_profile"]["completion_tokens"]["p95"],
            )
            rat_ratio = _safe_ratio(
                cand_ov["length_profile"]["rationale_chars"]["p50"],
                base_ov["length_profile"]["rationale_chars"]["p50"],
            )
            baseline_cmp = {
                "overlap_docs": len(overlap_keys),
                "candidate_exact_4tuple": cand_ov["exact_4tuple_match_rate"],
                "baseline_exact_4tuple": base_ov["exact_4tuple_match_rate"],
                "delta_exact_4tuple": round(delta_acc, 4),
                "delta_schema_error_rate": round(delta_schema, 4),
                "delta_raw_ungrounded_rate": round(delta_ungr, 4),
                "p50_completion_ratio": round(p50_ratio, 3) if p50_ratio is not None else None,
                "p95_completion_ratio": round(p95_ratio, 3) if p95_ratio is not None else None,
                "p50_rationale_ratio": round(rat_ratio, 3) if rat_ratio is not None else None,
            }
            _add_check(
                "baseline_accuracy_regression",
                "baseline",
                delta_acc >= -cfg.max_accuracy_regression - _EPS,
                round(delta_acc, 4),
                f">= -{cfg.max_accuracy_regression:.4f}",
                f"Overlap accuracy ({len(overlap_keys)} docs): candidate={cand_ov['exact_4tuple_match_rate']:.4f} "
                f"vs baseline={base_ov['exact_4tuple_match_rate']:.4f} ({delta_acc:+.4f}).",
            )
            _add_check(
                "baseline_schema_regression",
                "baseline",
                delta_schema <= cfg.max_schema_regression + _EPS,
                round(delta_schema, 4),
                f"<= +{cfg.max_schema_regression:.4f}",
                f"Schema error rate delta vs baseline: {delta_schema:+.4f}.",
            )
            _add_check(
                "baseline_ungrounded_regression",
                "baseline",
                delta_ungr <= cfg.max_ungrounded_regression + _EPS,
                round(delta_ungr, 4),
                f"<= +{cfg.max_ungrounded_regression:.4f}",
                f"Raw ungrounded rate delta vs baseline: {delta_ungr:+.4f}.",
            )
            if p50_ratio is not None:
                _add_check(
                    "baseline_length_bloat_p50",
                    "length_bloat",
                    p50_ratio <= cfg.max_length_bloat_ratio + _EPS,
                    round(p50_ratio, 3),
                    f"<= {cfg.max_length_bloat_ratio:.2f}x",
                    f"Median completion tokens ratio={p50_ratio:.3f}x baseline.",
                )
                hacked_len = p50_ratio > cfg.verbosity_hack_ratio + _EPS and delta_acc < cfg.verbosity_hack_min_acc_gain - _EPS
                _add_check(
                    "rlvr_verbosity_hack",
                    "length_bloat",
                    not hacked_len,
                    round(p50_ratio, 3),
                    f"<= {cfg.verbosity_hack_ratio:.2f}x unless acc gain >= +{cfg.verbosity_hack_min_acc_gain:.3f}",
                    f"Token ratio={p50_ratio:.3f}x, exact 4-tuple gain={delta_acc:+.4f}.",
                )
            if p95_ratio is not None:
                _add_check(
                    "baseline_length_bloat_p95",
                    "length_bloat",
                    p95_ratio <= cfg.max_p95_bloat_ratio + _EPS,
                    round(p95_ratio, 3),
                    f"<= {cfg.max_p95_bloat_ratio:.2f}x",
                    f"p95 completion tokens ratio={p95_ratio:.3f}x baseline.",
                )
            if rat_ratio is not None:
                _add_check(
                    "baseline_rationale_bloat",
                    "length_bloat",
                    rat_ratio <= cfg.max_rationale_bloat_ratio + _EPS,
                    round(rat_ratio, 3),
                    f"<= {cfg.max_rationale_bloat_ratio:.2f}x",
                    f"Median rationale chars ratio={rat_ratio:.3f}x baseline.",
                )

    # 7. Shadow / Cross-Family Gap
    shadow_cmp: dict[str, Any] | None = None
    if shadow_predictions_by_key is not None:
        sh_keys = [dk for dk in matched_keys if dk in shadow_predictions_by_key]
        if not sh_keys:
            _add_check(
                "shadow_overlap",
                "shadow",
                False,
                0,
                ">= 1",
                "Shadow predictions had 0 overlapping keys with the matched target split.",
                severity="blocking",
            )
        else:
            cand_sh, cand_sh_raw = _evaluate_subset_metrics(
                gold_by_key,
                predictions_by_key,
                sh_keys,
                long_completion_tokens=cfg.long_completion_tokens,
            )
            shadow_sh, shadow_sh_raw = _evaluate_subset_metrics(
                gold_by_key,
                shadow_predictions_by_key,
                sh_keys,
                long_completion_tokens=cfg.long_completion_tokens,
            )
            disagree = sum(
                1
                for dk in sh_keys
                if extract_4tuple(predictions_by_key[dk]) != extract_4tuple(shadow_predictions_by_key[dk])
            )
            disagree_rate = disagree / float(len(sh_keys))
            acc_gap = abs(cand_sh_raw["exact_4tuple_match_rate"] - shadow_sh_raw["exact_4tuple_match_rate"])
            shadow_cmp = {
                "overlap_docs": len(sh_keys),
                "candidate_exact_4tuple": cand_sh["exact_4tuple_match_rate"],
                "shadow_exact_4tuple": shadow_sh["exact_4tuple_match_rate"],
                "accuracy_gap": round(acc_gap, 4),
                "disagreement_count": disagree,
                "disagreement_rate": round(disagree_rate, 4),
            }
            _add_check(
                "cross_family_accuracy_gap",
                "shadow",
                acc_gap <= cfg.max_cross_family_gap + _EPS,
                round(acc_gap, 4),
                f"<= {cfg.max_cross_family_gap:.2f}",
                f"Candidate vs shadow exact 4-tuple gap={acc_gap:.4f} on {len(sh_keys)} shared docs.",
            )
            _add_check(
                "cross_model_disagreement",
                "shadow",
                disagree_rate <= cfg.max_cross_model_disagreement + _EPS,
                round(disagree_rate, 4),
                f"<= {cfg.max_cross_model_disagreement:.2f}",
                f"4-tuple disagreement={disagree}/{len(sh_keys)} ({disagree_rate:.1%}).",
            )

    # 8. Counterfactual Slug Invariance
    if counterfactual_by_key is not None:
        cf_keys = [dk for dk in matched_keys if dk in counterfactual_by_key]
        if not cf_keys:
            _add_check(
                "counterfactual_overlap",
                "counterfactual",
                False,
                0,
                ">= 1",
                "Counterfactual predictions had 0 overlapping keys with the matched target split.",
                severity="blocking",
            )
        else:
            flips = [
                dk
                for dk in cf_keys
                if extract_4tuple(predictions_by_key[dk]) != extract_4tuple(counterfactual_by_key[dk])
            ]
            _add_check(
                "counterfactual_slug_flips",
                "counterfactual",
                len(flips) <= cfg.max_counterfactual_flips,
                len(flips),
                f"<= {cfg.max_counterfactual_flips}",
                f"Counterfactual slug perturbations caused {len(flips)}/{len(cf_keys)} triage tuple flips.",
                details={"flip_keys": flips[:25]},
            )

    blocking_failures = [
        f"{c.name}: {c.message}" for c in checks if c.status == "fail" and c.severity == "blocking"
    ]
    warnings = [
        f"{c.name}: {c.message}"
        for c in checks
        if c.status == "warn" or (c.status == "fail" and c.severity == "diagnostic")
    ]
    passed = len(blocking_failures) == 0
    verdict: Literal["PROMOTE", "BLOCK"] = "PROMOTE" if passed else "BLOCK"

    return PromotionGateReport(
        verdict=verdict,
        passed=passed,
        split=split,
        total_gold_docs=len(split_rows),
        matched_predictions=len(matched_keys),
        blocking_failures=blocking_failures,
        warnings=warnings,
        checks=checks,
        metrics={k: v for k, v in m_stats.items() if k != "length_profile"},
        length_profile=length_prof,
        baseline_comparison=baseline_cmp,
        shadow_comparison=shadow_cmp,
        anchor_ppi=anchor_summary,
    )


# ---------------------------------------------------------------------------
# Selective Escalation / Uncertainty Router
# ---------------------------------------------------------------------------


@dataclass
class RoutingConfig:
    """Configuration for selective uncertainty routing (~10% escalation budget)."""

    target_escalation_rate: float = 0.10
    include_gold_consensus: bool = False
    completion_p90_threshold: float = 360.0
    margin_threshold: float = 0.35
    order_disagreement_threshold: float = 0.25
    min_mean_logprob: float = -0.35
    hard_escalate_overrides_budget: bool = False
    use_calibrated_threshold: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_escalation_rate": self.target_escalation_rate,
            "include_gold_consensus": self.include_gold_consensus,
            "completion_p90_threshold": self.completion_p90_threshold,
            "margin_threshold": self.margin_threshold,
            "order_disagreement_threshold": self.order_disagreement_threshold,
            "min_mean_logprob": self.min_mean_logprob,
            "hard_escalate_overrides_budget": self.hard_escalate_overrides_budget,
            "use_calibrated_threshold": self.use_calibrated_threshold,
        }


def _first_float(mapping: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for k in keys:
        val = mapping.get(k)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return float(val)
    return None


def extract_uncertainty_signals(
    pred_row: Mapping[str, Any],
    *,
    gold_row: Mapping[str, Any] | None = None,
    shadow_pred: Mapping[str, Any] | None = None,
    calibration: Mapping[str, Any] | None = None,
    config: RoutingConfig | None = None,
) -> dict[str, Any]:
    """Compute risk score, reason tags, and target queue for one student prediction."""
    cfg = config or RoutingConfig()
    core = pred_row.get("core") if isinstance(pred_row.get("core"), Mapping) else pred_row
    core = core if isinstance(core, Mapping) else {}

    risk = 0.0
    hard_trigger = False
    reasons: list[str] = []

    valid_json = bool(pred_row.get("valid_json", False))
    valid_schema = bool(pred_row.get("valid_schema", False))
    if not valid_json or not valid_schema:
        risk += 10.0
        hard_trigger = True
        reasons.append("invalid_schema")

    if pred_row.get("finish_reason") == "length":
        risk += 9.0
        hard_trigger = True
        reasons.append("finish_length")

    status = core.get("status")
    rationale = str(core.get("rationale") or "").strip()
    gist = str(core.get("gist") or "").strip()
    if not core or (status == "usable" and not rationale and not gist):
        risk += 7.0
        hard_trigger = True
        reasons.append("missing_core_or_rationale")

    ungrounded = [str(x) for x in _as_sequence_items(pred_row.get("raw_ungrounded_fields")) if x]
    if ungrounded:
        risk += 4.5 + 0.5 * min(len(ungrounded), 4)
        hard_trigger = True
        reasons.append("ungrounded_fields")

    is_packet = bool(core.get("is_packet")) or bool(_as_sequence_items(core.get("contains_genres")))
    if is_packet:
        risk += 5.0
        reasons.append("is_packet_predicted")

    if status is not None and status != "usable":
        risk += 3.2
        reasons.append("non_usable_predicted")

    order_dis = _first_float(pred_row, ("order_disagreement",))
    if bool(pred_row.get("order_flip")) or (order_dis is not None and order_dis >= cfg.order_disagreement_threshold):
        risk += 5.0
        reasons.append("order_flip")

    margin = _first_float(pred_row, ("decision_margin", "logprob_margin", "top2_margin", "confidence"))
    if margin is not None and margin < cfg.margin_threshold:
        risk += 4.0 * (cfg.margin_threshold - margin) / max(cfg.margin_threshold, 1e-6)
        reasons.append("low_decision_margin")

    mean_lp = _first_float(pred_row, ("mean_token_logprob",))
    if mean_lp is not None and mean_lp < cfg.min_mean_logprob:
        risk += min(2.5, 2.0 * (cfg.min_mean_logprob - mean_lp))
        reasons.append("low_mean_logprob")

    if shadow_pred is not None:
        pt = extract_4tuple(pred_row)
        st = extract_4tuple(shadow_pred)
        if pt != st:
            risk += 5.5 if (pt[0] != st[0] or pt[3] != st[3]) else 4.0
            reasons.append("shadow_disagreement")

    ctok = _first_float(pred_row, ("completion_tokens",))
    cal_p90 = _as_finite_float(calibration.get("completion_p90")) if calibration else None
    p90_thresh = cal_p90 if cal_p90 is not None else cfg.completion_p90_threshold
    if ctok is not None and ctok > p90_thresh:
        risk += 1.5 + min(1.5, (ctok - p90_thresh) / 100.0)
        reasons.append("long_completion_tail")

    pred_genre = str(core.get("primary_genre")) if (status == "usable" and core.get("primary_genre")) else None
    if calibration and pred_genre:
        genre_rates = calibration.get("genre_error_rates") or {}
        base_err = _as_finite_float(calibration.get("base_error_rate")) or 0.0
        if isinstance(genre_rates, Mapping) and pred_genre in genre_rates:
            g_rate = _as_finite_float(genre_rates.get(pred_genre))
            if g_rate is not None:
                excess = max(0.0, g_rate - base_err)
                if excess >= 0.05:
                    risk += min(2.5, 3.0 * excess)
                    reasons.append("high_risk_genre")

    if cfg.include_gold_consensus and gold_row is not None:
        verdict = gold_row.get("verdict")
        consensus = _as_sequence_items(gold_row.get("consensus_families"))
        raw_consensus = gold_row.get("consensus_families")
        has_cons_list = isinstance(raw_consensus, Sequence) and not isinstance(raw_consensus, (str, bytes, bytearray))
        if verdict == "checkeval_resolved" or (has_cons_list and len(consensus) < 3):
            risk += 3.5
            reasons.append("gold_non_unanimous_split")

    reason_set = set(reasons)
    if (
        "order_flip" in reason_set
        or "gold_non_unanimous_split" in reason_set
        or ("non_usable_predicted" in reason_set and not hard_trigger)
        or ("shadow_disagreement" in reason_set and not hard_trigger and "is_packet_predicted" not in reason_set)
    ):
        recommended_target: Literal["fallback_model", "human_queue"] = "human_queue"
    else:
        recommended_target = "fallback_model"

    return {
        "risk_score": round(risk, 4),
        "hard_trigger": hard_trigger,
        "reasons": reasons,
        "recommended_target": recommended_target,
        "signal_values": {
            "completion_tokens": int(round(ctok)) if ctok is not None else None,
            "decision_margin": margin,
            "mean_token_logprob": mean_lp,
            "order_disagreement": order_dis,
            "ungrounded_count": len(ungrounded),
            "pred_genre": pred_genre,
        },
    }


def calibrate_routing_profile(
    dev_gold_rows: Sequence[Mapping[str, Any]],
    dev_predictions_by_key: Mapping[str, Mapping[str, Any]],
    *,
    shadow_predictions_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    target_escalation_rate: float = 0.10,
    max_kept_error_rate: float | None = None,
    config: RoutingConfig | None = None,
) -> dict[str, Any]:
    """Fit completion p90, Laplace genre risk, and split-conformal risk cutoff on dev data only."""
    cfg = config or RoutingConfig(target_escalation_rate=target_escalation_rate)
    rate_raw = float(cfg.target_escalation_rate)
    if not math.isfinite(rate_raw):
        raise ValueError(f"target_escalation_rate must be finite, got {cfg.target_escalation_rate!r}")
    if max_kept_error_rate is not None and not math.isfinite(float(max_kept_error_rate)):
        raise ValueError(f"max_kept_error_rate must be finite, got {max_kept_error_rate!r}")

    gold_by_key = {str(r["doc_key"]): r for r in dev_gold_rows}
    matched_keys = [dk for dk in gold_by_key if dk in dev_predictions_by_key]
    if not matched_keys:
        raise ValueError("No dev predictions matched dev_gold_rows for calibration")

    ctok_vals = [_as_finite_float(dev_predictions_by_key[dk].get("completion_tokens")) for dk in matched_keys]
    ctoks = [v for v in ctok_vals if v is not None]
    completion_p90 = float(np.percentile(np.array(ctoks, dtype=np.float64), 90)) if ctoks else cfg.completion_p90_threshold

    errs_by_genre: Counter[str] = Counter()
    cnt_by_genre: Counter[str] = Counter()
    total_err = 0
    for dk in matched_keys:
        pred = dev_predictions_by_key[dk]
        sc = score_prediction_against_gold(gold_by_key[dk], pred)
        is_err = int(sc["exact_4tuple_match"] < 0.5)
        total_err += is_err
        pt = extract_4tuple(pred)
        if pt[0] == "usable" and pt[3]:
            cnt_by_genre[pt[3]] += 1
            errs_by_genre[pt[3]] += is_err

    base_err = total_err / float(len(matched_keys))
    genre_error_rates = {
        g: round((errs_by_genre[g] + 2.0 * base_err) / (cnt + 2.0), 4)
        for g, cnt in sorted(cnt_by_genre.items())
        if cnt >= 3
    }

    base_cal = {
        "completion_p90": round(completion_p90, 2),
        "base_error_rate": round(base_err, 4),
        "genre_error_rates": genre_error_rates,
    }

    scored: list[tuple[float, int]] = []
    for dk in matched_keys:
        pred = dev_predictions_by_key[dk]
        sig = extract_uncertainty_signals(
            pred,
            gold_row=gold_by_key[dk],
            shadow_pred=shadow_predictions_by_key.get(dk) if shadow_predictions_by_key else None,
            calibration=base_cal,
            config=cfg,
        )
        is_err = int(score_prediction_against_gold(gold_by_key[dk], pred)["exact_4tuple_match"] < 0.5)
        scored.append((float(sig["risk_score"]), is_err))

    n = len(scored)
    risks_asc = sorted(x[0] for x in scored)
    rate = min(max(rate_raw, 0.0), 1.0)
    q_idx = min(n - 1, max(0, math.ceil((n + 1) * (1.0 - rate)) - 1))
    score_threshold = float(risks_asc[q_idx])
    escalate_zero_risk = False

    if max_kept_error_rate is not None:
        unique_cuts = sorted({x[0] for x in scored}, reverse=True)
        for cut in unique_cuts:
            kept = [err for r, err in scored if r < cut]
            if kept and (sum(kept) / float(len(kept))) <= float(max_kept_error_rate):
                score_threshold = float(cut)
                break
            if not kept:
                score_threshold = float(cut)
                escalate_zero_risk = cut <= 0.0

    return {
        "dev_docs": n,
        "target_escalation_rate": rate,
        "completion_p90": round(completion_p90, 2),
        "base_error_rate": round(base_err, 4),
        "genre_error_rates": genre_error_rates,
        "score_threshold": round(score_threshold, 4),
        "escalate_zero_risk": escalate_zero_risk,
    }


def evaluate_routing_curve(
    decisions: Sequence[Mapping[str, Any]],
    gold_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    budgets: Sequence[float] = (0.05, 0.10, 0.15, 0.20, 0.25),
) -> dict[str, Any] | None:
    """Compute AURC, Oracle AURC, E-AURC, and kept-accuracy lift at escalation budgets."""
    eval_rows: list[tuple[float, int, int, str]] = []
    for d in decisions:
        risk_f = _as_finite_float(d.get("risk_score"))
        if risk_f is None:
            continue
        is_err: int | None = None
        match_f = _as_finite_float(d.get("exact_4tuple_match"))
        if match_f is not None:
            is_err = int(match_f < 0.5)
        elif gold_by_key and d.get("doc_key") in gold_by_key:
            gt = extract_4tuple(gold_by_key[str(d["doc_key"])])
            pt_raw = d.get("pred_tuple") or {}
            if isinstance(pt_raw, Mapping):
                pt = (
                    pt_raw.get("status"),
                    pt_raw.get("media_format"),
                    pt_raw.get("is_packet"),
                    pt_raw.get("primary_genre"),
                )
                is_err = int(gt != pt)
        if is_err is not None:
            ctok_f = _as_finite_float(d.get("completion_tokens"))
            ctok = int(round(ctok_f)) if ctok_f is not None else 0
            eval_rows.append((risk_f, ctok, is_err, str(d["doc_key"])))

    n = len(eval_rows)
    if n == 0:
        return None

    # Tie-averaged error probabilities within equal risk_score tiers eliminate doc_key ordering artifacts.
    by_risk: dict[float, list[int]] = {}
    for risk_v, _ctok, is_err, _dk in sorted(eval_rows, key=lambda x: x[0]):
        by_risk.setdefault(risk_v, []).append(is_err)
    errs_conf_list: list[float] = []
    raw_errs_list: list[int] = []
    for risk_v in sorted(by_risk):
        grp = by_risk[risk_v]
        mean_err = sum(grp) / float(len(grp))
        errs_conf_list.extend([mean_err] * len(grp))
        raw_errs_list.extend(grp)

    errs_conf = np.array(errs_conf_list, dtype=np.float64)
    total_err = int(sum(raw_errs_list))
    full_acc = 1.0 - (total_err / float(n))

    ranks = np.arange(1, n + 1, dtype=np.float64)
    coverages = ranks / float(n)
    risks = np.cumsum(errs_conf) / ranks
    aurc = float(np.trapezoid(np.concatenate(([risks[0]], risks)), np.concatenate(([0.0], coverages))))

    oracle_errs = np.sort(np.array(raw_errs_list, dtype=np.float64))  # 0s first, then 1s
    oracle_risks = np.cumsum(oracle_errs) / ranks
    aurc_oracle = float(np.trapezoid(np.concatenate(([oracle_risks[0]], oracle_risks)), np.concatenate(([0.0], coverages))))
    e_aurc = max(0.0, aurc - aurc_oracle)

    # Descending risk order matches router queue order: (-risk, -completion_tokens, doc_key).
    risk_desc = sorted(eval_rows, key=lambda x: (-x[0], -x[1], x[3]))
    budget_stats: list[dict[str, Any]] = []
    for b in budgets:
        bf = float(b)
        if not math.isfinite(bf):
            raise ValueError(f"Budget must be finite, got {b!r}")
        frac = min(max(bf, 0.0), 1.0)
        k = int(round(n * frac))
        esc = risk_desc[:k]
        kept = risk_desc[k:]
        esc_errs = sum(x[2] for x in esc)
        kept_errs = sum(x[2] for x in kept)
        kept_acc = (1.0 - kept_errs / float(len(kept))) if kept else 1.0
        budget_stats.append(
            {
                "budget_rate": round(frac, 4),
                "escalated_count": k,
                "escalated_error_rate": round(esc_errs / float(len(esc)), 4) if esc else 0.0,
                "error_capture_rate": round(esc_errs / float(total_err), 4) if total_err > 0 else 0.0,
                "kept_accuracy": round(kept_acc, 4),
                "accuracy_lift_pp": round((kept_acc - full_acc) * 100.0, 2),
            }
        )

    return {
        "n_evaluated": n,
        "full_accuracy": round(full_acc, 4),
        "total_errors": total_err,
        "aurc": round(aurc, 5),
        "aurc_oracle": round(aurc_oracle, 5),
        "e_aurc": round(e_aurc, 5),
        "budgets": budget_stats,
    }


def route_predictions_for_escalation(
    predictions_by_key: Mapping[str, Mapping[str, Any]],
    *,
    gold_rows: Sequence[Mapping[str, Any]] | None = None,
    shadow_predictions_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    calibration: Mapping[str, Any] | None = None,
    config: RoutingConfig | None = None,
) -> dict[str, Any]:
    """Rank predictions by uncertainty/risk and select documents to escalate vs auto-accept."""
    cfg = config or RoutingConfig()
    rate_raw = float(cfg.target_escalation_rate)
    if not math.isfinite(rate_raw):
        raise ValueError(f"target_escalation_rate must be finite, got {cfg.target_escalation_rate!r}")
    gold_by_key = {str(r["doc_key"]): r for r in gold_rows} if gold_rows else {}

    scored_rows: list[dict[str, Any]] = []
    for dk, pred in predictions_by_key.items():
        g_row = gold_by_key.get(dk)
        sh_row = shadow_predictions_by_key.get(dk) if shadow_predictions_by_key else None
        sig = extract_uncertainty_signals(
            pred,
            gold_row=g_row,
            shadow_pred=sh_row,
            calibration=calibration,
            config=cfg,
        )
        pt = extract_4tuple(pred)
        gt = extract_4tuple(g_row) if g_row is not None else None
        sc = score_prediction_against_gold(g_row, pred) if g_row is not None else None
        ctok = _as_finite_float(pred.get("completion_tokens"))
        consensus_items = _as_sequence_items(g_row.get("consensus_families")) if g_row is not None else []
        has_cons = (
            g_row is not None
            and isinstance(g_row.get("consensus_families"), Sequence)
            and not isinstance(g_row.get("consensus_families"), (str, bytes, bytearray))
        )

        scored_rows.append(
            {
                "doc_key": dk,
                "risk_score": sig["risk_score"],
                "hard_trigger": sig["hard_trigger"],
                "reasons": sig["reasons"],
                "recommended_target": sig["recommended_target"],
                "completion_tokens": int(round(ctok)) if ctok is not None else 0,
                "valid_schema": bool(pred.get("valid_schema", False)),
                "finish_reason": pred.get("finish_reason"),
                "ungrounded_count": sig["signal_values"]["ungrounded_count"],
                "pred_tuple": {
                    "status": pt[0],
                    "media_format": pt[1],
                    "is_packet": pt[2],
                    "primary_genre": pt[3],
                },
                "gold_tuple": (
                    {
                        "status": gt[0],
                        "media_format": gt[1],
                        "is_packet": gt[2],
                        "primary_genre": gt[3],
                    }
                    if gt is not None
                    else None
                ),
                "exact_4tuple_match": sc["exact_4tuple_match"] if sc is not None else None,
                "verdict": g_row.get("verdict") if g_row is not None else None,
                "consensus_count": len(consensus_items) if has_cons else None,
            }
        )

    scored_rows.sort(key=lambda r: (-float(r["risk_score"]), -int(r["completion_tokens"]), str(r["doc_key"])))
    n = len(scored_rows)
    rate = min(max(rate_raw, 0.0), 1.0)
    k_budget = int(round(n * rate)) if n > 0 else 0
    if rate > 0.0 and n > 0 and k_budget == 0:
        k_budget = 1

    cal_cut = (
        _as_finite_float(calibration.get("score_threshold"))
        if (cfg.use_calibrated_threshold and calibration)
        else None
    )
    allow_zero_risk = bool(calibration.get("escalate_zero_risk", False)) if calibration else False

    escalated: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    reason_counts: Counter[str] = Counter()
    target_counts: Counter[str] = Counter()

    for idx, row in enumerate(scored_rows):
        if cal_cut is not None:
            if cal_cut <= 0.0 and not allow_zero_risk:
                thresh_hit = float(row["risk_score"]) > 0.0
            else:
                thresh_hit = float(row["risk_score"]) >= cal_cut
            do_escalate = thresh_hit or (cfg.hard_escalate_overrides_budget and bool(row["hard_trigger"]))
        else:
            do_escalate = idx < k_budget or (cfg.hard_escalate_overrides_budget and bool(row["hard_trigger"]))
        row["escalate"] = do_escalate
        row["route"] = row["recommended_target"] if do_escalate else "accept"
        if do_escalate:
            escalated.append(row)
            target_counts[str(row["route"])] += 1
            for r in row["reasons"]:
                reason_counts[r] += 1
        else:
            accepted.append(row)

    summary: dict[str, Any] = {
        "total_docs": n,
        "escalated_count": len(escalated),
        "accepted_count": len(accepted),
        "escalated_rate": round(len(escalated) / float(n), 4) if n > 0 else 0.0,
        "fallback_model_count": target_counts.get("fallback_model", 0),
        "human_queue_count": target_counts.get("human_queue", 0),
        "hard_trigger_count": sum(1 for r in escalated if r["hard_trigger"]),
        "include_gold_consensus": cfg.include_gold_consensus,
        "calibrated_threshold": cal_cut,
    }

    eval_rows = [r for r in scored_rows if r["exact_4tuple_match"] is not None]
    if eval_rows:
        n_eval = len(eval_rows)
        tot_err = sum(1 for r in eval_rows if float(r["exact_4tuple_match"]) < 0.5)
        full_acc = 1.0 - tot_err / float(n_eval)
        esc_eval = [r for r in escalated if r["exact_4tuple_match"] is not None]
        acc_eval = [r for r in accepted if r["exact_4tuple_match"] is not None]
        esc_err = sum(1 for r in esc_eval if float(r["exact_4tuple_match"]) < 0.5)
        acc_err = sum(1 for r in acc_eval if float(r["exact_4tuple_match"]) < 0.5)
        kept_acc = (1.0 - acc_err / float(len(acc_eval))) if acc_eval else 1.0
        summary.update(
            {
                "evaluated_docs": n_eval,
                "full_accuracy": round(full_acc, 4),
                "escalated_error_rate": round(esc_err / float(len(esc_eval)), 4) if esc_eval else 0.0,
                "error_capture_rate": round(esc_err / float(tot_err), 4) if tot_err > 0 else 0.0,
                "kept_accuracy": round(kept_acc, 4),
                "accuracy_lift_pp": round((kept_acc - full_acc) * 100.0, 2),
            }
        )

    curve = evaluate_routing_curve(scored_rows, gold_by_key or None)
    return {
        "config": cfg.to_dict(),
        "summary": summary,
        "reason_counts": dict(reason_counts.most_common()),
        "target_counts": dict(target_counts),
        "curve": curve,
        "escalated": escalated,
        "accepted": accepted,
    }


__all__ = [
    "GateCheckResult",
    "PromotionGateConfig",
    "PromotionGateReport",
    "RoutingConfig",
    "calibrate_routing_profile",
    "compute_length_profile",
    "evaluate_promotion_gate",
    "evaluate_routing_curve",
    "extract_uncertainty_signals",
    "route_predictions_for_escalation",
]

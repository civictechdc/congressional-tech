"""Pure-NumPy Prediction-Powered Inference (PPI++) owner calibration anchor for DocMeta V7.

Implements statistically unbiased finite-budget human auditing over bulk automated DocMeta V7
predictions or 3-family consensus gold (`arXiv:2311.01453` power-tuned PPI++), deterministic
genre-stratified anchor sampling, atomic JSONL review storage, and 4-tuple comparison helpers.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Literal

import numpy as np

# Acklam rational inverse standard normal CDF coefficients (<1e-8 error, pure stdlib).
_ACKLAM_A = (
    -3.969683028665376e01,
    2.209460984245205e02,
    -2.759285104469687e02,
    1.383577518672690e02,
    -3.066479806614716e01,
    2.506628277459239e00,
)
_ACKLAM_B = (
    -5.447609879822406e01,
    1.615858368580409e02,
    -1.556989798598866e02,
    6.680131188771972e01,
    -1.328068155288572e01,
)
_ACKLAM_C = (
    -7.784894002430293e-03,
    -3.223964580411365e-01,
    -2.400758277161838e00,
    -2.549732539343734e00,
    4.374664141464968e00,
    2.938163982698783e00,
)
_ACKLAM_D = (
    7.784695709041462e-03,
    3.224671290700398e-01,
    2.445134137142996e00,
    3.754408661907416e00,
)

DEFAULT_ANCHOR_SPLIT = "sealed_temporal_2026"
DEFAULT_ANCHOR_SIZE = 40
DEFAULT_ANCHOR_SEED = 20261127
_ALLOWED_CI_METHODS = ("asymptotic", "bootstrap_percentile", "bootstrap_t")


def _normal_ppf(p: float) -> float:
    """Inverse standard normal CDF via Acklam's rational approximation (<1e-8 error, pure stdlib)."""
    pf = float(p)
    if not math.isfinite(pf) or pf <= 0.0 or pf >= 1.0:
        raise ValueError(f"p must be finite and strictly in (0, 1), got {p!r}")
    p_low = 0.02425
    p_high = 1.0 - p_low
    if pf < p_low:
        q = math.sqrt(-2.0 * math.log(pf))
        num = (((((_ACKLAM_C[0] * q + _ACKLAM_C[1]) * q + _ACKLAM_C[2]) * q + _ACKLAM_C[3]) * q + _ACKLAM_C[4]) * q + _ACKLAM_C[5])
        den = ((((_ACKLAM_D[0] * q + _ACKLAM_D[1]) * q + _ACKLAM_D[2]) * q + _ACKLAM_D[3]) * q + 1.0)
        return num / den
    if pf <= p_high:
        q = pf - 0.5
        r = q * q
        num = (((((_ACKLAM_A[0] * r + _ACKLAM_A[1]) * r + _ACKLAM_A[2]) * r + _ACKLAM_A[3]) * r + _ACKLAM_A[4]) * r + _ACKLAM_A[5]) * q
        den = (((((_ACKLAM_B[0] * r + _ACKLAM_B[1]) * r + _ACKLAM_B[2]) * r + _ACKLAM_B[3]) * r + _ACKLAM_B[4]) * r + 1.0)
        return num / den
    q = math.sqrt(-2.0 * math.log(1.0 - pf))
    num = (((((_ACKLAM_C[0] * q + _ACKLAM_C[1]) * q + _ACKLAM_C[2]) * q + _ACKLAM_C[3]) * q + _ACKLAM_C[4]) * q + _ACKLAM_C[5])
    den = ((((_ACKLAM_D[0] * q + _ACKLAM_D[1]) * q + _ACKLAM_D[2]) * q + _ACKLAM_D[3]) * q + 1.0)
    return -(num / den)


@dataclass(frozen=True)
class PPIComparisonResult:
    """Prediction-Powered Inference (PPI++, arXiv:2311.01453) comparison summary."""

    theta_ppi: float
    theta_classical: float
    theta_judge_unlabeled: float | None
    theta_judge_labeled: float
    se_ppi: float
    se_classical: float
    ci_low: float
    ci_high: float
    classical_ci_low: float
    classical_ci_high: float
    lambda_hat: float
    alpha: float
    n_labeled: int
    n_unlabeled: int
    n_effective_multiplier: float
    judge_bias_estimate: float
    judge_misaligned: bool
    ci_method: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize scalar metrics into plain JSON-compatible Python types."""
        mult = (
            float(self.n_effective_multiplier)
            if math.isfinite(float(self.n_effective_multiplier))
            else None
        )
        return {
            "theta_ppi": float(self.theta_ppi),
            "theta_classical": float(self.theta_classical),
            "theta_judge_unlabeled": (
                float(self.theta_judge_unlabeled) if self.theta_judge_unlabeled is not None else None
            ),
            "theta_judge_labeled": float(self.theta_judge_labeled),
            "se_ppi": float(self.se_ppi),
            "se_classical": float(self.se_classical),
            "ci_low": float(self.ci_low),
            "ci_high": float(self.ci_high),
            "classical_ci_low": float(self.classical_ci_low),
            "classical_ci_high": float(self.classical_ci_high),
            "lambda_hat": float(self.lambda_hat),
            "alpha": float(self.alpha),
            "n_labeled": int(self.n_labeled),
            "n_unlabeled": int(self.n_unlabeled),
            "n_effective_multiplier": mult,
            "judge_bias_estimate": float(self.judge_bias_estimate),
            "judge_misaligned": bool(self.judge_misaligned),
            "ci_method": str(self.ci_method),
        }


def _weighted_mean_var_se2(
    vals: np.ndarray,
    weights: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Row-wise weighted mean and Kish unbiased sampling-variance-of-the-mean ``se^2``."""
    mean = np.sum(weights * vals, axis=1)
    diff = np.where(np.ptp(vals, axis=1, keepdims=True) == 0.0, 0.0, vals - mean[:, None])
    w2_sum = np.sum(weights * weights, axis=1)
    one_minus_w2 = 1.0 - w2_sum
    valid = one_minus_w2 > 1e-12
    se2 = np.where(
        valid,
        np.sum((weights * weights) * (diff * diff), axis=1) / np.where(valid, one_minus_w2, 1.0),
        0.0,
    )
    return mean, np.maximum(0.0, se2)


def _ppi_batch_stats(
    f_u: np.ndarray,
    f_l: np.ndarray,
    y_l: np.ndarray,
    *,
    w_u: np.ndarray | None = None,
    w_l: np.ndarray | None = None,
    power_tune: bool,
    lam_ov: float | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray | None, np.ndarray]:
    """Compute vectorized ``(theta_ppi, se_ppi, lam, y_n, f_n, f_N, se_classical)`` over ``(B, N)`` and ``(B, n)``."""
    b, n = y_l.shape
    n_unlabeled = f_u.shape[1]
    if w_l is None:
        wl = np.full((b, n), 1.0 / float(n), dtype=np.float64)
    else:
        wl = w_l
        wsum_l = np.sum(wl, axis=1, keepdims=True)
        wl = wl / np.where(wsum_l > 0.0, wsum_l, 1.0)

    y_n, se2_y = _weighted_mean_var_se2(y_l, wl)
    se_classical = np.sqrt(se2_y)
    f_n, se2_f_l = _weighted_mean_var_se2(f_l, wl)

    if n_unlabeled > 0:
        if w_u is None:
            wu = np.full((b, n_unlabeled), 1.0 / float(n_unlabeled), dtype=np.float64)
        else:
            wu = w_u
            wsum_u = np.sum(wu, axis=1, keepdims=True)
            wu = wu / np.where(wsum_u > 0.0, wsum_u, 1.0)
        f_N, se2_f_u = _weighted_mean_var_se2(f_u, wu)
        if n_unlabeled == 1:
            se2_f_u = float(n) * se2_f_l
    else:
        f_N = None
        se2_f_u = np.zeros(b, dtype=np.float64)

    w2_sum_l = np.sum(wl * wl, axis=1)
    k_l = np.where(1.0 - w2_sum_l > 1e-12, 1.0 / np.maximum(1.0 - w2_sum_l, 1e-12), 0.0)
    dy = np.where(np.ptp(y_l, axis=1, keepdims=True) == 0.0, 0.0, y_l - y_n[:, None])
    df_l = np.where(np.ptp(f_l, axis=1, keepdims=True) == 0.0, 0.0, f_l - f_n[:, None])

    if lam_ov is not None:
        lam = np.full(b, lam_ov, dtype=np.float64)
    elif not power_tune:
        lam = np.ones(b, dtype=np.float64)
    elif n_unlabeled > 0:
        w2_sum_u = np.sum(wu * wu, axis=1)
        ess_l = 1.0 / np.maximum(w2_sum_l, 1e-12)
        ess_u = 1.0 / np.maximum(w2_sum_u, 1e-12)
        ess_tot = ess_l + ess_u
        w_pool = np.concatenate(
            [
                wl * (ess_l / ess_tot)[:, None],
                wu * (ess_u / ess_tot)[:, None],
            ],
            axis=1,
        )
        f_all = np.concatenate([f_l, f_u], axis=1)
        f_pool_mean = np.sum(w_pool * f_all, axis=1)
        df_pool = np.where(np.ptp(f_all, axis=1, keepdims=True) == 0.0, 0.0, f_all - f_pool_mean[:, None])
        w2_pool = np.sum(w_pool * w_pool, axis=1)
        valid_pool = (1.0 - w2_pool) > 1e-12
        var_f_pool = np.where(
            valid_pool,
            np.sum(w_pool * (df_pool * df_pool), axis=1) / np.where(valid_pool, 1.0 - w2_pool, 1.0),
            0.0,
        )
        cov_w = k_l * np.sum((wl * wl) * dy * df_l, axis=1)
        denom = (w2_sum_l + w2_sum_u) * var_f_pool
        pos = denom > 1e-15
        lam = np.where(pos, np.clip(cov_w / np.where(pos, denom, 1.0), 0.0, 1.0), 0.0)
    else:
        # Zero unlabeled docs left: estimate correlation/regression slope from (f_l, y_l) alone.
        cov_raw = k_l * np.sum((wl * wl) * dy * df_l, axis=1)
        var_raw = k_l * np.sum((wl * wl) * (df_l * df_l), axis=1)
        pos = var_raw > 1e-15
        lam = np.where(pos, np.clip(cov_raw / np.where(pos, var_raw, 1.0), 0.0, 1.0), 0.0)

    if n_unlabeled > 0 and f_N is not None:
        theta = lam * f_N + (y_n - lam * f_n)
        rectifier = y_l - lam[:, None] * f_l
        _, se2_rect = _weighted_mean_var_se2(rectifier, wl)
        se = np.sqrt(np.maximum(0.0, se2_rect + (lam * lam) * se2_f_u))
    else:
        theta = y_n
        se = se_classical

    return theta, se, lam, y_n, f_n, f_N, se_classical


def _normalize_optional_weights(
    weights: Sequence[float] | np.ndarray | None,
    expected_len: int,
    name: str,
) -> np.ndarray | None:
    if weights is None:
        return None
    w = np.asarray(weights, dtype=np.float64)
    if w.ndim != 1 or w.size != expected_len:
        raise ValueError(f"{name} must be a 1D array of length {expected_len}, got shape {w.shape}")
    if expected_len > 0:
        if not np.all(np.isfinite(w)) or np.any(w < 0.0) or float(np.sum(w)) <= 0.0:
            raise ValueError(f"{name} must be finite, non-negative, and sum to > 0")
        w = w / float(np.sum(w))
    return w


def _validate_ppi_inputs(
    judge_unlabeled: Sequence[float] | np.ndarray,
    judge_labeled: Sequence[float] | np.ndarray,
    human_labeled: Sequence[float] | np.ndarray,
    *,
    alpha: float,
    lambda_override: float | None,
    misaligned_lambda_threshold: float,
    bootstrap_reps: int,
    ci_method: str,
    labeled_weights: Sequence[float] | np.ndarray | None = None,
    unlabeled_weights: Sequence[float] | np.ndarray | None = None,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray | None,
    np.ndarray | None,
    float,
    float | None,
    float,
    int,
]:
    """Validate and normalize inputs for :func:`compute_ppi_comparison`."""
    f_u = np.asarray(judge_unlabeled, dtype=np.float64)
    f_l = np.asarray(judge_labeled, dtype=np.float64)
    y_l = np.asarray(human_labeled, dtype=np.float64)

    if f_l.ndim != 1 or y_l.ndim != 1 or f_l.shape != y_l.shape:
        raise ValueError(
            f"judge_labeled and human_labeled must be matching 1D arrays, got {f_l.shape} vs {y_l.shape}"
        )
    if f_u.ndim != 1:
        raise ValueError(f"judge_unlabeled must be a 1D array, got shape {f_u.shape}")
    if y_l.size < 2:
        raise ValueError(f"At least 2 paired labeled samples are required, got n={y_l.size}")
    if not (np.all(np.isfinite(y_l)) and np.all(np.isfinite(f_l)) and np.all(np.isfinite(f_u))):
        raise ValueError("All judge_unlabeled, judge_labeled, and human_labeled values must be finite")

    w_l = _normalize_optional_weights(labeled_weights, int(y_l.size), "labeled_weights")
    w_u = _normalize_optional_weights(unlabeled_weights, int(f_u.size), "unlabeled_weights")

    alpha_f = float(alpha)
    if not math.isfinite(alpha_f) or alpha_f <= 0.0 or alpha_f >= 1.0:
        raise ValueError(f"alpha must be strictly in (0, 1), got {alpha!r}")

    lam_ov: float | None = None
    if lambda_override is not None:
        lam_ov = float(lambda_override)
        if not math.isfinite(lam_ov) or lam_ov < 0.0 or lam_ov > 1.0:
            raise ValueError(f"lambda_override must be in [0, 1], got {lambda_override!r}")

    thresh = float(misaligned_lambda_threshold)
    if not math.isfinite(thresh) or thresh < 0.0 or thresh > 1.0:
        raise ValueError(f"misaligned_lambda_threshold must be in [0, 1], got {misaligned_lambda_threshold!r}")

    if ci_method not in _ALLOWED_CI_METHODS:
        raise ValueError(f"Unsupported ci_method={ci_method!r}; expected one of {_ALLOWED_CI_METHODS}")

    reps = int(bootstrap_reps)
    if reps < 0:
        raise ValueError(f"bootstrap_reps must be >= 0, got {bootstrap_reps!r}")
    if ci_method != "asymptotic":
        if reps == 0:
            reps = 1000
        elif reps < 50:
            raise ValueError(f"bootstrap_reps must be 0 (default 1000) or >= 50, got {bootstrap_reps!r}")

    return f_u, f_l, y_l, w_l, w_u, alpha_f, lam_ov, thresh, reps


def _ppi_bootstrap_ci(
    f_u: np.ndarray,
    f_l: np.ndarray,
    y_l: np.ndarray,
    *,
    w_l: np.ndarray | None = None,
    w_u: np.ndarray | None = None,
    theta_ppi: float,
    se_ppi: float,
    alpha: float,
    power_tune: bool,
    lam_ov: float | None,
    n_reps: int,
    ci_method: Literal["bootstrap_percentile", "bootstrap_t"],
    seed: int,
) -> tuple[float, float]:
    """Compute percentile or studentized bootstrap confidence interval for PPI++."""
    if ci_method == "bootstrap_t" and se_ppi <= 1e-15:
        return theta_ppi, theta_ppi

    n = int(y_l.size)
    n_unlabeled = int(f_u.size)
    rng = np.random.default_rng(int(seed))
    chunk_size = max(1, min(n_reps, 2_000_000 // max(n, max(n_unlabeled, 1))))
    theta_all = np.empty(n_reps, dtype=np.float64)
    t_all = np.empty(n_reps, dtype=np.float64)
    valid_all = np.empty(n_reps, dtype=bool)
    deg_thresh = min(1e-12, 1e-8 * se_ppi) if ci_method == "bootstrap_t" else 0.0

    offset = 0
    while offset < n_reps:
        cur = min(chunk_size, n_reps - offset)
        idx_l = rng.integers(0, n, size=(cur, n))
        w_l_b = w_l[idx_l] if w_l is not None else None
        if n_unlabeled > 0:
            idx_u = rng.integers(0, n_unlabeled, size=(cur, n_unlabeled))
            f_u_b = f_u[idx_u]
            w_u_b = w_u[idx_u] if w_u is not None else None
        else:
            f_u_b = np.empty((cur, 0), dtype=np.float64)
            w_u_b = None

        theta_b, se_b, _, _, _, _, _ = _ppi_batch_stats(
            f_u_b,
            f_l[idx_l],
            y_l[idx_l],
            w_u=w_u_b,
            w_l=w_l_b,
            power_tune=power_tune,
            lam_ov=lam_ov,
        )
        theta_all[offset : offset + cur] = theta_b
        if ci_method == "bootstrap_t":
            valid_se = se_b > deg_thresh
            valid_all[offset : offset + cur] = valid_se
            safe_se = np.where(valid_se, se_b, 1.0)
            t_b = np.where(valid_se, (theta_b - theta_ppi) / safe_se, 0.0)
            t_all[offset : offset + cur] = np.clip(t_b, -50.0, 50.0)
        offset += cur

    if ci_method == "bootstrap_percentile":
        q_lo, q_hi = np.quantile(theta_all, [alpha / 2.0, 1.0 - alpha / 2.0])
        return float(q_lo), float(q_hi)

    # On small discrete binary samples, >2% zero-variance bootstrap replicates destabilize
    # Hall's studentized pivot (artificial se_b == 0 jumps); fall back cleanly to percentile CI.
    valid_frac = float(np.mean(valid_all)) if n_reps > 0 else 0.0
    if valid_frac < 0.98 or int(np.sum(valid_all)) < 20:
        q_lo, q_hi = np.quantile(theta_all, [alpha / 2.0, 1.0 - alpha / 2.0])
        return float(q_lo), float(q_hi)

    t_valid = t_all[valid_all]
    q_hi, q_lo = np.quantile(t_valid, [1.0 - alpha / 2.0, alpha / 2.0])
    return float(theta_ppi - q_hi * se_ppi), float(theta_ppi - q_lo * se_ppi)


def compute_ppi_comparison(
    judge_unlabeled: Sequence[float] | np.ndarray,
    judge_labeled: Sequence[float] | np.ndarray,
    human_labeled: Sequence[float] | np.ndarray,
    *,
    alpha: float = 0.05,
    power_tune: bool = True,
    lambda_override: float | None = None,
    misaligned_lambda_threshold: float = 0.2,
    bootstrap_reps: int = 0,
    ci_method: Literal["asymptotic", "bootstrap_percentile", "bootstrap_t"] = "asymptotic",
    seed: int = 0,
    labeled_weights: Sequence[float] | np.ndarray | None = None,
    unlabeled_weights: Sequence[float] | np.ndarray | None = None,
) -> PPIComparisonResult:
    """Compute Prediction-Powered Inference (PPI++) comparison from bulk judge + small human anchor scores."""
    f_u, f_l, y_l, w_l, w_u, alpha_f, lam_ov, thresh, n_reps = _validate_ppi_inputs(
        judge_unlabeled,
        judge_labeled,
        human_labeled,
        alpha=alpha,
        lambda_override=lambda_override,
        misaligned_lambda_threshold=misaligned_lambda_threshold,
        bootstrap_reps=bootstrap_reps,
        ci_method=ci_method,
        labeled_weights=labeled_weights,
        unlabeled_weights=unlabeled_weights,
    )
    n = int(y_l.size)
    n_unlabeled = int(f_u.size)

    theta_arr, se_arr, lam_arr, y_n_arr, f_n_arr, f_N_arr, se_cls_arr = _ppi_batch_stats(
        f_u[None, :],
        f_l[None, :],
        y_l[None, :],
        w_u=w_u[None, :] if w_u is not None else None,
        w_l=w_l[None, :] if w_l is not None else None,
        power_tune=power_tune,
        lam_ov=lam_ov,
    )
    theta_ppi = float(theta_arr[0])
    se_ppi = float(se_arr[0])
    lam = float(lam_arr[0])
    y_n = float(y_n_arr[0])
    f_n = float(f_n_arr[0])
    f_N = float(f_N_arr[0]) if f_N_arr is not None else None
    se_classical = float(se_cls_arr[0])

    if se_ppi > 1e-15:
        n_effective_multiplier = (se_classical / se_ppi) ** 2
    elif se_classical <= 1e-15:
        n_effective_multiplier = 1.0
    else:
        n_effective_multiplier = float("inf")

    z = _normal_ppf(1.0 - alpha_f / 2.0)
    classical_ci_low = y_n - z * se_classical
    classical_ci_high = y_n + z * se_classical

    if ci_method == "asymptotic":
        ci_low = theta_ppi - z * se_ppi
        ci_high = theta_ppi + z * se_ppi
    else:
        ci_low, ci_high = _ppi_bootstrap_ci(
            f_u,
            f_l,
            y_l,
            w_l=w_l,
            w_u=w_u,
            theta_ppi=theta_ppi,
            se_ppi=se_ppi,
            alpha=alpha_f,
            power_tune=power_tune,
            lam_ov=lam_ov,
            n_reps=n_reps,
            ci_method=ci_method,
            seed=seed,
        )

    exact_zero_var_agreement = bool(np.ptp(y_l) == 0.0 and np.array_equal(y_l, f_l))
    judge_misaligned = (not exact_zero_var_agreement) and (lam < thresh)

    return PPIComparisonResult(
        theta_ppi=theta_ppi,
        theta_classical=y_n,
        theta_judge_unlabeled=f_N,
        theta_judge_labeled=f_n,
        se_ppi=se_ppi,
        se_classical=se_classical,
        ci_low=ci_low,
        ci_high=ci_high,
        classical_ci_low=classical_ci_low,
        classical_ci_high=classical_ci_high,
        lambda_hat=lam,
        alpha=alpha_f,
        n_labeled=n,
        n_unlabeled=n_unlabeled,
        n_effective_multiplier=n_effective_multiplier,
        judge_bias_estimate=f_n - y_n,
        judge_misaligned=judge_misaligned,
        ci_method=ci_method,
    )


def _anchor_stratum(row: Mapping[str, Any], stratum_key: str) -> str:
    """Resolve deterministic stratification label, grouping non-usable statuses cleanly."""
    status = str(row.get("status") or "unknown")
    if stratum_key == "primary_genre":
        if status != "usable":
            return f"non_usable:{status}"
        genre = row.get("primary_genre")
        return str(genre) if genre else "usable:none"
    val = row.get(stratum_key)
    return str(val) if val not in (None, "") else "(none)"


def _hash_rank(seed: int, label: str) -> str:
    return hashlib.sha256(f"{int(seed)}:{label}".encode("utf-8")).hexdigest()


def sample_stratified_anchor(
    rows: Sequence[Mapping[str, Any]],
    *,
    n: int = DEFAULT_ANCHOR_SIZE,
    seed: int = DEFAULT_ANCHOR_SEED,
    stratum_key: str = "primary_genre",
) -> list[dict[str, Any]]:
    """Deterministically sample ``min(n, len(rows))`` stratified docs using SHA-256 hash order."""
    target = int(n)
    if target <= 0 or not rows:
        return []
    total = len(rows)
    if target >= total:
        ordered = sorted(
            (dict(r) for r in rows),
            key=lambda r: (_hash_rank(seed, str(r["doc_key"])), str(r["doc_key"])),
        )
        return ordered

    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        buckets[_anchor_stratum(row, stratum_key)].append(dict(row))

    for s_key in buckets:
        buckets[s_key].sort(key=lambda r: (_hash_rank(seed, str(r["doc_key"])), str(r["doc_key"])))

    strata_order = sorted(buckets.keys(), key=lambda s: (_hash_rank(seed, f"stratum:{s}"), s))
    counts: dict[str, int] = {s: 0 for s in strata_order}

    if target >= len(strata_order):
        for s in strata_order:
            counts[s] = 1
        remaining = target - len(strata_order)
    else:
        # Take the first `target` distinct hash-ordered strata when n < num_strata.
        chosen = strata_order[:target]
        return [buckets[s][0] for s in chosen]

    if remaining > 0:
        avail = {s: len(buckets[s]) - counts[s] for s in strata_order}
        avail_sum = sum(avail.values())
        if avail_sum > 0:
            raw_add = {s: (remaining * avail[s]) / float(avail_sum) for s in strata_order}
            for s in strata_order:
                add = min(avail[s], int(math.floor(raw_add[s])))
                counts[s] += add
                remaining -= add
            if remaining > 0:
                rem_order = sorted(
                    strata_order,
                    key=lambda s: (-(raw_add[s] - math.floor(raw_add[s])), _hash_rank(seed, f"rem:{s}")),
                )
                while remaining > 0:
                    progressed = False
                    for s in rem_order:
                        if counts[s] < len(buckets[s]):
                            counts[s] += 1
                            remaining -= 1
                            progressed = True
                            if remaining == 0:
                                break
                    if not progressed:
                        break

    sampled_tagged: list[tuple[float, str, dict[str, Any]]] = []
    for s in strata_order:
        k = counts[s]
        if k <= 0:
            continue
        phase_hex = _hash_rank(seed, f"phase:{s}")[:8]
        u_s = (int(phase_hex, 16) + 0.5) / float(1 << 32)
        for j, row in enumerate(buckets[s][:k]):
            pos = (float(j) + u_s) / float(k)
            sampled_tagged.append((pos, _hash_rank(seed, str(row["doc_key"])), row))
    sampled_tagged.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in sampled_tagged]


def _file_sha256(path: Path) -> str | None:
    """Compute hex SHA-256 of an existing regular file, or None if unavailable."""
    try:
        resolved = Path(path)
        if not resolved.is_file():
            return None
        h = hashlib.sha256()
        with resolved.open("rb") as fh:
            while True:
                chunk = fh.read(1 << 16)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _as_sequence_items(val: Any) -> list[Any]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray)):
        return list(val)
    return []


def extract_4tuple(obj: Mapping[str, Any] | None) -> tuple[str | None, str | None, bool | None, str | None]:
    """Extract normalized ``(status, media_format, is_packet, primary_genre)`` from gold or prediction."""
    if not isinstance(obj, Mapping):
        return (None, None, None, None)
    core = obj.get("core") if isinstance(obj.get("core"), Mapping) else obj
    raw_status = core.get("status")
    status = str(raw_status).strip() if isinstance(raw_status, str) and raw_status.strip() else None
    if status is None:
        return (None, None, None, None)

    raw_pkt = core.get("is_packet")
    is_packet = bool(raw_pkt) if isinstance(raw_pkt, bool) else (False if status != "usable" else None)

    if status != "usable":
        return (status, None, bool(is_packet) if is_packet is not None else False, None)

    raw_mf = core.get("media_format")
    media_format = str(raw_mf).strip() if isinstance(raw_mf, str) and raw_mf.strip() else None
    raw_pg = core.get("primary_genre")
    primary_genre = str(raw_pg).strip() if isinstance(raw_pg, str) and raw_pg.strip() else None
    return (status, media_format, is_packet, primary_genre)


def score_prediction_against_gold(gold_row: Mapping[str, Any], pred_row: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compare one student prediction row against its sealed 3-family gold row."""
    gold_t = extract_4tuple(gold_row)
    pred_t = extract_4tuple(pred_row)
    diff_fields: list[str] = []
    names = ("status", "media_format", "is_packet", "primary_genre")
    for idx, fname in enumerate(names):
        if gold_t[idx] != pred_t[idx]:
            diff_fields.append(fname)

    exact_match = 1.0 if (gold_t[0] is not None and not diff_fields and pred_row is not None) else 0.0
    status_match = 1.0 if (gold_t[0] is not None and pred_row is not None and gold_t[0] == pred_t[0]) else 0.0
    if gold_t[0] == "usable":
        genre_match = 1.0 if (pred_row is not None and gold_t[3] == pred_t[3]) else 0.0
    else:
        genre_match = status_match

    ungrounded = _as_sequence_items(pred_row.get("raw_ungrounded_fields")) if isinstance(pred_row, Mapping) else []
    return {
        "has_prediction": pred_row is not None,
        "valid_schema": bool(pred_row.get("valid_schema", False)) if isinstance(pred_row, Mapping) else False,
        "valid_json": bool(pred_row.get("valid_json", False)) if isinstance(pred_row, Mapping) else False,
        "ungrounded_count": len(ungrounded),
        "gold_tuple": {
            "status": gold_t[0],
            "media_format": gold_t[1],
            "is_packet": gold_t[2],
            "primary_genre": gold_t[3],
        },
        "pred_tuple": {
            "status": pred_t[0],
            "media_format": pred_t[1],
            "is_packet": pred_t[2],
            "primary_genre": pred_t[3],
        },
        "diff_fields": diff_fields,
        "exact_4tuple_match": exact_match,
        "genre_match": genre_match,
        "status_match": status_match,
    }


class AnchorReviewStore:
    """Atomic JSONL persistence for a fixed DocMeta V7 owner calibration anchor."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).resolve()
        self.meta: dict[str, Any] = {}
        self.doc_keys: list[str] = []
        self.reviews: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        self.meta = {}
        self.doc_keys = []
        self.reviews = {}
        seen_keys: set[str] = set()
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("record_type") == "anchor_meta":
                self.meta = {k: v for k, v in obj.items() if k != "record_type"}
                keys = obj.get("doc_keys")
                if isinstance(keys, list):
                    for k in keys:
                        sk = str(k)
                        if sk not in seen_keys:
                            seen_keys.add(sk)
                            self.doc_keys.append(sk)
                continue
            doc_key = obj.get("doc_key")
            if isinstance(doc_key, str) and doc_key:
                if doc_key not in seen_keys:
                    seen_keys.add(doc_key)
                    self.doc_keys.append(doc_key)
                self.reviews[doc_key] = {
                    "doc_key": doc_key,
                    "student_ok": obj.get("student_ok") if isinstance(obj.get("student_ok"), bool) else None,
                    "gold_ok": obj.get("gold_ok") if isinstance(obj.get("gold_ok"), bool) else None,
                    "notes": str(obj.get("notes") or ""),
                    "reviewed_at": obj.get("reviewed_at"),
                }

    def _write_atomic(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines: list[str] = [
            json.dumps(
                {"record_type": "anchor_meta", **self.meta, "doc_keys": self.doc_keys},
                ensure_ascii=False,
                allow_nan=False,
            )
        ]
        for dk in self.doc_keys:
            rev = self.reviews.get(dk)
            if rev is not None and (
                rev.get("student_ok") is not None or rev.get("gold_ok") is not None or bool(rev.get("notes"))
            ):
                lines.append(
                    json.dumps({"record_type": "anchor_review", **rev}, ensure_ascii=False, allow_nan=False)
                )
        payload = "\n".join(lines) + "\n"
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as tf:
                tmp_path = Path(tf.name)
                tf.write(payload)
            os.replace(tmp_path, self.path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def has_student_reviews(self) -> bool:
        """Return whether any persisted review records a student_ok verdict."""
        return any(isinstance((rev or {}).get("student_ok"), bool) for rev in self.reviews.values())

    def predictions_match(self, predictions_path: str | Path | None) -> bool:
        """Verify whether an existing anchor file matches the supplied predictions file."""
        if predictions_path is None:
            return True
        pred_p = Path(predictions_path)
        meta_sha = self.meta.get("predictions_sha256")
        cur_sha = _file_sha256(pred_p)
        if isinstance(meta_sha, str) and meta_sha and cur_sha is not None:
            return meta_sha == cur_sha
        meta_path = self.meta.get("predictions_path")
        if not meta_path:
            return True
        try:
            return str(Path(meta_path).resolve()) == str(pred_p.resolve())
        except OSError:
            return str(meta_path) == str(predictions_path)

    def ensure_initialized(
        self,
        anchor_rows: Sequence[Mapping[str, Any]],
        *,
        split: str,
        seed: int,
        predictions_path: str | None = None,
    ) -> None:
        """Initialize or verify binding of the anchor file atomically."""
        pred_norm = str(Path(predictions_path).resolve()) if predictions_path and Path(predictions_path).exists() else predictions_path
        pred_sha = _file_sha256(Path(predictions_path)) if predictions_path else None
        if self.path.exists() and self.doc_keys:
            if predictions_path is not None and not self.predictions_match(predictions_path):
                if self.has_student_reviews():
                    raise ValueError(
                        f"Anchor file {self.path} contains student_ok reviews recorded for "
                        f"{self.meta.get('predictions_path')!r}, not {str(predictions_path)!r}. "
                        "Use a separate --anchor-file for each predictions run."
                    )
                self.meta["predictions_path"] = pred_norm
                if pred_sha is not None:
                    self.meta["predictions_sha256"] = pred_sha
                else:
                    self.meta.pop("predictions_sha256", None)
                self._write_atomic()
            return
        self.meta = {
            "split": str(split),
            "anchor_size": len(anchor_rows),
            "seed": int(seed),
            "predictions_path": pred_norm,
            "predictions_sha256": pred_sha,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.doc_keys = [str(r["doc_key"]) for r in anchor_rows]
        self._write_atomic()

    def upsert_review(
        self,
        doc_key: str,
        *,
        student_ok: bool | None,
        gold_ok: bool | None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Record or update the owner's verdict for one anchor document cleanly."""
        dk = str(doc_key)
        if dk not in self.doc_keys:
            raise KeyError(dk)
        entry = {
            "doc_key": dk,
            "student_ok": student_ok if isinstance(student_ok, bool) else None,
            "gold_ok": gold_ok if isinstance(gold_ok, bool) else None,
            "notes": str(notes or "").strip()[:500],
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }
        if entry["student_ok"] is None and entry["gold_ok"] is None and not entry["notes"]:
            self.reviews.pop(dk, None)
        else:
            self.reviews[dk] = entry
        self._write_atomic()
        return entry


def _paired_summary(
    judge_unlabeled: Sequence[float],
    judge_labeled: Sequence[float],
    human_labeled: Sequence[float],
    *,
    alpha: float,
    seed: int,
    labeled_weights: Sequence[float] | np.ndarray | None = None,
    unlabeled_weights: Sequence[float] | np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute primary ``bootstrap_t`` and secondary ``asymptotic`` PPI++ estimates cleanly."""
    boot = compute_ppi_comparison(
        judge_unlabeled,
        judge_labeled,
        human_labeled,
        alpha=alpha,
        power_tune=True,
        bootstrap_reps=1000,
        ci_method="bootstrap_t",
        seed=seed,
        labeled_weights=labeled_weights,
        unlabeled_weights=unlabeled_weights,
    )
    asym = compute_ppi_comparison(
        judge_unlabeled,
        judge_labeled,
        human_labeled,
        alpha=alpha,
        power_tune=True,
        ci_method="asymptotic",
        seed=seed,
        labeled_weights=labeled_weights,
        unlabeled_weights=unlabeled_weights,
    )
    return {
        "bootstrap_t": boot.to_dict(),
        "asymptotic": asym.to_dict(),
    }


def _stratified_ppi_bundle(
    pop_rows: Sequence[Mapping[str, Any]],
    reviewed_keys: Sequence[str],
    judge_by_key: Mapping[str, float],
    human_by_key: Mapping[str, float],
    *,
    alpha: float,
    seed: int,
    stratum_key: str = "primary_genre",
) -> dict[str, Any]:
    """Compute Horvitz-Thompson post-stratified PPI++ bundle over strata covered by ``reviewed_keys``."""
    stratum_by_key = {str(r["doc_key"]): _anchor_stratum(r, stratum_key) for r in pop_rows}
    pop_counts: dict[str, int] = defaultdict(int)
    for r in pop_rows:
        pop_counts[stratum_by_key[str(r["doc_key"])]] += 1

    lab_counts: dict[str, int] = defaultdict(int)
    for k in reviewed_keys:
        lab_counts[stratum_by_key[k]] += 1

    w_l_all = [pop_counts[stratum_by_key[k]] / float(lab_counts[stratum_by_key[k]]) for k in reviewed_keys]
    j_l_all = [float(judge_by_key[k]) for k in reviewed_keys]
    h_l_all = [float(human_by_key[k]) for k in reviewed_keys]

    reviewed_set = set(reviewed_keys)
    h_done = {s for s, n_l in lab_counts.items() if pop_counts[s] <= n_l}
    h_lu = {s for s, n_l in lab_counts.items() if pop_counts[s] > n_l}
    reviewed_lu = [k for k in reviewed_keys if stratum_by_key[k] in h_lu]
    unlabeled_lu = [
        str(r["doc_key"])
        for r in pop_rows
        if str(r["doc_key"]) not in reviewed_set and stratum_by_key[str(r["doc_key"])] in h_lu
    ]

    if not unlabeled_lu or len(reviewed_lu) < 2:
        return _paired_summary(
            [],
            j_l_all,
            h_l_all,
            alpha=alpha,
            seed=seed,
            labeled_weights=w_l_all,
        )

    unlab_counts: dict[str, int] = defaultdict(int)
    for k in unlabeled_lu:
        unlab_counts[stratum_by_key[k]] += 1

    w_l_lu = [pop_counts[stratum_by_key[k]] / float(lab_counts[stratum_by_key[k]]) for k in reviewed_lu]
    w_u_lu = [pop_counts[stratum_by_key[k]] / float(unlab_counts[stratum_by_key[k]]) for k in unlabeled_lu]
    bundle = _paired_summary(
        [float(judge_by_key[k]) for k in unlabeled_lu],
        [float(judge_by_key[k]) for k in reviewed_lu],
        [float(human_by_key[k]) for k in reviewed_lu],
        alpha=alpha,
        seed=seed,
        labeled_weights=w_l_lu,
        unlabeled_weights=w_u_lu,
    )

    if not h_done:
        return bundle

    n_done_pop = sum(pop_counts[s] for s in h_done)
    n_lu_pop = sum(pop_counts[s] for s in h_lu)
    n_cov_pop = n_done_pop + n_lu_pop
    if n_cov_pop <= 0:
        return bundle

    p_done = float(n_done_pop) / float(n_cov_pop)
    p_lu = 1.0 - p_done
    done_keys = [k for k in reviewed_keys if stratum_by_key[k] in h_done]
    y_done = float(np.mean([human_by_key[k] for k in done_keys])) if done_keys else 0.0

    w_arr = np.asarray(w_l_all, dtype=np.float64)
    w_arr = w_arr / float(np.sum(w_arr))
    f_n_all = float(np.sum(w_arr * np.asarray(j_l_all, dtype=np.float64)))
    y_n_all = float(np.sum(w_arr * np.asarray(h_l_all, dtype=np.float64)))
    bias_all = f_n_all - y_n_all
    exact_zero_var = bool(np.ptp(h_l_all) == 0.0 and np.array_equal(h_l_all, j_l_all))

    for method_key in ("bootstrap_t", "asymptotic"):
        d = dict(bundle[method_key])
        se_ppi = p_lu * float(d["se_ppi"])
        se_cls = p_lu * float(d["se_classical"])
        d["theta_ppi"] = p_done * y_done + p_lu * float(d["theta_ppi"])
        d["theta_classical"] = y_n_all
        d["theta_judge_labeled"] = f_n_all
        d["se_ppi"] = se_ppi
        d["se_classical"] = se_cls
        d["ci_low"] = p_done * y_done + p_lu * float(d["ci_low"])
        d["ci_high"] = p_done * y_done + p_lu * float(d["ci_high"])
        d["classical_ci_low"] = p_done * y_done + p_lu * float(d["classical_ci_low"])
        d["classical_ci_high"] = p_done * y_done + p_lu * float(d["classical_ci_high"])
        d["n_labeled"] = len(reviewed_keys)
        d["judge_bias_estimate"] = bias_all
        d["judge_misaligned"] = False if exact_zero_var else bool(d["judge_misaligned"])
        if se_ppi > 1e-15:
            d["n_effective_multiplier"] = (se_cls / se_ppi) ** 2
        elif se_cls <= 1e-15:
            d["n_effective_multiplier"] = 1.0
        else:
            d["n_effective_multiplier"] = None
        bundle[method_key] = d
    return bundle


def summarize_ppi_anchor(
    split_rows: Sequence[Mapping[str, Any]],
    predictions_by_key: Mapping[str, Mapping[str, Any]],
    anchor_doc_keys: Sequence[str],
    reviews_by_key: Mapping[str, Mapping[str, Any]],
    *,
    alpha: float = 0.05,
    seed: int = DEFAULT_ANCHOR_SEED,
) -> dict[str, Any]:
    """Compute live PPI++ estimates, 3-family gold accuracy, and 2x2 blind-spot matrix."""
    row_by_key = {str(r["doc_key"]): r for r in split_rows}
    anchor_set = list(dict.fromkeys(str(k) for k in anchor_doc_keys if str(k) in row_by_key))
    anchor_key_set = set(anchor_set)

    pred_rows_all = [row_by_key[k] for k in row_by_key if k in predictions_by_key]
    reviewed_student = [
        k
        for k in anchor_set
        if isinstance((reviews_by_key.get(k) or {}).get("student_ok"), bool) and k in predictions_by_key
    ]
    reviewed_gold = [
        k for k in anchor_set if isinstance((reviews_by_key.get(k) or {}).get("gold_ok"), bool)
    ]

    exact_ppi: dict[str, Any] | None = None
    genre_ppi: dict[str, Any] | None = None
    raw_student_exact_all: float | None = None
    raw_student_genre_all: float | None = None

    if pred_rows_all:
        scores_by_key = {
            str(r["doc_key"]): score_prediction_against_gold(r, predictions_by_key.get(str(r["doc_key"])))
            for r in pred_rows_all
        }
        raw_student_exact_all = float(
            np.mean([sc["exact_4tuple_match"] for sc in scores_by_key.values()])
        )
        raw_student_genre_all = float(
            np.mean([sc["genre_match"] for sc in scores_by_key.values()])
        )
        if len(reviewed_student) >= 2:
            h_student_by_key = {
                k: (1.0 if reviews_by_key[k]["student_ok"] else 0.0) for k in reviewed_student
            }
            exact_ppi = _stratified_ppi_bundle(
                pred_rows_all,
                reviewed_student,
                {k: float(scores_by_key[k]["exact_4tuple_match"]) for k in scores_by_key},
                h_student_by_key,
                alpha=alpha,
                seed=int(seed) + 1,
            )
            genre_ppi = _stratified_ppi_bundle(
                pred_rows_all,
                reviewed_student,
                {k: float(scores_by_key[k]["genre_match"]) for k in scores_by_key},
                h_student_by_key,
                alpha=alpha,
                seed=int(seed) + 2,
            )

    gold_ppi: dict[str, Any] | None = None
    raw_gold_3of3_all: float | None = None
    if split_rows:
        gold_3of3_by_key = {
            str(r["doc_key"]): (
                1.0 if len(_as_sequence_items(r.get("consensus_families"))) >= 3 else 0.0
            )
            for r in split_rows
        }
        raw_gold_3of3_all = float(np.mean(list(gold_3of3_by_key.values())))
        if len(reviewed_gold) >= 2:
            h_gold_by_key = {
                k: (1.0 if reviews_by_key[k]["gold_ok"] else 0.0) for k in reviewed_gold
            }
            gold_ppi = _stratified_ppi_bundle(
                split_rows,
                reviewed_gold,
                gold_3of3_by_key,
                h_gold_by_key,
                alpha=alpha,
                seed=int(seed) + 3,
            )

    both_ok = 0
    student_ok_gold_wrong = 0
    student_wrong_gold_ok = 0
    both_wrong = 0
    both_graded = 0
    for k in anchor_set:
        rev = reviews_by_key.get(k) or {}
        s_ok = rev.get("student_ok")
        g_ok = rev.get("gold_ok")
        if isinstance(s_ok, bool) and isinstance(g_ok, bool):
            both_graded += 1
            if s_ok and g_ok:
                both_ok += 1
            elif s_ok and not g_ok:
                student_ok_gold_wrong += 1
            elif (not s_ok) and g_ok:
                student_wrong_gold_ok += 1
            else:
                both_wrong += 1

    anchor_auto_diffs = 0
    for k in anchor_set:
        if k in row_by_key and k in predictions_by_key:
            if score_prediction_against_gold(row_by_key[k], predictions_by_key[k])["diff_fields"]:
                anchor_auto_diffs += 1

    return {
        "anchor_size": len(anchor_set),
        "anchor_in_split": len(anchor_key_set),
        "split_total": len(split_rows),
        "predictions_matched_count": len(pred_rows_all),
        "anchor_auto_diffs": anchor_auto_diffs,
        "reviewed_student_count": len(reviewed_student),
        "reviewed_gold_count": len(reviewed_gold),
        "reviewed_both_count": both_graded,
        "raw_student_exact_4tuple": raw_student_exact_all,
        "raw_student_primary_genre": raw_student_genre_all,
        "raw_gold_3of3_rate": raw_gold_3of3_all,
        "student_exact_4tuple_ppi": exact_ppi,
        "student_primary_genre_ppi": genre_ppi,
        "sealed_gold_ppi": gold_ppi,
        "matrix_2x2": {
            "both_ok": both_ok,
            "student_ok_gold_wrong": student_ok_gold_wrong,
            "student_wrong_gold_ok": student_wrong_gold_ok,
            "both_wrong": both_wrong,
            "total": both_graded,
        },
    }


__all__ = [
    "AnchorReviewStore",
    "DEFAULT_ANCHOR_SEED",
    "DEFAULT_ANCHOR_SIZE",
    "DEFAULT_ANCHOR_SPLIT",
    "PPIComparisonResult",
    "compute_ppi_comparison",
    "extract_4tuple",
    "sample_stratified_anchor",
    "score_prediction_against_gold",
    "summarize_ppi_anchor",
]

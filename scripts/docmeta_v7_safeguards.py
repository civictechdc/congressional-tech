#!/usr/bin/env python3
"""Standalone CLI for DocMeta V7 RLVR/SFT promotion gate and selective escalation routing."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parents[1]
_PKG_SRC = ROOT / "packages" / "congress_docmeta" / "src"
if _PKG_SRC.is_dir() and str(_PKG_SRC) not in sys.path:
    sys.path.insert(0, str(_PKG_SRC))

from congress_docmeta.v7.ppi_anchor import AnchorReviewStore, DEFAULT_ANCHOR_SPLIT  # noqa: E402
from congress_docmeta.v7.safeguards import (  # noqa: E402
    PromotionGateConfig,
    RoutingConfig,
    calibrate_routing_profile,
    evaluate_promotion_gate,
    route_predictions_for_escalation,
)

DEFAULT_ARCHIVE_ROOT = ROOT / ".cache/archive-release"
DEFAULT_PARQUET = DEFAULT_ARCHIVE_ROOT / "docmeta-v7-corpus/sealed/docmeta_v7_3.parquet"


def _load_gold_rows(parquet_path: Path, split: str) -> list[dict[str, Any]]:
    con = duckdb.connect()
    try:
        query = """
            SELECT
                doc_key,
                split,
                verdict,
                consensus_families,
                status,
                media_format,
                is_packet,
                primary_genre,
                specialist_family,
                verbatim_title,
                doc_date,
                rationale
            FROM read_parquet(?)
        """
        params: list[Any] = [str(parquet_path)]
        if split:
            query += " WHERE split = ?"
            params.append(split)
        query += " ORDER BY doc_key ASC"
        cur = con.execute(query, params)
        cols = [d[0] for d in cur.description]
        rows: list[dict[str, Any]] = []
        for raw in cur.fetchall():
            rec: dict[str, Any] = {}
            for col, val in zip(cols, raw):
                if isinstance(val, tuple):
                    rec[col] = list(val)
                else:
                    rec[col] = val
            rows.append(rec)
        return rows
    finally:
        con.close()


def _load_jsonl_by_key(path: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    with Path(path).open("r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            obj = json.loads(line)
            dk = obj.get("doc_key")
            if isinstance(dk, str) and dk:
                out[dk] = obj
    return out


def _discover_predictions(split: str) -> Path:
    pattern = f"docmeta-v7-student-*/eval/*/{split}_predictions.jsonl"
    candidates = [p for p in DEFAULT_ARCHIVE_ROOT.glob(pattern) if p.is_file() and p.stat().st_size > 0]
    if not candidates:
        raise FileNotFoundError(
            f"Could not find {pattern} under {DEFAULT_ARCHIVE_ROOT}; pass --predictions explicitly."
        )
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _write_text_atomic(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(payload)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    _write_text_atomic(
        path,
        json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
    )


def _write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    payload = "".join(
        json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows
    )
    _write_text_atomic(path, payload)


def _cmd_gate(args: argparse.Namespace) -> int:
    pred_path = Path(args.predictions) if args.predictions else _discover_predictions(args.split)
    gold_rows = _load_gold_rows(args.parquet, args.split)
    preds = _load_jsonl_by_key(pred_path)
    baseline = _load_jsonl_by_key(args.baseline_predictions) if args.baseline_predictions else None
    shadow = _load_jsonl_by_key(args.shadow_predictions) if args.shadow_predictions else None
    counterfactual = _load_jsonl_by_key(args.counterfactual_predictions) if args.counterfactual_predictions else None

    anchor_keys = None
    reviews = None
    anchor_mismatch = False
    if args.anchor_file is not None:
        if not args.anchor_file.exists():
            raise FileNotFoundError(f"Anchor file not found: {args.anchor_file}")
        store = AnchorReviewStore(args.anchor_file)
        anchor_keys = list(store.doc_keys)
        reviews = dict(store.reviews)
        anchor_mismatch = store.has_student_reviews() and not store.predictions_match(pred_path)

    cfg = PromotionGateConfig(
        max_schema_error_rate=args.max_schema_error_rate,
        max_raw_ungrounded_rate=args.max_ungrounded_rate,
        max_length_bloat_ratio=args.max_length_bloat_ratio,
        min_lambda=args.min_lambda,
        require_anchor_audit=args.require_anchor_audit,
    )
    report = evaluate_promotion_gate(
        gold_rows,
        preds,
        split=args.split,
        baseline_predictions_by_key=baseline,
        shadow_predictions_by_key=shadow,
        anchor_doc_keys=anchor_keys,
        reviews_by_key=reviews,
        anchor_predictions_mismatch=anchor_mismatch,
        counterfactual_by_key=counterfactual,
        config=cfg,
    )
    if args.out_json:
        _write_json(args.out_json, report.to_dict())

    m = report.metrics
    ctok = (report.length_profile.get("completion_tokens") or {})
    print(f"DocMeta V7 Promotion Gate: {report.verdict} (split={report.split})")
    print(f"  predictions: {pred_path} (matched={report.matched_predictions}/{report.total_gold_docs})")
    if m:
        print(
            f"  accuracy: exact_4tuple={m['exact_4tuple_match_rate']:.4f} | "
            f"primary_genre={m['primary_genre_match_rate']:.4f} | "
            f"schema_err={m['schema_error_rate']:.4f} ({m['schema_error_count']}) | "
            f"finish_len={m['finish_length_rate']:.4f} ({m['finish_length_count']}) | "
            f"raw_ungrounded={m['raw_ungrounded_doc_rate']:.4f} ({m['raw_ungrounded_doc_count']})"
        )
        print(
            f"  length: ctok p50={ctok.get('p50')} p95={ctok.get('p95')} | "
            f"genre_entropy_ratio={m['genre_entropy_ratio']:.4f} | "
            f"packet_excess={m['packet_rate_excess']:+.4f}"
        )
    if report.baseline_comparison:
        b = report.baseline_comparison
        print(
            f"  baseline ({b['overlap_docs']} shared): delta_exact={b['delta_exact_4tuple']:+.4f} | "
            f"p50_ratio={b['p50_completion_ratio']}x | p95_ratio={b['p95_completion_ratio']}x"
        )
    if report.blocking_failures:
        print("  BLOCKING FAILURES:")
        for item in report.blocking_failures:
            print(f"    - {item}")
    if report.warnings:
        print("  WARNINGS:")
        for item in report.warnings:
            print(f"    - {item}")
    return 0 if report.passed else 2


def _cmd_route(args: argparse.Namespace) -> int:
    pred_path = Path(args.predictions) if args.predictions else _discover_predictions(args.split)
    gold_rows = _load_gold_rows(args.parquet, args.split) if args.parquet.exists() else None
    preds = _load_jsonl_by_key(pred_path)
    if gold_rows:
        gold_keys = {str(r["doc_key"]) for r in gold_rows}
        split_preds = {dk: p for dk, p in preds.items() if dk in gold_keys}
        if split_preds:
            preds = split_preds
    shadow = _load_jsonl_by_key(args.shadow_predictions) if args.shadow_predictions else None

    cfg = RoutingConfig(
        target_escalation_rate=args.target_escalation_rate,
        include_gold_consensus=args.include_gold_consensus,
        hard_escalate_overrides_budget=args.hard_escalate_overrides_budget,
        use_calibrated_threshold=args.use_calibrated_threshold,
    )

    calibration = None
    if args.dev_predictions:
        if not args.parquet.exists():
            raise FileNotFoundError(f"Parquet required for dev calibration: {args.parquet}")
        dev_gold = _load_gold_rows(args.parquet, args.dev_split)
        dev_preds = _load_jsonl_by_key(args.dev_predictions)
        calibration = calibrate_routing_profile(
            dev_gold,
            dev_preds,
            shadow_predictions_by_key=shadow,
            target_escalation_rate=args.target_escalation_rate,
            max_kept_error_rate=args.max_kept_error_rate,
            config=cfg,
        )

    res = route_predictions_for_escalation(
        preds,
        gold_rows=gold_rows,
        shadow_predictions_by_key=shadow,
        calibration=calibration,
        config=cfg,
    )
    if calibration is not None:
        res["calibration"] = calibration

    if args.out_escalate_jsonl:
        _write_jsonl(args.out_escalate_jsonl, res["escalated"])
    if args.out_keep_jsonl:
        _write_jsonl(args.out_keep_jsonl, res["accepted"])
    if args.out_json:
        _write_json(args.out_json, res)

    s = res["summary"]
    print(f"DocMeta V7 Selective Escalation Router (split={args.split}, gold_consensus={cfg.include_gold_consensus})")
    print(f"  predictions: {pred_path}")
    print(
        f"  routed: escalated={s['escalated_count']}/{s['total_docs']} ({s['escalated_rate']:.1%}) | "
        f"fallback_model={s['fallback_model_count']} | human_queue={s['human_queue_count']} | "
        f"hard_triggers={s['hard_trigger_count']}"
    )
    if "full_accuracy" in s:
        print(
            f"  accuracy_impact: full={s['full_accuracy']:.4f} -> kept={s['kept_accuracy']:.4f} "
            f"({s['accuracy_lift_pp']:+.2f}pp) | esc_err_rate={s['escalated_error_rate']:.4f} | "
            f"error_capture={s['error_capture_rate']:.4f}"
        )
    if res.get("curve"):
        c = res["curve"]
        print(f"  risk_coverage: aurc={c['aurc']:.5f} | oracle={c['aurc_oracle']:.5f} | e_aurc={c['e_aurc']:.5f}")
    if calibration:
        print(
            f"  dev_calibration ({calibration['dev_docs']} docs): completion_p90={calibration['completion_p90']} | "
            f"base_err={calibration['base_error_rate']:.4f} | score_threshold={calibration['score_threshold']}"
        )
    print("  top_reasons:", json.dumps(res["reason_counts"]))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DocMeta V7 reward-hacking gate and selective uncertainty router.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gate = sub.add_parser("gate", help="Run RLVR/SFT pre-promotion audit gate on student predictions.")
    p_gate.add_argument("--parquet", type=Path, default=DEFAULT_PARQUET)
    p_gate.add_argument("--split", default=DEFAULT_ANCHOR_SPLIT)
    p_gate.add_argument("--predictions", type=Path, default=None)
    p_gate.add_argument("--baseline-predictions", type=Path, default=None)
    p_gate.add_argument("--shadow-predictions", type=Path, default=None)
    p_gate.add_argument("--counterfactual-predictions", type=Path, default=None)
    p_gate.add_argument("--anchor-file", type=Path, default=None)
    p_gate.add_argument("--require-anchor-audit", action="store_true")
    p_gate.add_argument("--max-schema-error-rate", type=float, default=0.0)
    p_gate.add_argument("--max-ungrounded-rate", type=float, default=0.03)
    p_gate.add_argument("--max-length-bloat-ratio", type=float, default=1.20)
    p_gate.add_argument("--min-lambda", type=float, default=0.30)
    p_gate.add_argument("--out-json", type=Path, default=None)
    p_gate.set_defaults(func=_cmd_gate)

    p_route = sub.add_parser("route", help="Score and route predictions for selective escalation.")
    p_route.add_argument("--parquet", type=Path, default=DEFAULT_PARQUET)
    p_route.add_argument("--split", default=DEFAULT_ANCHOR_SPLIT)
    p_route.add_argument("--predictions", type=Path, default=None)
    p_route.add_argument("--dev-predictions", type=Path, default=None)
    p_route.add_argument("--dev-split", default="dev_iter")
    p_route.add_argument("--shadow-predictions", type=Path, default=None)
    p_route.add_argument("--target-escalation-rate", type=float, default=0.10)
    p_route.add_argument("--max-kept-error-rate", type=float, default=None)
    p_route.add_argument("--include-gold-consensus", action="store_true")
    p_route.add_argument("--hard-escalate-overrides-budget", action="store_true")
    p_route.add_argument("--use-calibrated-threshold", action="store_true")
    p_route.add_argument("--out-escalate-jsonl", type=Path, default=None)
    p_route.add_argument("--out-keep-jsonl", type=Path, default=None)
    p_route.add_argument("--out-json", type=Path, default=None)
    p_route.set_defaults(func=_cmd_route)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

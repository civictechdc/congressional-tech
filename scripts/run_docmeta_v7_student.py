#!/usr/bin/env python3
"""CLI runner for DocMeta V7.3b Apple Silicon student baselines, R2 LoRA SFT, and eval (`ct-pqi5`).

Loaded standalone against `student_train.py` so MLX/fast-silicon runs never require Pydantic in
the `fast-silicon` venv, while `prepare` and `score` execute in `congressional-tech/.venv`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_ROOT = Path("/Users/mikewolfd/Work/congressional-tech/.cache/archive-release")
DEFAULT_WORK_ROOT = DEFAULT_CACHE_ROOT / "docmeta-v7-student-20261127"


def _load_student_train() -> Any:
    mod_path = REPO_ROOT / "packages" / "congress_docmeta" / "src" / "congress_docmeta" / "v7" / "student_train.py"
    spec = importlib.util.spec_from_file_location("docmeta_v7_student_train", mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _cmd_prepare(args: argparse.Namespace) -> int:
    from congress_docmeta.v7.models import CoreEnvelopeExtraction, SPECIALIST_MODELS, strict_json_schema
    from congress_docmeta.v7.student_data import (
        build_counterfactual_slug_dataset,
        build_sft_dataset,
        export_prepared_artifacts,
        load_v73_corpus_records,
    )

    cache_root = Path(args.cache_root)
    work_root = Path(args.work_root)
    prep_dir = work_root / "prepared"
    release_dir = cache_root / "published-releases" / args.release_id

    records, stats = load_v73_corpus_records(
        v73_parquet=cache_root / "docmeta-v7-corpus/sealed/docmeta_v7_3.parquet",
        candidate_paths=(
            cache_root / "docmeta-v7-corpus/candidates_v7_3.jsonl",
            cache_root / "docmeta-v7-corpus/topup_budget/candidates_budget_topup.jsonl",
        ),
        rescue_parquet=cache_root / "docmeta-v7-ocr-rescue/rescued_p15.parquet",
        release_dir=release_dir,
        verify_window_sha=True,
        validate_models=True,
    )
    sft_by_split, sft_summary = build_sft_dataset(
        records,
        seed=args.seed,
        context_dropout_rate=args.context_dropout,
        include_specialist=True,
    )
    written = export_prepared_artifacts(prep_dir, records, sft_by_split, stats=stats, sft_summary=sft_summary)
    schemas = {
        "core": strict_json_schema(CoreEnvelopeExtraction),
        "specialists": {k.value: strict_json_schema(m) for k, m in SPECIALIST_MODELS.items()},
    }
    schemas_path = prep_dir / "schemas.json"
    schemas_path.write_text(json.dumps(schemas, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    cf_prompts = build_counterfactual_slug_dataset(records, split="sealed_temporal_2026", per_genre=8, seed=args.seed)
    cf_path = prep_dir / "counterfactual_slug_sealed.jsonl"
    with cf_path.open("w", encoding="utf-8") as fh:
        for row in cf_prompts:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(
        json.dumps(
            {
                "stats": stats.__dict__,
                "sft_summary": sft_summary,
                "counterfactual_slug_count": len(cf_prompts),
                "schemas_path": str(schemas_path),
                "written": written,
            },
            indent=2,
        )
    )
    return 0


def _cmd_baseline_a4(args: argparse.Namespace) -> int:
    st = _load_student_train()
    work_root = Path(args.work_root)
    prep_dir = work_root / "prepared"
    out_dir = work_root / "baseline_a4"
    out_dir.mkdir(parents=True, exist_ok=True)

    schemas = json.loads((prep_dir / "schemas.json").read_text(encoding="utf-8"))
    train_rows = st.load_jsonl(prep_dir / "sft_train.jsonl")
    dev_rows = st.load_jsonl(prep_dir / "sft_dev_iter.jsonl")
    dev_sample = st.stratified_dev_sample(dev_rows, per_genre=args.per_genre, max_non_usable=args.max_non_usable)

    sample_meta_path = out_dir / "dev_sample.jsonl"
    with sample_meta_path.open("w", encoding="utf-8") as fh:
        for row in dev_sample:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    tier1_res = st.run_tfidf_512_encoder_probe(train_rows, dev_sample)
    print("TIER1_ENCODER_PROBE:", json.dumps(tier1_res))

    gemma_preds, gemma_stats = st.run_gemma4_baseline_batch(
        dev_sample,
        core_schema=schemas["core"],
        max_tokens=args.max_tokens,
        batch_size=args.gemma_batch_size,
        out_jsonl=out_dir / "gemma4_e2b_dev_sample.jsonl",
        check_preflight=not args.skip_preflight,
    )
    print("GEMMA4_E2B_ZERO_SHOT:", json.dumps(gemma_stats))

    qwen_preds, qwen_stats = st.run_qwen3_inference_batch(
        dev_sample,
        core_schema=schemas["core"],
        lora_adapter=None,
        max_tokens=args.max_tokens,
        batch_size=args.qwen_batch_size,
        chunk_size=len(dev_sample),
        out_jsonl=out_dir / "qwen35_4b_zeroshot_dev_sample.jsonl",
        check_preflight=not args.skip_preflight,
    )
    print("QWEN35_4B_ZERO_SHOT:", json.dumps(qwen_stats))

    summary = {
        "dev_sample_count": len(dev_sample),
        "tier1_encoder_probe": tier1_res,
        "gemma4_e2b_zeroshot": gemma_stats,
        "qwen35_4b_zeroshot": qwen_stats,
        "gemma4_count": len(gemma_preds),
        "qwen35_count": len(qwen_preds),
    }
    (out_dir / "baseline_a4_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0


def _resolve_train_hparams(args: argparse.Namespace) -> dict[str, Any]:
    overrides = None
    boundary_targets = None
    exclude_single_qfr = False
    interleave_buckets = False
    if args.focus_round3_boundaries:
        overrides = {
            "witness_biography": 280,
            "truth_in_testimony": 260,
            "qfr_correspondence": 260,
            "external_submission_or_comment": 280,
            "oversight_or_committee_letter": 260,
            "hearing_transcript": 260,
        }
        boundary_targets = {
            "sjq_nominee_questionnaire": 80,
            "multi_genre_packet": 140,
            "qfr_single_doc": 120,
            "for_the_record_external": 60,
            "business_meeting_transcript": 45,
            "web_page_format": 120,
        }
        exclude_single_qfr = True
        interleave_buckets = True
    elif args.focus_hard_genres:
        overrides = {
            "witness_biography": 380,
            "truth_in_testimony": 320,
            "external_submission_or_comment": 380,
            "oversight_or_committee_letter": 320,
            "committee_or_agency_report": 320,
        }

    warm_r3 = bool(args.focus_round3_boundaries and args.init_adapter)
    resolved_lr = float(args.lr) if args.lr is not None else (2.5e-5 if warm_r3 else 1.5e-4)
    resolved_warmup = (
        float(args.warmup_ratio) if args.warmup_ratio is not None else (0.15 if warm_r3 else 0.06)
    )
    resolved_max_prompt_tokens = (
        int(args.max_prompt_tokens)
        if args.max_prompt_tokens is not None
        else (2048 if args.focus_round3_boundaries else 1536)
    )
    return {
        "overrides": overrides,
        "boundary_targets": boundary_targets,
        "exclude_single_qfr": exclude_single_qfr,
        "interleave_buckets": interleave_buckets,
        "lr": resolved_lr,
        "warmup_ratio": resolved_warmup,
        "max_prompt_tokens": resolved_max_prompt_tokens,
    }


def _cmd_train(args: argparse.Namespace) -> int:
    st = _load_student_train()
    work_root = Path(args.work_root)
    prep_dir = work_root / "prepared"
    adapter_dir = Path(args.out_dir) if args.out_dir else (work_root / "adapters" / args.run_name)

    train_rows = st.load_jsonl(prep_dir / "sft_train.jsonl")
    hp = _resolve_train_hparams(args)
    sched_preview = st.build_genre_balanced_sft_schedule(
        train_rows,
        seed=args.seed,
        target_per_genre=args.target_per_genre,
        max_per_genre=args.max_per_genre,
        non_usable_target_each=args.non_usable_target_each,
        include_specialist_ratio=args.include_specialist_ratio,
        bucket_target_overrides=hp["overrides"],
        boundary_upsample_targets=hp["boundary_targets"],
        exclude_single_genre_qfr_packets=hp["exclude_single_qfr"],
        interleave_buckets=hp["interleave_buckets"],
    )
    boundary_counts: dict[str, int] = {}
    for row in sched_preview:
        for tag in st._classify_round3_boundary_tags(row):
            boundary_counts[tag] = boundary_counts.get(tag, 0) + 1
    print(
        "SCHEDULE_PREVIEW:",
        json.dumps(
            {
                "scheduled_samples": len(sched_preview),
                "boundary_counts": dict(sorted(boundary_counts.items())),
                "exclude_single_genre_qfr_packets": hp["exclude_single_qfr"],
                "interleave_buckets": hp["interleave_buckets"],
                "resolved_lr": hp["lr"],
                "resolved_warmup_ratio": hp["warmup_ratio"],
                "resolved_max_prompt_tokens": hp["max_prompt_tokens"],
            }
        ),
        flush=True,
    )
    cfg = st.LoRATrainConfig(
        model_dir=args.model_dir,
        rank=args.rank,
        lora_alpha=args.lora_alpha,
        lora_start_layer=args.lora_start_layer,
        max_prompt_tokens=hp["max_prompt_tokens"],
        epochs=args.epochs,
        max_steps=args.max_steps,
        grad_accum_steps=args.grad_accum_steps,
        lr=hp["lr"],
        warmup_ratio=hp["warmup_ratio"],
        target_per_genre=args.target_per_genre,
        max_per_genre=args.max_per_genre,
        non_usable_target_each=args.non_usable_target_each,
        include_specialist_ratio=args.include_specialist_ratio,
        bucket_target_overrides=hp["overrides"],
        boundary_upsample_targets=hp["boundary_targets"],
        exclude_single_genre_qfr_packets=hp["exclude_single_qfr"],
        interleave_buckets=hp["interleave_buckets"],
        init_adapter=args.init_adapter,
        seed=args.seed,
        log_every=args.log_every,
        save_every=args.save_every,
    )
    summary = st.train_qwen3_student_lora(
        train_rows,
        adapter_dir,
        cfg,
        check_preflight=not args.skip_preflight,
    )
    print("TRAIN_COMPLETE:", json.dumps({k: v for k, v in summary.items() if k != "history"}, indent=2))
    return 0


def _canonical_split_name(prep_dir: Path, raw_split: str) -> str:
    if raw_split == "dev" and not (prep_dir / "sft_dev.jsonl").is_file() and (prep_dir / "sft_dev_iter.jsonl").is_file():
        return "dev_iter"
    return raw_split


def _cmd_eval(args: argparse.Namespace) -> int:
    st = _load_student_train()
    work_root = Path(args.work_root)
    prep_dir = work_root / "prepared"
    eval_dir = work_root / "eval" / args.run_name
    eval_dir.mkdir(parents=True, exist_ok=True)
    split_name = _canonical_split_name(prep_dir, args.split)

    schemas = json.loads((prep_dir / "schemas.json").read_text(encoding="utf-8"))
    split_file = prep_dir / f"sft_{split_name}.jsonl"
    examples = [ex for ex in st.load_jsonl(split_file) if ex.get("task") == "stage1_core"]
    if args.stratified_per_genre > 0:
        examples = st.stratified_dev_sample(
            examples,
            per_genre=args.stratified_per_genre,
            max_non_usable=args.max_non_usable,
        )
    elif args.limit > 0:
        examples = examples[: args.limit]

    preds, stats = st.run_qwen3_inference_batch(
        examples,
        core_schema=schemas["core"],
        lora_adapter=args.lora_adapter,
        model_dir=args.model_dir,
        max_tokens=args.max_tokens,
        batch_size=args.batch_size,
        chunk_size=args.chunk_size,
        rolling=bool(args.rolling),
        out_jsonl=eval_dir / f"{split_name}_predictions.jsonl",
        check_preflight=not args.skip_preflight,
    )
    print("EVAL_PRED_STATS:", json.dumps(stats, indent=2))

    cf_stats: dict[str, Any] | None = None
    if args.run_counterfactual:
        cf_examples = st.load_jsonl(prep_dir / "counterfactual_slug_sealed.jsonl")
        if args.stratified_per_genre > 0 or args.limit > 0:
            selected_keys = {str(e["doc_key"]) for e in examples}
            matched_cf = [e for e in cf_examples if str(e["doc_key"]) in selected_keys]
            if matched_cf:
                cf_examples = matched_cf
            elif args.limit > 0 and args.limit < len(cf_examples):
                cf_examples = cf_examples[: args.limit]
        _, cf_stats = st.run_qwen3_inference_batch(
            cf_examples,
            core_schema=schemas["core"],
            lora_adapter=args.lora_adapter,
            model_dir=args.model_dir,
            max_tokens=args.max_tokens,
            batch_size=args.batch_size,
            chunk_size=args.chunk_size,
            rolling=bool(args.rolling),
            out_jsonl=eval_dir / "counterfactual_predictions.jsonl",
            check_preflight=not args.skip_preflight,
        )
        print("COUNTERFACTUAL_STATS:", json.dumps(cf_stats, indent=2))

    (eval_dir / "inference_stats.json").write_text(
        json.dumps({"main": stats, "counterfactual": cf_stats, "count": len(preds)}, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


def _cmd_score(args: argparse.Namespace) -> int:
    from congress_docmeta.v7.student_eval import evaluate_student_predictions

    work_root = Path(args.work_root)
    prep_dir = work_root / "prepared"
    eval_dir = work_root / "eval" / args.run_name
    split_name = _canonical_split_name(prep_dir, args.split)

    gold_records = [json.loads(line) for line in (prep_dir / "corpus_prepared.jsonl").open("r", encoding="utf-8") if line.strip()]
    pred_path = Path(args.pred_jsonl) if args.pred_jsonl else (eval_dir / f"{split_name}_predictions.jsonl")
    preds = [json.loads(line) for line in pred_path.open("r", encoding="utf-8") if line.strip()]
    preds_by_key = {str(r["doc_key"]): r for r in preds}

    cf_path = Path(args.cf_jsonl) if args.cf_jsonl else (eval_dir / "counterfactual_predictions.jsonl")
    cf_by_key = None
    if cf_path.is_file():
        cf_rows = [json.loads(line) for line in cf_path.open("r", encoding="utf-8") if line.strip()]
        cf_by_key = {str(r["doc_key"]): r for r in cf_rows}

    if args.subset_only:
        gold_records = [r for r in gold_records if str(r["doc_key"]) in preds_by_key]

    inf_stats_path = eval_dir / "inference_stats.json"
    wall_sec = None
    peak_gb = None
    if inf_stats_path.is_file():
        inf = json.loads(inf_stats_path.read_text(encoding="utf-8")).get("main") or {}
        wall_sec = inf.get("wall_sec")
        peak_gb = inf.get("peak_mem_gb")

    report = evaluate_student_predictions(
        gold_records,
        preds_by_key,
        split=split_name,
        counterfactual_perturbed_by_key=cf_by_key,
        repair_spans=True,
        total_wall_sec=wall_sec,
        peak_mem_gb=peak_gb,
    )
    out_report = Path(args.out_report) if args.out_report else (eval_dir / f"score_{split_name}.json")
    out_report.parent.mkdir(parents=True, exist_ok=True)
    out_report.write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="DocMeta V7.3b Apple Silicon student pipeline (`ct-pqi5`).")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Prepare unified 9K + ct-o7ew corpus, SFT splits, schemas, and counterfactual traps.")
    p_prep.add_argument("--cache-root", default=str(DEFAULT_CACHE_ROOT))
    p_prep.add_argument("--work-root", default=str(DEFAULT_WORK_ROOT))
    p_prep.add_argument("--release-id", default="453351a3a57bdd28031a43de218832f5cd8b89c30048bc04354aaba37b337c47")
    p_prep.add_argument("--context-dropout", type=float, default=0.50)
    p_prep.add_argument("--seed", type=int, default=20261127)
    p_prep.set_defaults(func=_cmd_prepare)

    p_base = sub.add_parser("baseline-a4", help="Run Owner Decision A4 comparison on stratified dev_iter sample.")
    p_base.add_argument("--work-root", default=str(DEFAULT_WORK_ROOT))
    p_base.add_argument("--per-genre", type=int, default=4)
    p_base.add_argument("--max-non-usable", type=int, default=4)
    p_base.add_argument("--max-tokens", type=int, default=512)
    p_base.add_argument("--gemma-batch-size", type=int, default=4)
    p_base.add_argument("--qwen-batch-size", type=int, default=8)
    p_base.add_argument("--skip-preflight", action="store_true")
    p_base.set_defaults(func=_cmd_baseline_a4)

    p_tr = sub.add_parser("train", help="Train Qwen3.5-4B R2 LoRA student on balanced V7.3a.1 SFT data.")
    p_tr.add_argument("--work-root", default=str(DEFAULT_WORK_ROOT))
    p_tr.add_argument("--run-name", default="qwen35_4b_r2_sft")
    p_tr.add_argument("--out-dir", default=None)
    p_tr.add_argument("--model-dir", default="4b")
    p_tr.add_argument("--rank", type=int, default=16)
    p_tr.add_argument("--lora-alpha", type=float, default=32.0)
    p_tr.add_argument("--lora-start-layer", type=int, default=16)
    p_tr.add_argument("--max-prompt-tokens", type=int, default=None)
    p_tr.add_argument("--epochs", type=int, default=1)
    p_tr.add_argument("--max-steps", type=int, default=0)
    p_tr.add_argument("--grad-accum-steps", type=int, default=8)
    p_tr.add_argument("--lr", type=float, default=None)
    p_tr.add_argument("--warmup-ratio", type=float, default=None)
    p_tr.add_argument("--target-per-genre", type=int, default=220)
    p_tr.add_argument("--max-per-genre", type=int, default=280)
    p_tr.add_argument("--non-usable-target-each", type=int, default=24)
    p_tr.add_argument("--include-specialist-ratio", type=float, default=0.0)
    p_tr.add_argument("--init-adapter", default=None)
    p_tr.add_argument("--focus-hard-genres", action="store_true")
    p_tr.add_argument("--focus-round3-boundaries", action="store_true")
    p_tr.add_argument("--seed", type=int, default=20261127)
    p_tr.add_argument("--log-every", type=int, default=10)
    p_tr.add_argument("--save-every", type=int, default=100)
    p_tr.add_argument("--skip-preflight", action="store_true")
    p_tr.set_defaults(func=_cmd_train)

    p_ev = sub.add_parser("eval", help="Run batched FastQwen3Engine inference on dev_iter or sealed_temporal_2026.")
    p_ev.add_argument("--work-root", default=str(DEFAULT_WORK_ROOT))
    p_ev.add_argument("--run-name", default="qwen35_4b_r2_sft")
    p_ev.add_argument("--split", default="sealed_temporal_2026")
    p_ev.add_argument("--lora-adapter", default=None)
    p_ev.add_argument("--model-dir", default="4b")
    p_ev.add_argument("--max-tokens", type=int, default=1024)
    p_ev.add_argument("--batch-size", type=int, default=8)
    p_ev.add_argument("--chunk-size", type=int, default=64)
    p_ev.add_argument("--rolling", action="store_true")
    p_ev.add_argument("--stratified-per-genre", type=int, default=0)
    p_ev.add_argument("--max-non-usable", type=int, default=4)
    p_ev.add_argument("--limit", type=int, default=0)
    p_ev.add_argument("--run-counterfactual", action="store_true")
    p_ev.add_argument("--skip-preflight", action="store_true")
    p_ev.set_defaults(func=_cmd_eval)

    p_sc = sub.add_parser("score", help="Programmatically score predictions JSONL using student_eval.")
    p_sc.add_argument("--work-root", default=str(DEFAULT_WORK_ROOT))
    p_sc.add_argument("--run-name", default="qwen35_4b_r2_sft")
    p_sc.add_argument("--split", default="sealed_temporal_2026")
    p_sc.add_argument("--pred-jsonl", default=None)
    p_sc.add_argument("--cf-jsonl", default=None)
    p_sc.add_argument("--out-report", default=None)
    p_sc.add_argument("--subset-only", action="store_true")
    p_sc.set_defaults(func=_cmd_score)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

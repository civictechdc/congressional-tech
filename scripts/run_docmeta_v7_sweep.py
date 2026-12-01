#!/usr/bin/env python3
"""CPU-only resumable CLI for DocMeta V7.3b archive sweep & sidecar emission (`ct-hbj1`).

Subcommands:
    plan     Stream windows + join `details` + report deduplication & checkpoint plan
    run      Execute resumable SHA-256 deduplicated inference (or --dry-run)
    assemble Assemble validated `docmeta_v7.parquet` + Croissant + DCAT-3 manifests
    validate Validate sidecar schema/keys and Croissant/DCAT-3 checksum parity
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

from congress_docmeta.v7.sweep import (
    DEFAULT_BASE_URL,
    DEFAULT_DATASET_VERSION,
    DEFAULT_MACRO_BATCH_SIZE,
    DEFAULT_MAX_TOKENS,
    assemble_from_sweep_dir,
    plan_sweep,
    run_sweep,
    validate_sweep_outputs,
)


def _add_source_args(parser: argparse.ArgumentParser, *, required_sources: bool) -> None:
    parser.add_argument("--body-text-root", type=Path, required=required_sources, default=None)
    parser.add_argument("--detail-parquet", type=Path, required=required_sources, default=None)
    parser.add_argument("--details-parquet", type=Path, default=None)
    parser.add_argument("--ocr-rescue-parquet", type=Path, default=None)
    parser.add_argument("--handoff", type=Path, default=None)
    parser.add_argument("--list-parquet", type=Path, default=None)
    parser.add_argument("--links-parquet", type=Path, default=None)
    parser.add_argument("--sources-parquet", type=Path, default=None)
    parser.add_argument("--meetings-parquet", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--preextract-non-usable", action="store_true")
    parser.add_argument("--omit-null-saved-body", action="store_true")
    parser.add_argument("--no-require-pointer", action="store_true")
    parser.add_argument("--verify-file-sha256", action="store_true")
    parser.add_argument("--no-verify-row-hashes", action="store_true")


def _add_assembly_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", type=str, default=DEFAULT_BASE_URL)
    parser.add_argument("--version", type=str, default=DEFAULT_DATASET_VERSION)
    parser.add_argument("--date-published", type=str, default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DocMeta V7.3b resumable sweep & sidecar emitter (ct-hbj1).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Validate inputs, join details, and report deduplication plan.")
    _add_source_args(p_plan, required_sources=True)
    p_plan.add_argument("--out-dir", type=Path, default=None)
    p_plan.add_argument("--run-name", type=str, default="qwen35_4b_r2_sft")
    p_plan.add_argument("--resume", action="store_true")

    p_run = sub.add_parser("run", help="Run resumable SHA-256 deduplicated archive sweep.")
    _add_source_args(p_run, required_sources=True)
    p_run.add_argument("--out-dir", type=Path, required=True)
    p_run.add_argument("--run-name", type=str, default="qwen35_4b_r2_sft")
    p_run.add_argument("--lora-adapter", type=Path, default=None)
    p_run.add_argument("--model-dir", type=str, default="4b")
    p_run.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    p_run.add_argument("--batch-size", type=int, default=8)
    p_run.add_argument("--chunk-size", type=int, default=64)
    p_run.add_argument("--macro-batch-size", type=int, default=DEFAULT_MACRO_BATCH_SIZE)
    p_run.add_argument("--rolling", action="store_true")
    p_run.add_argument("--quarantine-decode-failures", action="store_true")
    p_run.add_argument("--resume", action="store_true")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--skip-preflight", action="store_true")
    p_run.add_argument("--assemble", action="store_true")
    _add_assembly_args(p_run)

    p_asm = sub.add_parser("assemble", help="Assemble validated docmeta_v7.parquet + Croissant + DCAT-3.")
    _add_source_args(p_asm, required_sources=False)
    p_asm.add_argument("--out-dir", type=Path, required=True)
    p_asm.add_argument("--run-name", type=str, default="qwen35_4b_r2_sft")
    _add_assembly_args(p_asm)

    p_val = sub.add_parser("validate", help="Validate emitted docmeta_v7.parquet, Croissant, and DCAT-3.")
    p_val.add_argument("--out-dir", type=Path, required=True)
    p_val.add_argument("--parquet", type=Path, default=None)
    p_val.add_argument("--croissant", type=Path, default=None)
    p_val.add_argument("--dcat3", type=Path, default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            res = plan_sweep(
                body_text_root=args.body_text_root,
                detail_parquet=args.detail_parquet,
                details_parquet=args.details_parquet,
                ocr_rescue_parquet=args.ocr_rescue_parquet,
                handoff=args.handoff,
                list_parquet=args.list_parquet,
                links_parquet=args.links_parquet,
                sources_parquet=args.sources_parquet,
                meetings_parquet=args.meetings_parquet,
                out_dir=args.out_dir if args.resume or args.out_dir is not None else None,
                limit=args.limit,
                preextract_non_usable=args.preextract_non_usable,
                omit_null_saved_body=args.omit_null_saved_body,
                require_pointer=not args.no_require_pointer,
                verify_file_sha256=args.verify_file_sha256,
                verify_row_hashes=not args.no_verify_row_hashes,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.command == "run":
            res = run_sweep(
                body_text_root=args.body_text_root,
                detail_parquet=args.detail_parquet,
                details_parquet=args.details_parquet,
                ocr_rescue_parquet=args.ocr_rescue_parquet,
                handoff=args.handoff,
                list_parquet=args.list_parquet,
                links_parquet=args.links_parquet,
                sources_parquet=args.sources_parquet,
                meetings_parquet=args.meetings_parquet,
                lora_adapter=args.lora_adapter,
                run_name=args.run_name,
                out_dir=args.out_dir,
                model_dir=args.model_dir,
                max_tokens=args.max_tokens,
                batch_size=args.batch_size,
                chunk_size=args.chunk_size,
                macro_batch_size=args.macro_batch_size,
                rolling=bool(args.rolling),
                limit=args.limit,
                resume=args.resume,
                dry_run=args.dry_run,
                preextract_non_usable=args.preextract_non_usable,
                omit_null_saved_body=args.omit_null_saved_body,
                quarantine_decode_failures=args.quarantine_decode_failures,
                check_preflight=not args.skip_preflight,
                require_pointer=not args.no_require_pointer,
                verify_file_sha256=args.verify_file_sha256,
                verify_row_hashes=not args.no_verify_row_hashes,
            )
            if args.assemble and not args.dry_run:
                asm_res = assemble_from_sweep_dir(
                    args.out_dir,
                    run_name=args.run_name,
                    base_url=args.base_url,
                    version=args.version,
                    date_published=args.date_published,
                    omit_null_saved_body=args.omit_null_saved_body,
                )
                res = {"run": res, "assemble": asm_res}
            print(json.dumps(res, indent=2))
            return 0

        if args.command == "assemble":
            res = assemble_from_sweep_dir(
                args.out_dir,
                body_text_root=args.body_text_root,
                detail_parquet=args.detail_parquet,
                details_parquet=args.details_parquet,
                ocr_rescue_parquet=args.ocr_rescue_parquet,
                handoff=args.handoff,
                list_parquet=args.list_parquet,
                links_parquet=args.links_parquet,
                sources_parquet=args.sources_parquet,
                meetings_parquet=args.meetings_parquet,
                limit=args.limit,
                run_name=args.run_name,
                base_url=args.base_url,
                version=args.version,
                date_published=args.date_published,
                preextract_non_usable=args.preextract_non_usable,
                omit_null_saved_body=args.omit_null_saved_body,
                require_pointer=not args.no_require_pointer,
                verify_file_sha256=args.verify_file_sha256,
                verify_row_hashes=not args.no_verify_row_hashes,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.command == "validate":
            res = validate_sweep_outputs(
                args.out_dir,
                parquet_path=args.parquet,
                croissant_path=args.croissant,
                dcat3_path=args.dcat3,
            )
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1

        parser.error(f"Unknown command: {args.command}")
        return 2
    except (ValueError, KeyError, FileNotFoundError, FileExistsError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

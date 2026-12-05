"""C4: run the model families over frozen inputs through the V7 factory's cached runners.

    .venv/bin/python -m congress_docmeta.witness_claims.run --split heldout --prompt v1 --families claude

Every completion lands in the slice's `SixTupleCache` (content address: input text, schema, model, prompt,
slice); a rerun reads the cache and never re-calls the model. Outputs one JSON line per (document, family).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pyarrow.parquet as pq

from congress_docmeta.v7.factory.cache import SixTupleCache, discover_main_checkout_root
from congress_docmeta.v7.factory.runners import RunnerConfig, run_family_with_cache

from . import SLICE_DIRNAME
from .schema import OUTPUT_SCHEMA, PROMPTS, SCHEMA_VERSION

MODELS = {"claude": ("claude-opus-5-5", "medium"), "codex": ("gpt-6.2-sol", "medium")}


def slice_dir() -> Path:
    return discover_main_checkout_root() / ".cache" / "archive-release" / SLICE_DIRNAME


def load_inputs(base: Path) -> tuple[list[dict], dict[str, dict]]:
    selection = json.loads((base / "inputs" / "selection.json").read_text())
    texts = {r["body_sha"]: r for r in pq.read_table(base / "inputs" / "texts.parquet").to_pylist()}
    return selection, texts


def config() -> RunnerConfig:
    return RunnerConfig(
        claude_model=MODELS["claude"][0], claude_effort=MODELS["claude"][1],
        codex_model=MODELS["codex"][0], codex_reasoning_effort=MODELS["codex"][1],
        timeout_s=300.0, max_parse_retries=1, stripped_prefix=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", action="append", required=True, help="trial, heldout or plant (repeatable)")
    ap.add_argument("--prompt", default="v1", choices=sorted(PROMPTS))
    ap.add_argument("--families", default="claude,codex")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--stop-after-failures", type=int, default=8)
    args = ap.parse_args()

    base = slice_dir()
    selection, texts = load_inputs(base)
    docs = [s for s in selection if s["split"] in args.split][: args.limit]
    families = [f for f in args.families.split(",") if f]
    cfg = config()
    out_path = base / "runs" / f"completions-{args.prompt}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cache = SixTupleCache(base / "runs" / "cache.sqlite")
    prompt_head = PROMPTS[args.prompt]
    failures = 0
    t0 = time.time()

    def one(doc: dict, family: str) -> dict:
        text = texts[doc["body_sha"]]["text"]
        res = run_family_with_cache(
            family=family, input_text=text, prompt_text=prompt_head + text, schema=OUTPUT_SCHEMA,
            codebook_version=SCHEMA_VERSION, cache=cache, config=cfg, slice_spec=f"witness-claims-{args.prompt}",
            stage="witness_claims",
        )
        return {"body_sha": doc["body_sha"], "link_key": doc["link_key"], "split": doc["split"],
                "family": family, "model_id": res.model_id, "prompt": args.prompt, "cache_hit": res.cache_hit,
                "ok": res.ok, "error": res.error, "latency_ms": res.latency_ms, "parsed": res.parsed,
                "cache_key": res.cache_key.digest()}

    done = 0
    with out_path.open("a") as out, ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(one, d, f) for d in docs for f in families]
        for fut in as_completed(futures):
            row = fut.result()
            out.write(json.dumps(row, sort_keys=True) + "\n")
            out.flush()
            done += 1
            if not row["ok"]:
                failures += 1
                print(f"FAIL {row['family']} {row['link_key']}: {str(row['error'])[:300]}", flush=True)
                if failures >= args.stop_after_failures:
                    print("stopping: too many failures", flush=True)
                    for f in futures:
                        f.cancel()
                    break
            if done % 10 == 0:
                print(f"{done}/{len(futures)} {time.time() - t0:.0f}s", flush=True)
    print(json.dumps({"done": done, "failures": failures, "seconds": round(time.time() - t0)}), flush=True)
    sys.exit(1 if failures >= args.stop_after_failures else 0)


if __name__ == "__main__":
    main()

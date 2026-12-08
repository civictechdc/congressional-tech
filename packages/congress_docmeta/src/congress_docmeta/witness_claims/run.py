"""C4: run Gemini (via `agy_cli`) and optional Codex over witness documents via V7 cached runners.

    .venv/bin/python -m congress_docmeta.witness_claims.run --split trial --prompt v3 --families gemini

Model policy (STRICT):
- NEVER uses Claude Opus (`claude-opus-5-5` or any Opus variant).
- Primary arm: `family="gemini"` (`gemini-4-neon-high`, configurable to `gemini-4-neon-xhigh`)
  through `v7/factory/runners.py`'s `agy_cli` runner.
- Optional 2-family cross-check: `family="codex"` (`gpt-6.2-sol`, medium effort).

Privacy & packet hygiene:
- Bundled `>=10`-page PDFs are sliced deterministically via `packet.slice_packet()`.
- Input text is NOT pre-scrubbed before extraction/verification so internal entity resolution
  preserves full disambiguation signals (keyed internal-only sidecar via `pii.extract_internal_dedupe_signals`);
  raw caches are stamped `internal_evidence_only`, and PII scrubbing + the 0% document-level leak
  gate are enforced strictly at the public output boundary (`verify.py` / `claims.py`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import pyarrow.parquet as pq

from congress_docmeta.v7.factory.cache import SixTupleCache, discover_main_checkout_root
from congress_docmeta.v7.factory.runners import RunnerConfig, run_family_with_cache

from . import SLICE_DIRNAME
from .acroform import AcroFormReport, augment_text_with_acroform
from .packet import PacketWindow, slice_packet
from .pii import CACHE_AUDIENCE
from .schema import DEFAULT_PROMPT, OUTPUT_SCHEMA, PROMPTS, SCHEMA_VERSION, SYSTEM_PROMPT_JSON

DEFAULT_GEMINI_MODEL = "gemini-4-neon-high"
ALLOWED_GEMINI_MODELS: tuple[str, ...] = ("gemini-4-neon-high", "gemini-4-neon-xhigh")
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
DEFAULT_CODEX_EFFORT = "medium"

MODELS: dict[str, tuple[str, str | None]] = {
    "gemini": (DEFAULT_GEMINI_MODEL, None),
    "codex": (DEFAULT_CODEX_MODEL, DEFAULT_CODEX_EFFORT),
}
DEFAULT_FAMILIES = "gemini"


def validate_model_policy(
    families: Sequence[str],
    *,
    gemini_model: str = DEFAULT_GEMINI_MODEL,
) -> None:
    """Hard policy guard: reject Claude / Opus models and unknown families."""
    if "opus" in gemini_model.lower() or "claude" in gemini_model.lower():
        raise ValueError(f"Model policy violation: forbidden model {gemini_model!r}")
    if gemini_model not in ALLOWED_GEMINI_MODELS:
        raise ValueError(
            f"Unsupported gemini_model {gemini_model!r}; expected one of {ALLOWED_GEMINI_MODELS}"
        )
    for fam in families:
        low = fam.strip().lower()
        if "claude" in low or "opus" in low:
            raise ValueError(f"Model policy violation: family {fam!r} is forbidden (never use Claude Opus)")
        if low not in MODELS:
            raise ValueError(f"Unsupported family {fam!r}; expected subset of {tuple(MODELS)}")


def slice_dir() -> Path:
    return discover_main_checkout_root() / ".cache" / "archive-release" / SLICE_DIRNAME


def load_inputs(base: Path) -> tuple[list[dict], dict[str, dict]]:
    selection = json.loads((base / "inputs" / "selection.json").read_text())
    texts = {r["body_sha"]: r for r in pq.read_table(base / "inputs" / "texts.parquet").to_pylist()}
    return selection, texts


def config(
    *,
    gemini_model: str = DEFAULT_GEMINI_MODEL,
    stripped_prefix: bool = True,
    timeout_s: float = 300.0,
) -> RunnerConfig:
    """Build RunnerConfig wired to `agy_cli` (`gemini-4-neon-high`/`xhigh`) + optional `codex`."""
    validate_model_policy(tuple(MODELS), gemini_model=gemini_model)
    return RunnerConfig(
        gemini_model=gemini_model,
        codex_model=MODELS["codex"][0],
        codex_reasoning_effort=MODELS["codex"][1],
        timeout_s=timeout_s,
        max_parse_retries=1,
        stripped_prefix=stripped_prefix,
        system_prompt=SYSTEM_PROMPT_JSON if stripped_prefix else None,
    )


@dataclass(frozen=True)
class PreparedDocument:
    """Unmodified (non-prescrubbed) document text ready for internal extraction & exact-byte verification."""

    text: str
    page_offsets: list[int]
    ocr_pages: list[int]
    text_sha256: str
    raw_text_sha256: str
    packet: PacketWindow
    acroform_augmented: bool


def prepare_document(
    raw_text: str,
    page_offsets: Sequence[int],
    ocr_pages: Sequence[int],
    *,
    kind: str,
    acroform: AcroFormReport | None = None,
    rendered_acroform_block: str | None = None,
) -> PreparedDocument:
    """Apply bounded `>=10pp` packet slicing + AcroForm augmentation WITHOUT pre-scrubbing input text."""
    raw_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    pkt = slice_packet(raw_text, page_offsets, ocr_pages, kind=kind)
    aug_text, aug_offsets, augmented = augment_text_with_acroform(
        pkt.text,
        pkt.page_offsets,
        acroform,
        rendered_block=rendered_acroform_block,
    )
    aug_sha = hashlib.sha256(aug_text.encode("utf-8")).hexdigest()
    return PreparedDocument(
        text=aug_text,
        page_offsets=aug_offsets,
        ocr_pages=pkt.ocr_pages,
        text_sha256=aug_sha,
        raw_text_sha256=raw_sha,
        packet=pkt,
        acroform_augmented=augmented,
    )


def extract_usage_metrics(raw_text: str | None) -> dict[str, Any]:
    """Parse optional token/duration metrics from an `agy` CLI JSON envelope."""
    if not raw_text:
        return {}
    try:
        obj = json.loads(raw_text.strip())
    except Exception:
        return {}
    if not isinstance(obj, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(obj.get("duration_seconds"), (int, float)):
        out["duration_seconds"] = float(obj["duration_seconds"])
    if isinstance(obj.get("usage"), dict):
        out["usage"] = dict(obj["usage"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=Path, default=None, help="Override slice dir (default: archive slice_dir)")
    ap.add_argument("--split", action="append", required=True, help="trial, heldout, plant, or canary (repeatable)")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT, choices=sorted(PROMPTS))
    ap.add_argument("--families", default=DEFAULT_FAMILIES, help="Comma-separated: gemini, codex (no Opus)")
    ap.add_argument("--gemini-model", default=DEFAULT_GEMINI_MODEL, choices=ALLOWED_GEMINI_MODELS)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--stop-after-failures", type=int, default=8)
    args = ap.parse_args()

    families = [f.strip() for f in args.families.split(",") if f.strip()]
    validate_model_policy(families, gemini_model=args.gemini_model)

    base = args.base if args.base is not None else slice_dir()
    selection, texts = load_inputs(base)
    docs = [s for s in selection if s["split"] in args.split][: args.limit]
    cfg = config(gemini_model=args.gemini_model)
    out_path = base / "runs" / f"completions-{args.prompt}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cache = SixTupleCache(base / "runs" / "cache.sqlite")
    prompt_head = PROMPTS[args.prompt]
    failures = 0
    t0 = time.time()

    def one(doc: dict, family: str) -> dict:
        trow = texts[doc["body_sha"]]
        prep = prepare_document(
            trow["text"],
            list(trow["page_offsets"]),
            list(trow["ocr_pages"]),
            kind=doc["kind"],
        )
        res = run_family_with_cache(
            family=family,
            input_text=prep.text,
            prompt_text=prompt_head + prep.text,
            schema=OUTPUT_SCHEMA,
            codebook_version=SCHEMA_VERSION,
            cache=cache,
            config=cfg,
            slice_spec=f"witness-claims-{args.prompt}",
            stage="witness_claims",
        )
        usage_meta = extract_usage_metrics(res.raw_text)
        return {
            "audience": CACHE_AUDIENCE,
            "input_prescrubbed": False,
            "windowed": prep.packet.windowed,
            "selected_original_pages": prep.packet.selected_original_pages,
            "prepared_text_sha256": prep.text_sha256,
            "raw_text_sha256": prep.raw_text_sha256,
            "body_sha": doc["body_sha"],
            "link_key": doc["link_key"],
            "split": doc["split"],
            "family": family,
            "model_id": res.model_id,
            "prompt": args.prompt,
            "cache_hit": res.cache_hit,
            "ok": res.ok,
            "error": res.error,
            "latency_ms": res.latency_ms,
            "parsed": res.parsed,
            "cache_key": res.cache_key.digest(),
            **usage_meta,
        }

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

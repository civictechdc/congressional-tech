"""Recall reference for AC4(d): a blind reading of every role a biography states, by a separate prompt.

The plan wanted a third family; agy (Gemini) needs an interactive Google login on this Mac (2026-12-04), so
the reference is Codex at high effort with a role-listing prompt: independent of the primary (Claude) arm
and of the cue arm, not of the Codex extraction arm, whose recall against it is reported as such.

    .venv/bin/python -m congress_docmeta.witness_claims.gold --split trial

Neither arm sees it. Each listed organisation must occur in the text (casefolded, NFKC,
whitespace collapsed) to count; recall for an arm is the share of those roles the arm covers.
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from congress_docmeta.v7.factory.cache import SixTupleCache
from congress_docmeta.v7.factory.runners import RunnerConfig, run_family_with_cache

from .cues import cue_roles
from .run import load_inputs, slice_dir
from .verify import fold

GOLD_MODEL = ("gpt-6.2-sol", "high")
GOLD_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["subject", "roles"],
    "properties": {
        "subject": {"type": ["string", "null"]},
        "roles": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["organization", "title"],
            "properties": {"organization": {"type": "string"}, "title": {"type": ["string", "null"]}}}},
    },
}
GOLD_PROMPT = """Read this witness biography. Name the person it is about (subject), then list every job, \
office, appointment, military assignment and board or advisory seat the text says that person holds or held \
(roles). For each give the organization copied exactly as written in the text and the title as written (or \
null). Include past and current roles. Exclude organizations that are only cited, written about, funded, \
clients, or schools attended. Use only the text.

TEXT:
"""
STOP = {"the", "of", "and", "for", "on", "in", "at", "to", "a", "an", "u", "s", "us", "inc", "llc"}


def words(x: str) -> set[str]:
    return {w for w in re.sub(r"[^a-z0-9]+", " ", fold(re.sub(r"\([^)]*\)", " ", x or ""))).split() if w not in STOP}


def same_org(a: str, b: str) -> bool:
    x, y = words(a), words(b)
    if not x or not y:
        return False
    inter = len(x & y)
    return inter == min(len(x), len(y)) or inter / len(x | y) >= 0.5


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="trial")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    base = slice_dir()
    selection, texts = load_inputs(base)
    docs = [s for s in selection if s["split"] == args.split and s["kind"] == "bio"]
    cfg = RunnerConfig(codex_model=GOLD_MODEL[0], codex_reasoning_effort=GOLD_MODEL[1], timeout_s=300.0,
                       max_parse_retries=1, stripped_prefix=True)
    cache = SixTupleCache(base / "runs" / "cache.sqlite")
    out = base / "gold" / f"{args.split}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    def one(doc):
        text = texts[doc["body_sha"]]["text"]
        res = run_family_with_cache(family="codex", input_text=text, prompt_text=GOLD_PROMPT + text,
                                    schema=GOLD_SCHEMA, codebook_version="witness-claims-gold@1", cache=cache,
                                    config=cfg, slice_spec="witness-claims-gold", stage="gold")
        roles = []
        if res.ok:
            ft = fold(text)
            roles = [r | {"in_text": bool(r.get("organization")) and fold(r["organization"]) in ft}
                     for r in res.parsed.get("roles", [])]
        cues = cue_roles(text)
        return {"body_sha": doc["body_sha"], "ok": res.ok, "error": res.error, "model_id": res.model_id,
                "subject": res.parsed.get("subject") if res.ok else None, "roles": roles, "cue_roles": cues}

    with out.open("w") as fh, ThreadPoolExecutor(max_workers=args.workers) as pool:
        for fut in as_completed([pool.submit(one, d) for d in docs]):
            row = fut.result()
            fh.write(json.dumps(row, sort_keys=True) + "\n")
            if not row["ok"]:
                print("FAIL", row["body_sha"][:16], str(row["error"])[:200], flush=True)
    print("done", out, flush=True)


if __name__ == "__main__":
    main()

"""Turn cached completions into verified claim rows (one per proposed claim) plus per-document subject rows.

    .venv/bin/python -m congress_docmeta.witness_claims.claims --prompt v2

Reads `runs/completions-<prompt>.jsonl` (the last row per (body, family) wins; all come from the cache) and
writes `runs/<prompt>/claims.parquet` and `runs/<prompt>/subjects.parquet`. Every row keeps the quote, its
UTF-8 byte span, whether the span is on an OCR page, and why the verifier rejected it if it did.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from . import PDF_TEXT_VERSION
from .run import MODELS, load_inputs, slice_dir
from .schema import PROMPTS, SCHEMA_VERSION
from .verify import VERIFIER_VERSION, Doc, verify_payload


def prompt_sha(prompt: str) -> str:
    return hashlib.sha256(PROMPTS[prompt].encode()).hexdigest()


def extractor_id(prompt: str, family: str) -> str:
    return f"witness-claims/{SCHEMA_VERSION}@{prompt_sha(prompt)[:12]}:{MODELS[family][0]}"


def build(prompt: str, base: Path) -> tuple[pa.Table, pa.Table]:
    selection, texts = load_inputs(base)
    meta = {s["body_sha"]: s for s in selection}
    latest: dict[tuple[str, str], dict] = {}
    for line in (base / "runs" / f"completions-{prompt}.jsonl").read_text().splitlines():
        row = json.loads(line)
        latest[(row["body_sha"], row["family"])] = row
    claims, subjects = [], []
    for (body, family), row in sorted(latest.items()):
        t = texts[body]
        doc = Doc(t["text"], list(t["page_offsets"]), list(t["ocr_pages"]))
        m = meta[body]
        common = {"body_sha": body, "link_key": m["link_key"], "kind": m["kind"], "split": m["split"],
                  "family": family, "extractor": extractor_id(prompt, family), "verifier": VERIFIER_VERSION,
                  "parser": "pdf_text", "parser_version": PDF_TEXT_VERSION, "text_sha256": t["text_sha256"]}
        if not row["ok"]:
            subjects.append(common | {"subject_index": -1, "quote": None, "start_byte": None, "end_byte": None,
                                      "grounded": False, "error": f"completion_failed: {row['error']}",
                                      "document_type": None, "n_subjects": 0})
            continue
        v = verify_payload(row["parsed"], doc, kind=m["kind"])
        for s in v["subjects"] or [None]:
            loc = s and s["loc"]
            subjects.append(common | {
                "subject_index": s["index"] if s else -1, "quote": s and s["quote"],
                "start_byte": loc and loc.start, "end_byte": loc and loc.end,
                "verbatim": loc and t["text"][loc.char_start:loc.char_end], "grounded": bool(loc),
                "error": s["error"] if s else "no_subject", "document_type": v["document_type"],
                "n_subjects": len(v["subjects"])})
        for c in v["claims"]:
            loc, raw = c["loc"], c["claim"]
            claims.append(common | {
                "claim_index": c["index"], "type": raw.get("type"), "subject_index": raw.get("subject_index"),
                "organization": raw.get("organization"), "title": raw.get("title"), "field": raw.get("field"),
                "start_year": raw.get("start_year"), "end_year": raw.get("end_year"), "year": raw.get("year"),
                "current": raw.get("current"), "value": raw.get("value"), "degree_level": c["degree_level"],
                "evidence_quote": raw.get("evidence_quote"),
                "start_byte": loc and loc.start, "end_byte": loc and loc.end,
                "verbatim": loc and t["text"][loc.char_start:loc.char_end],
                "on_ocr_page": bool(loc and loc.on_ocr_page), "ocr_repaired": bool(loc and loc.ocr_repaired),
                "verified": c["verified"], "reasons": c["reasons"]})
    return pa.Table.from_pylist(claims), pa.Table.from_pylist(subjects)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default="v1")
    args = ap.parse_args()
    base = slice_dir()
    claims, subjects = build(args.prompt, base)
    out = base / "runs" / args.prompt
    out.mkdir(parents=True, exist_ok=True)
    pq.write_table(claims, out / "claims.parquet")
    pq.write_table(subjects, out / "subjects.parquet")
    c = claims.to_pylist()
    for fam in sorted({r["family"] for r in c}):
        rs = [r for r in c if r["family"] == fam]
        reasons: dict[str, int] = {}
        for r in rs:
            for x in r["reasons"]:
                reasons[x] = reasons.get(x, 0) + 1
        print(fam, "claims", len(rs), "verified", sum(r["verified"] for r in rs), reasons)


if __name__ == "__main__":
    main()

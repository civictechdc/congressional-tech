"""AC4(a) pre-read: a blind reader judges each sampled accepted claim against the text around its bytes.

    .venv/bin/python -m congress_docmeta.witness_claims.read

The reader (Codex at high effort, a different prompt and task from extraction) sees the document text and
the claim, never the witness row or filename, and answers correct / wrong / unclear with a reason. This is
the author's machine pre-read; the plan's reader "other than the author" confirms it (qualification/
read-sheet.jsonl is the sheet).
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed

from congress_docmeta.v7.factory.cache import SixTupleCache
from congress_docmeta.v7.factory.runners import RunnerConfig, run_family_with_cache

from .run import load_inputs, slice_dir

READ_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdict", "reason"],
    "properties": {"verdict": {"type": "string", "enum": ["correct", "wrong", "unclear"]},
                   "reason": {"type": "string"}},
}
READ_PROMPT = """You check one fact extracted from an archived congressional witness document (a biography or \
a Truth-in-Testimony form; OCR errors possible). The document is about the person named as SUBJECT. Answer \
"correct" only if the text states this fact about the subject: right organisation, title, years, current/past \
status and degree as given (null fields are simply not claimed). Answer "wrong" if any given value is not what \
the text says about the subject (another person's role, an organisation only cited or written about, a \
wrong current/past status, a wrong year). Answer "unclear" if the text does not let you decide. Give a short reason.

SUBJECT: {subject}
CLAIM TYPE: {type}
CLAIM: {claim}
EVIDENCE EXCERPT (bytes {span}): {evidence}

DOCUMENT TEXT:
{text}
"""


def main() -> None:
    base = slice_dir()
    _, texts = load_inputs(base)
    sheet = [json.loads(l) for l in (base / "qualification" / "read-sheet.jsonl").read_text().splitlines()]
    cfg = RunnerConfig(codex_model="gpt-6.2-sol", codex_reasoning_effort="high", timeout_s=300.0,
                       max_parse_retries=1, stripped_prefix=True)
    cache = SixTupleCache(base / "runs" / "cache.sqlite")

    def one(r):
        text = texts[r["body_sha"]]["text"]
        prompt = READ_PROMPT.format(subject=r["subject"], type=r["type"], claim=json.dumps(r["claim"]),
                                    span=r["span"], evidence=r["evidence"], text=text)
        res = run_family_with_cache(family="codex", input_text=text, prompt_text=prompt, schema=READ_SCHEMA,
                                    codebook_version="witness-claims-read@1", cache=cache, config=cfg,
                                    slice_spec="witness-claims-read", stage="read")
        return {"claim_id": r["claim_id"], "on_ocr_page": r["on_ocr_page"], "ok": res.ok, "error": res.error,
                **(res.parsed or {})}

    out = base / "qualification" / "pre-read.jsonl"
    rows = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for fut in as_completed([pool.submit(one, r) for r in sheet]):
            rows.append(fut.result())
    rows.sort(key=lambda r: r["claim_id"])
    out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    from collections import Counter
    print(Counter((r.get("verdict"), r["on_ocr_page"]) for r in rows), sum(not r["ok"] for r in rows), "failed")


if __name__ == "__main__":
    main()

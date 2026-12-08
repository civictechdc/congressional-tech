"""Turn cached completions into verified, PII-audited claim and subject Parquet tables.

    .venv/bin/python -m congress_docmeta.witness_claims.claims --prompt v3

Reads `runs/completions-<prompt>.jsonl` (the last row per (body, family) wins; all come from the cache)
and writes `runs/<prompt>/claims.parquet` and `runs/<prompt>/subjects.parquet`. Every row preserves the
verbatim quote + UTF-8 byte span while also emitting clean normalized join columns (`normalized_value`,
`normalized_organization`, `parent_body`, `date_scope`, Rule XI grant/foreign-payment fields, and TTF
`signature_date`). Runs the Layer 3 document-level (0% page-leak) PII gate before writing outputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from . import PDF_TEXT_VERSION
from .pii import CACHE_AUDIENCE, audit_emitted_records, export_public_records
from .run import MODELS, load_inputs, prepare_document, slice_dir
from .schema import DEFAULT_PROMPT, PROMPTS, SCHEMA_VERSION
from .verify import VERIFIER_VERSION, Doc, verify_payload


def prompt_sha(prompt: str) -> str:
    return hashlib.sha256(PROMPTS[prompt].encode()).hexdigest()


def extractor_id(prompt: str, family: str, model_id: str | None = None) -> str:
    resolved = model_id or (MODELS[family][0] if family in MODELS else family)
    return f"witness-claims/{SCHEMA_VERSION}@{prompt_sha(prompt)[:12]}:{resolved}"


def build(prompt: str, base: Path, *, enforce_zero_pii_leak: bool = True) -> tuple[pa.Table, pa.Table]:
    selection, texts = load_inputs(base)
    meta = {s["body_sha"]: s for s in selection}
    latest: dict[tuple[str, str], dict] = {}
    for line in (base / "runs" / f"completions-{prompt}.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        latest[(row["body_sha"], row["family"])] = row
    claims, subjects = [], []
    for (body, family), row in sorted(latest.items()):
        t = texts[body]
        m = meta[body]
        # Replay against the exact prepared (windowed + AcroForm-augmented, un-prescrubbed) text
        if row.get("windowed") or row.get("prepared_text_sha256"):
            prep = prepare_document(t["text"], list(t["page_offsets"]), list(t["ocr_pages"]), kind=m["kind"])
            doc_text, doc_offsets, doc_ocr, doc_sha = prep.text, prep.page_offsets, prep.ocr_pages, prep.text_sha256
            expected_sha = row.get("prepared_text_sha256")
            if expected_sha and doc_sha != expected_sha:
                raise ValueError(
                    f"Prepared text SHA mismatch for {body[:12]} ({family}): "
                    f"expected {expected_sha[:12]}, got {doc_sha[:12]}"
                )
        else:
            doc_text, doc_offsets, doc_ocr, doc_sha = t["text"], list(t["page_offsets"]), list(t["ocr_pages"]), t["text_sha256"]

        doc = Doc(doc_text, doc_offsets, doc_ocr)
        common = {
            "audience": CACHE_AUDIENCE,
            "body_sha": body,
            "link_key": m["link_key"],
            "kind": m["kind"],
            "split": m["split"],
            "family": family,
            "extractor": extractor_id(prompt, family, row.get("model_id")),
            "verifier": VERIFIER_VERSION,
            "parser": "pdf_text",
            "parser_version": PDF_TEXT_VERSION,
            "text_sha256": doc_sha,
        }
        if not row["ok"]:
            subjects.append(
                common
                | {
                    "subject_index": -1,
                    "quote": None,
                    "start_byte": None,
                    "end_byte": None,
                    "verbatim": None,
                    "grounded": False,
                    "error": f"completion_failed: {row['error']}",
                    "document_type": None,
                    "signature_date": None,
                    "signature_date_iso": None,
                    "signature_date_grounded": False,
                    "n_subjects": 0,
                }
            )
            continue

        v = verify_payload(row["parsed"], doc, kind=m["kind"])
        sig = v["signature_date"]
        for s in v["subjects"] or [None]:
            loc = s and s["loc"]
            subjects.append(
                common
                | {
                    "subject_index": s["index"] if s else -1,
                    "quote": s and s["quote"],
                    "start_byte": loc and loc.start,
                    "end_byte": loc and loc.end,
                    "verbatim": loc and doc_text[loc.char_start : loc.char_end],
                    "grounded": bool(loc),
                    "error": s["error"] if s else "no_subject",
                    "document_type": v["document_type"],
                    "signature_date": sig["quote"] if sig["grounded"] else None,
                    "signature_date_iso": sig["iso"] if sig["grounded"] else None,
                    "signature_date_grounded": bool(sig["grounded"]),
                    "n_subjects": len(v["subjects"]),
                }
            )
        for c in v["claims"]:
            loc, raw = c["loc"], c["claim"]
            claims.append(
                common
                | {
                    "claim_index": c["index"],
                    "type": raw.get("type"),
                    "subject_index": raw.get("subject_index"),
                    "organization": raw.get("organization"),
                    "parent_body": raw.get("parent_body"),
                    "title": raw.get("title"),
                    "field": raw.get("field"),
                    "start_year": raw.get("start_year"),
                    "end_year": raw.get("end_year"),
                    "year": raw.get("year"),
                    "date_scope": c["date_scope"],
                    "current": raw.get("current"),
                    "value": raw.get("value"),
                    "normalized_value": c["normalized_value"],
                    "normalized_organization": c["normalized_organization"],
                    "normalized_parent_body": c["normalized_parent_body"],
                    "normalized_title": c["normalized_title"],
                    "normalized_field": c["normalized_field"],
                    "recipient_entity": raw.get("recipient_entity"),
                    "foreign_entity": raw.get("foreign_entity"),
                    "amount_raw": raw.get("amount_raw"),
                    "amount_usd": c["amount_usd"],
                    "fiscal_years": raw.get("fiscal_years"),
                    "grant_or_contract_type": raw.get("grant_or_contract_type"),
                    "signature_date": sig["quote"] if sig["grounded"] else None,
                    "signature_date_iso": sig["iso"] if sig["grounded"] else None,
                    "degree_level": c["degree_level"],
                    "evidence_quote": raw.get("evidence_quote"),
                    "start_byte": loc and loc.start,
                    "end_byte": loc and loc.end,
                    "verbatim": loc and doc_text[loc.char_start : loc.char_end],
                    "on_ocr_page": bool(loc and loc.on_ocr_page),
                    "ocr_repaired": bool(loc and loc.ocr_repaired),
                    "verified": c["verified"],
                    "reasons": c["reasons"],
                }
            )

    if enforce_zero_pii_leak:
        # Public output boundary: scrub any residual PII on emitted strings & enforce 0% document-level leak gate.
        verified_claims = [c for c in claims if c["verified"]]
        grounded_subjects = [s for s in subjects if s["grounded"]]
        c_audit = audit_emitted_records(verified_claims)
        s_audit = audit_emitted_records(grounded_subjects)
        if not c_audit["passed"] or not s_audit["passed"]:
            raise ValueError(
                f"Document-level 0% PII leak gate FAILED: claims={c_audit['leaks_by_kind']}, "
                f"subjects={s_audit['leaks_by_kind']}"
            )

    return pa.Table.from_pylist(claims), pa.Table.from_pylist(subjects)


def build_public_export(claims_table: pa.Table, subjects_table: pa.Table) -> tuple[pa.Table, pa.Table, dict]:
    """Scrub verified claims & grounded subjects at the public output boundary and verify 0% PII leakage."""
    v_claims = [r for r in claims_table.to_pylist() if r.get("verified")]
    g_subjects = [r for r in subjects_table.to_pylist() if r.get("grounded")]
    pub_claims, c_audit = export_public_records(v_claims)
    pub_subjects, s_audit = export_public_records(g_subjects)
    for r in pub_claims:
        r["audience"] = "public"
    for r in pub_subjects:
        r["audience"] = "public"
    return (
        pa.Table.from_pylist(pub_claims) if pub_claims else claims_table.slice(0, 0),
        pa.Table.from_pylist(pub_subjects) if pub_subjects else subjects_table.slice(0, 0),
        {"claims_audit": c_audit, "subjects_audit": s_audit, "passed": c_audit["passed"] and s_audit["passed"]},
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=Path, default=None)
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    args = ap.parse_args()
    base = args.base if args.base is not None else slice_dir()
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

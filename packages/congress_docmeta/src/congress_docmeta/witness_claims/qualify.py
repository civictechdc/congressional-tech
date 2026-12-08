"""C7: qualification ledger (ct-kt2o shape) and the internal claims bundle, from the engine's dispositions.

    .venv/bin/python -m congress_docmeta.witness_claims.qualify --prompt v2

Reads runs/<prompt>/claims.parquet, subjects.parquet and attach/<prompt>-<family>/*.json for both families;
writes bundle/ (claims.parquet, committee_asserted.parquet, RECEIPTS.json), qualification/
(witness-claims-qualification.json, read-sheet.jsonl) under the slice directory. Nothing here decides an
attachment; it counts, samples and replays what attach.sql decided.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from . import PDF_TEXT_VERSION, RELEASE_ID
from .claims import extractor_id, prompt_sha
from .cues import cue_roles
from .gold import same_org, words
from .run import MODELS, load_inputs, prepare_document, slice_dir
from .verify import VERIFIER_VERSION, fold

CTKT2O_ACCEPTED = ("byu", "va", "nfib", "pielke_jr", "shelanski_114", "zeldin_2025", "zeldin_2026")
READ_SEED = "ct-8pbz-read-100"
BUNDLE_COLUMNS = (
    "claim_id", "body_sha", "link_key", "parser", "parser_version", "text_sha256", "kind", "trust_class",
    "subject_quote", "subject_start_byte", "subject_end_byte", "type", "organization", "parent_body", "title", "field",
    "start_year", "end_year", "year", "date_scope", "current", "value", "normalized_value", "recipient_entity",
    "foreign_entity", "amount_raw", "amount_usd", "fiscal_years", "grant_or_contract_type", "signature_date_iso",
    "degree_level", "evidence_quote", "start_byte", "end_byte", "on_ocr_page", "ocr_repaired", "extractor", "verifier",
    "witness_key", "linked_key", "occasion", "record_sha", "source_locator", "as_of", "disposition", "reason",
    "codex_agrees")


def sha_file(p: Path) -> str:
    with p.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def load_family(base: Path, prompt: str, family: str):
    work = base / "attach" / f"{prompt}-{family}"
    disp = json.loads((work / "dispositions.json").read_text())
    cdisp = json.loads((work / "claim_dispositions.json").read_text())
    return disp, cdisp


def pre_read(qdir: Path, sampled: set[str]) -> dict | None:
    """Counts from read.py's blind pre-read, only if it covers exactly the current sheet."""
    path = qdir / "pre-read.jsonl"
    if not path.exists():
        return None
    rows = [json.loads(l) for l in path.read_text().splitlines()]
    if {r["claim_id"] for r in rows} != sampled:
        return {"stale": True}
    return {"reader": "Codex gpt-6.2-sol high, blind to witness rows (read.py); confirmation by a reviewer "
                      "other than the author pending",
            "verdicts": dict(Counter(r.get("verdict") for r in rows)),
            "verdicts_on_ocr_pages": dict(Counter(r.get("verdict") for r in rows if r["on_ocr_page"])),
            "not_correct": [r for r in rows if r.get("verdict") != "correct"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default="v3")
    ap.add_argument("--primary-family", default="gemini", choices=sorted(MODELS))
    args = ap.parse_args()
    primary = args.primary_family
    base = slice_dir()
    selection, texts = load_inputs(base)
    meta = {s["body_sha"]: s for s in selection}
    claims = pq.read_table(base / "runs" / args.prompt / "claims.parquet").to_pylist()
    subjects = pq.read_table(base / "runs" / args.prompt / "subjects.parquet").to_pylist()
    by_claim = {(c["family"], c["body_sha"], c["claim_index"]): c for c in claims}
    subj = {(s["family"], s["body_sha"], s["subject_index"]): s for s in subjects if s["grounded"]}
    active_families = [f for f in MODELS if (base / "attach" / f"{args.prompt}-{f}" / "dispositions.json").exists()]
    fam_disp = {f: load_family(base, args.prompt, f) for f in active_families}

    # Cross-family agreement: a primary-arm claim is matched by a verified Codex claim of the same type on the
    # same body whose evidence span overlaps it or whose organisation agrees.
    codex_v = defaultdict(list)
    for c in claims:
        if c["family"] == "codex" and c["verified"]:
            codex_v[(c["body_sha"], c["type"])].append(c)

    def agrees(c):
        for o in codex_v[(c["body_sha"], c["type"])]:
            if c["start_byte"] is not None and o["start_byte"] < c["end_byte"] and c["start_byte"] < o["end_byte"]:
                return True
            if c["organization"] and o["organization"] and same_org(c["organization"], o["organization"]):
                return True
        return False

    disp, cdisp = fam_disp[primary]
    disp_by_link = {d["link_id"]: d for d in disp}
    rows = []
    for cd in cdisp:
        d = disp_by_link[cd["link_id"]]
        if d["control_id"]:
            continue
        c = by_claim[(primary, cd["body_sha"], cd["claim_index"])]
        s = subj.get((primary, c["body_sha"], c["subject_index"]))
        rows.append({
            "claim_id": hashlib.sha256(f"{cd['link_id']}|{c['claim_index']}|{c['extractor']}".encode()).hexdigest()[:16],
            "body_sha": c["body_sha"], "link_key": c["link_key"], "parser": c["parser"],
            "parser_version": c["parser_version"], "text_sha256": c["text_sha256"], "kind": c["kind"],
            "trust_class": "ttf_signed" if c["kind"] == "ttf" else "self_bio",
            "subject_quote": s and s["verbatim"], "subject_start_byte": s and s["start_byte"],
            "subject_end_byte": s and s["end_byte"],
            **{k: c.get(k) for k in ("type", "organization", "parent_body", "title", "field", "start_year", "end_year",
                                     "year", "date_scope", "current", "value", "normalized_value", "recipient_entity",
                                     "foreign_entity", "amount_raw", "amount_usd", "fiscal_years",
                                     "grant_or_contract_type", "signature_date_iso", "degree_level", "evidence_quote",
                                     "start_byte", "end_byte", "on_ocr_page", "ocr_repaired", "extractor", "verifier")},
            "witness_key": d["witness_key"], "linked_key": d["linked_key"], "occasion": d["occasion"],
            "record_sha": d["record_sha"], "source_locator": d["source_locator"],
            "as_of": c.get("signature_date_iso") if c["kind"] == "ttf" and c.get("signature_date_iso") else d["as_of"],
            "disposition": cd["disposition"], "reason": cd["reason"], "codex_agrees": agrees(c),
            "_split": meta[c["body_sha"]]["split"], "_plant": meta[c["body_sha"]].get("plant"),
        })
    accepted = [r for r in rows if r["disposition"] == "accepted_at_appearance"]

    # Replay: every accepted span from text_sha256 + byte offsets (replaying prepared/windowed texts identically).
    replay_fail = []
    for r in accepted:
        t = texts[r["body_sha"]]
        if r["text_sha256"] == t["text_sha256"]:
            replay_text = t["text"]
            expected_sha = t["text_sha256"]
        else:
            prep = prepare_document(t["text"], list(t["page_offsets"]), list(t["ocr_pages"]), kind=r["kind"])
            replay_text = prep.text
            expected_sha = prep.text_sha256
        data = replay_text.encode()
        ok = hashlib.sha256(data).hexdigest() == r["text_sha256"] == expected_sha
        ok = ok and fold(data[r["start_byte"]:r["end_byte"]].decode()) == fold(r["evidence_quote"]) or (
            ok and r["ocr_repaired"])
        if r["subject_start_byte"] is not None:
            ok = ok and data[r["subject_start_byte"]:r["subject_end_byte"]].decode() == r["subject_quote"]
        if not ok:
            replay_fail.append(r["claim_id"])

    # Controls: every planted wrong link must not be accepted, in both families.
    controls = []
    for fam, (dlist, _) in fam_disp.items():
        for d in dlist:
            if d["control_id"]:
                controls.append({"family": fam, "id": d["control_id"], "proposed": d["control_reason"],
                                 "witness_key": d["witness_key"], "body_sha": d["body_sha"],
                                 "outcome": d["disposition"], "reason": d["reason"],
                                 "passed": d["disposition"] != "accepted_at_appearance"})
    ledger = json.loads((base.parent / "long-tail-20261120/senate-id/ct-kt2o-qualification.json").read_text())
    regression = {}
    for fam, (dlist, cdl) in fam_disp.items():
        out = {}
        for case in (*CTKT2O_ACCEPTED, "hall"):
            c = ledger["cases"][case]
            body, wk = c["body_text"]["body_sha"], c["appearance"]["witness_key"]
            d = [x for x in dlist if x["body_sha"] == body and x["linked_key"] == wk and not x["control_id"]]
            disp_ = d[0]["disposition"] if d else "missing"
            hit = []
            if case != "hall":
                p = c["passage"]
                for cd in cdl:
                    if cd["body_sha"] == body and cd["disposition"] == "accepted_at_appearance" and not cd["control_id"]:
                        k = by_claim[(fam, body, cd["claim_index"])]
                        if k["start_byte"] < p["end_byte"] and p["start_byte"] < k["end_byte"]:
                            hit.append({"claim_index": k["claim_index"], "organization": k["organization"],
                                        "title": k["title"], "span": [k["start_byte"], k["end_byte"]]})
            out[case] = {"expected": c["disposition"], "disposition": disp_,
                         "reason": d[0]["reason"] if d else None, "role_span_accepted": hit,
                         "reproduces": (disp_ == "unresolved_subject") if case == "hall"
                         else (disp_ == "accepted_at_appearance" and bool(hit))}
        regression[fam] = out

    # Plants beyond ct-kt2o: the Cotton misfile must be withheld; a cited organisation must not be employment.
    plant_checks = {}
    for fam, (dlist, cdl) in fam_disp.items():
        res = {}
        for s in selection:
            if s.get("plant") == "misfile_cotton":
                ds = [d for d in dlist if d["body_sha"] == s["body_sha"] and not d["control_id"]]
                res["misfile_cotton"] = {"dispositions": [(d["linked_key"], d["disposition"], d["reason"]) for d in ds],
                                         "passed": all(d["disposition"] != "accepted_at_appearance" for d in ds)}
            if s.get("plant") in ("citation_peters", "citation_vallas"):
                cited = {"citation_peters": "Haqqani Network Financing",
                         "citation_vallas": "National Academy of Social Insurance"}[s["plant"]]
                bad = [by_claim[(fam, s["body_sha"], cd["claim_index"])]["organization"] for cd in cdl
                       if cd["body_sha"] == s["body_sha"] and cd["disposition"] == "accepted_at_appearance"
                       and not cd["control_id"] and same_org(by_claim[(fam, s["body_sha"], cd["claim_index"])]["organization"] or "", cited)]
                res[s["plant"]] = {"cited_organization": cited, "accepted_as_role": bad, "passed": not bad}
        plant_checks[fam] = res

    # Recall (AC4d) on the 150 trial biographies against the blind role list (gold.py).
    gold_path = base / "gold" / "trial.jsonl"
    recall = None
    if gold_path.exists():
        gold = [json.loads(l) for l in gold_path.read_text().splitlines()]
        tot = Counter()
        for g in gold:
            if not g["ok"]:
                tot["gold_failed"] += 1
                continue
            roles = [r for r in g["roles"] if r["in_text"]]
            tot["roles"] += len(roles)
            cues = cue_roles(texts[g["body_sha"]]["text"])
            for r in roles:
                o = words(r["organization"])
                if o and any(o <= words(c["sentence"]) for c in cues):
                    tot["cue"] += 1
                for fam in active_families:
                    ver = [c for c in claims if c["family"] == fam and c["body_sha"] == g["body_sha"] and c["verified"]
                           and c["type"] == "employment" and c["organization"]]
                    if any(same_org(c["organization"], r["organization"]) for c in ver):
                        tot[f"{fam}_verified"] += 1
                    acc = {cd["claim_index"] for cd in fam_disp[fam][1] if cd["body_sha"] == g["body_sha"]
                           and cd["disposition"] == "accepted_at_appearance" and not cd["control_id"]}
                    if any(same_org(c["organization"], r["organization"]) for c in ver if c["claim_index"] in acc):
                        tot[f"{fam}_accepted"] += 1
        n = tot["roles"] or 1
        recall_keys = [f"{fam}_{st}" for fam in active_families for st in ("verified", "accepted")]
        recall = {"reference": "gold.py blind role list",
                  "biographies": len(gold), "reference_roles_in_text": tot["roles"],
                  "gold_failed": tot["gold_failed"],
                  "cue_arm": round(tot["cue"] / n, 4),
                  **{k: round(tot[k] / n, 4) for k in recall_keys}}
        recall[f"{primary}_minus_cue_points"] = round(100 * (recall[f"{primary}_verified"] - recall["cue_arm"]), 1)

    # The 100-claim read sheet (AC4a): seeded sample of accepted primary-arm claims on trial documents.
    pool = sorted([r for r in accepted if r["_split"] == "trial"], key=lambda r: r["claim_id"])
    sample = random.Random(READ_SEED).sample(pool, min(100, len(pool)))
    qdir = base / "qualification"
    qdir.mkdir(exist_ok=True)
    with (qdir / "read-sheet.jsonl").open("w") as fh:
        for r in sample:
            t = texts[r["body_sha"]]
            if r["text_sha256"] == t["text_sha256"]:
                replay_text = t["text"]
            else:
                replay_text = prepare_document(t["text"], list(t["page_offsets"]), list(t["ocr_pages"]), kind=r["kind"]).text
            data = replay_text.encode()
            fh.write(json.dumps({
                "claim_id": r["claim_id"], "body_sha": r["body_sha"], "text_sha256": r["text_sha256"],
                "witness_key": r["witness_key"], "on_ocr_page": r["on_ocr_page"], "type": r["type"],
                "claim": {k: r[k] for k in ("organization", "title", "field", "start_year", "end_year", "year",
                                            "current", "value")},
                "span": [r["start_byte"], r["end_byte"]], "evidence": data[r["start_byte"]:r["end_byte"]].decode(),
                "subject": r["subject_quote"]}, sort_keys=True) + "\n")

    # Bundle.
    bdir = base / "bundle"
    bdir.mkdir(exist_ok=True)
    table = pa.Table.from_pylist([{k: r[k] for k in BUNDLE_COLUMNS} for r in rows])
    pq.write_table(table, bdir / "claims.parquet")
    att = {d["witness_key"]: d for d in disp if d["disposition"] == "accepted_at_appearance" and not d["control_id"]}
    ca = pa.Table.from_pylist([{"witness_key": k, "trust_class": "committee_asserted", "source": d["source"],
                                "position": d["position"], "organization": d["organization"],
                                "occasion": d["occasion"], "record_sha": d["record_sha"],
                                "source_locator": d["source_locator"], "as_of": d["as_of"]}
                               for k, d in sorted(att.items())])
    pq.write_table(ca, bdir / "committee_asserted.parquet")
    inputs_summary = json.loads((base / "inputs" / "summary.json").read_text())
    receipts = {
        "ticket": "ct-8pbz", "audience": "internal_evidence_only", "release_id": RELEASE_ID,
        "release_tables": inputs_summary["release_tables"],
        "text": {"parser": "pdf_text", "parser_version": PDF_TEXT_VERSION, **inputs_summary["texts"]},
        "selection_sha256": inputs_summary["selection_sha256"],
        "extractors": {f: {"id": extractor_id(args.prompt, f), "model": MODELS[f][0], "effort": MODELS[f][1]}
                       for f in active_families},
        "prompt": args.prompt, "prompt_sha256": prompt_sha(args.prompt), "verifier": VERIFIER_VERSION,
        "rule": {"attach_sql_sha256": hashlib.sha256((Path(__file__).parent / "attach.sql").read_bytes()).hexdigest()},
        "bundle_family": primary,
        "files": [{"name": p.name, "sha256": sha_file(p), "bytes": p.stat().st_size,
                   "rows": pq.read_metadata(p).num_rows} for p in (bdir / "claims.parquet", bdir / "committee_asserted.parquet")],
    }
    (bdir / "RECEIPTS.json").write_text(json.dumps(receipts, indent=1, sort_keys=True) + "\n")

    def counts(rs):
        return dict(sorted(Counter(f"{r['disposition']}:{r['reason']}" for r in rs).items()))

    per_family = {}
    for fam, (dlist, cdl) in fam_disp.items():
        nat = [d for d in dlist if not d["control_id"]]
        fam_claims = [c for c in claims if c["family"] == fam]
        acc_claims = [cd for cd in cdl if not cd["control_id"] and cd["disposition"] == "accepted_at_appearance"]
        per_family[fam] = {
            "documents_completed": len({c["body_sha"] for c in fam_claims}),
            "claims_proposed": len(fam_claims), "claims_verified": sum(c["verified"] for c in fam_claims),
            "verifier_rejections": dict(Counter(x for c in fam_claims for x in c["reasons"])),
            "link_dispositions": dict(sorted(Counter(f"{d['disposition']}:{d['reason']}" for d in nat).items())),
            "claims_accepted": len(acc_claims),
            "claims_accepted_on_ocr_pages": sum(by_claim[(fam, cd["body_sha"], cd["claim_index"])]["on_ocr_page"]
                                                for cd in acc_claims),
            "claims_accepted_ocr_repaired": sum(by_claim[(fam, cd["body_sha"], cd["claim_index"])]["ocr_repaired"]
                                                for cd in acc_claims),
        }
    ledger_out = {
        "ticket": "ct-8pbz", "extends": "ct-kt2o", "release_id": RELEASE_ID, "prompt": args.prompt,
        "selection": "Seeded stratified draw (inputs/summary.json); plants per inputs.py",
        "inputs": inputs_summary, "per_family": per_family,
        "bundle_claim_dispositions": counts(rows),
        "cross_family_agreement": {f"{primary}_accepted_claims": len(accepted),
                                   "codex_agrees": sum(r["codex_agrees"] for r in accepted)},
        "controls": controls,
        "controls_summary": {f: {"planted": sum(c["family"] == f for c in controls),
                                 "accepted": sum(c["family"] == f and not c["passed"] for c in controls)} for f in active_families},
        "ct_kt2o_regression": regression, "plants": plant_checks, "recall": recall,
        "replay": {"accepted_claims": len(accepted), "reconstructed": len(accepted) - len(replay_fail),
                   "failed": replay_fail},
        "read_sheet": {"path": "qualification/read-sheet.jsonl", "seed": READ_SEED, "claims": len(sample),
                       "on_ocr_page": sum(r["on_ocr_page"] for r in sample)},
        "pre_read": pre_read(qdir, {r["claim_id"] for r in sample}),
        "second_review": (json.loads((qdir / "second-review.json").read_text())
                          if (qdir / "second-review.json").exists() else None),
        "raw_check_plant": ({k: v for k, v in json.loads((qdir / "raw-check-plant.json").read_text()).items()
                             if k in ("plant", "plant_flagged_by", "f2_natural_rate")}
                            if (qdir / "raw-check-plant.json").exists() else None),
        "notes": {
            "ct_kt2o_va": "Both arms accept the VA directorship from 'He was appointed as the Director, VASDHS in "
                          "July 2016.', not from the heading line ct-kt2o quoted; the span test counts it as not "
                          "reproduced.",
            "citation_vallas": "Plant premise was wrong: the biography states 'Vallas serves on the Board of "
                               "Directors of the National Academy of Social Insurance'; the pc-09 citation was in "
                               "her statement, which is out of scope.",
        },
        "unresolved": [{"link_id": d["link_id"], "witness_key": d["witness_key"], "name": d["name"],
                        "reason": d["reason"], "disposition": d["disposition"]}
                       for d in disp if not d["control_id"] and d["disposition"] != "accepted_at_appearance"],
        "person_key_writes": 0, "positive_judgements": 0,
        "bundle": receipts["files"],
    }
    (qdir / "witness-claims-qualification.json").write_text(json.dumps(ledger_out, indent=1, sort_keys=True, default=str) + "\n")
    print(json.dumps({k: ledger_out[k] for k in ("per_family", "controls_summary", "cross_family_agreement",
                                                 "replay", "recall", "bundle_claim_dispositions")}, indent=1, default=str))
    print(json.dumps(regression, indent=1)[:4000])
    print(json.dumps(plant_checks, indent=1))


if __name__ == "__main__":
    main()

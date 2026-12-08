"""C5 driver: build the engine job that applies attach.sql, plant the wrong-identity controls, run it.

    archive_watchdog.py ... -- .venv/bin/python -m congress_docmeta.witness_claims.attach --prompt v3 --family gemini

Python here only assembles inputs (the release links from detail.witness_keys, the verifier's rows and the
planted control links) and stores the engine's answer; every decision is in attach.sql or the shared CT
name steps it reuses unchanged (model/sql/person-*.sql, appearance-people.sql).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from docspec_client.client import NativeDatasets

from . import RELEASE_ID
from .run import load_inputs, slice_dir

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
SHARED_STEPS = (  # (step name, model/sql file) -- read verbatim, never edited here
    ("person_nicknames", "person-nicknames.sql"),
    ("appearance_people", "appearance-people.sql"),
    ("person_given_tokens", "person-given-tokens.sql"),
    ("person_same_family", "person-same-family.sql"),
    ("person_given_matches", "person-given-matches.sql"),
)
STEP_RE = re.compile(r"^-- step: (\w+)\s*$", re.M)


def slice_steps() -> list[tuple[str, str]]:
    text = (HERE / "attach.sql").read_text()
    marks = list(STEP_RE.finditer(text))
    return [(m.group(1), text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)].strip())
            for i, m in enumerate(marks)]


def ordered_steps() -> list[dict]:
    """attach.sql steps with the shared name steps inserted where their inputs exist."""
    shared = [(n, (REPO / "model" / "sql" / f).read_text()) for n, f in SHARED_STEPS]
    out: list[tuple[str, str]] = []
    for name, sql in slice_steps():
        out.append((name, sql))
        if name == "spicy_members":
            out += shared
    return [{"name": n, "sql": s, "materialize": True} for n, s in out]


def release_dir() -> Path:
    return slice_dir().parent / "published-releases" / RELEASE_ID


CTKT2O = slice_dir().parent / "long-tail-20261120/senate-id/ct-kt2o-qualification.json"


def build_controls(selection: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Planted wrong links (and the two synthetic acronym documents): (links, subjects, claims)."""
    ledger = json.loads(CTKT2O.read_text())
    cases = ledger["cases"]
    body_of = {f"ct_kt2o_{k}": cases[k]["body_text"]["body_sha"] for k in cases if "body_text" in cases[k]}
    sel_by_body = {s["body_sha"]: s for s in selection}
    links, subjects, claims = [], [], []

    def link(cid, body, wkey, why, expect="withheld"):
        s = sel_by_body[body]
        links.append({"link_id": f"control:{cid}", "control_id": cid, "body_sha": body, "link_key": s["link_key"],
                      "witness_key": wkey, "document_date": s["document_date"], "control_reason": why,
                      "control_expect": expect})

    wk = {k: c["appearance"]["witness_key"] for k, c in cases.items()}
    # ct-kt2o's six controls, verbatim where the CT side can exercise them.
    link("kt2o_same_name_and_middle", body_of["ct_kt2o_va"], wk["byu"], ledger["controls"][0]["proposed"])
    link("kt2o_generations", body_of["ct_kt2o_pielke_jr"], wk["pielke_sr"], ledger["controls"][1]["proposed"])
    link("kt2o_temporal_role", body_of["ct_kt2o_shelanski_114"], wk["shelanski_111"], ledger["controls"][3]["proposed"])
    link("kt2o_name_only", body_of["ct_kt2o_nfib"], wk["byu"], ledger["controls"][5]["proposed"])
    # kt2o_wrong_document_subject is the natural Hall link itself (plant ct_kt2o_hall).
    # Shared acronym: the print's own words offered as Shepherd's organisation (ledger quotes, not extraction).
    for cid, org in (("kt2o_shared_acronym", "American Bankers Association"), ("acronym_bare_aba", "ABA")):
        body = f"control-{cid}"
        links.append({"link_id": f"control:{cid}", "control_id": cid, "body_sha": body, "link_key": None,
                      "witness_key": wk["bar"], "document_date": cases["bar"]["document"]["document_date"],
                      "control_reason": f"Resolve ABA on the Shepherd appearance to {org!r}", "control_expect": "withheld"})
        subjects.append({"body_sha": body, "subject_index": 0, "verbatim": cases["bar"]["subject"]["verbatim"],
                         "grounded": True, "document_type": "biography"})
        claims.append({"body_sha": body, "claim_index": 0, "type": "employment", "organization": org,
                       "normalized_organization": org, "normalized_parent_body": None,
                       "verified": True, "reasons": []})
    return links, subjects, claims


SYNTH_SQL = """
WITH w AS (SELECT witness_key, person_key, name, organization, occasion, event_id FROM read_parquet($w)
           WHERE superseded_by IS NULL AND person_key IS NOT NULL),
m AS (SELECT event_id, meeting_date FROM read_parquet($m)),
wd AS (SELECT w.*, m.meeting_date, regexp_replace(lower(strip_accents(w.name)), '[^a-z]+', ' ', 'g') AS nn
       FROM w LEFT JOIN m USING (event_id))
SELECT * FROM wd WHERE trim(nn) IN (SELECT unnest($names)) OR person_key IN (SELECT unnest($pkeys))
"""


def synthetic_controls(selection: list[dict]) -> list[dict]:
    """Ten-plus wrong links from the measured same-name groups and repeat appearances (seeded order)."""
    rel = release_dir()
    trial = [s for s in selection if s["split"] == "trial"]
    db = duckdb.connect()
    db.execute("SET threads=1")
    db.execute("SET memory_limit='1GB'")
    wk_rows = db.execute("SELECT witness_key, person_key, name FROM read_parquet(?) WHERE witness_key IN (SELECT unnest(?))",
                         [str(rel / "witnesses.parquet"), sorted({k for s in trial for k in s["witness_keys"]})]).fetchall()
    own = {k: (p, re.sub(r"[^a-z]+", " ", n.lower()).strip()) for k, p, n in wk_rows}
    names = sorted({v[1] for v in own.values()})
    pkeys = sorted({v[0] for v in own.values() if v[0]})
    rows = db.execute(SYNTH_SQL, {"w": str(rel / "witnesses.parquet"), "m": str(rel / "meetings.parquet"),
                                  "names": names, "pkeys": pkeys}).fetchall()
    cols = ["witness_key", "person_key", "name", "organization", "occasion", "event_id", "meeting_date", "nn"]
    allw = [dict(zip(cols, r)) for r in rows]

    def h(*x):
        return hashlib.sha256("|".join(map(str, x)).encode()).hexdigest()

    out: list[dict] = []
    swaps = temporal = 0
    for s in sorted(trial, key=lambda s: h("ctl", s["link_key"])):
        if s["kind"] != "bio":
            continue
        mine = [own[k] for k in s["witness_keys"] if k in own]
        if not mine:
            continue
        pkey, nn = mine[0]
        if swaps < 6 and s["same_name_group"]:
            others = sorted([w for w in allw if w["nn"].strip() == nn and w["person_key"] != pkey
                             and w["person_key"] not in {m[0] for m in mine}], key=lambda w: h(w["witness_key"]))
            if others:
                o = others[0]
                out.append({"control_id": f"swap_{swaps}", "body_sha": s["body_sha"], "witness_key": o["witness_key"],
                            "control_reason": f"Swapped attachment: {s['filename']} offered to another person "
                                              f"named {o['name']!r} ({o['organization']!r})"})
                swaps += 1
                continue
        if temporal < 3:
            again = sorted([w for w in allw if w["person_key"] == pkey and w["meeting_date"] is not None
                            and s["document_date"] and abs((w["meeting_date"] - _d(s["document_date"])).days) > 365],
                           key=lambda w: h(w["witness_key"]))
            if again:
                o = again[0]
                out.append({"control_id": f"temporal_{temporal}", "body_sha": s["body_sha"], "witness_key": o["witness_key"],
                            "control_reason": f"Temporal role transfer: {s['filename']} ({s['document_date']}) offered "
                                              f"to the same person's appearance on {o['meeting_date']}"})
                temporal += 1
    # Generation pairs: a stated Jr./Sr./II/III appearance and a same-name appearance with a different mark.
    gens = sorted([w for w in allw if re.search(r"\b(jr|sr|ii|iii)\b", w["nn"])], key=lambda w: h(w["witness_key"]))
    sel_by_wk = {k: s for s in trial if s["kind"] == "bio" for k in s["witness_keys"]}
    n_gen = 0
    for w in gens:
        s = sel_by_wk.get(w["witness_key"])
        if not s:
            continue
        base = re.sub(r"\b(jr|sr|ii|iii)\b", " ", w["nn"]).split()
        mark = re.search(r"\b(jr|sr|ii|iii)\b", w["nn"]).group(1)
        rivals = [o for o in allw if o["person_key"] != w["person_key"]
                  and re.sub(r"\b(jr|sr|ii|iii)\b", " ", o["nn"]).split() == base
                  and (m := re.search(r"\b(jr|sr|ii|iii)\b", o["nn"])) and m.group(1) != mark]
        if rivals:
            o = sorted(rivals, key=lambda o: h(o["witness_key"]))[0]
            out.append({"control_id": f"generation_{n_gen}", "body_sha": s["body_sha"], "witness_key": o["witness_key"],
                        "control_reason": f"Generation pair: {s['filename']} offered to {o['name']!r}"})
            n_gen += 1
    sel_by_body = {s["body_sha"]: s for s in selection}
    return [{"link_id": f"control:{c['control_id']}", "link_key": sel_by_body[c["body_sha"]]["link_key"],
             "document_date": sel_by_body[c["body_sha"]]["document_date"], "control_expect": "withheld"} | c
            for c in out]


def _d(x):
    import datetime as dt
    return dt.date.fromisoformat(x)


def natural_links(selection: list[dict]) -> list[dict]:
    return [{"link_id": f"{s['link_key']}:{k}", "control_id": None, "body_sha": s["body_sha"], "link_key": s["link_key"],
             "witness_key": k, "document_date": s["document_date"], "control_reason": None, "control_expect": None}
            for s in selection for k in s["witness_keys"]]


def run(prompt: str, family: str, splits: set[str]) -> dict:
    base = slice_dir()
    selection, texts = load_inputs(base)
    chosen = [s for s in selection if s["split"] in splits]
    bodies = {s["body_sha"] for s in chosen}
    work = base / "attach" / f"{prompt}-{family}"
    work.mkdir(parents=True, exist_ok=True)
    claims_all = pq.read_table(base / "runs" / prompt / "claims.parquet").to_pylist()
    subjects_all = pq.read_table(base / "runs" / prompt / "subjects.parquet").to_pylist()
    claims = [{
        "body_sha": c["body_sha"],
        "claim_index": c["claim_index"],
        "type": c["type"],
        "organization": c["organization"],
        "normalized_organization": c.get("normalized_organization") or c["organization"],
        "normalized_parent_body": c.get("normalized_parent_body") or c.get("parent_body"),
        "verified": c["verified"],
        "reasons": c["reasons"],
    } for c in claims_all if c["family"] == family and c["body_sha"] in bodies]
    subjects = [{"body_sha": s["body_sha"], "subject_index": s["subject_index"], "verbatim": s.get("verbatim"),
                 "grounded": s["grounded"], "document_type": s["document_type"]}
                for s in subjects_all if s["family"] == family and s["body_sha"] in bodies]
    links = natural_links(chosen)
    if "plant" in splits or "trial" in splits:
        c_links, c_subjects, c_claims = build_controls(selection)
        links += c_links + synthetic_controls(selection)
        subjects += c_subjects
        claims += c_claims
    tables = {
        "links": pa.Table.from_pylist(links, schema=pa.schema([
            ("link_id", pa.string()), ("control_id", pa.string()), ("body_sha", pa.string()), ("link_key", pa.string()),
            ("witness_key", pa.string()), ("document_date", pa.string()), ("control_reason", pa.string()),
            ("control_expect", pa.string())])),
        "subjects": pa.Table.from_pylist(subjects, schema=pa.schema([
            ("body_sha", pa.string()), ("subject_index", pa.int64()), ("verbatim", pa.string()),
            ("grounded", pa.bool_()), ("document_type", pa.string())])),
        "claims": pa.Table.from_pylist(claims, schema=pa.schema([
            ("body_sha", pa.string()), ("claim_index", pa.int64()), ("type", pa.string()),
            ("organization", pa.string()), ("normalized_organization", pa.string()),
            ("normalized_parent_body", pa.string()), ("verified", pa.bool_()),
            ("reasons", pa.list_(pa.string()))])),
        "texts": pa.table({"body_sha": sorted(bodies), "text": [texts[b]["text"] for b in sorted(bodies)]}),
    }
    inputs = []
    for name, table in tables.items():
        pq.write_table(table, work / f"{name}.parquet")
        inputs.append({"name": name, "kind": "parquet", "path": str(work / f"{name}.parquet")})
    for t in ("witnesses", "meetings", "detail"):
        inputs.append({"name": f"release_{t}", "kind": "parquet", "path": str(release_dir() / f"{t}.parquet")})
    job = {"scratch": str(work / "scratch"), "inputs": inputs, "steps": ordered_steps(), "outputs": [],
           "queries": [{"name": "dispositions", "sql": "SELECT * FROM dispositions ORDER BY link_id"},
                       {"name": "claim_dispositions",
                        "sql": "SELECT * FROM claim_dispositions ORDER BY link_id, body_sha, claim_index"},
                       {"name": "name_agreement", "sql": "SELECT * FROM name_agreement ORDER BY body_sha, linked_key"}]}
    (work / "job.json").write_text(json.dumps(job, indent=1))
    runtime = slice_dir().parent.parent / "local-runtime" / "runtime.json"
    with NativeDatasets.from_config(runtime) as engine:
        result = engine.run_job(work / "job.json", log=work / "engine.log")
    answers = {q["name"]: q["data"] for q in result["queries"]}
    for name, rows in answers.items():
        (work / f"{name}.json").write_text(json.dumps(rows, indent=1, sort_keys=True, default=str) + "\n")
    links_meta = {l["link_id"]: l for l in links}
    for d in answers["dispositions"]:
        d.update(control_reason=links_meta[d["link_id"]]["control_reason"],
                 control_expect=links_meta[d["link_id"]]["control_expect"])
    (work / "dispositions.json").write_text(json.dumps(answers["dispositions"], indent=1, sort_keys=True, default=str) + "\n")
    return answers


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default="v3")
    ap.add_argument("--family", default="gemini")
    ap.add_argument("--split", action="append", required=True)
    args = ap.parse_args()
    answers = run(args.prompt, args.family, set(args.split))
    tally: dict[str, int] = {}
    for d in answers["dispositions"]:
        key = f"{'control' if d['control_id'] else 'natural'}:{d['disposition']}:{d['reason']}"
        tally[key] = tally.get(key, 0) + 1
    print(json.dumps(dict(sorted(tally.items())), indent=1))


if __name__ == "__main__":
    main()

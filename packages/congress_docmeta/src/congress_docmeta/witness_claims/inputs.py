"""C1: freeze the slice-1 inputs (release tables, population, stratified draw, plants, texts).

    archive_watchdog.py ... -- .venv/bin/python -m congress_docmeta.witness_claims.inputs

Writes `<main checkout>/.cache/archive-release/witness-claims-slice1-20261204/inputs/`. Every table read is
verified against the release manifest digest first; texts are read only at the pinned `pdf_text` version and
re-hashed against `text_sha256`. The draw is a seeded hash order, so rerunning reproduces it exactly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from congress_docmeta.v7.factory.cache import discover_main_checkout_root

from . import PDF_TEXT_VERSION, RELEASE_ID, SLICE_DIRNAME
from .packet import PacketWindow, slice_packet

SEED = "ct-8pbz-slice1-20261204"
TABLES = ("detail", "witnesses", "people", "meetings")
BIO, TTF = "witness-biography", "testimony-disclosure"

# Plants: ct-kt2o's eight biographies (by full body digest from its ledger), the pc-02 Cotton misfile
# (Earrak's form filed under Arnetta Cotton; Hall is the other misfile and is already a ct-kt2o case), and
# biographies on the pc-06/pc-09 bridge list whose second organisation is a cited work, not an employer.
CT_KT2O_LEDGER = "long-tail-20261120/senate-id/ct-kt2o-qualification.json"
CT_KT2O_BIOS = ("byu", "va", "nfib", "pielke_jr", "shelanski_114", "zeldin_2025", "zeldin_2026", "hall")
EXTRA_PLANTS = {
    "misfile_cotton": ("34d36dc2c37193a2", "pc-02 i=9: TTF filed under Arnetta Cotton names another person"),
    "citation_peters": ("91487485dc201fc7", "pc-09 [19] F: 'Haqqani Network Financing' is a publication title"),
    "citation_vallas": ("82128a5548191a68", "pc-06 bridge to National Academy of Social Insurance; pc-09 [16] "
                        "read the same bridge as a footnote citation (that copy is a statement, out of scope)"),
}


def sha_order(*parts: str) -> str:
    return hashlib.sha256("\x1f".join((SEED, *parts)).encode()).hexdigest()


def verify_release(release_dir: Path) -> list[dict]:
    manifest = json.loads((release_dir / "manifest.json").read_text())
    assert manifest["release_id"] == RELEASE_ID
    files = {f["name"]: f for f in manifest["files"]}
    out = []
    for t in TABLES:
        spec, path = files[t + ".parquet"], release_dir / (t + ".parquet")
        with path.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        assert digest == spec["sha256"] and path.stat().st_size == spec["size"], t
        out.append({k: spec[k] for k in ("name", "sha256", "size", "rows")})
    return out


POPULATION_SQL = """
WITH docs AS (
 SELECT lower(hex(link_key)) AS link_key, lower(hex(saved_body)) AS body_sha, filename, congress,
  document_date, witness_keys,
  CASE WHEN list_contains(document_kind, 'witness-biography') THEN 'bio' ELSE 'ttf' END AS kind
 FROM read_parquet($detail)
 WHERE format = 'pdf' AND NOT coalesce(hidden, false) AND len(witness_keys) > 0
  AND (list_contains(document_kind, 'witness-biography')
       OR list_contains(document_kind, 'testimony-disclosure'))
), w AS (
 SELECT witness_key, person_key, name, bioguide_id, matched_bioguide_id FROM read_parquet($witnesses)
), dw AS (
 SELECT d.link_key, unnest(d.witness_keys) AS witness_key FROM docs d
), dp AS (
 SELECT dw.link_key, list(DISTINCT w.person_key) FILTER (WHERE w.person_key IS NOT NULL) AS person_keys,
  bool_or(coalesce(w.bioguide_id, w.matched_bioguide_id) IS NOT NULL) AS member
 FROM dw JOIN w USING (witness_key) GROUP BY dw.link_key
), pname AS (
 -- Crude same-name groups (the plan's 2,638): non-Member people with documents, name folded to letters.
 SELECT p.person_key, regexp_replace(lower(strip_accents(p.name)), '[^a-z]+', ' ', 'g') AS nname
 FROM read_parquet($people) p WHERE p.bioguide_id IS NULL
), doc_people AS (
 SELECT DISTINCT unnest(person_keys) AS person_key FROM dp
), groups AS (
 SELECT trim(n.nname) AS nname, count(*) AS keys FROM pname n JOIN doc_people USING (person_key)
 GROUP BY 1 HAVING count(*) >= 2
), grouped AS (
 SELECT DISTINCT dp.link_key FROM (SELECT link_key, unnest(person_keys) AS person_key FROM dp) dp
 JOIN pname n USING (person_key) JOIN groups g ON trim(n.nname) = g.nname
)
SELECT d.*, dp.person_keys, coalesce(dp.member, false) AS member,
 d.link_key IN (SELECT link_key FROM grouped) AS same_name_group
FROM docs d LEFT JOIN dp USING (link_key)
"""


def population(release_dir: Path) -> pa.Table:
    db = duckdb.connect()
    db.execute("SET threads=1")
    db.execute("SET memory_limit='1500MB'")
    params = {t: str(release_dir / f"{t}.parquet") for t in ("detail", "witnesses", "people")}
    return db.execute(POPULATION_SQL, params).to_arrow_table()


def scan_bodies(body_glob: list[Path], wanted: set[bytes], *, keep_text: set[bytes]) -> dict[bytes, dict]:
    """One pass over body_text partitions: stats for every wanted body, full rows for keep_text."""
    found: dict[bytes, dict] = {}
    for part in body_glob:
        pf = pq.ParquetFile(part)
        keys = pf.read(columns=["body_sha", "parser", "parser_version"])
        mask = pc.and_(pc.equal(keys["parser"], "pdf_text"), pc.equal(keys["parser_version"], PDF_TEXT_VERSION))
        shas = keys["body_sha"].to_pylist()
        hits = [i for i, (s, m) in enumerate(zip(shas, mask.to_pylist())) if m and s in wanted]
        if not hits:
            continue
        rows = pf.read(columns=["body_sha", "text", "page_offsets", "ocr_pages", "text_sha256"]).take(hits)
        for r in rows.to_pylist():
            data = r["text"].encode()
            assert hashlib.sha256(data).digest() == r["text_sha256"], r["body_sha"].hex()
            rec = {"text_bytes": len(data), "pages": len(r["page_offsets"]), "ocr_pages": len(r["ocr_pages"]),
                   "partition": part.name}
            if r["body_sha"] in keep_text:
                rec["row"] = r
            assert r["body_sha"] not in found, r["body_sha"].hex()
            found[r["body_sha"]] = rec
    return found


def quartiles(values: list[int]) -> list[int]:
    s = sorted(values)
    return [s[len(s) * q // 4] for q in (1, 2, 3)]


def draw(rows: list[dict], n: int, cell_of) -> list[dict]:
    """Round-robin over strata cells, each cell in seeded hash order: every cell gets a turn before any
    gets a second, so small strata are represented instead of rounded away."""
    cells: dict[tuple, list[dict]] = defaultdict(list)
    for r in sorted(rows, key=lambda r: sha_order(r["link_key"])):
        cells[cell_of(r)].append(r)
    order = sorted(cells, key=lambda c: sha_order(repr(c)))
    out: list[dict] = []
    while len(out) < n and any(cells[c] for c in order):
        for c in order:
            if cells[c] and len(out) < n:
                out.append(cells[c].pop(0))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    root = discover_main_checkout_root()
    archive = root / ".cache" / "archive-release"
    ap.add_argument("--out", type=Path, default=archive / SLICE_DIRNAME / "inputs")
    args = ap.parse_args()
    release_dir = archive / "published-releases" / RELEASE_ID
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    release = verify_release(release_dir)
    pop = population(release_dir).to_pylist()
    print("population rows", len(pop), flush=True)

    ledger = json.loads((archive / CT_KT2O_LEDGER).read_text())
    plant_by_body: dict[str, tuple[str, str]] = {}
    for case in CT_KT2O_BIOS:
        plant_by_body[ledger["cases"][case]["body_text"]["body_sha"]] = (f"ct_kt2o_{case}", "ct-kt2o regression")
    by_link = {r["link_key"]: r for r in pop}
    for name, (link, why) in EXTRA_PLANTS.items():
        plant_by_body[by_link[link]["body_sha"]] = (name, why)

    parts = sorted((archive / "body-text-slice-20261109/tables/body_text/data").glob("*.parquet"))
    wanted = {bytes.fromhex(r["body_sha"]) for r in pop}
    stats = scan_bodies(parts, wanted, keep_text=set())
    print("bodies with pinned pdf_text", len(stats), "of", len(wanted), flush=True)
    for r in pop:
        st = stats.get(bytes.fromhex(r["body_sha"]))
        r.update(text_bytes=st and st["text_bytes"], pages=st and st["pages"], ocr_pages=st and st["ocr_pages"])

    eligible = [r for r in pop if r["text_bytes"] and not r["member"] and r["person_keys"]
                and r["body_sha"] not in plant_by_body and 113 <= (r["congress"] or 0) <= 119]
    bios = [r for r in eligible if r["kind"] == "bio"]
    qs = quartiles([r["text_bytes"] for r in bios])
    for r in eligible:
        r["length_quartile"] = sum(r["text_bytes"] > q for q in qs) + 1 if r["kind"] == "bio" else None
        r["ocr"] = bool(r["ocr_pages"])

    def bio_cell(r):
        return (r["congress"], r["ocr"], r["length_quartile"])

    def ttf_cell(r):
        return (r["congress"], r["ocr"])

    # Half the biographies from same-name groups; within each half OCR is oversampled to 15 of 75 (trial)
    # and 4 of 20 (held-out) so OCR precision is reportable separately (9% of biographies have OCR pages).
    picks: dict[str, list[dict]] = {"trial": [], "heldout": []}
    for split, (n_half, n_ocr) in (("trial", (75, 15)), ("heldout", (20, 4))):
        for same in (True, False):
            pool = [r for r in bios if r["same_name_group"] == same and not r.get("split")]
            ocr = draw([r for r in pool if r["ocr"]], n_ocr, bio_cell)
            native = draw([r for r in pool if not r["ocr"]], n_half - len(ocr), bio_cell)
            for r in ocr + native:
                r["split"] = split
            picks[split] += ocr + native
    ttfs = [r for r in eligible if r["kind"] == "ttf" and r["congress"] >= 117]
    for split, n in (("trial", 50), ("heldout", 10)):
        chosen = draw([r for r in ttfs if not r.get("split")], n, ttf_cell)
        for r in chosen:
            r["split"] = split
        picks[split] += chosen

    plants = []
    for body, (name, why) in sorted(plant_by_body.items(), key=lambda kv: kv[1][0]):
        r = next(r for r in pop if r["body_sha"] == body)
        r.update(split="plant", plant=name, plant_reason=why, ocr=bool(r["ocr_pages"]))
        plants.append(r)

    selected = picks["trial"] + picks["heldout"] + plants
    keep = {bytes.fromhex(r["body_sha"]) for r in selected}
    texts = scan_bodies(parts, keep, keep_text=keep)
    trows = [texts[b]["row"] | {"partition": texts[b]["partition"]} for b in sorted(keep)]
    text_table = pa.table({
        "body_sha": [r["body_sha"].hex() for r in trows],
        "parser": ["pdf_text"] * len(trows),
        "parser_version": [PDF_TEXT_VERSION] * len(trows),
        "text": [r["text"] for r in trows],
        "page_offsets": [r["page_offsets"] for r in trows],
        "ocr_pages": [r["ocr_pages"] for r in trows],
        "text_sha256": [r["text_sha256"].hex() for r in trows],
        "partition": [r["partition"] for r in trows],
    })
    pq.write_table(text_table, out / "texts.parquet")

    cols = ("split", "plant", "plant_reason", "kind", "link_key", "body_sha", "filename", "congress",
            "document_date", "witness_keys", "person_keys", "same_name_group", "ocr", "ocr_pages", "pages",
            "text_bytes", "length_quartile")
    manifest = [{c: (str(r.get(c)) if c == "document_date" and r.get(c) else r.get(c)) for c in cols}
                for r in selected]
    (out / "selection.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")

    def tally(rs, key):
        t: dict[str, int] = defaultdict(int)
        for r in rs:
            t[str(key(r))] += 1
        return dict(sorted(t.items()))

    summary = {
        "ticket": "ct-8pbz", "release_id": RELEASE_ID, "release_tables": release, "seed": SEED,
        "pdf_text_version": PDF_TEXT_VERSION,
        "population": {"documents": len(pop), "with_pinned_text": sum(1 for r in pop if r["text_bytes"]),
                       "eligible_non_member_113_119": len(eligible),
                       "eligible_by_kind": tally(eligible, lambda r: r["kind"]),
                       "bio_length_quartile_cuts_bytes": qs},
        "splits": {s: {"documents": len(v), "by_kind": tally(v, lambda r: r["kind"]),
                       "ocr": tally(v, lambda r: (r["kind"], r["ocr"])),
                       "same_name_group": tally(v, lambda r: (r["kind"], r["same_name_group"])),
                       "congress": tally(v, lambda r: (r["kind"], r["congress"]))}
                   for s, v in (("trial", picks["trial"]), ("heldout", picks["heldout"]), ("plant", plants))},
        "texts": {"rows": text_table.num_rows,
                  "sha256": hashlib.file_digest((out / "texts.parquet").open("rb"), "sha256").hexdigest()},
        "selection_sha256": hashlib.sha256((out / "selection.json").read_bytes()).hexdigest(),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary["splits"], indent=1), flush=True)


if __name__ == "__main__":
    main()

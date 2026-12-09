"""Regression tests for witness_claims/attach.sql positive recoveries and planted negative controls."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_docmeta.witness_claims import attach, batch_extract


def _run_attach_fixture(
    tmp_path: Path,
    *,
    witnesses: list[dict],
    meetings: list[dict],
    links: list[dict],
    subjects: list[dict],
    claims: list[dict],
    texts: list[dict],
) -> dict[str, dict]:
    """Execute attach.sql end-to-end in the pinned DocSpec engine on a compact fixture."""
    rt_path = batch_extract.default_runtime_config()
    if rt_path is None or not Path(rt_path).is_file():
        pytest.skip("Local DocSpec runtime.json not available")

    from docspec_client.client import NativeDatasets

    rel_dir = tmp_path / "release"
    rel_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.Table.from_pylist(
            witnesses,
            schema=pa.schema([
                ("witness_key", pa.string()),
                ("superseded_by", pa.string()),
                ("name", pa.string()),
                ("organization", pa.string()),
                ("position", pa.string()),
                ("source", pa.string()),
                ("occasion", pa.string()),
                ("event_id", pa.int64()),
                ("package_id", pa.string()),
                ("person_key", pa.string()),
                ("record_sha", pa.binary()),
                ("source_locator", pa.string()),
            ]),
        ),
        rel_dir / "witnesses.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            meetings,
            schema=pa.schema([("event_id", pa.int64()), ("meeting_date", pa.date32())]),
        ),
        rel_dir / "meetings.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [],
            schema=pa.schema([
                ("package_id", pa.string()),
                ("document_date", pa.date32()),
                ("document_kind", pa.list_(pa.string())),
            ]),
        ),
        rel_dir / "detail.parquet",
    )

    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    orig_rt = json.loads(Path(rt_path).read_text(encoding="utf-8"))
    isolated_rt_path = work / "runtime.json"
    isolated_rt_path.write_text(
        json.dumps(dict(orig_rt, workspace=str(work / "workspace")), indent=1) + "\n",
        encoding="utf-8",
    )
    tables = {
        "links": pa.Table.from_pylist(
            links,
            schema=pa.schema([
                ("link_id", pa.string()),
                ("control_id", pa.string()),
                ("body_sha", pa.string()),
                ("link_key", pa.string()),
                ("witness_key", pa.string()),
                ("document_date", pa.string()),
                ("control_reason", pa.string()),
                ("control_expect", pa.string()),
            ]),
        ),
        "subjects": pa.Table.from_pylist(
            subjects,
            schema=pa.schema([
                ("body_sha", pa.string()),
                ("subject_index", pa.int64()),
                ("verbatim", pa.string()),
                ("grounded", pa.bool_()),
                ("document_type", pa.string()),
            ]),
        ),
        "claims": pa.Table.from_pylist(
            claims,
            schema=pa.schema([
                ("body_sha", pa.string()),
                ("claim_index", pa.int64()),
                ("type", pa.string()),
                ("organization", pa.string()),
                ("normalized_organization", pa.string()),
                ("normalized_parent_body", pa.string()),
                ("verified", pa.bool_()),
                ("reasons", pa.list_(pa.string())),
            ]),
        ),
        "texts": pa.Table.from_pylist(
            texts,
            schema=pa.schema([("body_sha", pa.string()), ("text", pa.string())]),
        ),
    }
    job_inputs = []
    for name, tbl in tables.items():
        pq_path = work / f"{name}.parquet"
        pq.write_table(tbl, pq_path)
        job_inputs.append({"name": name, "kind": "parquet", "path": str(pq_path)})
    for t in ("witnesses", "meetings", "detail"):
        job_inputs.append({"name": f"release_{t}", "kind": "parquet", "path": str(rel_dir / f"{t}.parquet")})

    job_path = work / "job.json"
    job_path.write_text(
        json.dumps({
            "scratch": str(work / "scratch"),
            "inputs": job_inputs,
            "steps": attach.ordered_steps(),
            "outputs": [],
            "queries": [{"name": "dispositions", "sql": "SELECT * FROM dispositions ORDER BY link_id"}],
        }, indent=1),
        encoding="utf-8",
    )
    with NativeDatasets.from_config(isolated_rt_path) as engine:
        result = engine.run_job(job_path, log=work / "engine.log")
    return {str(r["link_id"]): r for r in result["queries"][0]["data"]}


def test_attach_sql_positive_recoveries_and_planted_negative_controls(tmp_path: Path) -> None:
    d_hear = date(2025, 3, 15)
    d_doc = "2025-03-14"
    witnesses = [
        {"witness_key": "wk_md", "superseded_by": None, "name": "Serena McIlwain", "organization": "State of Maryland", "position": "Secretary", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x01", "source_locator": "l1"},
        {"witness_key": "wk_sheriff", "superseded_by": None, "name": "Sheriff Brad Coe", "organization": "Kinney County Sheriff's Office", "position": "Sheriff", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x02", "source_locator": "l2"},
        {"witness_key": "wk_jc", "superseded_by": None, "name": "JC Sandberg", "organization": "American Clean Power Association", "position": "Chief Advocacy Officer", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x03", "source_locator": "l3"},
        {"witness_key": "wk_mid", "superseded_by": None, "name": "Garrett Hawkins", "organization": "Missouri Farm Bureau", "position": "President", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x04", "source_locator": "l4"},
        {"witness_key": "wk_hr", "superseded_by": None, "name": "H.R. McMaster", "organization": "Hoover Institution", "position": "Senior Fellow", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x05", "source_locator": "l5"},
        {"witness_key": "wk_utah", "superseded_by": None, "name": "Jamie Pleune", "organization": "S.J. Quinney College of Law, University of Utah", "position": "Professor", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x06", "source_locator": "l6"},
        {"witness_key": "wk_hisp", "superseded_by": None, "name": "Felix Maradiaga", "organization": "Fundacion Libertad Nicaragua", "position": "Founder", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x07", "source_locator": "l7"},
        {"witness_key": "wk_neg_aba", "superseded_by": None, "name": "Jane Shepherd", "organization": "American Bar Association", "position": "Chair", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x08", "source_locator": "l8"},
        {"witness_key": "wk_neg_bare", "superseded_by": None, "name": "Jane Shepherd", "organization": "ABA", "position": "Chair", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x09", "source_locator": "l9"},
        {"witness_key": "wk_neg_uni", "superseded_by": None, "name": "John A. Smith", "organization": "Brigham Young University", "position": "Professor", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x0a", "source_locator": "l10"},
        {"witness_key": "wk_neg_gen", "superseded_by": None, "name": "Roger Pielke Sr.", "organization": "University of Colorado", "position": "Professor", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x0b", "source_locator": "l11"},
        {"witness_key": "wk_neg_wrong", "superseded_by": None, "name": "Alex Wesaw", "organization": "Pokagon Band", "position": "Treasurer", "source": "house_xml", "occasion": "h1", "event_id": 1, "package_id": None, "person_key": None, "record_sha": b"\x0c", "source_locator": "l12"},
    ]
    meetings = [{"event_id": 1, "meeting_date": d_hear}]

    cases = [
        ("pos_md", "wk_md", "Serena McIlwain", "fiduciary", "Maryland Department of the Environment", "Serena McIlwain Maryland Department of the Environment"),
        ("pos_sheriff", "wk_sheriff", "Brad Coe", "employment", "Kinney County Sheriff's Office", "Brad Coe Kinney County Sheriff's Office"),
        ("pos_jc", "wk_jc", "James (J.C.) Sandberg", "represented_entity", "American Clean Power Association", "James (J.C.) Sandberg American Clean Power Association"),
        ("pos_mid", "wk_mid", "James Garrett Hawkins", "employment", "Missouri Farm Bureau", "James Garrett Hawkins Missouri Farm Bureau"),
        ("pos_hr", "wk_hr", "Herbert Raymond McMaster", "employment", "Hoover Institution", "Herbert Raymond McMaster Hoover Institution"),
        ("pos_utah", "wk_utah", "Jamie Pleune", "employment", "University of Utah", "Jamie Pleune University of Utah"),
        ("pos_hisp", "wk_hisp", "Félix Alejandro Maradiaga Blandón", "employment", "Fundacion Libertad Nicaragua", "Félix Alejandro Maradiaga Blandón Fundacion Libertad Nicaragua"),
        ("neg_aba", "wk_neg_aba", "Jane Shepherd", "employment", "American Bankers Association", "Jane Shepherd American Bankers Association"),
        ("neg_bare", "wk_neg_bare", "Jane Shepherd", "employment", "ABA", "Jane Shepherd ABA"),
        ("neg_uni", "wk_neg_uni", "John A. Smith", "employment", "University of Virginia", "John A. Smith University of Virginia"),
        ("neg_gen", "wk_neg_gen", "Roger Pielke Jr.", "employment", "University of Colorado", "Roger Pielke Jr. University of Colorado"),
        ("neg_wrong", "wk_neg_wrong", "Russell Sossamon", "employment", "Pokagon Band", "Russell Sossamon Pokagon Band"),
    ]
    links, subjects, claims, texts = [], [], [], []
    for cid, wk, verbatim, ctype, org, text in cases:
        body = f"body_{cid}"
        links.append({"link_id": cid, "control_id": None, "body_sha": body, "link_key": f"lk_{cid}", "witness_key": wk, "document_date": d_doc, "control_reason": None, "control_expect": None})
        subjects.append({"body_sha": body, "subject_index": 0, "verbatim": verbatim, "grounded": True, "document_type": "disclosure_form"})
        claims.append({"body_sha": body, "claim_index": 0, "type": ctype, "organization": org, "normalized_organization": org, "normalized_parent_body": None, "verified": True, "reasons": []})
        texts.append({"body_sha": body, "text": text})

    res = _run_attach_fixture(
        tmp_path, witnesses=witnesses, meetings=meetings, links=links, subjects=subjects, claims=claims, texts=texts
    )
    for pos in ("pos_md", "pos_sheriff", "pos_jc", "pos_mid", "pos_hr", "pos_utah", "pos_hisp"):
        assert res[pos]["disposition"] == "accepted_at_appearance", f"{pos} failed: {res[pos]}"
    for neg in ("neg_aba", "neg_bare", "neg_uni", "neg_gen", "neg_wrong"):
        assert res[neg]["disposition"] == "unresolved_subject", f"{neg} leaked through: {res[neg]}"

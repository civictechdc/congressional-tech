"""Pure-CPU tests for DocMeta V7.3b resumable sweep, sidecar assembly, and Croissant/DCAT-3 emission (`ct-hbj1`)."""

from __future__ import annotations

from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.parsers.body_text import page_offsets as compute_page_offsets
from congress_docmeta.v7.codebook import codebook_version
from congress_docmeta.v7.crosswalk import (
    map_genre_to_congress_gov,
    map_genre_to_docs_house_gov,
    map_genre_to_document_kind,
    map_genre_to_lcgft,
)
from congress_docmeta.v7.release_contract import (
    DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
    REQUIRED_RELEASE_SIDECAR_COLUMNS,
    validate_release_sidecar_table,
)
from congress_docmeta.v7.release_metadata import validate_croissant_manifest, validate_dcat3_catalog
from congress_docmeta.v7 import sweep as sweep_mod
from congress_docmeta.v7.sweep import (
    CHECKPOINTS_DIRNAME,
    CROISSANT_FILENAME,
    DCAT3_FILENAME,
    SIDECAR_FILENAME,
    assemble_docmeta_v7_sidecar,
    assemble_from_sweep_dir,
    build_two_channel_prompt_and_hashes,
    compute_dedup_key,
    load_details_index,
    plan_sweep,
    run_sweep,
    sanitize_channel2_context,
    validate_sweep_outputs,
)
from viewer_publication.body_text_ssot import footer_sha256

REPO_ROOT = Path(__file__).resolve().parents[4]


def _load_cli_module() -> ModuleType:
    cli_path = REPO_ROOT / "scripts" / "run_docmeta_v7_sweep.py"
    spec = importlib.util.spec_from_file_location("run_docmeta_v7_sweep", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha_bytes(label: str) -> bytes:
    return sha256(label.encode("utf-8")).digest()


def _lk(idx: int) -> bytes:
    return idx.to_bytes(8, "big")


def _dk(label: str) -> str:
    return sha256(f"doc-id-{label}".encode("utf-8")).hexdigest()[:16]


def _build_synthetic_archive(tmp_path: Path) -> dict[str, Any]:
    """Build a synthetic BodyTextSSOT store + handoff + OCR rescue + details + release context."""
    root = tmp_path / "archive"
    ssot_dir = root / "body_text_ssot"
    rel_dir = root / "release"
    ssot_dir.mkdir(parents=True)
    rel_dir.mkdir(parents=True)

    # Bodies:
    # 1. Multi-page PDF with bidi chars + p3 rescue -> used by TWO distinct (link_key, doc_key) rows (dedup fan-out)
    pdf_pages = [
        "\u202dU.S. GOVERNMENT PUBLISHING OFFICE\u202c\nCommittee on Energy and Commerce",
        "Cover Roster Note",
        "Written Testimony of Dr. Alice Chen\nJuly 16, 2025\nGrid Reliability Hearing.",
        "Page 4 concluding remarks and appendix.",
    ]
    pdf_text = "\n".join(pdf_pages)
    pdf_offs = list(compute_page_offsets(pdf_pages))
    sb_pdf = _sha_bytes("body-pdf-shared")
    sha_pdf = sha256(pdf_text.encode("utf-8")).digest()

    # 2. Witness bio HTML -> distinct doc
    bio_text = (
        "Biographical Sketch of Marcus Vance\n"
        "Marcus Vance holds a Ph.D. in Economics and serves as Senior Fellow at Civic Lab."
    )
    sb_bio = _sha_bytes("body-bio")
    sha_bio = sha256(bio_text.encode("utf-8")).digest()

    # 3. Missing text upgraded via ocr_rescue_parquet
    sb_rescue = _sha_bytes("body-ocr-rescue")

    # 4. Held row (must NEVER be inferred or bypassed by OCR rescue)
    sb_held = _sha_bytes("body-held")

    # 5. Refused row (must NEVER be inferred)
    sb_refused = _sha_bytes("body-refused")

    # 6. Empty row (`valid_empty`)
    sb_empty = _sha_bytes("body-empty")
    sha_empty = sha256(b"").digest()

    export_rows = sorted(
        [
            {"saved_body": sb_pdf, "text": pdf_text, "page_offsets": pdf_offs, "text_sha256": sha_pdf},
            {"saved_body": sb_bio, "text": bio_text, "page_offsets": [0], "text_sha256": sha_bio},
            {"saved_body": sb_empty, "text": "", "page_offsets": [], "text_sha256": sha_empty},
        ],
        key=lambda r: r["saved_body"],
    )
    export_pq = ssot_dir / "export.parquet"
    pq.write_table(
        pa.table(
            {
                "saved_body": pa.array([r["saved_body"] for r in export_rows], type=pa.binary(32)),
                "text": pa.array([r["text"] for r in export_rows], type=pa.string()),
                "page_offsets": pa.array([r["page_offsets"] for r in export_rows], type=pa.list_(pa.int32())),
                "text_sha256": pa.array([r["text_sha256"] for r in export_rows], type=pa.binary(32)),
            }
        ),
        export_pq,
    )

    # 7 release documents (including two sharing sb_pdf + identical Channel-2 context, plus one sharing sb_pdf
    # with DIFFERENT Channel-2 context so we verify context_sha256 differentiates dedup tuples!).
    eff_shared = _sha_bytes("effective-shared-pdf")
    doc_specs = [
        # list_row 0 & 1: identical effective_body_sha, window, and Channel-2 context -> MUST deduplicate to 1 infer call!
        dict(
            list_row=0,
            lk=_lk(1),
            dk=_dk("pdf-a"),
            sb=sb_pdf,
            eff=eff_shared,
            pkg="HHRG-119-IF00",
            fn="HHRG-119-IF00-Wstate-ChenA-20250716.pdf",
            fmt="pdf",
            bytes=102400,
            url="https://docs.house.gov/meetings/IF/IF00/20250716/doc1.pdf",
            link_text="Testimony of Dr. Alice Chen on Grid Reliability",
            cg_title="Witness Testimony - Dr. Alice Chen",
            role="Witness Statement",  # MUST NEVER leak into Channel 2
            text_status="available",
            text_sha_hex=sha_pdf.hex(),
        ),
        dict(
            list_row=1,
            lk=_lk(2),
            dk=_dk("pdf-b-dup"),
            sb=sb_pdf,
            eff=eff_shared,
            pkg="HHRG-119-IF00",
            fn="duplicate-copy-chen.pdf",
            fmt="pdf",
            bytes=102400,
            url="https://docs.house.gov/meetings/IF/IF00/20250716/doc1.pdf",
            link_text="Testimony of Dr. Alice Chen on Grid Reliability",
            cg_title="Witness Testimony - Dr. Alice Chen",
            role="Witness Statement",
            text_status="available",
            text_sha_hex=sha_pdf.hex(),
        ),
        # list_row 2: same body as 0/1, DIFFERENT Channel-2 congress_gov_doc_title -> MUST NOT dedup with 0/1
        dict(
            list_row=2,
            lk=_lk(3),
            dk=_dk("pdf-c-diff-ctx"),
            sb=sb_pdf,
            eff=eff_shared,
            pkg="HHRG-119-IF00",
            fn="same-body-other-context.pdf",
            fmt="pdf",
            bytes=102400,
            url="https://docs.house.gov/meetings/IF/IF00/20250716/doc2.pdf",
            link_text="please click here",  # generic -> filtered by format_two_channel_input
            cg_title="Supplemental Hearing Exhibit B",
            role="Support Document",
            text_status="available",
            text_sha_hex=sha_pdf.hex(),
        ),
        # list_row 3: HTML witness bio
        dict(
            list_row=3,
            lk=_lk(4),
            dk=_dk("bio"),
            sb=sb_bio,
            eff=None,
            pkg=None,
            fn="marcus_vance_bio.html",
            fmt="html",
            bytes=4200,
            url="https://senate.gov/bio/vance.html",
            link_text="Download",  # generic -> filtered
            cg_title=None,
            role=None,
            text_status="available",
            text_sha_hex=sha_bio.hex(),
        ),
        # list_row 4: Missing text rescued via ocr_rescue_parquet
        dict(
            list_row=4,
            lk=_lk(5),
            dk=_dk("ocr-rescued"),
            sb=sb_rescue,
            eff=None,
            pkg="CHRG-116shrg40001",
            fn="CHRG-116shrg40001.pdf",
            fmt="pdf",
            bytes=88000,
            url="https://govinfo.gov/chrg-116.pdf",
            link_text="Hearing Transcript Volume I",
            cg_title=None,
            role=None,
            text_status="missing",
            text_sha_hex=None,
        ),
        # list_row 5: Held document (deterministic error_or_block)
        dict(
            list_row=5,
            lk=_lk(6),
            dk=_dk("held"),
            sb=sb_held,
            eff=None,
            pkg=None,
            fn="held_doc.pdf",
            fmt="pdf",
            bytes=5000,
            url="https://example.gov/held.pdf",
            link_text=None,
            cg_title=None,
            role=None,
            text_status="held",
            text_sha_hex=None,
        ),
        # list_row 6: Refused document (deterministic error_or_block)
        dict(
            list_row=6,
            lk=_lk(7),
            dk=_dk("refused"),
            sb=sb_refused,
            eff=None,
            pkg=None,
            fn="refused_doc.pdf",
            fmt="pdf",
            bytes=5100,
            url="https://example.gov/refused.pdf",
            link_text=None,
            cg_title=None,
            role=None,
            text_status="refused",
            text_sha_hex=None,
        ),
        # list_row 7: Valid empty document (deterministic stub_or_blank)
        dict(
            list_row=7,
            lk=_lk(8),
            dk=_dk("empty"),
            sb=sb_empty,
            eff=None,
            pkg=None,
            fn="empty_stub.html",
            fmt="html",
            bytes=120,
            url="https://example.gov/empty.html",
            link_text=None,
            cg_title=None,
            role=None,
            text_status="valid_empty",
            text_sha_hex=sha_empty.hex(),
        ),
    ]

    detail_pq = rel_dir / "detail.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([d["lk"] for d in doc_specs], type=pa.binary(8)),
                "saved_body": pa.array([d["sb"] for d in doc_specs], type=pa.binary(32)),
                "saved_bytes": pa.array([d["bytes"] for d in doc_specs], type=pa.int64()),
                "package_id": pa.array([d["pkg"] for d in doc_specs], type=pa.string()),
                "filename": pa.array([d["fn"] for d in doc_specs], type=pa.string()),
                "title": pa.array([f"Archive Title {i}" for i in range(len(doc_specs))], type=pa.string()),
                "format": pa.array([d["fmt"] for d in doc_specs], type=pa.string()),
                "congress": pa.array([119] * len(doc_specs), type=pa.int16()),
                "chambers": pa.array([["house"]] * len(doc_specs), type=pa.list_(pa.string())),
                "committee_keys": pa.array([["hsif00"]] * len(doc_specs), type=pa.list_(pa.string())),
                "document_date": pa.array(["2025-07-16"] * len(doc_specs), type=pa.string()),
            }
        ),
        detail_pq,
    )

    details_pq = root / "internal_details.parquet"
    pq.write_table(
        pa.table(
            {
                "list_row": pa.array([d["list_row"] for d in doc_specs], type=pa.int64()),
                "link_key": pa.array([d["lk"] for d in doc_specs], type=pa.binary(8)),
                "doc_key": pa.array([d["dk"] for d in doc_specs], type=pa.string()),
                "saved_body": pa.array([d["sb"] for d in doc_specs], type=pa.binary(32)),
                "effective_body_sha": pa.array([d["eff"] for d in doc_specs], type=pa.binary(32)),
                "package_id": pa.array([d["pkg"] for d in doc_specs], type=pa.string()),
                "saved_bytes": pa.array([d["bytes"] for d in doc_specs], type=pa.int64()),
            }
        ),
        details_pq,
    )

    # Auxiliary release context tables (links, sources, meetings, list).
    links_pq = rel_dir / "links.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([d["lk"] for d in doc_specs], type=pa.binary(8)),
                "list_row": pa.array([d["list_row"] for d in doc_specs], type=pa.int32()),
            }
        ),
        links_pq,
    )
    sources_pq = rel_dir / "sources.parquet"
    pq.write_table(
        pa.table(
            {
                "list_row": pa.array([d["list_row"] for d in doc_specs], type=pa.int32()),
                "ordinal": pa.array([0] * len(doc_specs), type=pa.int32()),
                "url": pa.array([d["url"] for d in doc_specs], type=pa.string()),
                "is_saved": pa.array([True] * len(doc_specs), type=pa.bool_()),
                "link_text": pa.array([d["link_text"] for d in doc_specs], type=pa.string()),
            }
        ),
        sources_pq,
    )
    doc_ref_type = pa.struct([("url", pa.string()), ("name", pa.string()), ("role", pa.string())])
    meetings_pq = rel_dir / "meetings.parquet"
    pq.write_table(
        pa.table(
            {
                "event_id": pa.array([119001], type=pa.int64()),
                "document_references": pa.array(
                    [
                        [
                            {"url": d["url"], "name": d["cg_title"], "role": d["role"]}
                            for d in doc_specs
                            if d["cg_title"] is not None
                        ]
                    ],
                    type=pa.list_(doc_ref_type),
                ),
            }
        ),
        meetings_pq,
    )
    list_pq = rel_dir / "list.parquet"
    pq.write_table(
        pa.table(
            {
                "filename": pa.array([d["fn"] for d in doc_specs], type=pa.string()),
                "meeting_keys": pa.array([["119001"] for _ in doc_specs], type=pa.list_(pa.string())),
            }
        ),
        list_pq,
    )

    # Coverage + pointer + handoff (so held/refused/missing/available are explicitly verified)
    coverage_rows: dict[bytes, tuple[str, str | None]] = {}
    for d in doc_specs:
        coverage_rows[d["sb"]] = (d["text_status"], d["text_sha_hex"])
    coverage_pq = ssot_dir / "coverage.parquet"
    pq.write_table(
        pa.table(
            {
                "body_sha256": pa.array([sb.hex() for sb in coverage_rows], type=pa.string()),
                "text_status": pa.array([v[0] for v in coverage_rows.values()], type=pa.string()),
                "text_sha256": pa.array([v[1] for v in coverage_rows.values()], type=pa.string()),
            }
        ),
        coverage_pq,
    )

    ptr_path = ssot_dir / "current.json"
    detail_pin = {
        "path": str(detail_pq),
        "size": detail_pq.stat().st_size,
        "sha256": sha256(detail_pq.read_bytes()).hexdigest(),
    }
    ptr = {
        "rows": len(export_rows),
        "bytes": export_pq.stat().st_size,
        "sha256": sha256(export_pq.read_bytes()).hexdigest(),
        "footer_sha256": footer_sha256(export_pq),
        "release_id": "rel-synth-test",
        "detail": detail_pin,
    }
    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")

    handoff_path = ssot_dir / "handoff.json"
    handoff_path.write_text(
        json.dumps(
            {
                "version": 1,
                "release_id": "rel-synth-test",
                "source_release_id": "rel-synth-test",
                "export_sha256": ptr["sha256"],
                "export_pointer": {
                    "path": str(ptr_path),
                    "size": ptr_path.stat().st_size,
                    "sha256": sha256(ptr_path.read_bytes()).hexdigest(),
                },
                "detail": detail_pin,
                "coverage": {
                    "path": str(coverage_pq),
                    "size": coverage_pq.stat().st_size,
                    "sha256": sha256(coverage_pq.read_bytes()).hexdigest(),
                },
            }
        ),
        encoding="utf-8",
    )

    rescue_pq = root / "rescued_p15.parquet"
    pq.write_table(
        pa.table(
            {
                "saved_body": pa.array([sb_rescue, sb_held], type=pa.binary(32)),
                "rescued_status": pa.array(["ok", "ok"], type=pa.string()),
                "n_pages_total": pa.array([12, 3], type=pa.int64()),
                "rescued_text": pa.array(
                    [
                        "Hearing Transcript Volume I\nThe Committee met at 10:00 a.m. in Room 2125 Rayburn.",
                        "SHOULD NEVER BYPASS HELD",
                    ],
                    type=pa.string(),
                ),
            }
        ),
        rescue_pq,
    )

    return {
        "root": root,
        "ssot_dir": ssot_dir,
        "rel_dir": rel_dir,
        "detail_pq": detail_pq,
        "details_pq": details_pq,
        "rescue_pq": rescue_pq,
        "handoff_path": handoff_path,
        "doc_specs": doc_specs,
    }


def _fake_infer_batch(
    examples: list[dict[str, Any]],
    *,
    core_schema: dict[str, Any],
    call_log: list[list[str]],
    fail_on_call: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    assert core_schema["properties"]["status"]
    call_idx = len(call_log) + 1
    call_log.append([ex["doc_key"] for ex in examples])
    if fail_on_call is not None and call_idx == fail_on_call:
        raise RuntimeError("Simulated worker crash mid-sweep")

    results: list[dict[str, Any]] = []
    for ex in examples:
        prompt = ex["user_prompt"]
        assert "congress_gov_role" not in prompt
        assert "duplicate-copy-chen.pdf" not in prompt
        assert "HHRG-119-IF00-Wstate-ChenA" not in prompt
        doc_txt = prompt.split("<<<DOC_TEXT>>>\n", 1)[1].rsplit("\n<<<END_DOC_TEXT>>>", 1)[0]

        if "Written Testimony of Dr. Alice Chen" in doc_txt:
            assert "<<<DOCUMENT_CONTEXT>>>" in prompt
            assert "page_count: 4" in prompt
            assert "saved_bytes: 102400" in prompt
            if ex["doc_key"] in {_dk("pdf-a"), _dk("pdf-b-dup")}:
                assert "congress_gov_doc_title: Witness Testimony - Dr. Alice Chen" in prompt
                assert "source_link_text: Testimony of Dr. Alice Chen on Grid Reliability" in prompt
            elif ex["doc_key"] == _dk("pdf-c-diff-ctx"):
                assert "congress_gov_doc_title: Supplemental Hearing Exhibit B" in prompt
                assert "please click here" not in prompt
            t = "Written Testimony of Dr. Alice Chen"
            d = "July 16, 2025"
            ts = doc_txt.index(t)
            ds = doc_txt.index(d)
            core = {
                "rationale": "Prepared witness testimony with p3 rescue and committee header.",
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "contains_genres": [],
                "primary_genre": "witness_testimony",
                "specialist_family": "testimony_bio_disclosure",
                "subkind": None,
                "verbatim_title": t,
                "title_span": {"quote": t, "start": ts, "end": ts + len(t)},
                "doc_date": "2025-07-16",
                "date_spans": [{"quote": d, "start": ds, "end": ds + len(d)}],
                "chamber": "house",
                "congress": 119,
                "committees": ["Committee on Energy and Commerce"],
                "subcommittees": [],
                "gist": "Written testimony of Dr. Alice Chen on grid reliability.",
                "topics": ["energy", "grid reliability"],
            }
            p_name = "Alice Chen"
            p_span_q = "Dr. Alice Chen"
            ps = doc_txt.index(p_span_q)
            specialist = {
                "rationale": "Witness persona anchored in DOC_TEXT.",
                "personas": [
                    {
                        "name": p_name,
                        "name_span": {"quote": p_span_q, "start": ps, "end": ps + len(p_span_q)},
                        "role": "witness",
                        "entity_type": "non_gov_person",
                    }
                ],
            }
        elif "Biographical Sketch of Marcus Vance" in doc_txt:
            t = "Biographical Sketch of Marcus Vance"
            ts = doc_txt.index(t)
            core = {
                "rationale": "Witness biography with degree and role.",
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "contains_genres": [],
                "primary_genre": "witness_biography",
                "specialist_family": "testimony_bio_disclosure",
                "subkind": None,
                "verbatim_title": t,
                "title_span": {"quote": t, "start": ts, "end": ts + len(t)},
                "doc_date": None,
                "date_spans": [],
                "chamber": "senate",
                "congress": None,
                "committees": [],
                "subcommittees": [],
                "gist": "Biography of Marcus Vance, Senior Fellow at Civic Lab.",
                "topics": ["biography"],
            }
            specialist = None
        elif "The Committee met at 10:00 a.m." in doc_txt:
            assert "page_count: 12" in prompt
            assert "saved_bytes: 88000" in prompt
            assert "source_link_text: Hearing Transcript Volume I" in prompt
            t = "Hearing Transcript Volume I"
            ts = doc_txt.index(t)
            core = {
                "rationale": "Rescued OCR transcript opening with gavel text.",
                "status": "usable",
                "media_format": "prose",
                "is_packet": False,
                "contains_genres": [],
                "primary_genre": "hearing_transcript",
                "specialist_family": "transcript_vote_attendance",
                "subkind": None,
                "verbatim_title": t,
                "title_span": {"quote": t, "start": ts, "end": ts + len(t)},
                "doc_date": None,
                "date_spans": [],
                "chamber": "house",
                "congress": 116,
                "committees": [],
                "subcommittees": [],
                "gist": "Hearing transcript volume I from rescued OCR pages.",
                "topics": ["hearing"],
            }
            specialist = None
        else:
            raise AssertionError(f"Unexpected doc text sent to infer_batch_fn: {doc_txt!r}")

        results.append(
            {
                "doc_key": ex["doc_key"],
                "dedup_key": ex["dedup_key"],
                "core": core,
                "specialist": specialist,
                "valid_json": True,
                "valid_schema": True,
            }
        )
    return results, {"batch_docs": len(examples)}


def test_lazy_imports_never_touch_student_or_mlx() -> None:
    assert "congress_docmeta.v7.student_train" not in sys.modules
    assert "congress_docmeta.v7.student_data" not in sys.modules
    assert "mlx" not in sys.modules
    assert "fast_qwen3" not in sys.modules
    assert sweep_mod is not None


def test_sweep_dedup_fanout_ocr_rescue_held_and_manifests(tmp_path: Path) -> None:
    arch = _build_synthetic_archive(tmp_path)
    out_dir = tmp_path / "sweep_out"

    plan = plan_sweep(
        body_text_root=arch["ssot_dir"],
        detail_parquet=arch["detail_pq"],
        details_parquet=arch["details_pq"],
        ocr_rescue_parquet=arch["rescue_pq"],
        handoff=arch["handoff_path"],
    )
    assert plan["total_rows"] == 8
    # held + refused + valid_empty = 3 deterministic rows; ocr-rescued becomes usable!
    assert plan["deterministic_rows"] == 3
    assert plan["inferred_rows"] == 5
    # 5 inferred rows, of which list_row 0 & 1 share (effective_body_sha, window, context) -> 4 unique tuples!
    assert plan["unique_dedup_tuples"] == 4
    assert plan["dedup_saved_rows"] == 1
    assert plan["window_source_counts"]["ocr_rescue_p15"] == 1
    assert plan["text_status_counts"]["held"] == 1
    assert plan["text_status_counts"]["refused"] == 1

    call_log: list[list[str]] = []
    run_res = run_sweep(
        body_text_root=arch["ssot_dir"],
        detail_parquet=arch["detail_pq"],
        details_parquet=arch["details_pq"],
        ocr_rescue_parquet=arch["rescue_pq"],
        handoff=arch["handoff_path"],
        out_dir=out_dir,
        run_name="v73b_test",
        chunk_size=2,
        infer_batch_fn=lambda batch, core_schema: _fake_infer_batch(batch, core_schema=core_schema, call_log=call_log),
    )
    assert run_res["total_rows"] == 8
    assert run_res["unique_dedup_tuples"] == 4
    assert run_res["newly_inferred_tuples"] == 4
    assert run_res["dedup_saved_rows"] == 1
    # 4 unique tuples in chunks of 2 -> exactly 2 inference batches, never 5 docs!
    assert [len(c) for c in call_log] == [2, 2]

    asm_res = assemble_from_sweep_dir(
        out_dir,
        run_name="v73b_test",
        base_url="https://example.org/releases/v7/",
        date_published="2026-11-27",
    )
    assert asm_res["rows"] == 8

    pq_path = out_dir / SIDECAR_FILENAME
    cr_path = out_dir / CROISSANT_FILENAME
    dc_path = out_dir / DCAT3_FILENAME
    assert pq_path.is_file() and cr_path.is_file() and dc_path.is_file()

    table = pq.read_table(pq_path)
    assert tuple(table.column_names) == REQUIRED_RELEASE_SIDECAR_COLUMNS
    assert validate_release_sidecar_table(table) == []

    rows_by_dk = {r["doc_key"]: r for r in table.to_pylist()}
    assert len(rows_by_dk) == 8

    # Verify dedup fan-out across pdf-a and pdf-b-dup (both share same prediction + crosswalks + specialist JSON).
    r_a = rows_by_dk[_dk("pdf-a")]
    r_b = rows_by_dk[_dk("pdf-b-dup")]
    assert r_a["primary_genre"] == "witness_testimony"
    assert r_b["primary_genre"] == "witness_testimony"
    assert r_a["text_window_spec"] == DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC
    assert r_a["text_window_sha256"] == r_b["text_window_sha256"]
    assert r_a["archive_document_kind"] == map_genre_to_document_kind("witness_testimony")
    assert r_a["crosswalk_congress_gov_types"] == map_genre_to_congress_gov("witness_testimony")
    assert r_a["crosswalk_docs_house_codes"] == map_genre_to_docs_house_gov("witness_testimony")
    assert r_a["crosswalk_lcgft_uris"] == map_genre_to_lcgft("witness_testimony")
    assert r_a["docmeta_source"] == "student_v7_3b:v73b_test"
    assert r_b["docmeta_source"] == "student_v7_3b:v73b_test"
    assert r_a["specialist_payload_json"] is not None
    assert json.loads(r_a["specialist_payload_json"])["personas"][0]["name"] == "Alice Chen"
    assert r_a["strict_v7_valid"] is True

    # Verify OCR-rescued doc became usable transcript, while held/refused/empty stayed deterministic non-usable!
    r_ocr = rows_by_dk[_dk("ocr-rescued")]
    assert r_ocr["status"] == "usable"
    assert r_ocr["primary_genre"] == "hearing_transcript"
    assert r_ocr["docmeta_source"] == "student_v7_3b:v73b_test"

    r_held = rows_by_dk[_dk("held")]
    assert r_held["status"] == "error_or_block"
    assert r_held["docmeta_source"] == "deterministic_v7:held"
    assert r_held["primary_genre"] is None
    assert r_held["archive_document_kind"] is None
    assert r_held["strict_v7_valid"] is True

    r_refused = rows_by_dk[_dk("refused")]
    assert r_refused["status"] == "error_or_block"
    assert r_refused["docmeta_source"] == "deterministic_v7:refused"

    r_empty = rows_by_dk[_dk("empty")]
    assert r_empty["status"] == "stub_or_blank"
    assert r_empty["docmeta_source"] == "deterministic_v7:valid_empty"

    # Verify Croissant & DCAT-3 manifests + exact SHA-256 and byte size match.
    actual_sha = sha256(pq_path.read_bytes()).hexdigest()
    actual_bytes = pq_path.stat().st_size
    assert asm_res["parquet_sha256"] == actual_sha
    assert asm_res["parquet_byte_size"] == actual_bytes

    croissant = json.loads(cr_path.read_text(encoding="utf-8"))
    assert validate_croissant_manifest(croissant, expected_columns=table.column_names) == []
    pq_dist = next(d for d in croissant["distribution"] if d["@id"] == "docmeta-v7-parquet")
    assert pq_dist["contentUrl"] == "https://example.org/releases/v7/docmeta_v7.parquet"
    assert pq_dist["sha256"] == actual_sha
    assert pq_dist["contentSize"] == f"{actual_bytes} B"

    dcat3 = json.loads(dc_path.read_text(encoding="utf-8"))
    assert validate_dcat3_catalog(dcat3) == []
    val_res = validate_sweep_outputs(out_dir)
    assert val_res["ok"] is True
    assert val_res["errors"] == []


def test_sweep_crash_and_resume_with_truncated_tail(tmp_path: Path) -> None:
    arch = _build_synthetic_archive(tmp_path)
    out_dir = tmp_path / "resume_sweep"

    # Crash on chunk 2 after chunk 1 (2 unique tuples) has flushed to disk.
    call_log_1: list[list[str]] = []
    with pytest.raises(RuntimeError, match="Simulated worker crash"):
        run_sweep(
            body_text_root=arch["ssot_dir"],
            detail_parquet=arch["detail_pq"],
            details_parquet=arch["details_pq"],
            ocr_rescue_parquet=arch["rescue_pq"],
            handoff=arch["handoff_path"],
            out_dir=out_dir,
            run_name="resume_run",
            chunk_size=2,
            infer_batch_fn=lambda batch, core_schema: _fake_infer_batch(
                batch, core_schema=core_schema, call_log=call_log_1, fail_on_call=2
            ),
        )
    assert [len(c) for c in call_log_1] == [2, 2]

    # Simulate partial crash-truncated trailing JSONL line on the shard.
    shard_file = sorted((out_dir / CHECKPOINTS_DIRNAME).glob("shard_*.jsonl"))[-1]
    with shard_file.open("a", encoding="utf-8") as fh:
        fh.write('{"dedup_key": "truncated_partial_line')

    # Re-running WITHOUT resume=True must fail closed.
    with pytest.raises(FileExistsError, match="Checkpoints already exist"):
        run_sweep(
            body_text_root=arch["ssot_dir"],
            detail_parquet=arch["detail_pq"],
            details_parquet=arch["details_pq"],
            out_dir=out_dir,
            run_name="resume_run",
            resume=False,
            infer_batch_fn=lambda batch, core_schema: _fake_infer_batch(
                batch, core_schema=core_schema, call_log=[]
            ),
        )

    # Resume with resume=True: only the remaining 2 unique tuples are inferred!
    call_log_2: list[list[str]] = []
    resumed = run_sweep(
        body_text_root=arch["ssot_dir"],
        detail_parquet=arch["detail_pq"],
        details_parquet=arch["details_pq"],
        ocr_rescue_parquet=arch["rescue_pq"],
        handoff=arch["handoff_path"],
        out_dir=out_dir,
        run_name="resume_run",
        chunk_size=2,
        resume=True,
        infer_batch_fn=lambda batch, core_schema: _fake_infer_batch(
            batch, core_schema=core_schema, call_log=call_log_2
        ),
    )
    assert resumed["reused_from_checkpoint_tuples"] == 2
    assert resumed["newly_inferred_tuples"] == 2
    assert resumed["checkpoint_state"]["truncated_tail_lines"] == 1
    assert [len(c) for c in call_log_2] == [2]

    # Re-running with resume=True once complete does zero inference calls.
    call_log_3: list[list[str]] = []
    noop = run_sweep(
        body_text_root=arch["ssot_dir"],
        detail_parquet=arch["detail_pq"],
        details_parquet=arch["details_pq"],
        ocr_rescue_parquet=arch["rescue_pq"],
        handoff=arch["handoff_path"],
        out_dir=out_dir,
        run_name="resume_run",
        resume=True,
        infer_batch_fn=lambda batch, core_schema: _fake_infer_batch(
            batch, core_schema=core_schema, call_log=call_log_3
        ),
    )
    assert noop["reused_from_checkpoint_tuples"] == 4
    assert noop["newly_inferred_tuples"] == 0
    assert call_log_3 == []


def test_fail_closed_identity_and_channel2_guards(tmp_path: Path) -> None:
    # 1. Forbidden Channel-2 keys
    with pytest.raises(ValueError, match="Forbidden context key"):
        sanitize_channel2_context({"filename": "HHRG-119-Wstate.pdf"})
    with pytest.raises(ValueError, match="Forbidden context key"):
        sanitize_channel2_context({"congress_gov_role": "Witness Statement"})
    with pytest.raises(ValueError, match="Unknown context key"):
        sanitize_channel2_context({"unexpected_key": "abc"})
    with pytest.raises(ValueError, match="Forbidden context key"):
        build_two_channel_prompt_and_hashes("Sample text", context={"filename": "trap.pdf"})

    # 2. Reject `doc:` prefixed doc_key in details
    bad_doc_pq = tmp_path / "bad_doc_prefix.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([_lk(1)], type=pa.binary(8)),
                "doc_key": pa.array(["doc:0000000000000001"], type=pa.string()),
                "saved_body": pa.array([_sha_bytes("b1")], type=pa.binary(32)),
            }
        ),
        bad_doc_pq,
    )
    with pytest.raises(ValueError, match="doc:"):
        load_details_index(bad_doc_pq)

    # 3. Reject blank / missing doc_key
    blank_doc_pq = tmp_path / "blank_doc.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([_lk(1)], type=pa.binary(8)),
                "doc_key": pa.array(["   "], type=pa.string()),
                "saved_body": pa.array([_sha_bytes("b1")], type=pa.binary(32)),
            }
        ),
        blank_doc_pq,
    )
    with pytest.raises(ValueError, match="non-empty string"):
        load_details_index(blank_doc_pq)

    # 4. Reject zeroed or missing saved_body
    zero_sb_pq = tmp_path / "zero_sb.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([_lk(1)], type=pa.binary(8)),
                "doc_key": pa.array([_dk("z")], type=pa.string()),
                "saved_body": pa.array([b"\x00" * 32], type=pa.binary(32)),
            }
        ),
        zero_sb_pq,
    )
    with pytest.raises(ValueError, match="zeroed 32-byte digest"):
        load_details_index(zero_sb_pq)

    null_sb_pq = tmp_path / "null_sb.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([_lk(1)], type=pa.binary(8)),
                "doc_key": pa.array([_dk("n")], type=pa.string()),
                "saved_body": pa.array([None], type=pa.binary(32)),
            }
        ),
        null_sb_pq,
    )
    with pytest.raises(ValueError, match="saved_body must be 32 raw bytes"):
        load_details_index(null_sb_pq)

    # 5. Reject duplicate (link_key, doc_key)
    dup_pq = tmp_path / "dup_pair.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([_lk(1), _lk(1)], type=pa.binary(8)),
                "doc_key": pa.array([_dk("dup"), _dk("dup")], type=pa.string()),
                "saved_body": pa.array([_sha_bytes("a"), _sha_bytes("a")], type=pa.binary(32)),
            }
        ),
        dup_pq,
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_details_index(dup_pq)

    # 6. Direct assemble_docmeta_v7_sidecar fails closed on bad doc_key / zeroed saved_body / bad Core payload
    bad_rows = [
        {
            "link_key": _lk(99),
            "doc_key": "doc:bad",
            "saved_body": _sha_bytes("x"),
            "text_window_sha256": sha256(b"x").hexdigest(),
            "dedup_key": compute_dedup_key(_sha_bytes("x").hex(), sha256(b"x").hexdigest(), sha256(b"").hexdigest()),
        }
    ]
    with pytest.raises(ValueError, match="doc:"):
        assemble_docmeta_v7_sidecar(bad_rows, {}, out_dir=tmp_path / "bad_asm")

    # 7. Reject ungrounded title_span and ungrounded nested specialist PersonaEntry.name_span
    arch = _build_synthetic_archive(tmp_path / "grounding_arch")

    def _bad_title_span_infer(batch: list[dict[str, Any]], **_: Any) -> list[dict[str, Any]]:
        return [
            {
                "doc_key": ex["doc_key"],
                "dedup_key": ex["dedup_key"],
                "core": {
                    "rationale": "Bad title span.",
                    "status": "usable",
                    "media_format": "prose",
                    "primary_genre": "witness_testimony",
                    "specialist_family": "testimony_bio_disclosure",
                    "verbatim_title": "Hallucinated Title",
                    "title_span": {"quote": "Hallucinated Title", "start": 0, "end": 18},
                },
            }
            for ex in batch
        ]

    with pytest.raises(ValueError, match="Ungrounded core.title_span"):
        run_sweep(
            body_text_root=arch["ssot_dir"],
            detail_parquet=arch["detail_pq"],
            details_parquet=arch["details_pq"],
            handoff=arch["handoff_path"],
            out_dir=tmp_path / "bad_span_out",
            infer_batch_fn=_bad_title_span_infer,
        )

    def _bad_persona_span_infer(batch: list[dict[str, Any]], **_: Any) -> list[dict[str, Any]]:
        return [
            {
                "doc_key": ex["doc_key"],
                "dedup_key": ex["dedup_key"],
                "core": {
                    "rationale": "Valid core with bad specialist persona span.",
                    "status": "usable",
                    "media_format": "prose",
                    "primary_genre": "witness_testimony",
                    "specialist_family": "testimony_bio_disclosure",
                },
                "specialist": {
                    "rationale": "Bad persona span.",
                    "personas": [
                        {
                            "name": "Ghost Person",
                            "name_span": {"quote": "Ghost Person", "start": 0, "end": 12},
                            "role": "witness",
                            "entity_type": "non_gov_person",
                        }
                    ],
                },
            }
            for ex in batch
        ]

    with pytest.raises(ValueError, match="Ungrounded specialist.personas\\[0\\].name_span"):
        run_sweep(
            body_text_root=arch["ssot_dir"],
            detail_parquet=arch["detail_pq"],
            details_parquet=arch["details_pq"],
            handoff=arch["handoff_path"],
            out_dir=tmp_path / "bad_persona_span_out",
            infer_batch_fn=_bad_persona_span_infer,
        )

    # 8. Reject forbidden Channel-2 override injected during run_sweep
    with pytest.raises(ValueError, match="Forbidden context key"):
        run_sweep(
            body_text_root=arch["ssot_dir"],
            detail_parquet=arch["detail_pq"],
            details_parquet=arch["details_pq"],
            handoff=arch["handoff_path"],
            out_dir=tmp_path / "bad_ctx_out",
            dry_run=True,
            context_overrides_by_doc_key={_dk("pdf-a"): {"congress_gov_role": "Witness Statement"}},
        )


def test_cli_plan_dry_run_assemble_validate_and_lazy_adapter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli = _load_cli_module()
    arch = _build_synthetic_archive(tmp_path)
    out_dir = tmp_path / "cli_out"

    # 1. plan
    rc_plan = cli.main(
        [
            "plan",
            "--body-text-root",
            str(arch["ssot_dir"]),
            "--detail-parquet",
            str(arch["detail_pq"]),
            "--details-parquet",
            str(arch["details_pq"]),
            "--ocr-rescue-parquet",
            str(arch["rescue_pq"]),
            "--handoff",
            str(arch["handoff_path"]),
        ]
    )
    assert rc_plan == 0

    # 2. run --dry-run (writes nothing to out_dir, never loads MLX)
    rc_dry = cli.main(
        [
            "run",
            "--body-text-root",
            str(arch["ssot_dir"]),
            "--detail-parquet",
            str(arch["detail_pq"]),
            "--details-parquet",
            str(arch["details_pq"]),
            "--ocr-rescue-parquet",
            str(arch["rescue_pq"]),
            "--handoff",
            str(arch["handoff_path"]),
            "--out-dir",
            str(out_dir),
            "--dry-run",
        ]
    )
    assert rc_dry == 0
    assert not (out_dir / CHECKPOINTS_DIRNAME).exists()

    # 3. real CLI run -> assemble -> validate using stubbed lazy student_train/student_data modules
    fake_student_data = ModuleType("congress_docmeta.v7.student_data")
    fake_student_data.COMPACT_STAGE1_SYSTEM_PROMPT = "FAKE_STAGE1_PROMPT"
    fake_student_train = ModuleType("congress_docmeta.v7.student_train")

    stub_calls: list[dict[str, Any]] = []

    def _stub_run_qwen3_inference_batch(
        examples: list[dict[str, Any]],
        *,
        core_schema: dict[str, Any],
        lora_adapter: str | Path | None = None,
        model_dir: str = "4b",
        max_tokens: int = 640,
        batch_size: int = 8,
        chunk_size: int = 64,
        out_jsonl: str | Path | None = None,
        check_preflight: bool = True,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        assert lora_adapter is not None
        assert all(ex["system_prompt"] == "FAKE_STAGE1_PROMPT" for ex in examples)
        stub_calls.append({"n": len(examples), "model_dir": model_dir, "chunk_size": chunk_size, "check_preflight": check_preflight})
        preds, stats = _fake_infer_batch(
            [{**ex, "dedup_key": ex["doc_key"]} for ex in examples],
            core_schema=core_schema,
            call_log=[],
        )
        if out_jsonl is not None:
            p = Path(out_jsonl)
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("w", encoding="utf-8") as fh:
                for rec in preds:
                    fh.write(json.dumps(rec) + "\n")
        return preds, stats

    fake_student_train.run_qwen3_inference_batch = _stub_run_qwen3_inference_batch
    monkeypatch.setitem(sys.modules, "congress_docmeta.v7.student_data", fake_student_data)
    monkeypatch.setitem(sys.modules, "congress_docmeta.v7.student_train", fake_student_train)

    adapter_dir = tmp_path / "fake_adapter"
    adapter_dir.mkdir()

    rc_run = cli.main(
        [
            "run",
            "--body-text-root",
            str(arch["ssot_dir"]),
            "--detail-parquet",
            str(arch["detail_pq"]),
            "--details-parquet",
            str(arch["details_pq"]),
            "--ocr-rescue-parquet",
            str(arch["rescue_pq"]),
            "--handoff",
            str(arch["handoff_path"]),
            "--lora-adapter",
            str(adapter_dir),
            "--run-name",
            "cli_stub_run",
            "--out-dir",
            str(out_dir),
            "--chunk-size",
            "2",
            "--skip-preflight",
        ]
    )
    assert rc_run == 0
    assert stub_calls == [{"n": 4, "model_dir": "4b", "chunk_size": 2, "check_preflight": False}]

    rc_asm = cli.main(
        [
            "assemble",
            "--out-dir",
            str(out_dir),
            "--run-name",
            "cli_stub_run",
            "--base-url",
            "https://congressional.tech/releases/test-v7",
        ]
    )
    assert rc_asm == 0

    rc_val = cli.main(["validate", "--out-dir", str(out_dir)])
    assert rc_val == 0

    # Tamper Croissant sha256 -> CLI validate MUST return non-zero!
    cr_path = out_dir / CROISSANT_FILENAME
    cr_obj = json.loads(cr_path.read_text(encoding="utf-8"))
    cr_obj["distribution"][0]["sha256"] = "0" * 64
    cr_path.write_text(json.dumps(cr_obj), encoding="utf-8")
    rc_bad_val = cli.main(["validate", "--out-dir", str(out_dir)])
    assert rc_bad_val == 1

    # Also test CLI returns non-zero when --limit is negative or --lora-adapter missing on non-dry-run.
    rc_no_adapter = cli.main(
        [
            "run",
            "--body-text-root",
            str(arch["ssot_dir"]),
            "--detail-parquet",
            str(arch["detail_pq"]),
            "--out-dir",
            str(tmp_path / "fail_out"),
        ]
    )
    assert rc_no_adapter == 1


def test_preextract_non_usable_optional_shortcut(tmp_path: Path) -> None:
    root = tmp_path / "pre_arch"
    root.mkdir()
    waf_txt = "403 Forbidden\nAttention Required! | Cloudflare\nRequest blocked by security rules."
    sb_waf = _sha_bytes("waf-body")
    sha_waf = sha256(waf_txt.encode("utf-8")).digest()

    exp_pq = root / "export.parquet"
    pq.write_table(
        pa.table(
            {
                "saved_body": pa.array([sb_waf], type=pa.binary(32)),
                "text": pa.array([waf_txt], type=pa.string()),
                "page_offsets": pa.array([[0]], type=pa.list_(pa.int32())),
                "text_sha256": pa.array([sha_waf], type=pa.binary(32)),
            }
        ),
        exp_pq,
    )
    det_pq = root / "detail.parquet"
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([_lk(10)], type=pa.binary(8)),
                "doc_key": pa.array([_dk("waf")], type=pa.string()),
                "saved_body": pa.array([sb_waf], type=pa.binary(32)),
                "filename": pa.array(["blocked.html"], type=pa.string()),
                "title": pa.array(["Blocked"], type=pa.string()),
                "format": pa.array(["html"], type=pa.string()),
                "congress": pa.array([119], type=pa.int16()),
                "chambers": pa.array([["house"]], type=pa.list_(pa.string())),
                "committee_keys": pa.array([["hsif00"]], type=pa.list_(pa.string())),
                "document_date": pa.array(["2026-01-01"], type=pa.string()),
            }
        ),
        det_pq,
    )
    (root / "current.json").write_text(
        json.dumps(
            {
                "rows": 1,
                "bytes": exp_pq.stat().st_size,
                "sha256": sha256(exp_pq.read_bytes()).hexdigest(),
                "footer_sha256": footer_sha256(exp_pq),
                "detail": {
                    "size": det_pq.stat().st_size,
                    "sha256": sha256(det_pq.read_bytes()).hexdigest(),
                },
            }
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "pre_out"
    called: list[int] = []

    def _never_called(batch: list[dict[str, Any]], **_: Any) -> list[dict[str, Any]]:
        called.append(len(batch))
        return []

    res = run_sweep(
        body_text_root=root,
        detail_parquet=det_pq,
        out_dir=out_dir,
        run_name="pre_test",
        preextract_non_usable=True,
        infer_batch_fn=_never_called,
    )
    assert called == []
    assert res["deterministic_rows"] == 1
    assert res["inferred_rows"] == 0
    asm = assemble_from_sweep_dir(out_dir, run_name="pre_test")
    assert asm["status_counts"] == {"error_or_block": 1}
    assert validate_sweep_outputs(out_dir)["ok"] is True
    assert codebook_version()

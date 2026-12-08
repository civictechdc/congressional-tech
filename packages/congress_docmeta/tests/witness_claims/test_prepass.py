"""Offline unit tests for incremental zero-LLM witness corpus pre-pass (`witness_claims.prepass`).

Covers:
1. Enclave boundary guards (git repo & symlink refusal, 0o700/0o600 permissions, atomic .tmp cleanup)
2. Step 1 AcroForm pre-pass (fillable widget recovery, multi-row tables, explicit N/A, substantive flags,
   transient 5xx retry/backoff, single-doc HTTP failure isolation, read-only extra cache, multiprocess parsing)
3. Incremental rerun reuse & byte-determinism (unchanged docs are NOT re-fetched; incremental == from-scratch bytes)
4. HMAC key-fingerprint safety (rotating .internal_hmac_key forces clean full recomputation, zero key mixing)
5. Pinned Arrow schemas (zero list<null>, even on empty tables), audience="internal_evidence_only",
   export_odcs separation compatibility, zero raw PII in receipt JSON, manifest tamper check, and CLI E2E
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
from typing import Any
import urllib.error
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from congress_docmeta.witness_claims import PDF_TEXT_VERSION, export_odcs, pii, prepass


# --- Synthetic Offline Fixture Builders ---


def _build_pdf(
    *,
    text_fields: dict[str, str] | None = None,
    buttons: dict[str, tuple[str, str]] | None = None,
    pages: int = 1,
    include_sig: bool = False,
) -> bytes:
    """Create a valid in-memory PDF (optional AcroForm widgets) using BSD-3-Clause `pypdf`."""
    writer = PdfWriter()
    first_page = writer.add_blank_page(width=612, height=792)
    for _ in range(max(0, pages - 1)):
        writer.add_blank_page(width=612, height=792)

    if text_fields or buttons or include_sig:
        annots = ArrayObject()
        fields = ArrayObject()
        y = 700.0
        for name, val in (text_fields or {}).items():
            widget = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Widget"),
                    NameObject("/FT"): NameObject("/Tx"),
                    NameObject("/T"): TextStringObject(name),
                    NameObject("/V"): TextStringObject(val),
                    NameObject("/Rect"): ArrayObject(
                        [FloatObject(50), FloatObject(y), FloatObject(500), FloatObject(y + 18)]
                    ),
                }
            )
            ref = writer._add_object(widget)
            annots.append(ref)
            fields.append(ref)
            y -= 26.0

        for name, (v_state, as_state) in (buttons or {}).items():
            widget = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Widget"),
                    NameObject("/FT"): NameObject("/Btn"),
                    NameObject("/T"): TextStringObject(name),
                    NameObject("/V"): NameObject(v_state),
                    NameObject("/AS"): NameObject(as_state),
                    NameObject("/Rect"): ArrayObject(
                        [FloatObject(50), FloatObject(y), FloatObject(64), FloatObject(y + 14)]
                    ),
                }
            )
            ref = writer._add_object(widget)
            annots.append(ref)
            fields.append(ref)
            y -= 22.0

        if include_sig:
            sig_val = DictionaryObject({NameObject("/Type"): NameObject("/Sig")})
            sig_widget = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Widget"),
                    NameObject("/FT"): NameObject("/Sig"),
                    NameObject("/T"): TextStringObject("ENVELOPEID_OFFLINE_TEST"),
                    NameObject("/V"): sig_val,
                    NameObject("/Rect"): ArrayObject(
                        [FloatObject(50), FloatObject(50), FloatObject(200), FloatObject(80)]
                    ),
                }
            )
            ref = writer._add_object(sig_widget)
            annots.append(ref)
            fields.append(ref)

        first_page[NameObject("/Annots")] = annots
        writer._root_object[NameObject("/AcroForm")] = DictionaryObject(
            {NameObject("/Fields"): fields, NameObject("/SigFlags"): NumberObject(0)}
        )

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _write_synthetic_corpus(
    base_dir: Path,
    docs: list[dict[str, Any]],
    *,
    write_manifest: bool = True,
    binary_body_sha_in_body_text: bool = True,
) -> tuple[Path, Path]:
    """Write release Parquets (`detail`, `witnesses`, `people`, optional `manifest.json`) and `body_text`."""
    release_dir = base_dir / "release"
    body_dir = base_dir / "body_text"
    release_dir.mkdir(parents=True, exist_ok=True)
    body_dir.mkdir(parents=True, exist_ok=True)

    detail_rows: list[dict[str, Any]] = []
    witnesses_by_key: dict[str, dict[str, Any]] = {}
    people_by_key: dict[str, dict[str, Any]] = {}
    body_rows: dict[str, dict[str, Any]] = {}

    for idx, d in enumerate(docs):
        sha_hex = d["body_sha"]
        link_hex = d.get("link_key") or f"{idx + 1:032x}"
        wks = list(d["witness_keys"])
        kind_tag = "witness-biography" if d["kind"] == "bio" else "testimony-disclosure"
        detail_rows.append(
            {
                "link_key": bytes.fromhex(link_hex),
                "saved_body": bytes.fromhex(sha_hex),
                "filename": d.get("filename", f"HHRG-{d['congress']}-JU00-{d['kind'].upper()}-{idx}.pdf"),
                "congress": int(d["congress"]),
                "document_date": d.get("document_date", "2024-05-10"),
                "witness_keys": wks,
                "document_kind": [kind_tag],
                "format": "pdf",
                "hidden": False,
            }
        )
        is_member = bool(d.get("member", False))
        for j, wk in enumerate(wks):
            pk = d.get("person_key") or f"person_{wk}"
            if wk not in witnesses_by_key:
                witnesses_by_key[wk] = {
                    "witness_key": wk,
                    "person_key": None if d.get("missing_person_key") else pk,
                    "name": d.get("witness_name", f"Witness {idx}_{j}"),
                    "bioguide_id": "M000001" if is_member else None,
                    "matched_bioguide_id": None,
                }
            if not d.get("missing_person_key") and pk not in people_by_key:
                people_by_key[pk] = {
                    "person_key": pk,
                    "name": d.get("witness_name", f"Witness {idx}_{j}"),
                    "bioguide_id": "M000001" if is_member else None,
                }

        if d.get("body_text") is not None and sha_hex not in body_rows:
            txt = str(d["body_text"])
            offs = list(d.get("page_offsets") or [0])
            ocrs = list(d.get("ocr_pages") or [])
            t_sha = hashlib.sha256(txt.encode("utf-8")).digest()
            body_rows[sha_hex] = {
                "body_sha": bytes.fromhex(sha_hex) if binary_body_sha_in_body_text else sha_hex,
                "parser": "pdf_text",
                "parser_version": d.get("parser_version", PDF_TEXT_VERSION),
                "text": txt,
                "page_offsets": offs,
                "ocr_pages": ocrs,
                "text_sha256": t_sha if binary_body_sha_in_body_text else t_sha.hex(),
            }

    detail_schema = pa.schema(
        [
            ("link_key", pa.binary()),
            ("saved_body", pa.binary()),
            ("filename", pa.string()),
            ("congress", pa.int32()),
            ("document_date", pa.string()),
            ("witness_keys", pa.list_(pa.string())),
            ("document_kind", pa.list_(pa.string())),
            ("format", pa.string()),
            ("hidden", pa.bool_()),
        ]
    )
    witness_schema = pa.schema(
        [
            ("witness_key", pa.string()),
            ("person_key", pa.string()),
            ("name", pa.string()),
            ("bioguide_id", pa.string()),
            ("matched_bioguide_id", pa.string()),
        ]
    )
    people_schema = pa.schema(
        [
            ("person_key", pa.string()),
            ("name", pa.string()),
            ("bioguide_id", pa.string()),
        ]
    )
    body_sha_type = pa.binary() if binary_body_sha_in_body_text else pa.string()
    body_schema = pa.schema(
        [
            ("body_sha", body_sha_type),
            ("parser", pa.string()),
            ("parser_version", pa.string()),
            ("text", pa.string()),
            ("page_offsets", pa.list_(pa.int64())),
            ("ocr_pages", pa.list_(pa.int32())),
            ("text_sha256", body_sha_type),
        ]
    )

    pq.write_table(pa.Table.from_pylist(detail_rows, schema=detail_schema), release_dir / "detail.parquet")
    pq.write_table(
        pa.Table.from_pylist(list(witnesses_by_key.values()), schema=witness_schema),
        release_dir / "witnesses.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(list(people_by_key.values()), schema=people_schema),
        release_dir / "people.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(list(body_rows.values()), schema=body_schema),
        body_dir / "part-000.parquet",
    )

    if write_manifest:
        files_meta = []
        for tname in ("detail.parquet", "witnesses.parquet", "people.parquet"):
            p = release_dir / tname
            raw = p.read_bytes()
            files_meta.append(
                {
                    "name": tname,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size": len(raw),
                    "rows": pq.ParquetFile(p).metadata.num_rows,
                }
            )
        (release_dir / "manifest.json").write_text(
            json.dumps({"release_id": "test-release-001", "files": files_meta}, indent=2),
            encoding="utf-8",
        )

    return release_dir, body_dir / "*.parquet"


class _FakeHttpResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_mock_urlopen(
    pdf_by_sha: dict[str, bytes],
    *,
    fail_once_503: set[str] | None = None,
    always_404: set[str] | None = None,
):
    """Build an offline mock for `urllib.request.urlopen` recording calls & User-Agent headers."""
    calls: list[dict[str, Any]] = []
    seen_503: set[str] = set()
    fail_once = set(fail_once_503 or ())
    perm_404 = set(always_404 or ())

    def _fake_urlopen(req, timeout=30.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        headers = dict(req.header_items()) if hasattr(req, "header_items") else {}
        sha = Path(url).name.removesuffix(".gz").lower()
        calls.append({"sha": sha, "url": url, "headers": headers, "timeout": timeout})

        if sha in perm_404 or sha not in pdf_by_sha:
            raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=None)
        if sha in fail_once and sha not in seen_503:
            seen_503.add(sha)
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", hdrs=None, fp=None)
        return _FakeHttpResponse(gzip.compress(pdf_by_sha[sha]))

    return _fake_urlopen, calls


# --- 1. Enclave Guards, Symlink Rejection, Permissions & Atomic Cleanup ---


def test_enclave_guard_refuses_git_repo_and_symlinks_and_enforces_modes(tmp_path: Path):
    # Real git checkout root (this repo worktree) must be refused.
    repo_root = Path(__file__).resolve().parents[4]
    with pytest.raises(ValueError, match="git repository"):
        prepass.ensure_safe_enclave_dir(repo_root / "bad_prepass_out", label="--out")

    # Synthetic git repo (directory .git AND worktree file .git) must be refused.
    fake_repo = tmp_path / "fake_git_repo"
    (fake_repo / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="git repository"):
        prepass.ensure_safe_enclave_dir(fake_repo / "out", label="--out")

    fake_wt = tmp_path / "fake_worktree"
    fake_wt.mkdir()
    (fake_wt / ".git").write_text("gitdir: /somewhere/else\n", encoding="utf-8")
    with pytest.raises(ValueError, match="git repository"):
        prepass.ensure_safe_enclave_dir(fake_wt / "pdf_cache", label="--pdf-cache")

    # Symlink pointing into a git repo must be refused (both leaf and nested child).
    link_into_git = tmp_path / "link_into_git"
    link_into_git.symlink_to(fake_repo)
    with pytest.raises(ValueError, match="symlinked|git repository"):
        prepass.ensure_safe_enclave_dir(link_into_git, label="--out")
    with pytest.raises(ValueError, match="git repository"):
        prepass.ensure_safe_enclave_dir(link_into_git / "nested_out", label="--out")

    # Symlink living inside a git repo pointing OUTSIDE must also be refused.
    outside_target = tmp_path / "outside_target"
    outside_target.mkdir()
    escape_link = fake_repo / "escape_link"
    escape_link.symlink_to(outside_target)
    with pytest.raises(ValueError, match="git repository|symlinked"):
        prepass.ensure_safe_enclave_dir(escape_link / "child", label="--out")

    # Symlinked leaf directory even outside git must be refused.
    outside_link = tmp_path / "outside_link"
    outside_link.symlink_to(outside_target)
    with pytest.raises(ValueError, match="symlinked"):
        prepass.ensure_safe_enclave_dir(outside_link, label="--out")

    # Valid enclave directory outside git is created with strict 0o700 mode.
    good_dir = prepass.ensure_safe_enclave_dir(tmp_path / "good_enclave", label="--out")
    assert stat.S_IMODE(good_dir.stat().st_mode) == 0o700

    # Refuses overwriting a symlinked output file.
    real_file = tmp_path / "real.parquet"
    real_file.write_bytes(b"original")
    sym_file = good_dir / "acroform_prepass.parquet"
    sym_file.symlink_to(real_file)
    empty_tbl = pa.Table.from_pylist([], schema=prepass.ACROFORM_PREPASS_SCHEMA)
    with pytest.raises(ValueError, match="symlinked file"):
        prepass._write_parquet_atomic(empty_tbl, sym_file)
    assert real_file.read_bytes() == b"original"


def test_atomic_write_cleans_up_tmp_on_error_and_sets_0600(tmp_path: Path):
    out_dir = prepass.ensure_safe_enclave_dir(tmp_path / "enclave")
    target = out_dir / "acroform_prepass.parquet"
    tbl = pa.Table.from_pylist([], schema=prepass.ACROFORM_PREPASS_SCHEMA)

    # First write succeeds with 0o600 and zero leftover .tmp files.
    info = prepass._write_parquet_atomic(tbl, target, mode=0o600)
    assert info["mode"] == "0o600"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    original_bytes = target.read_bytes()
    assert list(out_dir.glob("*.tmp")) == []

    # Simulated failure mid-write cleans up .tmp and leaves previous file intact.
    with patch.object(pq, "write_table", side_effect=RuntimeError("disk full simulated")):
        with pytest.raises(RuntimeError, match="disk full simulated"):
            prepass._write_parquet_atomic(tbl, target, mode=0o600)
    assert list(out_dir.glob("*.tmp")) == []
    assert target.read_bytes() == original_bytes

    # Same atomic cleanup guarantee for JSON receipt writes.
    json_target = out_dir / "prepass_receipt.json"
    with patch("os.replace", side_effect=OSError("simulated replace failure")):
        with pytest.raises(OSError, match="simulated replace failure"):
            prepass._write_json_atomic({"ok": True}, json_target, mode=0o600)
    assert list(out_dir.glob("*.tmp")) == []
    assert not json_target.exists()


# --- 2. Full AcroForm Pre-Pass, Retry/Isolation, Extra Cache & Multiprocess Parsing ---


def test_full_prepass_acroform_recovery_na_flags_isolation_and_dedupe(tmp_path: Path):
    # Doc 1: Substantive fillable AcroForm TTF (grants + foreign + fiduciary + multi-row table + checkboxes + PII)
    pdf_substantive = _build_pdf(
        text_fields={
            "Witness Name": "Dr. Elena Vance",
            "Position/Title": "Chief Scientist",
            "Entity/Entities Representing": "Pacific Climate Lab",
            "Fiduciary": "Board Member, Clean Grid Alliance",
            "Federal agencyRow1": "Department of Energy",
            "Federal grant contractRow1": "DE-SC0099999",
            "Dollar valueRow1": "$950,000",
            "Foreign governmentRow1": "Ministry of Science of Norway",
            "Dollar valueRow1_2": "$120,000",
            "Date": "04/15/2025",
            "Notes": "Office: 1428 Maple Crest Drive, Bethesda, MD 20814 | cell (202) 555-0188 | evance@pacificlab.org",
        },
        buttons={
            "Entity Type": ("/Non-governmental", "/Non-governmental"),
            "Written Statement": ("/Yes", "/Yes"),
            "Curriculum Vitae": ("/Off", "/Off"),
        },
        include_sig=True,
    )
    sha_sub = hashlib.sha256(pdf_substantive).hexdigest()

    # Doc 2: Explicit N/A fillable AcroForm TTF (retries once after HTTP 503!)
    pdf_na = _build_pdf(
        text_fields={
            "Witness Name": "Prof. Marcus Sterling",
            "Position/Title": "Professor of Economics",
            "Fiduciary": "No",
            "Federal Grants": "None",
            "Foreign Payments": "N/A",
            "Date": "05/20/2025",
        },
        buttons={"Written Statement": ("/Yes", "/Yes")},
    )
    sha_na = hashlib.sha256(pdf_na).hexdigest()

    # Doc 3: Fillable AcroForm pre-seeded in read-only --extra-pdf-cache (zero HTTP call!)
    pdf_cached = _build_pdf(
        text_fields={
            "Witness Name": "Ada Lovelace",
            "Position/Title": "Director",
            "Federal Grants": "NSF Award DMS-2012345 $400,000 FY2024",
            "Foreign Payments": "None",
            "Fiduciary": "None",
            "Date": "06/01/2025",
        },
    )
    sha_cached = hashlib.sha256(pdf_cached).hexdigest()

    # Doc 4: HTTP 404 failure (must isolate cleanly without aborting healthy siblings!)
    sha_missing = "4" * 64

    # Doc 5: C118 >=12-page bundled Bio packet with rich PII + career signals (tests packet.slice_packet + dedupe)
    bio_pages = [
        f"Page {i}. Mr. Chairman and Ranking Member, thank you for the opportunity to testify on policy {i}.\n"
        for i in range(1, 11)
    ]
    bio_pages.append(
        "Curriculum Vitae and Witness Biography of Jordan Rivera\n"
        "Work email: jrivera@brookings.edu | Personal: jordan.personal@gmail.com | Cell: (202) 555-0199\n"
        "Home Address: 1428 Maple Crest Drive, Bethesda, MD 20814\n"
        "DOB: March 14, 1978 | SSN: 123-45-6789\n"
        "ORCID: 0000-0002-1825-0097 | Admitted to the Maryland State Bar in 2011.\n"
        "Served as Senior Fellow in Washington, DC (2015-2024).\n"
    )
    bio_pages.append("Appendix: References.\n")
    bio_offsets: list[int] = []
    pos = 0
    for pg in bio_pages:
        bio_offsets.append(pos)
        pos += len(pg.encode("utf-8"))
    bio_text = "".join(bio_pages)
    sha_bio = hashlib.sha256(b"synthetic-bio-pdf").hexdigest()

    # Doc 6: Member of Congress bio (MUST be excluded from eligible dedupe signals!)
    sha_moc = hashlib.sha256(b"synthetic-moc-bio").hexdigest()

    # Doc 7: C117 TTF (excluded from C118+ AcroForm pre-pass, INCLUDED in C113+ dedupe signals!)
    sha_c117 = hashlib.sha256(b"synthetic-c117-ttf").hexdigest()

    corpus_dir = tmp_path / "corpus"
    release_dir, body_glob = _write_synthetic_corpus(
        corpus_dir,
        [
            {
                "body_sha": sha_sub,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["1111111111111111", "2222222222222222"],
                "body_text": "Truth in Testimony Disclosure Form\nWitness Name:\nFederal Grants:\n",
            },
            {
                "body_sha": sha_na,
                "kind": "ttf",
                "congress": 119,
                "witness_keys": ["3333333333333333"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
            {
                "body_sha": sha_cached,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["4444444444444444"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
            {
                "body_sha": sha_missing,
                "kind": "ttf",
                "congress": 119,
                "witness_keys": ["5555555555555555"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
            {
                "body_sha": sha_bio,
                "kind": "bio",
                "congress": 118,
                "witness_keys": ["6666666666666666"],
                "body_text": bio_text,
                "page_offsets": bio_offsets,
                "ocr_pages": [11],
            },
            {
                "body_sha": sha_moc,
                "kind": "bio",
                "congress": 118,
                "witness_keys": ["7777777777777777"],
                "member": True,
                "body_text": "Rep. Jane Member biography rep@house.gov",
            },
            {
                "body_sha": sha_c117,
                "kind": "ttf",
                "congress": 117,
                "witness_keys": ["8888888888888888"],
                "body_text": "Truth in Testimony Form 2022 analyst@heritage.org Arlington, VA",
            },
        ],
    )

    extra_cache = tmp_path / "readonly_extra_cache"
    extra_cache.mkdir()
    (extra_cache / f"{sha_cached}.pdf").write_bytes(pdf_cached)

    out_dir = tmp_path / "enclave_out"
    pdf_cache = tmp_path / "enclave_pdf_cache"
    fake_urlopen, calls = _make_mock_urlopen(
        {sha_sub: pdf_substantive, sha_na: pdf_na},
        fail_once_503={sha_na},
        always_404={sha_missing},
    )

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        receipt = prepass.run_prepass(
            release_dir=release_dir,
            body_text_glob=body_glob,
            out_dir=out_dir,
            pdf_cache_dir=pdf_cache,
            extra_pdf_cache_dirs=[extra_cache],
            min_congress=118,
            http_workers=4,
            parse_workers=2,  # Exercises real ProcessPoolExecutor path with 3 fetched/cached PDFs!
            max_retries=2,
            retry_backoff_s=0.0,
        )

    # Explicit User-Agent verified on every HTTP call; sha_cached never hit HTTP!
    fetched_shas = [c["sha"] for c in calls]
    assert sha_cached not in fetched_shas
    assert fetched_shas.count(sha_na) == 2  # 1 transient 503 + 1 retry success
    assert fetched_shas.count(sha_sub) == 1
    assert fetched_shas.count(sha_missing) == 1  # 404 is permanent -> zero retries
    for c in calls:
        assert any(k.lower() == "user-agent" and v for k, v in c["headers"].items())

    # Enclave permissions: dirs 0o700, all outputs + key + cached PDFs 0o600.
    assert stat.S_IMODE(out_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(pdf_cache.stat().st_mode) == 0o700
    assert stat.S_IMODE((out_dir / ".internal_hmac_key").stat().st_mode) == 0o600
    assert stat.S_IMODE((pdf_cache / f"{sha_sub}.pdf").stat().st_mode) == 0o600
    for fname in (
        prepass.ACROFORM_PREPASS_FILENAME,
        prepass.ACROFORM_RENDERED_BLOCKS_FILENAME,
        prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME,
        prepass.PREPASS_RECEIPT_FILENAME,
    ):
        assert stat.S_IMODE((out_dir / fname).stat().st_mode) == 0o600
    # Read-only extra cache was NOT mutated.
    assert sorted(p.name for p in extra_cache.iterdir()) == [f"{sha_cached}.pdf"]

    # Step 1 AcroForm assertions (4 C118+ TTFs: 3 ok + 1 isolated fetch_error; C117 excluded).
    acro_tbl = pq.read_table(out_dir / prepass.ACROFORM_PREPASS_FILENAME)
    assert acro_tbl.schema == prepass.ACROFORM_PREPASS_SCHEMA
    by_sha = {r["body_sha"]: r for r in acro_tbl.to_pylist()}
    assert set(by_sha) == {sha_sub, sha_na, sha_cached, sha_missing}

    # Sorted deterministically by body_sha.
    assert acro_tbl.column("body_sha").to_pylist() == sorted(by_sha)

    sub_row = by_sha[sha_sub]
    assert sub_row["fetch_status"] == "ok"
    assert sub_row["has_acroform"] is True
    assert sub_row["is_explicit_na"] is False
    assert sub_row["has_substantive_grant"] is True
    assert sub_row["has_substantive_foreign"] is True
    assert sub_row["has_substantive_fiduciary"] is True
    assert sub_row["has_substantive_any"] is True
    assert sub_row["grant_table_rows"] == 1
    assert sub_row["foreign_table_rows"] == 1
    assert sub_row["has_signature_date"] is True
    assert sub_row["entity_type"] == "Non-governmental"
    assert sub_row["checkbox_states_recovered_count"] >= 2
    assert sub_row["missing_from_body_text_count"] > 0
    assert sub_row["has_rendered_acroform_block"] is True

    na_row = by_sha[sha_na]
    assert na_row["fetch_status"] == "ok"
    assert na_row["is_explicit_na"] is True
    assert na_row["na_reason"] == "acroform_explicit_na"
    assert na_row["has_substantive_any"] is False

    err_row = by_sha[sha_missing]
    assert err_row["fetch_status"] == "fetch_error"
    assert "HTTPError:404" in (err_row["fetch_error"] or "")
    assert err_row["is_explicit_na"] is False
    assert err_row["na_reason"] == "acroform_not_inspected"
    assert err_row["acroform_checked"] is False

    # Rendered blocks table: pinned schema + strict audience="internal_evidence_only".
    blk_tbl = pq.read_table(out_dir / prepass.ACROFORM_RENDERED_BLOCKS_FILENAME)
    assert blk_tbl.schema == prepass.ACROFORM_RENDERED_BLOCKS_SCHEMA
    assert set(blk_tbl.column("audience").to_pylist()) == {"internal_evidence_only"}
    blk_by_sha = {r["body_sha"]: r["rendered_acroform_block"] for r in blk_tbl.to_pylist()}
    assert set(blk_by_sha) == {sha_sub, sha_na, sha_cached}
    assert "DE-SC0099999" in blk_by_sha[sha_sub]
    assert "Ministry of Science of Norway" in blk_by_sha[sha_sub]

    # Step 2 Internal Dedupe Signals: pinned schema, audience, AcroForm join lift, >=10pp windowing, MoC excluded.
    dedupe_tbl = pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME)
    assert dedupe_tbl.schema.remove_metadata() == pii.INTERNAL_DEDUPE_SIGNALS_SCHEMA
    assert set(dedupe_tbl.column("audience").to_pylist()) == {"internal_evidence_only"}
    dedupe_rows = dedupe_tbl.to_pylist()
    # 6 eligible non-MoC bodies: sha_sub (2 witness keys) + sha_na + sha_cached + sha_missing + sha_bio + sha_c117 = 7 pairs
    assert len(dedupe_rows) == 7
    assert sha_moc not in {r["body_sha"] for r in dedupe_rows}
    assert sha_c117 in {r["body_sha"] for r in dedupe_rows}

    # AcroForm block joined onto sha_sub lifted evance@pacificlab.org + phone + address + Bethesda, MD!
    sub_dedupe = [r for r in dedupe_rows if r["body_sha"] == sha_sub]
    assert len(sub_dedupe) == 2
    assert sub_dedupe[0]["work_email_domains"] == ["pacificlab.org"]
    assert len(sub_dedupe[0]["email_hmacs"]) == 1
    assert len(sub_dedupe[0]["phone_hmacs"]) == 1
    assert len(sub_dedupe[0]["address_hmacs"]) >= 1
    assert "Bethesda, MD" in sub_dedupe[0]["work_city_states"]

    # Bio >=10pp packet was windowed and extracted all signals without leaking raw PII.
    bio_dedupe = next(r for r in dedupe_rows if r["body_sha"] == sha_bio)
    assert bio_dedupe["work_email_domains"] == ["brookings.edu"]
    assert bio_dedupe["has_consumer_email"] is True
    assert bio_dedupe["has_dob"] is True
    assert bio_dedupe["has_ssn"] is True
    assert bio_dedupe["orcids"] == ["0000-0002-1825-0097"]
    assert any("Maryland State Bar" in b for b in bio_dedupe["bar_admissions"])
    assert 2011 in bio_dedupe["career_years"]

    # Compatible with export_odcs separation check!
    pub_dir = tmp_path / "public_export_check"
    pub_dir.mkdir()
    sep = export_odcs.verify_internal_dedupe_separation(
        pub_dir, internal_dedupe_path=out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME
    )
    assert sep["public_dir_clean"] is True
    assert sep["internal_dedupe_checked"] is True
    assert sep["internal_dedupe_rows"] == 7

    # Receipt checks: zero LLM calls, accurate counts, ZERO raw PII in receipt JSON or acroform_prepass.parquet!
    assert receipt["llm_calls"] == 0
    assert receipt["llm_spend_usd"] == 0.0
    assert receipt["acroform_prepass_all"]["fetched_and_verified_ok"] == 3
    assert receipt["acroform_prepass_all"]["fetch_errors"] == 1
    assert receipt["acroform_prepass_all"]["explicit_na_count"] == 1
    assert receipt["acroform_prepass_all"]["false_na_violations"] == 0
    assert receipt["pdf_fetch_cache_stats"]["reused_from_extra_cache"] == 1
    assert receipt["internal_dedupe_signals"]["packet_windowed_ge10pp_docs"] == 1
    assert receipt["internal_dedupe_signals"]["acroform_incremental_signal_lift_docs"]["any_contact_or_city"] >= 1

    receipt_raw = (out_dir / prepass.PREPASS_RECEIPT_FILENAME).read_text(encoding="utf-8")
    acro_json = json.dumps(acro_tbl.to_pylist())
    dedupe_json = json.dumps(dedupe_rows)
    for raw_pii in (
        "evance@pacificlab.org",
        "jrivera@brookings.edu",
        "jordan.personal@gmail.com",
        "555-0188",
        "555-0199",
        "1428 Maple Crest Drive",
        "123-45-6789",
        "March 14, 1978",
    ):
        assert raw_pii not in receipt_raw
        assert raw_pii not in acro_json
        assert raw_pii not in dedupe_json
    assert pii.scan_pii(receipt_raw) == []


# --- 3. Incremental Rerun Reuse, Self-Healing Error Retry & Byte-Determinism ---


def test_incremental_rerun_reuses_existing_docs_without_refetch_and_is_byte_deterministic(tmp_path: Path):
    pdf1 = _build_pdf(
        text_fields={
            "Witness Name": "Alice Chen",
            "Federal Grants": "NIH R01-HL123456 $500,000 FY2024",
            "Foreign Payments": "None",
            "Fiduciary": "None",
        },
        buttons={"Written Statement": ("/Yes", "/Yes")},
    )
    pdf2 = _build_pdf(
        text_fields={
            "Witness Name": "Bob Patel",
            "Federal Grants": "None",
            "Foreign Payments": "N/A",
            "Fiduciary": "No",
        }
    )
    pdf3 = _build_pdf(
        text_fields={
            "Witness Name": "Carol Wu",
            "Federal Grants": "NSF Award DMS-2100001 $300,000 FY2025",
            "Foreign Payments": "None",
            "Fiduciary": "None",
            "Notes": "carol@stanford.edu Palo Alto, CA",
        }
    )
    sha1 = hashlib.sha256(pdf1).hexdigest()
    sha2 = hashlib.sha256(pdf2).hexdigest()
    sha3 = hashlib.sha256(pdf3).hexdigest()

    doc1 = {
        "body_sha": sha1,
        "kind": "ttf",
        "congress": 118,
        "witness_keys": ["aaaaaaaaaaaaaaaa"],
        "body_text": "Truth in Testimony Disclosure Form\nContact: alice@mit.edu Cambridge, MA",
    }
    doc2 = {
        "body_sha": sha2,
        "kind": "ttf",
        "congress": 119,
        "witness_keys": ["bbbbbbbbbbbbbbbb"],
        "body_text": "Truth in Testimony Disclosure Form\nContact: bob@yale.edu New Haven, CT",
    }
    doc3 = {
        "body_sha": sha3,
        "kind": "ttf",
        "congress": 119,
        "witness_keys": ["cccccccccccccccc"],
        "body_text": "Truth in Testimony Disclosure Form\n",
    }

    # --- Run 1: 2 docs ---
    rel1, bt1 = _write_synthetic_corpus(tmp_path / "v1", [doc1, doc2])
    out_inc = tmp_path / "out_incremental"
    cache_inc = tmp_path / "cache_incremental"
    fake1, calls1 = _make_mock_urlopen({sha1: pdf1, sha2: pdf2})

    with patch("urllib.request.urlopen", side_effect=fake1):
        r1 = prepass.run_prepass(
            release_dir=rel1,
            body_text_glob=bt1,
            out_dir=out_inc,
            pdf_cache_dir=cache_inc,
            http_workers=2,
            parse_workers=1,
        )
    assert len(calls1) == 2
    assert r1["acroform_prepass_all"]["incremental"] == {
        "reused_from_prior": 0,
        "newly_computed": 2,
        "retried_prior_errors": 0,
    }
    assert r1["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 0
    assert r1["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 2

    # Delete cached PDFs for doc1 & doc2 to PROVE Run 2 never touches HTTP OR PDF cache for reused rows!
    (cache_inc / f"{sha1}.pdf").unlink()
    (cache_inc / f"{sha2}.pdf").unlink()

    # --- Run 2 (incremental): 2 existing docs + 1 new doc ---
    rel2, bt2 = _write_synthetic_corpus(tmp_path / "v2", [doc1, doc2, doc3])
    fake2, calls2 = _make_mock_urlopen({sha1: pdf1, sha2: pdf2, sha3: pdf3})

    with patch("urllib.request.urlopen", side_effect=fake2):
        r2 = prepass.run_prepass(
            release_dir=rel2,
            body_text_glob=bt2,
            out_dir=out_inc,
            pdf_cache_dir=cache_inc,
            http_workers=2,
            parse_workers=1,
        )
    # CRITICAL: Only the 1 new doc was fetched!
    assert len(calls2) == 1
    assert calls2[0]["sha"] == sha3
    assert r2["acroform_prepass_all"]["incremental"] == {
        "reused_from_prior": 2,
        "newly_computed": 1,
        "retried_prior_errors": 0,
    }
    assert r2["internal_dedupe_signals"]["incremental"]["reuse_reason"] == "reused_matching_hmac_key"
    assert r2["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 2
    assert r2["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 1

    # --- Run 2' (from scratch on all 3 docs with the same HMAC key): prove 100% byte-determinism! ---
    out_fresh = tmp_path / "out_fresh"
    cache_fresh = tmp_path / "cache_fresh"
    fake_fresh, calls_fresh = _make_mock_urlopen({sha1: pdf1, sha2: pdf2, sha3: pdf3})

    with patch("urllib.request.urlopen", side_effect=fake_fresh):
        r_fresh = prepass.run_prepass(
            release_dir=rel2,
            body_text_glob=bt2,
            out_dir=out_fresh,
            pdf_cache_dir=cache_fresh,
            hmac_key_dir=out_inc,  # Reuse identical HMAC key for exact Parquet byte comparison
            http_workers=2,
            parse_workers=1,
        )
    assert len(calls_fresh) == 3

    for out_key, fname in (
        ("acroform_prepass_parquet", prepass.ACROFORM_PREPASS_FILENAME),
        ("acroform_rendered_blocks_internal_parquet", prepass.ACROFORM_RENDERED_BLOCKS_FILENAME),
        ("internal_dedupe_signals_parquet", prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME),
    ):
        assert r2["outputs"][out_key]["sha256"] == r_fresh["outputs"][out_key]["sha256"], fname
        assert (out_inc / fname).read_bytes() == (out_fresh / fname).read_bytes(), fname


def test_incremental_self_heals_prior_fetch_error_and_updates_dedupe_block(tmp_path: Path):
    pdf_healed = _build_pdf(
        text_fields={
            "Witness Name": "Dana Recover",
            "Federal Grants": "DOE Award $100,000 FY2025",
            "Notes": "dana@energy-institute.org Austin, TX",
        }
    )
    sha = hashlib.sha256(pdf_healed).hexdigest()
    rel, bt = _write_synthetic_corpus(
        tmp_path / "heal",
        [
            {
                "body_sha": sha,
                "kind": "ttf",
                "congress": 119,
                "witness_keys": ["dddddddddddddddd"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            }
        ],
    )
    out_dir = tmp_path / "out_heal"
    cache_dir = tmp_path / "cache_heal"

    # Run 1: fails HTTP 404 -> recorded as fetch_error, dedupe row has no work_email_domains yet.
    fake_fail, _ = _make_mock_urlopen({}, always_404={sha})
    with patch("urllib.request.urlopen", side_effect=fake_fail):
        r1 = prepass.run_prepass(
            release_dir=rel, body_text_glob=bt, out_dir=out_dir, pdf_cache_dir=cache_dir, parse_workers=1
        )
    assert r1["acroform_prepass_all"]["fetch_errors"] == 1
    d1 = pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()
    assert d1[0]["work_email_domains"] == []

    # Run 2: PDF is now available -> retried automatically AND Step 2 recomputes with newly recovered AcroForm block!
    fake_ok, calls2 = _make_mock_urlopen({sha: pdf_healed})
    with patch("urllib.request.urlopen", side_effect=fake_ok):
        r2 = prepass.run_prepass(
            release_dir=rel, body_text_glob=bt, out_dir=out_dir, pdf_cache_dir=cache_dir, parse_workers=1
        )
    assert len(calls2) == 1
    assert r2["acroform_prepass_all"]["fetch_errors"] == 0
    assert r2["acroform_prepass_all"]["incremental"]["retried_prior_errors"] == 1
    assert r2["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 1
    d2 = pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()
    assert d2[0]["work_email_domains"] == ["energy-institute.org"]
    assert "Austin, TX" in d2[0]["work_city_states"]


# --- 4. HMAC Key-Fingerprint Safety (Zero Key Mixing on Rotation) ---


def test_hmac_key_rotation_forces_clean_recomputation_without_mixing_keys(tmp_path: Path):
    shared_contact = "Contact shared.person@gmail.com | cell (202) 555-0144 | 100 Main Street, Austin, TX 78701"
    sha_a = hashlib.sha256(b"bio-doc-a").hexdigest()
    sha_b = hashlib.sha256(b"bio-doc-b").hexdigest()
    sha_c = hashlib.sha256(b"bio-doc-c").hexdigest()

    doc_a = {
        "body_sha": sha_a,
        "kind": "bio",
        "congress": 118,
        "witness_keys": ["1000000000000001"],
        "body_text": f"Bio A. {shared_contact}",
    }
    doc_b = {
        "body_sha": sha_b,
        "kind": "bio",
        "congress": 118,
        "witness_keys": ["1000000000000002"],
        "body_text": f"Bio B. {shared_contact}",
    }
    doc_c = {
        "body_sha": sha_c,
        "kind": "bio",
        "congress": 119,
        "witness_keys": ["1000000000000003"],
        "body_text": f"Bio C. {shared_contact}",
    }

    out_dir = tmp_path / "enclave_rotate"
    rel1, bt1 = _write_synthetic_corpus(tmp_path / "rot_v1", [doc_a, doc_b], binary_body_sha_in_body_text=False)
    r1 = prepass.run_internal_dedupe_prepass(release_dir=rel1, body_text_glob=bt1, out_dir=out_dir)
    key_path = out_dir / ".internal_hmac_key"
    key1 = key_path.read_bytes()
    fp1 = prepass.hmac_key_fingerprint(key1)
    assert r1["internal_dedupe_signals"]["hmac_key_fingerprint"] == fp1

    rows1 = pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()
    old_email_hmac = rows1[0]["email_hmacs"][0]
    assert rows1[1]["email_hmacs"][0] == old_email_hmac

    # Rotate `.internal_hmac_key` to a completely new 32-byte key K2.
    key2 = secrets.token_bytes(32)
    while key2 == key1:
        key2 = secrets.token_bytes(32)
    key_path.write_bytes(key2)
    os.chmod(key_path, 0o600)
    fp2 = prepass.hmac_key_fingerprint(key2)
    assert fp2 != fp1

    # Add doc_c and rerun: MUST NOT reuse any K1 rows — recomputes ALL 3 rows under K2!
    rel2, bt2 = _write_synthetic_corpus(tmp_path / "rot_v2", [doc_a, doc_b, doc_c], binary_body_sha_in_body_text=False)
    r2 = prepass.run_internal_dedupe_prepass(release_dir=rel2, body_text_glob=bt2, out_dir=out_dir)

    assert r2["internal_dedupe_signals"]["incremental"]["reuse_reason"] == "hmac_key_rotated_recompute"
    assert r2["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 0
    assert r2["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 3
    assert r2["internal_dedupe_signals"]["hmac_key_fingerprint"] == fp2

    rows2 = pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()
    assert len(rows2) == 3
    expected_k2 = pii.extract_internal_dedupe_signals(doc_a["body_text"], body_sha=sha_a, hmac_key=key2)
    new_email_hmac = expected_k2["email_hmacs"][0]
    assert new_email_hmac != old_email_hmac

    # Every single row now has the exact K2 HMAC and ZERO K1 HMACs remain!
    for r in rows2:
        assert r["email_hmacs"] == [new_email_hmac]
        assert old_email_hmac not in r["email_hmacs"]
        assert r["phone_hmacs"] == expected_k2["phone_hmacs"]
        assert r["address_hmacs"] == expected_k2["address_hmacs"]

    # Fail-closed when prior Parquet lacks `ct_hmac_key_fingerprint` metadata (legacy/untrusted file).
    dedupe_path = out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME
    stripped = pq.read_table(dedupe_path).replace_schema_metadata({})
    pq.write_table(stripped, dedupe_path)
    r3 = prepass.run_internal_dedupe_prepass(release_dir=rel2, body_text_glob=bt2, out_dir=out_dir)
    assert r3["internal_dedupe_signals"]["incremental"]["reuse_reason"] == "prior_missing_hmac_fingerprint_recompute"
    assert r3["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 0
    assert r3["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 3


# --- 5. Empty-Corpus Pinned Schemas, Manifest Tamper Guard, Hygiene & CLI E2E ---


def test_empty_corpus_preserves_pinned_schemas_and_zero_list_null(tmp_path: Path):
    # Only a C112 bio exists -> 0 C118+ TTFs and 0 C113+ dedupe docs.
    sha = hashlib.sha256(b"old-c112").hexdigest()
    rel, bt = _write_synthetic_corpus(
        tmp_path / "empty_corpus",
        [
            {
                "body_sha": sha,
                "kind": "bio",
                "congress": 112,
                "witness_keys": ["9999999999999999"],
                "body_text": "Historical witness bio.",
            }
        ],
    )
    out_dir = tmp_path / "empty_out"
    cache_dir = tmp_path / "empty_cache"
    receipt = prepass.run_prepass(
        release_dir=rel,
        body_text_glob=bt,
        out_dir=out_dir,
        pdf_cache_dir=cache_dir,
        min_congress=118,
        dedupe_min_congress=113,
    )
    assert receipt["acroform_prepass_all"]["total_distinct_body_sha"] == 0
    assert receipt["internal_dedupe_signals"]["rows_body_witness_pairs"] == 0

    for fname, expected_schema in (
        (prepass.ACROFORM_PREPASS_FILENAME, prepass.ACROFORM_PREPASS_SCHEMA),
        (prepass.ACROFORM_RENDERED_BLOCKS_FILENAME, prepass.ACROFORM_RENDERED_BLOCKS_SCHEMA),
        (prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME, pii.INTERNAL_DEDUPE_SIGNALS_SCHEMA),
    ):
        tbl = pq.read_table(out_dir / fname)
        assert tbl.num_rows == 0
        assert tbl.schema.remove_metadata() == expected_schema
        for field in tbl.schema:
            assert not pa.types.is_null(field.type)
            if pa.types.is_list(field.type):
                assert not pa.types.is_null(field.type.value_type)


def test_release_manifest_tamper_fails_closed(tmp_path: Path):
    sha = hashlib.sha256(b"tamper-doc").hexdigest()
    rel, _ = _write_synthetic_corpus(
        tmp_path / "tamper",
        [
            {
                "body_sha": sha,
                "kind": "bio",
                "congress": 118,
                "witness_keys": ["abcdabcdabcdabcd"],
                "body_text": "Tamper test bio.",
            }
        ],
        write_manifest=True,
    )
    manifest_path = rel / "manifest.json"
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    m["files"][0]["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(ValueError, match="digest/size mismatch"):
        prepass.inspect_and_verify_release(rel)


def test_cli_help_and_end_to_end_offline_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # Subprocess `--help` verifies `python -m congress_docmeta.witness_claims.prepass --help` works cleanly.
    proc = subprocess.run(
        [sys.executable, "-m", "congress_docmeta.witness_claims.prepass", "--help"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "all" in proc.stdout and "acroform" in proc.stdout and "dedupe" in proc.stdout

    for sub in ("all", "acroform", "dedupe"):
        sub_proc = subprocess.run(
            [sys.executable, "-m", "congress_docmeta.witness_claims.prepass", sub, "--help"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert "--release-dir" in sub_proc.stdout
        assert "--body-text-glob" in sub_proc.stdout
        assert "--out" in sub_proc.stdout

    # End-to-end offline CLI run (`all` + standalone `acroform` + standalone `dedupe` + implicit `all`).
    pdf = _build_pdf(
        text_fields={
            "Witness Name": "Samira Rao",
            "Federal Grants": "NIH Award R01-CA999999 $750,000 FY2024",
            "Foreign Payments": "None",
            "Fiduciary": "None",
            "Date": "03/10/2025",
        }
    )
    sha = hashlib.sha256(pdf).hexdigest()
    rel, bt = _write_synthetic_corpus(
        tmp_path / "cli_corpus",
        [
            {
                "body_sha": sha,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["efefefefefefefef"],
                "body_text": "Truth in Testimony Disclosure Form\nsrao@biolab.org Boston, MA",
            }
        ],
    )

    out_all = tmp_path / "cli_out_all"
    cache_all = tmp_path / "cli_cache_all"
    fake_url, calls = _make_mock_urlopen({sha: pdf})
    with patch("urllib.request.urlopen", side_effect=fake_url):
        rc = prepass.main(
            [
                "--release-dir",
                str(rel),
                "--body-text-glob",
                str(bt),
                "--out",
                str(out_all),
                "--pdf-cache",
                str(cache_all),
                "--http-workers",
                "2",
                "--parse-workers",
                "1",
            ]
        )
    assert rc == 0
    assert len(calls) == 1
    stdout_receipt = json.loads(capsys.readouterr().out)
    assert stdout_receipt["llm_calls"] == 0
    assert stdout_receipt["acroform_prepass_all"]["substantive_grants_docs"] == 1
    assert stdout_receipt["internal_dedupe_signals"]["docs_with_work_email_domain"] == 1
    assert (out_all / prepass.PREPASS_RECEIPT_FILENAME).is_file()

    # Standalone `acroform` and `dedupe` subcommands with `--prior-dir` reuse.
    out_split = tmp_path / "cli_out_split"
    cache_split = tmp_path / "cli_cache_split"
    fake_none, calls_none = _make_mock_urlopen({})
    with patch("urllib.request.urlopen", side_effect=fake_none):
        rc_a = prepass.main(
            [
                "acroform",
                "--release-dir",
                str(rel),
                "--body-text-glob",
                str(bt),
                "--out",
                str(out_split),
                "--pdf-cache",
                str(cache_split),
                "--prior-dir",
                str(out_all),
                "--parse-workers",
                "1",
            ]
        )
    assert rc_a == 0
    assert len(calls_none) == 0  # Reused verbatim from --prior-dir!
    _ = capsys.readouterr()

    rc_d = prepass.main(
        [
            "dedupe",
            "--release-dir",
            str(rel),
            "--body-text-glob",
            str(bt),
            "--out",
            str(out_split),
            "--prior-dir",
            str(out_all),
            "--hmac-key-dir",
            str(out_all),
        ]
    )
    assert rc_d == 0
    dedupe_out = json.loads(capsys.readouterr().out)
    assert dedupe_out["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 1


def test_parser_version_bump_recomputes_from_local_cache_and_handles_null_saved_body_and_sha_mismatch(
    tmp_path: Path,
):
    pdf_ok = _build_pdf(
        text_fields={
            "Witness Name": "Grace Hopper",
            "Federal Grants": "ONR Contract N00014-24-C-0001 $600,000 FY2024",
            "Foreign Payments": "None",
            "Fiduciary": "None",
        }
    )
    sha_ok = hashlib.sha256(pdf_ok).hexdigest()
    sha_corrupt = "f" * 64  # Server returns wrong bytes -> SHA256Mismatch isolated cleanly!

    rel, bt_glob = _write_synthetic_corpus(
        tmp_path / "multipart",
        [
            {
                "body_sha": sha_ok,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["1212121212121212"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
            {
                "body_sha": sha_corrupt,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["3434343434343434"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
        ],
        write_manifest=False,
    )

    # Append a NULL saved_body row into detail.parquet and split body_text into 2 Parquet partitions.
    detail_tbl = pq.read_table(rel / "detail.parquet")
    null_row = pa.Table.from_pylist(
        [
            {
                "link_key": bytes.fromhex("99" * 16),
                "saved_body": None,
                "filename": "HHRG-118-JU00-TTF-MissingBody.pdf",
                "congress": 118,
                "document_date": "2024-06-01",
                "witness_keys": ["1212121212121212"],
                "document_kind": ["testimony-disclosure"],
                "format": "pdf",
                "hidden": False,
            }
        ],
        schema=detail_tbl.schema,
    )
    pq.write_table(pa.concat_tables([detail_tbl, null_row]), rel / "detail.parquet")

    bt_dir = rel.parent / "body_text"
    bt_tbl = pq.read_table(bt_dir / "part-000.parquet")
    pq.write_table(bt_tbl.slice(0, 1), bt_dir / "part-000.parquet")
    pq.write_table(bt_tbl.slice(1, 1), bt_dir / "part-001.parquet")

    out_dir = tmp_path / "out_v_bump"
    cache_dir = tmp_path / "cache_v_bump"
    fake_url, calls1 = _make_mock_urlopen({sha_ok: pdf_ok, sha_corrupt: b"%PDF-1.4\nwrong-bytes\n%%EOF\n"})
    with patch("urllib.request.urlopen", side_effect=fake_url):
        r1 = prepass.run_acroform_prepass(
            release_dir=rel,
            body_text_glob=bt_glob,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            parser_version="pypdf-acroform-prepass@1",
            parse_workers=1,
        )
    assert len(calls1) == 2
    assert r1["acroform_prepass_all"]["total_distinct_body_sha"] == 2
    assert r1["acroform_prepass_all"]["fetched_and_verified_ok"] == 1
    assert r1["acroform_prepass_all"]["fetch_errors"] == 1
    assert r1["pdf_fetch_cache_stats"]["fetch_error_breakdown"] == {"SHA256Mismatch": 1}

    # Bump parser_version -> sha_ok is re-parsed from local --pdf-cache (ZERO HTTP call for sha_ok!).
    fake_url2, calls2 = _make_mock_urlopen({sha_corrupt: b"%PDF-1.4\nwrong-bytes\n%%EOF\n"})
    with patch("urllib.request.urlopen", side_effect=fake_url2):
        r2 = prepass.run_acroform_prepass(
            release_dir=rel,
            body_text_glob=bt_glob,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            parser_version="pypdf-acroform-prepass@2",
            parse_workers=1,
        )
    assert [c["sha"] for c in calls2] == [sha_corrupt]
    assert r2["acroform_prepass_all"]["incremental"]["reused_from_prior"] == 0
    assert r2["acroform_prepass_all"]["incremental"]["newly_computed"] == 2
    assert r2["pdf_fetch_cache_stats"]["reused_from_pdf_cache"] == 1


def test_p1_1_acroform_block_removal_external_change_and_standalone_acroform_invalidate_stale_dedupe(
    tmp_path: Path,
):
    """P1-1: Verify zero stale internal_dedupe_signals cache poisoning across AcroForm block changes/removals."""
    pdf_c118 = _build_pdf(
        text_fields={
            "Witness Name": "Elena C118",
            "Federal Grants": "NSF Award $200,000 FY2024",
            "Foreign Payments": "None",
            "Fiduciary": "None",
            "Notes": "elena@c118-lab.org Boulder, CO",
        }
    )
    pdf_c119 = _build_pdf(
        text_fields={
            "Witness Name": "Marcus C119",
            "Federal Grants": "DOE Award $300,000 FY2025",
            "Foreign Payments": "None",
            "Fiduciary": "None",
            "Notes": "marcus@c119-lab.org Seattle, WA",
        }
    )
    sha_118 = hashlib.sha256(pdf_c118).hexdigest()
    sha_119 = hashlib.sha256(pdf_c119).hexdigest()

    rel, bt = _write_synthetic_corpus(
        tmp_path / "p1_1_corpus",
        [
            {
                "body_sha": sha_118,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["1111000011110000"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
            {
                "body_sha": sha_119,
                "kind": "ttf",
                "congress": 119,
                "witness_keys": ["2222000022220000"],
                "body_text": "Truth in Testimony Disclosure Form\n",
            },
        ],
    )
    out_dir = tmp_path / "p1_1_out"
    cache_dir = tmp_path / "p1_1_cache"
    fake_url, _ = _make_mock_urlopen({sha_118: pdf_c118, sha_119: pdf_c119})

    # Run 1 (all, min_congress=118): both C118 and C119 TTFs get AcroForm-lifted work domains in dedupe.
    with patch("urllib.request.urlopen", side_effect=fake_url):
        r1 = prepass.run_prepass(
            release_dir=rel,
            body_text_glob=bt,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            min_congress=118,
            parse_workers=1,
        )
    assert r1["internal_dedupe_signals"]["acroform_blocks_joined_docs"] == 2
    d1 = {r["body_sha"]: r for r in pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()}
    assert d1[sha_118]["work_email_domains"] == ["c118-lab.org"]
    assert d1[sha_119]["work_email_domains"] == ["c119-lab.org"]

    # Case A: In-place `all` raising min_congress=119 REMOVES sha_118's AcroForm block!
    # Pre-Step-1 verified snapshot allows selective invalidation of sha_118 while reusing sha_119!
    with patch("urllib.request.urlopen", side_effect=fake_url):
        r2 = prepass.run_prepass(
            release_dir=rel,
            body_text_glob=bt,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            min_congress=119,
            parse_workers=1,
        )
    assert r2["internal_dedupe_signals"]["incremental"]["reuse_reason"] == "reused_matching_hmac_key"
    assert r2["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 1
    assert r2["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 1
    d2 = {r["body_sha"]: r for r in pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()}
    assert d2[sha_118]["work_email_domains"] == []  # Stale AcroForm signal evicted!
    assert d2[sha_119]["work_email_domains"] == ["c119-lab.org"]

    # Case B: Standalone `acroform` (min_congress=118) overwrites rendered blocks in-place without running Step 2,
    # followed by in-place `all` (min_congress=118): snapshot SHA != prior dedupe's recorded blocks SHA ->
    # MUST fail closed (`acroform_blocks_changed_recompute`) and recompute all rows cleanly!
    with patch("urllib.request.urlopen", side_effect=fake_url):
        prepass.run_acroform_prepass(
            release_dir=rel,
            body_text_glob=bt,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            min_congress=118,
            parse_workers=1,
        )
        r3 = prepass.run_prepass(
            release_dir=rel,
            body_text_glob=bt,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            min_congress=118,
            parse_workers=1,
        )
    assert r3["internal_dedupe_signals"]["incremental"]["reuse_reason"] == "acroform_blocks_changed_recompute"
    assert r3["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 0
    assert r3["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 2
    d3 = {r["body_sha"]: r for r in pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()}
    assert d3[sha_118]["work_email_domains"] == ["c118-lab.org"]
    assert d3[sha_119]["work_email_domains"] == ["c119-lab.org"]

    # Case C: External removal of acroform_rendered_blocks_internal.parquet before standalone `dedupe` in-place
    # MUST fail closed (`acroform_blocks_changed_recompute`) and drop all stale AcroForm signals!
    (out_dir / prepass.ACROFORM_RENDERED_BLOCKS_FILENAME).unlink()
    r4 = prepass.run_internal_dedupe_prepass(
        release_dir=rel,
        body_text_glob=bt,
        out_dir=out_dir,
    )
    assert r4["internal_dedupe_signals"]["incremental"]["reuse_reason"] == "acroform_blocks_changed_recompute"
    assert r4["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 0
    assert r4["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 2
    d4 = {r["body_sha"]: r for r in pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()}
    assert d4[sha_118]["work_email_domains"] == []
    assert d4[sha_119]["work_email_domains"] == []


def test_p1_2_corrupt_pdf_parse_error_stays_fail_closed_and_sanitized(tmp_path: Path):
    """P1-2: Corrupt PDF returning `report.parse_error` must NEVER fail open to `is_explicit_na=True`."""
    corrupt_pdf_bytes = b"NOT-A-VALID-PDF-HEADER-CORRUPT-PAYLOAD-1234567890"
    sha_corrupt = hashlib.sha256(corrupt_pdf_bytes).hexdigest()

    # Deliberately craft flattened body_text that WOULD trigger body_text_explicit_na if parse_error were ignored!
    explicit_na_body_text = (
        "Truth in Testimony Disclosure Form\n"
        "Rule XI, clause 2(g)(5)\n"
        "Are you a fiduciary—including a director or advisor—of any organization(s) or entities.\n"
        "No\n"
        "Please list any federal grants or contracts received in the past 36 months. "
        "Include the source and amount of each grant or contract.\n"
        "None\n"
        "Please list any contracts, grants, or payments originating with a foreign government. "
        "Include the source and amount of each payment.\n"
        "None\n"
        "False Statements Act\n"
    )
    rel, bt = _write_synthetic_corpus(
        tmp_path / "p1_2_corrupt",
        [
            {
                "body_sha": sha_corrupt,
                "kind": "ttf",
                "congress": 119,
                "witness_keys": ["abababababababab"],
                "body_text": explicit_na_body_text,
            }
        ],
    )
    out_dir = tmp_path / "p1_2_out"
    cache_dir = tmp_path / "p1_2_cache"
    fake_url, _ = _make_mock_urlopen({sha_corrupt: corrupt_pdf_bytes})

    with patch("urllib.request.urlopen", side_effect=fake_url):
        res = prepass.run_acroform_prepass(
            release_dir=rel,
            body_text_glob=bt,
            out_dir=out_dir,
            pdf_cache_dir=cache_dir,
            parse_workers=1,
        )

    assert res["acroform_prepass_all"]["parse_errors"] == 1
    assert res["acroform_prepass_all"]["explicit_na_count"] == 0
    rows = pq.read_table(out_dir / prepass.ACROFORM_PREPASS_FILENAME).to_pylist()
    assert len(rows) == 1
    r = rows[0]
    assert r["fetch_status"] == "ok"
    assert r["parse_error"] is not None
    assert len(r["parse_error"]) <= 180
    assert r["is_explicit_na"] is False
    assert r["acroform_checked"] is False
    assert r["na_reason"] == "acroform_parse_error"

    # Also verify _sanitize_error_message scrubs URL credentials, PII, and truncates cleanly.
    dirty = RuntimeError(
        "Failed reading https://alice:s3cr3t@internal.example.org/file?u=bob@gmail.com "
        "contact (202) 555-0199 " + ("x" * 300)
    )
    cleaned = prepass._sanitize_error_message(dirty)
    assert "alice:s3cr3t" not in cleaned
    assert "[REDACTED_CREDENTIALS]@" in cleaned
    assert "bob@gmail.com" not in cleaned
    assert "555-0199" not in cleaned
    assert len(cleaned) <= 180


def test_p2_witness_key_churn_and_reused_acroform_metadata_refresh(tmp_path: Path):
    """P2-8(c): Adding/dropping witness_keys on an existing body_sha + refreshing congress/eligible on reused rows."""
    pdf1 = _build_pdf(
        text_fields={
            "Witness Name": "Dr. Reuse Meta",
            "Federal Grants": "NIH Grant $150,000 FY2024",
            "Foreign Payments": "None",
            "Fiduciary": "None",
        }
    )
    pdf2 = _build_pdf(
        text_fields={
            "Witness Name": "Prof. Multi Witness",
            "Federal Grants": "None",
            "Foreign Payments": "N/A",
            "Fiduciary": "No",
        }
    )
    sha1 = hashlib.sha256(pdf1).hexdigest()
    sha2 = hashlib.sha256(pdf2).hexdigest()

    # Run 1: doc1 is MoC (eligible=False, congress=118); doc2 has witness_keys [wk_keep, wk_drop].
    rel1, bt1 = _write_synthetic_corpus(
        tmp_path / "churn_v1",
        [
            {
                "body_sha": sha1,
                "kind": "ttf",
                "congress": 118,
                "member": True,
                "witness_keys": ["aaaa000000000001"],
                "body_text": "Truth in Testimony Form\nmeta@org.edu Washington, DC",
            },
            {
                "body_sha": sha2,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["bbbb000000000001", "bbbb000000000002"],
                "body_text": "Truth in Testimony Form\nmulti@univ.edu Boston, MA",
            },
        ],
    )
    out_dir = tmp_path / "churn_out"
    cache_dir = tmp_path / "churn_cache"
    fake1, calls1 = _make_mock_urlopen({sha1: pdf1, sha2: pdf2})

    with patch("urllib.request.urlopen", side_effect=fake1):
        r1 = prepass.run_prepass(
            release_dir=rel1, body_text_glob=bt1, out_dir=out_dir, pdf_cache_dir=cache_dir, parse_workers=1
        )
    assert len(calls1) == 2
    assert r1["acroform_prepass_all"]["total_distinct_body_sha"] == 2
    assert r1["acroform_prepass_eligible"]["total_distinct_body_sha"] == 1
    assert r1["internal_dedupe_signals"]["rows_body_witness_pairs"] == 2  # sha2 x 2 wks (sha1 was MoC)

    # Run 2: doc1 changes to congress=119 & non-MoC (eligible=True); doc2 drops wk_drop and adds wk_new!
    rel2, bt2 = _write_synthetic_corpus(
        tmp_path / "churn_v2",
        [
            {
                "body_sha": sha1,
                "kind": "ttf",
                "congress": 119,
                "member": False,
                "witness_keys": ["aaaa000000000001"],
                "body_text": "Truth in Testimony Form\nmeta@org.edu Washington, DC",
            },
            {
                "body_sha": sha2,
                "kind": "ttf",
                "congress": 118,
                "witness_keys": ["bbbb000000000001", "bbbb000000000003"],
                "body_text": "Truth in Testimony Form\nmulti@univ.edu Boston, MA",
            },
        ],
    )
    fake2, calls2 = _make_mock_urlopen({})  # Zero HTTP fetches allowed!
    with patch("urllib.request.urlopen", side_effect=fake2):
        r2 = prepass.run_prepass(
            release_dir=rel2, body_text_glob=bt2, out_dir=out_dir, pdf_cache_dir=cache_dir, parse_workers=1
        )
    assert len(calls2) == 0  # Both AcroForm rows reused without fetching!
    assert r2["acroform_prepass_all"]["incremental"]["reused_from_prior"] == 2
    assert r2["acroform_prepass_eligible"]["total_distinct_body_sha"] == 2

    acro2 = {r["body_sha"]: r for r in pq.read_table(out_dir / prepass.ACROFORM_PREPASS_FILENAME).to_pylist()}
    assert acro2[sha1]["congress"] == 119
    assert acro2[sha1]["eligible"] is True

    # Dedupe reused (sha2, bbbb...0001), dropped (sha2, bbbb...0002), and computed (sha1, aaaa...0001) + (sha2, bbbb...0003).
    assert r2["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 1
    assert r2["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 2
    pairs2 = {
        (r["body_sha"], r["witness_key"])
        for r in pq.read_table(out_dir / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).to_pylist()
    }
    assert pairs2 == {
        (sha1, "aaaa000000000001"),
        (sha2, "bbbb000000000001"),
        (sha2, "bbbb000000000003"),
    }


def test_p1_3_and_p2_path_traversal_symlink_blocks_tilde_out_retry_and_corrupt_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """P1-3, P2-5, P2-6, P2-7: Reject `..` & symlinked --acroform-blocks, tilde --out, gzip no-retry, corrupt receipt."""
    # P2-5(a): Reject `..` parent traversal in ensure_safe_enclave_dir.
    with pytest.raises(ValueError, match="parent-traversal"):
        prepass.ensure_safe_enclave_dir(tmp_path / "subdir" / ".." / "escape", label="--out")

    # Prepare minimal corpus for P2-5(b), P2-6, P2-7, and P1-3.
    pdf = _build_pdf(text_fields={"Witness Name": "Tilde Tester", "Federal Grants": "None", "Foreign Payments": "None"})
    sha = hashlib.sha256(pdf).hexdigest()
    rel, bt = _write_synthetic_corpus(
        tmp_path / "p2_corpus",
        [
            {
                "body_sha": sha,
                "kind": "ttf",
                "congress": 119,
                "witness_keys": ["cdcdcdcdcdcdcdcd"],
                "body_text": "Truth in Testimony Disclosure Form\ntester@lab.org Denver, CO",
            }
        ],
    )

    # P2-5(b): Symlinked --acroform-blocks MUST fail closed with ValueError.
    real_blk = tmp_path / "real_blocks.parquet"
    pq.write_table(pa.Table.from_pylist([], schema=prepass.ACROFORM_RENDERED_BLOCKS_SCHEMA), real_blk)
    sym_blk = tmp_path / "sym_blocks.parquet"
    sym_blk.symlink_to(real_blk)
    with pytest.raises(ValueError, match="symlinked acroform rendered blocks"):
        prepass.run_internal_dedupe_prepass(
            release_dir=rel,
            body_text_glob=bt,
            out_dir=tmp_path / "sym_blk_out",
            acroform_blocks_path=sym_blk,
        )

    # P2-6: Corrupt gzip MUST NOT retry (1 attempt total), while IncompleteRead DOES retry!
    cache_retry = prepass.ensure_safe_enclave_dir(tmp_path / "retry_cache", label="--pdf-cache")
    bad_gz_calls = 0

    def fake_bad_gzip(req, timeout=30.0):
        nonlocal bad_gz_calls
        bad_gz_calls += 1
        return _FakeHttpResponse(b"not-valid-gzip-stream")

    with patch("urllib.request.urlopen", side_effect=fake_bad_gzip):
        p_out, src, sz, err = prepass.fetch_or_reuse_pdf(
            sha, pdf_cache_dir=cache_retry, max_retries=3, retry_backoff_s=0.0
        )
    assert p_out is None and src == "error" and sz is None and err is not None
    assert bad_gz_calls == 1  # Zero retries on BadGzipFile!

    inc_calls = 0

    def fake_incomplete_then_ok(req, timeout=30.0):
        nonlocal inc_calls
        inc_calls += 1
        if inc_calls == 1:
            raise http.client.IncompleteRead(b"partial")
        return _FakeHttpResponse(gzip.compress(pdf))

    with patch("urllib.request.urlopen", side_effect=fake_incomplete_then_ok):
        p_out2, src2, sz2, err2 = prepass.fetch_or_reuse_pdf(
            sha, pdf_cache_dir=cache_retry, max_retries=2, retry_backoff_s=0.0
        )
    assert p_out2 is not None and src2 == "downloaded" and sz2 == len(pdf) and err2 is None
    assert inc_calls == 2  # Retried IncompleteRead once and succeeded!

    # P2-7: Corrupt JSON in prior prepass_receipt.json MUST fail closed (recompute all dedupe rows).
    corrupt_rc_out = tmp_path / "corrupt_rc_out"
    prepass.run_internal_dedupe_prepass(release_dir=rel, body_text_glob=bt, out_dir=corrupt_rc_out)
    (corrupt_rc_out / prepass.PREPASS_RECEIPT_FILENAME).write_text("{corrupt-json", encoding="utf-8")
    r_corrupt = prepass.run_internal_dedupe_prepass(release_dir=rel, body_text_glob=bt, out_dir=corrupt_rc_out)
    assert r_corrupt["internal_dedupe_signals"]["incremental"]["reused_from_prior_rows"] == 0
    assert r_corrupt["internal_dedupe_signals"]["incremental"]["newly_computed_rows"] == 1

    # P1-3: CLI `acroform` and `dedupe` with tilde `--out ~/...` expand `~` cleanly for receipt writes!
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    fake_url, _ = _make_mock_urlopen({sha: pdf})
    with patch("urllib.request.urlopen", side_effect=fake_url):
        rc_a = prepass.main(
            [
                "acroform",
                "--release-dir",
                str(rel),
                "--body-text-glob",
                str(bt),
                "--out",
                "~/tilde_out",
                "--pdf-cache",
                "~/tilde_cache",
                "--parse-workers",
                "1",
            ]
        )
    assert rc_a == 0
    _ = capsys.readouterr()
    assert (fake_home / "tilde_out" / prepass.PREPASS_RECEIPT_FILENAME).is_file()

    rc_d = prepass.main(
        [
            "dedupe",
            "--release-dir",
            str(rel),
            "--body-text-glob",
            str(bt),
            "--out",
            "~/tilde_out",
        ]
    )
    assert rc_d == 0
    _ = capsys.readouterr()
    assert (fake_home / "tilde_out" / prepass.INTERNAL_DEDUPE_SIGNALS_FILENAME).is_file()
    assert (fake_home / "tilde_out" / prepass.PREPASS_RECEIPT_FILENAME).is_file()


def test_no_hardcoded_developer_home_paths_in_prepass_sources():
    prepass_src = Path(prepass.__file__).read_text(encoding="utf-8")
    test_src = Path(__file__).read_text(encoding="utf-8")
    forbidden_prefix = "/Users/" + "mikewolfd"
    assert forbidden_prefix not in prepass_src
    assert forbidden_prefix not in test_src

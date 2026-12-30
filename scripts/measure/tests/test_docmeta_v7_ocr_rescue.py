"""Unit tests for `scripts/measure/docmeta_v7_ocr_rescue.py` (`ct-o7ew`)."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import types
import urllib.error

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "docmeta_v7_ocr_rescue",
    ROOT / "scripts/measure/docmeta_v7_ocr_rescue.py",
)
mod = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(mod)


def _gzip_bytes(payload: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(payload)
    return buf.getvalue()


class _FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._bio = io.BytesIO(data)

    def read(self, n: int = -1) -> bytes:
        return self._bio.read(n)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_a: object) -> None:
        return None


def test_stream_download_verified_pdf_accepts_valid_and_rejects_mismatch(tmp_path: Path) -> None:
    payload = b"%PDF-1.4\nSynthetic GPO Distiller payload bytes.\n%%EOF\n"
    sha = hashlib.sha256(payload).hexdigest()
    gz = _gzip_bytes(payload)

    seen_urls: list[str] = []

    def ok_opener(req, timeout=60.0):
        del timeout
        seen_urls.append(req.full_url)
        return _FakeResponse(gz)

    dst = tmp_path / "valid.pdf"
    st, n_b, err = mod.stream_download_verified_pdf(sha, dst, retries=0, opener=ok_opener)
    assert st == "ok" and err is None
    assert n_b == len(payload)
    assert dst.read_bytes() == payload
    assert seen_urls == [f"https://congressional-data.spicygov.ai/bodies/sha256/{sha[:2]}/{sha}.gz"]

    # Wrong digest MUST fail closed and remove temp file.
    bad_sha = "0" * 64
    bad_dst = tmp_path / "bad.pdf"
    st2, _n2, err2 = mod.stream_download_verified_pdf(bad_sha, bad_dst, retries=0, opener=ok_opener)
    assert st2 == "sha_mismatch"
    assert err2 is not None and bad_sha in err2
    assert not bad_dst.exists()


def _install_fake_ocr(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ocr_fn,
    version: str | None = "1.2.3",
    n_pages: int = 2,
    path_count: int = 0,
    image_count: int = 1,
    init_kwargs_out: list[dict[str, object]] | None = None,
) -> None:
    class _FakePdfDoc:
        def __init__(self, _p: str) -> None:
            pass

        def __len__(self) -> int:
            return n_pages

        def close(self) -> None:
            pass

    class _FakeFastOCR:
        def __init__(self, **kw: object) -> None:
            if init_kwargs_out is not None:
                init_kwargs_out.append(dict(kw))

        def __enter__(self) -> _FakeFastOCR:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

        def ocr_pdf(self, pdf_path: Path, **kw: object) -> list[object]:
            return ocr_fn(pdf_path, **kw)

    fast_ocr_ns = types.SimpleNamespace(FastOCR=_FakeFastOCR)
    if version is not None:
        fast_ocr_ns.__version__ = version
    monkeypatch.setitem(sys.modules, "pypdfium2", types.SimpleNamespace(PdfDocument=_FakePdfDoc))
    monkeypatch.setitem(sys.modules, "fast_ocr", fast_ocr_ns)
    monkeypatch.setitem(
        sys.modules,
        "fast_ocr.preprocess",
        types.SimpleNamespace(
            extract_native_pdf_text=lambda _p, page_indices=None: [
                types.SimpleNamespace(
                    path_count=path_count,
                    image_count=image_count,
                    native_body_char_count=0,
                    native_char_count=0,
                )
                for _ in (page_indices or list(range(n_pages)))
            ]
        ),
    )


def _page(
    page_index: int,
    text: str,
    *,
    backend_used: str = "apple-vision:accurate:b1",
    **extra: object,
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        page_index=page_index,
        text=text,
        backend_used=backend_used,
        **extra,
    )


def test_run_ocr_resume_idempotence_and_package_validate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_a = b"%PDF-1.4 A"
    pdf_b = b"%PDF-1.4 B"
    sha_a = hashlib.sha256(pdf_a).hexdigest()
    sha_b = hashlib.sha256(pdf_b).hexdigest()

    (tmp_path / f"{sha_a}.pdf").write_bytes(pdf_a)
    (tmp_path / f"{sha_b}.pdf").write_bytes(pdf_b)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    targets = [
        {
            "saved_body_hex": sha_a,
            "saved_bytes": 400_000,
            "doc_key": "d78dcdd75e9a_sentinel",
            "doc_keys": ["d78dcdd75e9a_sentinel"],
            "link_keys": ["0000000000000001"],
            "filename": "Nomination_Hearing_GPO.pdf",
            "orig_status": "ocr_unreadable",
            "orig_chars": 0,
            "cohorts": ["ocr_unreadable", "sentinel"],
            "is_sentinel": True,
        },
        {
            "saved_body_hex": sha_b,
            "saved_bytes": 500_000,
            "doc_key": "other_doc_b",
            "doc_keys": ["other_doc_b"],
            "link_keys": ["0000000000000002"],
            "filename": "scan.pdf",
            "orig_status": "queued_llm_lt400",
            "orig_chars": 50,
            "cohorts": ["llm_queue_lt400"],
            "is_sentinel": False,
        },
    ]
    (out_dir / "targets.jsonl").write_text("".join(json.dumps(t) + "\n" for t in targets), encoding="utf-8")

    # Pre-checkpoint sha_a with matching (engine, version, dpi) so `--resume` skips sha_a and only OCRs sha_b.
    pre_text = "S. HRG. 116-135 NOMINATION HEARING FOR DIRECTOR OF GPO"
    pre_row = {
        "saved_body_hex": sha_a,
        "doc_key": "d78dcdd75e9a_sentinel",
        "filename": "Nomination_Hearing_GPO.pdf",
        "saved_bytes": 400_000,
        "cohorts": ["ocr_unreadable", "sentinel"],
        "orig_status": "ocr_unreadable",
        "orig_chars": 0,
        "is_sentinel": True,
        "elapsed_s": 1.2,
        "rescued_status": "ok",
        "page_failure_mode": "vector_outlined",
        "page_status": "ok",
        "page_statuses": [],
        "text_origin": "ocr",
        "ocr_engine": "apple-vision",
        "ocr_version": "1.2.3",
        "dpi": 200,
        "n_pages_total": 29,
        "pages_ocred": 5,
        "rescued_chars": 1500,
        "full_char_count": 1500,
        "rescued_p12_chars": 600,
        "text_truncated": False,
        "used_raster_ocr": True,
        "max_path_count": 340,
        "max_image_count": 0,
        "backends": ["apple-vision:accurate:b1"] * 5,
        "rescued_text": pre_text,
        "rescued_text_sha256": hashlib.sha256(pre_text.encode("utf-8")).hexdigest(),
        "error": None,
    }
    (out_dir / "rescued_pages.jsonl").write_text(json.dumps(pre_row) + "\n", encoding="utf-8")

    ocred_paths: list[str] = []

    def _ocr_fn(pdf_path: Path, **_kw: object) -> list[object]:
        ocred_paths.append(pdf_path.name)
        return [
            _page(0, "Recovered statement text page 1 " * 10, complete=True, finish_reason="stop"),
            _page(1, "Page 2 body text " * 10, complete=True, finish_reason="stop"),
        ]

    _install_fake_ocr(monkeypatch, ocr_fn=_ocr_fn, version="1.2.3", n_pages=2)

    res = mod.run_ocr(out_dir=out_dir, resume=True, local_cache_dir=tmp_path)
    assert res["processed"] == 1
    assert res["skipped_existing"] == 1
    assert res["legacy_mismatched_rows"] == 0
    assert res["config_mismatched_rows"] == 0
    assert ocred_paths == [f"{sha_b}.pdf"]
    assert not (out_dir / ".tmp_pdf").exists()

    report = mod.package_and_validate(out_dir=out_dir)
    assert report["total_targets"] == 2
    assert report["legacy_row_count"] == 0
    assert report["text_truncated_count"] == 0
    assert report["overall"]["recovered_ge_400_chars"] == 2
    assert report["overall"]["page_status_counts"] == {"ok": 2}
    assert report["overall"]["text_origin_counts"] == {"ocr": 2}
    assert report["by_cohort"]["ocr_unreadable"]["recovered_ge_400_pct"] == 100.0

    tbl = pq.read_table(out_dir / "rescued_p15.parquet")
    assert tbl.num_rows == 2
    assert tbl.schema.field("saved_body").type == pa.binary(32)
    assert tbl.schema.field("text_origin").type == pa.string()
    assert tbl.schema.field("ocr_engine").type == pa.string()
    assert tbl.schema.field("ocr_version").type == pa.string()
    assert tbl.schema.field("dpi").type == pa.int64()
    assert tbl.schema.field("page_status").type == pa.string()
    assert tbl.schema.field("full_char_count").type == pa.int64()
    assert tbl.schema.field("text_truncated").type == pa.bool_()
    assert tbl.column("ocr_engine").to_pylist() == ["apple-vision", "apple-vision"]
    assert tbl.column("ocr_version").to_pylist() == ["1.2.3", "1.2.3"]
    assert tbl.column("dpi").to_pylist() == [200, 200]
    assert tbl.column("text_origin").to_pylist() == ["ocr", "ocr"]
    assert tbl.column("page_status").to_pylist() == ["ok", "ok"]
    assert tbl.column("text_truncated").to_pylist() == [False, False]
    assert (out_dir / "validation_report.json").is_file()
    assert (out_dir / "spot_check_10.md").is_file()


def test_stream_download_verified_pdf_handles_suffixless_and_fallback(tmp_path: Path) -> None:
    payload = b"%PDF-1.7\nUncompressed new-spec body.\n%%EOF\n"
    sha = hashlib.sha256(payload).hexdigest()
    gz_url = f"https://congressional-data.spicygov.ai/bodies/sha256/{sha[:2]}/{sha}.gz"
    raw_url = f"https://congressional-data.spicygov.ai/bodies/sha256/{sha[:2]}/{sha}"

    seen_urls: list[str] = []

    def fallback_opener(req, timeout=60.0):
        del timeout
        seen_urls.append(req.full_url)
        if req.full_url == gz_url:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        assert req.full_url == raw_url
        return _FakeResponse(payload)

    dst = tmp_path / "fallback.pdf"
    st, n_b, err = mod.stream_download_verified_pdf(sha, dst, retries=0, opener=fallback_opener)
    assert st == "ok" and err is None
    assert n_b == len(payload)
    assert dst.read_bytes() == payload
    assert seen_urls == [gz_url, raw_url]

    # Explicit saved_suffix="" skips the .gz probe and goes straight to suffix-less URL.
    seen_urls.clear()
    dst_direct = tmp_path / "direct.pdf"
    st_dir, n_dir, err_dir = mod.stream_download_verified_pdf(
        sha, dst_direct, saved_suffix="", retries=0, opener=fallback_opener
    )
    assert st_dir == "ok" and err_dir is None
    assert n_dir == len(payload)
    assert seen_urls == [raw_url]

    # SHA mismatch on uncompressed body still fails closed.
    bad_dst = tmp_path / "bad_raw.pdf"
    st_bad, _n_bad, _err_bad = mod.stream_download_verified_pdf(
        "f" * 64,
        bad_dst,
        saved_suffix="",
        retries=0,
        opener=lambda req, timeout=60.0: _FakeResponse(payload),
    )
    assert st_bad == "sha_mismatch"
    assert not bad_dst.exists()


def test_run_ocr_retry_fetch_errors_updates_latest_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_a = b"%PDF-1.4 OK"
    pdf_b = b"%PDF-1.4 RETRY"
    sha_a = hashlib.sha256(pdf_a).hexdigest()
    sha_b = hashlib.sha256(pdf_b).hexdigest()

    (tmp_path / f"{sha_a}.pdf").write_bytes(pdf_a)
    (tmp_path / f"{sha_b}.pdf").write_bytes(pdf_b)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    targets = [
        {
            "saved_body_hex": sha_a,
            "saved_suffix": ".gz",
            "saved_bytes": 400_000,
            "doc_key": "doc_ok",
            "doc_keys": ["doc_ok"],
            "link_keys": ["0000000000000001"],
            "filename": "ok.pdf",
            "orig_status": "ocr_unreadable",
            "orig_chars": 0,
            "cohorts": ["ocr_unreadable"],
            "is_sentinel": False,
        },
        {
            "saved_body_hex": sha_b,
            "saved_suffix": "",
            "saved_bytes": 400_000,
            "doc_key": "doc_retry",
            "doc_keys": ["doc_retry"],
            "link_keys": ["0000000000000002"],
            "filename": "retry.pdf",
            "orig_status": "ocr_unreadable",
            "orig_chars": 0,
            "cohorts": ["ocr_unreadable"],
            "is_sentinel": False,
        },
    ]
    (out_dir / "targets.jsonl").write_text("".join(json.dumps(t) + "\n" for t in targets), encoding="utf-8")

    prior_rows = [
        {
            "saved_body_hex": sha_a,
            "doc_key": "doc_ok",
            "filename": "ok.pdf",
            "saved_bytes": 400_000,
            "cohorts": ["ocr_unreadable"],
            "orig_status": "ocr_unreadable",
            "orig_chars": 0,
            "is_sentinel": False,
            "elapsed_s": 0.5,
            "rescued_status": "ok",
            "page_failure_mode": "vector_outlined",
            "page_status": "ok",
            "page_statuses": [],
            "text_origin": "ocr",
            "ocr_engine": "apple-vision",
            "ocr_version": "1.2.3",
            "dpi": 200,
            "n_pages_total": 1,
            "pages_ocred": 1,
            "rescued_chars": 500,
            "full_char_count": 500,
            "rescued_p12_chars": 500,
            "text_truncated": False,
            "used_raster_ocr": True,
            "max_path_count": 300,
            "max_image_count": 0,
            "backends": ["apple-vision:accurate:b1"],
            "rescued_text": "Already rescued " * 35,
            "rescued_text_sha256": hashlib.sha256(("Already rescued " * 35).encode()).hexdigest(),
            "error": None,
        },
        {
            "saved_body_hex": sha_b,
            "doc_key": "doc_retry",
            "filename": "retry.pdf",
            "saved_bytes": 400_000,
            "cohorts": ["ocr_unreadable"],
            "orig_status": "ocr_unreadable",
            "orig_chars": 0,
            "is_sentinel": False,
            "elapsed_s": 0.1,
            "rescued_status": "fetch_error",
            "page_failure_mode": "fetch_error",
            "page_status": "fetch_error",
            "page_statuses": [],
            "text_origin": "none",
            "ocr_engine": "apple-vision",
            "ocr_version": "1.2.3",
            "dpi": 200,
            "n_pages_total": 0,
            "pages_ocred": 0,
            "rescued_chars": 0,
            "full_char_count": 0,
            "rescued_p12_chars": 0,
            "text_truncated": False,
            "used_raster_ocr": False,
            "max_path_count": 0,
            "max_image_count": 0,
            "backends": [],
            "rescued_text": "",
            "rescued_text_sha256": hashlib.sha256(b"").hexdigest(),
            "error": "http_404",
        },
    ]
    (out_dir / "rescued_pages.jsonl").write_text("".join(json.dumps(r) + "\n" for r in prior_rows), encoding="utf-8")

    ocred: list[str] = []
    _install_fake_ocr(
        monkeypatch,
        ocr_fn=lambda pdf_path, **_kw: (
            ocred.append(pdf_path.name)
            or [_page(0, "Recovered suffixless body " * 20, complete=True, finish_reason="stop")]
        ),
        version="1.2.3",
        n_pages=1,
    )

    res = mod.run_ocr(out_dir=out_dir, resume=True, retry_fetch_errors=True, local_cache_dir=tmp_path)
    assert res["processed"] == 1
    assert ocred == [f"{sha_b}.pdf"]
    report = mod.package_and_validate(out_dir=out_dir)
    assert report["overall"]["status_counts"] == {"ok": 2}
    assert report["overall"]["recovered_ge_400_chars"] == 2


def test_no_personal_home_paths_in_rescue_script() -> None:
    text = (ROOT / "scripts/measure/docmeta_v7_ocr_rescue.py").read_text(encoding="utf-8")
    for prefix in ("/" + "Users/", "/" + "home/"):
        assert prefix not in text, f"Found hardcoded host home path prefix {prefix!r}"


@pytest.mark.parametrize(
    ("label", "outs", "n_pages", "expected_status", "expected_page_status"),
    [
        (
            "complete_false",
            [_page(0, "Partial text", complete=False, finish_reason="stop")],
            1,
            "incomplete_ocr",
            "incomplete",
        ),
        (
            "finish_reason_length",
            [_page(0, "Cut off text", complete=True, finish_reason="length")],
            1,
            "incomplete_ocr",
            "truncated",
        ),
        (
            "finish_reason_missing",
            [_page(0, "No stop reason", complete=True)],
            1,
            "incomplete_ocr",
            "incomplete",
        ),
        (
            "complete_truthy_non_bool",
            [_page(0, "Non-bool complete", complete=1, finish_reason="stop")],
            1,
            "incomplete_ocr",
            "incomplete",
        ),
        (
            "complete_omitted",
            [_page(0, "Missing metadata")],
            1,
            "incomplete_ocr",
            "incomplete",
        ),
        (
            "page_error_present",
            [_page(0, "Text with error", complete=True, finish_reason="stop", error="vision_timeout")],
            1,
            "ocr_error",
            "error",
        ),
        (
            "missing_page_in_set",
            [_page(0, "Only page 0", complete=True, finish_reason="stop")],
            2,
            "incomplete_ocr",
            "missing_pages",
        ),
        (
            "duplicate_page_in_set",
            [
                _page(0, "Dup page 0a", complete=True, finish_reason="stop"),
                _page(0, "Dup page 0b", complete=True, finish_reason="stop"),
            ],
            2,
            "incomplete_ocr",
            "missing_pages",
        ),
    ],
)
def test_incomplete_and_truncated_ocr_pages_rejected(
    tmp_path: Path,
    label: str,
    outs: list[object],
    n_pages: int,
    expected_status: str,
    expected_page_status: str,
) -> None:
    pdf_path = tmp_path / f"{label}.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    class _FakePdfDoc:
        def __init__(self, _p: str) -> None:
            pass

        def __len__(self) -> int:
            return n_pages

        def close(self) -> None:
            pass

    pipe = types.SimpleNamespace(ocr_pdf=lambda *_a, **_kw: outs)
    rec = mod._ocr_single_pdf(
        pipe,
        pdf_path,
        extract_native_fn=lambda _p, page_indices=None: [
            types.SimpleNamespace(path_count=0, image_count=1, native_body_char_count=0, native_char_count=0)
            for _ in (page_indices or list(range(n_pages)))
        ],
        pdfium_mod=types.SimpleNamespace(PdfDocument=_FakePdfDoc),
        dpi=200,
        max_pages=5,
        ocr_engine="apple-vision",
        ocr_version="1.2.3",
    )
    assert rec["rescued_status"] == expected_status
    assert rec["page_status"] == expected_page_status
    assert rec["rescued_text"] == ""
    assert rec["rescued_chars"] == 0
    assert rec["full_char_count"] == 0
    assert rec["text_origin"] == "none"
    assert rec["error"]


def test_incomplete_ocr_never_marked_done_on_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"%PDF-1.4 retry-incomplete"
    sha = hashlib.sha256(payload).hexdigest()
    (tmp_path / f"{sha}.pdf").write_bytes(payload)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = {
        "saved_body_hex": sha,
        "saved_suffix": ".gz",
        "saved_bytes": 400_000,
        "doc_key": "doc_inc",
        "doc_keys": ["doc_inc"],
        "link_keys": ["0000000000000003"],
        "filename": "inc.pdf",
        "orig_status": "ocr_unreadable",
        "orig_chars": 0,
        "cohorts": ["ocr_unreadable"],
        "is_sentinel": False,
    }
    (out_dir / "targets.jsonl").write_text(json.dumps(target) + "\n", encoding="utf-8")

    # Run 1: truncated length-capped page -> rejected and NOT marked done.
    _install_fake_ocr(
        monkeypatch,
        ocr_fn=lambda *_a, **_kw: [_page(0, "cut off text", complete=True, finish_reason="length")],
        version="1.2.3",
        n_pages=1,
    )
    r1 = mod.run_ocr(out_dir=out_dir, resume=True, local_cache_dir=tmp_path)
    assert r1["processed"] == 1 and r1["ok"] == 0 and r1["non_ok"] == 1

    # Run 2: same engine/version/DPI MUST retry the incomplete row, not skip it.
    calls = 0

    def _ok_ocr(*_a: object, **_kw: object) -> list[object]:
        nonlocal calls
        calls += 1
        return [_page(0, "Complete recovered text " * 25, complete=True, finish_reason="stop")]

    _install_fake_ocr(monkeypatch, ocr_fn=_ok_ocr, version="1.2.3", n_pages=1)
    r2 = mod.run_ocr(out_dir=out_dir, resume=True, local_cache_dir=tmp_path)
    assert r2["processed"] == 1 and r2["ok"] == 1 and calls == 1

    # Run 3: now that the key completed cleanly with status='ok', resume skips it.
    r3 = mod.run_ocr(out_dir=out_dir, resume=True, local_cache_dir=tmp_path)
    assert r3["processed"] == 0 and r3["skipped_existing"] == 1 and calls == 1


def test_checkpoint_key_invalidates_on_dpi_engine_version_and_legacy_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"%PDF-1.4 key-hygiene"
    sha = hashlib.sha256(payload).hexdigest()
    (tmp_path / f"{sha}.pdf").write_bytes(payload)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = {
        "saved_body_hex": sha,
        "saved_suffix": ".gz",
        "saved_bytes": 400_000,
        "doc_key": "doc_key_test",
        "doc_keys": ["doc_key_test"],
        "link_keys": ["0000000000000004"],
        "filename": "key.pdf",
        "orig_status": "ocr_unreadable",
        "orig_chars": 0,
        "cohorts": ["ocr_unreadable"],
        "is_sentinel": False,
    }
    (out_dir / "targets.jsonl").write_text(json.dumps(target) + "\n", encoding="utf-8")

    # Seed a legacy unkeyed 'ok' row (no ocr_engine, ocr_version, or dpi).
    legacy_text = "L" * 25_000
    legacy_row = {
        "saved_body_hex": sha,
        "doc_key": "doc_key_test",
        "filename": "key.pdf",
        "saved_bytes": 400_000,
        "cohorts": ["ocr_unreadable"],
        "orig_status": "ocr_unreadable",
        "orig_chars": 0,
        "is_sentinel": False,
        "elapsed_s": 0.4,
        "rescued_status": "ok",
        "page_failure_mode": "image_scan",
        "n_pages_total": 1,
        "pages_ocred": 1,
        "rescued_chars": 27_342,
        "rescued_p12_chars": 27_342,
        "used_raster_ocr": True,
        "max_path_count": 0,
        "max_image_count": 1,
        "backends": ["apple-vision:accurate:b1"],
        "rescued_text": legacy_text,
        "rescued_text_sha256": hashlib.sha256(legacy_text.encode("utf-8")).hexdigest(),
        "error": None,
    }
    (out_dir / "rescued_pages.jsonl").write_text(json.dumps(legacy_row) + "\n", encoding="utf-8")

    # Packaging the legacy file alone marks unknown provenance & detects silent pre-fix truncation honestly.
    legacy_report = mod.package_and_validate(out_dir=out_dir)
    assert legacy_report["legacy_row_count"] == 1
    assert legacy_report["text_truncated_count"] == 1
    legacy_tbl = pq.read_table(out_dir / "rescued_p15.parquet")
    assert legacy_tbl.column("ocr_engine").to_pylist() == ["unknown"]
    assert legacy_tbl.column("ocr_version").to_pylist() == ["unknown"]
    assert legacy_tbl.column("dpi").to_pylist() == [None]
    assert legacy_tbl.column("text_origin").to_pylist() == ["legacy_unknown"]
    assert legacy_tbl.column("page_status").to_pylist() == ["legacy_unknown"]
    assert legacy_tbl.column("full_char_count").to_pylist() == [27_342]
    assert legacy_tbl.column("text_truncated").to_pylist() == [True]

    init_calls: list[dict[str, object]] = []
    _install_fake_ocr(
        monkeypatch,
        ocr_fn=lambda *_a, **_kw: [_page(0, "Rescued text " * 40, complete=True, finish_reason="stop")],
        version="1.0.0",
        n_pages=1,
        init_kwargs_out=init_calls,
    )

    # Legacy row must NOT suppress a new keyed run.
    r_leg = mod.run_ocr(out_dir=out_dir, dpi=200, ocr_engine="apple-vision", resume=True, local_cache_dir=tmp_path)
    assert r_leg["processed"] == 1 and r_leg["legacy_mismatched_rows"] == 1

    # Exact same (sha, engine, version, dpi) IS skipped.
    r_same = mod.run_ocr(out_dir=out_dir, dpi=200, ocr_engine="apple-vision", resume=True, local_cache_dir=tmp_path)
    assert r_same["processed"] == 0 and r_same["skipped_existing"] == 1

    # Changing DPI invalidates checkpoint.
    r_dpi = mod.run_ocr(out_dir=out_dir, dpi=300, ocr_engine="apple-vision", resume=True, local_cache_dir=tmp_path)
    assert r_dpi["processed"] == 1 and r_dpi["config_mismatched_rows"] == 1

    # Changing ocr_version invalidates checkpoint.
    r_ver = mod.run_ocr(
        out_dir=out_dir,
        dpi=300,
        ocr_engine="apple-vision",
        ocr_version="2.0.0",
        resume=True,
        local_cache_dir=tmp_path,
    )
    assert r_ver["processed"] == 1

    # Changing ocr_engine invalidates checkpoint.
    r_eng = mod.run_ocr(
        out_dir=out_dir,
        dpi=300,
        ocr_engine="mlx-vlm",
        ocr_version="2.0.0",
        resume=True,
        local_cache_dir=tmp_path,
    )
    assert r_eng["processed"] == 1
    assert init_calls[-1]["backend"] == "mlx-vlm"

    # Filtered packaging selects exact config and fails closed when no matching row exists.
    filtered = mod.package_and_validate(out_dir=out_dir, ocr_engine="apple-vision", ocr_version="1.0.0", dpi=300)
    assert filtered["legacy_row_count"] == 0
    assert filtered["distinct_ocr_configs"] == [
        {"ocr_engine": "apple-vision", "ocr_version": "1.0.0", "dpi": 300, "count": 1}
    ]
    with pytest.raises(RuntimeError, match="Incomplete rescue run"):
        mod.package_and_validate(out_dir=out_dir, dpi=600)


def test_rescued_text_over_25k_is_not_truncated(tmp_path: Path) -> None:
    pdf_path = tmp_path / "long.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    long_body = ("Congressional hearing testimony line. " * 900).strip()
    assert len(long_body) > 30_000

    class _FakePdfDoc:
        def __init__(self, _p: str) -> None:
            pass

        def __len__(self) -> int:
            return 1

        def close(self) -> None:
            pass

    pipe = types.SimpleNamespace(
        ocr_pdf=lambda *_a, **_kw: [_page(0, long_body, complete=True, finish_reason="stop")]
    )
    rec = mod._ocr_single_pdf(
        pipe,
        pdf_path,
        extract_native_fn=lambda _p, page_indices=None: [
            types.SimpleNamespace(path_count=0, image_count=1, native_body_char_count=0, native_char_count=0)
            for _ in (page_indices or [0])
        ],
        pdfium_mod=types.SimpleNamespace(PdfDocument=_FakePdfDoc),
        dpi=200,
        max_pages=5,
        ocr_engine="apple-vision",
        ocr_version="1.2.3",
    )
    expected = f"--- Page 1 ---\n{long_body}"
    assert rec["rescued_status"] == "ok"
    assert rec["page_status"] == "ok"
    assert rec["rescued_text"] == expected
    assert len(rec["rescued_text"]) > 25_000
    assert rec["rescued_chars"] == len(expected)
    assert rec["full_char_count"] == len(expected)
    assert rec["text_truncated"] is False
    assert rec["rescued_text_sha256"] == hashlib.sha256(expected.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    ("outs", "expected_status", "expected_page_status", "expected_origin", "expected_raster"),
    [
        (
            [_page(0, "Native text", backend_used="native:pdfium", complete=True, finish_reason="stop")],
            "ok",
            "ok",
            "native_pdf_text",
            False,
        ),
        (
            [_page(0, "OCR text", backend_used="apple-vision:accurate:b1", complete=True, finish_reason="stop")],
            "ok",
            "ok",
            "ocr",
            True,
        ),
        (
            [
                _page(0, "Native p1", backend_used="native:pdfium", complete=True, finish_reason="stop"),
                _page(1, "OCR p2", backend_used="apple-vision:accurate:b1", complete=True, finish_reason="stop"),
            ],
            "ok",
            "ok",
            "mixed_native_and_ocr",
            True,
        ),
        (
            [
                _page(0, "   ", backend_used="apple-vision:accurate:b1", complete=True, finish_reason="stop"),
                _page(1, "Page 2 content", backend_used="apple-vision:accurate:b1", complete=True, finish_reason="stop"),
            ],
            "ok",
            "ok",
            "ocr",
            True,
        ),
        (
            [_page(0, "   ", backend_used="apple-vision:accurate:b1", complete=True, finish_reason="stop")],
            "empty_ocr",
            "empty",
            "none",
            True,
        ),
    ],
)
def test_text_origin_and_blank_page_provenance(
    tmp_path: Path,
    outs: list[object],
    expected_status: str,
    expected_page_status: str,
    expected_origin: str,
    expected_raster: bool,
) -> None:
    pdf_path = tmp_path / "origin.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    n_pages = len(outs)

    class _FakePdfDoc:
        def __init__(self, _p: str) -> None:
            pass

        def __len__(self) -> int:
            return n_pages

        def close(self) -> None:
            pass

    pipe = types.SimpleNamespace(ocr_pdf=lambda *_a, **_kw: outs)
    rec = mod._ocr_single_pdf(
        pipe,
        pdf_path,
        extract_native_fn=lambda _p, page_indices=None: [
            types.SimpleNamespace(path_count=0, image_count=1, native_body_char_count=0, native_char_count=0)
            for _ in (page_indices or list(range(n_pages)))
        ],
        pdfium_mod=types.SimpleNamespace(PdfDocument=_FakePdfDoc),
        dpi=200,
        max_pages=5,
        ocr_engine="apple-vision",
        ocr_version="1.2.3",
    )
    assert rec["rescued_status"] == expected_status
    assert rec["page_status"] == expected_page_status
    assert rec["text_origin"] == expected_origin
    assert rec["used_raster_ocr"] is expected_raster
    assert rec["ocr_engine"] == "apple-vision"
    assert rec["ocr_version"] == "1.2.3"
    assert rec["dpi"] == 200

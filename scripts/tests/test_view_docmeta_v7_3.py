"""Tests for `scripts/view_docmeta_v7_3.py` (`docmeta_v7_3.parquet` corpus viewer)."""

from __future__ import annotations

import datetime as dt
import gzip
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import urlopen

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_viewer():
    spec = importlib.util.spec_from_file_location("view_docmeta_v7_3", ROOT / "scripts" / "view_docmeta_v7_3.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


viewer = _load_viewer()


def _make_warc_html(html_bytes: bytes) -> bytes:
    http_block = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n"
        b"Content-Length: " + str(len(html_bytes)).encode("ascii") + b"\r\n\r\n" + html_bytes
    )
    warc_header = (
        b"WARC/1.0\r\n"
        b"WARC-Type: response\r\n"
        b"Content-Length: " + str(len(http_block)).encode("ascii") + b"\r\n\r\n"
    )
    return warc_header + http_block + b"\r\n\r\n"


def _write_fixture_corpus(tmp_path: Path) -> tuple[Path, list[Path], Path, dict[str, bytes]]:
    corpus_dir = tmp_path / "docmeta-v7-corpus"
    sealed_dir = corpus_dir / "sealed"
    topup_dir = corpus_dir / "topup_budget"
    rel_dir = tmp_path / "published_release"
    sealed_dir.mkdir(parents=True)
    topup_dir.mkdir(parents=True)
    rel_dir.mkdir(parents=True)

    raw_bidi_text = "\u202dTESTIMONY OF JANE DOE\u202c\nDate: March 18, 2025\nIssuer: Acme Foundation\nBody text."
    raw_plain_text = "<p>H.R. 4210 Markup Packet</p>\nAdopted June 2, 2026 by voice vote."

    c1 = corpus_dir / "candidates_v7_3.jsonl"
    c1.write_text(
        json.dumps(
            {
                "doc_key": "k1",
                "filename": "doe_testimony.pdf",
                "source_pool": "archive_v6_2",
                "stratum": "ssot:witness",
                "effective_format": "pdf",
                "text": raw_bidi_text,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    c2 = topup_dir / "candidates_budget_topup.jsonl"
    c2.write_text(
        json.dumps(
            {
                "doc_key": "k2",
                "filename": "hr4210_markup.html",
                "source_pool": "archive_v6_2",
                "stratum": "unlocked_tail:html",
                "effective_format": "html",
                "text": raw_plain_text,
            }
        )
        + "\n"
        + json.dumps(
            {
                "doc_key": "k3",
                "filename": "notes.docx",
                "source_pool": "archive_v6_2",
                "stratum": "other",
                "effective_format": "docx",
                "text": "Docx notes",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    schema = pa.schema(
        [
            ("doc_key", pa.string()),
            ("link_key_hex", pa.string()),
            ("body_sha256", pa.string()),
            ("effective_body_sha_hex", pa.string()),
            ("text_window_spec", pa.string()),
            ("text_window_sha256", pa.string()),
            ("split", pa.string()),
            ("verdict", pa.string()),
            ("consensus_families", pa.list_(pa.string())),
            ("specialist_teacher", pa.string()),
            ("status", pa.string()),
            ("media_format", pa.string()),
            ("is_packet", pa.bool_()),
            ("contains_genres", pa.list_(pa.string())),
            ("primary_genre", pa.string()),
            ("archive_document_kind", pa.string()),
            ("specialist_family", pa.string()),
            ("subkind", pa.string()),
            ("verbatim_title", pa.string()),
            ("doc_date", pa.string()),
            ("chamber", pa.string()),
            ("congress", pa.int64()),
            ("committees", pa.list_(pa.string())),
            ("gist", pa.string()),
            ("topics", pa.list_(pa.string())),
            ("rationale", pa.string()),
            ("title_span_json", pa.string()),
            ("date_spans_json", pa.string()),
            ("specialist_payload_json", pa.string()),
            ("codebook_version", pa.string()),
            ("crosswalk_congress_gov_types", pa.list_(pa.string())),
            ("crosswalk_docs_house_codes", pa.list_(pa.string())),
            ("crosswalk_lcgft_uris", pa.list_(pa.string())),
        ]
    )

    title_start = raw_bidi_text.index("TESTIMONY OF JANE DOE")
    issuer_start = raw_bidi_text.index("Acme Foundation")
    date_start = raw_bidi_text.index("March 18, 2025")

    pdf = b"%PDF-1.7\n%Synthetic PDF bytes\n%%EOF"
    warc_gzip = gzip.compress(_make_warc_html(b"<html><body>Hello WARC</body></html>"), mtime=0)
    docx = b"PK\x03\x04FAKE_DOCX"
    sb1, sb2, sb3 = (sha256(body).hexdigest() for body in (pdf, warc_gzip, docx))

    rows = [
        {
            "doc_key": "k1",
            "link_key_hex": "00010001",
            "body_sha256": sb1,
            "effective_body_sha_hex": sb1,
            "text_window_spec": "p12_clean_or_raw_head_9000",
            "text_window_sha256": "w1",
            "split": "train",
            "verdict": "auto_accept_gold",
            "consensus_families": ["claude", "codex", "gemini"],
            "specialist_teacher": "claude",
            "status": "usable",
            "media_format": "prose",
            "is_packet": False,
            "contains_genres": [],
            "primary_genre": "witness_testimony",
            "archive_document_kind": "witness-statement",
            "specialist_family": "testimony_bio_disclosure",
            "subkind": "public_witness",
            "verbatim_title": "TESTIMONY OF JANE DOE",
            "doc_date": "2025-03-18",
            "chamber": "house",
            "congress": 119,
            "committees": ["House Energy"],
            "gist": "Testimony on AI weather modeling.",
            "topics": ["weather", "AI"],
            "rationale": "Single witness testimony.",
            "title_span_json": json.dumps({"quote": "TESTIMONY OF JANE DOE", "start": title_start, "end": title_start + 21}),
            "date_spans_json": json.dumps([{"quote": "March 18, 2025", "start": date_start, "end": date_start + 14}]),
            "specialist_payload_json": json.dumps(
                {
                    "issuer_org": "Acme Foundation",
                    "issuer_org_span": {"quote": "Acme Foundation", "start": issuer_start, "end": issuer_start + 15},
                }
            ),
            "codebook_version": "cb1",
            "crosswalk_congress_gov_types": ["Witness Statement"],
            "crosswalk_docs_house_codes": ["WS"],
            "crosswalk_lcgft_uris": ["http://example.org/ws"],
        },
        {
            "doc_key": "k2",
            "link_key_hex": "00020002",
            "body_sha256": sb2,
            "effective_body_sha_hex": sb2,
            "text_window_spec": "p12_clean_or_raw_head_9000",
            "text_window_sha256": "w2",
            "split": "sealed_temporal_2026",
            "verdict": "checkeval_resolved",
            "consensus_families": ["claude", "codex"],
            "specialist_teacher": "claude",
            "status": "usable",
            "media_format": "prose",
            "is_packet": True,
            "contains_genres": ["bill_or_amendment", "committee_vote_or_action"],
            "primary_genre": "committee_vote_or_action",
            "archive_document_kind": "committee-action",
            "specialist_family": "transcript_vote_attendance",
            "subkind": "markup_packet",
            "verbatim_title": "H.R. 4210 Markup Packet",
            "doc_date": "2026-06-02",
            "chamber": "senate",
            "congress": 119,
            "committees": ["Senate Commerce"],
            "gist": "Combined bill text and voice vote action.",
            "topics": ["telecom"],
            "rationale": "Packet combining bill and vote.",
            "title_span_json": json.dumps({"quote": "H.R. 4210 Markup Packet", "start": 3, "end": 26}),
            "date_spans_json": None,
            "specialist_payload_json": None,
            "codebook_version": "cb1",
            "crosswalk_congress_gov_types": [],
            "crosswalk_docs_house_codes": [],
            "crosswalk_lcgft_uris": [],
        },
        {
            "doc_key": "k3",
            "link_key_hex": "00030003",
            "body_sha256": sb3,
            "effective_body_sha_hex": sb3,
            "text_window_spec": "p12_clean_or_raw_head_9000",
            "text_window_sha256": "w3",
            "split": "dev_iter",
            "verdict": "auto_accept_gold",
            "consensus_families": ["claude", "codex", "gemini"],
            "specialist_teacher": None,
            "status": "stub_or_blank",
            "media_format": "unknown",
            "is_packet": False,
            "contains_genres": [],
            "primary_genre": None,
            "archive_document_kind": None,
            "specialist_family": None,
            "subkind": None,
            "verbatim_title": None,
            "doc_date": None,
            "chamber": None,
            "congress": None,
            "committees": [],
            "gist": "Blank stub page.",
            "topics": [],
            "rationale": "Empty whitespace body.",
            "title_span_json": None,
            "date_spans_json": None,
            "specialist_payload_json": None,
            "codebook_version": "cb1",
            "crosswalk_congress_gov_types": [],
            "crosswalk_docs_house_codes": [],
            "crosswalk_lcgft_uris": [],
        },
    ]

    parquet_path = sealed_dir / "docmeta_v7_3.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), parquet_path)

    # Published release detail.parquet & sources.parquet
    detail_rows = [
        {
            "link_key": bytes.fromhex("00010001"),
            "saved_body": bytes.fromhex(sb1),
            "saved_suffix": ".gz",
            "saved_media_type": "application/pdf",
            "saved_bytes": 1024,
            "format": "pdf",
            "filename": "doe_testimony.pdf",
            "src_start": 0,
            "src_len": 2,
        },
        {
            "link_key": bytes.fromhex("00020002"),
            "saved_body": bytes.fromhex(sb2),
            "saved_suffix": ".gz",
            "saved_media_type": "application/warc+gzip",
            "saved_bytes": 512,
            "format": "html",
            "filename": "hr4210_markup.html",
            "src_start": 2,
            "src_len": 1,
        },
        {
            "link_key": bytes.fromhex("00030003"),
            "saved_body": bytes.fromhex(sb3),
            "saved_suffix": ".gz",
            "saved_media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "saved_bytes": 256,
            "format": "docx",
            "filename": "notes.docx",
            "src_start": 0,
            "src_len": 0,
        },
    ]
    pq.write_table(
        pa.table(
            {
                "link_key": pa.array([r["link_key"] for r in detail_rows], type=pa.binary()),
                "saved_body": pa.array([r["saved_body"] for r in detail_rows], type=pa.binary()),
                "saved_suffix": [r["saved_suffix"] for r in detail_rows],
                "saved_media_type": [r["saved_media_type"] for r in detail_rows],
                "saved_bytes": pa.array([r["saved_bytes"] for r in detail_rows], type=pa.int64()),
                "format": [r["format"] for r in detail_rows],
                "filename": [r["filename"] for r in detail_rows],
                "src_start": pa.array([r["src_start"] for r in detail_rows], type=pa.int64()),
                "src_len": pa.array([r["src_len"] for r in detail_rows], type=pa.int64()),
            }
        ),
        rel_dir / "detail.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "list_row": [0, 0, 1],
                "ordinal": [0, 1, 0],
                "url": [
                    "https://energycommerce.house.gov/doe_testimony.pdf",
                    "https://web.archive.org/doe_testimony.pdf",
                    "https://commerce.senate.gov/hr4210_markup.html",
                ],
                "member_path": [None, None, None],
                "is_saved": [True, False, True],
                "first_seen": [dt.date(2025, 3, 18), dt.date(2025, 3, 19), dt.date(2026, 6, 2)],
                "listed_on": [
                    "https://energycommerce.house.gov/hearings/weather",
                    None,
                    "https://commerce.senate.gov/markups/hr4210",
                ],
                "link_text": ["Jane Doe Written Testimony", "Archive Mirror", "HR 4210 Markup"],
                "doc_type": ["Witness Statement", None, "Markup"],
                "posted": [None, None, None],
            }
        ),
        rel_dir / "sources.parquet",
    )

    (sealed_dir / "quarantined_v7_3.jsonl").write_text(
        json.dumps({"doc_key": "q1", "filename": "q1.pdf", "verdict": "quarantined_excluded", "deadlock_reason": "cover_truncation"}) + "\n",
        encoding="utf-8",
    )
    (sealed_dir / "deadlocks_v7_3.jsonl").write_text(
        json.dumps({"doc_key": "d1", "filename": "d1.pdf", "verdict": "deadlock_needs_owner", "deadlock_reason": "checkeval_explicit_ambiguous"}) + "\n",
        encoding="utf-8",
    )
    (sealed_dir / "MANIFEST.json").write_text(json.dumps({"gold_count": 3, "quarantined_count": 1, "deadlock_count": 1}), encoding="utf-8")

    blobs = {
        f"/bodies/sha256/{sb1[:2]}/{sb1}.gz": gzip.compress(pdf, mtime=0),
        f"/bodies/sha256/{sb2[:2]}/{sb2}.gz": warc_gzip,
        f"/bodies/sha256/{sb3[:2]}/{sb3}.gz": gzip.compress(docx, mtime=0),
    }
    return parquet_path, [c1, c2], rel_dir, blobs


def test_unwrap_warc_helper() -> None:
    raw_warc = _make_warc_html(b"<html><body>Hello</body></html>")
    body, ct = viewer.unwrap_warc_or_arc(raw_warc)
    assert body == b"<html><body>Hello</body></html>"
    assert ct == "text/html"
    assert viewer.unwrap_warc_or_arc(b"%PDF-1.7")[0] == b"%PDF-1.7"

    # Legacy Internet Archive ARC v1/v2 container with leading filedesc:// metadata record
    arc_meta = b"version-1\n"
    arc_http = b"HTTP/1.0 200 OK\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4\n%%EOF"
    raw_arc = (
        f"filedesc://old.arc 0.0.0.0 20110101000000 text/plain {len(arc_meta)}\n".encode("ascii")
        + arc_meta
        + b"\n"
        + f"https://example.gov/doc.pdf 1.2.3.4 20110101000001 application/pdf {len(arc_http)}\n".encode("ascii")
        + arc_http
        + b"\n"
    )
    arc_body, arc_ct = viewer.unwrap_warc_or_arc(raw_arc)
    assert arc_body == b"%PDF-1.4\n%%EOF"
    assert arc_ct == "application/pdf"


def test_store_filtering_spans_bidi_and_release_links(tmp_path: Path) -> None:
    parquet_path, candidates, rel_dir, _ = _write_fixture_corpus(tmp_path)
    store = viewer.DocMetaCorpusStore(
        parquet_path,
        candidate_paths=candidates,
        release_dir=rel_dir,
        blob_cache_dir=tmp_path / "blobs",
    )
    try:
        meta = store.get_meta()
        assert meta["total_gold"] == 3
        assert meta["text_covered_count"] == 3
        assert meta["detail_matched_count"] == 3
        assert meta["sources_matched_count"] == 2
        assert meta["quarantined_count"] == 1
        assert meta["deadlock_count"] == 1

        res_null = store.query_records({"primary_genre": viewer.NULL_SENTINEL})
        assert res_null["total"] == 1
        assert res_null["items"][0]["doc_key"] == "k3"

        res_pkt = store.query_records({"is_packet": "true"})
        assert res_pkt["total"] == 1
        assert res_pkt["items"][0]["doc_key"] == "k2"

        res_q = store.query_records({"q": "doe_testimony.pdf", "page_size": "1", "page": "1"})
        assert res_q["total"] == 1
        assert res_q["items"][0]["doc_key"] == "k1"

        rec = store.get_record("k1")
        assert rec is not None
        assert rec["bidi_chars_removed"] == 2
        by_field = {sp["field"]: sp for sp in rec["spans"]}
        assert by_field["title_span"]["status"] == "bidi_reanchored"
        assert by_field["issuer_org_span"]["status"] == "bidi_reanchored"
        assert rec["raw_file"]["preview_kind"] == "pdf"
        assert len(rec["raw_file"]["sources"]) == 2
        assert rec["raw_file"]["sources"][0]["url"] == "https://energycommerce.house.gov/doe_testimony.pdf"

        # DOCX must NOT be misclassified as xml due to "openxmlformats"
        rec_k3 = store.get_record("k3")
        assert rec_k3 is not None
        assert rec_k3["raw_file"]["preview_kind"] == "download_only"

        # HTML served from a .pdf URL must stay preview_kind="html", not "pdf"
        store._detail_meta["k1_html"] = {
            "saved_body_hex": "aa" * 32,
            "saved_suffix": ".gz",
            "saved_media_type": "text/html",
            "saved_bytes": 100,
            "detail_format": "html",
            "detail_filename": "fake_html_at_pdf_url.pdf",
            "src_start": 0,
            "src_len": 0,
        }
        store._cand_meta["k1_html"] = {"filename": "fake_html_at_pdf_url.pdf", "effective_format": "html"}
        html_pdf_info = store.build_raw_file_info("k1_html", {"doc_key": "k1_html", "effective_body_sha_hex": "aa" * 32})
        assert html_pdf_info["preview_kind"] == "html"
    finally:
        store.close()


def test_http_server_and_raw_proxy_endpoints(tmp_path: Path) -> None:
    parquet_path, candidates, rel_dir, blobs = _write_fixture_corpus(tmp_path)

    class FakeR2Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def do_GET(self) -> None:
            data = blobs.get(self.path)
            if data is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    r2_server = ThreadingHTTPServer(("127.0.0.1", 0), FakeR2Handler)
    r2_thread = threading.Thread(target=r2_server.serve_forever, daemon=True)
    r2_thread.start()

    store = viewer.DocMetaCorpusStore(
        parquet_path,
        candidate_paths=candidates,
        release_dir=rel_dir,
        raw_base=f"http://127.0.0.1:{r2_server.server_port}",
        blob_cache_dir=tmp_path / "blobs",
    )
    server = viewer.ThreadingHTTPServer(("127.0.0.1", 0), viewer.make_handler(store, viewer.DEFAULT_HTML))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        html_body = urlopen(f"{base}/").read().decode("utf-8")
        assert "Inline Raw File" in html_body

        rec = json.loads(urlopen(f"{base}/api/records/k1").read().decode("utf-8"))
        assert rec["raw_file"]["preview_kind"] == "pdf"
        assert rec["raw_file"]["viewer_url"] == "/api/raw/k1"

        # URL-encoded doc_key path segments decode cleanly
        rec_enc = json.loads(urlopen(f"{base}/api/records/k%31").read().decode("utf-8"))
        assert rec_enc["doc_key"] == "k1"

        # Inline PDF response must NOT include sandbox CSP
        with urlopen(f"{base}/api/raw/k1") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "application/pdf"
            assert resp.headers["Content-Disposition"].startswith('inline; filename="doe_testimony.pdf"')
            assert resp.headers.get("Content-Security-Policy") is None
            assert resp.read().startswith(b"%PDF-1.7")

        # Download PDF forces attachment
        with urlopen(f"{base}/api/raw/k1?download=1") as resp:
            assert resp.headers["Content-Disposition"].startswith('attachment; filename="doe_testimony.pdf"')

        # Unwrapped WARC HTML response MUST include sandbox CSP
        with urlopen(f"{base}/api/raw/k2") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "text/html; charset=utf-8"
            assert resp.headers.get("Content-Security-Policy") == "sandbox"
            assert resp.read() == b"<html><body>Hello WARC</body></html>"

        with urlopen(f"{base}/api/raw/k2?mode=source") as resp:
            assert resp.headers["Content-Type"] == "text/plain; charset=utf-8"
            assert resp.headers.get("Content-Security-Policy") == "sandbox"

        # Binary docx forces attachment
        with urlopen(f"{base}/api/raw/k3") as resp:
            assert resp.headers["Content-Disposition"].startswith('attachment; filename="notes.docx"')

        with pytest.raises(HTTPError) as exc_info:
            urlopen(f"{base}/api/raw/does-not-exist")
        assert exc_info.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        r2_server.shutdown()
        r2_server.server_close()
        store.close()


@pytest.fixture
def pdf_cache_entry(tmp_path: Path):
    parquet, candidates, release, blobs = _write_fixture_corpus(tmp_path)
    cache = tmp_path / "raw-cache"
    store = viewer.DocMetaCorpusStore(parquet, candidate_paths=candidates, release_dir=release, blob_cache_dir=cache)
    uri, stored_pdf = next(iter(blobs.items()))
    path = cache / Path(uri).parent.name / Path(uri).name
    path.parent.mkdir(parents=True)
    try:
        yield store, path, uri, stored_pdf
    finally:
        store.close()


def test_verified_alternate_cache_avoids_network(pdf_cache_entry, monkeypatch):
    store, path, _, stored_pdf = pdf_cache_entry
    path.write_bytes(b"wrong cached bytes")
    path.with_suffix(".pdf").write_bytes(gzip.decompress(stored_pdf))
    store._detail_meta.pop("k1")  # Select the ordinary inferred-suffix fallback sequence.

    def deny_network(*args, **kwargs):
        pytest.fail("a valid alternate cache entry should be used first")

    monkeypatch.setattr(viewer.urllib.request, "urlopen", deny_network)
    assert store.fetch_raw_file("k1")[0] == gzip.decompress(stored_pdf)
    assert path.read_bytes() == b"wrong cached bytes"


def test_download_replaces_invalid_cache_and_retains_its_bytes(pdf_cache_entry, monkeypatch):
    store, path, uri, stored_pdf = pdf_cache_entry
    invalid = b"wrong cached PDF body"
    path.write_bytes(invalid)
    requests = []

    def fetch(req, *, timeout):
        requests.append(req.full_url)
        return io.BytesIO(stored_pdf)

    monkeypatch.setattr(viewer.urllib.request, "urlopen", fetch)
    for _ in range(2):
        assert store.fetch_raw_file("k1")[0] == gzip.decompress(stored_pdf)
    assert requests == [store.raw_base + uri]
    assert path.read_bytes() == stored_pdf
    preserved = path.with_name(f"{path.name}.invalid-{sha256(invalid).hexdigest()}")
    assert preserved.read_bytes() == invalid


@pytest.mark.parametrize("fetched", [b"wrong response", b"\x1f\x8btruncated gzip"])
def test_invalid_download_is_never_saved_or_returned(pdf_cache_entry, monkeypatch, fetched):
    store, path, _, _ = pdf_cache_entry
    monkeypatch.setattr(viewer.urllib.request, "urlopen", lambda req, **kwargs: io.BytesIO(fetched))

    with pytest.raises(RuntimeError, match="SHA-256 verification"):
        store.fetch_raw_file("k1")
    assert not path.exists()


def test_not_found_fallback_retains_invalid_cache_and_fails_closed(pdf_cache_entry, monkeypatch):
    store, path, _, _ = pdf_cache_entry
    path.write_bytes(b"known digest mismatch")

    def missing(req, **kwargs):
        raise HTTPError(req.full_url, 404, "missing", None, None)

    monkeypatch.setattr(viewer.urllib.request, "urlopen", missing)
    with pytest.raises(RuntimeError, match="SHA-256 verification"):
        store.fetch_raw_file("k1")
    assert path.read_bytes() == b"known digest mismatch"


def _write_prediction_row(
    *,
    doc_key: str,
    split: str,
    status: str | None,
    media_format: str | None,
    is_packet: bool | None,
    primary_genre: str | None,
    raw_ungrounded_fields: list[str] | None = None,
    valid_json: bool = True,
    valid_schema: bool = True,
) -> dict:
    return {
        "doc_key": doc_key,
        "split": split,
        "valid_json": valid_json,
        "valid_schema": valid_schema,
        "finish_reason": "stop",
        "elapsed_sec": 0.42,
        "prompt_tokens": 512,
        "completion_tokens": 128,
        "raw_ungrounded_fields": raw_ungrounded_fields or [],
        "core": {
            "status": status,
            "media_format": media_format,
            "is_packet": is_packet,
            "primary_genre": primary_genre,
            "specialist_family": None,
            "subkind": None,
            "verbatim_title": f"Student title for {doc_key}",
            "doc_date": "2026-01-15",
            "chamber": "house",
            "congress": 119,
            "committees": [],
            "gist": f"Student gist for {doc_key}",
            "rationale": "Synthetic prediction rationale",
        },
        "specialist": {},
    }


def test_ppi_anchor_store_and_http_endpoints(tmp_path: Path) -> None:
    import json
    from urllib.request import Request

    import duckdb

    parquet_path, candidates, rel_dir, _blobs = _write_fixture_corpus(tmp_path)

    con = duckdb.connect()
    try:
        base_rows = con.execute(
            """
            SELECT doc_key, split, verdict, status, media_format, is_packet, primary_genre
            FROM read_parquet(?)
            ORDER BY doc_key
            """,
            [str(parquet_path)],
        ).fetchall()
    finally:
        con.close()
    row_by_key = {
        r[0]: {
            "split": r[1],
            "verdict": r[2],
            "status": r[3],
            "media_format": r[4],
            "is_packet": r[5],
            "primary_genre": r[6],
        }
        for r in base_rows
    }

    # 1. Verify get_record("k2") / get_record("k3") prediction overlay directly on base fixture
    base_pred_path = tmp_path / "base_predictions.jsonl"
    base_preds = [
        _write_prediction_row(
            doc_key="k1",
            split=row_by_key["k1"]["split"],
            status=row_by_key["k1"]["status"],
            media_format=row_by_key["k1"]["media_format"],
            is_packet=row_by_key["k1"]["is_packet"],
            primary_genre=row_by_key["k1"]["primary_genre"],
        ),
        _write_prediction_row(
            doc_key="k2",
            split=row_by_key["k2"]["split"],
            status=row_by_key["k2"]["status"],
            media_format=row_by_key["k2"]["media_format"],
            is_packet=row_by_key["k2"]["is_packet"],
            primary_genre="mismatched_genre",
            raw_ungrounded_fields=["doc_date"],
        ),
        _write_prediction_row(
            doc_key="k3",
            split=row_by_key["k3"]["split"],
            status="stub_or_blank",
            media_format=None,
            is_packet=None,
            primary_genre=None,
        ),
    ]
    base_pred_path.write_text("\n".join(json.dumps(r) for r in base_preds) + "\n", encoding="utf-8")

    overlay_store = viewer.DocMetaCorpusStore(
        parquet_path,
        candidate_paths=candidates,
        release_dir=rel_dir,
        predictions_path=base_pred_path,
        anchor_split="sealed_temporal_2026",
        anchor_size=1,
        anchor_file=tmp_path / "overlay_anchor.jsonl",
    )
    try:
        rec_k2 = overlay_store.get_record("k2")
        assert rec_k2 is not None
        sp_k2 = rec_k2["student_prediction"]
        assert sp_k2 is not None
        assert sp_k2["diff"]["exact_4tuple_match"] == 0.0
        assert "primary_genre" in sp_k2["diff"]["diff_fields"]
        assert sp_k2["raw_ungrounded_fields"] == ["doc_date"]

        rec_k3 = overlay_store.get_record("k3")
        assert rec_k3 is not None
        assert rec_k3["student_prediction"]["core"]["status"] == "stub_or_blank"
        assert rec_k3["student_prediction"]["core"]["primary_genre"] is None
    finally:
        overlay_store.close()

    # 2. Build an expanded corpus with 5 rows in sealed_temporal_2026 to exercise n=3 anchor + PPI++
    ppi_parquet = tmp_path / "ppi_corpus.parquet"
    con = duckdb.connect()
    try:
        con.execute(
            f"""
            COPY (
                SELECT * FROM read_parquet('{str(parquet_path).replace("'", "''")}')
                UNION ALL
                SELECT * REPLACE ('p1' AS doc_key, 'sealed_temporal_2026' AS split, 'bill_text' AS primary_genre, '3/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
                UNION ALL
                SELECT * REPLACE ('p2' AS doc_key, 'sealed_temporal_2026' AS split, 'hearing_transcript' AS primary_genre, '2/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
                UNION ALL
                SELECT * REPLACE ('p3' AS doc_key, 'sealed_temporal_2026' AS split, 'committee_report' AS primary_genre, '3/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
                UNION ALL
                SELECT * REPLACE ('p4' AS doc_key, 'sealed_temporal_2026' AS split, 'hearing_transcript' AS primary_genre, '3/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
            ) TO '{str(ppi_parquet).replace("'", "''")}' (FORMAT PARQUET)
            """
        )
        sealed_rows = con.execute(
            """
            SELECT doc_key, split, status, media_format, is_packet, primary_genre
            FROM read_parquet(?)
            WHERE split = 'sealed_temporal_2026'
            ORDER BY doc_key
            """,
            [str(ppi_parquet)],
        ).fetchall()
    finally:
        con.close()

    ppi_preds_path = tmp_path / "ppi_predictions.jsonl"
    pred_lines = []
    for doc_key, split, status, media_format, is_packet, primary_genre in sealed_rows:
        pred_genre = "mismatched_genre" if doc_key in {"k2", "p2"} else primary_genre
        pred_lines.append(
            json.dumps(
                _write_prediction_row(
                    doc_key=doc_key,
                    split=split,
                    status=status,
                    media_format=media_format,
                    is_packet=is_packet,
                    primary_genre=pred_genre,
                )
            )
        )
    ppi_preds_path.write_text("\n".join(pred_lines) + "\n", encoding="utf-8")

    anchor_file = tmp_path / "anchor_reviews.jsonl"
    store = viewer.DocMetaCorpusStore(
        ppi_parquet,
        candidate_paths=candidates,
        release_dir=rel_dir,
        predictions_path=ppi_preds_path,
        anchor_split="sealed_temporal_2026",
        anchor_size=3,
        anchor_seed=42,
        anchor_file=anchor_file,
    )
    server = viewer.ThreadingHTTPServer(("127.0.0.1", 0), viewer.make_handler(store, viewer.DEFAULT_HTML))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        html_body = urlopen(f"{base}/").read().decode("utf-8")
        assert "PPI++ Anchor" in html_body
        assert "Inline Raw File" in html_body

        anchor_payload = json.loads(urlopen(f"{base}/api/ppi-anchor").read().decode("utf-8"))
        summary0 = anchor_payload["summary"]
        items0 = anchor_payload["items"]
        assert summary0["split_total"] == 5
        assert summary0["anchor_in_split"] == 3
        assert summary0["predictions_matched_count"] == 5
        assert len(items0) == 3
        assert summary0["student_exact_4tuple_ppi"] is None

        # Post reviews for all 3 anchor docs: (T,T), (F,T), (F,F)
        verdicts = [
            (items0[0]["doc_key"], True, True, "clean match"),
            (items0[1]["doc_key"], False, True, "student wrong"),
            (items0[2]["doc_key"], False, False, "shared blind spot"),
        ]
        last_resp = None
        for dk, s_ok, g_ok, notes in verdicts:
            req = Request(
                f"{base}/api/ppi-anchor/review",
                data=json.dumps({"doc_key": dk, "student_ok": s_ok, "gold_ok": g_ok, "notes": notes}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req) as resp:
                assert resp.status == 200
                last_resp = json.loads(resp.read().decode("utf-8"))

        assert last_resp is not None
        summary1 = last_resp["summary"]
        assert summary1["reviewed_student_count"] == 3
        assert summary1["reviewed_gold_count"] == 3
        assert summary1["reviewed_both_count"] == 3
        assert summary1["matrix_2x2"] == {
            "both_ok": 1,
            "student_ok_gold_wrong": 0,
            "student_wrong_gold_ok": 1,
            "both_wrong": 1,
            "total": 3,
        }
        assert summary1["student_exact_4tuple_ppi"]["bootstrap_t"]["n_labeled"] == 3
        assert summary1["student_exact_4tuple_ppi"]["asymptotic"]["n_labeled"] == 3
        assert summary1["student_primary_genre_ppi"] is not None
        assert summary1["sealed_gold_ppi"] is not None

        # Re-read GET /api/ppi-anchor verifies persistence
        reloaded = json.loads(urlopen(f"{base}/api/ppi-anchor").read().decode("utf-8"))
        assert reloaded["summary"]["reviewed_both_count"] == 3

        # GET /api/ppi-anchor/export returns downloadable JSON report
        with urlopen(f"{base}/api/ppi-anchor/export") as exp_resp:
            assert exp_resp.status == 200
            assert "ppi_anchor_report_sealed_temporal_2026.json" in exp_resp.headers["Content-Disposition"]
            exp_data = json.loads(exp_resp.read().decode("utf-8"))
        assert exp_data["summary"]["reviewed_both_count"] == 3
        assert len(exp_data["items"]) == 3

        # Error checks: invalid JSON -> 400, non-bool student_ok -> 400, unknown doc_key -> 404
        bad_json_req = Request(
            f"{base}/api/ppi-anchor/review",
            data=b"{not-json",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(HTTPError) as exc_bad_json:
            urlopen(bad_json_req)
        assert exc_bad_json.value.code == 400

        bad_bool_req = Request(
            f"{base}/api/ppi-anchor/review",
            data=json.dumps({"doc_key": items0[0]["doc_key"], "student_ok": "yes", "gold_ok": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(HTTPError) as exc_bad_bool:
            urlopen(bad_bool_req)
        assert exc_bad_bool.value.code == 400

        missing_req = Request(
            f"{base}/api/ppi-anchor/review",
            data=json.dumps({"doc_key": "no-such-doc", "student_ok": True, "gold_ok": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(HTTPError) as exc_missing:
            urlopen(missing_req)
        assert exc_missing.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        store.close()


def test_discover_predictions_path_and_cli_ppi_report(tmp_path: Path, monkeypatch, capsys) -> None:
    import json
    import os
    import sys

    archive_root = tmp_path / "archive-release"
    older = archive_root / "docmeta-v7-student-20261126" / "eval" / "m1" / "sealed_temporal_2026_predictions.jsonl"
    newer = archive_root / "docmeta-v7-student-20261127" / "eval" / "m2" / "sealed_temporal_2026_predictions.jsonl"
    empty_newest = archive_root / "docmeta-v7-student-20261128" / "eval" / "m3" / "sealed_temporal_2026_predictions.jsonl"
    for p in (older, newer, empty_newest):
        p.parent.mkdir(parents=True, exist_ok=True)
    older.write_text('{"doc_key":"a"}\n', encoding="utf-8")
    newer.write_text('{"doc_key":"b"}\n', encoding="utf-8")
    empty_newest.write_text("", encoding="utf-8")

    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    os.utime(empty_newest, (3000, 3000))

    discovered = viewer.discover_predictions_path("sealed_temporal_2026", archive_root=archive_root)
    assert discovered == newer

    parquet_path, candidates, rel_dir, _blobs = _write_fixture_corpus(tmp_path / "cli_fix")
    pred_path = tmp_path / "cli_preds.jsonl"
    pred_path.write_text(
        json.dumps(
            _write_prediction_row(
                doc_key="k2",
                split="sealed_temporal_2026",
                status="usable",
                media_format="html",
                is_packet=False,
                primary_genre="hearing_transcript",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    anchor_file = tmp_path / "cli_anchor.jsonl"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "view_docmeta_v7_3.py",
            "--parquet",
            str(parquet_path),
            "--candidates",
            str(candidates[0]),
            "--release-dir",
            str(rel_dir),
            "--predictions",
            str(pred_path),
            "--anchor-split",
            "sealed_temporal_2026",
            "--anchor-size",
            "1",
            "--anchor-file",
            str(anchor_file),
            "--ppi-anchor-report",
        ],
    )
    rc = viewer.main()
    assert rc == 0
    out = capsys.readouterr().out
    assert "sealed_temporal_2026" in out
    assert "PPI++" in out


def test_safeguards_http_endpoints_and_cli_report(tmp_path: Path, monkeypatch, capsys) -> None:
    import json
    import sys

    import duckdb

    parquet_path, candidates, rel_dir, _blobs = _write_fixture_corpus(tmp_path)
    ppi_parquet = tmp_path / "sg_corpus.parquet"
    con = duckdb.connect()
    try:
        con.execute(
            f"""
            COPY (
                SELECT * FROM read_parquet('{str(parquet_path).replace("'", "''")}')
                UNION ALL
                SELECT * REPLACE ('p1' AS doc_key, 'sealed_temporal_2026' AS split, 'bill_text' AS primary_genre, '3/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
                UNION ALL
                SELECT * REPLACE ('p2' AS doc_key, 'sealed_temporal_2026' AS split, 'hearing_transcript' AS primary_genre, '2/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
                UNION ALL
                SELECT * REPLACE ('p3' AS doc_key, 'sealed_temporal_2026' AS split, 'committee_report' AS primary_genre, '3/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
                UNION ALL
                SELECT * REPLACE ('p4' AS doc_key, 'sealed_temporal_2026' AS split, 'hearing_transcript' AS primary_genre, '3/3' AS verdict)
                FROM read_parquet('{str(parquet_path).replace("'", "''")}') WHERE doc_key = 'k2'
            ) TO '{str(ppi_parquet).replace("'", "''")}' (FORMAT PARQUET)
            """
        )
        sealed_rows = con.execute(
            """
            SELECT doc_key, split, status, media_format, is_packet, primary_genre
            FROM read_parquet(?)
            WHERE split = 'sealed_temporal_2026'
            ORDER BY doc_key
            """,
            [str(ppi_parquet)],
        ).fetchall()
    finally:
        con.close()

    pred_rows = []
    for doc_key, split, status, media_format, is_packet, primary_genre in sealed_rows:
        row = _write_prediction_row(
            doc_key=doc_key,
            split=split,
            status=status,
            media_format=media_format,
            is_packet=is_packet,
            primary_genre="mismatched_genre" if doc_key == "p2" else primary_genre,
            valid_schema=(doc_key != "p2"),
        )
        pred_rows.append(row)
    preds_path = tmp_path / "sg_preds.jsonl"
    preds_path.write_text("\n".join(json.dumps(r) for r in pred_rows) + "\n", encoding="utf-8")

    anchor_file = tmp_path / "sg_anchor.jsonl"
    store = viewer.DocMetaCorpusStore(
        ppi_parquet,
        candidate_paths=candidates,
        release_dir=rel_dir,
        predictions_path=preds_path,
        anchor_split="sealed_temporal_2026",
        anchor_size=3,
        anchor_file=anchor_file,
    )
    server = viewer.ThreadingHTTPServer(("127.0.0.1", 0), viewer.make_handler(store, viewer.DEFAULT_HTML))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        html_body = urlopen(f"{base}/").read().decode("utf-8")
        assert "Safeguards &amp; Escalation" in html_body or "Safeguards & Escalation" in html_body
        assert "PPI++ Anchor" in html_body
        assert "Inline Raw File" in html_body

        sg = json.loads(urlopen(f"{base}/api/safeguards?target_rate=0.20&include_gold_consensus=0").read().decode("utf-8"))
        assert sg["gate"]["verdict"] == "BLOCK"
        assert sg["gate"]["matched_predictions"] == 5
        assert sg["routing"]["summary"]["escalated_count"] == 1
        assert sg["routing"]["escalated"][0]["doc_key"] == "p2"

        with urlopen(f"{base}/api/safeguards/escalation-queue?target_rate=0.20") as qresp:
            assert qresp.status == 200
            assert "escalation_queue_sealed_temporal_2026.jsonl" in qresp.headers["Content-Disposition"]
            lines = [json.loads(ln) for ln in qresp.read().decode("utf-8").splitlines() if ln.strip()]
        assert len(lines) == 1
        assert lines[0]["doc_key"] == "p2"

        # NaN target_rate falls back cleanly to 0.10 without HTTP 500, and include_gold_consensus=1 activates gold split signal.
        sg_nan = json.loads(
            urlopen(f"{base}/api/safeguards?target_rate=nan&include_gold_consensus=1").read().decode("utf-8")
        )
        assert sg_nan["routing"]["config"]["target_escalation_rate"] == 0.1
        assert sg_nan["routing"]["config"]["include_gold_consensus"] is True
        assert any("gold_non_unanimous_split" in (row.get("reasons") or []) for row in sg_nan["routing"]["escalated"])
        with urlopen(f"{base}/api/safeguards/escalation-queue?target_rate=NaN") as qnan:
            assert qnan.status == 200
    finally:
        server.shutdown()
        server.server_close()
        store.close()

    # Auto-derived default anchor_file is keyed by predictions content hash, and baseline/shadow wiring works.
    preds_alt = tmp_path / "sg_preds_alt.jsonl"
    alt_rows = [json.loads(json.dumps(r)) for r in pred_rows]
    alt_rows[0]["core"]["primary_genre"] = "committee_report"
    preds_alt.write_text("\n".join(json.dumps(r) for r in alt_rows) + "\n", encoding="utf-8")
    store_default_a = viewer.DocMetaCorpusStore(
        ppi_parquet,
        candidate_paths=candidates,
        release_dir=rel_dir,
        predictions_path=preds_path,
        baseline_predictions_path=preds_path,
        shadow_predictions_path=preds_alt,
        anchor_split="sealed_temporal_2026",
        anchor_size=3,
    )
    store_default_b = viewer.DocMetaCorpusStore(
        ppi_parquet,
        candidate_paths=candidates,
        release_dir=rel_dir,
        predictions_path=preds_alt,
        anchor_split="sealed_temporal_2026",
        anchor_size=3,
    )
    try:
        assert store_default_a.anchor_file != store_default_b.anchor_file
        sg_bs = store_default_a.get_safeguards(target_rate=0.20)
        assert sg_bs["gate"]["baseline_comparison"] is not None
        assert sg_bs["gate"]["shadow_comparison"] is not None
    finally:
        store_default_a.close()
        store_default_b.close()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "view_docmeta_v7_3.py",
            "--parquet",
            str(ppi_parquet),
            "--candidates",
            str(candidates[0]),
            "--release-dir",
            str(rel_dir),
            "--predictions",
            str(preds_path),
            "--anchor-split",
            "sealed_temporal_2026",
            "--anchor-size",
            "3",
            "--anchor-file",
            str(anchor_file),
            "--safeguards-report",
            "--fail-on-block",
            "--escalation-rate",
            "0.20",
        ],
    )
    rc_cli = viewer.main()
    assert rc_cli == 2
    out_cli = capsys.readouterr().out
    assert "Safeguards Report" in out_cli
    assert "verdict=BLOCK" in out_cli

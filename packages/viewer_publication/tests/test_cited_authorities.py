"""Check the pinned citation preparation path and exact coordinates."""

import json
from hashlib import sha256
import sqlite3

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import cited_authorities as citations
from viewer_publication import spicyengine_release as release


def test_opt_in_preparation_binds_filter_and_all_quotes_to_the_member(tmp_path, monkeypatch):
    def digest(text):
        return sha256(text.encode()).digest()

    source = tmp_path / "source"
    source.mkdir()
    pdf_sha, empty_sha, cut_sha = (key * 32 for key in (b"p", b"e", b"t"))
    details = dict(hidden=False, title="House record", filename="house.pdf", package_id="H-1",
                   format="pdf", saved_suffix=".pdf", document_date=None, document_date_status=None,
                   congress=119, chambers=["house"], committee_keys=["hsap00"], document_kind=["report"],
                   document_family=["report"], src_start=0, src_len=0)
    rows = [
        details | dict(link_key=key, saved_body=saved)
        for key, saved in [(b"primary!", pdf_sha), (b"emptydoc", empty_sha), (b"absent!!", None), (b"cut-doc!", cut_sha)]
    ]
    pq.write_table(pa.Table.from_pylist(rows), source / "detail.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(ordinal=0, url="https://example.gov/house.pdf", listed_on="https://example.gov/hearing",
             link_text="Report", member_path="house.pdf", is_saved=True)
    ]), source / "sources.parquet")
    page_one = "A" * 400_005 + " Executive Order 13747.\n"
    pdf = page_one + "café Executive\nOrder 13747."
    empty = "Order number 13747."
    cut = "Executive Order 13747"
    pq.write_table(pa.Table.from_pylist([
        dict(saved_body=pdf_sha, text=pdf, text_sha256=digest(pdf), page_offsets=[0, len(page_one.encode())]),
        dict(saved_body=empty_sha, text=empty, text_sha256=digest(empty), page_offsets=[0]),
        dict(saved_body=cut_sha, text=cut, text_sha256=digest(cut), page_offsets=[0]),
    ]), source / "body_text.parquet")
    pin = dict(release_id="a" * 64, text=dict(sha256="b" * 64, coverage={"truncated": 1},
                                            truncated_body_sha256=[cut_sha.hex()]))
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))
    root = tmp_path / "search"
    previous = release.update(root, include_hearing_editions=True) / "prepared"
    changed = previous / f"archive-{cut_sha[:1].hex()}.parquet"
    table = pq.read_table(changed)
    offset_field = table.schema.get_field_index("page_offsets")
    pq.write_table(table.set_column(offset_field, "page_offsets", pa.array([[0, 1]])), changed)
    cfg = "d" * 64
    previous_pin = tmp_path / "previous.json"
    previous_pin.write_text(json.dumps({
        "config_version": cfg,
        "release_id": pin["release_id"],
        "export_sha256": pin["text"]["sha256"],
        "serving": str(previous),
        "sha256": {file.name: sha256(file.read_bytes()).hexdigest() for file in previous.glob("*.parquet")},
    }))
    reader_version, read = citations.reader()

    def patched_read(text):
        if text == pdf:
            raise ValueError("reader refused this rendition")
        return read(text)

    with monkeypatch.context() as patch:
        patch.setattr(citations, "reader", lambda: (reader_version, patched_read))
        with pytest.raises(ValueError, match="1 citation reads failed"):
            release.update(root, include_cited_authorities=True, previous_citation_config=previous_pin)
    receipt, = root.rglob("citation-evidence.sqlite")
    with sqlite3.connect(receipt) as db:
        assert db.execute("SELECT status, error FROM members WHERE member_key=?", (b"primary!".hex(),)).fetchone() == (
            "failed", "ValueError: reader refused this rendition",
        )
    assert not list((root / release.CITED_AUTHORITIES_RECIPE).rglob("dataset.json"))
    work = release.update(root, include_cited_authorities=True, previous_citation_config=previous_pin)
    config = json.loads((work / "dataset.json").read_text())
    assert config["fields"]["citation_occurrences"] == "citation_occurrences"
    assert "cited_reference" not in config["fields"]
    assert config["cited_reference_coverage"] == ["executive_order:13747"]
    rows = {bytes.fromhex(r["member_key"]): r for r in pq.read_table(work / "prepared").to_pylist()}
    assert {key for key, r in rows.items() if r["cited_reference"]} == {b"primary!"}
    primary = rows[b"primary!"]
    assert primary["cited_reference"] == ["executive_order:13747"]
    assert primary["citation_versions"] == rows[b"emptydoc"]["citation_versions"] == [cfg]
    assert rows[b"absent!!"]["citation_versions"] is None and rows[b"cut-doc!"]["citation_versions"] is None
    occurrences = json.loads(primary["citation_occurrences"])
    assert [(r["page"], r["page_byte_start"]) for r in occurrences] == [(1, 400_006), (2, 6)]
    assert all(pdf[r["span_start"]:r["span_end"]] == r["matched_text"] for r in occurrences)
    ready = json.loads((work / "prepared.json").read_text())
    assert ready["citations"]["reads"] == {"completed": 2, "missing": 1, "partial": 1}
    assert ready["citations"]["completed_zero"] == 1
    assert ready["citations"]["compatible_config_members"] == 2
    with sqlite3.connect(work / "citation-evidence.sqlite") as db:
        assert db.execute("SELECT DISTINCT edition_id, package_id, offset_unit FROM occurrences").fetchall() == [
            (b"primary!".hex(), "H-1", "unicode_code_points")
        ]
    assert release.update(root, include_cited_authorities=True, previous_citation_config=previous_pin) == work


def test_reuse_follows_text_and_rule_and_keeps_failed_reads_retryable(tmp_path):
    calls = []
    text = "Executive Order 13747"
    digest = sha256(text.encode()).hexdigest()

    def counted(value):
        calls.append(value)
        if value == "bad read 13747":
            raise ValueError("injected failure")
        return citations.reader()[1](value)

    gens = []
    try:
        for release_name, version in [("one", "rule/1"), ("two", "rule/1"), ("three", "rule/2")]:
            work = tmp_path / release_name
            work.mkdir()
            generation = citations.CitationGeneration(
                work, tmp_path / "cache.sqlite", {"coverage": {"truncated": 0}}, {},
                read=counted, reader_version=version,
            )
            gens.append(generation)
            assert generation.find(text, "doc", digest, [0], pdf=False)[2][0]["page"] is None
            assert generation.find(text, "doc", digest, [0], pdf=True)[2][0]["page"] == 1
            generation.db.commit()
        assert calls == [text, text]
        generation = gens[-1]
        different = "13747 on its own"
        for _ in range(2):
            assert generation.find(different, "doc", sha256(different.encode()).hexdigest(), None, pdf=False) == (
                "completed", None, []
            )
        assert calls.count(different) == 1
        broken = "bad read 13747"
        for _ in range(2):
            assert generation.find(broken, "doc", sha256(broken.encode()).hexdigest(), None, pdf=False) == (
                "failed", "ValueError: injected failure", []
            )
        assert calls.count(broken) == 2
        assert generation.find(text, "doc", "0" * 64, None, pdf=False)[0] == "failed"
        assert generation.find(None, None, None, None, pdf=False)[0] == "missing"
    finally:
        for generation in gens:
            generation.close()


def test_old_pointer_cannot_silently_lose_truncated_body_evidence():
    with pytest.raises(ValueError, match="requires exact truncated-body evidence"):
        citations.truncated_bodies({"coverage": {"truncated": 1}})

"""Check the pinned citation preparation path, engine_evidence integration, rigor tiers, and exact coordinates."""

from hashlib import sha256
from pathlib import Path
import json
import sqlite3
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import cited_authorities as citations
from viewer_publication import spicyengine_release as release


@pytest.mark.parametrize("word_format", ["docx", "doc", "rtf"])
def test_opt_in_preparation_binds_filter_and_all_quotes_to_the_member(tmp_path, monkeypatch, word_format):
    from spicy_docs_citations.engine_evidence import extract_document_citation_evidence

    def digest(text):
        return sha256(text.encode()).digest()

    source = tmp_path / "source"
    source.mkdir()
    pdf_sha, empty_sha, cut_sha, word_sha, other_word_sha = (key * 32 for key in (b"p", b"e", b"t", b"w", b"x"))
    title_word_sha, title_pdf_sha, moved_sha = (key * 32 for key in (b"y", b"z", b"m"))
    details = dict(hidden=False, title="House record", filename="house.pdf", package_id="H-1",
                   format="pdf", saved_suffix=".pdf", document_date=None, document_date_status=None,
                   congress=119, chambers=["house"], committee_keys=["hsap00"], document_kind=["report"],
                   document_family=["report"], src_start=0, src_len=0)
    rows = [
        details | dict(link_key=key, saved_body=saved)
        for key, saved in [(b"primary!", pdf_sha), (b"emptydoc", empty_sha), (b"absent!!", None),
                           (b"cut-doc!", cut_sha), (b"titlepdf", title_pdf_sha), (b"noorig!!", None)]
    ]
    rows.extend(
        details | dict(link_key=key, saved_body=saved, format=word_format, filename=f"remarks.{word_format}", saved_suffix="")
        for key, saved in ((b"worddoc!", word_sha), (b"otherdoc", other_word_sha),
                           (b"titledoc", title_word_sha), (b"moveddoc", moved_sha))
    )
    pq.write_table(pa.Table.from_pylist(rows), source / "detail.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(ordinal=0, url="https://example.gov/house.pdf", listed_on="https://example.gov/hearing",
             link_text="Report", member_path="house.pdf", is_saved=True)
    ]), source / "sources.parquet")
    page_one = "A" * 400_005 + " Executive Order 13747.\n"
    pdf = page_one + "café Executive\nOrder 13747."
    empty = "Order number 13747."
    cut = "Executive Order 13747"
    word = "Opening remarks with unpaginated body text."
    previous_rows = [
        dict(saved_body=pdf_sha, text=pdf, text_sha256=digest(pdf), page_offsets=[0, len(page_one.encode())]),
        dict(saved_body=empty_sha, text=empty, text_sha256=digest(empty), page_offsets=[0]),
        dict(saved_body=cut_sha, text=cut, text_sha256=digest(cut), page_offsets=[0]),
    ]
    pq.write_table(pa.Table.from_pylist(previous_rows), source / "body_text.parquet")
    pin = dict(release_id="a" * 64, text=dict(sha256="b" * 64, coverage={"truncated": 1},
                                            truncated_body_sha256=[cut_sha.hex()]))
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))
    root = tmp_path / "search"
    previous = release.update(root, include_hearing_editions=True) / "prepared"
    previous_export = pin["text"]["sha256"]
    pin = dict(pin, text=dict(pin["text"], sha256="c" * 64))
    pq.write_table(pa.Table.from_pylist([*previous_rows, *(
        dict(saved_body=saved, text=word, text_sha256=digest(word), page_offsets=[])
        for saved in (word_sha, other_word_sha)
    )]), source / "body_text.parquet")
    earlier = "f" * 64
    for prior_sha in (pdf_sha, cut_sha):
        prior = previous / f"archive-{prior_sha[:1].hex()}.parquet"
        prior_rows = pq.read_table(prior)
        versions = prior_rows.schema.get_field_index("citation_versions")
        pq.write_table(prior_rows.set_column(versions, "citation_versions",
                                             pa.array([[earlier]], type=pa.list_(pa.string()))), prior)
    empty_prior = previous / f"archive-{empty_sha[:1].hex()}.parquet"
    pq.write_table(pq.read_table(empty_prior).drop(["citation_versions", "title"]), empty_prior)
    changed = previous / f"archive-{cut_sha[:1].hex()}.parquet"
    table = pq.read_table(changed)
    offset_field = table.schema.get_field_index("page_offsets")
    pq.write_table(table.set_column(offset_field, "page_offsets", pa.array([[0, 1]])), changed)
    replaced = previous / f"archive-{other_word_sha[:1].hex()}.parquet"
    table = pq.read_table(replaced)
    saved_field = table.schema.get_field_index("saved_body_sha256")
    pq.write_table(table.set_column(saved_field, "saved_body_sha256", pa.array(["1" * 64])), replaced)
    moved = previous / f"archive-{moved_sha[:1].hex()}.parquet"
    table = pq.read_table(moved)
    url_field = table.schema.get_field_index("source_url")
    pq.write_table(table.set_column(url_field, "source_url", pa.array(["https://example.gov/other.docx"])), moved)
    renamed = previous / f"archive-{b'absent!!'[:1].hex()}.parquet"
    table = pq.read_table(renamed)
    title_field = table.schema.get_field_index("title")
    pq.write_table(table.set_column(title_field, "title", pa.array(["Earlier record title"])), renamed)
    cfg = "d" * 64
    previous_pin = tmp_path / "previous.json"
    previous_config = {
        "config_version": cfg,
        "release_id": pin["release_id"],
        "export_sha256": previous_export,
        "serving": str(previous),
        "sha256": {file.name: sha256(file.read_bytes()).hexdigest() for file in previous.glob("*.parquet")},
    }
    previous_pin.write_text(json.dumps(dict(previous_config, release_id="0" * 64)))
    with pytest.raises(ValueError, match="must pin this archive"):
        citations.previous_config(previous_pin, pin)
    previous_pin.write_text(json.dumps(previous_config))

    def failing_extract(fields, **kwargs):
        if fields.get("body") == pdf:
            raise ValueError("reader refused this rendition")
        return extract_document_citation_evidence(fields, **kwargs)

    import spicy_docs_citations.engine_evidence as ee

    with monkeypatch.context() as patch:
        patch.setattr(ee, "extract_document_citation_evidence", failing_extract)
        with pytest.raises(ValueError, match="1 citation reads failed"):
            release.update(
                root, include_cited_authorities=True, citation_pilot=True, previous_citation_config=previous_pin,
            )
    receipt, = root.rglob("citation-evidence.sqlite")
    with sqlite3.connect(receipt) as db:
        assert db.execute("SELECT status, error FROM members WHERE member_key=?", (b"primary!".hex(),)).fetchone() == (
            "failed", "ValueError: reader refused this rendition",
        )
    assert not list((root / release.CITED_AUTHORITIES_RECIPE).rglob("dataset.json"))
    work = release.update(
        root, include_cited_authorities=True, citation_pilot=True, previous_citation_config=previous_pin,
    )
    config = json.loads((work / "dataset.json").read_text())
    assert config["fields"]["citation_occurrences"] == "citation_occurrences"
    assert "cited_reference" not in config["fields"]
    assert config["cited_reference_coverage"] == ["executive_order:13747"]
    rows = {bytes.fromhex(r["member_key"]): r for r in pq.read_table(work / "prepared").to_pylist()}
    assert {key for key, r in rows.items() if r["cited_reference"]} == {b"primary!"}
    primary = rows[b"primary!"]
    assert primary["cited_reference"] == ["executive_order:13747"]
    assert primary["citation_versions"] == [earlier, cfg]
    assert rows[b"emptydoc"]["citation_versions"] == [cfg]
    assert rows[b"absent!!"]["citation_versions"] is None and rows[b"cut-doc!"]["citation_versions"] is None
    assert rows[b"worddoc!"]["citation_versions"] == [cfg]
    assert rows[b"worddoc!"]["body"] == word and rows[b"worddoc!"]["page_offsets"] == []
    assert rows[b"otherdoc"]["citation_versions"] is None
    for key in (b"titledoc", b"titlepdf", b"noorig!!"):
        assert rows[key]["citation_versions"] == [cfg]
        assert rows[key]["body"] is rows[key]["page_offsets"] is None
    assert rows[b"moveddoc"]["citation_versions"] is None
    occurrences = json.loads(primary["citation_occurrences"])
    assert [(r["page"], r["page_byte_start"]) for r in occurrences] == [(1, 400_006), (2, 6)]
    assert all(pdf[r["span_start"]:r["span_end"]] == r["matched_text"] for r in occurrences)
    ready = json.loads((work / "prepared.json").read_text())
    assert ready["citations"]["reads"] == {"completed": 4, "missing": 5, "partial": 1}
    assert ready["citations"]["completed_zero"] == 3
    assert ready["citations"]["compatible_config_members"] == 6
    with sqlite3.connect(work / "citation-evidence.sqlite") as db:
        assert db.execute("SELECT DISTINCT edition_id, package_id, offset_unit FROM occurrences").fetchall() == [
            (b"primary!".hex(), "H-1", "unicode_code_points")
        ]
    assert release.update(
        root, include_cited_authorities=True, citation_pilot=True, previous_citation_config=previous_pin,
    ) == work


def test_reuse_follows_text_and_rule_and_keeps_failed_reads_retryable(tmp_path):
    from spicy_docs_citations.engine_evidence import extract_document_citation_evidence

    prose_calls = []
    text = "Executive Order 13747"
    digest = sha256(text.encode()).hexdigest()

    def counted(fields, **kwargs):
        if kwargs.get("kinds"):
            prose_calls.append(fields["body"])
        if fields["body"] == "bad read 13747":
            raise ValueError("injected failure")
        return extract_document_citation_evidence(fields, **kwargs)

    gens = []
    try:
        for release_name, version in [("one", "rule/1"), ("two", "rule/1"), ("three", "rule/2")]:
            work = tmp_path / release_name
            work.mkdir()
            generation = citations.CitationGeneration(
                work, tmp_path / "cache.sqlite", {"coverage": {"truncated": 0}}, {},
                selectors=citations.PILOT_COVERAGE, extractor=counted, reader_version=version,
            )
            gens.append(generation)
            assert generation.find(text, "doc", digest, [0], pdf=False)[2][0]["page"] is None
            assert generation.find(text, "doc", digest, [0], pdf=True)[2][0]["page"] == 1
            generation.db.commit()
        assert prose_calls == [text, text]
        generation = gens[-1]
        different = "13747 on its own"
        for _ in range(2):
            assert generation.find(different, "doc", sha256(different.encode()).hexdigest(), None, pdf=False) == (
                "completed", None, []
            )
        assert prose_calls.count(different) == 1
        broken = "bad read 13747"
        for _ in range(2):
            assert generation.find(broken, "doc", sha256(broken.encode()).hexdigest(), None, pdf=False) == (
                "failed", "ValueError: injected failure", []
            )
        assert prose_calls.count(broken) == 2
        assert generation.find(text, "doc", "0" * 64, None, pdf=False)[0] == "failed"
        assert generation.find(None, None, None, None, pdf=False)[0] == "missing"
    finally:
        for generation in gens:
            generation.close()


def test_old_pointer_cannot_silently_lose_truncated_body_evidence():
    with pytest.raises(ValueError, match="requires exact truncated-body evidence"):
        citations.truncated_bodies({"coverage": {"truncated": 1}})


@pytest.mark.parametrize(("selector", "error"), [
    ("bill_number:hr-849", "Unsupported cited reference"),
    ("bill_number:115-hr-00849", "Unsupported cited reference"),
    ("usc_section:12-5511(", "Unsupported cited reference"),
    ("usc_section:12-5511(c)(3)", "Include the base citation 'usc_section:12-5511'"),
    ("usc_section:12-5511(c)(999)", "Include the base citation 'usc_section:12-5511'"),
    ("public_law:111-148", "Unsupported cited reference"),
    ("public_law:111-private-148", "Unsupported cited reference"),
    ("public_law:111-public-148tail", "Unsupported cited reference"),
    ("cfr_section:12-1070.41(", "Unsupported cited reference"),
    ("cfr_section:12-1070", "Unsupported cited reference"),
    ("cfr_section:12-5511(c)(3)", "Unsupported cited reference"),
    ("usc_section:12-1070.41(b)", "Unsupported cited reference"),
    ("cfr_section:12-1070.41(d)", "Include the base citation 'cfr_section:12-1070.41'"),
    ("statutes_at_large:37-736,737", "Unsupported cited reference"),
    ("federal_register_cite:81-78701-78703", "Unsupported cited reference"),
    ("federal_register_cite:2016-27171", "Unsupported cited reference"),
    ("statutes_at_large:37-736/chapter141", "Unsupported cited reference"),
    ("gao_product_id:gao-15-527", "Unsupported cited reference"),
    ("gao_product_id:GAO-15-527.1", "Unsupported cited reference"),
    ("crs_report_id:R43895x", "Unsupported cited reference"),
    ("crs_report_id:RAMSEYER-R43895.xml", "Unsupported cited reference"),
    ("rin:2060-AB", "Unsupported cited reference"),
    ("rin:0945–AA10", "Unsupported cited reference"),
    ("committee_report:117-erpt-152", "Unsupported cited reference"),
    ("committee_report:117-hrpt-0152", "Unsupported cited reference"),
    ("committee_report:119-hrpt-455-pt2", "Include the base citation 'committee_report:119-hrpt-455'"),
])
def test_invalid_coverage_fails_before_the_archive_is_opened(tmp_path, monkeypatch, selector, error):
    def unexpected_resolve(*args, **kwargs):
        pytest.fail("Invalid coverage reached archive resolution")

    monkeypatch.setattr(release, "resolve", unexpected_resolve)
    root = tmp_path / "search"
    with pytest.raises(ValueError, match=error):
        release.update(root, include_cited_authorities=True, citation_references=[selector])
    assert not root.exists()


def test_coverage_admits_canonical_bill_and_appendix_keys_without_body_reads():
    assert citations.coverage(["usc_section:5A-101(a)", "bill_number:115-hr-849", "usc_section:5A-101"]) == (
        "executive_order:13747", "bill_number:115-hr-849", "usc_section:5A-101", "usc_section:5A-101(a)",
    )


def test_coverage_checks_standalone_catalog_keys_before_reading():
    selectors = ("crs_report_id:R175665", "crs_report_id:R43895", "gao_product_id:GAO-15-527",
                 "rin:0945-AA10", "rin:2070-AK30")
    assert citations.coverage(reversed(selectors)) == (citations.REFERENCE, *selectors)


def test_committee_report_keeps_a_printed_title_and_exact_part_separate(tmp_path):
    target, own = "committee_report:117-hrpt-152", "committee_report:117-hrpt-153"
    base, part = "committee_report:119-hrpt-455", "committee_report:119-hrpt-455-pt2"
    selectors = citations.coverage([target, own, base, part])
    text = (
        "HOUSE REPORT\n117–152\n\nH. Rept. 117–153. Vote 9 to 4.\n\n"
        "H. Rept. 119–455, Part 2.\n\nH. Rept. 119–455, Parts 2 and 3."
    )
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        selectors=selectors, record_misses=True,
    )
    try:
        digest = sha256(text.encode()).hexdigest()
        _, _, entries, misses, *_ = generation._find_with_triage(text, digest, digest, [0], pdf=True)
        citations.bind_committee_report_role("CRPT-117hrpt153", entries)
        title, heading, part_quote = entries
        assert (title["cited_reference"], title["matched_text"]) == (target, "HOUSE REPORT\n117–152")
        assert heading["cited_reference"] is None and heading["observed_reference"] == own
        assert heading["citation_role"] == "own_document"
        assert part_quote["cited_reference"] == base and part_quote["cited_reference_aliases"] == [part]
        assert all(text[item["span_start"]:item["span_end"]] == item["matched_text"] for item in entries)
        assert any(
            m.kind == "committee_report" and m.matched_text == "H. Rept. 119–455, Parts 2 and 3"
            and m.reason == "context_refused"
            for m in misses
        )
    finally:
        generation.close()


def test_legislative_batch_preserves_exact_pinpoints_and_bare_bill_evidence(tmp_path):
    selectors = citations.coverage([
        "bill_number:115-hr-849", "bill_number:116-hr-849",
        "usc_section:12-5511", "usc_section:12-5511(c)(3)",
    ])
    text = (
        "Café. See 12 U.S.C. 5511(c)(3). See 12 U.S.C. 5511(c)(4). "
        "Contrast 12 CFR 5511(c)(3).\n"
        "See H.R. 849 (115th Congress).\n"
        "See H.R. 849 (116th Congress).\n"
        "The argument discussed H.R. 849.\n"
        "See H.R. 849 (115th or 116th Congress).\n"
        "Executive Order 13747."
    )
    pin = {"coverage": {"truncated": 0}}
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", pin, {}, selectors=selectors, record_misses=True,
    )
    try:
        status, error, entries, misses, *_ = generation._find_with_triage(
            text, "saved", sha256(text.encode()).hexdigest(), [0], pdf=True,
        )
        assert (status, error) == ("completed", None)
        assert [entry["cited_reference"] for entry in entries] == [
            "usc_section:12-5511", "usc_section:12-5511", "bill_number:115-hr-849",
            "bill_number:116-hr-849", "executive_order:13747",
        ]
        assert entries[0]["cited_reference_aliases"] == ["usc_section:12-5511(c)(3)"]
        assert "cited_reference_aliases" not in entries[1]
        assert all(text[row["span_start"]:row["span_end"]] == row["matched_text"] for row in entries)
        assert all(text.encode()[row["page_byte_start"]:row["page_byte_end"]].decode() == row["matched_text"]
                   for row in entries)
        bill_misses = [m for m in misses if m.kind == "bill_number" and m.reason == "ambiguous_coordinates"]
        assert len(bill_misses) == 2

        changed = "Éditions. " + text
        _, _, readback = generation.find(changed, "saved", sha256(changed.encode()).hexdigest(), [0], pdf=True)
        assert readback[0]["span_start"] - entries[0]["span_start"] == len("Éditions. ")
        assert readback[0]["page_byte_start"] - entries[0]["page_byte_start"] == len("Éditions. ".encode())
        assert readback[0]["cited_reference_aliases"] == entries[0]["cited_reference_aliases"]

        without_pinpoint = citations.coverage([selector for selector in selectors if "(" not in selector])
        assert without_pinpoint != selectors
        assert citations.coverage(reversed(selectors)) == selectors
    finally:
        generation.close()


def test_register_receipt_requires_matching_retained_publisher_record(tmp_path):
    ref = "federal_register_document:2023-24283"
    selectors = citations.coverage([ref])
    record = tmp_path / "record.json"
    record.write_text(json.dumps({
        "document_number": "2023-24283", "publication_date": "2023-11-01",
        "pdf_url": "https://www.govinfo.gov/content/pkg/FR-2023-11-02/pdf/2023-24283.pdf",
    }))
    root = tmp_path / "not-prepared"
    for originals, error in (([], "Provide one retained Federal Register publisher record"),
                             ([record], "contradicts its dated PDF locator")):
        with pytest.raises(ValueError, match=error):
            release.update(root, include_cited_authorities=True, citation_references=selectors,
                           citation_register_originals=originals)
        assert not root.exists()


def test_register_roles_and_date_conflicts_are_bound_after_the_shared_read(tmp_path):
    modern, legacy = "federal_register_document:2023-24283", "federal_register_document:2010-8118"
    publishers = {}
    for selector, date in ((modern, "2023-11-01"), (legacy, "2010-04-13")):
        key = selector.partition(":")[2]
        pdf = f"https://www.govinfo.gov/content/pkg/FR-{date}/pdf/{key}.pdf"
        record = tmp_path / f"{key}.json"
        record.write_text(json.dumps({"document_number": key, "publication_date": date, "pdf_url": pdf}))
        publishers[selector] = record
    selectors = citations.coverage(publishers)
    pinned = citations.pinned_register(publishers.values(), selectors)
    first_url = pinned[modern]["pdf"]
    outside_url = "https://www.govinfo.gov/content/pkg/FR-2026-02-19/pdf/2026-03227.pdf"
    words = "\n".join([
        first_url, first_url.replace("11-01", "11-02"), "http://edocket.access.gpo.gov/2010/pdf/2010-8118.pdf",
        "http://edocket.access.gpo.gov/2011/pdf/2010-8118.pdf", outside_url, "FAR Case 2009-005",
    ])

    def member(key, body, pdf_url, discovery):
        digest = sha256(body.encode()).hexdigest()
        return dict(source_id="archive-documents", member_key=key, body=body, format="pdf",
                    source_url=discovery, pdf_url=pdf_url, member_path=None, saved_body_sha256=digest,
                    text_sha256=digest, page_offsets=[0], record_aliases=None,
                    identifiers=[], edition_id=key, citation_versions=None)

    alternate = "https://example.gov/independent.pdf"
    batch = pa.RecordBatch.from_pylist([
        member("discovered", words, alternate, first_url),
        member("issuer", words, first_url, alternate),
        member("outside-only", outside_url, alternate, alternate),
    ])
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        selectors=selectors, register_originals=pinned,
    )
    try:
        found, issuer, outside = generation.add_batch(batch, "00", generation.schema(batch.schema)).to_pylist()
        assert found["cited_reference"] == [legacy, modern]
        assert issuer["cited_reference"] == [legacy]
        assert outside["cited_reference"] == [] and outside["citation_occurrences"] == "[]"
        assert generation.db.execute(
            "SELECT member_key,cited_reference,publication_date,pdf_url FROM register_issuer_members"
        ).fetchall() == [("issuer", modern, "2023-11-01", first_url)]
        assert generation.db.execute(
            "SELECT publication_date,publisher_locator_year,target_publication_date,publisher_url_text "
            "FROM occurrences WHERE member_key='discovered' AND cited_reference=?", (legacy,)
        ).fetchall() == [(None, "2010", "2010-04-13", "http://edocket.access.gpo.gov/2010/pdf/2010-8118.pdf")]
        assert generation.db.execute(
            "SELECT refusal,observed_reference FROM occurrences WHERE member_key='discovered' AND refusal IS NOT NULL"
            " ORDER BY span_start"
        ).fetchall() == [("publisher_date_conflict", modern), ("publisher_year_conflict", legacy)]
        assert generation.db.execute("SELECT count(*) FROM cache.reads").fetchone() == (2,)
        summary = generation.summary(3)
        assert summary["occurrences"] == 3 and summary["unresolved_occurrences"] == 4
        assert summary["completed_zero"] == 1 and summary["register_outside_coverage_occurrences"] == 3
        assert summary["own_document_occurrences"] == 1
    finally:
        generation.close()


def test_public_law_role_binds_after_the_shared_text_read(tmp_path):
    current = "public_law:111-public-148"
    other = "public_law:111-public-8"
    selectors = citations.coverage([current, other, "bill_number:115-hr-849"])
    text = (
        "Public Law 111–148. See Public Law 111–8. "
        "Unqualified forms are pl/111/148, PLAW-111publ148, and 111-148. "
        "See H. Rep. No. 111–148. See H.R. 00849 (115th Congress)."
    )
    digest = sha256(text.encode()).hexdigest()
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {}, selectors=selectors,
    )
    try:
        status, error, entries = generation.find(text, "saved", digest, [0], pdf=True)
        assert (status, error) == ("completed", None)
        assert [entry["cited_reference"] for entry in entries] == [current, other, "bill_number:115-hr-849"]
        assert entries[-1]["matched_text"] == "H.R. 00849 (115th Congress)"
        citations.bind_public_law_role("PLAW-111publ148", entries)
        assert [(entry["cited_reference"], entry.get("citation_role")) for entry in entries] == [
            (None, "own_document"), (other, None), ("bill_number:115-hr-849", None),
        ]
        assert entries[0]["observed_reference"] == current
        assert text[entries[0]["span_start"]:entries[0]["span_end"]] == "Public Law 111–148"
        _, _, another_edition = generation.find(text, "saved", digest, None, pdf=False)
        citations.bind_public_law_role("BILLS-115hr849rh", another_edition)
        assert another_edition[0]["cited_reference"] == current and another_edition[0]["page"] is None
        citations.bind_public_law_role("PLAW-111pvtl148", another_edition)
        assert [entry["cited_reference"] for entry in another_edition] == [current, other, "bill_number:115-hr-849"]
    finally:
        generation.close()


def test_cfr_coverage_keeps_paragraphs_and_part_only_readings_distinct(tmp_path):
    section = "cfr_section:12-1070.41"
    paragraphs = tuple(f"{section}({letter})" for letter in "abc")
    selectors = citations.coverage([section, *paragraphs, "usc_section:12-5511", "usc_section:12-5511(c)(3)"])
    assert f"{section}(d)" not in selectors
    text = (
        "See 12 U.S.C. 5511(c)(3) and 12 C.F.R. part 1070. "
        "See 12 CFR 1070.41(a); 12 CFR 1070.41(b); 12 CFR 1070.41(c)."
    )
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        selectors=selectors, record_misses=True,
    )
    try:
        status, error, entries, misses, *_ = generation._find_with_triage(
            text, "saved", sha256(text.encode()).hexdigest(), [0], pdf=True,
        )
        assert (status, error) == ("completed", None)
        assert entries[0]["cited_reference_aliases"] == ["usc_section:12-5511(c)(3)"]
        assert any(
            m.kind == "cfr_section" and m.matched_text == "12 C.F.R. part 1070" and m.reason == "ambiguous_coordinates"
            for m in misses
        )
        section_entries = [entry for entry in entries if entry["cited_reference"] == section]
        assert [entry["cited_reference_aliases"] for entry in section_entries] == [[key] for key in paragraphs]
        assert all(text[entry["span_start"]:entry["span_end"]] == entry["matched_text"]
                   and entry["matched_text"].endswith(key[-3:])
                   for entry, key in zip(section_entries, paragraphs, strict=True))
    finally:
        generation.close()


def test_order_and_register_spans_exclude_years_case_numbers_and_zero_serials(tmp_path):
    text = (
        "Executive Order 14028, 2021, 86 FR 26633. Smith v. Doe, No. 2020-0761 (Del. Chancery Ct.). "
        "FR Doc. 2023-24283 and FR Doc. 2023-00000."
    )
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        kinds=("executive_order", "federal_register_cite", "federal_register_document"), record_misses=True,
    )
    try:
        status, error, entries, misses, *_ = generation._find_with_triage(
            text, "saved", sha256(text.encode()).hexdigest(), None, pdf=False,
        )
        assert (status, error) == ("completed", None)
        assert [(e["cited_reference"], text[e["span_start"]:e["span_end"]]) for e in entries] == [
            ("executive_order:14028", "Executive Order 14028"),
            ("federal_register_cite:86-26633", "86 FR 26633"),
            ("federal_register_document:2023-24283", "2023-24283"),
        ]
        assert [(m.matched_text, m.reason) for m in misses] == [
            ("2020-0761", "context_refused"), ("2023-00000", "context_refused"),
        ]
    finally:
        generation.close()


def test_printed_page_coverage_keeps_compound_and_lookalike_words_separate(tmp_path):
    statute = "statutes_at_large:37-736"
    register = "federal_register_cite:81-78701"
    selectors = citations.coverage([statute, register])
    text = (
        "See 37 Stat. 736, chapter 141 and 81 Fed. Reg. 78701. "
        "Contrast 37 Stat. 736, 737 and 81 FR 78701–78703. "
        "See 37 CFR 736, 81 CFR 78701, or FR Doc. 2016-27171."
    )
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        selectors=selectors, record_misses=True,
    )
    try:
        status, error, entries, misses, *_ = generation._find_with_triage(
            text, "saved", sha256(text.encode()).hexdigest(), None, pdf=False,
        )
        assert (status, error) == ("completed", None)
        assert [(e["cited_reference"], e["matched_text"]) for e in entries] == [
            (statute, "37 Stat. 736"),
            (register, "81 Fed. Reg. 78701"),
            (statute, "37 Stat. 736, 737"),
            (register, "81 FR 78701–78703"),
        ]
        assert all(text[e["span_start"]:e["span_end"]] == e["matched_text"] and e["page"] is None for e in entries)
        assert not any(m.kind in {"statutes_at_large", "federal_register_cite"} for m in misses)
    finally:
        generation.close()


@pytest.mark.parametrize(("url", "expected"), [
    ("https://www.govinfo.gov/metadata/granule/FR-2016-11-09/2016-27171/mods.xml", True),
    ("https://www.govinfo.gov/metadata/pkg/CHRG-118shrg58370/mods.xml", True),
    ("https://api.govinfo.gov/packages/CHRG-118shrg58370/mods", True),
    ("https://www.govinfo.gov/content/pkg/BILLS-115hr849rh/xml/BILLS-115hr849rh.xml", False),
    ("https://govinfo.gov.example/metadata/pkg/CHRG-118shrg58370/mods.xml", False),
])
def test_only_known_publisher_mods_locators_scope_metadata(url, expected):
    assert citations.is_govinfo_mods("xml", url) is expected
    assert not citations.is_govinfo_mods("pdf", url)


@pytest.mark.parametrize("additional", [[], ["federal_register_cite:81-78701"]])
def test_publisher_metadata_role_binds_each_member_after_text_cache(tmp_path, additional):
    selectors = citations.coverage(additional)
    text = "Executive Order 13747 and 81 Fed. Reg. 78701."
    digest = sha256(text.encode()).hexdigest()
    common = {"source_id": "archive-documents", "body": text, "format": "xml", "member_path": None,
              "saved_body_sha256": digest, "text_sha256": digest, "page_offsets": None,
              "record_aliases": None, "citation_versions": None, "pdf_url": None}
    batch = pa.RecordBatch.from_pylist([
        common | {"member_key": "metadata", "edition_id": "metadata", "identifiers": ["2016-27171"],
                  "source_url": "https://www.govinfo.gov/metadata/granule/FR-2016-11-09/2016-27171/mods.xml"},
        common | {"member_key": "document", "edition_id": "document", "identifiers": ["BILLS-115hr849rh"],
                  "source_url": "https://www.govinfo.gov/content/pkg/BILLS-115hr849rh/xml/BILLS-115hr849rh.xml"},
    ])
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {}, selectors=selectors,
    )
    try:
        metadata, document = generation.add_batch(batch, "00", generation.schema(batch.schema)).to_pylist()
        assert metadata["cited_reference"] == [] and metadata["citation_occurrences"] == "[]"
        assert metadata["identifiers"] == ["2016-27171"] and metadata["body"] == text
        assert document["cited_reference"] == list(selectors)
        raw = generation.db.execute(
            "SELECT observed_reference, citation_role, matched_text FROM occurrences "
            "WHERE member_key='metadata' ORDER BY span_start"
        ).fetchall()
        assert raw == [
            (selector, "publisher_metadata", quote)
            for selector, quote in zip(selectors, ["Executive Order 13747", "81 Fed. Reg. 78701"])
        ]
        assert generation.summary(2)["publisher_metadata_occurrences"] == len(selectors)
        assert generation.db.execute("SELECT count(*) FROM cache.reads").fetchone() == (1,)
    finally:
        generation.close()


@pytest.mark.parametrize(("own", "other", "issuer"), [
    ("gao_product_id:GAO-15-527", "gao_product_id:GAO-04-394G", "https://files.gao.gov/assets/gao-15-527.pdf"),
    ("crs_report_id:R43895", "crs_report_id:R40977",
     "https://www.congress.gov/crs_external_products/R/PDF/R43895/R43895.6.pdf"),
])
@pytest.mark.parametrize("read_workers", [1, 2])
def test_report_issuer_role_uses_the_selected_pdf_after_text_cache(tmp_path, own, other, issuer, read_workers):
    own_number, other_number = own.partition(":")[2], other.partition(":")[2]
    other_citation = f"See {other_number}" if own.startswith("crs_report_id:") else f"\n13{other_number}"
    text = f"{own_number}. {other_citation} and RIN 0945–AA10. RAMSEYER-R43895.xml; C:R43895.xml"
    digest = sha256(text.encode()).hexdigest()
    rin = "rin:0945-AA10"
    selectors = citations.coverage([own, other, rin])
    common = {"source_id": "archive-documents", "body": text, "format": "pdf", "member_path": None,
              "saved_body_sha256": digest, "text_sha256": digest, "page_offsets": [0],
              "record_aliases": None, "citation_versions": None}
    unbound = "https://publisher.example/matching-body.pdf"
    batch = pa.RecordBatch.from_pylist([
        common | {"member_key": "citing-copy", "edition_id": "citing-copy", "identifiers": ["BILLS-116hr2740rh"],
                  "source_url": issuer, "pdf_url": unbound},
        common | {"member_key": "issuer", "edition_id": "publisher-rendition", "identifiers": [own_number],
                  "source_url": unbound, "pdf_url": issuer},
        common | {"member_key": "other-copy", "edition_id": "other-copy", "identifiers": [own_number],
                  "source_url": issuer, "pdf_url": issuer.replace("https://", "https://fake.")},
    ])
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        selectors=selectors, read_workers=read_workers, record_misses=True,
    )
    try:
        citing_copy, publisher, other_copy = generation.add_batch(batch, "00", generation.schema(batch.schema)).to_pylist()
        assert citing_copy["cited_reference"] == other_copy["cited_reference"] == sorted((own, other, rin))
        assert publisher["identifiers"] == [own_number]
        assert publisher["edition_id"] == "publisher-rendition"
        assert publisher["cited_reference"] == sorted((other, rin))
        published = json.loads(publisher["citation_occurrences"])
        assert published == [
            evidence for evidence in json.loads(citing_copy["citation_occurrences"])
            if evidence["cited_reference"] != own
        ]
        assert [entry["matched_text"] for entry in published] == [other_number, "0945–AA10"]
        assert generation.db.execute(
            "SELECT matched_text, cited_reference, observed_reference, span_start, page, page_byte_start "
            "FROM occurrences WHERE citation_role='own_document'"
        ).fetchall() == [(own_number, None, own, 0, 1, 0)]
        if own.startswith("crs_report_id:"):
            report = generation.triage_report()
            crs_refusals = [
                g for g in report["groups"]
                if g["kind"] == "crs_report_id" and g["reason"] == "context_refused"
            ]
            assert crs_refusals and crs_refusals[0]["count"] == 6
        assert generation.summary(3)["own_document_occurrences"] == 1
        assert generation.db.execute("SELECT count(*) FROM cache.reads").fetchone() == (1,)
    finally:
        generation.close()


def test_mirrored_gao_cover_binds_its_own_report_but_keeps_cited_reports(tmp_path):
    own = "gao_product_id:GAO-13-796T"
    other = "gao_product_id:GAO-06-623"
    imprint = "United States Government Accountability Office"
    text = (
        "INFORMATION TECHNOLOGY\nGAO-13-796T\n\n"
        f"{imprint}\n\nHighlights of GAO-13-796T, a testimony\n"
        "Page 1\nGAO-13-796T\nFor related work, see GAO-06-623."
    )
    control = text.replace(imprint, "Committee materials")
    url = "https://oversight.house.gov/wp-content/uploads/2013/07/Powner-Final.pdf"
    rows = []
    for key, body in (("report", text), ("control", control)):
        digest = sha256(body.encode()).hexdigest()
        rows.append(
            {"member_key": key, "source_id": "archive-documents", "edition_id": key, "body": body, "format": "pdf",
             "source_url": url, "pdf_url": url, "saved_body_sha256": digest, "text_sha256": digest,
             "identifiers": [key], "member_path": None, "page_offsets": [0], "record_aliases": None,
             "citation_versions": None}
        )
    batch = pa.RecordBatch.from_pylist(rows)
    generation = citations.CitationGeneration(
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
        selectors=citations.coverage([own, other]),
    )
    try:
        report, quoting_document = generation.add_batch(batch, "00", generation.schema(batch.schema)).to_pylist()
        assert report["cited_reference"] == [other]
        assert quoting_document["cited_reference"] == sorted((own, other))
        assert generation.db.execute(
            "SELECT count(*) FROM occurrences WHERE citation_role='own_document' AND observed_reference=?", (own,)
        ).fetchone() == (3,)
    finally:
        generation.close()


def _make_citation_source(tmp_path, docs_spec):
    source = tmp_path / "source"
    source.mkdir()
    detail_rows = []
    source_rows = []
    body_rows = []
    for idx, spec in enumerate(docs_spec):
        saved = spec["saved_body"]
        text = spec["text"]
        detail_rows.append(dict(
            link_key=spec["link_key"],
            saved_body=saved,
            hidden=False,
            title=spec.get("title", f"Record {idx}"),
            filename=spec.get("filename", f"doc-{idx}.pdf"),
            package_id=spec.get("package_id", f"PKG-{idx}"),
            format=spec.get("format", "pdf"),
            saved_suffix=spec.get("saved_suffix", ".pdf"),
            document_date=None,
            document_date_status=None,
            congress=119,
            chambers=["house"],
            committee_keys=["hsap00"],
            document_kind=["report"],
            document_family=["report"],
            src_start=idx,
            src_len=1,
        ))
        source_rows.append(dict(
            ordinal=0,
            url=spec.get("url", f"https://example.gov/doc-{idx}.pdf"),
            listed_on="https://example.gov/hearing",
            link_text=f"Doc {idx}",
            member_path=None,
            is_saved=True,
        ))
        if text is not None:
            body_rows.append(dict(
                saved_body=saved,
                text=text,
                text_sha256=sha256(text.encode()).digest(),
                page_offsets=spec.get("page_offsets", [0]),
            ))
    pq.write_table(pa.Table.from_pylist(detail_rows), source / "detail.parquet")
    pq.write_table(pa.Table.from_pylist(source_rows), source / "sources.parquet")
    pq.write_table(pa.Table.from_pylist(body_rows), source / "body_text.parquet")
    pin = dict(release_id="a" * 64, text=dict(sha256="b" * 64, coverage={"truncated": 0}, truncated_body_sha256=[]))
    return source, pin


def test_hearing_title_keeps_bill_reference_out_of_missing_body_evidence(tmp_path, monkeypatch):
    # Retained 2026-11-30 archive, CHRG-117shrg44775, PDF member f5f19cda2ecb4c1d.
    title = "LEGISLATIVE HEARING ON S. 283, NATIONAL CLIMATE BANK ACT"
    source, pin = _make_citation_source(tmp_path, [
        dict(link_key=bytes.fromhex("f5f19cda2ecb4c1d"),
             saved_body=bytes.fromhex("f5f19cda2ecb4c1df8a05067a9826f26e552c7ae7cf2b6c3964016f571c9892c"),
             text=None, format="pdf", title=title, package_id="CHRG-117shrg44775",
             url="https://www.govinfo.gov/content/pkg/CHRG-117shrg44775/pdf/CHRG-117shrg44775.pdf"),
    ])
    # An empty body input still needs the same schema the selected archive exports.
    pq.write_table(pa.table({"saved_body": pa.array([], type=pa.binary(32)), "text": pa.array([], type=pa.string()),
                             "text_sha256": pa.array([], type=pa.binary(32)),
                             "page_offsets": pa.array([], type=pa.list_(pa.int32()))}),
                   source / "body_text.parquet")
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))

    work = release.update(tmp_path / "search", include_cited_authorities=True)
    row, = pq.read_table(work / "prepared").to_pylist()
    assert row["title"] == title
    assert row["body"] is None
    assert row["cited_reference"] == []
    assert json.loads(row["citation_occurrences"]) == []
    with sqlite3.connect(work / "citation-evidence.sqlite") as db:
        assert db.execute("SELECT status FROM members").fetchone() == ("missing",)


@pytest.mark.parametrize("rigor", ["strict", "balanced", "permissive"])
def test_veterans_hearing_description_and_body_keep_native_occurrences(tmp_path, monkeypatch, rigor):
    # House Veterans' Affairs, 2011-10-31, archive detail row 306007. Both native fields
    # were retained in full. The two source-row pointers are rebased for the one-record fixture.
    source = Path(__file__).parent / "fixtures" / "veterans_hearing_2011"
    pin = dict(release_id="a" * 64, text=dict(sha256="b" * 64, coverage={"truncated": 0}, truncated_body_sha256=[]))
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))
    native, = pq.read_table(source / "body_text.parquet").to_pylist()
    metadata, = pq.read_table(source / "detail.parquet").to_pylist()
    assert "H.R. 1383" in metadata["description"] and "H.R. 1383" in native["text"]
    digest = "f8ae9b887ed4fdcbdd121da6845bc9e98accbe0dd7a499864c12417e0f1c55ab"
    assert sha256(native["text"].encode()).hexdigest() == digest

    work = release.update(tmp_path / "search", include_cited_authorities=True, citation_rigor=rigor)
    row, = pq.read_table(work / "prepared").to_pylist()
    evidence = json.loads(row["citation_occurrences"])
    assert all(o["source_field"] == "body" and o["text_sha256"] == digest
               and o["matched_text"] == native["text"][o["span_start"]:o["span_end"]] for o in evidence)
    quote = "Public Law 111-377"
    expected_starts = [53662, 55308, 65215, 69270, 117212, 117328, 117789, 120606, 120844]
    assert [(o["matched_text"], o["span_start"], o["span_end"]) for o in evidence
            if o["cited_reference"] == "public_law:111-public-377" and o["matched_text"] == quote] == [
        (quote, start, start + len(quote)) for start in expected_starts
    ]


def test_default_release_publishes_full_bulk_kinds_with_wildcard_coverage_and_uslm_extra_occurrences(
    tmp_path, monkeypatch,
):
    from spicy_docs_citations.engine_evidence import BULK_CITATION_KINDS

    xml_bytes = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<bill xmlns="http://xml.house.gov/schemas/uslm/1.0">'
        b'<main><section><content>'
        b'Pursuant to <ref href="/us/usc/t12/s5511">section 5511</ref> and '
        b'<ref href="/us/usc/t42/s1983">42 U.S.C. 1983</ref>, see Public Law 111-148 '
        b'and Executive Order 13747 and FR Doc. 2023-24283.'
        b'</content></section></main></bill>'
    )
    xml_path = tmp_path / "bill.xml"
    xml_path.write_bytes(xml_bytes)
    xml_sha = sha256(xml_bytes).digest()
    xml_text = (
        "Pursuant to section 5511 and 42 U.S.C. 1983, see Public Law 111-148 "
        "and Executive Order 13747 and FR Doc. 2023-24283."
    )
    pdf_sha = b"2" * 32
    pdf_text = "Section 111 of the Clean Air Act, 12 U.S.C. 5511-5513, and 40 CFR 60.1(a)."

    source, pin = _make_citation_source(tmp_path, [
        dict(link_key=b"xmlbill!", saved_body=xml_sha, text=xml_text, format="xml",
             package_id="BILLS-119hr100ih", url="https://www.govinfo.gov/content/pkg/BILLS-119hr100ih/xml/BILLS-119hr100ih.xml",
             page_offsets=None),
        dict(link_key=b"pdfdoc!!", saved_body=pdf_sha, text=pdf_text, format="pdf",
             package_id="CHRG-119hhrg1", page_offsets=[0]),
    ])
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))

    root = tmp_path / "search"
    work = release.update(root, include_cited_authorities=True, citation_xml_originals=[xml_path])
    assert work.parent.parent.parent.name == release.ENGINE_EVIDENCE_RECIPE
    config = json.loads((work / "dataset.json").read_text())
    expected_coverage = [f"{kind}:*" for kind in BULK_CITATION_KINDS]
    assert config["cited_reference_coverage"] == expected_coverage
    assert {"cfr_part:*", "cfr_section:*", "bill_number:*"}.issubset(expected_coverage)

    rows = {bytes.fromhex(r["member_key"]): r for r in pq.read_table(work / "prepared").to_pylist()}
    xml_row = rows[b"xmlbill!"]
    # USLM native href contributes usc_section:12-5511 (prose alone lacks title 12) AND deduplicates 42 U.S.C. 1983!
    assert "usc_section:12-5511" in xml_row["cited_reference"]
    assert "usc_section:42-1983" in xml_row["cited_reference"]
    assert "public_law:111-public-148" in xml_row["cited_reference"]
    assert "executive_order:13747" in xml_row["cited_reference"]
    assert "federal_register_document:2023-24283" in xml_row["cited_reference"]
    xml_occs = json.loads(xml_row["citation_occurrences"])
    # 42 U.S.C. 1983 appears exactly once (deduplicated between prose and USLM href).
    assert sum(1 for occ in xml_occs if occ["cited_reference"] == "usc_section:42-1983") == 1
    assert sum(1 for occ in xml_occs if occ["cited_reference"] == "usc_section:12-5511" and occ["matched_text"] == "section 5511") == 1
    # Native XML provenance is still retained in SQLite native_xml_roles view.
    with sqlite3.connect(work / "citation-evidence.sqlite") as db:
        assert db.execute("SELECT count(*) FROM native_xml_roles WHERE member_key=?", (b"xmlbill!".hex(),)).fetchone() == (2,)
        # Default run (no triage report) leaves shard_triage empty (zero miss-triage overhead).
        assert db.execute("SELECT count(*) FROM shard_triage").fetchone() == (0,)

    pdf_row = rows[b"pdfdoc!!"]
    assert "act_relative:clean air act:111" in pdf_row["cited_reference"]
    assert "act_relative:clean air act" in pdf_row["cited_reference"]
    assert "cfr_section:40-60.1" in pdf_row["cited_reference"]
    assert "cfr_section:40-60.1(a)" in pdf_row["cited_reference"]
    assert {"usc_section:12-5511", "usc_section:12-5513"} <= set(pdf_row["cited_reference"])


def test_rigor_tiers_act_names_and_opt_in_triage_report(tmp_path, monkeypatch):
    # Create a RefSpec-shaped usc-popular-names.parquet containing an act that strict vocab_only recognizes.
    popular_dir = tmp_path / "refspec"
    popular_dir.mkdir()
    pq.write_table(pa.Table.from_pylist([
        {"name_key": "clean air act", "see_also_key": None},
        {"name_key": "dodd-frank wall street reform and consumer protection act", "see_also_key": "dodd-frank act"},
    ]), popular_dir / "usc-popular-names.parquet")

    doc_sha = b"3" * 32
    text = (
        "Section 111 of the Clean Air Act governs emissions. "
        "See FR Doc. 2023-24283 and 12 U.S.C. 5511-13 and H.R. 849."
    )
    source, pin = _make_citation_source(tmp_path, [
        dict(link_key=b"rigordoc", saved_body=doc_sha, text=text, format="pdf", page_offsets=[0]),
    ])
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))
    root = tmp_path / "search"

    # 1. Strict without act_names keeps the opening section of the range.
    strict_no_vocab = release.update(root, include_cited_authorities=True, citation_rigor="strict")
    strict_row = pq.read_table(strict_no_vocab / "prepared").to_pylist()[0]
    assert strict_row["cited_reference"] == ["usc_section:12-5511"]

    # 2. Strict WITH RefSpec act_names: recognizes Clean Air Act via vocabulary while still rejecting FR Doc.
    strict_vocab = release.update(
        root, include_cited_authorities=True, citation_rigor="strict", citation_act_names=popular_dir,
    )
    assert strict_vocab != strict_no_vocab
    strict_vocab_row = pq.read_table(strict_vocab / "prepared").to_pylist()[0]
    assert "act_relative:clean air act:111" in strict_vocab_row["cited_reference"]
    assert "federal_register_document:2023-24283" not in strict_vocab_row["cited_reference"]
    ready_vocab = json.loads((strict_vocab / "prepared.json").read_text())
    assert ready_vocab["citations"]["act_names_digest"].startswith("sha256:")

    # 3. Balanced without triage vs WITH opt-in --citation-triage-report: identical Parquet output + structured report!
    bal_plain = release.update(root, include_cited_authorities=True, citation_rigor="balanced")
    triage_path = tmp_path / "triage.json"
    bal_triage = release.update(
        root, include_cited_authorities=True, citation_rigor="balanced", citation_triage_report=triage_path,
    )
    bal_plain_row = pq.read_table(bal_plain / "prepared").to_pylist()[0]
    bal_triage_row = pq.read_table(bal_triage / "prepared").to_pylist()[0]
    assert bal_plain_row["cited_reference"] == bal_triage_row["cited_reference"]
    assert bal_plain_row["citation_occurrences"] == bal_triage_row["citation_occurrences"]
    assert "federal_register_document:2023-24283" in bal_plain_row["cited_reference"]
    assert "usc_section:12-5511" in bal_plain_row["cited_reference"]
    assert "usc_section:12-5513" not in bal_plain_row["cited_reference"]

    report = json.loads(triage_path.read_text())
    assert report["schema_version"] == 1
    assert report["rigor"] == "balanced"
    assert report["documents_scanned"] == 1
    assert report["documents_with_misses"] == 1
    assert report["total_misses"] >= 2
    assert report["by_reason"]["abbreviated_range_disabled"] >= 1
    assert report["by_reason"]["ambiguous_coordinates"] >= 1
    assert any(
        g["kind"] == "usc_section" and g["reason"] == "abbreviated_range_disabled"
        and g["knob"] == "expand_abbreviated_usc" and g["samples"]
        for g in report["groups"]
    )
    # Re-running with triage report on the same work dir is idempotent and reproduces the report.
    triage_path.unlink()
    assert release.update(
        root, include_cited_authorities=True, citation_rigor="balanced", citation_triage_report=triage_path,
    ) == bal_triage
    assert json.loads(triage_path.read_text()) == report

    # 4. Permissive recovers the abbreviated endpoint.
    perm = release.update(root, include_cited_authorities=True, citation_rigor="permissive")
    perm_row = pq.read_table(perm / "prepared").to_pylist()[0]
    assert "usc_section:12-5511" in perm_row["cited_reference"]
    assert "usc_section:12-5513" in perm_row["cited_reference"]


def test_cli_wires_new_citation_flags_and_validates_preconditions(tmp_path, monkeypatch):
    recorded = {}
    work = tmp_path / "work"
    monkeypatch.setattr(release, "update", lambda root_arg, **kwargs: recorded.update(kwargs) or work)
    triage = tmp_path / "triage.json"
    acts = tmp_path / "acts.json"
    monkeypatch.setattr(sys, "argv", [
        "spicyengine_release", "--root", str(tmp_path / "root"), "--cited-authorities",
        "--citation-pilot", "--citation-rigor", "permissive",
        "--citation-triage-report", str(triage), "--citation-act-names", str(acts),
    ])
    release.main()
    assert recorded["include_cited_authorities"] is True
    assert recorded["citation_pilot"] is True
    assert recorded["citation_rigor"] == "permissive"
    assert recorded["citation_triage_report"] == triage
    assert recorded["citation_act_names"] == acts

    monkeypatch.undo()
    with pytest.raises(ValueError, match="require --cited-authorities"):
        release.update(tmp_path / "r", citation_rigor="strict")
    with pytest.raises(ValueError, match="require --cited-authorities"):
        release.update(tmp_path / "r", citation_pilot=True)
    with pytest.raises(ValueError, match="require --cited-authorities"):
        release.update(tmp_path / "r", citation_triage_report=triage)
    with pytest.raises(ValueError, match="must be one of"):
        release.update(tmp_path / "r", include_cited_authorities=True, citation_rigor="diagnostic")


def test_narrow_selector_filtering_promotes_covered_aliases(tmp_path):
    # Direct unit test: multi-alias promotion and FR outside_coverage preservation.
    promoted = citations._filter_narrow_selectors(
        [
            {
                "cited_reference": "act_relative:clean air act:111",
                "cited_reference_aliases": [
                    "act_relative:clean air act",
                    "act_relative:clean air act:111(d)",
                ],
                "source_field": "body",
                "matched_text": "Section 111(d) of the Clean Air Act",
                "span_start": 0,
                "span_end": 35,
            },
            {
                "cited_reference": "federal_register_document:2024-99999",
                "source_field": "body",
                "matched_text": "FR Doc. 2024-99999",
                "span_start": 40,
                "span_end": 58,
            },
        ],
        frozenset({"act_relative:clean air act", "act_relative:clean air act:111(d)"}),
        track_register_outside=True,
    )
    assert len(promoted) == 2
    assert promoted[0]["cited_reference"] == "act_relative:clean air act"
    assert promoted[0]["cited_reference_aliases"] == ["act_relative:clean air act:111(d)"]
    assert promoted[1]["cited_reference"] is None
    assert promoted[1]["citation_role"] == "outside_coverage"
    assert promoted[1]["observed_reference"] == "federal_register_document:2024-99999"

    # End-to-end CitationGeneration with act-level narrow coverage.
    text = "Section 111(d) of the Clean Air Act and 42 U.S.C. 7411(d) and Executive Order 13747."
    digest = sha256(text.encode()).hexdigest()
    selectors = citations.coverage([
        "act_relative:clean air act",
        "usc_section:42-7411",
        "usc_section:42-7411(d)",
    ])
    batch = pa.RecordBatch.from_pylist([{
        "source_id": "archive-documents",
        "member_key": "k1",
        "edition_id": "k1",
        "identifiers": ["H-1"],
        "source_url": "https://example.gov/k1.pdf",
        "pdf_url": "https://example.gov/k1.pdf",
        "body": text,
        "format": "pdf",
        "member_path": None,
        "saved_body_sha256": digest,
        "text_sha256": digest,
        "page_offsets": [0],
        "record_aliases": None,
        "citation_versions": None,
    }])
    generation = citations.CitationGeneration(
        tmp_path,
        tmp_path / "cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        selectors=selectors,
    )
    try:
        generation.begin_shard("00")
        row = generation.add_batch(batch, "00", generation.schema(batch.schema)).to_pylist()[0]
        generation.commit_shard("00")
        assert row["cited_reference"] == [
            "act_relative:clean air act",
            "executive_order:13747",
            "usc_section:42-7411",
            "usc_section:42-7411(d)",
        ]
        occs = json.loads(row["citation_occurrences"])
        act_occs = [occ for occ in occs if occ["cited_reference"] == "act_relative:clean air act"]
        assert len(act_occs) == 1
        assert "cited_reference_aliases" not in act_occs[0]
        assert act_occs[0]["matched_text"] == "Section 111(d) of the Clean Air Act"
    finally:
        generation.close()


def test_pdf_repagination_preserves_truncation_and_drop_counts_in_triage_report(tmp_path):
    from dataclasses import replace

    from spicy_docs_citations.engine_evidence import extract_document_citation_evidence

    text = "Pursuant to 42 U.S.C. 1983 and Executive Order 13747."
    digest = sha256(text.encode()).hexdigest()
    calls = []

    def wrapping_extractor(fields, **kwargs):
        calls.append((kwargs.get("kinds"), kwargs.get("page_offsets") is not None))
        result = extract_document_citation_evidence(fields, **kwargs)
        if kwargs.get("page_offsets") is not None and kwargs.get("kinds") == ():
            return replace(
                result,
                cited_references=result.cited_references[:1],
                occurrences=result.occurrences[:1],
                truncated=True,
                dropped_occurrences=3,
                dropped_references=2,
            )
        return result

    common = {
        "source_id": "archive-documents",
        "identifiers": ["H-1"],
        "source_url": "https://example.gov/doc.pdf",
        "pdf_url": "https://example.gov/doc.pdf",
        "body": text,
        "format": "pdf",
        "member_path": None,
        "saved_body_sha256": digest,
        "text_sha256": digest,
        "page_offsets": [0],
        "record_aliases": None,
        "citation_versions": None,
    }
    batch = pa.RecordBatch.from_pylist([
        common | {"member_key": "pdf-miss", "edition_id": "pdf-miss"},
        common | {"member_key": "pdf-hit", "edition_id": "pdf-hit"},
    ])
    generation = citations.CitationGeneration(
        tmp_path,
        tmp_path / "cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        record_misses=True,
        extractor=wrapping_extractor,
    )
    try:
        # Two PDF rows with the same text exercise both cache-miss and cache-hit PDF re-pagination.
        generation.begin_shard("00")
        enriched = generation.add_batch(batch, "00", generation.schema(batch.schema))
        assert generation.commit_shard("00") is True
        assert len(calls) == 3  # 1 text-only scan + 2 PDF re-paginations
        assert enriched.num_rows == 2
        report = generation.triage_report()
        assert report["documents_scanned"] == 2
        assert report["truncated_documents"] == 2
        assert report["dropped_occurrences"] == 6
        assert report["dropped_references"] == 4
    finally:
        generation.close()


def test_w504_ig_docket_us_reports_bounds_and_parenthetical_act_names(tmp_path, monkeypatch):
    popular_dir = tmp_path / "refspec"
    popular_dir.mkdir()
    act_name = "William M. (Mac) Thornberry National Defense Authorization Act for Fiscal Year 2021"
    pq.write_table(
        pa.Table.from_pylist([{"name_key": act_name.lower(), "see_also_key": None}]),
        popular_dir / "usc-popular-names.parquet",
    )

    doc_sha = b"4" * 32
    text = (
        "Inspector General report DODIG-2022-081 and docket PHMSA-2011-0023 appear alongside "
        "invalid cite 33 U.S. 2283 and valid cite 463 U.S. 29, as well as Section 1299Q of the "
        f"{act_name}."
    )
    source, pin = _make_citation_source(tmp_path, [
        dict(link_key=b"w504doc!", saved_body=doc_sha, text=text, format="pdf", page_offsets=[0]),
    ])
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(source / name) if (source / name).exists() else None))
    root = tmp_path / "search"

    triage_path = tmp_path / "triage-w504.json"
    bal_work = release.update(
        root,
        include_cited_authorities=True,
        citation_rigor="balanced",
        citation_triage_report=triage_path,
    )
    bal_row = pq.read_table(bal_work / "prepared").to_pylist()[0]
    refs = set(bal_row["cited_reference"])

    assert "docket_number:DODIG-2022-081" not in refs
    assert "docket_number:PHMSA-2011-0023" in refs
    assert "us_reports_cite:33-2283" not in refs
    assert "us_reports_cite:463-29" in refs
    expected_act = f"act_relative:{act_name.lower()}"
    assert expected_act in refs
    assert f"{expected_act}:1299q" in refs

    report = json.loads(triage_path.read_text())
    assert any(
        g["kind"] == "us_reports_cite"
        and g["reason"] == "page_out_of_range"
        and any(s.get("matched_text") == "33 U.S. 2283" for s in g.get("samples", []))
        for g in report["groups"]
    )
    assert any(
        g["kind"] == "docket_number"
        and g["reason"] == "context_refused"
        and any(s.get("matched_text") == "DODIG-2022-081" for s in g.get("samples", []))
        for g in report["groups"]
    )

    strict_work = release.update(
        root,
        include_cited_authorities=True,
        citation_rigor="strict",
        citation_act_names=popular_dir,
    )
    strict_row = pq.read_table(strict_work / "prepared").to_pylist()[0]
    strict_refs = set(strict_row["cited_reference"])
    assert "docket_number:DODIG-2022-081" not in strict_refs
    assert "us_reports_cite:33-2283" not in strict_refs
    assert expected_act in strict_refs
    assert f"{expected_act}:1299q" in strict_refs


def test_public_law_page_headers_preserve_substantive_statutes_references():
    import re
    text = ("An enacted requirement, 120 Stat. 3334, applies.\n"
            "[[Page 120 STAT. 3334]]\n"
            "120 STAT. 3334\nPUBLIC LAW 109–449—DEC. 22, 2006\n"
            "120 STAT. 3334\nPUBLIC LAW 109–448—DEC. 21, 2006\n"
            "See [[Page 120 STAT. 3334]] in the enclosed text.\n")
    def entries():
        return [dict(cited_reference="statutes_at_large:120-3334", matched_text=m[0],
                     span_start=m.start(), span_end=m.end())
                for m in re.finditer(r"120 Stat\. 3334", text, re.I)]
    occurrences = entries()
    citations.bind_public_law_role("PLAW-109publ449", occurrences, text=text)
    assert [item.get("citation_role") for item in occurrences] == [None, "own_document", "own_document", None, None]
    controls = entries()
    citations.bind_public_law_role("CHRG-109hhrg123", controls, text=text)
    assert all(item["cited_reference"] == "statutes_at_large:120-3334" for item in controls)


def test_warm_parallel_reads_matches_document_context_and_reuses_cache_with_extras(tmp_path):
    from spicy_docs_citations.engine_evidence import extract_document_citation_evidence
    from viewer_publication import act_evidence

    # Contains BOTH a chamber-sensitive report citation ("[Report No. 118-10]") AND a section
    # heading that generates non-empty act_evidence.section_heading_occurrences heading_extras.
    text = (
        'The Endangered Species Act ("ESA") applies; see [Report No. 118-10].\n\n'
        'F. Section 7 Consultation\n\n\n'
        'Once a species is listed, for actions with a federal nexus, ESA section 7\n'
        'consultation applies. Section 7 of the ESA provides that each Federal agency\n'
        'must consult under 42 U.S.C. 1983.'
    )
    digest = sha256(text.encode()).hexdigest()
    act_names = frozenset({"endangered species act"})
    # Verify non-vacuously that heading_extras is actually non-empty for these rows!
    assert act_evidence.section_heading_occurrences(text, act_names)

    rows = [
        {
            "source_id": "archive-documents",
            "member_key": "m-house",
            "edition_id": "m-house",
            "identifiers": ["CRPT-118hrpt99"],
            "source_url": "https://www.govinfo.gov/content/pkg/CRPT-118hrpt99/pdf/CRPT-118hrpt99.pdf",
            "pdf_url": "https://www.govinfo.gov/content/pkg/CRPT-118hrpt99/pdf/CRPT-118hrpt99.pdf",
            "body": text,
            "format": "pdf",
            "member_path": None,
            "saved_body_sha256": digest,
            "text_sha256": digest,
            "page_offsets": [0],
            "record_aliases": None,
            "citation_versions": None,
            "document_date": "2024-03-01",
            "document_date_status": "accepted",
            "chambers": ["House"],
            "committee_keys": ["hsag00"],
            "congress": 118,
            "archive_title": "Committee Report",
        },
        {
            "source_id": "archive-documents",
            "member_key": "m-senate",
            "edition_id": "m-senate",
            "identifiers": ["CRPT-118srpt99"],
            "source_url": "https://www.govinfo.gov/content/pkg/CRPT-118srpt99/pdf/CRPT-118srpt99.pdf",
            "pdf_url": "https://www.govinfo.gov/content/pkg/CRPT-118srpt99/pdf/CRPT-118srpt99.pdf",
            "body": text,
            "format": "pdf",
            "member_path": None,
            "saved_body_sha256": digest,
            "text_sha256": digest,
            "page_offsets": [0],
            "record_aliases": None,
            "citation_versions": None,
            "document_date": "2023-05-15",
            "document_date_status": "accepted",
            "chambers": ["Senate"],
            "committee_keys": ["ssju00"],
            "congress": 118,
            "archive_title": "Committee Report",
        },
    ]
    batch = pa.RecordBatch.from_pylist(rows)

    # 1. Baseline serial run (read_workers=1)
    serial_dir = tmp_path / "serial"
    serial_dir.mkdir()
    serial_gen = citations.CitationGeneration(
        serial_dir,
        tmp_path / "serial-cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        kinds=("usc_section", "act_relative", "committee_report"),
        act_names=act_names,
        act_names_digest="test-esa",
        read_workers=1,
    )
    try:
        serial_gen.begin_shard("00")
        serial_out = serial_gen.add_batch(batch, "00", serial_gen.schema(batch.schema)).to_pylist()
        assert serial_gen.commit_shard("00") is True
    finally:
        serial_gen.close()

    # Non-vacuity: House vs Senate contexts MUST resolve distinct committee_report selectors,
    # AND heading_extras must have contributed the Section 7 heading occurrence.
    assert serial_out[0]["cited_reference"] != serial_out[1]["cited_reference"]
    assert "committee_report:118-hrpt-10" in serial_out[0]["cited_reference"]
    assert "committee_report:118-srpt-10" in serial_out[1]["cited_reference"]
    assert "act_relative:endangered species act:7" in serial_out[0]["cited_reference"]

    # 2. Parallel run (read_workers=2): warm_parallel_reads warms BOTH contextual cache keys
    # so main-thread _find_with_triage performs 0 prose rescans even with non-empty heading_extras!
    main_prose_calls = []

    def counting_extractor(fields, **kwargs):
        if kwargs.get("kinds"):
            main_prose_calls.append(kwargs.get("document_context"))
        return extract_document_citation_evidence(fields, **kwargs)

    par_dir = tmp_path / "par"
    par_dir.mkdir()
    par_gen = citations.CitationGeneration(
        par_dir,
        tmp_path / "par-cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        kinds=("usc_section", "act_relative", "committee_report"),
        act_names=act_names,
        act_names_digest="test-esa",
        read_workers=2,
        extractor=counting_extractor,
    )
    try:
        par_gen.begin_shard("00")
        par_out = par_gen.add_batch(batch, "00", par_gen.schema(batch.schema)).to_pylist()
        assert par_gen.commit_shard("00") is True
        cached_keys = {
            row[0]
            for row in par_gen.db.execute("SELECT DISTINCT reader_version FROM cache.reads").fetchall()
        }
        assert len(cached_keys) == 2
        assert any("/ctx:d=2024-03-01,ch=house" in k for k in cached_keys)
        assert any("/ctx:d=2023-05-15,ch=senate" in k for k in cached_keys)
        assert main_prose_calls == []
    finally:
        par_gen.close()

    assert [(r["member_key"], r["cited_reference"], r["citation_occurrences"]) for r in par_out] == [
        (r["member_key"], r["cited_reference"], r["citation_occurrences"]) for r in serial_out
    ]


def test_find_with_extras_merges_without_polluting_cache_and_falls_back_when_truncated(tmp_path):
    from dataclasses import replace
    from spicy_docs_citations.engine_evidence import extract_document_citation_evidence

    text = "See 42 U.S.C. 1983 and H.R. 1."
    digest = sha256(text.encode()).hexdigest()
    hr_start = text.index("H.R. 1")
    extra = {
        "source_field": "body",
        "span_start": hr_start,
        "span_end": hr_start + len("H.R. 1"),
        "matched_text": "H.R. 1",
        "cited_reference": "bill_number:118-hr-1",
        "bill_identity_proof": True,
    }
    calls = []

    def tracking(fields, **kwargs):
        calls.append((tuple(kwargs.get("kinds") or ()), bool(kwargs.get("extra_occurrences"))))
        return extract_document_citation_evidence(fields, **kwargs)

    norm_dir = tmp_path / "norm"
    norm_dir.mkdir()
    gen = citations.CitationGeneration(
        norm_dir,
        tmp_path / "norm-cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        kinds=("usc_section", "bill_number"),
        extractor=tracking,
    )
    try:
        # First call with extra populates pure prose cache, then merges extra with kinds=().
        st1, err1, occs1 = gen.find(text, "doc1", digest, [0], pdf=True, extra_occurrences=(extra,))
        assert (st1, err1) == ("completed", None)
        assert {o["cited_reference"] for o in occs1} == {"usc_section:42-1983", "bill_number:118-hr-1"}
        assert all(o["page"] == 1 for o in occs1)

        # Second call WITHOUT extra reads pure prose cache (extra did NOT pollute cache.reads!).
        st2, err2, occs2 = gen.find(text, "doc2", digest, None, pdf=False)
        assert (st2, err2) == ("completed", None)
        assert {o["cited_reference"] for o in occs2} == {"usc_section:42-1983"}

        # Third call with extra reuses cache (0 additional prose rescans).
        st3, err3, occs3 = gen.find(text, "doc3", digest, None, pdf=False, extra_occurrences=(extra,))
        assert (st3, err3) == ("completed", None)
        assert {o["cited_reference"] for o in occs3} == {"usc_section:42-1983", "bill_number:118-hr-1"}
        assert sum(1 for kinds, _ in calls if kinds) == 1
    finally:
        gen.close()

    # Truncated prose cache entry + extra must fall back to full kinds=self.kinds extraction
    # on BOTH cold cache miss AND warm cache hit even when want_misses=False!
    trunc_calls = []

    def truncating(fields, **kwargs):
        kinds = tuple(kwargs.get("kinds") or ())
        has_extras = bool(kwargs.get("extra_occurrences"))
        trunc_calls.append((kinds, has_extras))
        res = extract_document_citation_evidence(fields, **kwargs)
        if kinds and not has_extras:
            return replace(res, truncated=True, dropped_occurrences=1)
        return res

    trunc_dir = tmp_path / "trunc"
    trunc_dir.mkdir()
    tgen = citations.CitationGeneration(
        trunc_dir,
        tmp_path / "trunc-cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        kinds=("usc_section", "bill_number"),
        record_misses=False,
        extractor=truncating,
    )
    try:
        st, err, occs = tgen.find(text, "doc1", digest, None, pdf=False, extra_occurrences=(extra,))
        assert (st, err) == ("completed", None)
        assert {o["cited_reference"] for o in occs} == {"usc_section:42-1983", "bill_number:118-hr-1"}
        # Second call hits warm cache (still want_misses=False) and MUST still take full fallback!
        st2, err2, occs2 = tgen.find(text, "doc2", digest, None, pdf=False, extra_occurrences=(extra,))
        assert (st2, err2) == ("completed", None)
        assert {o["cited_reference"] for o in occs2} == {"usc_section:42-1983", "bill_number:118-hr-1"}
        assert trunc_calls == [
            (("usc_section", "bill_number"), False),
            (("usc_section", "bill_number"), True),
            (("usc_section", "bill_number"), True),
        ]
    finally:
        tgen.close()


def test_regulations_gov_occurrences_fall_back_safely_with_extras_and_pagination(tmp_path):
    # 1. Markdown-masked link URL immediately preceding a bare regulations_gov_document ID:
    # _normalize_extra_occurrence rejects this on raw text, so _find_with_triage must fall back.
    md_text = (
        "See [EPA comment](https://www.regulations.gov/comment/EPA-HQ-OAR-2023-0001-0002)"
        "EPA-HQ-OAR-2023-0001-0001 and H.R. 1."
    )
    md_digest = sha256(md_text.encode()).hexdigest()
    hr_start = md_text.index("H.R. 1")
    extra = {
        "source_field": "body",
        "span_start": hr_start,
        "span_end": hr_start + len("H.R. 1"),
        "matched_text": "H.R. 1",
        "cited_reference": "bill_number:118-hr-1",
        "bill_identity_proof": True,
    }
    reg_dir = tmp_path / "reg_doc"
    reg_dir.mkdir()
    rgen = citations.CitationGeneration(
        reg_dir,
        tmp_path / "reg-doc-cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        kinds=("regulations_gov_document", "bill_number"),
    )
    try:
        st, err, occs = rgen.find(md_text, "doc1", md_digest, [0], pdf=True, extra_occurrences=(extra,))
        assert (st, err) == ("completed", None)
        assert {o["cited_reference"] for o in occs} == {
            "regulations_gov_document:EPA-HQ-OAR-2023-0001-0001",
            "bill_number:118-hr-1",
        }
        # Warm cache hit must also succeed cleanly.
        st2, err2, occs2 = rgen.find(md_text, "doc2", md_digest, [0], pdf=True, extra_occurrences=(extra,))
        assert (st2, err2) == ("completed", None)
        assert {o["cited_reference"] for o in occs2} == {
            "regulations_gov_document:EPA-HQ-OAR-2023-0001-0001",
            "bill_number:118-hr-1",
        }
    finally:
        rgen.close()

    # 2. regulations_gov_comment occurrences cannot re-enter _normalize_extra_occurrence either.
    from dataclasses import replace
    from spicy_docs_citations.engine_evidence import extract_document_citation_evidence

    cmt_text = "Comment https://www.regulations.gov/comment/EPA-HQ-OAR-2023-0001-0002 discusses H.R. 1."
    cmt_digest = sha256(cmt_text.encode()).hexdigest()
    cmt_url = "https://www.regulations.gov/comment/EPA-HQ-OAR-2023-0001-0002"
    cmt_start = cmt_text.index(cmt_url)
    hr2_start = cmt_text.index("H.R. 1")
    extra2 = {
        "source_field": "body",
        "span_start": hr2_start,
        "span_end": hr2_start + len("H.R. 1"),
        "matched_text": "H.R. 1",
        "cited_reference": "bill_number:118-hr-1",
        "bill_identity_proof": True,
    }
    cmt_occ = {
        "source_field": "body",
        "span_start": cmt_start,
        "span_end": cmt_start + len(cmt_url),
        "matched_text": cmt_url,
        "text_sha256": cmt_digest,
        "cited_reference": "regulations_gov_comment:EPA-HQ-OAR-2023-0001-0002",
        "page": 1,
        "page_byte_start": cmt_start,
        "page_byte_end": cmt_start + len(cmt_url),
    }

    def comment_extractor(fields, **kwargs):
        res = extract_document_citation_evidence(fields, **kwargs)
        if kwargs.get("kinds"):
            return replace(
                res,
                cited_references=tuple(sorted((*res.cited_references, cmt_occ["cited_reference"]))),
                occurrences=(*res.occurrences, cmt_occ),
            )
        return res

    cmt_dir = tmp_path / "reg_cmt"
    cmt_dir.mkdir()
    cgen = citations.CitationGeneration(
        cmt_dir,
        tmp_path / "reg-cmt-cache.sqlite",
        {"coverage": {"truncated": 0}},
        {},
        kinds=("regulations_gov_comment", "bill_number"),
        extractor=comment_extractor,
    )
    try:
        st, err, occs = cgen.find(cmt_text, "doc1", cmt_digest, [0], pdf=True, extra_occurrences=(extra2,))
        assert (st, err) == ("completed", None)
        assert {o["cited_reference"] for o in occs} == {
            "regulations_gov_comment:EPA-HQ-OAR-2023-0001-0002",
            "bill_number:118-hr-1",
        }
        # Warm cache hit must also avoid re-feeding regulations_gov_comment into kinds=().
        st2, err2, occs2 = cgen.find(cmt_text, "doc2", cmt_digest, [0], pdf=True, extra_occurrences=(extra2,))
        assert (st2, err2) == ("completed", None)
        assert {o["cited_reference"] for o in occs2} == {
            "regulations_gov_comment:EPA-HQ-OAR-2023-0001-0002",
            "bill_number:118-hr-1",
        }
    finally:
        cgen.close()

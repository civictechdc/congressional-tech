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
    earlier = "f" * 64
    for prior_sha in (pdf_sha, cut_sha):
        prior = previous / f"archive-{prior_sha[:1].hex()}.parquet"
        prior_rows = pq.read_table(prior)
        versions = prior_rows.schema.get_field_index("citation_versions")
        pq.write_table(prior_rows.set_column(versions, "citation_versions",
                                             pa.array([[earlier]], type=pa.list_(pa.string()))), prior)
    empty_prior = previous / f"archive-{empty_sha[:1].hex()}.parquet"
    pq.write_table(pq.read_table(empty_prior).drop(["citation_versions"]), empty_prior)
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
    assert primary["citation_versions"] == [earlier, cfg]
    assert rows[b"emptydoc"]["citation_versions"] == [cfg]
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
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {}, selectors=selectors,
    )
    try:
        digest = sha256(text.encode()).hexdigest()
        _, _, entries = generation.find(text, digest, digest, [0], pdf=True)
        citations.bind_committee_report_role("CRPT-117hrpt153", entries)
        title, heading, part_quote, ambiguous = entries
        assert (title["cited_reference"], title["matched_text"]) == (target, "HOUSE REPORT\n117–152")
        assert heading["cited_reference"] is None and heading["observed_reference"] == own
        assert heading["citation_role"] == "own_document"
        assert part_quote["cited_reference"] == base and part_quote["cited_reference_aliases"] == [part]
        assert ambiguous["cited_reference"] is None and ambiguous["refusal"] == "report_list_or_range"
        assert all(text[item["span_start"]:item["span_end"]] == item["matched_text"] for item in entries)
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
    generation = citations.CitationGeneration(tmp_path, tmp_path / "reads.sqlite", pin, {}, selectors=selectors)
    try:
        status, error, entries = generation.find(text, "saved", sha256(text.encode()).hexdigest(), [0], pdf=True)
        assert (status, error) == ("completed", None)
        assert [entry["cited_reference"] for entry in entries] == [
            "usc_section:12-5511", "usc_section:12-5511", "bill_number:115-hr-849",
            "bill_number:116-hr-849", None, None, "executive_order:13747",
        ]
        assert entries[0]["cited_reference_aliases"] == ["usc_section:12-5511(c)(3)"]
        assert "cited_reference_aliases" not in entries[1]
        assert tuple(entries[0]["pinpoint"]) == ("c", "3")
        assert all(entry["citation_kind"] == "bill_number" and not entry["target_resolved"]
                   for entry in entries[-3:-1])
        assert all(text[row["span_start"]:row["span_end"]] == row["matched_text"] for row in entries)
        assert all(text.encode()[row["page_byte_start"]:row["page_byte_end"]].decode() == row["matched_text"]
                   for row in entries)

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
        assert entries[0]["target_resolved"] and entries[0]["target_key"] == "111-public-148"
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
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {}, selectors=selectors,
    )
    try:
        status, error, entries = generation.find(text, "saved", sha256(text.encode()).hexdigest(), [0], pdf=True)
        assert (status, error) == ("completed", None)
        assert entries[0]["cited_reference_aliases"] == ["usc_section:12-5511(c)(3)"]
        part, = [entry for entry in entries if entry.get("base_key") == "12-1070"]
        assert part["matched_text"] == "12 C.F.R. part 1070"
        assert part["refusal"] == "section_unstated" and part["cited_reference"] is None
        section_entries = [entry for entry in entries if entry["cited_reference"] == section]
        assert [entry["cited_reference_aliases"] for entry in section_entries] == [[key] for key in paragraphs]
        assert all(text[entry["span_start"]:entry["span_end"]] == entry["matched_text"]
                   and entry["matched_text"].endswith(key[-3:])
                   for entry, key in zip(section_entries, paragraphs, strict=True))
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
        tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {}, selectors=selectors,
    )
    try:
        status, error, entries = generation.find(text, "saved", sha256(text.encode()).hexdigest(), None, pdf=False)
        assert (status, error) == ("completed", None)
        assert [(e["cited_reference"], e["matched_text"], e.get("refusal")) for e in entries] == [
            (statute, "37 Stat. 736", None),
            (register, "81 Fed. Reg. 78701", None),
            (None, "37 Stat. 736, 737", "page_list_or_range"),
            (None, "81 FR 78701–78703", "page_list_or_range"),
        ]
        assert all(text[e["span_start"]:e["span_end"]] == e["matched_text"] and e["page"] is None for e in entries)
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
        selectors=selectors, read_workers=read_workers,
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
            assert generation.db.execute(
                "SELECT count(*) FROM occurrences WHERE matched_text='R43895' AND refusal='local_file_path'"
            ).fetchone() == (6,)
        assert generation.summary(3)["own_document_occurrences"] == 1
        assert generation.db.execute("SELECT count(*) FROM cache.reads").fetchone() == (1,)
    finally:
        generation.close()

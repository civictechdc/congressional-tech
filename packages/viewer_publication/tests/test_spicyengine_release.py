"""Release pinning, resumable preparation, and visible document identities."""
import json
from datetime import date
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import hearing_editions
from viewer_publication import spicyengine_release as release
from viewer_publication.archive_format import release_identity


@pytest.mark.parametrize("committee_directory", [True, False])
def test_publication_replay(tmp_path, monkeypatch, committee_directory):
    archive = tmp_path / "origin" / "viewer-publications"
    stage = archive / "releases" / "staging"
    stage.mkdir(parents=True)
    text_dir = tmp_path / "origin" / "derived" / "body_text"
    text_dir.mkdir(parents=True)
    body_key = bytes.fromhex("ab" * 32)
    doc = dict(link_key=b"12345678", saved_body=body_key, hidden=False, saved_suffix=".gz",
               title="Housing report", filename="report.pdf", package_id="HR-1", format="pdf",
               document_date=date(2026, 11, 20), document_date_status="accepted", congress=119, chambers=["house"],
               committee_keys=["hsap00", "ssap00", "retired", "other1", "other2"], document_kind="report", document_family="legislative",
               src_start=0, src_len=2)
    detail = pa.Table.from_pylist([doc, doc | {"link_key": b"87654321", "src_start": 2, "src_len": 1, "saved_suffix": ""}, doc | {"hidden": True},
                                   doc | {"link_key": b"no-text!", "saved_body": None}])
    pq.write_table(detail, stage / "detail.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(ordinal=0, url="https://example.gov/a.pdf", listed_on=None, link_text="Report", member_path=None, is_saved=True),
        dict(ordinal=1, url="https://example.gov/alternate.pdf", listed_on="https://example.gov/hearing", link_text="Exhibit", member_path=None, is_saved=False),
        dict(ordinal=0, url="https://example.gov/hearing.zip", listed_on=None, link_text="Archive", member_path="a.pdf", is_saved=True),
    ]), stage / "sources.parquet")
    if committee_directory:
        house = dict(system_code="hsap00", chamber="house", name="Appropriations Committee",
                     names=[{"name": "Committee on Appropriations"}, {"name": "Former Appropriations Panel"}])
        other = dict(system_code="other1", chamber="joint", name="Joint Example Committee", names=[])
        rows = [house, house | {"system_code": "ssap00", "chamber": "senate"}, other, other | {"system_code": "other2"},
                house | {"system_code": "retired", "name": "House Historical Committee", "names": []},
                house | {"system_code": "unused"}]
        pq.write_table(pa.Table.from_pylist(rows), stage / "committees.parquet")
    files = []
    for f in sorted(stage.glob("*.parquet")):
        raw = f.read_bytes()
        files.append(dict(name=f.name, sha256=sha256(raw).hexdigest(), size=len(raw), rows=pq.read_metadata(f).num_rows))
    release_id = release_identity(1, files)
    manifest = dict(schema_version=1, files=files, release_id=release_id)
    (stage / "manifest.json").write_text(json.dumps(manifest))
    stage.rename(stage.with_name(release_id))
    (archive / "manifest.json").write_text(json.dumps({"release_id": release_id}))
    body = text_dir / "body.parquet"
    pq.write_table(pa.Table.from_pylist([dict(saved_body=body_key, text="housing evidence", page_offsets=[0], text_sha256=b"X"*32)]), body)
    digest = sha256(body.read_bytes()).hexdigest()
    detail_entry = next(f for f in files if f["name"] == "detail.parquet")
    pointer = dict(release_id=release_id, sha256=digest, bytes=body.stat().st_size,
                   key=f"derived/body_text/{digest}.parquet", detail={k: detail_entry[k] for k in ("sha256","size")})
    body.rename(text_dir / f"{digest}.parquet")
    (text_dir / "current.json").write_text(json.dumps(pointer))
    origin = (tmp_path / "origin").as_uri()
    root = tmp_path / "local"
    work = release.update(root, origin=origin)
    rows = pq.read_table(work / "prepared").to_pylist()
    assert len(rows) == 3 and len({r["member_key"] for r in rows}) == 3
    assert rows[0]["document_date"] == date(2026, 11, 20)
    assert sum(r["body"] == "housing evidence" and r["page_offsets"] == [0] for r in rows) == 2
    assert sum(r["text_status"] == "No text in this export" for r in rows) == 1
    by_key = {r["member_key"]: r for r in rows}
    primary = by_key[b"12345678".hex()]
    assert primary["listed_on"] == "https://example.gov/hearing" and primary["pdf_url"] == "https://example.gov/a.pdf"
    child = by_key[b"87654321".hex()]
    assert child["listed_on"] is None and child["pdf_url"] == f"{release.ORIGIN}/bodies/sha256/ab/{body_key.hex()}"
    definition = json.loads((work / "dataset.json").read_text())
    assert definition["release_id"] == release_id
    if committee_directory:
        assert definition["facet_labels"]["committee_keys"] == {
            "hsap00": "House Committee on Appropriations", "ssap00": "Senate Committee on Appropriations",
            "retired": "House Historical Committee", "other1": "Joint Example Committee (other1)",
            "other2": "Joint Example Committee (other2)"}
        assert definition["facet_aliases"]["committee_keys"]["hsap00"] == ["Appropriations Committee", "Former Appropriations Panel"]
    else:
        assert "committee_keys" not in definition["facet_labels"]
    assert definition["facet_labels"]["chambers"]["house"] == "House"
    assert definition["facet_labels"]["document_kind"]["questions-for-record"] == "Questions for the Record"
    assert definition["facet_help"]["document_family"]["description"] != definition["facet_help"]["document_kind"]["description"]
    assert primary["committee_keys"] == doc["committee_keys"]
    assert definition["excerpt_key"] == "text_sha256" and primary["text_sha256"] == (b"X"*32).hex()
    assert definition["fields"]["listed_on"] == "listed_on" and definition["fields"]["pdf_url"] == "pdf_url"
    assert "source_links" not in definition and not (work / "source-links.parquet").exists()
    assert not list((work / "downloads").glob("*.parquet"))
    (text_dir / f"{digest}.parquet").unlink()
    # Upgrade a release prepared before committee names shipped, with its document input offline.
    (work / "prepared.json").write_text(json.dumps({"records": len(rows)}))
    shard = next((work / "prepared").glob("*.parquet"))
    shard_time = shard.stat().st_mtime_ns
    if committee_directory:
        wrong = tmp_path / "wrong-release"
        wrong.mkdir()
        (wrong / "committees.parquet").write_bytes(b"unrelated release")
        with pytest.raises(ValueError, match="Local committees.parquet differs"):
            release.update(root, origin=origin, saved=work / "pin.json", local=wrong)
    assert release.update(root, origin=origin, saved=work / "pin.json") == work
    assert shard.stat().st_mtime_ns == shard_time
    assert json.loads((work / "dataset.json").read_text()) == definition
    # An already-prepared v1 index is replayed without reading or rebuilding bodies.
    old = root / "search-v1" / release_id / digest
    old.mkdir(parents=True)
    (old / "prepared.json").write_text((work / "prepared.json").read_text())
    assert release.update(root, origin=origin, saved=work / "pin.json") == old
    old_links = {r["id"].split(":")[1]:r for r in pq.read_table(old / "source-links.parquet").to_pylist()}
    for key, row in by_key.items():
        assert (row["listed_on"],row["pdf_url"]) == (old_links.get(key,{}).get("listed_on"),old_links.get(key,{}).get("pdf_url"))
    assert json.loads((old / "dataset.json").read_text())["source_links"] == str(old / "source-links.parquet")
    (text_dir / "current.json").write_text(json.dumps(pointer | {"release_id": "0"*64}))
    with pytest.raises(ValueError, match="same immutable release"):
        release.update(root, origin=origin)
    def unexpected(*args):
        raise AssertionError("Pinned replay reopened upstream data")
    monkeypatch.setattr(release, "open_object", unexpected)
    assert release.update(root, origin=origin, saved=work / "pin.json") == old


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("citation_input", ["match", "changed_page_map", "changed_body_with_old_digest"])
def test_reviewed_hearing_editions(tmp_path, monkeypatch, merged, citation_input):
    html_key, alias = hearing_editions.HTML_KEYS
    pdf_key = hearing_editions.PDF_KEY
    html_body, pdf_body = map(bytes.fromhex, [hearing_editions.HTML_BODY, hearing_editions.PDF_BODY])
    unrelated_key, unresolved_key = "912385d77f54eb8a", "0011223344556677"
    base = dict(title="Legislative Hearing on H.R. 198 and Draft Legislation",
                filename="transcript", hidden=False, saved_suffix=".gz",
                document_date=date(2011, 7, 25), document_date_status="accepted", congress=112,
                chambers=["house"], committee_keys=["hsvr00"], document_kind=["published-hearing"],
                document_family=["transcript"], src_start=0, src_len=0)

    def doc(key, digest, format, package_id=None):
        return base | dict(link_key=bytes.fromhex(key), saved_body=digest, format=format, package_id=package_id)

    docs = [
        doc(html_key, html_body, "html"),
        doc(pdf_key, pdf_body, "pdf", hearing_editions.PACKAGE_ID),
        doc(unrelated_key, b"z" * 32, "pdf", "CHRG-112hhrg67184"),
        doc(unresolved_key, html_body, "html"),
    ]
    if not merged:
        docs.append(doc(alias, html_body, "html"))
    links = [dict(link_key=item["link_key"], list_row=i) for i, item in enumerate(docs)]
    if merged:
        links.append(dict(link_key=bytes.fromhex(alias), list_row=0))
    pq.write_table(pa.Table.from_pylist(docs), tmp_path / "detail.parquet")
    pq.write_table(pa.Table.from_pylist(links), tmp_path / "links.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(ordinal=0, url="https://example.gov/unused", listed_on="https://example.gov/",
             link_text="archive", member_path="entry.htm", is_saved=True)
    ]), tmp_path / "sources.parquet")
    html_text, pdf_text = "committee testimony", "printed testimony"
    html_text_sha, pdf_text_sha = (sha256(text.encode()).digest() for text in (html_text, pdf_text))
    monkeypatch.setattr(hearing_editions, "HISTORICAL_CITATIONS", {
        html_key: (html_text_sha.hex(), sha256(b"0").hexdigest()),
        pdf_key: (pdf_text_sha.hex(), sha256(b"0,8").hexdigest()),
    })
    html_pages, pdf_pages = [0], [0, 8]
    if citation_input == "changed_page_map":
        html_pages, pdf_pages = None, [0, 9]
    if citation_input == "changed_body_with_old_digest":
        html_text += " changed"
        pdf_text += " changed"
    unrelated_text = "other hearing testimony"
    pq.write_table(pa.Table.from_pylist([
        dict(saved_body=html_body, text=html_text, page_offsets=html_pages, text_sha256=html_text_sha),
        dict(saved_body=pdf_body, text=pdf_text, page_offsets=pdf_pages, text_sha256=pdf_text_sha),
        dict(saved_body=b"z" * 32, text=unrelated_text, page_offsets=[0],
             text_sha256=sha256(unrelated_text.encode()).digest()),
    ]), tmp_path / "body_text.parquet")

    pin = {"release_id": "a" * 64, "text": {"sha256": "b" * 64}}
    monkeypatch.setattr(release, "resolve", lambda *args, **kwargs: pin)
    monkeypatch.setattr(release, "source_files", lambda *args: lambda name: (
        str(tmp_path / name) if (tmp_path / name).exists() else None))
    work = release.update(tmp_path / "search", include_hearing_editions=True)
    assert work.parent.parent.name == "search-v4"
    config = json.loads((work / "dataset.json").read_text())
    assert hearing_editions.FIELDS.items() <= config["fields"].items()
    assert release.update(tmp_path / "search", include_hearing_editions=True) == work

    rows = {row["member_key"]: row for row in pq.read_table(work / "prepared").to_pylist()}
    assert len(rows) == len(docs)
    pdf, html = rows[pdf_key], rows[html_key]
    assert pdf["result_group"] == html["result_group"] == hearing_editions.RESULT_GROUP
    assert pdf["edition_id"] != html["edition_id"]
    assert (pdf["edition_label"], html["edition_label"]) == ("GovInfo PDF", "Committee HTML")
    assert pdf["source_url"] == pdf["pdf_url"] == hearing_editions.PDF_URL
    assert html["source_url"] == hearing_editions.ARCHIVE_RECORD + html_key
    assert (pdf["body"], pdf["page_offsets"]) == (pdf_text, pdf_pages)
    assert (html["body"], html["page_offsets"]) == (html_text, html_pages)
    expected_versions = [hearing_editions.HISTORICAL_VERSION] if citation_input == "match" else None
    assert pdf["citation_versions"] == html["citation_versions"] == expected_versions
    assert html["record_aliases"] == ([alias] if merged else [])
    assert (alias in rows) is not merged
    if not merged:
        assert rows[alias]["edition_id"] == html["edition_id"]
        assert rows[alias]["source_url"] == hearing_editions.ARCHIVE_RECORD + alias
        assert rows[alias]["record_aliases"] == []
        assert rows[alias]["citation_versions"] is None
    for key in (unrelated_key, unresolved_key):
        assert rows[key]["body"]
        assert all(rows[key][role] is None for role in hearing_editions.FIELDS)

    legacy = release.update(tmp_path / "search")
    assert legacy.parent.parent.name == "search-v3"
    assert not hearing_editions.FIELDS.keys() & pq.read_table(legacy / "prepared").schema.names


def test_document_filter_help_covers_classification_families():
    from house_naming import document_families

    vocabulary = release.filter_vocabulary({})
    labels, help_text = vocabulary["facet_labels"], vocabulary["facet_help"]
    assert set(document_families(labels["document_kind"])) <= set(labels["document_family"])
    for field in ("document_family", "document_kind"):
        assert labels[field].keys() == help_text[field]["values"].keys()
        assert all(value.strip() for value in help_text[field]["values"].values())
    assert labels["document_kind"]["crs-report"] == "CRS Report"
    assert help_text["document_family"]["values"]["statement"] != help_text["document_kind"]["values"]["statement"]


def test_write_input_pin_records_only_the_matching_staged_pair(tmp_path, monkeypatch):
    current, staged, digest = "a" * 64, "b" * 64, "c" * 64
    text = {"release_id": staged, "sha256": digest, "key": f"derived/body_text/{digest}.parquet"}
    objects = {
        "viewer-publications/manifest.json": {"release_id": current},
        release.STAGED_ARCHIVE_KEY: {"release_id": staged, "previous_release_id": current},
        release.STAGED_TEXT_KEY: text,
    }
    monkeypatch.setattr(release, "fetch_optional_json", lambda _origin, key: objects.get(key))
    path = tmp_path / "pin.json"
    monkeypatch.setattr(release.sys, "argv", [
        "spicyengine_release", "--prefer-staged", "--release-id", staged, "--write-input-pin", str(path)
    ])
    release.main()
    assert json.loads(path.read_text()) == {"release_id": staged, "text": text}
    assert list(tmp_path.iterdir()) == [path]

    monkeypatch.setitem(objects, release.STAGED_TEXT_KEY, text | {"release_id": current})
    with pytest.raises(ValueError, match="same immutable release"):
        release.main()
    assert json.loads(path.read_text())["release_id"] == staged


def test_transfer_resumes_a_pinned_partial(tmp_path, monkeypatch):
    from io import BytesIO

    payload = b"complete congressional export"
    target = tmp_path / "body.parquet"
    target.with_suffix(".part").write_bytes(payload[:8])
    offsets = []

    class Remainder(BytesIO):
        status = 206
        headers = {"Content-Range": f"bytes 8-{len(payload)-1}/{len(payload)}"}

    def resume(origin, key, offset):
        offsets.append(offset)
        return Remainder(payload[offset:])

    monkeypatch.setattr(release, "open_object", resume)
    release.download("unused", "object", target, sha256(payload).hexdigest(), len(payload))
    assert offsets == [8] and target.read_bytes() == payload


def test_staged_resolution_prefers_active_staged_and_rejects_mismatch(tmp_path):
    origin_root = tmp_path / "origin"
    archive = origin_root / "viewer-publications"
    text_dir = origin_root / "derived" / "body_text"
    archive.mkdir(parents=True)
    text_dir.mkdir(parents=True)

    r_old = "a" * 64
    r_new = "b" * 64
    sha_old = "1" * 64
    sha_new = "2" * 64
    (archive / "manifest.json").write_text(json.dumps({"release_id": r_old}))
    (text_dir / "current.json").write_text(json.dumps({
        "release_id": r_old, "sha256": sha_old, "key": f"derived/body_text/{sha_old}.parquet",
    }))

    origin = origin_root.as_uri()
    # Without staged files, prefer_staged falls back cleanly to live pointers.
    assert release.resolve(origin, prefer_staged=True)["release_id"] == r_old

    # Once staged archive points to r_new without staged body_text yet, prefer_staged refuses (keeps old live online).
    (archive / "staged.json").write_text(json.dumps({"release_id": r_new, "previous_release_id": r_old}))
    with pytest.raises(ValueError, match="same immutable release"):
        release.resolve(origin, prefer_staged=True)

    # Matching staged pointers resolve r_new while default resolve() still resolves r_old.
    (text_dir / "staged.json").write_text(json.dumps({
        "release_id": r_new, "sha256": sha_new, "key": f"derived/body_text/{sha_new}.parquet",
    }))
    assert release.resolve(origin)["release_id"] == r_old
    assert release.resolve(origin, staged=True)["release_id"] == r_new
    assert release.resolve(origin, prefer_staged=True)["release_id"] == r_new
    assert release.resolve(origin, prefer_staged=True, expected_release_id=r_new)["release_id"] == r_new
    with pytest.raises(ValueError, match="differs from expected"):
        release.resolve(origin, prefer_staged=True, expected_release_id=r_old)

    # A stale staged pointer whose previous_release_id no longer matches live falls back to live.
    (archive / "manifest.json").write_text(json.dumps({"release_id": "c" * 64}))
    (text_dir / "current.json").write_text(json.dumps({
        "release_id": "c" * 64, "sha256": sha_new, "key": f"derived/body_text/{sha_new}.parquet",
    }))
    assert release.resolve(origin, prefer_staged=True)["release_id"] == "c" * 64


def test_listed_on_normalization_zip_exclusion_and_title_fallbacks(tmp_path):
    archive = tmp_path / "origin" / "viewer-publications"
    stage = archive / "releases" / "staging"
    stage.mkdir(parents=True)
    text_dir = tmp_path / "origin" / "derived" / "body_text"
    text_dir.mkdir(parents=True)
    body_key = bytes.fromhex("cd" * 32)
    base = dict(saved_body=body_key, hidden=False, saved_suffix=".gz", title=None, filename="doc.pdf",
                package_id=None, format="pdf", document_date=date(2026, 11, 20), document_date_status="accepted",
                congress=115, chambers=["house"], committee_keys=["hshm00"], document_kind=["committee-transcript"],
                document_family=["transcript"])

    sources_rows = []
    docs = []

    def add_doc(key, doc_overrides, src_rows):
        start = len(sources_rows)
        for ordinal, row in enumerate(src_rows):
            sources_rows.append(dict(ordinal=ordinal, member_path=None, is_saved=True, link_text="", listed_on=None) | row)
        docs.append(base | {"link_key": key, "src_start": start, "src_len": len(src_rows)} | doc_overrides)

    # 1. Card #9: api.congress.gov committee-meeting JSON URL -> deterministic human event URL
    add_doc(b"card0009", {"filename": "HHRG-115-HM11-Transcript-20180109.pdf"}, [
        dict(url="https://www.congress.gov/115/meeting/house/106754/documents/HHRG-115-HM11-Transcript-20180109.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/115/house/106754?format=json"),
    ])
    # 2. English ordinal suffixes for congress numbers (101st, 102nd, 103rd, 112th)
    add_doc(b"ord101st", {"filename": "s101.pdf"}, [
        dict(url="https://www.congress.gov/101/meeting/senate/99999/documents/s101.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/101/senate/99999?format=json"),
    ])
    add_doc(b"ord102nd", {"filename": "h102.pdf"}, [
        dict(url="https://www.congress.gov/102/meeting/house/88888/documents/h102.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/102/house/88888"),
    ])
    add_doc(b"ord103rd", {"filename": "h103.pdf"}, [
        dict(url="https://www.congress.gov/103/meeting/house/77777/documents/h103.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/103/house/77777?format=json"),
    ])
    add_doc(b"ord112th", {"filename": "h112.pdf"}, [
        dict(url="https://www.congress.gov/112/meeting/house/100033/documents/h112.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/112/house/100033?format=json"),
    ])
    # 3. Card #19: ordinal=0 is api.govinfo.gov/packages/.../mods, ordinal=1 is human GovInfo details URL
    add_doc(b"card0019", {"title": "EXAMINING TRADE ENFORCEMENT", "filename": "CHRG-118shrg64101.pdf",
                          "package_id": "CHRG-118shrg64101", "congress": 118}, [
        dict(url="https://www.govinfo.gov/content/pkg/CHRG-118shrg64101/pdf/CHRG-118shrg64101.pdf",
             listed_on="https://api.govinfo.gov/packages/CHRG-118shrg64101/mods"),
        dict(url="https://www.govinfo.gov/content/pkg/CHRG-118shrg64101.zip",
             listed_on="https://www.govinfo.gov/app/details/CHRG-118shrg64101",
             link_text="ZIP", member_path="CHRG-118shrg64101/html/CHRG-118shrg64101.htm"),
    ])
    # 4. Native higher-ordinal committee web page beats ordinal-0 api.congress.gov URL
    add_doc(b"humanalt", {"filename": "stmt.pdf"}, [
        dict(url="https://www.congress.gov/115/meeting/house/106754/documents/stmt.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/115/house/106754?format=json"),
        dict(url="https://agriculture.house.gov/uploadedfiles/stmt.pdf",
             listed_on="https://agriculture.house.gov/calendar/eventsingle.aspx?EventID=2403", is_saved=False),
    ])
    # 5. GovInfo API mods and metadata mods.xml with no human sibling -> deterministic GovInfo details URL
    add_doc(b"govimods", {"title": "Committee Report", "filename": "CRPT-108hrpt155.pdf", "package_id": "CRPT-108hrpt155"}, [
        dict(url="https://www.govinfo.gov/content/pkg/CRPT-108hrpt155/pdf/CRPT-108hrpt155.pdf",
             listed_on="https://api.govinfo.gov/packages/CRPT-108hrpt155/mods"),
    ])
    add_doc(b"modsxml0", {"title": "Senate Hearing", "filename": "CHRG-118shrg57030.pdf", "package_id": "CHRG-118shrg57030"}, [
        dict(url="https://www.govinfo.gov/content/pkg/CHRG-118shrg57030/pdf/CHRG-118shrg57030.pdf",
             listed_on="https://www.govinfo.gov/metadata/pkg/CHRG-118shrg57030/mods.xml"),
    ])
    # 6. Congress.gov hearing API: maps via package_id when present, suppressed when package_id is NULL
    add_doc(b"hrgapipk", {"title": "House Hearing", "filename": "CHRG-114hhrg20543.pdf", "package_id": "CHRG-114hhrg20543"}, [
        dict(url="https://congress.gov/114/chrg/CHRG-114hhrg20543/CHRG-114hhrg20543.pdf",
             listed_on="https://api.congress.gov/v3/hearing/114/house/20543?format=json"),
    ])
    add_doc(b"hrgapino", {"filename": "CHRG-117hhrg44535-add10.htm", "format": "html"}, [
        dict(url="https://www.congress.gov/117/chrg/CHRG-117hhrg44535-add10/generated/CHRG-117hhrg44535-add10.htm",
             listed_on="https://api.congress.gov/v3/hearing/117/house/10?format=json"),
    ])
    # 7. Unmappable machine URLs (nochamber, /wp-json/, self-linking summary API) -> suppressed to None
    add_doc(b"nochambr", {"filename": "HHRG-114-HM09-20151117-SD001.pdf"}, [
        dict(url="https://www.congress.gov/114/meeting/house/104064/documents/HHRG-114-HM09-20151117-SD001.pdf",
             listed_on="https://api.congress.gov/v3/committee-meeting/114/nochamber/104064?format=json"),
    ])
    add_doc(b"wpjson00", {"filename": "commerce-testimony.pdf"}, [
        dict(url="https://www.commerce.senate.gov/services/files/testimony.pdf",
             listed_on="https://www.commerce.senate.gov/wp-json/wp/v2/meeting/43032"),
    ])
    add_doc(b"selflink", {"title": "Details Page", "filename": "CHRG-118shrg64101.htm", "package_id": "CHRG-118shrg64101"}, [
        dict(url="https://www.govinfo.gov/app/details/CHRG-118shrg64101",
             listed_on="https://api.govinfo.gov/packages/CHRG-118shrg64101/summary"),
    ])
    # 8. Orphaned raw .zip container (CHRG-106hhrg69534.zip) excluded while titled sibling PDF & extracted zip member stay
    add_doc(b"ziporphn", {"format": "zip", "filename": "CHRG-106hhrg69534.zip", "congress": 106, "saved_body": None}, [
        dict(url="https://www.govinfo.gov/content/pkg/CHRG-106hhrg69534.zip",
             listed_on="https://www.govinfo.gov/app/details/CHRG-106hhrg69534", link_text="ZIP"),
    ])
    add_doc(b"zipsib00", {"title": "GAO ASSESSMENT OF HAITI", "filename": "CHRG-106hhrg69534.pdf",
                          "package_id": "CHRG-106hhrg69534", "congress": 106}, [
        dict(url="https://www.govinfo.gov/content/pkg/CHRG-106hhrg69534/pdf/CHRG-106hhrg69534.pdf"),
    ])
    add_doc(b"zipmembr", {"title": "IMPROVING SECURITY", "filename": "CHRG-107hhrg82954.pdf",
                          "package_id": "CHRG-107hhrg82954", "congress": 107}, [
        dict(url="https://www.govinfo.gov/content/pkg/CHRG-107hhrg82954.zip",
             listed_on="https://www.govinfo.gov/app/details/CHRG-107hhrg82954",
             link_text="ZIP", member_path="CHRG-107hhrg82954/pdf/CHRG-107hhrg82954.pdf"),
    ])
    # 9. Untitled title fallback priority: meeting_ref_title > usable link_text > filename (generic link words skipped)
    add_doc(b"mreftitl", {"filename": "HHRG-113-AP19-20130418-SD001.pdf"}, [
        dict(url="https://docs.house.gov/meetings/AP/AP19/20130418/100700/HHRG-113-AP19-20130418-SD001.pdf",
             link_text="Download Testimony"),
    ])
    add_doc(b"goodltxt", {"filename": "01-15-25_hearing_memo.pdf"}, [
        dict(url="https://committee.house.gov/files/01-15-25_hearing_memo.pdf",
             link_text="Rural Broadband Oversight Memorandum"),
    ])
    add_doc(b"badltxt0", {"filename": "01-15-25_rcs_opening_statement.pdf"}, [
        dict(url="https://committee.house.gov/files/01-15-25_rcs_opening_statement.pdf",
             link_text="please click here"),
    ])
    add_doc(b"lbltxt00", {"filename": "041415_HoltzEakin_Testimony.pdf"}, [
        dict(url="https://committee.house.gov/files/041415_HoltzEakin_Testimony.pdf",
             link_text="Witness Testimony"),
    ])
    add_doc(b"archwins", {"title": "Authoritative Archive Title", "filename": "override.pdf"}, [
        dict(url="https://docs.house.gov/meetings/AP/AP19/20130418/100700/HHRG-113-AP19-20130418-SD001.pdf",
             link_text="Secondary Link Text"),
    ])

    pq.write_table(pa.Table.from_pylist(docs), stage / "detail.parquet")
    pq.write_table(pa.Table.from_pylist(sources_rows), stage / "sources.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(event_id=100700, document_references=[
            dict(ordinal=0, url="https://docs.house.gov/meetings/AP/AP19/20130418/100700/HHRG-113-AP19-20130418-SD001.pdf",
                 name="  Opening Statement of Chairman Hal Rogers  ", description=None),
            dict(ordinal=1, url="https://committee.house.gov/files/041415_HoltzEakin_Testimony.pdf",
                 name="Witness Testimony", description=None),
        ]),
    ]), stage / "meetings.parquet")

    files = []
    for f in sorted(stage.glob("*.parquet")):
        raw = f.read_bytes()
        files.append(dict(name=f.name, sha256=sha256(raw).hexdigest(), size=len(raw), rows=pq.read_metadata(f).num_rows))
    release_id = release_identity(1, files)
    (stage / "manifest.json").write_text(json.dumps(dict(schema_version=1, files=files, release_id=release_id)))
    stage.rename(stage.with_name(release_id))
    (archive / "manifest.json").write_text(json.dumps({"release_id": release_id}))

    body = text_dir / "body.parquet"
    pq.write_table(pa.Table.from_pylist([dict(saved_body=body_key, text="evidence", page_offsets=[0], text_sha256=b"Y" * 32)]), body)
    digest = sha256(body.read_bytes()).hexdigest()
    detail_entry = next(f for f in files if f["name"] == "detail.parquet")
    pointer = dict(release_id=release_id, sha256=digest, bytes=body.stat().st_size,
                   key=f"derived/body_text/{digest}.parquet", detail={k: detail_entry[k] for k in ("sha256", "size")})
    body.rename(text_dir / f"{digest}.parquet")
    (text_dir / "current.json").write_text(json.dumps(pointer))

    work = release.update(tmp_path / "local", origin=(tmp_path / "origin").as_uri())
    assert work.parent.parent.name == "search-v3"
    rows = {r["member_key"]: r for r in pq.read_table(work / "prepared").to_pylist()}

    assert b"ziporphn".hex() not in rows
    assert b"zipsib00".hex() in rows and rows[b"zipsib00".hex()]["title"] == "GAO ASSESSMENT OF HAITI"
    assert b"zipmembr".hex() in rows and rows[b"zipmembr".hex()]["title"] == "IMPROVING SECURITY"

    assert rows[b"card0009".hex()]["listed_on"] == "https://www.congress.gov/event/115th-congress/house-event/106754"
    assert rows[b"ord101st".hex()]["listed_on"] == "https://www.congress.gov/event/101st-congress/senate-event/99999"
    assert rows[b"ord102nd".hex()]["listed_on"] == "https://www.congress.gov/event/102nd-congress/house-event/88888"
    assert rows[b"ord103rd".hex()]["listed_on"] == "https://www.congress.gov/event/103rd-congress/house-event/77777"
    assert rows[b"ord112th".hex()]["listed_on"] == "https://www.congress.gov/event/112th-congress/house-event/100033"
    assert rows[b"card0019".hex()]["listed_on"] == "https://www.govinfo.gov/app/details/CHRG-118shrg64101"
    assert rows[b"humanalt".hex()]["listed_on"] == "https://agriculture.house.gov/calendar/eventsingle.aspx?EventID=2403"
    assert rows[b"govimods".hex()]["listed_on"] == "https://www.govinfo.gov/app/details/CRPT-108hrpt155"
    assert rows[b"modsxml0".hex()]["listed_on"] == "https://www.govinfo.gov/app/details/CHRG-118shrg57030"
    assert rows[b"hrgapipk".hex()]["listed_on"] == "https://www.govinfo.gov/app/details/CHRG-114hhrg20543"
    assert rows[b"hrgapino".hex()]["listed_on"] is None
    assert rows[b"nochambr".hex()]["listed_on"] is None
    assert rows[b"wpjson00".hex()]["listed_on"] is None
    assert rows[b"selflink".hex()]["listed_on"] is None

    assert rows[b"mreftitl".hex()]["title"] == "Opening Statement of Chairman Hal Rogers"
    assert rows[b"goodltxt".hex()]["title"] == "Rural Broadband Oversight Memorandum"
    assert rows[b"badltxt0".hex()]["title"] == "01-15-25_rcs_opening_statement.pdf"
    assert rows[b"lbltxt00".hex()]["title"] == "041415_HoltzEakin_Testimony.pdf"
    assert rows[b"archwins".hex()]["title"] == "Authoritative Archive Title"
    assert not list((work / "downloads").glob("*.parquet"))


def _make_minimal_origin(tmp_path, *, title="Housing report"):
    archive = tmp_path / "origin" / "viewer-publications"
    stage = archive / "releases" / "staging"
    stage.mkdir(parents=True)
    text_dir = tmp_path / "origin" / "derived" / "body_text"
    text_dir.mkdir(parents=True)
    body_key = bytes.fromhex("ef" * 32)
    doc = dict(link_key=b"12345678", saved_body=body_key, hidden=False, saved_suffix=".gz",
               title=title, filename="report.pdf", package_id="HR-1", format="pdf",
               document_date=date(2026, 11, 20), document_date_status="accepted", congress=119, chambers=["house"],
               committee_keys=[], document_kind=["report"], document_family=["legislative"],
               src_start=0, src_len=1)
    detail = pa.Table.from_pylist([doc])
    detail = detail.set_column(detail.schema.get_field_index("committee_keys"), "committee_keys",
                               pa.array([doc["committee_keys"]], type=pa.list_(pa.string())))
    pq.write_table(detail, stage / "detail.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(ordinal=0, url="https://example.gov/a.pdf", listed_on="https://example.gov/hearing",
             link_text="Report", member_path=None, is_saved=True),
    ]), stage / "sources.parquet")
    files = []
    for f in sorted(stage.glob("*.parquet")):
        raw = f.read_bytes()
        files.append(dict(name=f.name, sha256=sha256(raw).hexdigest(), size=len(raw), rows=pq.read_metadata(f).num_rows))
    release_id = release_identity(1, files)
    (stage / "manifest.json").write_text(json.dumps(dict(schema_version=1, files=files, release_id=release_id)))
    stage.rename(stage.with_name(release_id))
    (archive / "manifest.json").write_text(json.dumps({"release_id": release_id}))
    body = text_dir / "body.parquet"
    pq.write_table(pa.Table.from_pylist([dict(saved_body=body_key, text="housing evidence", page_offsets=[0],
                                              text_sha256=b"Z" * 32)]), body)
    digest = sha256(body.read_bytes()).hexdigest()
    detail_entry = next(f for f in files if f["name"] == "detail.parquet")
    pointer = dict(release_id=release_id, sha256=digest, bytes=body.stat().st_size,
                   key=f"derived/body_text/{digest}.parquet", detail={k: detail_entry[k] for k in ("sha256", "size")})
    body.rename(text_dir / f"{digest}.parquet")
    (text_dir / "current.json").write_text(json.dumps(pointer))
    return (tmp_path / "origin").as_uri(), release_id


def test_passage_drop_guard_blocks_bare_publish_and_supports_override_and_attach(tmp_path, monkeypatch):
    import subprocess
    import sys

    origin, release_id = _make_minimal_origin(tmp_path)
    root = tmp_path / "local"
    prepared = release.update(root, origin=origin)
    definition = json.loads((prepared / "dataset.json").read_text())
    other_release = "0" * 64
    new_revision = "a" * 64
    live_passages = {
        "release_id": other_release,
        "config_version": "b" * 64,
        "model": "BAAI/bge-small-en-v1.5",
        "dimensions": 384,
        "passages": 1000,
        "documents": 1,
        "parquet": "/srv/spicyengine/input/passages/old/*.parquet",
    }

    calls = []
    status_state = {}

    def fake_run(args, **kwargs):
        calls.append(list(args))
        cmd = args[1]
        if cmd == "status":
            return subprocess.CompletedProcess(
                args, status_state.get("rc", 0),
                stdout=status_state.get("stdout", ""),
                stderr=status_state.get("stderr", ""),
            )
        if cmd == "publish":
            return subprocess.CompletedProcess(
                args, 0,
                stdout=json.dumps({"operation": "installed", "revision": new_revision, "records": 1}),
                stderr="",
            )
        if cmd == "attach-passages":
            return subprocess.CompletedProcess(args, 0, stdout="{}", stderr="")
        raise AssertionError(f"Unexpected engine command: {args}")

    monkeypatch.setattr(release.subprocess, "run", fake_run)

    # 1. Refuses bare publish when live SpicyEngine has attached passages on a different release.
    status_state.update(rc=0, stderr="", stdout=json.dumps({
        "revision": "b" * 64,
        "dataset": definition | {"release_id": other_release, "input": {"parquet": "/srv/other/serving/*.parquet"}},
        "passages": live_passages,
        "records": 1,
    }))
    with pytest.raises(RuntimeError, match="Refusing to publish .* without passages"):
        release.update(root, origin=origin, engine="/bin/fake-spicyengine")
    assert [c[1] for c in calls] == ["status"]

    # 2. Fails closed on unexpected status errors (e.g. missing DB password or unreachable daemon).
    calls.clear()
    status_state.update(rc=1, stdout="", stderr="Set SPICYENGINE_DATABASE_PASSWORD before using the local database")
    with pytest.raises(RuntimeError, match="Unable to inspect live SpicyEngine status"):
        release.update(root, origin=origin, engine="/bin/fake-spicyengine")
    assert [c[1] for c in calls] == ["status"]

    # 3. Allows initial publish when no dataset is published yet.
    calls.clear()
    status_state.update(rc=1, stdout="", stderr="Publish a dataset before searching")
    release.update(root, origin=origin, engine="/bin/fake-spicyengine")
    assert [c[1] for c in calls] == ["status", "publish"]

    # 4. Allows bare publish when live passages stay intact (identical dataset or compatible facet metadata only).
    calls.clear()
    status_state.update(rc=0, stderr="", stdout=json.dumps({
        "revision": "b" * 64,
        "dataset": definition | {"facet_labels": {"chambers": {"house": "Old Label"}}},
        "passages": live_passages | {"release_id": release_id},
        "records": 1,
    }))
    release.update(root, origin=origin, engine="/bin/fake-spicyengine")
    assert [c[1] for c in calls] == ["status", "publish"]

    # 5. Allows bare publish with explicit --allow-drop-passages override (skips status guard).
    calls.clear()
    status_state.update(rc=0, stderr="", stdout=json.dumps({
        "revision": "b" * 64,
        "dataset": definition | {"release_id": other_release},
        "passages": live_passages,
        "records": 1,
    }))
    release.update(root, origin=origin, engine="/bin/fake-spicyengine", allow_drop_passages=True)
    assert [c[1] for c in calls] == ["publish"]

    # 6. Rejects mismatched passages manifest BEFORE calling publish.
    calls.clear()
    bad_manifest = tmp_path / "bad-passages.json"
    bad_manifest.write_text(json.dumps(live_passages))
    with pytest.raises(ValueError, match="differs from target release"):
        release.update(root, origin=origin, engine="/bin/fake-spicyengine", passages_manifest=bad_manifest)
    assert calls == []

    bad_docs = tmp_path / "bad-docs-passages.json"
    bad_docs.write_text(json.dumps(live_passages | {"release_id": release_id, "documents": 99}))
    with pytest.raises(ValueError, match="differs from prepared rows"):
        release.update(root, origin=origin, engine="/bin/fake-spicyengine", passages_manifest=bad_docs)
    assert calls == []

    # 7. Valid passages manifest publishes, stamps config_version with the new revision, and runs attach-passages.
    calls.clear()
    good_manifest = tmp_path / "good-passages.json"
    good_manifest.write_text(json.dumps({
        "release_id": release_id,
        "model": "BAAI/bge-small-en-v1.5",
        "dimensions": 384,
        "passages": 12,
        "documents": 1,
        "parquet": "/srv/spicyengine/input/passages/new/*.parquet",
        "keyword_parquet": "/srv/spicyengine/input/passages/new-kw/*.parquet",
    }))
    work = release.update(root, origin=origin, engine="/bin/fake-spicyengine", passages_manifest=good_manifest)
    assert [c[1] for c in calls] == ["status", "publish", "attach-passages"]
    stamped_path = work / "passages-attach.json"
    assert calls[-1][2] == str(stamped_path)
    stamped = json.loads(stamped_path.read_text())
    assert stamped["config_version"] == new_revision
    assert stamped["release_id"] == release_id
    assert stamped["keyword_parquet"] == "/srv/spicyengine/input/passages/new-kw/*.parquet"

    # 8. CLI parses --allow-drop-passages and --passages-manifest and passes them through to update().
    recorded = {}

    def fake_update(root_arg, **kwargs):
        recorded["root"] = root_arg
        recorded.update(kwargs)
        return work

    monkeypatch.setattr(release, "update", fake_update)
    monkeypatch.setattr(
        sys, "argv",
        ["spicyengine_release", "--root", str(root), "--engine", "/bin/fake-spicyengine",
         "--allow-drop-passages", "--passages-manifest", str(good_manifest)],
    )
    release.main()
    assert recorded["allow_drop_passages"] is True
    assert recorded["passages_manifest"] == good_manifest


def test_keyword_passages_are_built_before_publish_and_never_silently_dropped(tmp_path, monkeypatch):
    import subprocess

    origin, release_id = _make_minimal_origin(tmp_path)
    root = tmp_path / "local"
    key = b"12345678".hex()
    serving = tmp_path / "embeddings" / "serving"
    serving.mkdir(parents=True)
    body_sha = (b"Z" * 32).hex()
    pq.write_table(pa.Table.from_pylist([
        dict(source_id="archive-documents", member_key=key, source_field="body", text_sha256=body_sha,
             char_start=0, char_end=7, excerpt="housing", page=1, page_at=0, vector=[0.5, 0.5]),
        dict(source_id="archive-documents", member_key=key, source_field="title", text_sha256=None,
             char_start=0, char_end=7, excerpt="Housing", page=None, page_at=None, vector=[0.5, 0.5]),
    ]), serving / "archive-00.parquet")
    vectors = tmp_path / "vectors-only.json"
    vectors.write_text(json.dumps(dict(release_id=release_id, model="google/embeddinggemma-2", dimensions=2,
                                       passages=2, documents=1, parquet=str(serving / "*.parquet"))))
    live_keywords = "/srv/spicyengine/input/embeddings/older/keywords/*.parquet"
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[1] == "status":
            return subprocess.CompletedProcess(args, 0, stderr="", stdout=json.dumps({
                "revision": "b" * 64, "dataset": {"release_id": "0" * 64},
                "passages": {"release_id": "0" * 64, "keyword_parquet": live_keywords, "passages": 9}}))
        if args[1] == "publish":
            return subprocess.CompletedProcess(args, 0, stderr="", stdout=json.dumps({"revision": "a" * 64}))
        return subprocess.CompletedProcess(args, 0, stdout="{}", stderr="")

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    engine = "/bin/fake-spicyengine"

    # A vector-only manifest would silently drop live keyword ranking.
    with pytest.raises(RuntimeError, match="Refusing to attach vector-only passages"):
        release.update(root, origin=origin, engine=engine, passages_manifest=vectors)
    assert [c[1] for c in calls] == ["status"]
    with pytest.raises(ValueError, match="requires --passages-manifest"):
        release.update(root, origin=origin, engine=engine, ensure_keywords=True)

    # The explicit override attaches vectors only.
    calls.clear()
    work = release.update(root, origin=origin, engine=engine, passages_manifest=vectors,
                          allow_drop_passage_keywords=True)
    assert [c[1] for c in calls] == ["status", "publish", "attach-passages"]
    assert "keyword_parquet" not in json.loads((work / "passages-attach.json").read_text())

    # --ensure-keywords builds and verifies keywords/ before publishing, then attaches them.
    calls.clear()
    work = release.update(root, origin=origin, engine=engine, passages_manifest=vectors, ensure_keywords=True)
    assert [c[1] for c in calls] == ["status", "publish", "attach-passages"]
    keywords_dir = tmp_path / "embeddings" / "keywords"
    stamped = json.loads((work / "passages-attach.json").read_text())
    assert stamped["keyword_parquet"] == str(keywords_dir / "*.parquet") and stamped["config_version"] == "a" * 64
    built = json.loads((keywords_dir / "manifest.json").read_text())
    assert built["release_id"] == release_id and built["passages"] == 2 and built["documents"] == 1
    rows = pq.read_table(sorted(keywords_dir.glob("*.parquet"))).to_pylist()
    assert sorted(r["text"] for r in rows) == ["Housing", "housing"]

    # A failed keyword build stops before publish, so live passages stay attached.
    calls.clear()
    broken = tmp_path / "embeddings2" / "serving"
    broken.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist([
        dict(source_id="archive-documents", member_key=key, source_field="body", text_sha256=body_sha,
             char_start=0, char_end=7, excerpt="nowhere", page=1, page_at=0, vector=[0.5, 0.5])]),
        broken / "archive-00.parquet")
    bad = tmp_path / "bad-keywords.json"
    bad.write_text(json.dumps(json.loads(vectors.read_text()) | {"passages": 1, "parquet": str(broken / "*.parquet")}))
    with pytest.raises(ValueError, match="Excerpt is not a verbatim part"):
        release.update(root, origin=origin, engine=engine, passages_manifest=bad, ensure_keywords=True,
                       previous_keywords=keywords_dir)
    assert calls == [] and not (tmp_path / "embeddings2" / "keywords").exists()

    recorded = {}
    monkeypatch.setattr(release, "update", lambda root_arg, **kwargs: recorded.update(kwargs) or work)
    monkeypatch.setattr("sys.argv", ["spicyengine_release", "--root", str(root), "--engine", engine,
                                     "--passages-manifest", str(vectors), "--ensure-keywords",
                                     "--previous-keywords", str(keywords_dir), "--allow-drop-passage-keywords"])
    release.main()
    assert recorded["ensure_keywords"] is True and recorded["previous_keywords"] == keywords_dir
    assert recorded["allow_drop_passage_keywords"] is True


def test_unified_passages_layout_validation_guard_and_post_attach_swap(tmp_path, monkeypatch, capsys):
    import subprocess

    origin, release_id = _make_minimal_origin(tmp_path)
    root = tmp_path / "local"
    key = b"12345678".hex()
    serving = tmp_path / "embeddings" / "serving"
    serving.mkdir(parents=True)
    body_sha = (b"Z" * 32).hex()
    pq.write_table(pa.Table.from_pylist([
        dict(source_id="archive-documents", member_key=key, source_field="body", text_sha256=body_sha,
             char_start=0, char_end=7, excerpt="housing", page=1, page_at=0, vector=[0.5, 0.25]),
        dict(source_id="archive-documents", member_key=key, source_field="title", text_sha256=None,
             char_start=0, char_end=7, excerpt="Housing", page=None, page_at=None, vector=[0.25, 0.5]),
    ]), serving / "archive-00.parquet")

    base_manifest = dict(release_id=release_id, model="google/embeddinggemma-2", dimensions=2,
                         passages=2, documents=1, parquet=str(serving / "*.parquet"))
    vectors = tmp_path / "vectors.json"
    vectors.write_text(json.dumps(base_manifest))

    # Manifest layout validation matches SpicyEngine passages.py contract.
    bad_layout = tmp_path / "bad-layout.json"
    bad_layout.write_text(json.dumps(base_manifest | {"layout": "bogus"}))
    with pytest.raises(ValueError, match="must be 'dual' or 'unified'"):
        release.load_passages_manifest(bad_layout, release_id=release_id, expected_documents=1)

    bad_combo = tmp_path / "bad-combo.json"
    bad_combo.write_text(json.dumps(base_manifest | {"layout": "unified", "keyword_parquet": "/srv/kw/*.parquet"}))
    with pytest.raises(ValueError, match="does not accept keyword_parquet"):
        release.load_passages_manifest(bad_combo, release_id=release_id, expected_documents=1)

    fields = {"filters": ["committee_keys"], "dates": ["document_date"]}
    bad_combo.write_text(json.dumps(base_manifest | {"passage_fields": fields}))
    with pytest.raises(ValueError, match="must declare committee_keys and document_date on unified passages"):
        release.load_passages_manifest(bad_combo, release_id=release_id, expected_documents=1)

    calls = []
    live_passages = {"release_id": "0" * 64, "layout": "unified", "parquet": "/srv/old/unified/*.parquet", "passages": 9}

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[1] == "status":
            return subprocess.CompletedProcess(args, 0, stderr="", stdout=json.dumps({
                "revision": "b" * 64, "dataset": {"release_id": "0" * 64},
                "passages": live_passages,
            }))
        if args[1] == "publish":
            return subprocess.CompletedProcess(args, 0, stderr="", stdout=json.dumps({"revision": "c" * 64}))
        return subprocess.CompletedProcess(args, 0, stdout="{}", stderr="")

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    engine = "/bin/fake-spicyengine"

    # Guard refuses dropping passage keyword ranking when live uses layout="unified".
    with pytest.raises(RuntimeError, match="Refusing to attach vector-only passages"):
        release.update(root, origin=origin, engine=engine, passages_manifest=vectors)
    assert [c[1] for c in calls] == ["status"]

    with pytest.raises(ValueError, match="Cannot combine --ensure-keywords with --unified-passages"):
        release.update(root, origin=origin, engine=engine, passages_manifest=vectors,
                       ensure_keywords=True, unified_passages=True)

    already_unified = tmp_path / "already-unified.json"
    already_unified.write_text(json.dumps(base_manifest | {"layout": "unified", "passage_fields": fields}))
    with pytest.raises(ValueError, match="already declares passage_fields"):
        release.update(root, origin=origin, engine=engine, passages_manifest=already_unified, unified_passages=True)

    # Build field-enabled shards and stamp the attach manifest before attachment.
    calls.clear()
    swap_calls = []
    monkeypatch.setattr(release, "check_post_attach_swap", lambda **kwargs: swap_calls.append(kwargs))
    work = release.update(root, origin=origin, engine=engine, passages_manifest=vectors,
                          unified_passages=True, recycle_db_if_swapped=True, swap_warn_gib=1.5)
    assert [c[1] for c in calls] == ["status", "publish", "attach-passages"]
    unified_dir = tmp_path / "embeddings" / "unified-v2"
    stamped = json.loads((work / "passages-attach.json").read_text())
    assert stamped["layout"] == "unified"
    assert stamped["passage_fields"] == fields
    assert stamped["parquet"] == str(unified_dir / "*.parquet")
    assert stamped["config_version"] == "c" * 64
    assert "keyword_parquet" not in stamped
    assert swap_calls == [{"threshold_gib": 1.5, "recycle_db": True}]
    u_files = sorted(unified_dir.glob("*.parquet"))
    assert len(u_files) == 1
    assert pq.read_schema(u_files[0]).field("vector").type == pa.list_(pa.float16(), 2)

    # Migrate a same-release verified legacy attachment in a separate directory.
    legacy_dir = tmp_path / "retained" / "unified"
    legacy_dir.mkdir(parents=True)
    legacy_build = json.loads((unified_dir / "manifest.json").read_text())
    for name in ("passage_fields", "schema_sha256", "prepared"):
        del legacy_build[name]
    for entry in legacy_build["files"]:
        target = legacy_dir / entry["name"]
        pq.write_table(pq.read_table(unified_dir / entry["name"]).drop(["committee_keys", "document_date"]), target)
        s = target.stat()
        entry["stamp"] = [s.st_ino, s.st_size, s.st_mtime_ns]
    (legacy_dir / "manifest.json").write_text(json.dumps(legacy_build))
    legacy_manifest = tmp_path / "legacy-attach.json"
    legacy_manifest.write_text(json.dumps(base_manifest | {"layout": "unified", "parquet": str(legacy_dir / "*.parquet")}))
    calls.clear()
    release.update(root, origin=origin, engine=engine, passages_manifest=legacy_manifest, unified_passages=True)
    assert [c[1] for c in calls] == ["publish", "attach-passages"]
    migrated = json.loads((work / "passages-attach.json").read_text())
    assert migrated["parquet"] == str(legacy_dir.parent / "unified-v2" / "*.parquet")
    assert migrated["passage_fields"] == fields
    assert (legacy_dir / "manifest.json").exists()

    # Refuse a downgrade before publish, then permit deliberate reattachment of the previous layout.
    calls.clear()
    live_passages["passage_fields"] = fields
    with pytest.raises(RuntimeError, match="Refusing to attach passages without filter fields"):
        release.update(root, origin=origin, engine=engine, passages_manifest=legacy_manifest)
    assert [c[1] for c in calls] == ["status"]
    calls.clear()
    release.update(root, origin=origin, engine=engine, passages_manifest=legacy_manifest, allow_drop_passage_fields=True)
    assert [c[1] for c in calls] == ["publish", "attach-passages"]
    restored = json.loads((work / "passages-attach.json").read_text())
    assert restored["parquet"] == str(legacy_dir / "*.parquet")
    assert "passage_fields" not in restored

    # Post-attach swap hygiene unit tests (low swap, high swap warn-only, high swap + recycle).
    monkeypatch.undo()
    low_mem = tmp_path / "meminfo_low"
    low_mem.write_text("SwapTotal:       8388608 kB\nSwapFree:        8000000 kB\n")
    res_low = release.check_post_attach_swap(meminfo=low_mem, threshold_gib=2.0, recycle_db=True)
    assert res_low["warned"] is False and res_low["recycled"] is False

    high_mem = tmp_path / "meminfo_high"
    high_mem.write_text("SwapTotal:       8388608 kB\nSwapFree:        4194304 kB\n")
    capsys.readouterr()
    res_warn = release.check_post_attach_swap(meminfo=high_mem, threshold_gib=2.0, recycle_db=False)
    assert res_warn["warned"] is True and res_warn["recycled"] is False
    warn_event = json.loads(capsys.readouterr().err.strip())
    assert warn_event["event"] == "spicyengine_post_attach_swap_high" and warn_event["recycle_db"] is False

    systemctl_calls = []

    def fake_systemctl(cmd, **kwargs):
        systemctl_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    res_rec = release.check_post_attach_swap(
        meminfo=high_mem, threshold_gib=2.0, recycle_db=True, runner=fake_systemctl
    )
    assert res_rec["warned"] is True and res_rec["recycled"] is True
    assert systemctl_calls == [
        ["systemctl", "restart", "spicyengine-db.service"],
        ["systemctl", "start", "spicyengine.service"],
    ]

    # CLI wires new unified & swap flags cleanly.
    recorded = {}
    monkeypatch.setattr(release, "update", lambda root_arg, **kwargs: recorded.update(kwargs) or work)
    monkeypatch.setattr("sys.argv", [
        "spicyengine_release", "--root", str(root), "--engine", engine,
        "--passages-manifest", str(vectors), "--unified-passages",
        "--previous-unified", str(unified_dir), "--recycle-db-if-swapped", "--swap-warn-gib", "1.5",
        "--allow-drop-passage-fields",
    ])
    release.main()
    assert recorded["unified_passages"] is True and recorded["previous_unified"] == unified_dir
    assert recorded["recycle_db_if_swapped"] is True and recorded["swap_warn_gib"] == 1.5
    assert recorded["allow_drop_passage_fields"] is True


def test_deploy_install_preserves_search_env(tmp_path):
    import subprocess
    from pathlib import Path

    deploy_dir = Path(__file__).resolve().parents[3] / "deploy" / "spicyengine"
    install_sh = deploy_dir / "install.sh"
    default_env = deploy_dir / "search.env"

    # Both scripts must pass POSIX sh syntax checks.
    subprocess.run(["sh", "-n", str(install_sh)], check=True)
    subprocess.run(["sh", "-n", str(deploy_dir / "healthcheck.sh")], check=True)

    # Extract and exercise sync_search_env from install.sh on an isolated temp search.env.
    script_text = install_sh.read_text(encoding="utf-8")
    func_start = script_text.index("sync_search_env()")
    func_end = script_text.index("\n}\n", func_start) + 3
    sync_fn = script_text[func_start:func_end]

    dest_env = tmp_path / "search.env"
    subprocess.run(
        ["sh", "-eu", "-c", f'{sync_fn}\nsync_search_env "$1" "$2"', "--", str(default_env), str(dest_env)],
        check=True,
    )
    assert dest_env.read_text(encoding="utf-8") == default_env.read_text(encoding="utf-8")

    # Host customizes one existing key, adds rate limit, omits one default key, and drops trailing newline.
    dest_env.write_text(
        "# host override\nSPICYENGINE_SEARCH_CONNECTIONS=48\nSPICYENGINE_SEARCH_RATE_LIMIT=120/m:30",
        encoding="utf-8",
    )
    subprocess.run(
        ["sh", "-eu", "-c", f'{sync_fn}\nsync_search_env "$1" "$2"', "--", str(default_env), str(dest_env)],
        check=True,
    )
    merged = dest_env.read_text(encoding="utf-8")
    assert "SPICYENGINE_SEARCH_CONNECTIONS=48\n" in merged
    assert "SPICYENGINE_SEARCH_CONNECTIONS=24" not in merged
    assert "SPICYENGINE_SEARCH_RATE_LIMIT=120/m:30\n" in merged
    assert "SPICYENGINE_READY_QUERY=housing\n" in merged
    assert "# host override\n" in merged


@pytest.mark.parametrize(
    ("invocation_id", "logger_override", "journal_stdout"),
    [
        pytest.param(None, None, False, id="cli"),
        pytest.param("", None, False, id="empty-invocation-id"),
        pytest.param("test-invocation", None, True, id="systemd"),
        pytest.param("test-invocation", "override-logger", False, id="logger-override"),
        pytest.param("test-invocation", "", False, id="empty-logger-override"),
    ],
)
@pytest.mark.parametrize("alert", [False, True], ids=["ok", "alert"])
def test_deploy_healthcheck_logging(tmp_path, invocation_id, logger_override, journal_stdout, alert):
    import os
    import subprocess
    import sys
    from pathlib import Path

    healthcheck_sh = Path(__file__).resolve().parents[3] / "deploy" / "spicyengine" / "healthcheck.sh"
    health_file = tmp_path / "health.json"
    health_file.write_text(json.dumps({
        "ok": True,
        "serenedb": {"connected": not alert},
        "index": {"ready": not alert, "documents": 10, "sections": 20, "release_id": "a" * 64, "searchType": "hybrid"},
    }))
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemAvailable:   4096000 kB\nSwapTotal:      8388608 kB\n"
        f"SwapFree:       {524288 if alert else 7340032} kB\n"
    )
    journal_log = tmp_path / "journal_err.txt"
    journal_all = tmp_path / "journal_all.txt"
    journal_log.write_text("Nov 27 17:01:00 host spicyengine[1]: TimeoutError\n" if alert else "-- No entries --\n")
    journal_all.write_text(
        f'Nov 27 17:00:00 host spicyengine[1]: "POST /v1/search HTTP/1.1" {429 if alert else 200} -\n'
        * (25 if alert else 1)
    )
    logger_out = tmp_path / "logger.txt"

    fake_journalctl = tmp_path / "fake-journalctl"
    fake_journalctl.write_text(
        f'#!/bin/sh\ncase "$*" in *" -p err "*) cat "{journal_log}" ;; *) cat "{journal_all}" ;; esac\n'
    )
    fake_journalctl.chmod(0o755)
    fake_logger = tmp_path / "logger"
    fake_logger.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@" >> "$HEALTHCHECK_TEST_LOG"\n')
    fake_logger.chmod(0o755)
    (tmp_path / "override-logger").symlink_to(fake_logger.name)

    env = os.environ | {
        "PATH": f"{tmp_path}{os.pathsep}{os.defpath}",
        "HEALTHCHECK_TEST_LOG": str(logger_out),
        "SPICYENGINE_HEALTH_URL": health_file.as_uri(),
        "SPICYENGINE_HEALTHCHECK_MEMINFO_PATH": str(meminfo),
        "SPICYENGINE_HEALTHCHECK_DISK_PATH": str(tmp_path),
        "SPICYENGINE_HEALTHCHECK_MIN_DISK_FREE_GIB": "999999999" if alert else "0",
        "SPICYENGINE_HEALTHCHECK_MIN_SWAP_FREE_MIB": "2048",
        "SPICYENGINE_HEALTHCHECK_MAX_429_COUNT": "20",
        "SPICYENGINE_HEALTHCHECK_JOURNALCTL": str(fake_journalctl),
        "SPICYENGINE_HEALTHCHECK_PYTHON": sys.executable,
        "SPICYENGINE_HEALTHCHECK_QUERY_PACK_ENV": str(tmp_path / "absent-query-pack.env"),
        "SPICYENGINE_HEALTHCHECK_VOCAB_ENV": str(tmp_path / "absent-vocab.env"),
    }
    env.pop("INVOCATION_ID", None)
    env.pop("SPICYENGINE_HEALTHCHECK_LOGGER", None)
    if invocation_id is not None:
        env["INVOCATION_ID"] = invocation_id
    if logger_override is not None:
        env["SPICYENGINE_HEALTHCHECK_LOGGER"] = str(tmp_path / logger_override) if logger_override else ""

    proc = subprocess.run(["sh", str(healthcheck_sh)], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == int(alert), proc.stderr
    message, = proc.stdout.splitlines()
    if journal_stdout:
        assert not logger_out.exists()
        prefix = "<3>" if alert else "<6>"
        assert message.startswith(prefix)
        message = message.removeprefix(prefix)
    else:
        assert logger_out.read_text().splitlines() == [
            str(tmp_path / (logger_override or "logger")),
            "-t", "spicyengine-healthcheck", "-p", "user.err" if alert else "user.info", "--", message,
        ]

    data = json.loads(message)
    assert data["event"] == "spicyengine_healthcheck"
    assert data["status"] == ("alert" if alert else "ok")
    assert data["health_ok"] is not alert
    assert data["pack_status"] == "disabled"
    if alert:
        alert_tags = {a.split(":")[0] for a in data["alerts"]}
        assert alert_tags == {"health_not_ok", "service_errors", "rate_limit_429_burst", "low_swap_free", "low_disk_free"}
    else:
        assert data["alerts"] == []
        assert data["documents"] == 10 and data["sections"] == 20 and data["search_type"] == "hybrid"


def test_deploy_healthcheck_pack_status(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    healthcheck_sh = Path(__file__).resolve().parents[3] / "deploy" / "spicyengine" / "healthcheck.sh"
    health_file = tmp_path / "health.json"
    health_file.write_text(json.dumps({
        "ok": True,
        "serenedb": {"connected": True},
        "index": {"ready": True, "documents": 10, "sections": 20, "release_id": "a" * 64, "searchType": "hybrid"},
    }))
    catalogs_file = tmp_path / "catalogs.json"
    catalogs_file.write_text(json.dumps({"configVersion": "cfg-v1"}))
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemAvailable:   4096000 kB\nSwapTotal:      8388608 kB\nSwapFree:       7340032 kB\n")
    journal_err = tmp_path / "journal_err.txt"
    journal_all = tmp_path / "journal_all.txt"
    journal_err.write_text("-- No entries --\n")
    journal_all.write_text('Nov 27 17:00:00 host spicyengine[1]: "POST /v1/search HTTP/1.1" 200 -\n')
    fake_journalctl = tmp_path / "fake-journalctl"
    fake_journalctl.write_text(
        f'#!/bin/sh\ncase "$*" in *" -p err "*) cat "{journal_err}" ;; *) cat "{journal_all}" ;; esac\n'
    )
    fake_journalctl.chmod(0o755)

    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    pack_file = pack_dir / "query.spqv"
    manifest_file = pack_dir / "query.json"
    pack_sha = "1" * 64
    vocab_sha = "2" * 64
    pack_env = tmp_path / "query-pack.env"
    vocab_env = tmp_path / "vocab.env"

    def run_check():
        env = os.environ | {
            "INVOCATION_ID": "pack-test",
            "SPICYENGINE_HEALTH_URL": health_file.as_uri(),
            "SPICYENGINE_HEALTHCHECK_CATALOGS_URL": catalogs_file.as_uri(),
            "SPICYENGINE_HEALTHCHECK_MEMINFO_PATH": str(meminfo),
            "SPICYENGINE_HEALTHCHECK_DISK_PATH": str(tmp_path),
            "SPICYENGINE_HEALTHCHECK_MIN_DISK_FREE_GIB": "0",
            "SPICYENGINE_HEALTHCHECK_MIN_SWAP_FREE_MIB": "2048",
            "SPICYENGINE_HEALTHCHECK_MAX_429_COUNT": "20",
            "SPICYENGINE_HEALTHCHECK_JOURNALCTL": str(fake_journalctl),
            "SPICYENGINE_HEALTHCHECK_PYTHON": sys.executable,
            "SPICYENGINE_HEALTHCHECK_QUERY_PACK_ENV": str(pack_env),
            "SPICYENGINE_HEALTHCHECK_VOCAB_ENV": str(vocab_env),
        }
        env.pop("SPICYENGINE_HEALTHCHECK_LOGGER", None)
        proc = subprocess.run(["sh", str(healthcheck_sh)], env=env, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr
        line, = proc.stdout.splitlines()
        assert line.startswith("<6>")
        return json.loads(line.removeprefix("<6>"))

    # Missing query-pack.env -> disabled
    assert run_check()["pack_status"] == "disabled"

    # Missing pack file -> missing
    pack_env.write_text(
        f"SPICYENGINE_QUERY_VECTOR_PACK={pack_file}\nSPICYENGINE_QUERY_VECTOR_PACK_SHA256=sha256:{pack_sha}\n"
    )
    vocab_env.write_text(f"SPICYENGINE_VOCAB_PACK_SHA256=sha256:{vocab_sha}\n")
    assert run_check()["pack_status"] == "missing"

    # Missing query.json -> manifest_missing
    pack_file.write_bytes(b"SPQV0001")
    assert run_check()["pack_status"] == "manifest_missing"

    # Current matching pack -> ok
    manifest_file.write_text(json.dumps({
        "entry_count": 527544,
        "sha256": pack_sha,
        "sources": {
            "vocabulary_pack_sha256": vocab_sha,
            "catalog_config_version": "cfg-v1",
        },
    }))
    ok_data = run_check()
    assert ok_data["status"] == "ok" and ok_data["alerts"] == []
    assert ok_data["pack_status"] == "ok" and ok_data["pack_entry_count"] == 527544
    assert "pack_drift_reasons" not in ok_data

    # Catalog & vocab mismatch -> advisory drift (still status=ok, exit 0)
    catalogs_file.write_text(json.dumps({"configVersion": "cfg-v2"}))
    vocab_env.write_text(f"SPICYENGINE_VOCAB_PACK_SHA256=sha256:{'3' * 64}\n")
    drift_data = run_check()
    assert drift_data["status"] == "ok" and drift_data["alerts"] == []
    assert drift_data["pack_status"] == "drift"
    assert drift_data["pack_entry_count"] == 527544
    assert drift_data["pack_drift_reasons"] == [
        "catalog_config_version_mismatch",
        "vocabulary_pack_sha256_mismatch",
    ]


def test_prepare_documents_opens_body_text_once_across_multiple_shards(tmp_path, monkeypatch):
    from pathlib import Path
    work = tmp_path / "work"
    work.mkdir()
    src_dir = tmp_path / "inputs"
    src_dir.mkdir()
    shards = [b"\x00", b"\x11", b"\x22", b"\xff"]
    detail_rows, source_rows, body_tables = [], [], []
    body_schema = pa.schema([
        ("saved_body", pa.binary()),
        ("text", pa.string()),
        ("page_offsets", pa.list_(pa.int32())),
        ("text_sha256", pa.binary()),
    ])
    for idx, prefix in enumerate(shards):
        body = prefix + bytes([idx]) * 31
        text = f"shard {prefix.hex()} testimony body"
        link_key = prefix + bytes([idx + 10]) * 7
        detail_rows.append(dict(
            link_key=link_key, saved_body=body, hidden=False, saved_suffix=".gz",
            title=f"Title {idx}", filename=f"doc-{idx}.pdf", package_id=f"PKG-{idx}",
            format="pdf", document_date="2026-01-01", document_date_status="accepted", congress=119,
            chambers=["house"], committee_keys=["hsag"], document_kind="testimony",
            document_family="hearing", src_start=idx, src_len=1,
        ))
        source_rows.append(dict(
            ordinal=0, url=f"https://docs.house.gov/doc-{idx}.pdf", member_path="",
            is_saved=True, listed_on="https://docs.house.gov/meetings/", link_text=f"Doc {idx}",
        ))
        body_tables.append(pa.Table.from_pylist([dict(
            saved_body=body, text=text, page_offsets=[0],
            text_sha256=sha256(text.encode()).digest(),
        )], schema=body_schema))
    pq.write_table(pa.Table.from_pylist(detail_rows), src_dir / "detail.parquet")
    pq.write_table(pa.Table.from_pylist(source_rows), src_dir / "sources.parquet")
    body_path = src_dir / "body_text.parquet"
    with pq.ParquetWriter(body_path, body_schema) as writer:
        for tbl in body_tables:
            writer.write_table(tbl)

    opens = []
    real_pf = pq.ParquetFile

    def spy_pf(path, *args, **kwargs):
        if Path(path) == body_path:
            opens.append(str(path))
        return real_pf(path, *args, **kwargs)

    monkeypatch.setattr(pq, "ParquetFile", spy_pf)
    locate = lambda name: str(src_dir / name) if (src_dir / name).is_file() else None
    total = release.prepare_documents(work, locate)
    assert total == len(shards)
    assert len(opens) == 1
    for prefix in shards:
        shard_hex = prefix.hex()
        rows = pq.read_table(work / "prepared" / f"archive-{shard_hex}.parquet").to_pylist()
        assert len(rows) == 1 and rows[0]["body"] == f"shard {shard_hex} testimony body"


def test_cited_release_builds_unified_v3_passages_and_guards_cited_reference_drop(tmp_path, monkeypatch):
    import subprocess

    archive = tmp_path / "origin" / "viewer-publications"
    stage = archive / "releases" / "staging"
    stage.mkdir(parents=True)
    text_dir = tmp_path / "origin" / "derived" / "body_text"
    text_dir.mkdir(parents=True)
    body_key = bytes.fromhex("ab" * 32)
    body_text = "Opening cites 12 U.S.C. 5511(c)(3).\nClosing discusses broadband funding."
    body_sha_bytes = sha256(body_text.encode()).digest()
    doc = dict(link_key=b"12345678", saved_body=body_key, hidden=False, saved_suffix=".pdf",
               title="Housing report", filename="report.pdf", package_id="HR-1", format="pdf",
               document_date=date(2026, 11, 20), document_date_status="accepted", congress=119, chambers=["house"],
               committee_keys=["hsap00"], document_kind=["report"], document_family=["legislative"],
               src_start=0, src_len=1)
    detail = pa.Table.from_pylist([doc])
    detail = detail.set_column(detail.schema.get_field_index("committee_keys"), "committee_keys",
                               pa.array([doc["committee_keys"]], type=pa.list_(pa.string())))
    pq.write_table(detail, stage / "detail.parquet")
    pq.write_table(pa.Table.from_pylist([
        dict(ordinal=0, url="https://example.gov/a.pdf", listed_on="https://example.gov/hearing",
             link_text="Report", member_path=None, is_saved=True),
    ]), stage / "sources.parquet")
    files = []
    for f in sorted(stage.glob("*.parquet")):
        raw = f.read_bytes()
        files.append(dict(name=f.name, sha256=sha256(raw).hexdigest(), size=len(raw), rows=pq.read_metadata(f).num_rows))
    release_id = release_identity(1, files)
    (stage / "manifest.json").write_text(json.dumps(dict(schema_version=1, files=files, release_id=release_id)))
    stage.rename(stage.with_name(release_id))
    (archive / "manifest.json").write_text(json.dumps({"release_id": release_id}))
    body = text_dir / "body.parquet"
    pq.write_table(pa.Table.from_pylist([
        dict(saved_body=body_key, text=body_text, page_offsets=[0], text_sha256=body_sha_bytes),
    ]), body)
    digest = sha256(body.read_bytes()).hexdigest()
    detail_entry = next(f for f in files if f["name"] == "detail.parquet")
    pointer = dict(
        release_id=release_id, sha256=digest, bytes=body.stat().st_size,
        key=f"derived/body_text/{digest}.parquet", detail={k: detail_entry[k] for k in ("sha256", "size")},
        coverage={"truncated": 0}, truncated_body_sha256=[],
    )
    body.rename(text_dir / f"{digest}.parquet")
    (text_dir / "current.json").write_text(json.dumps(pointer))

    origin = (tmp_path / "origin").as_uri()
    root = tmp_path / "local"
    key = b"12345678".hex()
    serving = tmp_path / "embeddings" / "serving"
    serving.mkdir(parents=True)
    split = body_text.index("\n") + 1
    pq.write_table(pa.Table.from_pylist([
        dict(source_id="archive-documents", member_key=key, source_field="body", text_sha256=body_sha_bytes.hex(),
             char_start=0, char_end=split - 1, excerpt="Opening", page=1, page_at=0, vector=[0.5, 0.25]),
        dict(source_id="archive-documents", member_key=key, source_field="body", text_sha256=body_sha_bytes.hex(),
             char_start=split, char_end=len(body_text), excerpt="Closing", page=1, page_at=split, vector=[0.25, 0.5]),
    ]), serving / "archive-00.parquet")
    vectors = tmp_path / "vectors.json"
    vectors.write_text(json.dumps(dict(
        release_id=release_id, model="google/embeddinggemma-2", dimensions=2,
        passages=2, documents=1, parquet=str(serving / "*.parquet"),
    )))

    live_passages = {
        "release_id": "0" * 64, "layout": "unified", "parquet": "/srv/old/unified-v3/*.parquet", "passages": 9,
        "passage_fields": {"filters": ["committee_keys", "cited_reference"], "dates": ["document_date"]},
    }
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[1] == "status":
            return subprocess.CompletedProcess(args, 0, stderr="", stdout=json.dumps({
                "revision": "b" * 64, "dataset": {"release_id": "0" * 64}, "passages": live_passages,
            }))
        if args[1] == "publish":
            return subprocess.CompletedProcess(args, 0, stderr="", stdout=json.dumps({"revision": "c" * 64}))
        return subprocess.CompletedProcess(args, 0, stdout="{}", stderr="")

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    work = release.update(
        root, origin=origin, engine="/bin/fake-spicyengine",
        include_cited_authorities=True, passages_manifest=vectors, unified_passages=True,
    )
    assert [c[1] for c in calls] == ["status", "publish", "attach-passages"]
    unified_v3 = tmp_path / "embeddings" / "unified-v3"
    stamped = json.loads((work / "passages-attach.json").read_text())
    assert stamped["parquet"] == str(unified_v3 / "*.parquet")
    assert stamped["passage_fields"] == {"filters": ["committee_keys", "cited_reference"], "dates": ["document_date"]}
    p_rows = sorted(pq.read_table(sorted(unified_v3.glob("*.parquet"))).to_pylist(), key=lambda r: r["char_start"])
    assert p_rows[0]["cited_reference"] == ["usc_section:12-5511", "usc_section:12-5511(c)(3)"]
    assert p_rows[1]["cited_reference"] == []

    # Non-cited load_passages_manifest rejects passage_fields declaring cited_reference.
    with pytest.raises(ValueError, match="must declare committee_keys and document_date"):
        release.load_passages_manifest(
            work / "passages-attach.json", release_id=release_id, expected_documents=1, allow_cited_reference=False,
        )

    # Attaching a v2 manifest (missing cited_reference) onto a cited dataset while live has cited_reference refuses.
    v2_manifest = tmp_path / "v2.json"
    v2_manifest.write_text(json.dumps(dict(
        release_id=release_id, model="google/embeddinggemma-2", dimensions=2,
        passages=2, documents=1, parquet="/srv/old/unified-v2/*.parquet",
        layout="unified", passage_fields={"filters": ["committee_keys"], "dates": ["document_date"]},
    )))
    with pytest.raises(RuntimeError, match="Refusing to attach passages without filter fields"):
        release.update(
            root, origin=origin, engine="/bin/fake-spicyengine",
            include_cited_authorities=True, passages_manifest=v2_manifest,
        )

"""Keyword passage builds: full, incremental hard-link reuse, idempotence and refusals."""
import hashlib
import json
import os
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import passage_keywords as keywords

SOURCE = "archive-documents"


def document(key, title, body, offsets=None, *, source_id=SOURCE, committee_keys=None, document_date=None):
    return dict(source_id=source_id, member_key=key, title=title, body=body,
                text_sha256=hashlib.sha256(body.encode()).hexdigest(), page_offsets=offsets,
                committee_keys=committee_keys, document_date=document_date)


def passages(doc, *spans):
    """Serving rows for (field, start, end) spans, with independently computed ASCII page anchors."""
    rows = []
    for field, start, end in spans:
        text = doc[field][start:end]
        page = page_at = None
        if field == "body" and doc["page_offsets"]:
            page = bisect_right(doc["page_offsets"], start)
            page_at = start - doc["page_offsets"][page - 1]
        rows.append(dict(source_id=doc["source_id"], member_key=doc["member_key"], source_field=field,
                         text_sha256=doc["text_sha256"] if field == "body" else None,
                         char_start=start, char_end=end, excerpt=text[:5], page=page, page_at=page_at,
                         vector=[0.5, 0.25]))
    return rows


def write_prepared(directory, parts):
    directory.mkdir(parents=True)
    for name, docs in parts.items():
        table = pa.Table.from_pylist(docs)
        for field, dtype in [("committee_keys", pa.list_(pa.string())), ("document_date", pa.date32())]:
            index = table.schema.get_field_index(field)
            table = table.set_column(index, field, pa.array([doc[field] for doc in docs], type=dtype))
        pq.write_table(table, directory / f"{name}.parquet")
    return directory


def write_serving(directory, files):
    directory.mkdir(parents=True)
    for name, rows in files.items():
        pq.write_table(pa.Table.from_pylist(rows), directory / f"{name}.parquet")
    return directory


def keyword_rows(directory):
    return pq.read_table(sorted(directory.glob("*.parquet"))).to_pylist()


A = document("a", "Alpha hearing", "Alpha testimony about rural broadband access", [0, 20],
             committee_keys=["ssap00", "hsap00"], document_date=date(2024, 2, 29))
B = document("b", "Bravo report", "Bravo findings on appropriations", committee_keys=[])
C = document("c", "Café résumé", "Témoignage sur l'accès à Internet en zone rurale")
D = document("d", "Delta memo", "Delta memo on the farm bill")


def release_one(tmp_path):
    prepared = write_prepared(tmp_path / "r1" / "prepared", {
        "archive-00": [A, B], "archive-01": [C], "archive-02": [D]})
    # Serving files need not align with prepared shards.
    serving = write_serving(tmp_path / "r1" / "serving", {
        "archive-00": passages(A, ("title", 0, 5), ("body", 0, 15), ("body", 25, 40)) + passages(B, ("body", 0, 14)),
        "archive-01": passages(C, ("title", 0, 11), ("body", 3, 20)) + passages(D, ("body", 0, 10))})
    return prepared, serving


def test_full_build_slices_text_verifies_and_is_idempotent(tmp_path):
    prepared, serving = release_one(tmp_path)
    output = tmp_path / "r1" / "keywords"
    manifest = keywords.ensure_keywords(serving, prepared, output, release_id="a" * 64,
                                        expected_passages=7, expected_documents=4)
    assert {p.name for p in output.iterdir()} == {"archive-00.parquet", "archive-01.parquet", "archive-02.parquet",
                                                  "manifest.json"}
    assert manifest["passages"] == 7 and manifest["documents"] == 4 and manifest["reused"] == 0
    assert json.loads((output / "manifest.json").read_text()) == manifest
    texts = {d["member_key"]: d for d in (A, B, C, D)}
    rows = keyword_rows(output)
    assert len(rows) == 7
    for row in rows:
        assert row["text"] == texts[row["member_key"]][row["source_field"]][row["char_start"]:row["char_end"]]
        assert row["excerpt"] in row["text"]
    assert {(r["page"], r["page_at"]) for r in rows if r["member_key"] == "a" and r["source_field"] == "body"} == {
        (1, 0), (2, 5)}
    assert next(r["text"] for r in rows if r["member_key"] == "c" and r["source_field"] == "title") == "Café résumé"
    for path in output.glob("*.parquet"):
        assert pq.read_schema(path).equals(keywords.KEYWORD_SCHEMA)
        assert path.stat().st_mode & 0o777 == 0o444
    assert sorted(p.name for p in output.parent.iterdir()) == ["keywords", "prepared", "serving"]
    # A rerun with the same serving files changes nothing; different serving files are refused.
    times = {p.name: p.stat().st_mtime_ns for p in output.iterdir()}
    assert keywords.ensure_keywords(serving, prepared, output, release_id="a" * 64) == manifest
    assert {p.name: p.stat().st_mtime_ns for p in output.iterdir()} == times
    pq.write_table(pa.Table.from_pylist(passages(D, ("title", 0, 5))), serving / "extra.parquet")
    with pytest.raises(ValueError, match="already exists"):
        keywords.ensure_keywords(serving, prepared, output, release_id="a" * 64)


def test_incremental_build_hard_links_unchanged_files_and_rebuilds_changed_documents(tmp_path):
    prepared, serving = release_one(tmp_path)
    first = tmp_path / "r1" / "keywords"
    keywords.ensure_keywords(serving, prepared, first, release_id="a" * 64)
    changed = document("d", "Delta memo", "Delta memo on the revised farm bill")
    added = document("e", "Echo notice", "Echo notice of a markup session")
    prepared2 = write_prepared(tmp_path / "r2" / "prepared", {
        "archive-00": [A, B, added], "archive-01": [C], "archive-02": [changed]})
    serving2 = write_serving(tmp_path / "r2" / "serving", {
        "archive-00": passages(A, ("title", 0, 5), ("body", 0, 15), ("body", 25, 40)) + passages(B, ("body", 0, 14)),
        "archive-01": passages(C, ("title", 0, 11), ("body", 3, 20)) + passages(changed, ("body", 0, 18)),
        "delta": passages(added, ("body", 0, 11))})
    second = tmp_path / "r2" / "keywords"
    manifest = keywords.ensure_keywords(serving2, prepared2, second, release_id="b" * 64, previous=first,
                                        expected_passages=8, expected_documents=5)
    assert manifest["reused"] == 2
    names = {p.name for p in second.glob("*.parquet")}
    assert names == {"archive-00.parquet", "archive-01.parquet", "delta-bbbbbbbbbbbb.parquet"}
    for name in ("archive-00.parquet", "archive-01.parquet"):
        assert (second / name).stat().st_ino == (first / name).stat().st_ino
    delta = pq.read_table(second / "delta-bbbbbbbbbbbb.parquet").to_pylist()
    assert {r["member_key"] for r in delta} == {"d", "e"}
    assert next(r["text"] for r in delta if r["member_key"] == "d") == "Delta memo on the "
    # Chained reuse: the next release links release two's own delta too.
    third = tmp_path / "r3" / "keywords"
    third.parent.mkdir()
    again = keywords.ensure_keywords(serving2, prepared2, third, release_id="c" * 64, previous=second)
    assert again["reused"] == 3 and again["fingerprint"] == manifest["fingerprint"]


def test_changed_custody_or_text_is_rebuilt_not_reused(tmp_path):
    prepared, serving = release_one(tmp_path)
    first = tmp_path / "r1" / "keywords"
    keywords.ensure_keywords(serving, prepared, first, release_id="a" * 64)
    # Same passage coordinates but a different title text must not reuse the old slices.
    retitled = document("b", "Bravo final report", B["body"])
    prepared2 = write_prepared(tmp_path / "r2" / "prepared", {
        "archive-00": [A, retitled], "archive-01": [C], "archive-02": [D]})
    # Replacing a file breaks its custody stamp even with identical bytes.
    replaced = first / "archive-01.parquet"
    data = replaced.read_bytes()
    os.chmod(first, 0o755)
    replaced.unlink()
    replaced.write_bytes(data)
    manifest = keywords.ensure_keywords(serving, prepared2, tmp_path / "r2" / "keywords", release_id="b" * 64,
                                        previous=first)
    assert manifest["reused"] == 1
    assert [e["name"] for e in manifest["files"] if "reused_from" in e] == ["archive-02.parquet"]
    assert len(keyword_rows(tmp_path / "r2" / "keywords")) == 7


@pytest.mark.parametrize("problem, message", [
    ("excerpt", "Excerpt is not a verbatim part"),
    ("anchor", "Page anchor"),
    ("body_sha", "different body text version"),
    ("orphan", "not in the prepared release"),
    ("uncovered", "have no passages"),
    ("count", "not the declared"),
])
def test_invalid_inputs_are_refused_without_publishing(tmp_path, problem, message):
    prepared, serving = release_one(tmp_path)
    rows = pq.read_table(serving / "archive-01.parquet").to_pylist()
    expected = None
    if problem == "excerpt":
        rows[0]["excerpt"] = "absent"
    elif problem == "anchor":
        rows = pq.read_table(serving / "archive-00.parquet").to_pylist()
        rows[1]["page_at"] = 3
        pq.write_table(pa.Table.from_pylist(rows), serving / "archive-00.parquet")
        rows = None
    elif problem == "body_sha":
        for r in rows:
            if r["source_field"] == "body":
                r["text_sha256"] = "0" * 64
    elif problem == "orphan":
        rows += passages(document("z", "Zulu", "Zulu text body"), ("body", 0, 4))
    elif problem == "uncovered":
        rows = [r for r in rows if r["member_key"] != "d"]
    else:
        expected = 99
    if rows is not None:
        pq.write_table(pa.Table.from_pylist(rows), serving / "archive-01.parquet")
    output = tmp_path / "r1" / "keywords"
    with pytest.raises(ValueError, match=message):
        keywords.ensure_keywords(serving, prepared, output, release_id="a" * 64, expected_passages=expected)
    assert sorted(p.name for p in output.parent.iterdir()) == ["prepared", "serving"]


def test_cli_builds_and_prints_manifest(tmp_path, monkeypatch, capsys):
    prepared, serving = release_one(tmp_path)
    output = tmp_path / "r1" / "keywords"
    monkeypatch.setattr("sys.argv", [
        "passage_keywords", "--serving", str(serving), "--prepared", str(prepared),
        "--output", str(output), "--release-id", "a" * 64,
        "--expected-passages", "7", "--expected-documents", "4",
    ])
    keywords.main()
    printed = json.loads(capsys.readouterr().out)
    assert printed["release_id"] == "a" * 64 and printed["passages"] == 7 and printed["documents"] == 4
    assert (output / "manifest.json").is_file()


@pytest.mark.parametrize(("mode", "builder", "override", "expected"), [
    ([], "ensure_keywords", [], "256MB"),
    (["--stamp-manifest"], "stamp_keywords_manifest", [], "256MB"),
    (["--build-unified", "--dimensions", "2"], "build_unified_passages", [], "768MB"),
    (["--build-unified", "--dimensions", "2"], "build_unified_passages", ["--memory-limit", "256MB"], "256MB"),
])
def test_cli_passes_memory_limit(monkeypatch, mode, builder, override, expected):
    def build(*args, memory_limit, **kwargs):
        assert memory_limit == expected
        return {}

    monkeypatch.setattr(keywords, builder, build)
    monkeypatch.setattr("sys.argv", [
        "passage_keywords", "--serving", "serving", "--prepared", "prepared",
        "--output", "output", "--release-id", "a" * 64, *mode, *override,
    ])
    keywords.main()


def test_stamp_keywords_manifest_seeds_existing_dir_and_enables_hardlink_reuse(tmp_path, monkeypatch, capsys):
    prepared, serving = release_one(tmp_path)
    kw_dir = tmp_path / "r1" / "keywords"
    keywords.ensure_keywords(serving, prepared, kw_dir, release_id="a" * 64)
    # Remove manifest.json to simulate a pre-manifest live keywords/ directory.
    (kw_dir / "manifest.json").unlink()
    before_stats = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in kw_dir.glob("*.parquet")}

    monkeypatch.setattr("sys.argv", [
        "passage_keywords", "--stamp-manifest", "--serving", str(serving), "--prepared", str(prepared),
        "--output", str(kw_dir), "--release-id", "a" * 64,
        "--expected-passages", "7", "--expected-documents", "4",
    ])
    keywords.main()
    stamped = json.loads(capsys.readouterr().out)
    assert stamped["passages"] == 7 and stamped["documents"] == 4 and stamped["reused"] == 0
    assert (kw_dir / "manifest.json").stat().st_mode & 0o777 == 0o444
    # No existing Parquet file was rewritten.
    assert {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in kw_dir.glob("*.parquet")} == before_stats
    # Idempotent rerun returns the same manifest.
    assert keywords.stamp_keywords_manifest(serving, prepared, kw_dir, release_id="a" * 64) == stamped

    # Subsequent incremental release hard-links every shard from the stamped directory.
    next_dir = tmp_path / "r2" / "keywords"
    next_dir.parent.mkdir()
    reused = keywords.ensure_keywords(serving, prepared, next_dir, release_id="b" * 64, previous=kw_dir)
    assert reused["reused"] == 3
    for name, (ino, _) in before_stats.items():
        assert (next_dir / name).stat().st_ino == ino


def test_unified_build_bounds_duckdb_routing(tmp_path, monkeypatch):
    row_count = 4097
    doc = document("a", "Title", "x" * row_count)
    prepared = write_prepared(tmp_path / "prepared", {"archive-00": [doc]})
    serving = write_serving(tmp_path / "serving", {
        "archive-01": passages(doc, *(("body", i, i + 1) for i in range(row_count))),
    })
    build_unified = keywords._build_unified

    def check_routing(db, files, located, pending, staging, work, delta_name, dimensions, document_fields):
        assert db.execute(
            "SELECT current_setting('partitioned_write_flush_threshold'), "
            "current_setting('partitioned_write_max_open_files')"
        ).fetchone() == (32768, 300)
        written = build_unified(db, files, located, pending, staging, work, delta_name, dimensions, document_fields)
        [route] = (work / "routes" / "part=archive-00").glob("*.parquet")
        metadata = pq.read_metadata(route)
        assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [2048, 2048, 1]
        return written

    monkeypatch.setattr(keywords, "_build_unified", check_routing)
    output = tmp_path / "unified"
    manifest = keywords.build_unified_passages(
        serving, prepared, output, release_id="a" * 64, dimensions=2,
        expected_passages=row_count, expected_documents=1,
    )
    assert manifest["passages"] == row_count
    assert pq.read_metadata(output / "archive-00.parquet").num_rows == row_count


def test_unified_build_emits_float16_fsl_reuses_hardlinks_and_invalidates_changed_vectors(
    tmp_path, monkeypatch, capsys
):
    prepared, serving = release_one(tmp_path)
    first = tmp_path / "r1" / "unified"
    manifest = keywords.build_unified_passages(
        serving, prepared, first, release_id="a" * 64, dimensions=2, expected_passages=7, expected_documents=4
    )
    assert manifest["layout"] == "unified" and manifest["dimensions"] == 2
    assert manifest["passage_fields"] == {"filters": ["committee_keys"], "dates": ["document_date"]}
    assert manifest["passages"] == 7 and manifest["documents"] == 4 and manifest["reused"] == 0
    expected_schema = keywords.unified_schema(2)
    assert expected_schema.field("vector").type == pa.list_(pa.float16(), 2)
    for path in first.glob("*.parquet"):
        assert pq.read_schema(path).equals(expected_schema)
        assert path.stat().st_mode & 0o777 == 0o444
    rows = keyword_rows(first)
    assert len(rows) == 7
    assert all(len(r["vector"]) == 2 and r["vector"] == [0.5, 0.25] for r in rows)
    documents = {d["member_key"]: d for d in (A, B, C, D)}
    for row in rows:
        doc = documents[row["member_key"]]
        assert row["committee_keys"] == doc["committee_keys"]
        assert row["document_date"] == doc["document_date"]
    # Idempotent rerun on unchanged serving files.
    assert keywords.build_unified_passages(serving, prepared, first, release_id="a" * 64, dimensions=2) == manifest

    # Release 2: unchanged shards archive-00 and archive-01 hard-link, while a vector-only change on doc D rebuilds!
    r2_rows = pq.read_table(serving / "archive-01.parquet").to_pylist()
    for row in r2_rows:
        if row["member_key"] == "d":
            row["vector"] = [0.25, 0.5]
    serving2 = tmp_path / "r2" / "serving"
    serving2.mkdir(parents=True)
    pq.write_table(pq.read_table(serving / "archive-00.parquet"), serving2 / "archive-00.parquet")
    pq.write_table(pa.Table.from_pylist(r2_rows), serving2 / "archive-01.parquet")
    second = tmp_path / "r2" / "unified"
    manifest2 = keywords.build_unified_passages(
        serving2, prepared, second, release_id="b" * 64, dimensions=2, previous=first
    )
    assert manifest2["reused"] == 2
    assert (second / "archive-00.parquet").stat().st_ino == (first / "archive-00.parquet").stat().st_ino
    assert (second / "archive-01.parquet").stat().st_ino == (first / "archive-01.parquet").stat().st_ino
    delta_rows = pq.read_table(second / "delta-bbbbbbbbbbbb.parquet").to_pylist()
    assert [r["member_key"] for r in delta_rows] == ["d"]
    assert delta_rows[0]["vector"] == [0.25, 0.5]

    # Wrong dimension or non-finite vector is rejected without publishing.
    bad_dir = tmp_path / "bad_vec"
    bad_dir.mkdir()
    with pytest.raises(ValueError, match="non-4-d vectors"):
        keywords.build_unified_passages(serving, prepared, bad_dir / "unified", release_id="a" * 64, dimensions=4)
    assert not (bad_dir / "unified").exists()

    inf_serving = tmp_path / "inf_serving"
    inf_serving.mkdir()
    inf_rows = pq.read_table(serving / "archive-01.parquet").to_pylist()
    inf_rows[0]["vector"] = [float("inf"), 0.0]
    pq.write_table(pq.read_table(serving / "archive-00.parquet"), inf_serving / "archive-00.parquet")
    pq.write_table(pa.Table.from_pylist(inf_rows), inf_serving / "archive-01.parquet")
    with pytest.raises(ValueError, match="must be finite"):
        keywords.build_unified_passages(inf_serving, prepared, bad_dir / "unified", release_id="a" * 64, dimensions=2)
    assert not (bad_dir / "unified").exists()

    # CLI --build-unified --dimensions works end-to-end.
    cli_out = tmp_path / "r3" / "unified"
    cli_out.parent.mkdir()
    monkeypatch.setattr("sys.argv", [
        "passage_keywords", "--build-unified", "--dimensions", "2",
        "--serving", str(serving2), "--prepared", str(prepared), "--output", str(cli_out),
        "--release-id", "c" * 64, "--previous", str(second),
    ])
    keywords.main()
    cli_manifest = json.loads(capsys.readouterr().out)
    assert cli_manifest["layout"] == "unified" and cli_manifest["reused"] == 3


@pytest.mark.parametrize("correction", [
    {"committee_keys": ["hsap00", "hsju00"]},
    {"document_date": date(2024, 3, 1)},
])
def test_unified_metadata_only_release_rebuilds_affected_shard(tmp_path, correction):
    prepared, serving = release_one(tmp_path)
    first = tmp_path / "r1" / "unified-v2"
    original = keywords.build_unified_passages(serving, prepared, first, release_id="a" * 64, dimensions=2)
    corrected = A | correction
    prepared2 = write_prepared(tmp_path / "r2" / "prepared", {
        "archive-00": [corrected, B], "archive-01": [C], "archive-02": [D]})

    with pytest.raises(ValueError, match="already exists for different inputs"):
        keywords.build_unified_passages(serving, prepared2, first, release_id="a" * 64, dimensions=2)

    second = tmp_path / "r2" / "unified-v2"
    result = keywords.build_unified_passages(
        serving, prepared2, second, release_id="b" * 64, dimensions=2, previous=first)
    assert result["reused"] == 2
    assert result["fingerprint"] == original["fingerprint"]
    assert result["serving_vector_fingerprint"] == original["serving_vector_fingerprint"]
    for name in ("archive-01.parquet", "archive-02.parquet"):
        assert (second / name).stat().st_ino == (first / name).stat().st_ino
    delta = pq.read_table(second / "delta-bbbbbbbbbbbb.parquet")
    old = pq.read_table(first / "archive-00.parquet")
    old_columns = [*keywords.KEYWORD_SCHEMA.names, "vector"]
    order = [(name, "ascending") for name in ("source_id", "member_key", "source_field", "char_start", "char_end")]
    assert delta.select(old_columns).sort_by(order).equals(old.select(old_columns).sort_by(order))
    assert all(row["committee_keys"] == corrected["committee_keys"] and row["document_date"] == corrected["document_date"]
               for row in delta.to_pylist() if row["member_key"] == "a")


def test_unified_fields_join_uses_both_identity_columns_and_rejects_bad_written_values(tmp_path, monkeypatch):
    other = document("a", "Other source", "Other document with reused member key", source_id="other",
                     committee_keys=[], document_date=date(2026, 10, 1))
    prepared = write_prepared(tmp_path / "prepared", {"p1": [A], "p2": [other]})
    serving = write_serving(tmp_path / "serving", {
        "spans": passages(A, ("body", 0, 10)) + passages(other, ("body", 0, 10))})
    output = tmp_path / "unified-v2"
    keywords.build_unified_passages(serving, prepared, output, release_id="a" * 64, dimensions=2)
    assert {row["source_id"]: row["committee_keys"] for row in keyword_rows(output)} == {
        SOURCE: ["ssap00", "hsap00"], "other": []}

    write = keywords._UnifiedWriter.write

    def wrong_date(writer, rows, vectors):
        write(writer, [row | {"document_date": None} for row in rows], vectors)

    monkeypatch.setattr(keywords._UnifiedWriter, "write", wrong_date)
    invalid = tmp_path / "invalid"
    with pytest.raises(ValueError, match="passage fields differ from the prepared document"):
        keywords.build_unified_passages(serving, prepared, invalid, release_id="a" * 64, dimensions=2)
    assert not invalid.exists()

    duplicate = write_prepared(tmp_path / "duplicate", {"p1": [A, A], "p2": [other]})
    with pytest.raises(ValueError, match="Duplicate prepared document"):
        keywords.build_unified_passages(serving, duplicate, invalid, release_id="a" * 64, dimensions=2)
    with pytest.raises(ValueError, match="passage documents are not in the prepared release"):
        single = write_prepared(tmp_path / "single", {"p1": [A]})
        keywords.build_unified_passages(serving, single, invalid, release_id="a" * 64, dimensions=2)


def test_migrate_verified_legacy_unified_preserves_passages_and_vector_bits(tmp_path, monkeypatch, capsys):
    prepared, serving = release_one(tmp_path)
    new = tmp_path / "r1" / "first"
    legacy = tmp_path / "r1" / "unified"
    legacy.mkdir()
    release = "a" * 64
    manifest = keywords.build_unified_passages(serving, prepared, new, release_id=release, dimensions=2)
    legacy_columns = [*keywords.KEYWORD_SCHEMA.names, "vector"]
    for field in ("schema_sha256", "passage_fields", "prepared"):
        del manifest[field]
    for entry in manifest["files"]:
        old_file = legacy / entry["name"]
        pq.write_table(pq.read_table(new / entry["name"]).select(legacy_columns), old_file)
        old_file.chmod(0o444)
        entry["stamp"] = keywords._stamp(old_file)
        del entry["passage_fields_digest"]
    (legacy / keywords.MANIFEST).write_text(json.dumps(manifest))

    output = tmp_path / "r1" / "unified-v2"
    monkeypatch.setattr("sys.argv", [
        "passage_keywords", "--build-unified", "--from-unified", "--dimensions", "2",
        "--serving", str(legacy), "--prepared", str(prepared), "--output", str(output), "--release-id", release,
    ])
    keywords.main()
    migrated = json.loads(capsys.readouterr().out)
    assert migrated["passage_fields"] == keywords.PASSAGE_FIELDS
    assert migrated["fingerprint"] == manifest["fingerprint"]
    for entry in manifest["files"]:
        before = pq.read_table(legacy / entry["name"])
        after = pq.read_table(output / entry["name"])
        assert after.select(legacy_columns).equals(before)
        assert after["vector"].combine_chunks().values.buffers()[1].to_pybytes() == (
            before["vector"].combine_chunks().values.buffers()[1].to_pybytes())
        assert after.equals(pq.read_table(new / entry["name"]))
    assert keywords.build_unified_passages(
        legacy, prepared, output, release_id=release, dimensions=2, from_unified=True) == migrated

    # Mismatched prepared text and a broken custody stamp each leave the old release intact.
    retitled = write_prepared(tmp_path / "retitled", {
        "archive-00": [A | {"title": "Retitled"}, B], "archive-01": [C], "archive-02": [D]})
    invalid = tmp_path / "invalid"
    with pytest.raises(ValueError, match="differs from the verified legacy release"):
        keywords.build_unified_passages(legacy, retitled, invalid, release_id=release, dimensions=2, from_unified=True)
    path = legacy / manifest["files"][0]["name"]
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000))
    with pytest.raises(ValueError, match="fails its custody stamp"):
        keywords.build_unified_passages(legacy, prepared, invalid, release_id=release, dimensions=2, from_unified=True)
    assert not invalid.exists()
    assert output.is_dir() and legacy.is_dir()


def test_concurrent_unified_builds_commit_one_verified_output(tmp_path, monkeypatch):
    prepared, serving = release_one(tmp_path)
    output = tmp_path / "r1" / "unified-v2"
    assemble = keywords._assemble_unified
    ready = Barrier(2)

    def assemble_together(*args, **kwargs):
        ready.wait(timeout=10)
        return assemble(*args, **kwargs)

    def build():
        return keywords.build_unified_passages(serving, prepared, output, release_id="a" * 64, dimensions=2)

    monkeypatch.setattr(keywords, "_assemble_unified", assemble_together)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = [executor.submit(build) for _ in range(2)]
        assert first.result() == second.result() == json.loads((output / "manifest.json").read_text())
    assert len(keyword_rows(output)) == 7
    assert sorted(p.name for p in output.parent.iterdir()) == ["prepared", "serving", "unified-v2"]


def test_unified_single_serving_scan_and_in_flight_fingerprint_without_post_write_readback(
    tmp_path, monkeypatch, capsys
):
    prepared, serving_f64 = release_one(tmp_path)
    # Build float16 serving Parquet to verify exact serving_vector_fingerprint == vector_fingerprint in-flight!
    serving = tmp_path / "r1" / "serving_fp16"
    serving.mkdir(parents=True)
    for src in sorted(serving_f64.glob("*.parquet")):
        tbl = pq.read_table(src)
        packed = keywords._pack_float16_vectors(tbl["vector"], 2)
        idx = tbl.schema.get_field_index("vector")
        pq.write_table(tbl.set_column(idx, "vector", packed), serving / src.name)

    serving_queries = []
    real_connect = keywords._connect

    class CountingConnection:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args, **kwargs):
            if "FROM read_parquet(?)" in sql and not sql.lstrip().startswith("COPY "):
                serving_queries.append(sql)
            return self._conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(keywords, "_connect", lambda *a, **kw: CountingConnection(real_connect(*a, **kw)))
    monkeypatch.setattr(
        keywords, "_verify_unified",
        lambda *a, **kw: pytest.fail("Default unified build must use footer + in-flight fingerprints, not full readback"),
    )
    fast_out = tmp_path / "r1" / "unified-fast"
    fast_manifest = keywords.build_unified_passages(
        serving, prepared, fast_out, release_id="a" * 64, dimensions=2,
        expected_passages=7, expected_documents=4,
    )
    # Merged 3 serving scans -> exactly 1 serving scan query!
    assert len(serving_queries) == 1
    assert fast_manifest["passages"] == 7 and fast_manifest["documents"] == 4
    for entry in fast_manifest["files"]:
        assert entry["vector_fingerprint"] == entry["serving_vector_fingerprint"]

    # Explicit deep_verify=True (--deep-audit) runs full readback and matches in-flight fingerprints identically!
    monkeypatch.undo()
    deep_calls = []
    real_verify = keywords._verify_unified

    def track_verify(*args, **kwargs):
        deep_calls.append(args[1].name)
        return real_verify(*args, **kwargs)

    monkeypatch.setattr(keywords, "_verify_unified", track_verify)
    deep_out = tmp_path / "r1" / "unified-deep"
    monkeypatch.setattr("sys.argv", [
        "passage_keywords", "--build-unified", "--deep-audit", "--dimensions", "2",
        "--serving", str(serving), "--prepared", str(prepared), "--output", str(deep_out),
        "--release-id", "a" * 64, "--expected-passages", "7", "--expected-documents", "4",
    ])
    keywords.main()
    deep_manifest = json.loads(capsys.readouterr().out)
    assert len(deep_calls) == 3
    assert deep_manifest["fingerprint"] == fast_manifest["fingerprint"]
    assert deep_manifest["serving_vector_fingerprint"] == fast_manifest["serving_vector_fingerprint"]
    for fast_e, deep_e in zip(fast_manifest["files"], deep_manifest["files"], strict=True):
        assert {k: fast_e[k] for k in ("name", "rows", "documents", "fingerprint", "text_digest", "passage_fields_digest", "vector_fingerprint", "serving_vector_fingerprint")} == (
            {k: deep_e[k] for k in ("name", "rows", "documents", "fingerprint", "text_digest", "passage_fields_digest", "vector_fingerprint", "serving_vector_fingerprint")}
        )
        assert (fast_out / fast_e["name"]).read_bytes() == (deep_out / deep_e["name"]).read_bytes()


def _write_prepared_with_citations(directory, parts):
    from spicy_docs_citations.engine_evidence import BULK_CITATION_KINDS, extract_document_citation_evidence

    directory.mkdir(parents=True)
    for name, docs in parts.items():
        enriched = []
        for doc in docs:
            ev = extract_document_citation_evidence({"body": doc["body"]}, kinds=BULK_CITATION_KINDS)
            enriched.append(doc | ev.to_engine_columns())
        table = pa.Table.from_pylist(enriched)
        for field, dtype in [
            ("committee_keys", pa.list_(pa.string())),
            ("document_date", pa.date32()),
            ("cited_reference", pa.list_(pa.string())),
            ("citation_occurrences", pa.string()),
        ]:
            index = table.schema.get_field_index(field)
            table = table.set_column(index, field, pa.array([row[field] for row in enriched], type=dtype))
        pq.write_table(table, directory / f"{name}.parquet")
    return directory


def test_unified_passages_project_passage_local_cited_reference_and_validate_subsets(tmp_path, monkeypatch):
    doc1_body = (
        "First passage cites 12 U.S.C. 5511(c)(3) in full. "
        "Second passage discusses rural broadband with no citations. "
        "Third passage invokes Executive Order 13747 directly."
    )
    doc1 = document("c1", "Citation hearing", doc1_body, [0], committee_keys=["hsap00"], document_date=date(2026, 3, 1))
    doc2 = document("c2", "Plain memo", "Plain memo with Public Law 111-148 inside.", committee_keys=[])
    prepared = _write_prepared_with_citations(tmp_path / "r1" / "prepared", {
        "archive-00": [doc1],
        "archive-01": [doc2],
    })
    p1_end = doc1_body.index("Second passage")
    p2_end = doc1_body.index("Third passage")
    serving = write_serving(tmp_path / "r1" / "serving", {
        "archive-00": (
            passages(doc1, ("title", 0, 16), ("body", 0, p1_end), ("body", p1_end, p2_end), ("body", p2_end, len(doc1_body)))
            + passages(doc2, ("body", 0, len(doc2["body"])))
        ),
    })

    out = tmp_path / "r1" / "unified-v3"
    manifest = keywords.build_unified_passages(
        serving, prepared, out, release_id="a" * 64, dimensions=2, expected_passages=5, expected_documents=2, deep_verify=True,
    )
    assert manifest["passage_fields"] == keywords.PASSAGE_FIELDS_WITH_CITATIONS
    expected_schema = keywords.unified_schema(2, include_cited_reference=True)
    for path in out.glob("*.parquet"):
        assert pq.read_schema(path).equals(expected_schema)

    by_span = {(r["member_key"], r["source_field"], r["char_start"]): r["cited_reference"] for r in keyword_rows(out)}
    assert by_span[("c1", "title", 0)] == []
    assert by_span[("c1", "body", 0)] == ["usc_section:12-5511", "usc_section:12-5511(c)(3)"]
    assert by_span[("c1", "body", p1_end)] == []
    assert by_span[("c1", "body", p2_end)] == ["executive_order:13747"]
    assert by_span[("c2", "body", 0)] == ["public_law:111-public-148"]

    # Incremental hard-link reuse: changing citations on doc2 rebuilds archive-01 only while archive-00 hard-links.
    prepared2 = _write_prepared_with_citations(tmp_path / "r2" / "prepared", {
        "archive-00": [doc1],
        "archive-01": [doc2],
    })
    # Mutate doc2's prepared citations to empty (simulating e.g. own_document suppression / rigor change).
    tbl = pq.read_table(prepared2 / "archive-01.parquet")
    tbl = tbl.set_column(tbl.schema.get_field_index("cited_reference"), "cited_reference",
                         pa.array([[]], type=pa.list_(pa.string())))
    tbl = tbl.set_column(tbl.schema.get_field_index("citation_occurrences"), "citation_occurrences",
                         pa.array(["[]"], type=pa.string()))
    pq.write_table(tbl, prepared2 / "archive-01.parquet")

    out2 = tmp_path / "r2" / "unified-v3"
    manifest2 = keywords.build_unified_passages(
        serving, prepared2, out2, release_id="b" * 64, dimensions=2, previous=out,
    )
    assert manifest2["reused"] == 1
    assert (out2 / "archive-00.parquet").stat().st_ino == (out / "archive-00.parquet").stat().st_ino
    by_span2 = {(r["member_key"], r["source_field"], r["char_start"]): r["cited_reference"] for r in keyword_rows(out2)}
    assert by_span2[("c2", "body", 0)] == []
    assert by_span2[("c1", "body", 0)] == ["usc_section:12-5511", "usc_section:12-5511(c)(3)"]

    # Migration from a v2 unified directory (without cited_reference) adds passage-local cited_reference in v3!
    v2_dir = tmp_path / "r1" / "unified-v2"
    v2_manifest = keywords.build_unified_passages(
        serving, prepared, v2_dir, release_id="a" * 64, dimensions=2, include_cited_reference=False,
    )
    assert v2_manifest["passage_fields"] == keywords.PASSAGE_FIELDS
    migrated_dir = tmp_path / "r1" / "unified-v3-migrated"
    migrated = keywords.build_unified_passages(
        v2_dir, prepared, migrated_dir, release_id="a" * 64, dimensions=2, from_unified=True, deep_verify=True,
    )
    assert migrated["passage_fields"] == keywords.PASSAGE_FIELDS_WITH_CITATIONS
    migrated_spans = {
        (r["member_key"], r["source_field"], r["char_start"]): r["cited_reference"]
        for r in keyword_rows(migrated_dir)
    }
    assert migrated_spans == by_span

    # Spurious passage cited_reference not in the parent document fails closed before publishing.
    real_write = keywords._UnifiedWriter.write

    def spurious_ref(writer, rows, vectors):
        real_write(writer, [row | {"cited_reference": ["executive_order:99999"]} for row in rows], vectors)

    monkeypatch.setattr(keywords._UnifiedWriter, "write", spurious_ref)
    bad = tmp_path / "r1" / "unified-bad"
    with pytest.raises(ValueError, match="absent from prepared document"):
        keywords.build_unified_passages(serving, prepared, bad, release_id="a" * 64, dimensions=2)
    assert not bad.exists()

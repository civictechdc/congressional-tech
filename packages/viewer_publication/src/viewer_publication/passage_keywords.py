"""Build and verify the SpicyEngine keyword passage Parquet beside a release's passage embeddings.

SpicyEngine's ``attach-passages`` indexes ``keyword_parquet`` for lexical passage ranking. Each row
repeats one vector passage's coordinates and adds ``text``, the exact slice of the document field it
cites. The rows are a pure function of the serving passages (coordinates and excerpts) and the
prepared release documents (title, body and page offsets), so this module derives them from those
two inputs and never from the vectors.

A build writes ``<output>/manifest.json`` with a fingerprint per file. A later release reuses a
previous file by hard link when its custody stamp still matches and both the passage coordinates and
the document texts of every document it holds are unchanged. Every other document is rebuilt from
its text. Before the directory is published, the combined fingerprint of all files must equal the
serving passages' fingerprint, which rules out omitted, extra, duplicated and changed rows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import tempfile
from bisect import bisect_right
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

FORMAT = 1
MANIFEST = "manifest.json"
LAYOUT_DUAL = "dual"
LAYOUT_UNIFIED = "unified"
LAYOUTS = (LAYOUT_DUAL, LAYOUT_UNIFIED)
UNIFIED_DIRECTORY = "unified-v2"
UNIFIED_CITATIONS_DIRECTORY = "unified-v3"
PASSAGE_FIELDS = {"filters": ["committee_keys"], "dates": ["document_date"]}
PASSAGE_FIELDS_WITH_CITATIONS = {"filters": ["committee_keys", "cited_reference"], "dates": ["document_date"]}
ALLOWED_PASSAGE_FIELDS = (PASSAGE_FIELDS, PASSAGE_FIELDS_WITH_CITATIONS)
# The same bounds SpicyEngine applies when it validates attached passages.
MAX_CHARS = 16000
MAX_EXCERPT_CHARS = 2000
MAX_CITED_REFERENCES = 4096
MAX_SELECTOR_CHARS = 1000
TEXT_FIELDS = ("body", "title")
KEYWORD_SCHEMA = pa.schema([
    ("source_id", pa.string()),
    ("member_key", pa.string()),
    ("source_field", pa.string()),
    ("char_start", pa.int32()),
    ("char_end", pa.int32()),
    ("page", pa.int32()),
    ("page_at", pa.int32()),
    ("excerpt", pa.string()),
    ("text", pa.string()),
])
_PASSAGE_FIELD_SCHEMA = pa.schema([
    ("committee_keys", pa.list_(pa.string())),
    ("document_date", pa.date32()),
])
_CITED_REFERENCE_FIELD = pa.field("cited_reference", pa.list_(pa.string()))
_UNIFIED_TEXT_SCHEMA = pa.schema([*KEYWORD_SCHEMA, *_PASSAGE_FIELD_SCHEMA])
_UNIFIED_TEXT_SCHEMA_WITH_CITATIONS = pa.schema([*KEYWORD_SCHEMA, *_PASSAGE_FIELD_SCHEMA, _CITED_REFERENCE_FIELD])


def passage_fields_for(*, include_cited_reference=False):
    """Return the SpicyEngine passage_fields declaration for unified passages."""
    return PASSAGE_FIELDS_WITH_CITATIONS if include_cited_reference else PASSAGE_FIELDS


def unified_schema(dimensions, *, include_cited_reference=False):
    """Exact Arrow schema for SpicyEngine ``layout="unified"`` passage Parquet."""
    if type(dimensions) is not int or not 1 <= dimensions <= 1024:
        raise ValueError("Unified passage dimensions must be an integer between 1 and 1024")
    base = _UNIFIED_TEXT_SCHEMA_WITH_CITATIONS if include_cited_reference else _UNIFIED_TEXT_SCHEMA
    return pa.schema([*base, ("vector", pa.list_(pa.float16(), dimensions))])


DOC_COLUMNS = ["source_id", "member_key", "title", "body", "text_sha256", "page_offsets"]
SPAN_COLUMNS = ["source_field", "text_sha256", "char_start", "char_end", "excerpt", "page", "page_at"]
# Explicit casts keep the fingerprint identical for serving and keyword files whatever integer width
# a producer wrote.
_ROW = ("source_id::VARCHAR, member_key::VARCHAR, source_field::VARCHAR, char_start::INTEGER, "
        "char_end::INTEGER, excerpt::VARCHAR, page::INTEGER, page_at::INTEGER")
_REVERSED = ("page_at::INTEGER, page::INTEGER, excerpt::VARCHAR, char_end::INTEGER, char_start::INTEGER, "
             "source_field::VARCHAR, member_key::VARCHAR, source_id::VARCHAR")
_FINGERPRINT = (f"count(*), coalesce(bit_xor(hash({_ROW})), 0), coalesce(sum(hash({_ROW})::HUGEINT), 0), "
                f"coalesce(bit_xor(hash({_REVERSED})), 0), coalesce(sum(hash({_REVERSED})::HUGEINT), 0)")
_EMPTY = (0, 0, 0, 0, 0)
_EMPTY_VEC = (0, 0)
_BUFFER_ROWS = 4096
_KEYWORD_MEMORY_LIMIT = "256MB"
_UNIFIED_MEMORY_LIMIT = "768MB"
_FP_COLUMNS = ("source_id", "member_key", "source_field", "char_start", "char_end", "excerpt", "page", "page_at")
_IN_FLIGHT_STATS: ContextVar[dict[Path, dict] | None] = ContextVar("_IN_FLIGHT_STATS", default=None)


def combine(a, b):
    """Combine two order-independent multiset fingerprints (count, xor, sum, xor, sum)."""
    return (a[0] + b[0], a[1] ^ b[1], a[2] + b[2], a[3] ^ b[3], a[4] + b[4])


def _combine_vec(a, b):
    return (a[0] ^ b[0], a[1] + b[1])


def _pack_float16_vectors(vector_array, dimensions, *, return_f32=False):
    """Validate and pack a vector column into ``fixed_size_list<float16>[dimensions]``."""
    if vector_array.null_count:
        raise ValueError("Unified passage vectors cannot be null")
    if isinstance(vector_array, pa.ChunkedArray):
        vector_array = vector_array.combine_chunks()
    if pa.types.is_fixed_size_list(vector_array.type):
        if vector_array.type.list_size != dimensions:
            raise ValueError(f"Expected {dimensions}-d vectors, got fixed-size list of {vector_array.type.list_size}")
    else:
        lengths = pc.list_value_length(vector_array)
        if len(vector_array) and not pc.all(pc.equal(lengths, dimensions)).as_py():
            raise ValueError(f"Expected every passage vector to have length {dimensions}")
    flat = pc.list_flatten(vector_array)
    if flat.null_count:
        raise ValueError("Unified passage vectors cannot contain null elements")
    if not pa.types.is_float16(flat.type):
        flat = pc.cast(flat, pa.float16())
    flat_f32 = pc.cast(flat, pa.float32())
    if len(flat_f32) and not pc.all(pc.is_finite(flat_f32)).as_py():
        raise ValueError("Unified passage vectors must be finite")
    packed = pa.FixedSizeListArray.from_arrays(flat, dimensions)
    if return_f32:
        return packed, pa.FixedSizeListArray.from_arrays(flat_f32, dimensions)
    return packed


def _batch_fingerprints(db, base_table, packed_f32):
    """Compute exact order-independent DuckDB row + vector fingerprints on an in-memory Arrow batch."""
    fp_table = pa.table(
        {name: base_table.column(name) for name in _FP_COLUMNS}
        | {"vector": packed_f32},
    )
    db.register("_unified_fp_batch", fp_table)
    try:
        row = db.execute(
            f"SELECT {_FINGERPRINT}, "
            "coalesce(bit_xor(hash(vector)), 0), coalesce(sum(hash(vector)::HUGEINT), 0) "
            "FROM _unified_fp_batch"
        ).fetchone()
    finally:
        db.unregister("_unified_fp_batch")
    return tuple(int(v) for v in row[:5]), (int(row[5]), int(row[6]))


def _serving_unified(db, files, located, body_hashes, dimensions):
    """Single-pass scan of serving passages: row fingerprints, body SHA check, vector dim check & vector fingerprints."""
    rows = db.execute(
        f"SELECT source_id, member_key, {_FINGERPRINT}, "
        "min(text_sha256) FILTER (WHERE source_field = 'body'), "
        "max(text_sha256) FILTER (WHERE source_field = 'body'), "
        "count(*) FILTER (WHERE source_field = 'body'), "
        "count(text_sha256) FILTER (WHERE source_field = 'body'), "
        f"count(*) FILTER (WHERE vector IS NULL OR len(vector) <> {dimensions}), "
        "coalesce(bit_xor(hash(vector)), 0), "
        "coalesce(sum(hash(vector)::HUGEINT), 0) "
        "FROM read_parquet(?) GROUP BY source_id, member_key",
        [[str(p) for p in files]],
    ).fetchall()
    bad_vectors = 0
    per_document, per_doc_vectors = {}, {}
    for source_id, key, *values in rows:
        identity = (source_id, key)
        low, high, body_rows, body_hashed = values[5:9]
        bad_vectors += int(values[9])
        if low != high:
            raise ValueError(f"Passages for {key} cite more than one body text version")
        if body_rows and identity in body_hashes:
            expected_sha = body_hashes[identity]
            if (expected_sha is None and body_hashed != 0) or (
                expected_sha is not None and (body_hashed != body_rows or _hex(low) != expected_sha)
            ):
                raise ValueError(f"Passages for {key} cite a different body text version")
        per_document[identity] = tuple(int(v) for v in values[:5])
        per_doc_vectors[identity] = (int(values[10]), int(values[11]))
    missing = per_document.keys() - located.keys()
    if missing:
        raise ValueError(f"{len(missing)} passage documents are not in the prepared release, e.g. {min(missing)[1]}")
    uncovered = located.keys() - per_document.keys()
    if uncovered:
        raise ValueError(f"{len(uncovered)} prepared documents have no passages, e.g. {min(uncovered)[1]}")
    if bad_vectors:
        raise ValueError(f"{bad_vectors} serving passage rows have missing or non-{dimensions}-d vectors")
    return per_document, per_doc_vectors


def _stamp(path):
    stat = Path(path).stat()
    return [stat.st_ino, stat.st_size, stat.st_mtime_ns]


def _hex(value):
    return value.hex() if isinstance(value, (bytes, bytearray)) else value


def _connect(work, memory_limit, *, unified=False):
    config = {"threads": 1, "memory_limit": memory_limit, "preserve_insertion_order": False,
              "temp_directory": str(work)}
    if unified:
        # Flush wide vector batches sooner and keep all 256 archive partitions open.
        config.update(partitioned_write_flush_threshold=32768, partitioned_write_max_open_files=300)
    return duckdb.connect(config=config)


def _text_identity(text_sha256, title):
    return hashlib.blake2b(f"{_hex(text_sha256) or ''}\0{title or ''}".encode(), digest_size=16).hexdigest()


def _text_digest(keys, identities):
    digest = hashlib.blake2b(digest_size=16)
    for key in sorted(keys):
        digest.update(f"{key[0]}\0{key[1]}\0{identities[key]}\n".encode())
    return digest.hexdigest()


def _passage_fields_digest(keys, document_fields, doc_citation_digests=None):
    digest = hashlib.blake2b(digest_size=16)
    for key in sorted(keys):
        committees, date = document_fields[key]
        value = [*key, committees, date.isoformat() if date is not None else None]
        if doc_citation_digests is not None:
            value.append(doc_citation_digests[key])
        digest.update(json.dumps(value, separators=(",", ":")).encode() + b"\n")
    return digest.hexdigest()


def _validate_passage_cited_reference(values, doc_cited_set, path_name, identity):
    """Verify passage-local cited_reference matches SpicyEngine passages.py invariants."""
    if not isinstance(values, list):
        raise ValueError(f"{path_name}: passage cited_reference must be a list for {identity}")
    if len(values) > MAX_CITED_REFERENCES:
        raise ValueError(f"{path_name}: passage cited_reference exceeds {MAX_CITED_REFERENCES} entries for {identity}")
    if len(set(values)) != len(values):
        raise ValueError(f"{path_name}: passage cited_reference contains duplicates for {identity}")
    for item in values:
        if not isinstance(item, str) or not (1 <= len(item) <= MAX_SELECTOR_CHARS) or "\x00" in item:
            raise ValueError(f"{path_name}: invalid passage cited_reference entry {item!r} for {identity}")
        if item not in doc_cited_set:
            raise ValueError(
                f"{path_name}: passage cited_reference {item!r} is absent from prepared document {identity}"
            )


def _detect_prepared_citations(prepared, include_cited_reference=None):
    """Determine whether prepared shards carry cited_reference and citation_occurrences."""
    parts = sorted(Path(prepared).glob("*.parquet"))
    if not parts:
        raise ValueError(f"No prepared document shards in {prepared}")
    flags = []
    for part in parts:
        schema = pq.read_schema(part)
        has_refs = "cited_reference" in schema.names
        has_occ = "citation_occurrences" in schema.names
        if has_refs != has_occ:
            raise ValueError(f"Prepared shard {part.name} must carry both cited_reference and citation_occurrences")
        if has_refs:
            if schema.field("cited_reference").type != _CITED_REFERENCE_FIELD.type:
                raise ValueError(f"Prepared shard {part.name} must carry cited_reference as {_CITED_REFERENCE_FIELD.type}")
            if schema.field("citation_occurrences").type != pa.string():
                raise ValueError(f"Prepared shard {part.name} must carry citation_occurrences as string")
        flags.append(has_refs)
    if len(set(flags)) != 1:
        raise ValueError("Prepared shards disagree on cited_reference and citation_occurrences columns")
    has_citations = flags[0]
    if include_cited_reference is True and not has_citations:
        raise ValueError("Prepared shards lack required cited_reference and citation_occurrences columns")
    if include_cited_reference is False:
        return False
    return has_citations


def _fsync_dir(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _documents(prepared, *, include_passage_fields=False, include_cited_reference=False):
    """Read each prepared document identity and the fields needed to verify reuse."""
    parts = sorted(Path(prepared).glob("*.parquet"))
    if not parts:
        raise ValueError(f"No prepared document shards in {prepared}")
    located, identities, body_hashes, document_fields = {}, {}, {}, {}
    doc_cited_sets = {} if include_cited_reference else None
    doc_citation_digests = {} if include_cited_reference else None
    columns = ["source_id", "member_key", "text_sha256", "title"]
    if include_passage_fields:
        columns += _PASSAGE_FIELD_SCHEMA.names
    for part in parts:
        if include_passage_fields or include_cited_reference:
            schema = pq.read_schema(part)
            if include_passage_fields:
                for field in _PASSAGE_FIELD_SCHEMA:
                    if field.name not in schema.names or schema.field(field.name).type != field.type:
                        raise ValueError(f"Prepared shard {part.name} must carry {field.name} as {field.type}")
            if include_cited_reference:
                if ("cited_reference" not in schema.names
                        or schema.field("cited_reference").type != _CITED_REFERENCE_FIELD.type):
                    raise ValueError(
                        f"Prepared shard {part.name} must carry cited_reference as {_CITED_REFERENCE_FIELD.type}"
                    )
                if "citation_occurrences" not in schema.names or schema.field("citation_occurrences").type != pa.string():
                    raise ValueError(f"Prepared shard {part.name} must carry citation_occurrences as string")
        table = pq.read_table(part, columns=columns)
        for source_id, key, text_sha256, title, *fields in zip(*(table[c].to_pylist() for c in columns),
                                                              strict=True):
            identity = (source_id, key)
            if not source_id or not key:
                raise ValueError(f"Prepared shard {part.name} has a missing document identity")
            if identity in located:
                raise ValueError(f"Duplicate prepared document {identity}")
            located[identity] = part
            identities[identity] = _text_identity(text_sha256, title)
            body_hashes[identity] = _hex(text_sha256)
            if include_passage_fields:
                document_fields[identity] = tuple(fields)
        if include_cited_reference:
            # Stream citation_occurrences in bounded batches so multi-MB JSON strings are never retained in RAM.
            cit_cols = ["source_id", "member_key", "cited_reference", "citation_occurrences"]
            for batch in pq.ParquetFile(part).iter_batches(batch_size=256, columns=cit_cols):
                for source_id, key, refs, occ_json in zip(*(batch.column(c).to_pylist() for c in cit_cols), strict=True):
                    identity = (source_id, key)
                    ref_list = list(refs) if refs is not None else []
                    doc_cited_sets[identity] = frozenset(ref_list)
                    payload = json.dumps(ref_list, separators=(",", ":"), ensure_ascii=False) + "\0" + (occ_json or "")
                    doc_citation_digests[identity] = hashlib.blake2b(payload.encode("utf-8"), digest_size=16).hexdigest()
    return located, identities, body_hashes, document_fields, doc_cited_sets, doc_citation_digests


def _serving(db, files, located, body_hashes):
    """Fingerprint the serving passages per document, without reading the vectors."""
    rows = db.execute(
        f"SELECT source_id, member_key, {_FINGERPRINT}, "
        "min(text_sha256) FILTER (WHERE source_field = 'body'), "
        "max(text_sha256) FILTER (WHERE source_field = 'body'), "
        "count(*) FILTER (WHERE source_field = 'body'), "
        "count(text_sha256) FILTER (WHERE source_field = 'body') "
        "FROM read_parquet(?) GROUP BY source_id, member_key", [[str(p) for p in files]]).fetchall()
    per_document = {}
    for source_id, key, *values in rows:
        identity = (source_id, key)
        low, high, body_rows, body_hashed = values[5:]
        if low != high:
            raise ValueError(f"Passages for {key} cite more than one body text version")
        if body_rows and identity in body_hashes:
            expected_sha = body_hashes[identity]
            if (expected_sha is None and body_hashed != 0) or (
                expected_sha is not None and (body_hashed != body_rows or _hex(low) != expected_sha)
            ):
                raise ValueError(f"Passages for {key} cite a different body text version")
        per_document[identity] = tuple(int(v) for v in values[:5])
    missing = per_document.keys() - located.keys()
    if missing:
        raise ValueError(f"{len(missing)} passage documents are not in the prepared release, e.g. {min(missing)[1]}")
    uncovered = located.keys() - per_document.keys()
    if uncovered:
        raise ValueError(f"{len(uncovered)} prepared documents have no passages, e.g. {min(uncovered)[1]}")
    return per_document


def _reusable(previous, per_document, identities):
    """Yield previous files whose stamp, permissions, passages and document texts all still match."""
    path = Path(previous) / MANIFEST
    if not path.is_file():
        return
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("format") != FORMAT or manifest.get("duckdb") != duckdb.__version__:
        return
    for entry in manifest["files"]:
        source = Path(previous) / entry["name"]
        if source.is_symlink() or not source.is_file():
            continue
        source_stat = source.stat()
        if not (source_stat.st_mode & stat.S_IROTH) or _stamp(source) != entry["stamp"]:
            continue
        table = pq.read_table(source, columns=["source_id", "member_key"])
        keys = set(zip(table["source_id"].to_pylist(), table["member_key"].to_pylist(), strict=True))
        if len(keys) != entry["documents"] or not keys <= per_document.keys():
            continue
        fingerprint = _EMPTY
        for key in keys:
            fingerprint = combine(fingerprint, per_document[key])
        if list(fingerprint) == entry["fingerprint"] and _text_digest(keys, identities) == entry["text_digest"]:
            yield source, entry, keys


def _char_pages(body, offsets):
    raw = body.encode()
    if offsets[0] != 0 or offsets != sorted(offsets) or offsets[-1] > len(raw):
        raise ValueError("Invalid physical page offsets")
    chars = [0]
    for start, end in zip(offsets, offsets[1:]):
        chars.append(chars[-1] + len(raw[start:end].decode()))
    return chars


def _keyword_rows(document, spans):
    """Slice each passage's text from its document, checking every coordinate the index relies on."""
    key = document["member_key"]
    body, title = document["body"] or "", document["title"] or ""
    offsets = document["page_offsets"] or []
    char_pages, seen = None, set()
    for field, text_sha256, start, end, excerpt, page, page_at in spans:
        if field not in TEXT_FIELDS:
            raise ValueError(f"Unsupported passage field {field!r} for {key}")
        if (field, start, end) in seen:
            raise ValueError(f"Duplicate passage {(key, field, start, end)}")
        seen.add((field, start, end))
        source = body if field == "body" else title
        if start is None or end is None or not 0 <= start < end <= len(source) or end - start > MAX_CHARS:
            raise ValueError(f"Passage range ({start}, {end}) is invalid for {key} {field}")
        if field == "body" and _hex(text_sha256) != _hex(document["text_sha256"]):
            raise ValueError(f"Passages for {key} cite a different body text version")
        text = source[start:end]
        if not excerpt or len(excerpt) > min(MAX_EXCERPT_CHARS, end - start) or excerpt not in text:
            raise ValueError(f"Excerpt is not a verbatim part of passage {key} {field} [{start}:{end}]")
        if field == "body" and offsets:
            char_pages = char_pages or _char_pages(body, offsets)
            anchor = start
            while anchor + 1 < end and body[anchor].isspace():
                anchor += 1
            expected = bisect_right(char_pages, anchor)
            expected_at = len(body[char_pages[expected - 1]:anchor].encode())
            if (page, page_at) != (expected, expected_at):
                raise ValueError(f"Page anchor ({page}, {page_at}) differs from ({expected}, {expected_at}) for {key}")
        elif page is not None or page_at is not None:
            raise ValueError(f"Unexpected page anchor for {key} {field}")
        yield dict(source_id=document["source_id"], member_key=key, source_field=field, char_start=start,
                   char_end=end, page=page, page_at=page_at, excerpt=excerpt, text=text)


class _Writer:
    """Write keyword rows in bounded row groups to a partial file."""

    def __init__(self, path):
        self.path, self.rows, self.buffer = path, 0, []
        self.writer = pq.ParquetWriter(path.with_suffix(".partial"), KEYWORD_SCHEMA, compression="zstd",
                                       compression_level=2,
                                       use_dictionary=["source_id", "member_key", "source_field"])

    def write(self, rows):
        for row in rows:
            self.buffer.append(row)
            if len(self.buffer) >= _BUFFER_ROWS:
                self.flush()

    def flush(self):
        if self.buffer:
            self.writer.write_table(pa.Table.from_pylist(self.buffer, schema=KEYWORD_SCHEMA))
            self.rows += len(self.buffer)
            self.buffer.clear()

    def close(self):
        self.flush()
        self.writer.close()
        partial = self.path.with_suffix(".partial")
        with partial.open("rb") as stream:
            os.fsync(stream.fileno())
        os.chmod(partial, 0o444)
        os.replace(partial, self.path)


def _fill(writer, shard, routes):
    """Append the keyword rows of one prepared shard's routed documents."""
    routed = pq.read_table(sorted((routes / f"part={shard.stem}").glob("*.parquet")),
                           columns=["source_id", "member_key", *SPAN_COLUMNS])
    spans = {}
    for source_id, key, *span in zip(*(routed[c].to_pylist() for c in routed.column_names), strict=True):
        spans.setdefault((source_id, key), []).append(tuple(span))
    del routed
    for batch in pq.ParquetFile(shard).iter_batches(batch_size=16, columns=DOC_COLUMNS):
        for document in batch.to_pylist():
            document_spans = spans.pop((document["source_id"], document["member_key"]), None)
            if document_spans is not None:
                writer.write(_keyword_rows(document, document_spans))
    if spans:
        raise ValueError(f"{len(spans)} routed documents are missing from {shard.name}")


def _build(db, files, located, pending, staging, work, delta_name):
    """Route pending documents' passages by prepared shard, then slice each shard's texts once.

    A full build writes one file per prepared shard; an incremental build writes ``delta_name``.
    """
    routes = work / "routes"
    db.register("pending_documents", pa.table({
        "source_id": [k[0] for k in pending], "member_key": [k[1] for k in pending],
        "part": [located[k].stem for k in pending]}))
    target = str(routes).replace("'", "''")
    db.execute(
        "COPY (SELECT p.part, s.source_id, s.member_key, " + ", ".join(f"s.{c}" for c in SPAN_COLUMNS) +
        " FROM read_parquet(?) s JOIN pending_documents p USING (source_id, member_key)) "
        f"TO '{target}' (FORMAT parquet, PARTITION_BY (part))", [[str(p) for p in files]])
    db.unregister("pending_documents")
    shards = sorted({located[k] for k in pending})
    groups = [(delta_name, shards)] if delta_name else [(f"{s.stem}.parquet", [s]) for s in shards]
    written = []
    for name, members in groups:
        writer = _Writer(staging / name)
        try:
            for shard in members:
                _fill(writer, shard, routes)
        except BaseException:
            writer.writer.close()
            raise
        writer.close()
        written.append(staging / name)
    return written


def _verify(db, path):
    """Read a written file back and return its fingerprint and documents after checking every row."""
    if not pq.read_schema(path).equals(KEYWORD_SCHEMA):
        raise ValueError(f"Unexpected keyword schema in {path.name}")
    row = db.execute(
        f"SELECT {_FINGERPRINT}, "
        "count(*) - count(DISTINCT (source_id, member_key, source_field, char_start, char_end)), "
        f"count(*) FILTER (WHERE source_field IS NULL OR source_field NOT IN ('body', 'title') "
        f"OR char_start IS NULL OR char_end IS NULL OR char_start < 0 OR char_end <= char_start "
        f"OR char_end - char_start > {MAX_CHARS} OR excerpt IS NULL OR length(excerpt) < 1 "
        f"OR length(excerpt) > least({MAX_EXCERPT_CHARS}, char_end - char_start) "
        "OR (page IS NULL) <> (page_at IS NULL) OR page < 1 OR page_at < 0), "
        "count(*) FILTER (WHERE text IS NULL OR length(text) <> char_end - char_start OR strpos(text, excerpt) = 0) "
        "FROM read_parquet(?)", [str(path)]).fetchone()
    fingerprint, duplicates, invalid, mismatched = tuple(int(v) for v in row[:5]), *row[5:]
    if duplicates or invalid or mismatched:
        raise ValueError(f"{path.name}: {duplicates} duplicate, {invalid} invalid and {mismatched} mismatched rows")
    table = pq.read_table(path, columns=["source_id", "member_key"])
    return fingerprint, set(zip(table["source_id"].to_pylist(), table["member_key"].to_pylist(), strict=True))


class _UnifiedWriter:
    """Write unified keyword + float16-vector rows in bounded row groups and accumulate fingerprints in-flight."""

    def __init__(self, path, dimensions, *, db=None, document_fields=None, doc_cited_sets=None):
        self.path, self.dimensions, self.rows = path, dimensions, 0
        self.include_cited_reference = doc_cited_sets is not None
        self.text_schema = (
            _UNIFIED_TEXT_SCHEMA_WITH_CITATIONS if self.include_cited_reference else _UNIFIED_TEXT_SCHEMA
        )
        self.schema = unified_schema(dimensions, include_cited_reference=self.include_cited_reference)
        self.row_buffer, self.vec_chunks = [], []
        self._db, self._owned_db = db, None
        self.document_fields = document_fields
        self.doc_cited_sets = doc_cited_sets
        self.fingerprint = _EMPTY
        self.vector_fingerprint = _EMPTY_VEC
        self.keys = set()
        self._seen_passages = set()
        self.writer = pq.ParquetWriter(
            path.with_suffix(".partial"), self.schema, compression="zstd", compression_level=2,
            use_dictionary=["source_id", "member_key", "source_field"])

    def _fp_db(self):
        if self._db is not None:
            return self._db
        if self._owned_db is None:
            self._owned_db = duckdb.connect(":memory:", config={"threads": 1})
        return self._owned_db

    def write(self, rows, vectors):
        if not rows:
            return
        self.row_buffer.extend(rows)
        self.vec_chunks.append(vectors)
        if len(self.row_buffer) >= _BUFFER_ROWS:
            self.flush()

    def flush(self):
        if self.row_buffer:
            for row in self.row_buffer:
                identity = (row["source_id"], row["member_key"])
                if self.document_fields is not None:
                    actual_fields = tuple(row[name] for name in _PASSAGE_FIELD_SCHEMA.names)
                    if self.document_fields.get(identity) != actual_fields:
                        raise ValueError(f"{self.path.name}: passage fields differ from the prepared document {identity}")
                if self.doc_cited_sets is not None:
                    if identity not in self.doc_cited_sets:
                        raise ValueError(f"{self.path.name}: missing prepared document citations for {identity}")
                    _validate_passage_cited_reference(
                        row.get("cited_reference"), self.doc_cited_sets[identity], self.path.name, identity,
                    )
                passage_key = (
                    row["source_id"], row["member_key"], row["source_field"], row["char_start"], row["char_end"],
                )
                if passage_key in self._seen_passages:
                    raise ValueError(f"{self.path.name}: duplicate passage {passage_key}")
                self._seen_passages.add(passage_key)
                self.keys.add(identity)
            base = pa.Table.from_pylist(self.row_buffer, schema=self.text_schema)
            packed, packed_f32 = _pack_float16_vectors(
                pa.chunked_array(self.vec_chunks), self.dimensions, return_f32=True,
            )
            batch_fp, batch_vec_fp = _batch_fingerprints(self._fp_db(), base, packed_f32)
            self.fingerprint = combine(self.fingerprint, batch_fp)
            self.vector_fingerprint = _combine_vec(self.vector_fingerprint, batch_vec_fp)
            table = base.append_column(self.schema.field("vector"), packed)
            self.writer.write_table(table)
            self.rows += len(self.row_buffer)
            self.row_buffer.clear()
            self.vec_chunks.clear()

    def in_flight_stats(self):
        return dict(
            rows=self.rows,
            fingerprint=self.fingerprint,
            vector_fingerprint=self.vector_fingerprint,
            keys=set(self.keys),
        )

    def _close_owned_db(self):
        if self._owned_db is not None:
            self._owned_db.close()
            self._owned_db = None

    def close(self):
        try:
            self.flush()
            self.writer.close()
            partial = self.path.with_suffix(".partial")
            with partial.open("rb") as stream:
                os.fsync(stream.fileno())
            os.chmod(partial, 0o444)
            os.replace(partial, self.path)
        finally:
            self._close_owned_db()


def _fill_unified(writer, shard, routes, document_fields, *, include_cited_reference=False):
    """Append unified keyword + vector rows of one prepared shard's routed documents."""
    routed = pq.read_table(sorted((routes / f"part={shard.stem}").glob("*.parquet")),
                           columns=["source_id", "member_key", *SPAN_COLUMNS, "vector"])
    vec_col = routed["vector"].combine_chunks()
    meta_cols = [routed[c].to_pylist() for c in ("source_id", "member_key", *SPAN_COLUMNS)]
    spans, positions = {}, {}
    for idx, (source_id, key, *span) in enumerate(zip(*meta_cols, strict=True)):
        doc_key = (source_id, key)
        spans.setdefault(doc_key, []).append(tuple(span))
        positions.setdefault(doc_key, []).append(idx)
    del routed, meta_cols
    doc_columns = [*DOC_COLUMNS, "citation_occurrences"] if include_cited_reference else DOC_COLUMNS
    project = None
    if include_cited_reference:
        from spicy_docs_citations.engine_evidence import project_passage_citations

        project = project_passage_citations
    for batch in pq.ParquetFile(shard).iter_batches(batch_size=16, columns=doc_columns):
        for document in batch.to_pylist():
            doc_key = (document["source_id"], document["member_key"])
            document_spans = spans.pop(doc_key, None)
            if document_spans is not None:
                doc_indices = positions.pop(doc_key)
                fields = dict(zip(_PASSAGE_FIELD_SCHEMA.names, document_fields[doc_key], strict=True))
                base_rows = list(_keyword_rows(document, document_spans))
                if include_cited_reference:
                    projected = project(document.get("citation_occurrences") or "[]", base_rows)
                    rows = [
                        row | fields | {"cited_reference": refs}
                        for row, refs in zip(base_rows, projected, strict=True)
                    ]
                else:
                    rows = [row | fields for row in base_rows]
                writer.write(rows, vec_col.take(pa.array(doc_indices, type=pa.int64())))
    if spans:
        raise ValueError(f"{len(spans)} routed documents are missing from {shard.name}")


def _build_unified(db, files, located, pending, staging, work, delta_name, dimensions, document_fields,
                   *, doc_cited_sets=None):
    """Route pending documents' passages + vectors by prepared shard, then write unified shards."""
    routes = work / "routes"
    db.register("pending_documents", pa.table({
        "source_id": [k[0] for k in pending], "member_key": [k[1] for k in pending],
        "part": [located[k].stem for k in pending]}))
    target = str(routes).replace("'", "''")
    # Small row groups let each partition flush before the routing COPY finishes.
    db.execute(
        "COPY (SELECT p.part, s.source_id, s.member_key, "
        + ", ".join(f"s.{c}" for c in SPAN_COLUMNS)
        + ", s.vector FROM read_parquet(?) s JOIN pending_documents p USING (source_id, member_key)) "
        f"TO '{target}' (FORMAT parquet, PARTITION_BY (part), ROW_GROUP_SIZE 2048)", [[str(p) for p in files]])
    db.unregister("pending_documents")
    shards = sorted({located[k] for k in pending})
    groups = [(delta_name, shards)] if delta_name else [(f"{s.stem}.parquet", [s]) for s in shards]
    stats_sink = _IN_FLIGHT_STATS.get()
    written = []
    for name, members in groups:
        target_path = staging / name
        writer = _UnifiedWriter(
            target_path, dimensions, db=db, document_fields=document_fields, doc_cited_sets=doc_cited_sets,
        )
        try:
            for shard in members:
                _fill_unified(
                    writer, shard, routes, document_fields, include_cited_reference=doc_cited_sets is not None,
                )
        except BaseException:
            writer.writer.close()
            writer._close_owned_db()
            raise
        writer.close()
        if stats_sink is not None:
            stats_sink[target_path] = writer.in_flight_stats()
        written.append(target_path)
    return written


def _verify_unified_footer(path, dimensions, in_flight, identities, document_fields, *, doc_citation_digests=None):
    """Verify written unified Parquet via footer schema/row-count metadata + in-flight fingerprints (0 data readbacks)."""
    expected_schema = unified_schema(dimensions, include_cited_reference=doc_citation_digests is not None)
    pf = pq.ParquetFile(path)
    if not pf.schema_arrow.equals(expected_schema):
        raise ValueError(f"Unexpected unified passage schema in {path.name}")
    fingerprint = in_flight["fingerprint"]
    vec_fp = in_flight["vector_fingerprint"]
    keys = in_flight["keys"]
    if pf.metadata.num_rows != in_flight["rows"] or pf.metadata.num_rows != fingerprint[0]:
        raise ValueError(
            f"{path.name}: footer row count {pf.metadata.num_rows} differs from in-flight {in_flight['rows']}"
        )
    return dict(
        name=path.name, rows=fingerprint[0], documents=len(keys),
        fingerprint=list(fingerprint), text_digest=_text_digest(keys, identities),
        passage_fields_digest=_passage_fields_digest(keys, document_fields, doc_citation_digests),
        vector_fingerprint=list(vec_fp), stamp=_stamp(path)), keys


def _verify_unified(db, path, dimensions, identities, document_fields, *, doc_cited_sets=None,
                    doc_citation_digests=None):
    """Read a written unified file back and verify schema, metadata, text, citations, and float16 vectors."""
    include_citations = doc_cited_sets is not None
    expected_schema = unified_schema(dimensions, include_cited_reference=include_citations)
    if not pq.read_schema(path).equals(expected_schema):
        raise ValueError(f"Unexpected unified passage schema in {path.name}")
    row = db.execute(
        f"SELECT {_FINGERPRINT}, "
        "count(*) - count(DISTINCT (source_id, member_key, source_field, char_start, char_end)), "
        f"count(*) FILTER (WHERE source_field IS NULL OR source_field NOT IN ('body', 'title') "
        f"OR char_start IS NULL OR char_end IS NULL OR char_start < 0 OR char_end <= char_start "
        f"OR char_end - char_start > {MAX_CHARS} OR excerpt IS NULL OR length(excerpt) < 1 "
        f"OR length(excerpt) > least({MAX_EXCERPT_CHARS}, char_end - char_start) "
        "OR (page IS NULL) <> (page_at IS NULL) OR page < 1 OR page_at < 0), "
        "count(*) FILTER (WHERE text IS NULL OR length(text) <> char_end - char_start OR strpos(text, excerpt) = 0), "
        f"count(*) FILTER (WHERE vector IS NULL OR len(vector) <> {dimensions}), "
        "coalesce(bit_xor(hash(vector)), 0), coalesce(sum(hash(vector)::HUGEINT), 0) "
        "FROM read_parquet(?)", [str(path)]).fetchone()
    fingerprint = tuple(int(v) for v in row[:5])
    duplicates, invalid, mismatched, bad_vectors = row[5:9]
    vec_fp = (int(row[9]), int(row[10]))
    if duplicates or invalid or mismatched or bad_vectors:
        raise ValueError(
            f"{path.name}: {duplicates} duplicate, {invalid} invalid, {mismatched} text-mismatched, "
            f"and {bad_vectors} bad-vector rows"
        )
    keys = set()
    fields = ["source_id", "member_key", *_PASSAGE_FIELD_SCHEMA.names]
    read_cols = [*fields, "cited_reference", "vector"] if include_citations else [*fields, "vector"]
    for batch in pq.ParquetFile(path).iter_batches(batch_size=_BUFFER_ROWS, columns=read_cols):
        _pack_float16_vectors(batch.column("vector"), dimensions)
        if include_citations:
            cited_col = batch.column("cited_reference").to_pylist()
            for idx, (source_id, key, *values) in enumerate(zip(*(batch.column(c).to_pylist() for c in fields), strict=True)):
                identity = (source_id, key)
                if document_fields.get(identity) != tuple(values):
                    raise ValueError(f"{path.name}: passage fields differ from the prepared document {identity}")
                if identity not in doc_cited_sets:
                    raise ValueError(f"{path.name}: missing prepared document citations for {identity}")
                _validate_passage_cited_reference(cited_col[idx], doc_cited_sets[identity], path.name, identity)
                keys.add(identity)
        else:
            for source_id, key, *values in zip(*(batch.column(c).to_pylist() for c in fields), strict=True):
                identity = (source_id, key)
                if document_fields.get(identity) != tuple(values):
                    raise ValueError(f"{path.name}: passage fields differ from the prepared document {identity}")
                keys.add(identity)
    return dict(
        name=path.name, rows=fingerprint[0], documents=len(keys),
        fingerprint=list(fingerprint), text_digest=_text_digest(keys, identities),
        passage_fields_digest=_passage_fields_digest(keys, document_fields, doc_citation_digests),
        vector_fingerprint=list(vec_fp), stamp=_stamp(path)), keys


def _reusable_unified(previous, per_document, identities, per_doc_vectors, schema, schema_sha256,
                      document_fields, *, doc_citation_digests=None):
    """Yield previous unified files whose stamp, permissions, coordinates, texts, and vectors all match."""
    path = Path(previous) / MANIFEST
    if not path.is_file():
        return
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (manifest.get("format") != FORMAT or manifest.get("layout") != LAYOUT_UNIFIED
            or manifest.get("schema_sha256") != schema_sha256
            or manifest.get("duckdb") != duckdb.__version__):
        return
    for entry in manifest["files"]:
        source = Path(previous) / entry["name"]
        if source.is_symlink() or not source.is_file():
            continue
        source_stat = source.stat()
        if not (source_stat.st_mode & stat.S_IROTH) or _stamp(source) != entry["stamp"]:
            continue
        if not pq.read_schema(source).equals(schema):
            continue
        table = pq.read_table(source, columns=["source_id", "member_key"])
        keys = set(zip(table["source_id"].to_pylist(), table["member_key"].to_pylist(), strict=True))
        if len(keys) != entry["documents"] or not keys <= per_document.keys():
            continue
        fingerprint, vec_fp = _EMPTY, _EMPTY_VEC
        for key in keys:
            fingerprint = combine(fingerprint, per_document[key])
            vec_fp = _combine_vec(vec_fp, per_doc_vectors[key])
        if (list(fingerprint) == entry["fingerprint"]
                and _text_digest(keys, identities) == entry["text_digest"]
                and _passage_fields_digest(keys, document_fields, doc_citation_digests) == entry.get("passage_fields_digest")
                and list(vec_fp) == entry.get("serving_vector_fingerprint")):
            yield source, entry, keys


def _existing(output, release_id, serving_stamps, *, layout=None, dimensions=None, unified_inputs=None):
    """Return a completed build of the same inputs; refuse any other directory at ``output``."""
    manifest = json.loads((output / MANIFEST).read_text(encoding="utf-8")) if (output / MANIFEST).is_file() else {}
    if (manifest.get("format") == FORMAT and manifest.get("release_id") == release_id
            and (layout is None or manifest.get("layout", LAYOUT_DUAL) == layout)
            and (dimensions is None or manifest.get("dimensions") == dimensions)
            and all(manifest.get(key) == value for key, value in (unified_inputs or {}).items())
            and manifest.get("serving") == serving_stamps
            and {p.name for p in output.glob("*.parquet")} == {f["name"] for f in manifest["files"]}
            and all(_stamp(output / f["name"]) == f["stamp"] for f in manifest["files"])):
        return manifest
    raise ValueError(f"{output} already exists for different inputs; choose a new output directory")


def stamp_keywords_manifest(serving, prepared, output, *, release_id, expected_passages=None,
                            expected_documents=None, memory_limit=_KEYWORD_MEMORY_LIMIT):
    """Verify an existing keyword Parquet directory and atomically seed ``manifest.json`` in place.

    Never rewrites existing Parquet files. Once stamped, subsequent ``ensure_keywords(..., previous=...)``
    runs can hard-link unchanged files directly.
    """
    serving, prepared, output = Path(serving), Path(prepared), Path(output)
    if not output.is_dir():
        raise ValueError(f"Keyword directory does not exist: {output}")
    serving_files = sorted(serving.glob("*.parquet"))
    if not serving_files:
        raise ValueError(f"No passage Parquet files in {serving}")
    serving_stamps = [[p.name, *_stamp(p)] for p in serving_files]
    if (output / MANIFEST).exists():
        return _existing(output, release_id, serving_stamps, layout=LAYOUT_DUAL)
    kw_files = sorted(output.glob("*.parquet"))
    if not kw_files:
        raise ValueError(f"No keyword Parquet files in {output}")
    work = output.parent / f".{output.name}.stamp-{os.getpid()}"
    work.mkdir()
    try:
        located, identities, body_hashes, *_ = _documents(prepared)
        with closing(_connect(work, memory_limit)) as db:
            per_document = _serving(db, serving_files, located, body_hashes)
            total = _EMPTY
            for fingerprint in per_document.values():
                total = combine(total, fingerprint)
            if expected_passages is not None and total[0] != expected_passages:
                raise ValueError(f"Serving holds {total[0]} passages, not the declared {expected_passages}")
            if expected_documents is not None and len(per_document) != expected_documents:
                raise ValueError(f"Serving covers {len(per_document)} documents, not the declared {expected_documents}")
            entries, covered, combined = [], set(), _EMPTY
            for path in kw_files:
                if path.is_symlink():
                    raise ValueError(f"Refusing to stamp symlinked keyword file: {path.name}")
                if not (path.stat().st_mode & stat.S_IROTH):
                    raise ValueError(f"Keyword file is not world-readable: {path.name}")
                fingerprint, keys = _verify(db, path)
                if keys & covered:
                    raise ValueError(f"{path.name} repeats documents held by another keyword file")
                covered |= keys
                combined = combine(combined, fingerprint)
                entries.append(dict(name=path.name, rows=fingerprint[0], documents=len(keys),
                                    fingerprint=list(fingerprint), text_digest=_text_digest(keys, identities),
                                    stamp=_stamp(path)))
        if combined != total or covered != per_document.keys():
            raise ValueError("Existing keyword passages differ from the serving passages")
        manifest = dict(format=FORMAT, release_id=release_id, duckdb=duckdb.__version__, passages=total[0],
                        documents=len(per_document), fingerprint=list(total), serving=serving_stamps,
                        reused=0, files=sorted(entries, key=lambda e: e["name"]))
        tmp_manifest = output / f".{MANIFEST}.tmp-{os.getpid()}"
        try:
            tmp_manifest.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            with tmp_manifest.open("rb") as stream:
                os.fsync(stream.fileno())
            os.chmod(tmp_manifest, 0o444)
            os.replace(tmp_manifest, output / MANIFEST)
            _fsync_dir(output)
        finally:
            tmp_manifest.unlink(missing_ok=True)
        return manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _check_unified_counts(passages, documents, expected_passages, expected_documents):
    if expected_passages is not None and passages != expected_passages:
        raise ValueError(f"Serving holds {passages} passages, not the declared {expected_passages}")
    if expected_documents is not None and documents != expected_documents:
        raise ValueError(f"Serving covers {documents} documents, not the declared {expected_documents}")


def _assemble_unified(db, files, located, identities, body_hashes, document_fields, staging, work,
                      release_id, dimensions, previous, expected_passages, expected_documents,
                      schema, schema_sha256, *, deep_verify=False, doc_cited_sets=None, doc_citation_digests=None):
    serving_is_fp16 = True
    for p in files:
        serving_schema = pq.read_schema(p)
        if "vector" not in serving_schema.names:
            raise ValueError(f"Serving file {p.name} lacks required vector column")
        vec_type = serving_schema.field("vector").type
        if not (pa.types.is_list(vec_type) or pa.types.is_fixed_size_list(vec_type)):
            raise ValueError(f"Serving file {p.name} vector column must be a list or fixed-size list")
        if not pa.types.is_float16(vec_type.value_type):
            serving_is_fp16 = False
    per_document, per_doc_vectors = _serving_unified(db, files, located, body_hashes, dimensions)
    total, total_vec = _EMPTY, _EMPTY_VEC
    for doc_key, fingerprint in per_document.items():
        total = combine(total, fingerprint)
        total_vec = _combine_vec(total_vec, per_doc_vectors[doc_key])
    _check_unified_counts(total[0], len(per_document), expected_passages, expected_documents)

    entries, covered, combined, combined_vec = [], set(), _EMPTY, _EMPTY_VEC
    for source, entry, keys in (
        _reusable_unified(
            previous, per_document, identities, per_doc_vectors, schema, schema_sha256, document_fields,
            doc_citation_digests=doc_citation_digests,
        )
        if previous else ()
    ):
        if keys & covered:
            continue
        try:
            os.link(source, staging / entry["name"])
        except OSError:
            continue
        covered |= keys
        combined = combine(combined, tuple(entry["fingerprint"]))
        combined_vec = _combine_vec(combined_vec, tuple(entry["serving_vector_fingerprint"]))
        entries.append(entry | {"reused_from": str(source)})
    pending = sorted(per_document.keys() - covered)
    if pending:
        name = None
        if entries:
            taken = {e["name"] for e in entries}
            name = next(n for n in (f"delta-{release_id[:12]}{s}.parquet" for s in ("", *range(1, 1000)))
                        if n not in taken)
        in_flight_stats = {}
        token = _IN_FLIGHT_STATS.set(in_flight_stats)
        try:
            if doc_cited_sets is not None:
                written_paths = _build_unified(
                    db, files, located, pending, staging, work, name, dimensions, document_fields,
                    doc_cited_sets=doc_cited_sets,
                )
            else:
                written_paths = _build_unified(
                    db, files, located, pending, staging, work, name, dimensions, document_fields,
                )
        finally:
            _IN_FLIGHT_STATS.reset(token)
        for path in written_paths:
            if deep_verify or path not in in_flight_stats:
                entry, keys = _verify_unified(
                    db, path, dimensions, identities, document_fields,
                    doc_cited_sets=doc_cited_sets, doc_citation_digests=doc_citation_digests,
                )
                if path in in_flight_stats:
                    fast_entry, fast_keys = _verify_unified_footer(
                        path, dimensions, in_flight_stats[path], identities, document_fields,
                        doc_citation_digests=doc_citation_digests,
                    )
                    if fast_entry != entry or fast_keys != keys:
                        raise ValueError(f"Deep audit mismatch against in-flight fingerprints in {path.name}")
            else:
                entry, keys = _verify_unified_footer(
                    path, dimensions, in_flight_stats[path], identities, document_fields,
                    doc_citation_digests=doc_citation_digests,
                )
            if keys & covered:
                raise ValueError(f"{path.name} repeats documents held by another unified file")
            expected_file_vec_fp = _EMPTY_VEC
            for doc_key in keys:
                expected_file_vec_fp = _combine_vec(expected_file_vec_fp, per_doc_vectors[doc_key])
            if serving_is_fp16 and tuple(entry["vector_fingerprint"]) != expected_file_vec_fp:
                raise ValueError(f"Unified vector fingerprint mismatch in {path.name}")
            entry["serving_vector_fingerprint"] = list(expected_file_vec_fp)
            covered |= keys
            combined = combine(combined, tuple(entry["fingerprint"]))
            combined_vec = _combine_vec(combined_vec, expected_file_vec_fp)
            entries.append(entry)
    if combined != total or combined_vec != total_vec or covered != per_document.keys():
        raise ValueError("Unified passages differ from the serving passages")
    return entries, total, total_vec


def _load_occurrences_for_keys(keys_needed, located):
    """Load citation_occurrences JSON only for the prepared shards referenced by ``keys_needed``."""
    by_shard = {}
    for identity in keys_needed:
        shard = located.get(identity)
        if shard is None:
            raise ValueError(f"Legacy passage document {identity} is missing from the prepared release")
        by_shard.setdefault(shard, set()).add(identity)
    occurrences = {}
    cols = ["source_id", "member_key", "citation_occurrences"]
    for shard, wanted in sorted(by_shard.items()):
        for batch in pq.ParquetFile(shard).iter_batches(batch_size=64, columns=cols):
            for source_id, member_key, occ_json in zip(*(batch.column(c).to_pylist() for c in cols), strict=True):
                identity = (source_id, member_key)
                if identity in wanted:
                    occurrences[identity] = occ_json or "[]"
    return occurrences


def _write_migrated_shard(source, target, schema, document_fields, *, db=None, located=None, doc_cited_sets=None):
    """Copy the retained passage and vector arrays, adding prepared fields and passage-local cited_reference."""
    reader = pq.ParquetFile(source)
    vec_field = schema.field("vector")
    legacy_v1 = pa.schema([*KEYWORD_SCHEMA, vec_field])
    legacy_v2 = pa.schema([*KEYWORD_SCHEMA, *_PASSAGE_FIELD_SCHEMA, vec_field])
    include_citations = doc_cited_sets is not None
    if reader.schema_arrow.equals(legacy_v1):
        source_has_v2_fields = False
    elif include_citations and reader.schema_arrow.equals(legacy_v2):
        source_has_v2_fields = True
    else:
        raise ValueError(f"Unexpected legacy unified passage schema in {source.name}")
    dimensions = vec_field.type.list_size
    occurrences_by_doc = None
    project = None
    if include_citations:
        from spicy_docs_citations.engine_evidence import project_passage_citations

        project = project_passage_citations
        id_table = pq.read_table(source, columns=["source_id", "member_key"])
        shard_keys = set(zip(id_table["source_id"].to_pylist(), id_table["member_key"].to_pylist(), strict=True))
        occurrences_by_doc = _load_occurrences_for_keys(shard_keys, located)
    fingerprint, vec_fp, keys, rows = _EMPTY, _EMPTY_VEC, set(), 0
    owned_db = None
    fp_db = db
    if fp_db is None:
        owned_db = duckdb.connect(":memory:", config={"threads": 1})
        fp_db = owned_db
    try:
        with pq.ParquetWriter(target, schema, compression="zstd", compression_level=2,
                              use_dictionary=["source_id", "member_key", "source_field"]) as writer:
            for batch in reader.iter_batches(batch_size=_BUFFER_ROWS):
                batch_keys = list(zip(batch.column("source_id").to_pylist(), batch.column("member_key").to_pylist(), strict=True))
                values = []
                for key in batch_keys:
                    if key not in document_fields:
                        raise ValueError(f"Legacy passage document {key} is missing from the prepared release")
                    values.append(document_fields[key])
                keys.update(batch_keys)
                fields = [pa.array(column, type=field.type)
                          for column, field in zip(zip(*values, strict=True), _PASSAGE_FIELD_SCHEMA, strict=True)]
                if include_citations:
                    by_doc = {}
                    sf_col = batch.column("source_field").to_pylist()
                    cs_col = batch.column("char_start").to_pylist()
                    ce_col = batch.column("char_end").to_pylist()
                    for idx, key in enumerate(batch_keys):
                        by_doc.setdefault(key, []).append((idx, (sf_col[idx], cs_col[idx], ce_col[idx])))
                    projected_col = [None] * len(batch_keys)
                    for key, items in by_doc.items():
                        spans = [span for _, span in items]
                        refs_list = project(occurrences_by_doc[key], spans)
                        doc_cited = doc_cited_sets[key]
                        for (idx, _), refs in zip(items, refs_list, strict=True):
                            _validate_passage_cited_reference(refs, doc_cited, target.name, key)
                            projected_col[idx] = refs
                    fields.append(pa.array(projected_col, type=_CITED_REFERENCE_FIELD.type))
                vec_col = batch.column("vector")
                packed, packed_f32 = _pack_float16_vectors(vec_col, dimensions, return_f32=True)
                keyword_cols = [batch.column(name) for name in KEYWORD_SCHEMA.names] if source_has_v2_fields else list(batch.columns[:-1])
                out_batch = pa.RecordBatch.from_arrays([*keyword_cols, *fields, packed], schema=schema)
                batch_fp, batch_vec_fp = _batch_fingerprints(
                    fp_db, pa.Table.from_batches([out_batch]), packed_f32,
                )
                fingerprint = combine(fingerprint, batch_fp)
                vec_fp = _combine_vec(vec_fp, batch_vec_fp)
                rows += len(out_batch)
                writer.write_batch(out_batch)
        with target.open("rb") as stream:
            os.fsync(stream.fileno())
        os.chmod(target, 0o444)
        return dict(rows=rows, fingerprint=fingerprint, vector_fingerprint=vec_fp, keys=keys)
    finally:
        if owned_db is not None:
            owned_db.close()


def _migrate_unified(db, files, staging, schema, legacy, identities, document_fields, *, deep_verify=False,
                     located=None, doc_cited_sets=None, doc_citation_digests=None):
    """Reverify retained legacy files against their build manifest and the prepared release."""
    old_files = {entry["name"]: entry for entry in legacy["files"]}
    if old_files.keys() != {path.name for path in files} or len(old_files) != len(legacy["files"]):
        raise ValueError("Legacy unified files differ from their build manifest")
    entries, covered, combined, combined_vec = [], set(), _EMPTY, _EMPTY_VEC
    for source in files:
        old = old_files[source.name]
        if source.is_symlink() or _stamp(source) != old["stamp"]:
            raise ValueError(f"Legacy unified file {source.name} fails its custody stamp")
        target = staging / source.name
        in_flight = _write_migrated_shard(
            source, target, schema, document_fields, db=db, located=located, doc_cited_sets=doc_cited_sets,
        )
        if deep_verify:
            entry, keys = _verify_unified(
                db, target, legacy["dimensions"], identities, document_fields,
                doc_cited_sets=doc_cited_sets, doc_citation_digests=doc_citation_digests,
            )
        else:
            entry, keys = _verify_unified_footer(
                target, legacy["dimensions"], in_flight, identities, document_fields,
                doc_citation_digests=doc_citation_digests,
            )
        if _stamp(source) != old["stamp"] or any(entry[key] != old.get(key) for key in (
            "rows", "documents", "fingerprint", "text_digest", "vector_fingerprint"
        )):
            raise ValueError(f"Migrated unified file {source.name} differs from the verified legacy release")
        if keys & covered:
            raise ValueError(f"{source.name} repeats documents held by another unified file")
        covered |= keys
        combined = combine(combined, tuple(entry["fingerprint"]))
        combined_vec = _combine_vec(combined_vec, tuple(entry["vector_fingerprint"]))
        entry["serving_vector_fingerprint"] = entry["vector_fingerprint"]
        entries.append(entry)
    if (list(combined) != legacy["fingerprint"] or combined[0] != legacy["passages"]
            or covered != document_fields.keys() or len(covered) != legacy["documents"]):
        raise ValueError("Migrated unified passages differ from the prepared or legacy release")
    return entries, combined, combined_vec


def build_unified_passages(serving, prepared, output, *, release_id, dimensions, previous=None,
                           expected_passages=None, expected_documents=None, memory_limit=_UNIFIED_MEMORY_LIMIT,
                           from_unified=False, deep_verify=False, include_cited_reference=None):
    """Build immutable unified passages from serving vectors or a verified legacy unified build."""
    serving, prepared, output = Path(serving), Path(prepared), Path(output)
    use_citations = _detect_prepared_citations(prepared, include_cited_reference=include_cited_reference)
    declared_fields = passage_fields_for(include_cited_reference=use_citations)
    schema = unified_schema(dimensions, include_cited_reference=use_citations)
    schema_sha256 = hashlib.sha256(schema.serialize().to_pybytes()).hexdigest()
    files = sorted(serving.glob("*.parquet"))
    if not files:
        raise ValueError(f"No passage Parquet files in {serving}")
    serving_stamps = [[p.name, *_stamp(p)] for p in files]
    unified_inputs = dict(
        schema_sha256=schema_sha256, passage_fields=declared_fields,
        prepared=[[p.name, *_stamp(p)] for p in sorted(prepared.glob("*.parquet"))])
    legacy = None
    if from_unified:
        legacy_path = serving / MANIFEST
        if not legacy_path.is_file():
            raise ValueError(f"Legacy unified input requires its verified build manifest at {legacy_path}")
        legacy_bytes = legacy_path.read_bytes()
        legacy = json.loads(legacy_bytes)
        legacy_fields = legacy.get("passage_fields") if isinstance(legacy, dict) else None
        fields_ok = (
            legacy_fields in (None, PASSAGE_FIELDS)
            if use_citations
            else "passage_fields" not in legacy
        ) if isinstance(legacy, dict) else False
        if (not isinstance(legacy, dict) or legacy.get("format") != FORMAT or legacy.get("layout") != LAYOUT_UNIFIED
                or not fields_ok or legacy.get("release_id") != release_id
                or legacy.get("dimensions") != dimensions or legacy.get("duckdb") != duckdb.__version__):
            raise ValueError("Legacy unified build manifest differs from the target release, layout, or runtime")
        _check_unified_counts(legacy["passages"], legacy["documents"], expected_passages, expected_documents)
        unified_inputs["legacy_manifest"] = hashlib.sha256(legacy_bytes).hexdigest()
    if output.exists():
        manifest = _existing(output, release_id, serving_stamps, layout=LAYOUT_UNIFIED, dimensions=dimensions,
                             unified_inputs=unified_inputs)
        _check_unified_counts(manifest["passages"], manifest["documents"], expected_passages, expected_documents)
        return manifest
    with (tempfile.TemporaryDirectory(prefix=f".{output.name}.tmp-", dir=output.parent) as stage_dir,
          tempfile.TemporaryDirectory(prefix=f".{output.name}.work-", dir=output.parent) as work_dir):
        staging, work = Path(stage_dir), Path(work_dir)
        located, identities, body_hashes, document_fields, doc_cited_sets, doc_citation_digests = _documents(
            prepared, include_passage_fields=True, include_cited_reference=use_citations,
        )
        with closing(_connect(work, memory_limit, unified=True)) as db:
            if legacy is not None:
                entries, total, total_vec = _migrate_unified(
                    db, files, staging, schema, legacy, identities, document_fields, deep_verify=deep_verify,
                    located=located, doc_cited_sets=doc_cited_sets, doc_citation_digests=doc_citation_digests,
                )
            else:
                entries, total, total_vec = _assemble_unified(
                    db, files, located, identities, body_hashes, document_fields, staging, work,
                    release_id, dimensions, previous, expected_passages, expected_documents, schema, schema_sha256,
                    deep_verify=deep_verify, doc_cited_sets=doc_cited_sets, doc_citation_digests=doc_citation_digests,
                )
        manifest = dict(
            format=FORMAT, layout=LAYOUT_UNIFIED, release_id=release_id, dimensions=dimensions,
            duckdb=duckdb.__version__, passages=total[0], documents=len(document_fields),
            fingerprint=list(total), serving_vector_fingerprint=list(total_vec),
            serving=serving_stamps, reused=sum("reused_from" in e for e in entries),
            files=sorted(entries, key=lambda e: e["name"]), **unified_inputs)
        with (staging / MANIFEST).open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        (staging / MANIFEST).chmod(0o444)
        os.chmod(staging, 0o755)
        _fsync_dir(staging)
        try:
            os.rename(staging, output)
        except OSError:
            if not output.exists():
                raise
            return _existing(output, release_id, serving_stamps, layout=LAYOUT_UNIFIED, dimensions=dimensions,
                             unified_inputs=unified_inputs)
        _fsync_dir(output.parent)
        return manifest


def ensure_keywords(serving, prepared, output, *, release_id, previous=None, expected_passages=None,
                    expected_documents=None, memory_limit=_KEYWORD_MEMORY_LIMIT):
    """Build, verify and atomically publish ``output`` (``keyword_parquet`` = ``<output>/*.parquet``).

    ``serving`` holds the release's passage Parquet and ``prepared`` its prepared document shards.
    ``previous`` names an earlier keyword directory to hard-link unchanged files from. Rerunning with
    unchanged serving files returns the existing manifest; any other existing ``output`` is refused.
    """
    serving, prepared, output = Path(serving), Path(prepared), Path(output)
    files = sorted(serving.glob("*.parquet"))
    if not files:
        raise ValueError(f"No passage Parquet files in {serving}")
    serving_stamps = [[p.name, *_stamp(p)] for p in files]
    if output.exists():
        return _existing(output, release_id, serving_stamps, layout=LAYOUT_DUAL)
    for stale in [*output.parent.glob(f".{output.name}.tmp-*"), *output.parent.glob(f".{output.name}.work-*")]:
        shutil.rmtree(stale)
    staging = output.parent / f".{output.name}.tmp-{os.getpid()}"
    work = output.parent / f".{output.name}.work-{os.getpid()}"
    staging.mkdir(mode=0o755)
    work.mkdir()
    try:
        located, identities, body_hashes, *_ = _documents(prepared)
        with closing(_connect(work, memory_limit)) as db:
            per_document = _serving(db, files, located, body_hashes)
            total = _EMPTY
            for fingerprint in per_document.values():
                total = combine(total, fingerprint)
            if expected_passages is not None and total[0] != expected_passages:
                raise ValueError(f"Serving holds {total[0]} passages, not the declared {expected_passages}")
            if expected_documents is not None and len(per_document) != expected_documents:
                raise ValueError(f"Serving covers {len(per_document)} documents, not the declared {expected_documents}")
            entries, covered, combined = [], set(), _EMPTY
            for source, entry, keys in (_reusable(previous, per_document, identities) if previous else ()):
                if keys & covered:
                    continue
                try:
                    os.link(source, staging / entry["name"])
                except OSError:
                    continue  # Another filesystem: rebuild these documents instead of copying.
                covered |= keys
                combined = combine(combined, tuple(entry["fingerprint"]))
                entries.append(entry | {"reused_from": str(source)})
            pending = sorted(per_document.keys() - covered)
            if pending:
                name = None
                if entries:
                    taken = {e["name"] for e in entries}
                    name = next(n for n in (f"delta-{release_id[:12]}{s}.parquet" for s in ("", *range(1, 1000)))
                                if n not in taken)
                for path in _build(db, files, located, pending, staging, work, name):
                    fingerprint, keys = _verify(db, path)
                    if keys & covered:
                        raise ValueError(f"{path.name} repeats documents held by another keyword file")
                    covered |= keys
                    combined = combine(combined, fingerprint)
                    entries.append(dict(name=path.name, rows=fingerprint[0], documents=len(keys),
                                        fingerprint=list(fingerprint), text_digest=_text_digest(keys, identities),
                                        stamp=_stamp(path)))
        if combined != total or covered != per_document.keys():
            raise ValueError("Keyword passages differ from the serving passages")
        manifest = dict(format=FORMAT, release_id=release_id, duckdb=duckdb.__version__, passages=total[0],
                        documents=len(per_document), fingerprint=list(total), serving=serving_stamps,
                        reused=sum("reused_from" in e for e in entries),
                        files=sorted(entries, key=lambda e: e["name"]))
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(staging / MANIFEST, 0o444)
        os.chmod(staging, 0o755)
        _fsync_dir(staging)
        os.rename(staging, output)
        _fsync_dir(output.parent)
        return manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serving", required=True, type=Path, help="Directory holding passage embedding Parquet")
    parser.add_argument("--prepared", required=True, type=Path, help="Directory holding prepared document shards")
    parser.add_argument("--output", required=True, type=Path, help="Target keyword or unified Parquet directory")
    parser.add_argument("--release-id", required=True, help="64-hex release identifier")
    parser.add_argument("--previous", type=Path, help="Prior output directory to hard-link unchanged files from")
    parser.add_argument("--expected-passages", type=int, help="Require this exact total passage count")
    parser.add_argument("--expected-documents", type=int, help="Require this exact document count")
    parser.add_argument("--memory-limit",
                        help=f"DuckDB memory cap (default: {_UNIFIED_MEMORY_LIMIT} for --build-unified, "
                             f"{_KEYWORD_MEMORY_LIMIT} otherwise)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build-unified", action="store_true",
                      help="Build combined text + float16 vector Parquet for SpicyEngine layout='unified'")
    mode.add_argument("--stamp-manifest", action="store_true",
                      help="Verify an existing keyword Parquet directory and seed manifest.json in place")
    parser.add_argument("--dimensions", type=int, help="Embedding dimensions (required with --build-unified)")
    parser.add_argument("--from-unified", action="store_true",
                        help="Build from the verified legacy unified directory given by --serving")
    parser.add_argument("--deep-audit", action="store_true",
                        help="Run full post-write DuckDB + PyArrow readback verification on unified shards")
    args = parser.parse_args()
    if args.from_unified and not args.build_unified:
        parser.error("--from-unified requires --build-unified")
    default_memory_limit = _UNIFIED_MEMORY_LIMIT if args.build_unified else _KEYWORD_MEMORY_LIMIT
    memory_limit = args.memory_limit if args.memory_limit is not None else default_memory_limit
    if args.build_unified:
        if args.dimensions is None:
            parser.error("--build-unified requires --dimensions")
        manifest = build_unified_passages(
            args.serving, args.prepared, args.output, release_id=args.release_id, dimensions=args.dimensions,
            previous=args.previous, expected_passages=args.expected_passages,
            expected_documents=args.expected_documents, memory_limit=memory_limit, from_unified=args.from_unified,
            deep_verify=args.deep_audit)
    elif args.stamp_manifest:
        manifest = stamp_keywords_manifest(
            args.serving, args.prepared, args.output, release_id=args.release_id,
            expected_passages=args.expected_passages, expected_documents=args.expected_documents,
            memory_limit=memory_limit)
    else:
        manifest = ensure_keywords(
            args.serving, args.prepared, args.output, release_id=args.release_id, previous=args.previous,
            expected_passages=args.expected_passages, expected_documents=args.expected_documents,
            memory_limit=memory_limit)
    print(json.dumps(manifest, sort_keys=True))


if __name__ == "__main__":
    main()

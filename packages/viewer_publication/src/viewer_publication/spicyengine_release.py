"""Prepare one published congressional archive for SpicyEngine and install it on the local runtime."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from collections import Counter
from contextlib import closing
from functools import partial
from hashlib import file_digest, sha256
from importlib.resources import files
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from congress_shared.custody import write_atomic_bytes
from viewer_publication import act_evidence, archive_field_citations, bill_evidence, caption_citations, cited_authorities, hearing_editions, passage_keywords, text_repair
from viewer_publication.archive_format import release_identity
from viewer_publication.body_text_export import export_parts

ORIGIN = "https://congressional-data.spicygov.ai"
RECIPE = "search-v3"
HEARING_EDITIONS_RECIPE = "search-v4"
CITED_AUTHORITIES_RECIPE = "search-v5-cited-authorities"
CITATION_BATCH_RECIPE = "search-v6-citation-batches"
ENGINE_EVIDENCE_RECIPE = "search-v7-engine-evidence"
STAGED_ARCHIVE_KEY = "viewer-publications/staged.json"
STAGED_TEXT_KEY = "derived/body_text/staged.json"
FIELDS = {
    "title": "title", "text": ["body"], "url": "source_url", "identifiers": "identifiers",
    "page_offsets": {"body": "page_offsets"},
    "date_default": "document_date",
    "labels": {"committee_keys": "Committees", "document_kind": "Document kind",
               "document_family": "Document family", "document_date": "Document date",
               "chambers": "Chambers", "text_status": "Text coverage", "archive_title": "Archive title",
               "page_offsets": "Page offsets (UTF-8 bytes)", "saved_body_sha256": "Archived file SHA-256",
               "text_sha256": "Selected text SHA-256", "member_path": "File inside source archive"},
}
_MACHINE_LISTED_ON_RE = (
    r"(?i)(?:^https?://api\."
    r"|^https?://(?:www\.)?govinfo\.gov/metadata/pkg/[^/?#]+/mods\.xml(?:[?#].*)?$"
    r"|/wp-json(?:/|[?#]|$))"
)
_CONGRESS_MEETING_API_RE = (
    r"(?i)^https?://api\.congress\.gov/v3/committee-meeting/([0-9]+)/(house|senate)/([0-9]+)(?:/|[?#].*)?$"
)
_GOVINFO_METADATA_API_RE = (
    r"(?i)^https?://(?:api\.govinfo\.gov/packages|www\.govinfo\.gov/metadata/pkg)/"
    r"([^/?#]+)/(?:mods|mods\.xml|summary)(?:[?#].*)?$"
)
_CONGRESS_HEARING_API_RE = r"(?i)^https?://api\.congress\.gov/v3/hearing/"
_NON_TITLE_TEXT_RE = (
    r"(?i)(?:^(?:zip|pdf|html?|xml|docx?|txt|text|json|csv|xlsx?|pptx?|rtf|mp3|mp4)[.!:]*$"
    r"|^(?:(?:please\s+)?click\s+here\b.*|here|link|document|file|download(?:\s+.*)?"
    r"|(?:view|open)(?:\s+(?:witness\s+)?(?:testimony|statement|document|pdf|file|results|text)\b.*)?"
    r"|read\s+more|more|email|print|share|website|webpage|untitled|attachment|hearings?"
    r"|printable\s+(?:pdf|version)(?:\s+of\s+this\s+(?:document|page))?)[.!:]*$"
    r"|^[\s\W\d_]*(?:(?:zip|pdf|html?|xml|docx?|txt|text|json|csv|xlsx?|pptx?|rtf|mp3|mp4"
    r"|download|view|open|click|here|[kmg]i?b|bytes?)\b[\s\W\d_]*)+$"
    r"|^(?:[^A-Za-z]*|(?:nos?|number)[.]?[^A-Za-z]*[0-9][^A-Za-z]*|_[0-9]+(?:\s*\([^)]*\)?[,;.!:]*)?)$"
    r"|^(?:(?:H\.?\s?R\.?|S\.|H\.?\s?Res\.?|S\.?\s?Res\.?|H\.?\s?J\.?\s?Res\.?|S\.?\s?J\.?\s?Res\.?"
    r"|H\.?\s?Con\.?\s?Res\.?|S\.?\s?Con\.?\s?Res\.?)\s*|S\s+)_+(?:\.[A-Za-z0-9]{2,5})?[,;.!:]*$"
    r"|^(?:witness\s+(?:statement|testimony|biography)|(?:prepared|written)\s+statement"
    r"|testimony|biography|truth\s+in\s+testimony(?:\s+form|\s+disclosure(?:\s+form)?)?)$"
    r"|^\S+\.(?:pdf|docx?|xlsx?|pptx?|zip|xml|txt|csv|rtf|html?)$"
    r"|^https?://)"
)
_CONGRESS_EVENT_URL_SQL = f"""'https://www.congress.gov/event/' ||
    regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 1) ||
    CASE WHEN try_cast(regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 1) AS INTEGER) % 100 IN (11, 12, 13) THEN 'th'
         WHEN try_cast(regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 1) AS INTEGER) % 10 = 1 THEN 'st'
         WHEN try_cast(regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 1) AS INTEGER) % 10 = 2 THEN 'nd'
         WHEN try_cast(regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 1) AS INTEGER) % 10 = 3 THEN 'rd'
         ELSE 'th' END ||
    '-congress/' || lower(regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 2)) ||
    '-event/' || regexp_extract(listed_on, '{_CONGRESS_MEETING_API_RE}', 3)"""
MEETING_REF_TITLES = f"""CREATE TEMPORARY TABLE meeting_ref_titles AS
WITH refs AS (
    SELECT unnest(document_references) AS r FROM read_parquet(?)
),
cleaned AS (
    SELECT r.url, r.ordinal,
           nullif(trim(regexp_replace(
               coalesce(nullif(trim(r.name), ''), nullif(trim(r.description), '')),
               '\\s+', ' ', 'g'
           )), '') AS raw_title
    FROM refs
    WHERE r.url IS NOT NULL
)
SELECT url,
       arg_min(raw_title, ordinal) FILTER (
           WHERE raw_title IS NOT NULL
             AND length(raw_title) >= 4
             AND NOT regexp_matches(raw_title, '{_NON_TITLE_TEXT_RE}')
       ) AS ref_title
FROM cleaned
GROUP BY url
HAVING ref_title IS NOT NULL
"""
EMPTY_MEETING_REF_TITLES = (
    "CREATE TEMPORARY TABLE meeting_ref_titles (url VARCHAR, ref_title VARCHAR)"
)
DOCUMENTS = f"""CREATE TEMPORARY TABLE documents AS
WITH raw_sources AS (
    SELECT file_row_number - ordinal AS src_start, ordinal, url, member_path, is_saved, listed_on, link_text,
           nullif(trim(regexp_replace(link_text, '\\s+', ' ', 'g')), '') AS clean_link_text,
           CASE
               WHEN listed_on IS NULL OR listed_on = url OR NOT regexp_matches(listed_on, '^https?://', 'i') THEN NULL
               WHEN NOT regexp_matches(listed_on, '{_MACHINE_LISTED_ON_RE}') THEN listed_on
           END AS human_listed_on,
           CASE
               WHEN listed_on IS NULL OR listed_on = url OR NOT regexp_matches(listed_on, '^https?://', 'i') THEN NULL
               WHEN regexp_matches(listed_on, '{_CONGRESS_MEETING_API_RE}') THEN {_CONGRESS_EVENT_URL_SQL}
               WHEN regexp_matches(listed_on, '{_GOVINFO_METADATA_API_RE}')
                    THEN 'https://www.govinfo.gov/app/details/' || regexp_extract(listed_on, '{_GOVINFO_METADATA_API_RE}', 1)
           END AS mapped_listed_on,
           regexp_matches(coalesce(listed_on, ''), '{_CONGRESS_HEARING_API_RE}') AS has_hearing_api_listed_on
    FROM read_parquet(?, file_row_number=true)
),
sources AS (
    SELECT s.src_start,
           max(s.url) FILTER (WHERE s.ordinal=0) AS publisher_url,
           max(s.link_text) FILTER (WHERE s.ordinal=0) AS link_text,
           arg_min(s.clean_link_text, s.ordinal) FILTER (
               WHERE s.clean_link_text IS NOT NULL
                 AND length(s.clean_link_text) >= 4
                 AND NOT regexp_matches(s.clean_link_text, '{_NON_TITLE_TEXT_RE}')
           ) AS usable_link_text,
           max(s.member_path) FILTER (WHERE s.ordinal=0) AS member_path,
           arg_min(s.human_listed_on, s.ordinal) FILTER (WHERE s.human_listed_on IS NOT NULL) AS human_listed_on,
           arg_min(s.mapped_listed_on, s.ordinal) FILTER (
               WHERE s.mapped_listed_on IS NOT NULL AND s.mapped_listed_on <> s.url
           ) AS mapped_listed_on,
           bool_or(s.has_hearing_api_listed_on) AS has_hearing_api_listed_on,
           arg_min(m.ref_title, s.ordinal) FILTER (WHERE m.ref_title IS NOT NULL) AS meeting_ref_title,
           arg_min(s.url, s.ordinal) FILTER (WHERE s.is_saved AND nullif(s.member_path,'') IS NULL AND
               regexp_matches(s.url, '^https?://', 'i') AND
               NOT regexp_matches(s.url, '[.](zip|gz)([?#].*)?$', 'i')) AS direct_file
    FROM raw_sources s
    LEFT JOIN meeting_ref_titles m ON m.url = s.url
    GROUP BY s.src_start
)
SELECT d.file_row_number AS archive_list_row, d.link_key, d.saved_body, d.saved_suffix,
           d.title AS archive_title, d.filename, d.package_id,
           substr(coalesce(lower(hex(d.saved_body)), lower(hex(d.link_key))), 1, 2) AS shard,
           d.format, d.document_date, d.document_date_status, d.congress, d.chambers, d.committee_keys,
           d.document_kind, d.document_family, s.publisher_url, s.link_text, s.usable_link_text,
           s.meeting_ref_title, s.member_path,
           coalesce(
               CASE WHEN s.human_listed_on IS DISTINCT FROM s.publisher_url THEN s.human_listed_on END,
               CASE WHEN s.mapped_listed_on IS DISTINCT FROM s.publisher_url THEN s.mapped_listed_on END,
               CASE WHEN s.has_hearing_api_listed_on AND nullif(d.package_id, '') IS NOT NULL
                    AND ('https://www.govinfo.gov/app/details/' || d.package_id) IS DISTINCT FROM s.publisher_url
                    THEN 'https://www.govinfo.gov/app/details/' || d.package_id END
           ) AS listed_on,
           CASE WHEN d.format='pdf' THEN coalesce(s.direct_file,
                CASE WHEN d.saved_suffix IN ('', '.pdf') THEN ? || '/bodies/sha256/' ||
                    left(lower(hex(d.saved_body)),2) || '/' || lower(hex(d.saved_body)) || d.saved_suffix END)
           END AS pdf_url
    FROM read_parquet(?, file_row_number=true) AS d
    LEFT JOIN sources s ON s.src_start = CASE WHEN d.src_len > 0 THEN d.src_start END
    WHERE d.hidden IS NOT TRUE
      AND coalesce(d.format, '') <> 'zip'
"""
PARTITION = """SELECT 'archive-documents'::VARCHAR AS source_id, lower(hex(d.link_key)) AS member_key,
       repair_mojibake(coalesce(nullif(d.archive_title, ''), nullif(d.meeting_ref_title, ''), nullif(d.usable_link_text, ''),
                nullif(d.filename, ''), nullif(d.link_text, ''), nullif(d.package_id, ''),
                lower(hex(d.link_key)))) AS title,
       b.text AS body,
       coalesce({edition_url}d.publisher_url, 'https://congressional-data.spicygov.ai/bodies/sha256/' ||
                left(lower(hex(d.saved_body)), 2) || '/' || lower(hex(d.saved_body)) || d.saved_suffix) AS source_url,
       CASE WHEN nullif(d.package_id,'') IS NULL THEN []::VARCHAR[] ELSE [d.package_id] END AS identifiers,
       d.listed_on, {pdf_url} AS pdf_url, d.document_date, d.document_date_status, d.congress, d.chambers, d.committee_keys,
       d.document_kind, d.document_family, d.format, d.filename, repair_mojibake(d.archive_title) AS archive_title, d.member_path,
       lower(hex(d.saved_body)) AS saved_body_sha256, lower(hex(b.text_sha256)) AS text_sha256, b.page_offsets,
       CASE WHEN b.saved_body IS NULL THEN 'No text in this export'
            WHEN b.text IS NULL THEN 'Null exported text'
            WHEN b.text = '' THEN 'Empty exported text' ELSE 'Selected text' END AS text_status{edition_fields}
      FROM (SELECT * FROM read_parquet(?)
            WHERE saved_body BETWEEN from_hex(?) AND from_hex(?)) AS b
      RIGHT JOIN (SELECT * FROM documents WHERE shard=?) AS d ON b.saved_body=d.saved_body{edition_links}"""

PARTITION_WITH_EDITIONS = PARTITION.format(
    edition_url="e.source_url, ",
    pdf_url="coalesce(CASE WHEN e.format = 'pdf' THEN e.source_url END, d.pdf_url)",
    edition_fields=f""", e.result_group, e.edition_id, e.edition_label,
        list_filter(a.record_aliases, key -> key <> lower(hex(d.link_key))) AS record_aliases,
        CASE WHEN lower(hex(b.text_sha256)) = e.historical_text_sha
               AND list_count(b.page_offsets) = len(b.page_offsets)
               AND sha256(array_to_string(b.page_offsets, ',')) = e.historical_pages_sha
             THEN CASE WHEN sha256(b.text) = e.historical_text_sha
                       THEN ['{hearing_editions.HISTORICAL_VERSION}'] END
        END AS citation_versions""",
    edition_links="""
      LEFT JOIN reviewed_edition_keys e ON e.link_key = d.link_key AND e.saved_body = d.saved_body
          AND e.format = d.format AND e.package_id IS NOT DISTINCT FROM d.package_id
      LEFT JOIN edition_aliases a ON e.format = 'html' AND a.list_row = d.archive_list_row""",
)
PARTITION = PARTITION.format(edition_url="", pdf_url="d.pdf_url", edition_fields="", edition_links="")
_PARTITION_VIEW = PARTITION.replace(
    """(SELECT * FROM read_parquet(?)
            WHERE saved_body BETWEEN from_hex(?) AND from_hex(?))""",
    "_shard_body",
)
_PARTITION_WITH_EDITIONS_VIEW = PARTITION_WITH_EDITIONS.replace(
    """(SELECT * FROM read_parquet(?)
            WHERE saved_body BETWEEN from_hex(?) AND from_hex(?))""",
    "_shard_body",
)


class _BodyTextShardStream:
    """Single-pass sequential reader over a `saved_body`-sorted Parquet export.

    Opens each part once, skips row groups
    whose min/max first-byte stats fall before remaining shards, and yields one
    shard's Arrow slice at a time with O(1-shard) peak buffer memory.
    """

    BODY_COLUMNS = ("saved_body", "text", "text_sha256", "page_offsets")

    def __init__(self, path, needed_shards):
        paths = path if isinstance(path, (list, tuple)) else [path]
        if not paths:
            raise ValueError("Expected at least one body-text part")
        files = [pq.ParquetFile(item) for item in paths]
        schema = files[0].schema_arrow
        if any(pf.schema_arrow != schema for pf in files):
            raise ValueError("Body-text part schemas disagree")
        self.groups = [(pf, i) for pf in files for i in range(pf.metadata.num_row_groups)]
        self.columns = [name for name in self.BODY_COLUMNS if name in schema.names]
        self.proj_schema = pa.schema([schema.field(name) for name in self.columns])
        self.empty = self.proj_schema.empty_table()
        self.needed_set = set(needed_shards)
        self.num_rgs = len(self.groups)
        self.rg_ranges = self._read_rg_ranges()
        self.sorted_rgs = self._is_sorted_by_stats()
        self.rg_cursor = 0
        self.buffers = {}
        self._loaded_all = False

    def _read_rg_ranges(self):
        ranges = []
        for pf, idx in self.groups:
            col_idx = pf.metadata.schema.names.index("saved_body")
            stats = pf.metadata.row_group(idx).column(col_idx).statistics
            if stats is None or not stats.has_min_max:
                ranges.append(None)
                continue
            lo, hi = stats.min, stats.max
            if isinstance(lo, bytes) and isinstance(hi, bytes) and lo and hi:
                ranges.append((lo[0], hi[0]))
            else:
                ranges.append(None)
        return ranges

    def _is_sorted_by_stats(self):
        if self.num_rgs <= 1:
            return True
        prev_hi = None
        for item in self.rg_ranges:
            if item is None:
                return False
            lo, hi = item
            if lo > hi or (prev_hi is not None and lo < prev_hi):
                return False
            prev_hi = hi
        return True

    def _ingest_row_group(self, rg_idx, active_shards):
        pf, group = self.groups[rg_idx]
        table = pf.read_row_group(group, columns=self.columns)
        if table.num_rows == 0:
            return
        rg_range = self.rg_ranges[rg_idx]
        if rg_range is not None and rg_range[0] == rg_range[1] and table.column("saved_body").null_count == 0:
            shard = f"{rg_range[0]:02x}"
            if shard in active_shards:
                self.buffers.setdefault(shard, []).append(table)
            return
        by_shard = {}
        for row_idx, body in enumerate(table.column("saved_body").to_pylist()):
            if body:
                shard = f"{body[0]:02x}"
                if shard in active_shards:
                    by_shard.setdefault(shard, []).append(row_idx)
        for shard, indices in by_shard.items():
            if indices[-1] - indices[0] + 1 == len(indices):
                self.buffers.setdefault(shard, []).append(table.slice(indices[0], len(indices)))
            else:
                self.buffers.setdefault(shard, []).append(table.take(indices))

    def next_shard(self, shard):
        shard_byte = int(shard, 16)
        active = {s for s in self.needed_set if s >= shard}
        if self.sorted_rgs:
            while self.rg_cursor < self.num_rgs:
                rg_range = self.rg_ranges[self.rg_cursor]
                if rg_range is not None:
                    lo, hi = rg_range
                    if hi < shard_byte:
                        self.rg_cursor += 1
                        continue
                    if lo > shard_byte:
                        break
                self._ingest_row_group(self.rg_cursor, active)
                self.rg_cursor += 1
        elif not self._loaded_all:
            for idx in range(self.num_rgs):
                self._ingest_row_group(idx, self.needed_set)
            self._loaded_all = True
        self.needed_set.discard(shard)
        parts = self.buffers.pop(shard, None)
        if not parts:
            return self.empty
        return parts[0] if len(parts) == 1 else pa.concat_tables(parts)


def open_object(origin, key, offset=0):
    headers = {"User-Agent": "congressional-tech-release-gate/1", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    return urlopen(Request(f"{origin.rstrip('/')}/{key}", headers=headers), timeout=120)


def fetch_json(origin, key):
    with open_object(origin, key) as response:
        return json.load(response)


def fetch_optional_json(origin, key):
    try:
        return fetch_json(origin, key)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    except URLError as error:
        if isinstance(error.reason, FileNotFoundError):
            return None
        raise
    except FileNotFoundError:
        return None


def save(path, value):
    write_atomic_bytes(path, (json.dumps(value, sort_keys=True) + "\n").encode(), fsync_dir=True)


def resolve(origin, saved=None, *, staged=False, prefer_staged=False, expected_release_id=None):
    if saved and (staged or prefer_staged):
        raise ValueError("Cannot combine saved pin.json with staged resolution")
    if saved:
        pin = json.loads(saved.read_text())
    elif staged:
        archive = fetch_json(origin, STAGED_ARCHIVE_KEY)
        text = fetch_json(origin, STAGED_TEXT_KEY)
        pin = {"release_id": archive["release_id"], "text": text}
    elif prefer_staged:
        live_archive = fetch_optional_json(origin, "viewer-publications/manifest.json")
        staged_archive = fetch_optional_json(origin, STAGED_ARCHIVE_KEY)
        staged_id = staged_archive.get("release_id") if isinstance(staged_archive, dict) else None
        live_id = live_archive.get("release_id") if isinstance(live_archive, dict) else None
        active_staged = (
            isinstance(staged_id, str)
            and re.fullmatch("[0-9a-f]{64}", staged_id) is not None
            and (
                live_archive is None
                or (
                    staged_id != live_id
                    and staged_archive.get("previous_release_id") in (None, live_id)
                )
            )
        )
        if active_staged:
            staged_text = fetch_optional_json(origin, STAGED_TEXT_KEY)
            if isinstance(staged_text, dict) and staged_text.get("release_id") == staged_id:
                text = staged_text
            else:
                current_text = fetch_optional_json(origin, "derived/body_text/current.json")
                if isinstance(current_text, dict) and current_text.get("release_id") == staged_id:
                    text = current_text
                else:
                    raise ValueError("Archive and body-text pointers must identify the same immutable release")
            pin = {"release_id": staged_id, "text": text}
        else:
            archive = live_archive if live_archive is not None else fetch_json(origin, "viewer-publications/manifest.json")
            text = fetch_json(origin, "derived/body_text/current.json")
            pin = {"release_id": archive["release_id"], "text": text}
    else:
        archive = fetch_json(origin, "viewer-publications/manifest.json")
        text = fetch_json(origin, "derived/body_text/current.json")
        pin = {"release_id": archive["release_id"], "text": text}
    release, text = pin["release_id"], pin["text"]
    export_parts(text)
    if (not re.fullmatch("[0-9a-f]{64}", release) or text["release_id"] != release
            or not re.fullmatch("[0-9a-f]{64}", text["sha256"])
            or ("shards" not in text and text["key"] != f"derived/body_text/{text['sha256']}.parquet")):
        raise ValueError("Archive and body-text pointers must identify the same immutable release")
    if expected_release_id is not None and release != expected_release_id:
        raise ValueError(f"Resolved release {release} differs from expected {expected_release_id}")
    return pin


def download(origin, key, target, digest, size):
    """Resume the owned partial at its pinned URL and verify bytes before naming a completed input."""
    target.parent.mkdir(exist_ok=True)
    partial = target.with_suffix(".part")
    with partial.open("a+b") as output:
        offset = output.tell()
        if offset > size:
            raise ValueError(f"Oversized partial download: {partial}")
        output.seek(0)
        hasher = file_digest(output, "sha256") if offset else sha256()
        if offset < size:
            with open_object(origin, key, offset) as response:
                if response.status == 206:
                    if response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                        raise ValueError(f"Unexpected range for {key}")
                elif offset:
                    output.truncate(0)
                    hasher = sha256()
                    offset = 0
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    if offset + len(chunk) > size:
                        raise ValueError(f"Download exceeds pinned size for {key}")
                    output.write(chunk)
                    hasher.update(chunk)
                    offset += len(chunk)
        if offset != size:
            raise ValueError(f"Incomplete download of {key}; retained {offset} bytes")
        if hasher.hexdigest() != digest:
            partial.replace(partial.with_suffix(".invalid"))
            raise ValueError(f"Downloaded bytes differ from the pin for {key}")
        output.flush()
        os.fsync(output.fileno())
    partial.replace(target)


def source_files(origin, work, pin, local):
    release, text = pin["release_id"], pin["text"]
    prefix = f"viewer-publications/releases/{release}"
    local_manifest = local / "manifest.json" if local else None
    manifest = (json.loads(local_manifest.read_text()) if local_manifest and local_manifest.is_file()
                else fetch_json(origin, prefix + "/manifest.json"))
    if manifest["release_id"] != release or release_identity(manifest["schema_version"], manifest["files"]) != release:
        raise ValueError("Archive manifest identity differs from the release")
    entries = {f["name"]: f for f in manifest["files"]}
    if text["detail"] != {k: entries["detail.parquet"][k] for k in ("sha256", "size")}:
        raise ValueError("Text export and archive detail pins disagree")
    names = ["detail.parquet", "sources.parquet"]
    optional_names = tuple(dict.fromkeys(("committees.parquet", "meetings.parquet", "links.parquet",
                                        "recordings.parquet", "caption_resources.parquet", *(
        table + ".parquet" for table in archive_field_citations.FIELDS if table not in {"detail", "sources"}
    ))))
    for optional in optional_names:
        if optional in entries:
            names.append(optional)
    inputs = {name: (f"{prefix}/{name}", entries[name]["sha256"], entries[name]["size"]) for name in names}
    for part in export_parts(text):
        name = "body_text.parquet" if part is text else Path(part["key"]).name
        inputs[name] = (part["key"], part["sha256"], part["bytes"])
    verified = {}

    def locate(name):
        if name == "body_text.parquet" and "shards" in text:
            return [locate(Path(part["key"]).name) for part in text["shards"]]
        if name in verified:
            return verified[name]
        if name in optional_names and name not in inputs:
            return None
        key, digest, size = inputs[name]
        target = work / "downloads" / name
        existing = local / name if local else None
        if existing and existing.is_file():
            with existing.open("rb") as stream:
                if existing.stat().st_size != size or file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError(f"Local {name} differs from the selected release")
            target = existing
        elif target.exists():
            if target.stat().st_size != size:
                raise ValueError(f"Incomplete retained download: {name}")
        else:
            download(origin, key, target, digest, size)
        verified[name] = str(target)
        return verified[name]
    return locate


def load_documents(db, locate, *, include_meetings=True):
    db.create_function(
        "repair_mojibake",
        text_repair.repair_utf8_mojibake,
        ["VARCHAR"],
        "VARCHAR",
        null_handling="special",
        side_effects=False,
    )
    meetings = locate("meetings.parquet") if include_meetings else None
    if meetings is not None:
        db.execute(MEETING_REF_TITLES, [meetings])
    else:
        db.execute(EMPTY_MEETING_REF_TITLES)
    db.execute(DOCUMENTS, [locate("sources.parquet"), ORIGIN, locate("detail.parquet")])


def prepare_documents(work, locate, *, include_hearing_editions=False, citations=None):
    output = work / "prepared"
    output.mkdir(exist_ok=True)
    with closing(duckdb.connect(config={"threads": 1, "preserve_insertion_order": False})) as db:
        load_documents(db, locate, include_meetings=True)
        partition = _PARTITION_VIEW
        if include_hearing_editions:
            hearing_editions.load(db, locate("links.parquet"))
            partition = _PARTITION_WITH_EDITIONS_VIEW
        counts = dict(db.execute("SELECT shard, count(*) FROM documents GROUP BY shard").fetchall())
        total = sum(counts.values())
        if total != db.execute("SELECT count(DISTINCT link_key) FROM documents").fetchone()[0]:
            raise ValueError("Visible document identities are missing or duplicated")
        pending_shards = []
        for shard, expected in sorted((counts or {"00": 0}).items()):
            if not re.fullmatch("[0-9a-f]{2}", shard):
                raise ValueError("Invalid document identity")
            target = output / f"archive-{shard}.parquet"
            if target.exists() and (citations is None or citations.retained(shard, expected)):
                if pq.read_metadata(target).num_rows != expected:
                    raise ValueError(f"Incomplete retained partition {shard}")
                continue
            pending_shards.append((shard, expected, target))
        body_stream = (
            _BodyTextShardStream(locate("body_text.parquet"), [s for s, _, _ in pending_shards])
            if pending_shards else None
        )
        for shard, expected, target in pending_shards:
            tmp = target.with_suffix(".partial")
            shard_body = body_stream.next_shard(shard)
            db.register("_shard_body", shard_body)
            try:
                reader = db.execute(partition, [shard]).to_arrow_reader(8)
                schema = reader.schema
                if citations is not None:
                    target.unlink(missing_ok=True)
                    citations.begin_shard(shard)
                    schema = citations.schema(schema)
                rows = 0
                with pq.ParquetWriter(tmp, schema, compression="zstd", compression_level=3) as writer:
                    for batch in reader:
                        if citations is not None:
                            batch = citations.add_batch(batch, shard, schema)
                        writer.write_batch(batch)
                        rows += batch.num_rows
            finally:
                db.unregister("_shard_body")
            if rows != expected:
                raise ValueError(f"Partition {shard} produced {rows} of {expected} document identities")
            if citations is not None and not citations.commit_shard(shard):
                tmp.unlink()
                continue
            os.replace(tmp, target)
    directory = os.open(output, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return total


def committee_vocabulary(directory, prepared):
    if directory is None:
        return {}
    # Project only the committee IDs already present in these immutable shards.
    with closing(duckdb.connect(config={"threads": 1})) as db:
        active = {key for key, in db.execute("SELECT DISTINCT unnest(committee_keys) FROM read_parquet(?)",
                                             [str(prepared / "*.parquet")]).fetchall()}
    columns = ["system_code", "chamber", "name", "names"]
    labels, aliases = {}, {}
    for row in pq.read_table(directory, columns=columns).to_pylist():
        key = row["system_code"]
        if key not in active:
            continue
        # The archive orders official names most recent first, including for retired committees.
        history = [entry["name"] for entry in row["names"] or [] if entry["name"]]
        name = history[0] if history else row["name"]
        if not name or name.casefold() == key.casefold():
            continue
        chamber = (row["chamber"] or "").title()
        label = f"{chamber} {name}" if chamber and not name.casefold().startswith(chamber.casefold() + " ") else name
        if key in labels:
            raise ValueError(f"Duplicate committee directory entry: {key}")
        labels[key] = label
        alternatives = list(dict.fromkeys(n for n in [row["name"], *history] if n and n.casefold() not in label.casefold()))
        if alternatives:
            aliases[key] = alternatives
    # Some distinct archive IDs share even the same chamber and formal name.
    counts = Counter(labels.values())
    for key, label in labels.items():
        if counts[label] > 1:
            labels[key] = f"{label} ({key})"
    return {"facet_labels": {"committee_keys": labels},
            "facet_aliases": {"committee_keys": aliases}}


def prepare(origin, work, pin, local, *, include_hearing_editions=False, citations=None):
    ready = work / "prepared.json"
    result = json.loads(ready.read_text()) if ready.is_file() else {}
    if "committee_vocabulary" not in result:
        locate = source_files(origin, work, pin, local)
        if citations is not None and "bill_number" in citations.kinds and citations.bill_titles is None:
            citations.bill_titles = bill_evidence.load_titles(locate("bills.parquet"))
        if "records" not in result:
            result["records"] = prepare_documents(
                work, locate, include_hearing_editions=include_hearing_editions, citations=citations,
            )
        if citations is not None:
            result["citations"] = citations.summary(result["records"]) | {
                "release_id": pin["release_id"], "export_sha256": pin["text"]["sha256"],
            }
        result["committee_vocabulary"] = committee_vocabulary(locate("committees.parquet"), work / "prepared")
        save(ready, result)
    elif citations is not None and any(
        result["citations"].get(key) != value for key, value in citations.summary(result["records"]).items()
    ):
        raise ValueError("Retained citation receipt differs from the prepared archive")
    return result


def caption_sources(locate, caption_roots, counts, *, bill_titles=None):
    """Read native caption fields and bind their selected meeting evidence."""
    recordings = locate("recordings.parquet")
    resources = locate("caption_resources.parquet")
    if recordings is None:
        raise ValueError("Timed citations require selected recordings")
    read_body = caption_citations.local_body_reader(caption_roots)
    meetings = archive_field_citations.meeting_contexts(locate("meetings.parquet"), include_title=True)
    studio = caption_citations.studio_meetings(meetings)
    agendas = {}
    track_id = None
    track_titles = {}
    for caption in caption_citations.iter_fields(recordings, resources, read_body, outcomes=counts):
        href = archive_field_citations._url(caption.source_record_href)
        context = caption.citation_context
        if context["caption_track_id"] != track_id:
            track_id = context["caption_track_id"]
            track_titles.clear()
        events = tuple(context["caption_event_ids"])
        congress = archive_field_citations.recording_congress(events, meetings)
        day = archive_field_citations.recording_context(events, meetings, "document_date")
        matching = events
        if not events and (identity := caption_citations.studio_identity(context["video_key"], href)):
            day = identity[1]
            matching = tuple(sorted(studio.get(identity, ())))
        if matching not in agendas:
            agendas[matching] = caption_citations.agenda_selectors(matching, meetings)
        agenda = agendas[matching]
        basis = congress or archive_field_citations.recording_congress(matching, meetings)
        yield archive_field_citations.FieldSource(
            "recordings", caption.record_id, caption.field_path, caption.text, caption.title,
            href=href, source_url=href, congress=congress, citation_context=caption.citation_context,
            document_date=day,
            bind=partial(caption.bind, agenda_bills=agenda),
            corroborated_bill_ids=caption.compact_agenda_proofs(basis, agenda),
            caption_agenda_bills=agenda, extra_occurrences=(
                *caption.agenda_split_occurrences(agenda), *caption_citations.spoken_code_occurrences(caption.text),
                *bill_evidence.spoken_measure_occurrences(caption.text, bill_titles, basis, agenda, track_titles),
            ),
        )


def prepare_citation_fields(work, locate, citations, *, archive_fields, caption_roots):
    """Write source rows beside the document shards without changing their passage keys."""
    output = work / "prepared"
    schema = pq.read_schema(next(output.glob("archive-*.parquet")))
    receipts = work / "field-preparation"
    receipts.mkdir(exist_ok=True)
    result = {}

    def prepare_field_group(name, make_sources):
        target = output / f"fields-{name}.parquet"
        receipt = receipts / f"{name}.json"
        if target.is_file() and receipt.is_file():
            previous = json.loads(receipt.read_text())
            missing_custody = name == "captions" and any(
                previous["counts"].get(problem) for problem in (
                    "missing_track_bodies", "unreadable_track_bodies", "missing_resource_bodies", "unreadable_resource_bodies",
                )
            )
            if not missing_custody and pq.read_metadata(target).num_rows == previous["records"]:
                result[name] = previous
                return
        counts = Counter()
        records = archive_field_citations.prepare_rows(target, schema, make_sources(counts), citations, counts)
        result[name] = {"records": records, "counts": dict(sorted(counts.items()))}
        save(receipt, result[name])

    if archive_fields:
        for table in archive_field_citations.FIELDS:
            if locate(table + ".parquet") is None:
                result[table] = {"records": 0, "unavailable_in_selected_schema": True}
                continue
            prepare_field_group(table, lambda counts: archive_field_citations.source_rows(locate, table, counts))
    if caption_roots:
        prepare_field_group("captions", partial(caption_sources, locate, caption_roots, bill_titles=getattr(citations, "bill_titles", None)))
    save(work / "citation-field-coverage.json", result)
    return sum(item["records"] for item in result.values())


def filter_vocabulary(committees):
    terms = json.loads(files("congress_shared").joinpath("data/document-classifications.json").read_text(encoding="utf-8"))
    kinds = terms["kinds"]
    families = {key: entry if entry is not None else kinds[key] for key, entry in terms["families"].items()}
    groups = {"document_family": families, "document_kind": kinds}
    labels = dict(committees.get("facet_labels", {}))
    labels["chambers"] = {"house": "House", "senate": "Senate", "joint": "Joint"}
    descriptions = {
        "document_family": "A broad group of related document kinds. For example, Statement includes opening statements and witness testimony.",
        "document_kind": "A specific type assigned to a document, such as Opening Statement or Witness Testimony. A record can have more than one kind.",
    }
    help_text = {}
    for field, entries in groups.items():
        labels[field] = {key: entry["label"] for key, entry in entries.items()}
        help_text[field] = {"description": descriptions[field],
                            "values": {key: entry["description"] for key, entry in entries.items()}}
    return {**committees, "facet_labels": labels, "facet_help": help_text}


_COMPATIBLE_METADATA_KEYS = ("excerpt_key", "facet_labels", "facet_aliases", "facet_help")
_PASSAGE_MANIFEST_REQUIRED = frozenset({"release_id", "model", "dimensions", "passages", "documents", "parquet"})
_PASSAGE_MANIFEST_ALLOWED = _PASSAGE_MANIFEST_REQUIRED | {"config_version", "keyword_parquet", "layout", "passage_fields"}
DEFAULT_SWAP_WARN_GIB = 2.0
VALID_BACKENDS = ("serenedb", "vpack-server")
DEFAULT_BACKEND = "serenedb"
DEFAULT_VPACK_COLLECTION = "ct"
DEFAULT_VPACK_HOST = "172.18.0.1"
DEFAULT_VPACK_PORT = "18090"
DEFAULT_VPACK_HEALTH_URL = f"http://{DEFAULT_VPACK_HOST}:{DEFAULT_VPACK_PORT}/v1/health"
DEFAULT_VPACK_PYTHON = "/opt/spicyengine/current/venv/bin/python"
DEFAULT_VPACK_EXACT_MODE = "fsek2"
DEFAULT_VPACK_LEXICAL_MODE = "fshi1"
DEFAULT_VPACK_HEALTH_WAIT_SEC = 15.0


def _default_vpack_health_url(environ=None):
    env = os.environ if environ is None else environ
    host = env.get("SPICYENGINE_HOST", "").strip() or DEFAULT_VPACK_HOST
    port = env.get("SPICYENGINE_PORT", "").strip() or DEFAULT_VPACK_PORT
    return f"http://{host}:{port}/v1/health"


def _resolve_vpack_python(vpack_python=None, *, engine=None, environ=None):
    env = os.environ if environ is None else environ
    if vpack_python is not None:
        raw = str(vpack_python).strip()
        if not raw:
            raise ValueError("--vpack-python must not be empty")
        return raw
    env_py = env.get("SPICYENGINE_VPACK_PYTHON", "").strip()
    if env_py:
        return env_py
    default_py = Path(DEFAULT_VPACK_PYTHON)
    if default_py.is_file() and os.access(default_py, os.X_OK):
        return str(default_py)
    if engine:
        sibling_py = Path(str(engine)).parent / "python"
        if sibling_py.is_file() and os.access(sibling_py, os.X_OK):
            return str(sibling_py)
    return sys.executable


def _derive_search_url(health_url):
    parsed = urlsplit(health_url)
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1/health"):
        raise ValueError(
            f"Cannot derive /v1/search URL from health URL {health_url!r}; expected trailing /v1/health"
        )
    search_path = path[: -len("/v1/health")] + "/v1/search"
    return urlunsplit((parsed.scheme, parsed.netloc, search_path, "", ""))


def _read_expected_release_id_from_pointer(pointer_path):
    path = Path(pointer_path).resolve()
    if not path.is_file():
        raise ValueError(f"vpack release pointer not found: {path}")
    pointer = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pointer, dict):
        raise ValueError(f"vpack release pointer must be a JSON object: {path}")
    direct = pointer.get("release_id")
    if isinstance(direct, str) and re.fullmatch("[0-9a-f]{64}", direct):
        return direct
    target = None
    for key in ("release", "archive_dir", "release_dir", "current"):
        val = pointer.get(key)
        if isinstance(val, str) and val.strip():
            target = val.strip()
            break
    if not target:
        raise ValueError(f"vpack release pointer missing release directory reference: {path}")
    cand = Path(target)
    if cand.is_absolute() or ".." in cand.parts:
        raise ValueError(f"vpack release pointer target must stay inside {path.parent}: {target!r}")
    manifest_path = (path.parent / cand / "server_manifest.json").resolve()
    if not manifest_path.is_file():
        raise ValueError(f"Missing server_manifest.json for active vpack release: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    meta = manifest.get("collectionMeta") if isinstance(manifest, dict) else None
    rel_id = meta.get("release_id") if isinstance(meta, dict) else None
    if not isinstance(rel_id, str) or not re.fullmatch("[0-9a-f]{64}", rel_id):
        raise ValueError(f"Missing 64-hex collectionMeta.release_id in {manifest_path}")
    return rel_id


def resolve_backend(backend=None, environ=None):
    """Resolve and validate the target serving backend (``serenedb`` or ``vpack-server``)."""
    env = os.environ if environ is None else environ
    raw = env.get("SPICYENGINE_BACKEND", "") if backend is None else backend
    if not isinstance(raw, str):
        raise ValueError(f"Invalid backend {raw!r}; expected one of {VALID_BACKENDS}")
    normalized = raw.strip() or DEFAULT_BACKEND
    if normalized not in VALID_BACKENDS:
        raise ValueError(f"Invalid backend {normalized!r}; expected one of {VALID_BACKENDS}")
    return normalized


def _resolve_vpack_release_seq(pointer_path):
    path = Path(pointer_path)
    if not path.is_file():
        return 1
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Existing vpack release pointer is unreadable ({path}): {error}") from error
    prev = current.get("releaseSeq") if isinstance(current, dict) else None
    if isinstance(prev, int) and not isinstance(prev, bool) and prev >= 0:
        return prev + 1
    return 1


def verify_vpack_health(health_url, *, expected_release_id, expected_search_type=None,
                        expected_collection=None, timeout=15, wait_seconds=0.0,
                        poll_interval=0.5, opener=urlopen):
    """Verify top-level ``GET /v1/health`` from ``vpack-server`` fails closed on mismatch."""
    import time

    if wait_seconds < 0:
        raise ValueError("wait_seconds must be non-negative")
    deadline = time.monotonic() + float(wait_seconds)
    last_error = "health check did not run"
    while True:
        try:
            req = Request(health_url, headers={"User-Agent": "congressional-tech-release-gate/1"})
            with opener(req, timeout=timeout) as response:
                status = getattr(response, "status", None)
                if health_url.startswith(("http://", "https://")) and status != 200:
                    raise RuntimeError(f"vpack-server /v1/health returned HTTP {status}")
                data = json.loads(response.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise RuntimeError("vpack-server /v1/health did not return a JSON object")
            if data.get("ok") is not True:
                raise RuntimeError(f"vpack-server /v1/health ok is not true: {data.get('ok')!r}")
            top_release_id = data.get("release_id")
            if top_release_id != expected_release_id:
                raise RuntimeError(
                    f"vpack-server /v1/health top-level release_id {top_release_id!r} "
                    f"differs from expected {expected_release_id!r}"
                )
            top_search_type = data.get("searchType")
            if not isinstance(top_search_type, str) or not top_search_type.strip():
                raise RuntimeError(
                    f"vpack-server /v1/health missing top-level searchType: {top_search_type!r}"
                )
            if expected_search_type is not None and top_search_type != expected_search_type:
                raise RuntimeError(
                    f"vpack-server /v1/health top-level searchType {top_search_type!r} "
                    f"differs from expected {expected_search_type!r}"
                )
            if expected_collection is not None and data.get("collection") != expected_collection:
                raise RuntimeError(
                    f"vpack-server /v1/health collection {data.get('collection')!r} "
                    f"differs from expected {expected_collection!r}"
                )
            return data
        except (OSError, URLError, ValueError, RuntimeError) as error:
            last_error = str(error)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"vpack-server health verification failed ({health_url}): {last_error}")
        remaining = deadline - time.monotonic()
        time.sleep(min(poll_interval, max(0.01, remaining)))


def verify_vpack_search(health_url, *, check_query, default_collection=DEFAULT_VPACK_COLLECTION,
                        timeout=15, opener=urlopen):
    """Run a fail-closed ``POST /v1/search`` readiness probe against ``vpack-server``."""
    search_url = _derive_search_url(health_url)
    body = json.dumps(
        {"query": check_query, "limit": 1, "collection": default_collection}
    ).encode("utf-8")
    req = Request(
        search_url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "congressional-tech-release-gate/1",
        },
        method="POST",
    )
    with opener(req, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if search_url.startswith(("http://", "https://")) and status != 200:
            raise RuntimeError(f"vpack-server /v1/search returned HTTP {status}")
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("vpack-server /v1/search did not return a JSON object")
    if data.get("abstained"):
        raise RuntimeError(f"vpack-server /v1/search abstained on check query {check_query!r}")
    results = data.get("results")
    if not isinstance(results, list) or len(results) == 0:
        raise RuntimeError(f"vpack-server /v1/search returned empty results for {check_query!r}")
    return data


def verify_vpack_live(health_url, *, expected_release_id, expected_search_type=None,
                      expected_collection=DEFAULT_VPACK_COLLECTION, check_query=None,
                      wait_seconds=DEFAULT_VPACK_HEALTH_WAIT_SEC, opener=urlopen):
    """Verify ``GET /v1/health`` and optional ``POST /v1/search`` against live ``vpack-server``."""
    health = verify_vpack_health(
        health_url,
        expected_release_id=expected_release_id,
        expected_search_type=expected_search_type,
        expected_collection=expected_collection,
        wait_seconds=wait_seconds,
        opener=opener,
    )
    if check_query and check_query.strip():
        search = verify_vpack_search(
            health_url,
            check_query=check_query.strip(),
            default_collection=expected_collection,
            opener=opener,
        )
        return {"health": health, "search": search}
    return {"health": health}


def _publish_vpack(work, definition, *, release, text_sha256, engine=None,
                   validated_passages=None, vpack_pointer=None, vpack_archive_dir=None,
                   vpack_migrate_script=None, vpack_python=None, vpack_health_url=None,
                   default_collection=DEFAULT_VPACK_COLLECTION, check_query=None,
                   expected_search_type=None, vpack_health_wait_sec=DEFAULT_VPACK_HEALTH_WAIT_SEC,
                   vpack_skip_health=False, recycle_db_if_swapped=False,
                   runner=None, health_opener=urlopen):
    """Pack prepared shards via ``migrate_to_fast_search.py``, swap pointer, and verify ``/v1/health``."""
    if validated_passages is not None and validated_passages.get("layout") != passage_keywords.LAYOUT_UNIFIED:
        raise ValueError(
            "vpack-server requires unified passages (layout='unified'); "
            "pass --unified-passages (or supply a unified passages manifest)"
        )
    raw_migrate = vpack_migrate_script or os.environ.get("SPICYENGINE_MIGRATE_SCRIPT")
    if raw_migrate is None and engine and Path(str(engine)).name == "migrate_to_fast_search.py":
        raw_migrate = engine
    if not raw_migrate:
        raise ValueError(
            "Pass --vpack-migrate-script (or set SPICYENGINE_MIGRATE_SCRIPT) with --backend vpack-server"
        )
    raw_pointer = vpack_pointer or os.environ.get("SPICYENGINE_VPACK_POINTER")
    if not raw_pointer:
        raise ValueError(
            "Pass --vpack-pointer (or set SPICYENGINE_VPACK_POINTER) with --backend vpack-server"
        )
    pointer_path = Path(raw_pointer).resolve()
    pointer_path.parent.mkdir(parents=True, exist_ok=True)
    archive_out = (
        Path(vpack_archive_dir).resolve()
        if vpack_archive_dir is not None
        else pointer_path.parent / f"{default_collection}-{release[:12]}-{text_sha256[:12]}"
    )
    vpack_fields = {"key": "member_key"} | dict(definition.get("fields") or {})
    vpack_definition = dict(definition) | {
        "input": {"parquet": str(work / "prepared" / "archive-*.parquet")},
        "fields": vpack_fields,
    }
    vpack_manifest = work / "vpack-dataset.json"
    save(vpack_manifest, vpack_definition)

    py_bin = _resolve_vpack_python(vpack_python, engine=engine)
    release_seq = _resolve_vpack_release_seq(pointer_path)
    cmd = [
        py_bin,
        str(Path(raw_migrate)),
        "pack",
        "--dataset", str(vpack_manifest),
        "--out", str(archive_out),
        "--exact-mode", DEFAULT_VPACK_EXACT_MODE,
        "--lexical-mode", DEFAULT_VPACK_LEXICAL_MODE,
        "--pointer", str(pointer_path),
        "--release-seq", str(release_seq),
    ]
    if validated_passages is not None:
        vpack_passages = work / "vpack-passages.json"
        save(vpack_passages, validated_passages)
        cmd.extend(["--passages", str(vpack_passages)])

    run = runner or subprocess.run
    run(cmd, check=True)

    if recycle_db_if_swapped:
        print(
            json.dumps(
                {
                    "event": "spicyengine_vpack_skip_db_recycle",
                    "reason": "vpack-server does not use spicyengine-db.service",
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )

    if vpack_skip_health:
        return {"skipped_health": True, "pointer": str(pointer_path), "release_id": release}

    eff_health_url = (
        vpack_health_url
        or os.environ.get("SPICYENGINE_HEALTH_URL")
        or _default_vpack_health_url()
    )
    eff_search_type = (
        expected_search_type
        if expected_search_type is not None
        else ("hybrid" if validated_passages is not None else "fulltext")
    )
    return verify_vpack_live(
        eff_health_url,
        expected_release_id=release,
        expected_search_type=eff_search_type,
        expected_collection=default_collection,
        check_query=check_query,
        wait_seconds=vpack_health_wait_sec,
        opener=health_opener,
    )


def has_passage_keywords(passages):
    """Whether a passage attachment provides passage-level BM25 keyword ranking (dual or unified)."""
    return isinstance(passages, dict) and (
        passages.get("layout") == passage_keywords.LAYOUT_UNIFIED or bool(passages.get("keyword_parquet"))
    )


def read_swap_usage(meminfo=Path("/proc/meminfo")):
    """Read Linux swap totals from ``/proc/meminfo``; return None when unavailable."""
    path = Path(meminfo)
    if not path.is_file():
        return None
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ("SwapTotal:", "SwapFree:"):
            try:
                values[parts[0][:-1]] = int(parts[1]) * 1024
            except ValueError:
                return None
    if "SwapTotal" not in values or "SwapFree" not in values:
        return None
    total, free = values["SwapTotal"], values["SwapFree"]
    return {"swap_total_bytes": total, "swap_free_bytes": free, "swap_used_bytes": max(0, total - free)}


def check_post_attach_swap(*, meminfo=Path("/proc/meminfo"), threshold_gib=DEFAULT_SWAP_WARN_GIB,
                           recycle_db=False, runner=None):
    """Warn on high post-attach swap usage and optionally recycle ``spicyengine-db.service``."""
    if threshold_gib <= 0:
        raise ValueError("Swap warning threshold must be positive")
    usage = read_swap_usage(meminfo)
    if usage is None:
        return None
    threshold_bytes = int(threshold_gib * (1024 ** 3))
    used = usage["swap_used_bytes"]
    warned = used > threshold_bytes
    recycled = False
    if warned:
        event = {
            "event": "spicyengine_post_attach_swap_high",
            "swap_used_mib": round(used / (1024 ** 2), 1),
            "swap_free_mib": round(usage["swap_free_bytes"] / (1024 ** 2), 1),
            "swap_total_mib": round(usage["swap_total_bytes"] / (1024 ** 2), 1),
            "threshold_gib": threshold_gib,
            "recycle_db": bool(recycle_db),
        }
        print(json.dumps(event, sort_keys=True), file=sys.stderr)
        if recycle_db:
            run = runner or subprocess.run
            run(["systemctl", "restart", "spicyengine-db.service"], check=True)
            run(["systemctl", "start", "spicyengine.service"], check=True)
            recycled = True
    return usage | {"warned": warned, "recycled": recycled}


def engine_status(engine):
    """Query the live SpicyEngine dataset status, returning None when no dataset is published yet."""
    proc = subprocess.run([engine, "status"], check=False, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        lowered = detail.lower()
        if "publish a dataset before searching" in lowered or "does not exist" in lowered:
            return None
        raise RuntimeError(f"Unable to inspect live SpicyEngine status before publish: {detail or proc.returncode}")
    try:
        status = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Live SpicyEngine status returned invalid JSON: {error}") from error
    if not isinstance(status, dict):
        raise RuntimeError("Live SpicyEngine status did not return a JSON object")
    return status


def would_drop_passages(live_status, definition):
    """Return True when publishing definition would drop currently attached passage embeddings."""
    if not live_status or not live_status.get("passages"):
        return False
    old_dataset = live_status.get("dataset")
    if not isinstance(old_dataset, dict):
        return True
    if old_dataset == definition:
        return False
    if old_dataset.get("release_id") != definition.get("release_id"):
        return True
    mask = dict.fromkeys(_COMPATIBLE_METADATA_KEYS)
    return (old_dataset | mask) != (definition | mask)


def load_passages_manifest(path, *, release_id, expected_documents, allow_cited_reference=True):
    """Validate a passage attachment manifest before publishing a replacement dataset."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not (_PASSAGE_MANIFEST_REQUIRED <= set(raw) <= _PASSAGE_MANIFEST_ALLOWED):
        raise ValueError(
            "Passages manifest must define release_id, model, dimensions, passages, documents, and parquet"
        )
    if raw["release_id"] != release_id:
        raise ValueError(
            f"Passages manifest release_id {raw['release_id']!r} differs from target release {release_id!r}"
        )
    if type(raw["documents"]) is not int or raw["documents"] != expected_documents:
        raise ValueError(
            f"Passages manifest documents ({raw['documents']!r}) differs from prepared rows ({expected_documents})"
        )
    if type(raw["passages"]) is not int or raw["passages"] < 1:
        raise ValueError("Passages manifest must declare a positive passages count")
    if type(raw["dimensions"]) is not int or not 1 <= raw["dimensions"] <= 1024:
        raise ValueError("Passages manifest dimensions must be an integer between 1 and 1024")
    if not isinstance(raw["model"], str) or not raw["model"].strip():
        raise ValueError("Passages manifest model must be a non-empty string")
    layout = raw.get("layout", passage_keywords.LAYOUT_DUAL)
    if not isinstance(layout, str) or layout not in passage_keywords.LAYOUTS:
        raise ValueError("Passages manifest layout must be 'dual' or 'unified'")
    if layout == passage_keywords.LAYOUT_UNIFIED and "keyword_parquet" in raw:
        raise ValueError("Unified passage layout reads text from parquet and does not accept keyword_parquet")
    allowed_fields = (
        passage_keywords.ALLOWED_PASSAGE_FIELDS
        if allow_cited_reference
        else (passage_keywords.PASSAGE_FIELDS,)
    )
    if "passage_fields" in raw and (
        layout != passage_keywords.LAYOUT_UNIFIED or raw["passage_fields"] not in allowed_fields
    ):
        raise ValueError("Congressional passage_fields must declare committee_keys and document_date on unified passages")
    for key in ("parquet", "keyword_parquet"):
        if key in raw and (not isinstance(raw[key], str) or not raw[key].startswith("/")):
            raise ValueError(f"Passages manifest {key} must be an absolute mounted path")
    return raw


def sibling_passage_directory(manifest, name):
    """The sibling directory (e.g. ``keywords`` or ``unified``) for ``parquet`` = ``<serving>/*.parquet``."""
    pattern = Path(manifest["parquet"])
    if pattern.name != "*.parquet":
        raise ValueError(f"Building {name} passages requires a passages manifest parquet of <directory>/*.parquet")
    return pattern.parent, pattern.parent.parent / name


def keyword_directory(manifest):
    """The sibling ``keywords`` directory for a manifest whose ``parquet`` is ``<serving>/*.parquet``."""
    return sibling_passage_directory(manifest, "keywords")


def update(root, *, origin=ORIGIN, saved=None, local=None, engine=None, check_query=None,
           backend=None, vpack_pointer=None, vpack_archive_dir=None, vpack_migrate_script=None,
           vpack_python=None, vpack_health_url=None, default_collection=DEFAULT_VPACK_COLLECTION,
           expected_search_type=None, vpack_health_wait_sec=DEFAULT_VPACK_HEALTH_WAIT_SEC,
           vpack_skip_health=False, vpack_runner=None, vpack_health_opener=urlopen,
           staged=False, prefer_staged=False, expected_release_id=None,
           allow_drop_passages=False, passages_manifest=None,
           ensure_keywords=False, previous_keywords=None, allow_drop_passage_keywords=False,
           unified_passages=False, previous_unified=None, allow_drop_passage_fields=False,
           recycle_db_if_swapped=False, swap_warn_gib=DEFAULT_SWAP_WARN_GIB, include_hearing_editions=False,
           include_cited_authorities=False, citation_xml_originals=(), previous_citation_config=None,
           citation_references=(), citation_read_workers=1, citation_register_originals=(),
           citation_pilot=False, citation_rigor=cited_authorities.DEFAULT_RIGOR,
           citation_triage_report=None, citation_act_names=None,
           citation_archive_fields=False, citation_caption_roots=(), citation_bill_titles=None, citation_enacted_index=None,
           bill_purpose_index=None, citation_original_act_sections=None, citation_bill_sponsors=None):
    eff_backend = resolve_backend(backend)
    if vpack_skip_health and eff_backend != "vpack-server":
        raise ValueError("--vpack-skip-health requires --backend vpack-server")
    if vpack_health_wait_sec < 0:
        raise ValueError("--vpack-health-wait-sec must be non-negative")
    if ensure_keywords and unified_passages:
        raise ValueError("Cannot combine --ensure-keywords with --unified-passages")
    if (ensure_keywords or unified_passages) and passages_manifest is None:
        flag = "--unified-passages" if unified_passages else "--ensure-keywords"
        raise ValueError(f"{flag} requires --passages-manifest")
    if swap_warn_gib <= 0:
        raise ValueError("--swap-warn-gib must be positive")
    if citation_rigor not in cited_authorities.CLI_RIGOR_TIERS:
        raise ValueError(
            f"--citation-rigor must be one of {cited_authorities.CLI_RIGOR_TIERS}, got {citation_rigor!r}"
        )
    if (citation_xml_originals or previous_citation_config or citation_references
            or citation_register_originals or citation_pilot or citation_archive_fields or citation_caption_roots
            or citation_read_workers > 1
            or citation_rigor != cited_authorities.DEFAULT_RIGOR
            or citation_triage_report is not None or citation_act_names is not None or citation_bill_titles is not None
            or citation_enacted_index is not None or bill_purpose_index is not None or citation_original_act_sections is not None or citation_bill_sponsors is not None) and not include_cited_authorities:
        raise ValueError("Citation evidence and compatibility inputs require --cited-authorities")
    if type(citation_read_workers) is not int or citation_read_workers < 1:
        raise ValueError("--citation-read-workers must be a positive integer")
    caption_roots = tuple(Path(path).resolve(strict=True) for path in citation_caption_roots)
    bulk_citations = include_cited_authorities and not citation_pilot and not citation_references
    if include_cited_authorities:
        if bulk_citations:
            selectors = None
            kinds = cited_authorities.bulk_kinds()
            coverage_targets = cited_authorities.kind_coverage(kinds)
        else:
            selectors = cited_authorities.coverage(citation_references)
            kinds = tuple(sorted({selector.partition(":")[0] for selector in selectors}))
            coverage_targets = selectors
        register_originals = cited_authorities.pinned_register(
            citation_register_originals, coverage_targets, bulk_mode=bulk_citations,
        )
        sponsors = None
        if citation_bill_sponsors is not None and "bill_number" in kinds:
            from viewer_publication.bill_sponsors import BillSponsors
            sponsors = BillSponsors(citation_bill_sponsors)
        original_act_sections = (act_evidence.OriginalActSections(citation_original_act_sections)
                                 if citation_original_act_sections is not None and "usc_section" in kinds else None)
        bill_registry = None
        if bill_purpose_index is not None and "bill_number" in kinds:
            from spicy_docs_citations.bill_registry import BillRegistryIndex
            bill_registry = BillRegistryIndex.from_manifest(bill_purpose_index, parquet_file=pq.ParquetFile)
        enacted_names = None
        if citation_enacted_index is not None:
            from spicy_docs_citations.enacted_names import EnactedNameIndex
            enacted_names = EnactedNameIndex.from_manifest(citation_enacted_index, parquet_file=pq.ParquetFile)
        act_names, act_names_digest = cited_authorities.load_act_names(citation_act_names)
        record_misses = citation_triage_report is not None
        citation_policy = cited_authorities.resolve_policy(rigor=citation_rigor, record_misses=record_misses)
    else:
        selectors = None
        kinds = None
        coverage_targets = ()
        register_originals = {}
        act_names, act_names_digest = None, None
        record_misses = False
        citation_policy = None
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pin = resolve(origin, saved, staged=staged, prefer_staged=prefer_staged,
                      expected_release_id=expected_release_id)
        release = pin["release_id"]
        version = Path(release) / pin["text"]["sha256"]
        legacy = root / "search-v1" / version
        if include_cited_authorities:
            include_hearing_editions = True
            if bulk_citations:
                recipe = ENGINE_EVIDENCE_RECIPE
            elif selectors != cited_authorities.PILOT_COVERAGE:
                recipe = CITATION_BATCH_RECIPE
            else:
                recipe = CITED_AUTHORITIES_RECIPE
            reader_version = cited_authorities.reader_version_for(
                kinds=kinds,
                policy=citation_policy,
                act_names_mode="vocab" if act_names is not None else "prose",
                act_names_digest=act_names_digest,
            )
            originals = cited_authorities.pinned_xml(citation_xml_originals)
            previous = cited_authorities.previous_config(previous_citation_config, pin)
            evidence_inputs = [
                reader_version, sorted(originals), sorted(cited_authorities.truncated_bodies(pin["text"])),
                previous, cited_authorities.SOURCE_ROLE_VERSION, list(coverage_targets),
            ]
            if register_originals:
                evidence_inputs.append(sorted(register_originals.items()))
            if act_names_digest is not None:
                evidence_inputs.append(act_names_digest)
            if "usc_section" in kinds or ("act_relative" in kinds and act_names):
                evidence_inputs.append(act_evidence.VERSION)
            if enacted_names is not None:
                evidence_inputs.append(enacted_names.digest)
            if bill_registry is not None:
                evidence_inputs.append(bill_registry.digest)
            if sponsors is not None:
                evidence_inputs.append(sponsors.digest)
            if original_act_sections is not None:
                evidence_inputs.append(original_act_sections.digest)
            if citation_archive_fields or caption_roots:
                evidence_inputs.append(archive_field_citations.VERSION)
            if citation_archive_fields:
                evidence_inputs.append(archive_field_citations.FIELDS)
            if caption_roots:
                evidence_inputs.append([caption_citations.VERSION, archive_field_citations.CAPTION_CONTEXT_VERSION,
                                        *(str(path) for path in caption_roots)])
            if kinds is not None and {"bill_number", "committee_report"}.intersection(kinds):
                evidence_inputs.append(bill_evidence.VERSION)
                if citation_bill_titles is not None:
                    with Path(citation_bill_titles).open("rb") as stream:
                        evidence_inputs.append(file_digest(stream, "sha256").hexdigest())
            evidence_identity = sha256(cited_authorities.dumps(evidence_inputs).encode()).hexdigest()
            work = root / recipe / version / evidence_identity
        elif include_hearing_editions:
            work = root / HEARING_EDITIONS_RECIPE / version
        else:
            work = legacy if (legacy / "prepared.json").is_file() else root / RECIPE / version
        work.mkdir(parents=True, exist_ok=True)
        if not (work / "pin.json").is_file():
            save(work / "pin.json", pin)
        field_records = 0
        if include_cited_authorities:
            titles = bill_evidence.load_titles(citation_bill_titles) if citation_bill_titles is not None else None
            if bill_registry is not None:
                if titles is None:
                    locate = source_files(origin, work, pin, local)
                    titles = bill_evidence.load_titles(locate("bills.parquet"))
                titles = titles.with_registry(bill_registry)
            cache = root / recipe / "reads.sqlite"
            with closing(cited_authorities.CitationGeneration(
                work, cache, pin["text"], originals,
                previous=previous,
                selectors=selectors,
                kinds=kinds,
                policy=citation_policy,
                record_misses=record_misses,
                act_names=act_names,
                act_names_digest=act_names_digest,
                enacted_names=enacted_names,
                original_act_sections=original_act_sections,
                read_workers=citation_read_workers,
                register_originals=register_originals,
                reader_version=reader_version,
                bill_titles=titles,
                bill_sponsors=sponsors,
            )) as citations:
                ready = prepare(origin, work, pin, local, include_hearing_editions=True, citations=citations)
                if citation_archive_fields or caption_roots:
                    locate = source_files(origin, work, pin, local)
                    if citations.bill_titles is None and "bill_number" in citations.kinds:
                        citations.bill_titles = bill_evidence.load_titles(locate("bills.parquet"))
                    field_records = prepare_citation_fields(
                        work, locate, citations, archive_fields=citation_archive_fields, caption_roots=caption_roots,
                    )
                if citation_triage_report is not None:
                    report = citations.triage_report(release_id=release, export_sha256=pin["text"]["sha256"])
                    save(Path(citation_triage_report), report)
        else:
            ready = prepare(origin, work, pin, local, include_hearing_editions=include_hearing_editions)
        definition = {"input": {"parquet": str(work / "serving" / "*.parquet")}, "text_storage": "source",
                      "excerpt_key": "text_sha256",
                      "label": f"Congressional archive · {release[:12]}", "release_id": release,
                      **filter_vocabulary(ready["committee_vocabulary"]),
                      "fields": FIELDS | {"listed_on": "listed_on", "pdf_url": "pdf_url"}}
        if include_hearing_editions:
            definition["fields"].update(hearing_editions.FIELDS)
        if include_cited_authorities:
            definition["fields"].update(cited_authorities.FIELDS)
            definition["cited_reference_coverage"] = list(coverage_targets)
            if citation_archive_fields or caption_roots:
                definition["fields"]["source_digests"] = {"body": "text_sha256"}
        if work == legacy:
            # A completed v1 release keeps its index and immutable shards, including on restore.
            links = work / "source-links.parquet"
            if not links.is_file():
                locate = source_files(origin, work, pin, local)
                temporary = links.with_suffix(".partial")
                with closing(duckdb.connect(config={"threads": 1})) as db:
                    load_documents(db, locate, include_meetings=False)
                    db.sql("""SELECT 'archive-documents:' || lower(hex(link_key)) AS id, listed_on, pdf_url
                              FROM documents WHERE listed_on IS NOT NULL OR pdf_url IS NOT NULL
                              ORDER BY id""").write_parquet(str(temporary), compression="zstd", row_group_size=2048)
                with temporary.open("rb") as complete:
                    os.fsync(complete.fileno())
                temporary.replace(links)
            definition.update(fields=FIELDS, source_links=str(links))
        # Once preparation commits, only the search partitions are needed locally.
        for name in {"body_text.parquet", *(Path(p["key"]).name for p in pin["text"].get("shards", ())),
                     "detail.parquet", "sources.parquet", "committees.parquet",
                     "meetings.parquet", "links.parquet", "recordings.parquet", "caption_resources.parquet",
                     *(table + ".parquet" for table in archive_field_citations.FIELDS)}:
            (work / "downloads" / name).unlink(missing_ok=True)
        manifest = work / "dataset.json"
        if not manifest.exists() or json.loads(manifest.read_text()) != definition:
            save(manifest, definition)
        should_publish = bool(engine) or (
            eff_backend == "vpack-server"
            and bool(
                vpack_pointer
                or os.environ.get("SPICYENGINE_VPACK_POINTER")
                or vpack_migrate_script
                or os.environ.get("SPICYENGINE_MIGRATE_SCRIPT")
            )
        )
        if should_publish:
            live_status = []

            def live():
                if not live_status:
                    if eff_backend == "vpack-server" and (
                        not engine or Path(str(engine)).name == "migrate_to_fast_search.py"
                    ):
                        live_status.append(None)
                    else:
                        live_status.append(engine_status(engine))
                return live_status[0]

            validated_passages = (
                load_passages_manifest(
                    passages_manifest,
                    release_id=release,
                    expected_documents=ready["records"],
                    allow_cited_reference=include_cited_authorities,
                )
                if passages_manifest is not None
                else None
            )
            if validated_passages is not None and ensure_keywords:
                if validated_passages.get("layout") == passage_keywords.LAYOUT_UNIFIED:
                    raise ValueError("Cannot use --ensure-keywords with a layout='unified' passages manifest")
                # Build before publishing: a failed build must leave the live index and its passages intact.
                serving, keywords = keyword_directory(validated_passages)
                declared = validated_passages.get("keyword_parquet")
                if declared is not None and declared != str(keywords / "*.parquet"):
                    raise ValueError(f"Passages manifest keyword_parquet {declared!r} differs from {keywords}/*.parquet")
                if previous_keywords is None:
                    attached = ((live() or {}).get("passages") or {}).get("keyword_parquet")
                    previous_keywords = Path(attached).parent if attached else None
                passage_keywords.ensure_keywords(
                    serving, work / "prepared", keywords, release_id=release, previous=previous_keywords,
                    expected_passages=validated_passages["passages"], expected_documents=ready["records"])
                validated_passages = validated_passages | {"keyword_parquet": str(keywords / "*.parquet")}
            if validated_passages is not None and unified_passages:
                target_passage_fields = passage_keywords.passage_fields_for(
                    include_cited_reference=include_cited_authorities,
                )
                if validated_passages.get("passage_fields") == target_passage_fields:
                    raise ValueError("The passages manifest already declares passage_fields")
                if not include_cited_authorities and "passage_fields" in validated_passages:
                    raise ValueError("The passages manifest already declares passage_fields")
                legacy_unified = validated_passages.get("layout") == passage_keywords.LAYOUT_UNIFIED
                target_dir_name = (
                    passage_keywords.UNIFIED_CITATIONS_DIRECTORY
                    if include_cited_authorities
                    else passage_keywords.UNIFIED_DIRECTORY
                )
                serving, unified = sibling_passage_directory(validated_passages, target_dir_name)
                if not legacy_unified and previous_unified is None:
                    live_passages = (live() or {}).get("passages") or {}
                    if live_passages.get("layout") == passage_keywords.LAYOUT_UNIFIED and live_passages.get("parquet"):
                        previous_unified = Path(live_passages["parquet"]).parent
                built = passage_keywords.build_unified_passages(
                    serving, work / "prepared", unified, release_id=release,
                    dimensions=validated_passages["dimensions"], previous=previous_unified,
                    expected_passages=validated_passages["passages"], expected_documents=ready["records"],
                    from_unified=legacy_unified,
                    include_cited_reference=include_cited_authorities)
                validated_passages = {
                    k: v for k, v in validated_passages.items() if k != "keyword_parquet"
                } | {"parquet": str(unified / "*.parquet"), "layout": built["layout"],
                     "passage_fields": built["passage_fields"]}
            if (validated_passages is not None and not has_passage_keywords(validated_passages)
                    and not allow_drop_passage_keywords):
                live_passages = (live() or {}).get("passages")
                if has_passage_keywords(live_passages):
                    source = live_passages.get("keyword_parquet") or live_passages.get("parquet")
                    raise RuntimeError(
                        f"Refusing to attach vector-only passages to {release[:12]}: live SpicyEngine ranks passages "
                        f"by keyword from {source}. Pass --ensure-keywords or --unified-passages to preserve "
                        f"passage keyword ranking, or --allow-drop-passage-keywords to attach vectors only."
                    )
            if (validated_passages is not None and not allow_drop_passage_fields
                    and (not validated_passages.get("passage_fields")
                         or (include_cited_authorities
                             and validated_passages.get("passage_fields")
                             != passage_keywords.PASSAGE_FIELDS_WITH_CITATIONS))):
                live_fields = ((live() or {}).get("passages") or {}).get("passage_fields") or {}
                new_fields = validated_passages.get("passage_fields") or {}
                live_filters = set(live_fields.get("filters", ()))
                new_filters = set(new_fields.get("filters", ()))
                live_dates = set(live_fields.get("dates", ()))
                new_dates = set(new_fields.get("dates", ()))
                if live_fields and (not (live_filters <= new_filters) or not (live_dates <= new_dates)):
                    raise RuntimeError(
                        f"Refusing to attach passages without filter fields to {release[:12]}. "
                        "Pass --unified-passages to preserve passage fields or --allow-drop-passage-fields for rollback."
                    )
            if validated_passages is None and not allow_drop_passages:
                live_now = live()
                if would_drop_passages(live_now, definition):
                    attached = live_now["passages"]
                    live_release = attached.get("release_id") or (live_now.get("dataset") or {}).get("release_id")
                    raise RuntimeError(
                        f"Refusing to publish {release[:12]} without passages: live SpicyEngine currently has "
                        f"{attached.get('passages')} attached passages ({attached.get('model')}) on release "
                        f"{str(live_release)[:12]}. Pass --passages-manifest <path> to attach matching passages "
                        f"or --allow-drop-passages to publish full-text only."
                    )
            if eff_backend == "vpack-server":
                _publish_vpack(
                    work,
                    definition,
                    release=release,
                    text_sha256=pin["text"]["sha256"],
                    engine=engine,
                    validated_passages=validated_passages,
                    vpack_pointer=vpack_pointer,
                    vpack_archive_dir=vpack_archive_dir,
                    vpack_migrate_script=vpack_migrate_script,
                    vpack_python=vpack_python,
                    vpack_health_url=vpack_health_url,
                    default_collection=default_collection,
                    check_query=check_query,
                    expected_search_type=expected_search_type,
                    vpack_health_wait_sec=vpack_health_wait_sec,
                    vpack_skip_health=vpack_skip_health,
                    recycle_db_if_swapped=recycle_db_if_swapped,
                    runner=vpack_runner,
                    health_opener=vpack_health_opener,
                )
            else:
                args = [engine, "publish", str(manifest), "--shards-from", str(work / "prepared"),
                        "--expected-rows", str(ready["records"] + field_records)]
                if check_query:
                    args.extend(["--check-query", check_query])
                if validated_passages is not None:
                    published = subprocess.run(args, check=True, stdout=subprocess.PIPE, text=True)
                    try:
                        config = json.loads(published.stdout)
                    except json.JSONDecodeError as error:
                        raise RuntimeError(f"SpicyEngine publish did not return JSON config: {error}") from error
                    revision = config.get("revision") if isinstance(config, dict) else None
                    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
                        raise RuntimeError("SpicyEngine publish output did not include a 64-hex revision")
                    stamped = work / "passages-attach.json"
                    save(stamped, validated_passages | {"config_version": revision})
                    subprocess.run([engine, "attach-passages", str(stamped)], check=True)
                    check_post_attach_swap(threshold_gib=swap_warn_gib, recycle_db=recycle_db_if_swapped)
                else:
                    subprocess.run(args, check=True)
        return work


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--root", type=Path, help="Prepare a dataset under this directory")
    action.add_argument("--write-input-pin", type=Path, help="Record selected immutable inputs without preparing data")
    action.add_argument("--vpack-verify-only", action="store_true",
                        help="Verify live vpack-server /v1/health and optional /v1/search against active pointer")
    parser.add_argument("--pin", type=Path, help="Replay a saved pin.json, including after the upstream pointer moves")
    parser.add_argument("--source-dir", type=Path, help="Reuse matching local detail, sources and body_text Parquet")
    parser.add_argument("--engine", help="Installed spicyengine executable; omit to prepare only")
    parser.add_argument("--backend", choices=VALID_BACKENDS, default=None,
                        help="Serving backend: serenedb (default) or vpack-server (or SPICYENGINE_BACKEND)")
    parser.add_argument("--vpack-pointer", type=Path, default=None,
                        help="Atomic release_pointer JSON path for --backend vpack-server (or SPICYENGINE_VPACK_POINTER)")
    parser.add_argument("--vpack-archive-dir", type=Path, default=None,
                        help="Optional output archive directory for --backend vpack-server")
    parser.add_argument("--vpack-migrate-script", type=Path, default=None,
                        help="Path to migrate_to_fast_search.py for --backend vpack-server (or SPICYENGINE_MIGRATE_SCRIPT)")
    parser.add_argument("--vpack-python", type=Path, default=None,
                        help=f"Python interpreter with fast_search for --backend vpack-server (or SPICYENGINE_VPACK_PYTHON; default: {DEFAULT_VPACK_PYTHON} when executable)")
    parser.add_argument("--vpack-skip-health", action="store_true",
                        help="Skip post-pack /v1/health verification during initial bootstrap before starting vpack-server")
    parser.add_argument("--vpack-health-url", default=None,
                        help=f"Health URL for --backend vpack-server (default: {DEFAULT_VPACK_HEALTH_URL})")
    parser.add_argument("--default-collection", default=DEFAULT_VPACK_COLLECTION,
                        help=f"Default collection name verified on /v1/health (default: {DEFAULT_VPACK_COLLECTION})")
    parser.add_argument("--expected-search-type", default=None,
                        help="Expected top-level searchType on /v1/health (default: hybrid with passages, fulltext otherwise)")
    parser.add_argument("--vpack-health-wait-sec", type=float, default=DEFAULT_VPACK_HEALTH_WAIT_SEC,
                        help=f"Seconds to poll /v1/health after pointer swap (default: {DEFAULT_VPACK_HEALTH_WAIT_SEC})")
    parser.add_argument("--hearing-editions", action="store_true",
                        help="Prepare reviewed hearing groups and aliases for a compatible SpicyEngine")
    parser.add_argument("--cited-authorities", action="store_true",
                        help="Prepare full BULK_CITATION_KINDS evidence and reviewed hearing editions")
    parser.add_argument("--citation-archive-fields", action=argparse.BooleanOptionalAction, default=None,
                        help="Index eligible archive metadata and labels (default with --cited-authorities)")
    parser.add_argument("--citation-caption-body-root", type=Path, action="append", default=[],
                        help="Index selected timed tracks from a retained archive or raw body store")
    parser.add_argument("--citation-pilot", action="store_true",
                        help="Narrow citation coverage to the Executive Order 13747 pilot instead of full kinds")
    parser.add_argument("--citation-reference", action="append", default=[],
                        help="Narrow citation coverage to the EO pilot plus these exact shared-reader selectors")
    parser.add_argument("--citation-bill-sponsors", type=Path,
                        help="Use pinned legislator and BILLSTATUS sources for dated speaker video labels")
    parser.add_argument("--citation-enacted-index", type=Path,
                        help="Use a digest-pinned enacted-law name manifest for dated archive sources")
    parser.add_argument("--citation-original-act-sections", type=Path,
                        help="Verify formally titled historical Act sections with pinned OLRC name, date and Code tables")
    parser.add_argument("--bill-purpose-index", type=Path,
                        help="Pin official bill titles and Congressional Research Service summaries for paired registry bills")
    parser.add_argument("--citation-bill-titles", type=Path,
                        help="Use a retained bills Parquet edition for title-corroborated references; defaults to the selected archive's bills")
    parser.add_argument("--citation-rigor", choices=cited_authorities.CLI_RIGOR_TIERS,
                        default=cited_authorities.DEFAULT_RIGOR,
                        help=f"Citation extraction rigor tier (default: {cited_authorities.DEFAULT_RIGOR})")
    parser.add_argument("--citation-triage-report", type=Path,
                        help="Write an opt-in structured citation miss-triage JSON report (zero overhead when omitted)")
    parser.add_argument("--citation-act-names", type=Path,
                        help="Optional RefSpec usc-popular-names.parquet (or directory/JSON) for act_relative extraction")
    parser.add_argument("--citation-read-workers", type=int, default=1,
                        help="Read uncached bodies for citation extraction in parallel")
    parser.add_argument("--citation-register-original", action="append", type=Path, default=[],
                        help="Retained Federal Register publisher JSON for a covered document identifier")
    parser.add_argument("--citation-xml-original", action="append", type=Path, default=[],
                        help="Retained original bill XML to bind to a selected archive member by SHA-256")
    parser.add_argument("--previous-citation-config", type=Path,
                        help="Verify saved links against prior serving shards for the same archive release")
    parser.add_argument("--check-query", help="Search to verify before activating a new index")
    parser.add_argument("--staged", action="store_true", help="Resolve staged candidate pointers ahead of the live flip")
    parser.add_argument("--prefer-staged", action="store_true", help="Prefer active staged candidate pointers, else live")
    parser.add_argument("--release-id", help="Require this exact 64-hex release ID")
    parser.add_argument("--allow-drop-passages", action="store_true",
                        help="Permit publishing a replacement index even when live SpicyEngine has attached passages")
    parser.add_argument("--passages-manifest", type=Path,
                        help="Attach matching passage embeddings immediately after publishing (stamps config_version)")
    parser.add_argument("--ensure-keywords", action="store_true",
                        help="Build and verify keyword passages in the sibling keywords/ directory before publishing")
    parser.add_argument("--previous-keywords", type=Path,
                        help="Hard-link unchanged files from this keyword directory (default: the live one)")
    parser.add_argument("--unified-passages", action="store_true",
                        help="Build or migrate unified passages with filter fields in sibling unified-v2/")
    parser.add_argument("--previous-unified", type=Path,
                        help="Hard-link unchanged files from this unified directory (default: live unified dir)")
    parser.add_argument("--allow-drop-passage-keywords", action="store_true",
                        help="Permit attaching vector-only passages when live SpicyEngine ranks passages by keyword")
    parser.add_argument("--allow-drop-passage-fields", action="store_true",
                        help="Permit rollback to an attachment without passage filter fields")
    parser.add_argument("--recycle-db-if-swapped", action="store_true",
                        help="Restart spicyengine-db.service after attach-passages if swap usage exceeds --swap-warn-gib "
                             "(requires root/systemctl privileges)")
    parser.add_argument("--swap-warn-gib", type=float, default=DEFAULT_SWAP_WARN_GIB,
                        help=f"Warn (or recycle with --recycle-db-if-swapped) when post-attach swap exceeds this GiB "
                             f"(default: {DEFAULT_SWAP_WARN_GIB})")
    args = parser.parse_args()
    if args.ensure_keywords and args.unified_passages:
        parser.error("Cannot combine --ensure-keywords with --unified-passages")
    if (args.ensure_keywords or args.unified_passages) and args.passages_manifest is None:
        parser.error("--ensure-keywords and --unified-passages require --passages-manifest")
    if args.swap_warn_gib <= 0:
        parser.error("--swap-warn-gib must be positive")
    if args.vpack_health_wait_sec < 0:
        parser.error("--vpack-health-wait-sec must be non-negative")
    try:
        eff_backend = resolve_backend(args.backend)
    except ValueError as error:
        parser.error(str(error))
    if args.write_input_pin is not None:
        if args.engine or args.source_dir:
            parser.error("--write-input-pin records the selected inputs without preparing or publishing a dataset")
        if (args.citation_reference or args.citation_register_original or args.citation_pilot
                or args.citation_archive_fields or args.citation_caption_body_root
                or args.citation_rigor != cited_authorities.DEFAULT_RIGOR
                or args.citation_triage_report is not None or args.citation_act_names is not None or args.citation_bill_titles is not None
                or args.citation_enacted_index is not None or args.bill_purpose_index is not None or args.citation_original_act_sections is not None or args.citation_bill_sponsors is not None):
            parser.error("Citation selectors and publisher records require --root")
        if args.citation_read_workers != 1:
            parser.error("--citation-read-workers requires --root")
        pin = resolve(ORIGIN, args.pin, staged=args.staged, prefer_staged=args.prefer_staged,
                      expected_release_id=args.release_id)
        save(args.write_input_pin, pin)
        return
    if args.vpack_verify_only:
        if eff_backend != "vpack-server":
            parser.error("--vpack-verify-only requires --backend vpack-server")
        if args.vpack_skip_health:
            parser.error("--vpack-verify-only cannot be combined with --vpack-skip-health")
        expected_rel = args.release_id
        if expected_rel is None:
            raw_ptr = args.vpack_pointer or os.environ.get("SPICYENGINE_VPACK_POINTER")
            if not raw_ptr:
                parser.error("--vpack-verify-only requires --release-id or --vpack-pointer")
            expected_rel = _read_expected_release_id_from_pointer(raw_ptr)
        eff_url = (
            args.vpack_health_url
            or os.environ.get("SPICYENGINE_HEALTH_URL")
            or _default_vpack_health_url()
        )
        print(json.dumps(verify_vpack_live(
            eff_url,
            expected_release_id=expected_rel,
            expected_search_type=args.expected_search_type,
            expected_collection=args.default_collection,
            check_query=args.check_query,
            wait_seconds=args.vpack_health_wait_sec,
        ), sort_keys=True))
        return
    if args.vpack_skip_health and eff_backend != "vpack-server":
        parser.error("--vpack-skip-health requires --backend vpack-server")
    print(update(args.root, saved=args.pin, local=args.source_dir, engine=args.engine,
                 check_query=args.check_query,
                 backend=eff_backend,
                 vpack_pointer=args.vpack_pointer,
                 vpack_archive_dir=args.vpack_archive_dir,
                 vpack_migrate_script=args.vpack_migrate_script,
                 vpack_python=args.vpack_python,
                 vpack_health_url=args.vpack_health_url,
                 default_collection=args.default_collection,
                 expected_search_type=args.expected_search_type,
                 vpack_health_wait_sec=args.vpack_health_wait_sec,
                 vpack_skip_health=args.vpack_skip_health,
                 staged=args.staged, prefer_staged=args.prefer_staged,
                 expected_release_id=args.release_id, allow_drop_passages=args.allow_drop_passages,
                 passages_manifest=args.passages_manifest, ensure_keywords=args.ensure_keywords,
                 previous_keywords=args.previous_keywords,
                 allow_drop_passage_keywords=args.allow_drop_passage_keywords,
                 allow_drop_passage_fields=args.allow_drop_passage_fields,
                 unified_passages=args.unified_passages, previous_unified=args.previous_unified,
                 include_hearing_editions=args.hearing_editions,
                 include_cited_authorities=args.cited_authorities,
                 citation_pilot=args.citation_pilot,
                 citation_references=args.citation_reference,
                 citation_rigor=args.citation_rigor,
                 citation_triage_report=args.citation_triage_report,
                 citation_act_names=args.citation_act_names,
                 citation_enacted_index=args.citation_enacted_index,
                 citation_bill_titles=args.citation_bill_titles,
                 bill_purpose_index=args.bill_purpose_index,
                 citation_original_act_sections=args.citation_original_act_sections,
                 citation_bill_sponsors=args.citation_bill_sponsors,
                 citation_archive_fields=(args.cited_authorities if args.citation_archive_fields is None
                                          else args.citation_archive_fields),
                 citation_caption_roots=args.citation_caption_body_root,
                 citation_read_workers=args.citation_read_workers,
                 citation_register_originals=args.citation_register_original,
                 citation_xml_originals=args.citation_xml_original,
                 previous_citation_config=args.previous_citation_config,
                 recycle_db_if_swapped=args.recycle_db_if_swapped, swap_warn_gib=args.swap_warn_gib))


if __name__ == "__main__":
    main()

"""Write local member-mention evidence from a pinned archive and selected text."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from importlib.metadata import version
import inspect
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from congress_shared.custody import verify_local_file, write_atomic_bytes
from viewer_publication.archive_format import release_identity
from viewer_publication import member_mention_fields as extra_fields
from viewer_publication import member_mention_retained as retained_fields


# Match the archive search writer's selection of visible individual documents.
DOCUMENT_COLUMNS = ("link_key", "saved_body", "hidden", "format", "congress", "title", "description",
                    "document_date", "document_date_status", "published_on", "page_metadata")
DOCUMENT_FIELDS = ("detail.title", "detail.description", "detail.page_metadata[].value",
                   "sources.link_text", "body_text.text")
MEETING_FIELDS = (
    "meetings.title", "meetings.description", "meetings.document_references[].name",
    "meetings.document_references[].description", "meetings.videos[].name",
)
# All paths below are source values in the named table, before display fallbacks.
ANCILLARY_FIELDS = {
    "videos": ("video_key", ("title", "source_description"), ("video_published_at", "published_at")),
    "committee_records": ("record_key", ("source_description",), ()),
    "bills": ("bill_id", ("title", "short_title"), ("introduced",)),
    "nominations": ("nomination_id", ("description",), ("received",)),
}
BILL_INTRODUCTION_ACTIONS = {"introduced in house", "introduced in senate"}
SCHEMA = pa.schema([
    pa.field("record_type", pa.string(), nullable=False),
    pa.field("record_id", pa.string(), nullable=False),
    pa.field("source_field", pa.string(), nullable=False),
    pa.field("source_index", pa.int32()),
    pa.field("source_item_id", pa.string()),
    pa.field("source_url", pa.string()),
    pa.field("source_body_sha256", pa.string()),
    pa.field("source_text_sha256", pa.string(), nullable=False),
    pa.field("congress", pa.int16()),
    pa.field("as_of", pa.date32()),
    pa.field("date_basis", pa.string()),
    pa.field("span_start", pa.int64(), nullable=False),
    pa.field("span_end", pa.int64(), nullable=False),
    pa.field("quote", pa.string(), nullable=False),
    pa.field("bioguide", pa.string()),
    pa.field("status", pa.string(), nullable=False),
    pa.field("rule", pa.string(), nullable=False),
    pa.field("source_pointer", pa.string()),
    pa.field("source_generation", pa.string()),
    pa.field("source_reference", pa.string()),
])


@dataclass(frozen=True)
class Record:
    record_type: str
    record_id: str
    congress: int | None
    as_of: date | None
    date_basis: str | None

    def evidence(self):
        return {
            "record_type": self.record_type, "record_id": self.record_id, "congress": self.congress,
            "as_of": self.as_of, "date_basis": self.date_basis,
        }


def parquet_rows(table, columns, batch_size=1024):
    for batch in table.iter_batches(columns=columns, batch_size=batch_size):
        yield from batch.to_pylist()


def selected_documents(table):
    for ordinal, row in enumerate(parquet_rows(table, DOCUMENT_COLUMNS)):
        if row["hidden"] is True or row["format"] == "zip":
            continue
        when = row["document_date"] if row["document_date_status"] == "accepted" else None
        stamp = (when, "detail.document_date:accepted") if when is not None else (
            (row["published_on"], "detail.published_on") if row["published_on"] is not None else (None, None)
        )
        yield ordinal, Record("archive_document", row["link_key"].hex(), row["congress"], *stamp), row


def selected_inputs(archive, body_text, body_text_pin):
    manifest = json.loads((archive / "manifest.json").read_text())
    release = release_identity(manifest["schema_version"], manifest["files"])
    pin = json.loads(body_text_pin.read_text())
    if manifest["release_id"] != release or pin["release_id"] != release:
        raise ValueError("Archive manifest and selected body-text pin must name the same release")
    entries = {item["name"]: item for item in manifest["files"]}
    if len(entries) != len(manifest["files"]):
        raise ValueError("Duplicate file name in archive manifest")
    if pin["detail"] != {key: entries["detail.parquet"][key] for key in ("sha256", "size")}:
        raise ValueError("Selected body-text pin differs from the archive detail file")
    tables, inputs = {}, {}
    for name in ("detail", "sources", "meetings", *dict.fromkeys((*ANCILLARY_FIELDS, *extra_fields.FIELDS))):
        path = archive / (name + ".parquet")
        entry = entries.get(path.name)
        if entry is None:
            continue
        verify_local_file(path, entry["sha256"], entry["size"])
        table = pq.ParquetFile(path)
        if table.metadata.num_rows != entry["rows"]:
            raise ValueError(f"Archive manifest row count differs from {path.name}")
        inputs[name] = {"path": str(path.resolve()), "sha256": entry["sha256"], "rows": entry["rows"]}
        tables[name] = table
    verify_local_file(body_text, pin["sha256"], pin["bytes"])
    body = pq.ParquetFile(body_text)
    if pin.get("rows") != body.metadata.num_rows:
        raise ValueError("Selected body-text row count differs from its pin")
    inputs["body_text"] = {"path": str(body_text.resolve()), "sha256": pin["sha256"], "rows": pin["rows"]}
    return release, tables, body, inputs


def load_index(legislator_files, roster_as_of):
    try:
        from spicy_docs_members import MemberMentionIndex, nickname_table_sha256
    except ModuleNotFoundError as exc:
        if exc.name == "spicy_docs_members":
            raise ValueError("Install the local SpicyDocs member-mention candidate wheel in this environment") from exc
        raise
    records, inputs = [], []
    for path in legislator_files:
        data = path.read_bytes()
        source = json.loads(data)
        if not isinstance(source, list) or not source:
            raise ValueError(f"Expected a populated native legislators JSON array: {path}")
        inputs.append({"path": str(path.resolve()), "sha256": sha256(data).hexdigest(), "records": len(source)})
        records.extend(source)
    reader_path = Path(inspect.getfile(MemberMentionIndex)).resolve()
    reader = {
        "module": MemberMentionIndex.__module__, "version": version("spicy-docs-members"),
        "sha256": verify_local_file(reader_path)["sha256"],
        "nickname_table": {"resource": "person_nicknames.csv", "sha256": nickname_table_sha256()},
    }
    return MemberMentionIndex.from_legislators(records, roster_as_of=roster_as_of.isoformat()), inputs, reader


class OccurrenceWriter:
    def __init__(self, writer, index):
        self.writer = writer
        self.index = index
        self.buffer = []
        fields = (*DOCUMENT_FIELDS, *MEETING_FIELDS, *(
            f"{table}.{field}" for table, (_, columns, _) in ANCILLARY_FIELDS.items() for field in columns
        ))
        fields += tuple(f"{table}.{field.path}" for table, bindings in extra_fields.FIELDS.items() for field in bindings)
        self.coverage = {field: Counter() for field in fields}
        self.date_coverage = {field: Counter() for field in fields}
        self.rows = 0
        self.video_days = defaultdict(set)

    def flush(self):
        if self.buffer:
            self.writer.write_table(pa.Table.from_pylist(self.buffer, schema=SCHEMA))
            self.buffer.clear()

    def add(self, record, field, text, *, source_index=None, source_item_id=None, source_url=None,
            source_body_sha256=None, text_sha256=None, matches=None, source_pointer=None,
            source_generation=None, source_reference=None):
        counts = self.coverage[field]
        counts["source_values"] += 1
        if not text or not text.strip():
            counts["empty_or_missing"] += 1
            return
        counts["scanned"] += 1
        self.date_coverage[field][record.date_basis or "no_source_date"] += 1
        if record.as_of is None:
            counts["without_as_of"] += 1
        context = record.evidence() | {
            "source_field": field, "source_index": source_index, "source_item_id": source_item_id,
            "source_url": source_url, "source_body_sha256": source_body_sha256,
            "source_pointer": source_pointer, "source_generation": source_generation,
            "source_reference": source_reference,
            "source_text_sha256": text_sha256 or sha256(text.encode()).hexdigest(),
        }
        found = False
        if matches is None:
            matches = self.scan(record, text)
        for match in matches:
            if not (0 <= match.start < match.end <= len(text)) or text[match.start:match.end] != match.quote:
                raise ValueError(f"Reader returned an invalid text span for {record.record_id} at {field}")
            status = "resolved" if match.bioguide else "unresolved"
            counts[f"{status}_occurrences"] += 1
            self.rows += 1
            found = True
            self.buffer.append(context | {
                "span_start": match.start, "span_end": match.end, "quote": match.quote,
                "bioguide": match.bioguide, "status": status, "rule": match.rule,
            })
            if len(self.buffer) >= 8192:
                self.flush()
        counts["values_with_mentions" if found else "values_without_mentions"] += 1

    def scan(self, record, text):
        as_of = record.as_of.isoformat() if record.as_of is not None else None
        return self.index.scan(text, as_of=as_of)

    def documents(self, detail, sources, body):
        members = defaultdict(list)
        visible = set()
        selected_rows = {}
        for ordinal, record, row in selected_documents(detail):
            if record.record_id in visible:
                raise ValueError(f"Duplicate selected archive member: {record.record_id}")
            visible.add(record.record_id)
            selected_rows[ordinal] = record
            for name in ("title", "description"):
                self.add(record, f"detail.{name}", row[name])
            for index, metadata in enumerate(row["page_metadata"] or ()):
                if metadata["field"] == "description" and metadata["selected"]:
                    self.add(record, "detail.page_metadata[].value", metadata["value"], source_index=index,
                             source_item_id=metadata["path"], source_url=metadata["context_url"])
            if saved := row["saved_body"]:
                members[saved].append(record)
            else:
                self.add(record, "body_text.text", None)
        if sources is None:
            self.coverage["sources.link_text"]["unavailable_in_selected_schema"] = True
        else:
            for source in parquet_rows(sources, ("list_row", "ordinal", "url", "link_text")):
                if parent := selected_rows.get(source["list_row"]):
                    self.add(parent, "sources.link_text", source["link_text"], source_index=source["ordinal"],
                             source_url=source["url"])
        found = set()
        for row in parquet_rows(body, ("saved_body", "text", "text_sha256"), batch_size=16):
            saved = row["saved_body"]
            if saved not in members:
                continue
            if saved in found:
                raise ValueError(f"Duplicate selected body export row: {saved.hex()}")
            found.add(saved)
            text = row["text"]
            digest = None
            if text is not None:
                digest = sha256(text.encode()).digest()
                if digest != row["text_sha256"]:
                    raise ValueError(f"Selected text digest differs for {saved.hex()}")
            matches_by_date = {}
            for record in members[saved]:
                # Identical text can be attached to different dated records.
                if text and record.as_of not in matches_by_date:
                    matches_by_date[record.as_of] = tuple(self.scan(record, text))
                self.add(record, "body_text.text", text, source_body_sha256=saved.hex(),
                         text_sha256=digest.hex() if digest else None,
                         matches=matches_by_date.get(record.as_of, ()))
        for saved in members.keys() - found:
            for record in members[saved]:
                self.add(record, "body_text.text", None, source_body_sha256=saved.hex())
        return {"visible_documents": len(visible), "selected_body_export_matches": len(found)}

    def meetings(self, table):
        dates = {}
        if table is None:
            for field in MEETING_FIELDS:
                self.coverage[field]["unavailable_in_selected_schema"] = True
            return dates
        columns = ["event_id", "congress", "meeting_date", "title", "document_references", "videos"]
        if "not_held" in table.schema_arrow.names:
            columns.append("not_held")
        if "description" in table.schema_arrow.names:
            columns.append("description")
        else:
            self.coverage["meetings.description"]["unavailable_in_selected_schema"] = True
        for row in parquet_rows(table, columns):
            event_id = row["event_id"]
            when = row["meeting_date"]
            record = Record("meeting", str(event_id), row["congress"], when,
                            "meetings.meeting_date" if when is not None else None)
            if event_id in dates:
                raise ValueError(f"Duplicate selected meeting: {event_id}")
            dates[event_id] = record
            self.add(record, "meetings.title", row["title"])
            if "description" in row:
                self.add(record, "meetings.description", row["description"])
            for index, ref in enumerate(row["document_references"] or ()):
                if retained_fields.public_comment_record(ref.get("role"), ref.get("url")):
                    continue
                for field in ("name", "description"):
                    self.add(record, f"meetings.document_references[].{field}", ref[field], source_index=index,
                             source_item_id=f"{ref['collection']}:{ref['ordinal']}", source_url=ref["url"])
            for index, video in enumerate(row["videos"] or ()):
                if video["video_key"] and row.get("not_held") is not True:
                    self.video_days[video["video_key"]].add(when)
                self.add(record, "meetings.videos[].name", video["name"], source_index=index,
                         source_item_id=video["video_key"], source_url=video["url"])
        return dates

    def ancillary(self, tables, meetings):
        for name, (id_field, fields, date_fields) in ANCILLARY_FIELDS.items():
            table = tables.get(name)
            if table is None:
                for field in fields:
                    self.coverage[f"{name}.{field}"]["unavailable_in_selected_schema"] = True
                continue
            extra = {
                "committee_records": ("event_id", "url"),
                "bills": ("latest_action_date", "latest_action_text"),
            }.get(name, ())
            for row in parquet_rows(table, (id_field, *fields, *date_fields, *extra)):
                related = meetings.get(row.get("event_id"))
                stamp = next(((row[k], f"{name}.{k}") for k in date_fields if row[k] is not None), (None, None))
                when, basis = (related.as_of, related.date_basis) if related is not None else stamp
                if name == "bills" and when is None and row["latest_action_date"] is not None:
                    action = (row["latest_action_text"] or "").strip().removesuffix(".").casefold()
                    if action in BILL_INTRODUCTION_ACTIONS:
                        when, basis = row["latest_action_date"], "bills.latest_action_date:introduction"
                if isinstance(when, datetime):
                    when = when.date()
                record = Record(name, str(row[id_field]), related.congress if related is not None else None,
                                when, basis)
                for field in fields:
                    self.add(record, f"{name}.{field}", row[field], source_url=row.get("url"))


    def unpublished(self, manifest):
        for fields in retained_fields.FIELDS.values():
            for field in fields:
                key = f"retained.{field}"
                self.coverage[key] = Counter()
                self.date_coverage[key] = Counter()
        return retained_fields.read_unpublished(manifest, self.video_days, self._unpublished_value)

    def _unpublished_value(self, value, entry):
        record = Record(f"retained_{entry['kind']}", value.identity, value.congress, value.as_of, value.date_basis)
        self.add(record, f"retained.{value.field}", value.text, source_item_id=value.item, source_url=value.source_url,
                 source_body_sha256=entry["sha256"], source_pointer=value.pointer, source_reference=entry["path"])

    def selected_prose(self, tables):
        for name, bindings in extra_fields.FIELDS.items():
            table = tables.get(name)
            keys = set(table.schema_arrow.names) if table is not None else set()
            available = [
                binding for binding in bindings
                if set(extra_fields.required_columns(name, [binding])).issubset(keys)
            ]
            for binding in bindings:
                if binding not in available:
                    self.coverage[f"{name}.{binding.path}"]["unavailable_in_selected_schema"] = True
            if not available:
                continue
            columns = extra_fields.required_columns(name, available)
            for row in parquet_rows(table, columns):
                record_id, congress = extra_fields.source_identity(name, row)
                for binding in available:
                    for container, pointer, ordinal, text in extra_fields.values(row, binding.path):
                        day, basis = extra_fields.action_date(name, row, container, binding)
                        item = container.get(binding.item) if binding.item else None
                        record = Record(name, record_id, congress, day, basis)
                        self.add(record, f"{name}.{binding.path}", text, source_index=ordinal,
                                 source_item_id=str(item) if item is not None else None, source_pointer=pointer,
                                 source_generation=container.get("source_generation") or row.get("source_generation"),
                                 source_reference=container.get("source_reference") or row.get("source_reference"))


def prepare(archive: Path, body_text: Path, body_text_pin: Path, legislator_files: tuple[Path, ...],

            roster_as_of: date, output: Path, *, retained_manifest: Path | None = None) -> dict:
    """Build a complete separate local evidence generation and expose it atomically."""
    if output.exists():
        raise FileExistsError(f"Choose a new member-mention output directory: {output}")
    index, roster, reader = load_index(legislator_files, roster_as_of)
    release, tables, body, sources = selected_inputs(archive, body_text, body_text_pin)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=f".{output.name}.") as partial:
        stage = Path(partial)
        result = stage / "member_mentions.parquet"
        with pq.ParquetWriter(result, SCHEMA, compression="zstd") as parquet:
            writer = OccurrenceWriter(parquet, index)
            document_counts = writer.documents(tables["detail"], tables.get("sources"), body)
            meetings = writer.meetings(tables.get("meetings"))
            writer.ancillary(tables, meetings)
            writer.selected_prose(tables)
            retained_receipt = writer.unpublished(retained_manifest) if retained_manifest is not None else None
            writer.flush()
        receipt = {
            "schema_version": 1, "release_id": release, "reader": reader,
            "offsets": {"unit": "Unicode code points", "start_base": 0, "end_exclusive": True},
            "inputs": sources, "roster": roster, "roster_as_of": roster_as_of.isoformat(),
            "coverage": writer.coverage, "date_coverage": writer.date_coverage, "documents": document_counts,
            "occurrence_rows": writer.rows, "output_sha256": verify_local_file(result)["sha256"],
        }
        if retained_receipt is not None:
            receipt["retained"] = retained_receipt
        write_atomic_bytes(stage / "manifest.json", (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode())
        stage.rename(output)
    return receipt


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True, help="Local selected archive with its manifest")
    parser.add_argument("--body-text", type=Path, required=True, help="Local selected body-text Parquet export")
    parser.add_argument("--body-text-pin", type=Path, required=True, help="Matching local body-text pin JSON")
    parser.add_argument("--legislators-historical", type=Path, required=True, help="Retained historical legislators JSON")
    parser.add_argument("--legislators-current", type=Path, required=True, help="Retained current legislators JSON")
    parser.add_argument("--roster-as-of", type=date.fromisoformat, required=True,
                        help="Latest date established by the retained roster observation (YYYY-MM-DD)")
    parser.add_argument("--retained-manifest", type=Path, help="Optional pinned local manifest of native prose originals")
    parser.add_argument("--output", type=Path, required=True, help="New local member-mention generation directory")
    args = parser.parse_args(argv)
    try:
        receipt = prepare(args.archive_dir, args.body_text, args.body_text_pin,
                          (args.legislators_historical, args.legislators_current), args.roster_as_of, args.output,
                          retained_manifest=args.retained_manifest)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({"release_id": receipt["release_id"], "occurrence_rows": receipt["occurrence_rows"]}))


if __name__ == "__main__":
    main()

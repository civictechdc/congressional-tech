"""Prepare source-bound citation evidence from the selected Engine text."""

import json
import re
import sqlite3
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor
from hashlib import file_digest, sha256
from importlib.metadata import distribution, version
from inspect import getfile
from itertools import islice
from multiprocessing import get_context
from pathlib import Path
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.parquet as pq

KIND = "executive_order"
PILOT_NUMBER = "13747"
REFERENCE = f"{KIND}:{PILOT_NUMBER}"
PILOT_COVERAGE = (REFERENCE,)
SOURCE_ROLE_VERSION = "govinfo-mods-and-publisher-issuer-v4"
REPORT_KINDS = frozenset({"gao_product_id", "crs_report_id"})
COMMITTEE_REPORT = "committee_report"
COMMITTEE_REPORT_LABELS = {"hrpt": "H. Rept.", "srpt": "S. Rept.", "crpt": "H. Conf. Rept."}
REGISTER_KIND = "federal_register_document"
REGISTER_READ_VERSION = "register-url-evidence-v1"
LEDGER_READING_FIELDS = frozenset({
    "citation_kind", "base_key", "target_key", "target_rule", "target_resolved", "pinpoint",
    "refusal", "context_start", "context_end", "designator_end", "citation_role", "observed_reference",
    "publisher_url_text", "publisher_locator_year", "publication_date", "publication_date_rule",
    "date_start", "date_end", "printed_publication_date", "target_publication_date",
    "target_publisher_record_sha256", "target_publisher_pdf",
})
FIELDS = {"citation_occurrences": "citation_occurrences"}
SHA256 = re.compile(r"[0-9a-f]{64}")
GEOMETRY = ("source_id", "edition_id", "saved_body_sha256", "text_sha256", "page_offsets", "record_aliases")


def reader():
    import spicy_docs_citations

    package = version("spicy-docs-citations")
    read = spicy_docs_citations.find_executive_order_citations
    rule_sha256 = sha256(Path(getfile(read)).read_bytes()).hexdigest()
    return f"{package}@sha256:{rule_sha256}", read


def selector_base(selector):
    """Round-trip a typed key through the shared reader and recover its base."""
    from spicy_docs_citations import find_legislative_citations

    kind, _, key = selector.partition(":")
    if kind == "usc_section":
        title, _, section = key.partition("-")
        appendix = " App." if title.endswith("A") else ""
        printed = f"{title.removesuffix('A')} U.S.C.{appendix} § {section}"
    elif kind == "cfr_section":
        title, _, section = key.partition("-")
        printed = f"{title} CFR {section}"
    elif kind in {"statutes_at_large", "federal_register_cite"}:
        volume, _, page = key.partition("-")
        publication = "Stat." if kind == "statutes_at_large" else "FR"
        printed = f"{volume} {publication} {page}"
    elif kind == "bill_number":
        congress, _, measure = key.partition("-")
        label, _, number = measure.partition("-")
        label = label.upper().replace("CON", "Con").replace("RES", "Res")
        printed = f"{label} {number} ({congress}th Congress)"
    elif kind == "public_law":
        congress, _, number = key.partition("-public-")
        printed = f"Public Law {congress}-{number}"
    elif kind == COMMITTEE_REPORT:
        congress, _, rest = key.partition("-")
        report_type, _, details = rest.partition("-")
        number, delimiter, part = details.partition("-pt")
        label = COMMITTEE_REPORT_LABELS.get(report_type, "")
        printed = f"{label} {congress}-{number}" + (f", Part {part}" if delimiter else "")
    elif kind in REPORT_KINDS or kind == "rin":
        printed = key
    elif kind == REGISTER_KIND:
        from spicy_docs_citations import canonical_federal_register_document_number

        if canonical_federal_register_document_number(key) == key:
            return selector
        raise ValueError(f"Unsupported cited reference for this search preparation: {selector!r}")
    else:
        raise ValueError(f"Unsupported cited reference for this search preparation: {selector!r}")

    matches = find_legislative_citations(printed, kinds=(kind,))
    if len(matches) == 1:
        match, = matches
        if (match.target_resolved and match.target_key == key
                and match.span_start == 0 and match.span_end == len(printed)):
            return f"{kind}:{match.base_key}"
    raise ValueError(f"Unsupported cited reference for this search preparation: {selector!r}")


def coverage(additional):
    selectors = sorted(set(additional) - {REFERENCE})
    missing = {selector_base(selector) for selector in selectors} - set(selectors)
    if missing:
        raise ValueError(f"Include the base citation {min(missing)!r} with its pinpoint coverage")
    return (REFERENCE, *selectors)


def batch_reader(selectors):
    from spicy_docs_citations import find_executive_order_citations, find_legislative_citations

    package = distribution("spicy-docs-citations")
    sources = sorted(path for path in package.files or ()
                     if path.parts[0] == "spicy_docs_citations" and path.suffix == ".py")
    if not sources:
        raise ValueError("The legislative citation reader has no installed source manifest")
    files = [(str(path), sha256(path.locate().read_bytes()).hexdigest()) for path in sources]
    digest = sha256(dumps(files).encode()).hexdigest()
    kinds = tuple(sorted({selector.partition(":")[0] for selector in selectors[1:]}))

    def read(text):
        return (scan(text, find_executive_order_citations),
                find_legislative_citations(text, kinds=kinds))

    return f"{package.version}@sha256:{digest}", read


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def truncated_bodies(text_pin):
    """A legacy pointer is sufficient only when it proves no rows were cut."""
    summary = text_pin.get("coverage", {})
    count = summary.get("truncated")
    digests = text_pin.get("truncated_body_sha256", [])
    if type(count) is not int or count < 0 or not isinstance(digests, list) or count != len(digests):
        raise ValueError("Citation preparation requires exact truncated-body evidence from the text export")
    if any(not isinstance(key, str) or not SHA256.fullmatch(key) for key in digests) or len(set(digests)) != count:
        raise ValueError("Invalid truncated body SHA-256")
    return frozenset(digests)


def previous_config(path, pin):
    if path is None:
        return None
    value = json.loads(Path(path).read_text())
    if (not SHA256.fullmatch(value["config_version"]) or value["release_id"] != pin["release_id"]
            or value["export_sha256"] != pin["text"]["sha256"]):
        raise ValueError("Previous citation configuration must match this archive and selected text export")
    return value


def previous_shard(previous, shard):
    if previous is None:
        return {}
    name = f"archive-{shard}.parquet"
    source = Path(previous["serving"]) / name
    with source.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != previous["sha256"][name]:
            raise ValueError(f"Previous citation source differs from its serving file checksum: {name}")
        stream.seek(0)
        parquet = pq.ParquetFile(stream)
        columns = ["member_key", *GEOMETRY]
        if "citation_versions" in parquet.schema_arrow.names:
            columns.append("citation_versions")
        rows = parquet.read(columns=columns).to_pylist()
    indexed = {}
    for row in rows:
        versions = row.get("citation_versions") or ()
        if any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in versions):
            raise ValueError(f"Previous citation source contains an invalid version: {name}")
        indexed[row["member_key"]] = tuple(row[field] for field in GEOMETRY), versions
    if len(indexed) != len(rows):
        raise ValueError(f"Duplicate previous citation member key: {name}")
    return indexed


def pinned_xml(paths):
    """Map explicitly retained originals to their immutable archive identities."""
    originals = {}
    for path in paths:
        raw = Path(path).read_bytes()
        digest = sha256(raw).hexdigest()
        originals[digest] = raw
    return originals


def pinned_register(paths, selectors):
    """Bind each covered Register document to its retained publisher record."""
    expected = {selector for selector in selectors if selector.startswith(REGISTER_KIND + ":")}
    if not expected and not paths:
        return {}
    from spicy_docs_citations import find_legislative_citations

    records = {}
    for path in paths:
        raw = Path(path).read_bytes()
        record = json.loads(raw)
        pdf = record.get("pdf_url") if isinstance(record, dict) else None
        if not isinstance(pdf, str):
            raise ValueError(f"Federal Register publisher record lacks a PDF locator: {path}")
        key, date = record.get("document_number"), record.get("publication_date")
        matches = find_legislative_citations(pdf, kinds=(REGISTER_KIND,))
        if (len(matches) != 1 or not matches[0].target_resolved
                or matches[0].target_rule != f"{REGISTER_KIND}:govinfo_package"
                or (matches[0].target_key, matches[0].publication_date) != (key, date)
                or (matches[0].context_start, matches[0].context_end) != (0, len(pdf))):
            raise ValueError(f"Federal Register publisher record contradicts its dated PDF locator: {path}")
        reference = f"{REGISTER_KIND}:{key}"
        proof = {"date": date, "pdf": pdf, "sha256": sha256(raw).hexdigest()}
        if reference in records and records[reference] != proof:
            raise ValueError(f"Conflicting Federal Register publisher records for {reference}")
        records[reference] = proof
    if set(records) != expected:
        raise ValueError("Provide one retained Federal Register publisher record for each covered document")
    return records


def xml_evidence(raw, package_id, member_key, digest, source_url, selected_text, selected_digest):
    """Keep publisher XML positions distinct from selected search-text ranges."""
    from lxml import etree
    from spicy_docs.interpretation.native_legal_references import interpret_native_reference
    from spicy_docs.schemas.native_reference_rows import shape_legislative_reference
    from spicy_docs.sources.congress.native_references import scan_bill_references

    observations = []
    scan_bill_references(raw, on_reference=observations.append)
    root = etree.fromstring(raw, parser=etree.XMLParser(no_network=True, resolve_entities=False))
    roles = []
    for i, observation in enumerate(observations):
        row = shape_legislative_reference(
            observation, occurrence_index=i, source_family="bill",
            source_record_key=package_id or member_key, edition=None,
            input_sha256=f"sha256:{digest}", source_locator=source_url,
        )
        reading = interpret_native_reference(row)
        node, = root.xpath(observation.element.source_xpath)
        quote = "".join(node.itertext()).strip()
        start = selected_text.find(quote) if selected_text and quote else -1
        end = start + len(quote)
        selected_span = None
        if start >= 0 and selected_text.find(quote, start + 1) == -1:
            selected_span = {"text_sha256": selected_digest, "span_start": start, "span_end": end,
                             "matched_text": quote, "offset_unit": "unicode_code_points"}
        roles.append(row | {"status": reading.status, "target_candidates": list(reading.candidates),
                            "publisher_text": quote, "selected_span": selected_span})
    return roles


def scan(text, read):
    """Cache text-only results and bind them to source editions at export time."""
    if text.isascii() and PILOT_NUMBER not in text:
        return []
    matches = []
    for match in read(text):
        if match.number != PILOT_NUMBER or not match.target_resolved:
            continue
        start, end, quote = match.span_start, match.span_end, match.matched_text
        check_quote(text, start, end, quote)
        matches.append((start, end, quote))
    return sorted(set(matches))


def check_quote(text, start, end, quote):
    if not (0 <= start < end <= len(text)) or text[start:end] != quote:
        raise ValueError("Citation reader returned a range that does not match its quotation")


def bind_public_law_role(package_id, entries):
    """Keep a publisher's own law headings as evidence without indexing them as citations."""
    if not package_id:
        return
    from spicy_docs_citations import law_key_from_package_id

    target = law_key_from_package_id(package_id)
    if target is not None:
        reference = f"public_law:{target}"
        for entry in entries:
            if entry["cited_reference"] == reference:
                entry.update(cited_reference=None, citation_role="own_document")


def bind_committee_report_role(package_id, entries):
    from spicy_docs_citations import committee_report_key_from_govinfo_id

    own = committee_report_key_from_govinfo_id(package_id)
    if own is not None:
        for entry in entries:
            if (entry["cited_reference"] is not None and entry.get("citation_kind") == COMMITTEE_REPORT
                    and entry["target_key"] == own):
                entry.update(cited_reference=None, citation_role="own_document",
                             observed_reference=f"{COMMITTEE_REPORT}:{own}")


def bind_report_issuer_role(pdf_url, entries):
    """Keep the selected publisher PDF's own work number out of its outgoing citations."""
    from spicy_docs_citations import report_identity_from_source_url

    identity = report_identity_from_source_url(pdf_url)
    if identity is not None and identity.rendition == "pdf":
        bind_own_reference(f"{identity.kind}:{identity.target_key}", entries)


def bind_own_reference(reference, entries):
    for entry in entries:
        if entry["cited_reference"] == reference:
            entry.update(cited_reference=None, citation_role="own_document", observed_reference=reference)


def bind_register_evidence(records, entries):
    for entry in entries:
        if entry.get("citation_kind") != REGISTER_KIND:
            continue
        reference = f"{REGISTER_KIND}:{entry['base_key']}"
        proof = records.get(reference)
        if proof is None:
            continue
        entry.update(target_publication_date=proof["date"], target_publisher_record_sha256=proof["sha256"],
                     target_publisher_pdf=proof["pdf"])
        if entry["cited_reference"] is None:
            continue
        year = entry.get("publisher_locator_year")
        date = entry.get("publication_date")
        if year is not None and year != proof["date"][:4]:
            entry.update(cited_reference=None, observed_reference=reference, refusal="publisher_year_conflict")
        elif date is not None and date != proof["date"]:
            entry.update(cited_reference=None, observed_reference=reference, refusal="publisher_date_conflict")


def is_govinfo_mods(fmt, source_url):
    """Recognize GovInfo MODS renditions from their retained source locator."""
    if fmt != "xml" or not source_url:
        return False
    try:
        url = urlsplit(source_url)
    except ValueError:
        return False
    if url.scheme not in {"https", "http"}:
        return False
    parts = url.path.strip("/").split("/")
    if url.netloc.lower() in {"govinfo.gov", "www.govinfo.gov"} and parts[-1] == "mods.xml":
        return (len(parts) == 4 and parts[:2] == ["metadata", "pkg"]
                or len(parts) == 5 and parts[:2] == ["metadata", "granule"])
    if url.netloc.lower() == "api.govinfo.gov" and parts[0] == "packages" and parts[-1] in {"mods", "mods.xml"}:
        return len(parts) == 3 or (len(parts) == 5 and parts[2] == "granules")
    return False


def bind_publisher_metadata(entries):
    for entry in entries:
        if reference := entry["cited_reference"]:
            entry.update(cited_reference=None, citation_role="publisher_metadata", observed_reference=reference)


def scan_batch(text, read, selectors):
    orders, legislative = read(text)
    matches = {(start, end, REFERENCE, ""): (start, end, quote, REFERENCE, None)
               for start, end, quote in orders}
    for match in legislative:
        start, end, quote = match.span_start, match.span_end, match.matched_text
        base = f"{match.kind}:{match.base_key}"
        exact = f"{match.kind}:{match.target_key}"
        metadata = {"citation_kind": match.kind, "base_key": match.base_key, "target_key": match.target_key,
                    "target_rule": match.target_rule, "target_resolved": match.target_resolved,
                    "pinpoint": match.pinpoint, "refusal": match.refusal, "context_start": match.context_start,
                    "context_end": match.context_end, "designator_end": match.designator_end}
        if match.target_resolved:
            if base not in selectors:
                if match.kind != REGISTER_KIND:
                    continue
                metadata.update(citation_role="outside_coverage", observed_reference=base)
                reference = None
            else:
                has_part = match.kind == COMMITTEE_REPORT and match.part is not None
                if exact != base and (match.pinpoint or has_part) and exact in selectors:
                    metadata["cited_reference_aliases"] = [exact]
                reference = base
        else:
            reference = None
        check_quote(text, start, end, quote)
        if match.designator_end is not None and not start < match.designator_end <= end:
            raise ValueError("Citation reader returned a bill designator outside its quotation")
        if match.context_start is not None and not 0 <= match.context_start < match.context_end <= len(text):
            raise ValueError("Citation reader returned a qualifier outside its selected text")
        if match.kind == REGISTER_KIND:
            url = text[match.context_start:match.context_end]
            printed_date = None
            if match.date_start is not None:
                if not 0 <= match.date_start < match.date_end <= len(text):
                    raise ValueError("Citation reader returned a publication date outside its selected text")
                printed_date = text[match.date_start:match.date_end]
            metadata.update(publisher_url_text=url, publication_date=match.publication_date,
                            publication_date_rule=match.publication_date_rule, date_start=match.date_start,
                            date_end=match.date_end, printed_publication_date=printed_date)
            if match.target_rule == f"{REGISTER_KIND}:gpo_edocket":
                metadata["publisher_locator_year"] = urlsplit(url).path.split("/", 2)[1]
        matches[(start, end, exact, match.target_rule)] = (start, end, quote, reference, metadata)
    return [matches[key] for key in sorted(matches)]


def _init_parallel_reader(selectors, expected_version):
    global _worker_reader, _worker_selectors
    version, _worker_reader = batch_reader(selectors)
    if version != expected_version:
        raise ValueError("Parallel citation reader version differs from the writer")
    _worker_selectors = selectors


def _read_parallel_text(candidate):
    digest, text = candidate
    try:
        return digest, dumps(scan_batch(text, _worker_reader, _worker_selectors))
    except Exception:
        # The normal writer retries this body and retains its exact failure.
        return digest, None


def location(text, digest, page_offsets, match, *, pdf, reference=REFERENCE, metadata=None):
    start, end, quote = match
    entry = dict(cited_reference=reference, source_field="body", text_sha256=digest,
                 matched_text=quote, span_start=start, span_end=end, page=None,
                 page_byte_start=None, page_byte_end=None)
    if pdf and page_offsets and page_offsets[0] == 0 and None not in page_offsets:
        absolute = len(text[:start].encode("utf-8"))
        page = bisect_right(page_offsets, absolute)
        end_byte = absolute + len(quote.encode("utf-8"))
        if page and (page == len(page_offsets) or end_byte <= page_offsets[page]):
            page_start = page_offsets[page - 1]
            entry.update(page=page, page_byte_start=absolute-page_start, page_byte_end=end_byte-page_start)
    if metadata:
        entry.update(metadata)
    return entry


class CitationGeneration:
    """Build the published fields and a queryable per-member reading receipt."""

    def __init__(self, work, cache, text_pin, originals, *, read=None, reader_version=None,
                 previous=None, selectors=PILOT_COVERAGE, read_workers=1, register_originals=None):
        self.selectors = selectors
        self.batches = selectors != PILOT_COVERAGE
        self.public_laws = any(selector.startswith("public_law:") for selector in selectors)
        self.catalog_reports = any(selector.partition(":")[0] in REPORT_KINDS for selector in selectors)
        self.committee_reports = any(selector.partition(":")[0] == COMMITTEE_REPORT for selector in selectors)
        self.register_originals = register_originals or {}
        self.register_issuers = {proof["pdf"]: key for key, proof in self.register_originals.items()}
        if read is None:
            reader_version, read = batch_reader(selectors) if self.batches else reader()
        self.reader_version, self.read = reader_version, read
        self.read_key = (
            f"{reader_version}/coverage:{sha256(dumps(selectors).encode()).hexdigest()}"
            if self.batches else reader_version
        )
        if self.register_originals:
            self.read_key += "/" + REGISTER_READ_VERSION
        self.truncated = truncated_bodies(text_pin)
        self.originals = originals
        self.previous = previous
        self.previous_rows = {}
        self.read_workers = read_workers
        self.reader_pool = None
        cache.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(work / "citation-evidence.sqlite")
        self.db.execute("ATTACH DATABASE ? AS cache", (str(cache),))
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS cache.reads (
                reader_version TEXT, text_sha256 TEXT, occurrences TEXT NOT NULL,
                PRIMARY KEY (reader_version, text_sha256)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS members (
                member_key TEXT PRIMARY KEY, shard TEXT NOT NULL, source_id TEXT NOT NULL,
                edition_id TEXT NOT NULL, package_id TEXT, member_path TEXT, source_url TEXT,
                saved_body_sha256 TEXT, text_sha256 TEXT, status TEXT NOT NULL, error TEXT,
                reader_version TEXT NOT NULL, occurrences TEXT NOT NULL,
                xml_status TEXT, xml_roles TEXT, compatible_config_version TEXT
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS member_shard ON members(shard);
            CREATE TABLE IF NOT EXISTS register_issuer_members (
                member_key TEXT PRIMARY KEY, shard TEXT NOT NULL, edition_id TEXT NOT NULL,
                cited_reference TEXT NOT NULL, publication_date TEXT NOT NULL, publisher_record_sha256 TEXT NOT NULL,
                pdf_url TEXT NOT NULL
            ) WITHOUT ROWID;
            CREATE VIEW IF NOT EXISTS occurrences AS
                SELECT source_id, member_key, edition_id, package_id, member_path, source_url,
                       saved_body_sha256, text_sha256, reader_version, status,
                       json_extract(value,'$.cited_reference') AS cited_reference,
                       json_extract(value,'$.matched_text') AS matched_text,
                       'unicode_code_points' AS offset_unit,
                       json_extract(value,'$.span_start') AS span_start,
                       json_extract(value,'$.span_end') AS span_end,
                       json_extract(value,'$.page') AS page,
                       json_extract(value,'$.page_byte_start') AS page_byte_start,
                       json_extract(value,'$.page_byte_end') AS page_byte_end,
                       json_extract(value,'$.citation_kind') AS citation_kind,
                       json_extract(value,'$.base_key') AS base_key,
                       json_extract(value,'$.target_key') AS target_key,
                       json_extract(value,'$.target_rule') AS target_rule,
                       json_extract(value,'$.target_resolved') AS target_resolved,
                       json_extract(value,'$.refusal') AS refusal,
                       json_extract(value,'$.pinpoint') AS pinpoint,
                       json_extract(value,'$.context_start') AS context_start,
                       json_extract(value,'$.context_end') AS context_end,
                       json_extract(value,'$.designator_end') AS designator_end,
                       json_extract(value,'$.cited_reference_aliases') AS cited_reference_aliases,
                       json_extract(value,'$.citation_role') AS citation_role,
                       json_extract(value,'$.observed_reference') AS observed_reference,
                       json_extract(value,'$.publisher_url_text') AS publisher_url_text,
                       json_extract(value,'$.publisher_locator_year') AS publisher_locator_year,
                       json_extract(value,'$.publication_date') AS publication_date,
                       json_extract(value,'$.publication_date_rule') AS publication_date_rule,
                       json_extract(value,'$.date_start') AS date_start,
                       json_extract(value,'$.date_end') AS date_end,
                       json_extract(value,'$.printed_publication_date') AS printed_publication_date,
                       json_extract(value,'$.target_publication_date') AS target_publication_date,
                       json_extract(value,'$.target_publisher_record_sha256') AS target_publisher_record_sha256,
                       json_extract(value,'$.target_publisher_pdf') AS target_publisher_pdf
                FROM members, json_each(members.occurrences);
            CREATE VIEW IF NOT EXISTS native_xml_roles AS
                SELECT source_id, member_key, edition_id, package_id, member_path, source_url,
                       saved_body_sha256, text_sha256, xml_status, value AS evidence
                FROM members, json_each(members.xml_roles);
        """)

    def close(self):
        if self.reader_pool is not None:
            self.reader_pool.shutdown(wait=True, cancel_futures=True)
        self.db.close()

    def retained(self, shard, expected):
        count = self.db.execute(
            "SELECT count(*) FROM members WHERE shard=? AND status <> 'failed'", (shard,)
        ).fetchone()[0]
        return count == expected

    def begin_shard(self, shard):
        self.previous_rows = previous_shard(self.previous, shard)
        if self.register_originals:
            self.db.execute("DELETE FROM register_issuer_members WHERE shard=?", (shard,))
        self.db.execute("DELETE FROM members WHERE shard=?", (shard,))

    def commit_shard(self, shard):
        failed = self.db.execute("SELECT 1 FROM members WHERE shard=? AND status='failed' LIMIT 1",
                                 (shard,)).fetchone()
        self.db.commit()
        return failed is None

    def schema(self, schema):
        return schema.append(pa.field("cited_reference", pa.list_(pa.string()))).append(
            pa.field("citation_occurrences", pa.string()))

    def warm_parallel_reads(self, batch, *, digests=None, bodies=None):
        if digests is None:
            digests = batch.column("text_sha256").to_pylist()
        if bodies is None:
            bodies = batch.column("body").to_pylist()
        existing = {digest for digest, in self.db.execute(
            "SELECT text_sha256 FROM cache.reads WHERE reader_version=? "
            "AND text_sha256 IN (SELECT value FROM json_each(?))", (self.read_key, dumps(digests)),
        )}
        candidates = {}
        verified_by_row = {}
        verified_text_by_digest = {}
        for row_idx, (digest, text) in enumerate(zip(digests, bodies, strict=True)):
            if not digest or text is None or digest in existing:
                continue
            seen = verified_text_by_digest.get(digest)
            if seen is not None and seen == text:
                verified_by_row[row_idx] = True
                continue
            ok = sha256(text.encode("utf-8")).hexdigest() == digest
            verified_by_row[row_idx] = ok
            if ok and digest not in candidates:
                candidates[digest] = text
                verified_text_by_digest[digest] = text
        if not candidates:
            return verified_by_row
        if self.reader_pool is None:
            self.reader_pool = ProcessPoolExecutor(
                max_workers=self.read_workers, mp_context=get_context("spawn"),
                initializer=_init_parallel_reader, initargs=(self.selectors, self.reader_version),
            )
        pending = iter(candidates.items())
        while window := list(islice(pending, 2 * self.read_workers)):
            self.db.executemany("INSERT INTO cache.reads VALUES (?, ?, ?)", (
                (self.read_key, digest, encoded)
                for digest, encoded in self.reader_pool.map(_read_parallel_text, window)
                if encoded is not None
            ))
        return verified_by_row

    def add_batch(self, batch, shard, schema):
        digests = batch.column("text_sha256").to_pylist()
        bodies = batch.column("body").to_pylist()
        verified_by_row = self.warm_parallel_reads(batch, digests=digests, bodies=bodies) if self.read_workers > 1 else {}
        verified_texts = {}
        for row_idx, (digest, text) in enumerate(zip(digests, bodies, strict=True)):
            if verified_by_row.get(row_idx) is True and digest and text is not None:
                verified_texts.setdefault(digest, text)
        columns = ("source_id", "member_key", "body", "source_url", "pdf_url", "identifiers", "format", "member_path",
                   "saved_body_sha256", "text_sha256", "page_offsets", "edition_id", "record_aliases",
                   "citation_versions")
        fields = zip(*(batch.column(key) for key in columns), strict=True)
        facets, occurrences, versions = [], [], []
        for row_idx, values in enumerate(fields):
            source, key, text, url, pdf_url, ids, fmt, path, saved, digest, pages, edition, aliases, existing = (
                value.as_py() for value in values
            )
            package_id = ids[0] if ids else None
            verified = verified_by_row.get(row_idx)
            if verified is None and digest and text is not None and verified_texts.get(digest) == text:
                verified = True
            status, error, entries = self.find(text, saved, digest, pages, pdf=fmt == "pdf", verified_digest=verified)
            if verified is None and status in {"completed", "partial"} and digest and text is not None:
                verified_texts.setdefault(digest, text)
            metadata = is_govinfo_mods(fmt, url)
            if metadata:
                bind_publisher_metadata(entries)
            elif self.public_laws:
                bind_public_law_role(package_id, entries)
            if self.catalog_reports and fmt == "pdf" and pdf_url and entries:
                bind_report_issuer_role(pdf_url, entries)
            if self.committee_reports and not metadata and package_id and entries:
                bind_committee_report_role(package_id, entries)
            if self.register_originals:
                bind_register_evidence(self.register_originals, entries)
                issuer = self.register_issuers.get(pdf_url) if fmt == "pdf" else None
                if issuer:
                    bind_own_reference(issuer, entries)
                    proof = self.register_originals[issuer]
                    self.db.execute("INSERT INTO register_issuer_members VALUES (?, ?, ?, ?, ?, ?, ?)",
                                    (key, shard, edition or key, issuer, proof["date"], proof["sha256"], pdf_url))
            xml_status, roles = None, None
            if fmt == "xml":
                original = self.originals.get(saved)
                xml_status = "missing"
                if original is not None:
                    try:
                        aligned_text = text if status == "completed" else None
                        roles = dumps(xml_evidence(original, package_id, key, saved, url, aligned_text, digest))
                    except (ValueError, LookupError) as exc:
                        xml_status = "failed"
                        status, error = "failed", f"Original XML: {type(exc).__name__}: {exc}"
                    else:
                        xml_status = "completed"
            encoded = dumps(entries)
            adopted = None
            geometry = (source, edition, saved, digest, pages, aliases)
            if self.previous is not None and status in {"completed", "partial"} and digest:
                predecessor_geometry, inherited = self.previous_rows.get(key, (None, ()))
                if predecessor_geometry == geometry:
                    adopted = self.previous["config_version"]
                    existing = list(dict.fromkeys([*(existing or []), *inherited, adopted]))
            self.db.execute("INSERT INTO members VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                key, shard, source, edition or key, package_id, path, url, saved, digest, status,
                error, self.reader_version, encoded, xml_status, roles, adopted,
            ))
            if self.batches or metadata:
                visible = []
                selectors = set()
                for entry in entries:
                    if entry["cited_reference"] is None:
                        continue
                    selectors.add(entry["cited_reference"])
                    selectors.update(entry.get("cited_reference_aliases", ()))
                    visible.append({field: value for field, value in entry.items()
                                    if field not in LEDGER_READING_FIELDS})
                facets.append(sorted(selectors))
                occurrences.append(dumps(visible))
            else:
                facets.append([REFERENCE] if entries else [])
                occurrences.append(encoded)
            versions.append(existing)
        base = list(batch.columns)
        index = batch.schema.get_field_index("citation_versions")
        base[index] = pa.array(versions, type=batch.schema.field(index).type)
        return pa.RecordBatch.from_arrays(
            [*base, pa.array(facets, type=pa.list_(pa.string())), pa.array(occurrences, type=pa.string())],
            schema=schema,
        )

    def find(self, text, saved, digest, pages, *, pdf, verified_digest=None):
        if text is None:
            return "missing", None, []
        if not digest or (verified_digest is False) or (
            verified_digest is None and sha256(text.encode("utf-8")).hexdigest() != digest
        ):
            return "failed", "Selected text digest did not match", []
        found = self.db.execute("SELECT occurrences FROM cache.reads WHERE reader_version=? AND text_sha256=?",
                                (self.read_key, digest)).fetchone()
        if found is None:
            try:
                matches = scan_batch(text, self.read, self.selectors) if self.batches else scan(text, self.read)
            except Exception as exc:
                return "failed", f"{type(exc).__name__}: {exc}", []
            self.db.execute("INSERT INTO cache.reads VALUES (?, ?, ?)", (self.read_key, digest, dumps(matches)))
        else:
            matches = json.loads(found[0])
        partial = saved in self.truncated
        entries = []
        for match in matches:
            if partial and match[1] >= len(text):
                continue
            if self.batches:
                start, end, quote, reference, metadata = match
                entry = location(text, digest, pages, (start, end, quote), pdf=pdf,
                                 reference=reference, metadata=metadata)
            else:
                entry = location(text, digest, pages, match, pdf=pdf)
            entries.append(entry)
        return ("partial" if partial else "completed"), None, entries

    def summary(self, expected):
        counts = dict(self.db.execute("SELECT status, count(*) FROM members GROUP BY status"))
        if counts.get("failed"):
            raise ValueError(f"{counts['failed']} citation reads failed; inspect citation-evidence.sqlite and retry")
        if sum(counts.values()) != expected:
            raise ValueError("Citation read receipts do not cover the prepared archive members")
        read_xml = self.db.execute("SELECT DISTINCT saved_body_sha256 FROM members WHERE xml_status='completed'")
        unused = set(self.originals) - {digest for digest, in read_xml}
        if unused:
            raise ValueError(f"Citation XML originals did not match selected archive members: {sorted(unused)}")
        occurrences, cited_members, unpublished, own, metadata, outside = self.db.execute("""
            WITH readings AS (
                SELECT member_key, json_extract(value,'$.cited_reference') AS reference,
                       json_extract(value,'$.citation_role') AS role
                FROM members, json_each(members.occurrences)
            )
            SELECT count(reference),
                   count(DISTINCT CASE WHEN reference IS NOT NULL THEN member_key END),
                   count(*) - count(reference),
                   count(CASE WHEN role = 'own_document' THEN 1 END),
                   count(CASE WHEN role = 'publisher_metadata' THEN 1 END),
                   count(CASE WHEN role = 'outside_coverage' THEN 1 END)
            FROM readings
        """).fetchone()
        zero = "occurrences='[]'"
        if outside:
            zero = ("NOT EXISTS (SELECT 1 FROM json_each(members.occurrences) "
                    "WHERE json_extract(value,'$.citation_role') IS NOT 'outside_coverage')")
        summary = {
            "reader_version": self.reader_version,
            "cited_reference": REFERENCE,
            "offset_unit": "unicode_code_points",
            "pdf_page_offset_unit": "utf8_bytes",
            "reads": counts,
            "completed_zero": self.db.execute(
                f"SELECT count(*) FROM members WHERE status='completed' AND {zero}"
            ).fetchone()[0],
            "occurrences": occurrences,
            "members_with_occurrences": cited_members,
            "xml_original_sha256": sorted(self.originals),
            "xml_reads": dict(self.db.execute(
                "SELECT xml_status, count(*) FROM members WHERE xml_status IS NOT NULL GROUP BY xml_status"
            )),
            "compatible_config_version": self.previous["config_version"] if self.previous is not None else None,
            "compatible_config_members": self.db.execute(
                "SELECT count(*) FROM members WHERE compatible_config_version IS NOT NULL"
            ).fetchone()[0],
        }
        if self.batches:
            summary["cited_reference_coverage"] = list(self.selectors)
            summary["unresolved_occurrences"] = unpublished - own - metadata - outside
        if self.public_laws or self.catalog_reports or self.committee_reports or self.register_originals:
            summary["own_document_occurrences"] = own
        if metadata:
            summary["publisher_metadata_occurrences"] = metadata
        if self.register_originals:
            summary["register_publisher_records"] = self.register_originals
            summary["register_outside_coverage_occurrences"] = outside
            summary["register_issuer_members"] = self.db.execute(
                "SELECT count(*) FROM register_issuer_members"
            ).fetchone()[0]
        return summary

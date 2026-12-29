"""Prepare source-bound citation evidence from the selected Engine text."""

from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from hashlib import file_digest, sha256
from importlib.metadata import version as package_version
from itertools import islice
import json
from multiprocessing import get_context
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.parquet as pq

from viewer_publication import act_evidence, bill_evidence

KIND = "executive_order"
PILOT_NUMBER = "13747"
REFERENCE = f"{KIND}:{PILOT_NUMBER}"
PILOT_COVERAGE = (REFERENCE,)
DEFAULT_RIGOR = "balanced"
CLI_RIGOR_TIERS = ("strict", "balanced", "permissive")
SOURCE_ROLE_VERSION = "govinfo-mods-and-publisher-issuer-v7"
REPORT_KINDS = frozenset({"gao_product_id", "crs_report_id"})
COMMITTEE_REPORT = "committee_report"
REGISTER_KIND = "federal_register_document"
REGISTER_READ_VERSION = "register-url-evidence-v2"
TRIAGE_SAMPLE_LIMIT = 10
TRIAGE_QUOTE_LIMIT = 160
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


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def bulk_kinds():
    """Return the default bulk citation kinds supported by spicy_docs_citations.engine_evidence."""
    from spicy_docs_citations.engine_evidence import BULK_CITATION_KINDS

    return tuple(BULK_CITATION_KINDS)


def kind_coverage(kinds=None):
    """Return SpicyEngine kind-level wildcard coverage ('<kind>:*') for bulk citation preparation."""
    from spicy_docs_citations.engine_evidence import ALL_SELECTOR_KINDS, BULK_CITATION_KINDS

    requested = tuple(BULK_CITATION_KINDS if kinds is None else dict.fromkeys(kinds))
    if not requested:
        raise ValueError("Citation preparation requires at least one citation kind")
    unknown = [kind for kind in requested if kind not in ALL_SELECTOR_KINDS]
    if unknown:
        raise ValueError(f"Unsupported citation kind(s): {', '.join(unknown)}")
    return tuple(f"{kind}:*" for kind in requested)


def selector_base(selector):
    """Validate a typed selector through the shared reader and return its canonical base."""
    from spicy_docs_citations import parse_selector, reference_selector_base

    parsed = parse_selector(selector)
    if parsed is None or parsed.kind == KIND:
        raise ValueError(f"Unsupported cited reference for this search preparation: {selector!r}")
    return reference_selector_base(selector)


def coverage(additional):
    """Validate narrow-target selectors and return exact coverage rooted at the EO pilot."""
    selectors = sorted(set(additional) - {REFERENCE})
    missing = {selector_base(selector) for selector in selectors} - set(selectors)
    if missing:
        raise ValueError(f"Include the base citation {min(missing)!r} with its pinpoint coverage")
    return (REFERENCE, *selectors)


def _build_document_context(*, document_date=None, chambers=None, committee_keys=None):
    """Build a fail-closed DocumentContext when row provenance has date, single chamber, or committee keys."""
    from spicy_docs_citations import DocumentContext

    single_chamber = None
    if isinstance(chambers, str):
        folded = chambers.strip().lower()
        if folded in {"house", "senate"}:
            single_chamber = folded
    elif chambers:
        valid = {str(c).strip().lower() for c in chambers if str(c).strip().lower() in {"house", "senate"}}
        if len(valid) == 1:
            single_chamber = next(iter(valid))
    committees = tuple(str(k).strip().upper() for k in (committee_keys or ()) if str(k).strip())
    if document_date is None and single_chamber is None and not committees:
        return None
    try:
        return DocumentContext(document_date=document_date, chamber=single_chamber, committee_keys=committees)
    except (TypeError, ValueError):
        return None


def _context_cache_suffix(document_context) -> str:
    if document_context is None:
        return ""
    parts = []
    if document_context.document_date is not None:
        parts.append(f"d={document_context.document_date.isoformat()}")
    if document_context.effective_chamber is not None:
        parts.append(f"ch={document_context.effective_chamber}")
    return ("/ctx:" + ",".join(parts)) if parts else ""


def resolve_policy(*, rigor=DEFAULT_RIGOR, record_misses=False, policy=None):
    """Build or validate an ExtractionPolicy from spicy_docs_citations.engine_evidence."""
    from spicy_docs_citations.engine_evidence import ExtractionPolicy

    if policy is not None:
        if not isinstance(policy, ExtractionPolicy):
            raise TypeError(f"policy must be an ExtractionPolicy or None, got {type(policy).__name__}")
        if rigor != DEFAULT_RIGOR and rigor != policy.rigor:
            raise ValueError(f"Conflicting rigor={rigor!r} and policy.rigor={policy.rigor!r}")
        resolved = policy
    else:
        resolved = ExtractionPolicy(rigor=rigor)
    if record_misses and not resolved.record_misses:
        resolved = resolved.with_overrides(record_misses=True)
    return resolved


def engine_policy_digest(
    *,
    kinds=None,
    rigor=DEFAULT_RIGOR,
    record_misses=False,
    policy=None,
    act_names_mode="prose",
    act_names_digest=None,
):
    """Return the deterministic spicy_docs_citations.engine_evidence policy digest."""
    from spicy_docs_citations.engine_evidence import BULK_CITATION_KINDS
    from spicy_docs_citations.engine_evidence import policy_digest as shared_policy_digest

    resolved_kinds = tuple(BULK_CITATION_KINDS if kinds is None else dict.fromkeys(kinds))
    resolved_policy = resolve_policy(rigor=rigor, record_misses=record_misses, policy=policy)
    return shared_policy_digest(
        kinds=resolved_kinds,
        policy=resolved_policy,
        act_names_mode=act_names_mode,
        act_names_digest=act_names_digest,
    )


def reader_version_for(
    *,
    kinds=None,
    rigor=DEFAULT_RIGOR,
    record_misses=False,
    policy=None,
    act_names_mode="prose",
    act_names_digest=None,
):
    """Identify the installed spicy-docs-citations package and exact extraction policy."""
    digest = engine_policy_digest(
        kinds=kinds,
        rigor=rigor,
        record_misses=record_misses,
        policy=policy,
        act_names_mode=act_names_mode,
        act_names_digest=act_names_digest,
    )
    return f"{package_version('spicy-docs-citations')}@{digest}"


def load_act_names(source):
    """Load and normalize RefSpec popular act names from Parquet, JSON, text, or a collection.

    Returns ``(frozenset[str], "sha256:...")``, or ``(None, None)`` when ``source`` is None.
    """
    if source is None:
        return None, None
    from spicy_docs_citations import normalize_popular_name

    names = set()
    if isinstance(source, (str, Path)):
        path = Path(source)
        if path.is_dir():
            candidate = path / "usc-popular-names.parquet"
            if not candidate.is_file():
                raise ValueError(f"Popular names directory lacks usc-popular-names.parquet: {path}")
            path = candidate
        if not path.is_file():
            raise FileNotFoundError(f"Popular names file not found: {path}")
        with path.open("rb") as stream:
            digest = f"sha256:{file_digest(stream, 'sha256').hexdigest()}"
        suffix = path.suffix.lower()
        if suffix == ".parquet":
            schema = pq.read_schema(path)
            cols = [c for c in ("name_key", "see_also_key") if c in schema.names]
            if not cols:
                cols = [c for c in ("popular_name", "name") if c in schema.names]
            if not cols:
                raise ValueError(
                    f"Popular names Parquet {path.name} lacks name_key/see_also_key/popular_name/name columns"
                )
            table = pq.read_table(path, columns=cols)
            for col in cols:
                for value in table[col].to_pylist():
                    if isinstance(value, str) and value.strip():
                        normalized = normalize_popular_name(value)
                        if normalized:
                            names.add(normalized)
        elif suffix == ".json":
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                items = raw.get("act_names", raw.get("popular_names"))
                if items is None:
                    items = list(raw.keys())
            elif isinstance(raw, list):
                items = raw
            else:
                raise ValueError(f"Unsupported popular names JSON structure in {path}")
            if not isinstance(items, list):
                raise ValueError(f"Popular names JSON must contain a list of strings: {path}")
            for value in items:
                if isinstance(value, str) and value.strip():
                    normalized = normalize_popular_name(value)
                    if normalized:
                        names.add(normalized)
        else:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    normalized = normalize_popular_name(line)
                    if normalized:
                        names.add(normalized)
        if not names:
            raise ValueError(f"Popular names source contained no usable act names: {path}")
        return frozenset(names), digest

    if isinstance(source, Mapping):
        raw_items = source.keys()
    elif isinstance(source, Iterable):
        raw_items = source
    else:
        raise TypeError(f"Unsupported act_names source type: {type(source).__name__}")
    for value in raw_items:
        if isinstance(value, str) and value.strip():
            normalized = normalize_popular_name(value)
            if normalized:
                names.add(normalized)
    if not names:
        raise ValueError("act_names must contain at least one usable act name")
    ordered = sorted(names)
    return frozenset(ordered), f"sha256:{sha256(dumps(ordered).encode('utf-8')).hexdigest()}"


def project_passages(doc_evidence, passages):
    """Delegate passage-local cited_reference projection to spicy_docs_citations.engine_evidence."""
    from spicy_docs_citations.engine_evidence import project_passage_citations

    return project_passage_citations(doc_evidence, passages)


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
    if (value["release_id"] != pin["release_id"] or not SHA256.fullmatch(value["config_version"])
            or not SHA256.fullmatch(value["export_sha256"])):
        raise ValueError("Previous citation configuration must pin this archive and a text export")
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
        columns = ["member_key", *GEOMETRY, "source_url"]
        names = parquet.schema_arrow.names
        columns.extend(name for name in ("title", "citation_versions") if name in names)
        rows = parquet.read(columns=columns).to_pylist()
    indexed = {}
    for row in rows:
        versions = row.get("citation_versions") or ()
        if any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in versions):
            raise ValueError(f"Previous citation source contains an invalid version: {name}")
        indexed[row["member_key"]] = tuple(row[field] for field in GEOMETRY), versions, row["source_url"], row.get("title")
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


def pinned_register(paths, selectors, *, bulk_mode=False):
    """Bind covered Federal Register documents to their retained publisher records."""
    expected = (
        set()
        if bulk_mode
        else {selector for selector in selectors if selector.startswith(REGISTER_KIND + ":")}
    )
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
    if not bulk_mode and set(records) != expected:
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


def xml_extra_occurrences(roles, *, allowed_kinds=None, allowed_selectors=None):
    """Project verified USLM XML native legal links into engine_evidence extra_occurrences."""
    if not roles:
        return []
    from spicy_docs_citations import parse_selector, reference_selector_base
    from spicy_docs_citations.engine_evidence import MAX_QUOTE_CHARS, MAX_ROW_BYTES

    allowed_kind_set = frozenset(allowed_kinds) if allowed_kinds is not None else None
    allowed_selector_set = frozenset(allowed_selectors) if allowed_selectors is not None else None
    extras = []
    seen = set()
    for role in roles:
        span = role.get("selected_span")
        if not isinstance(span, Mapping):
            continue
        start, end = span.get("span_start"), span.get("span_end")
        quote = span.get("matched_text")
        text_sha = span.get("text_sha256")
        if (type(start) is not int or type(end) is not int or not (0 <= start < end <= MAX_ROW_BYTES)
                or not isinstance(quote, str) or not (0 < len(quote) <= MAX_QUOTE_CHARS) or "\x00" in quote):
            continue
        for candidate in role.get("target_candidates") or ():
            if not isinstance(candidate, Mapping) or candidate.get("target_resolved") is not True:
                continue
            cite_kind = candidate.get("cite_kind")
            target_key = candidate.get("target_key")
            if not isinstance(cite_kind, str) or not isinstance(target_key, str) or not cite_kind or not target_key:
                continue
            raw_selector = f"{cite_kind}:{target_key}"
            parsed = parse_selector(raw_selector)
            if parsed is None:
                continue
            try:
                base_selector = reference_selector_base(raw_selector)
            except ValueError:
                continue
            if allowed_kind_set is not None and parsed.kind not in allowed_kind_set:
                continue
            selector = raw_selector
            if allowed_selector_set is not None:
                if base_selector not in allowed_selector_set:
                    continue
                if raw_selector not in allowed_selector_set:
                    selector = base_selector
            dedupe_key = (start, end, selector)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            entry = {
                "cited_reference": selector,
                "source_field": "body",
                "matched_text": quote,
                "span_start": start,
                "span_end": end,
            }
            if isinstance(text_sha, str) and SHA256.fullmatch(text_sha):
                entry["text_sha256"] = text_sha
            extras.append(entry)
    return extras


def bind_public_law_role(package_id, entries, *, text=None):
    """Retain the selected law's own identifiers in its ledger, including printed page headers."""
    if not package_id:
        return
    from spicy_docs_citations import law_key_from_package_id

    target = law_key_from_package_id(package_id)
    if target is None:
        return
    bind_own_reference(f"public_law:{target}", entries)
    if not text:
        return
    congress, _, number = target.split("-")
    own_heading = re.compile(rf"PUBLIC LAW[ \t]+{congress}[-–—]{number}(?:[ \t]*[-–—]|$)", re.I)
    for entry in entries:
        reference = entry.get("cited_reference") or ""
        if not reference.startswith("statutes_at_large:"):
            continue
        start, end = entry["span_start"], entry["span_end"]
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        if line_end < 0:
            line_end = len(text)
        before, after = text[line_start:start].strip(), text[end:line_end].strip()
        page_marker = before.casefold() == "[[page" and after == "]]"
        running_header = not before and not after and own_heading.match(text, line_end + 1)
        if page_marker or running_header:
            bind_own_reference(reference, (entry,))


def bind_committee_report_role(package_id, entries):
    from spicy_docs_citations import committee_report_key_from_govinfo_id

    own = committee_report_key_from_govinfo_id(package_id)
    if own is not None:
        bind_own_reference(f"{COMMITTEE_REPORT}:{own}", entries)


def _gao_cover_reference(text, entries):
    """Identify a mirrored GAO cover from its imprint and matching highlights."""
    cover = text[:2000]
    agency = "United States Government Accountability Office"
    matches = set()
    for entry in entries:
        reference = entry.get("cited_reference") or ""
        if not reference.startswith("gao_product_id:") or entry.get("source_field") != "body":
            continue
        start, end = entry["span_start"], entry["span_end"]
        if end > len(cover):
            continue
        line = cover.rfind("\n", 0, start) + 1
        if cover[line:start].strip() != "Highlights of":
            continue
        if not cover.startswith((", a testimony", ", a report"), end):
            continue
        preceding = {part.strip() for part in cover[:line].splitlines()}
        if agency in preceding and entry["matched_text"] in preceding:
            matches.add(reference)
    return next(iter(matches)) if len(matches) == 1 else None


def bind_report_issuer_role(pdf_url, entries, *, text=None):
    """Keep the selected publisher PDF's own work number out of its outgoing citations."""
    from spicy_docs_citations import report_identity_from_source_url

    identity = report_identity_from_source_url(pdf_url)
    if identity is not None and identity.rendition == "pdf":
        bind_own_reference(f"{identity.kind}:{identity.target_key}", entries)
    elif text and (reference := _gao_cover_reference(text, entries)):
        bind_own_reference(reference, entries)


def bind_own_reference(reference, entries):
    for entry in entries:
        if entry["cited_reference"] == reference:
            entry.update(cited_reference=None, citation_role="own_document", observed_reference=reference)


def _enrich_register_metadata(text, entries):
    """Attach publisher URL date/year metadata to Federal Register entries for record verification."""
    if not text or not entries:
        return
    register_entries = [
        entry for entry in entries
        if (entry.get("cited_reference") or entry.get("observed_reference") or "").startswith(REGISTER_KIND + ":")
    ]
    if not register_entries:
        return
    from spicy_docs_citations import find_legislative_citations

    by_span = {}
    for match in find_legislative_citations(text, kinds=(REGISTER_KIND,)):
        if not match.target_resolved:
            continue
        url = text[match.context_start:match.context_end]
        printed_date = text[match.date_start:match.date_end] if match.date_start is not None else None
        meta = {
            "publisher_url_text": url,
            "publication_date": match.publication_date,
            "publication_date_rule": match.publication_date_rule,
            "date_start": match.date_start,
            "date_end": match.date_end,
            "printed_publication_date": printed_date,
        }
        if match.target_rule == f"{REGISTER_KIND}:gpo_edocket":
            meta["publisher_locator_year"] = urlsplit(url).path.split("/", 2)[1]
        by_span[(match.span_start, match.span_end)] = meta
    for entry in register_entries:
        meta = by_span.get((entry["span_start"], entry["span_end"]))
        if meta:
            entry.update(meta)


def bind_register_evidence(records, entries, text=None):
    if text is not None:
        _enrich_register_metadata(text, entries)
    for entry in entries:
        reference = entry.get("cited_reference") or entry.get("observed_reference")
        if not reference or not reference.startswith(REGISTER_KIND + ":"):
            continue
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


def _valid_page_offsets(pages, *, pdf):
    if not pdf or not pages or pages[0] != 0 or None in pages:
        return None
    return {"body": pages}


def _filter_narrow_selectors(entries, selector_set, *, track_register_outside=False):
    """Restrict occurrences to explicit narrow-target coverage while keeping FR outside-coverage receipts."""
    filtered = []
    for raw in entries:
        entry = dict(raw)
        ref = entry["cited_reference"]
        if ref not in selector_set:
            covered_aliases = list(dict.fromkeys(
                alias for alias in entry.get("cited_reference_aliases", ()) if alias in selector_set
            ))
            if covered_aliases:
                entry["cited_reference"] = covered_aliases[0]
                if len(covered_aliases) > 1:
                    entry["cited_reference_aliases"] = covered_aliases[1:]
                else:
                    entry.pop("cited_reference_aliases", None)
                filtered.append(entry)
                continue
            if track_register_outside and ref.startswith(REGISTER_KIND + ":"):
                entry.pop("cited_reference_aliases", None)
                entry.update(cited_reference=None, citation_role="outside_coverage", observed_reference=ref)
                filtered.append(entry)
            continue
        aliases = list(dict.fromkeys(
            alias for alias in entry.get("cited_reference_aliases", ()) if alias in selector_set and alias != ref
        ))
        if aliases:
            entry["cited_reference_aliases"] = aliases
        else:
            entry.pop("cited_reference_aliases", None)
        filtered.append(entry)
    return filtered


def _serialize_cache_payload(evidence, *, want_misses):
    occurrences = [dict(occ) for occ in evidence.occurrences]
    if not want_misses and not evidence.truncated:
        return dumps(occurrences)
    return dumps({
        "occurrences": occurrences,
        "misses": [miss.to_dict() for miss in evidence.misses] if want_misses else [],
        "truncated": evidence.truncated,
        "dropped_occurrences": evidence.dropped_occurrences,
        "dropped_references": evidence.dropped_references,
    })


def _deserialize_cache_payload(encoded, *, want_misses):
    decoded = json.loads(encoded)
    if isinstance(decoded, list):
        return decoded, (), False, 0, 0
    return (
        decoded["occurrences"],
        tuple(decoded.get("misses", ())) if want_misses else (),
        bool(decoded.get("truncated", False)),
        int(decoded.get("dropped_occurrences", 0)),
        int(decoded.get("dropped_references", 0)),
    )


def _init_parallel_reader(kinds, policy_dict, act_names, act_names_digest, expected_version):
    global _worker_config
    from spicy_docs_citations.engine_evidence import ExtractionPolicy, extract_document_citation_evidence

    explicit = set(policy_dict.get("explicit_axes", ())) if policy_dict.get("kind_rigor") else None

    def _axis(name):
        if explicit is not None and name not in explicit:
            return None
        return policy_dict[name]

    policy = ExtractionPolicy(
        rigor=policy_dict["rigor"],
        strict_prose_boundaries=_axis("strict_prose_boundaries"),
        act_relative_mode=_axis("act_relative_mode"),
        fr_document_mode=_axis("fr_document_mode"),
        expand_abbreviated_usc=_axis("expand_abbreviated_usc"),
        expand_ranges=_axis("expand_ranges"),
        allow_ambiguous_coordinates=bool(policy_dict["allow_ambiguous_coordinates"]),
        record_misses=_axis("record_misses"),
        kind_rigor=policy_dict["kind_rigor"],
    )
    actual_version = reader_version_for(
        kinds=kinds,
        policy=policy,
        act_names_mode="vocab" if act_names is not None else "prose",
        act_names_digest=act_names_digest,
    )
    if actual_version != expected_version:
        raise ValueError("Parallel citation reader version differs from the writer")
    want_misses = bool(policy.record_misses) or any(policy.for_kind(k).record_misses for k in kinds)
    _worker_config = (extract_document_citation_evidence, kinds, policy, act_names, act_names_digest, want_misses)


def _read_parallel_text(candidate):
    read_key, digest, text, doc_ctx = candidate
    extract, kinds, policy, act_names, act_names_digest, want_misses = _worker_config
    contextual = {"document_context": doc_ctx} if doc_ctx is not None else {}
    try:
        evidence = extract(
            {"body": text},
            kinds=kinds,
            page_offsets=None,
            policy=policy,
            act_names=act_names,
            act_names_digest=act_names_digest,
            **contextual,
        )
        return read_key, digest, _serialize_cache_payload(evidence, want_misses=want_misses)
    except Exception:
        # The normal writer retries this body and retains its exact failure.
        return read_key, digest, None


def _batch_document_contexts(batch):
    """Build per-row DocumentContext tuples matching add_batch provenance columns."""
    names = batch.schema.names
    dates = batch.column("document_date").to_pylist() if "document_date" in names else None
    statuses = batch.column("document_date_status").to_pylist() if "document_date_status" in names else None
    chambers_col = batch.column("chambers").to_pylist() if "chambers" in names else None
    committees_col = batch.column("committee_keys").to_pylist() if "committee_keys" in names else None
    contexts = []
    for row_idx in range(batch.num_rows):
        day = dates[row_idx] if (dates is not None and statuses is not None and statuses[row_idx] == "accepted") else None
        contexts.append(_build_document_context(
            document_date=day,
            chambers=chambers_col[row_idx] if chambers_col is not None else None,
            committee_keys=committees_col[row_idx] if committees_col is not None else None,
        ))
    return contexts


def _empty_shard_triage():
    return {
        "documents_scanned": 0,
        "documents_with_misses": 0,
        "total_misses": 0,
        "truncated_documents": 0,
        "dropped_occurrences": 0,
        "dropped_references": 0,
        "groups": {},
    }


def _record_member_triage(accumulator, member_key, misses, *, truncated, dropped_occurrences, dropped_references):
    accumulator["documents_scanned"] += 1
    if truncated:
        accumulator["truncated_documents"] += 1
    accumulator["dropped_occurrences"] += dropped_occurrences
    accumulator["dropped_references"] += dropped_references
    if not misses:
        return
    accumulator["documents_with_misses"] += 1
    accumulator["total_misses"] += len(misses)
    seen_groups_in_doc = set()
    groups = accumulator["groups"]
    for miss in misses:
        if isinstance(miss, Mapping):
            kind = miss["kind"]
            reason = miss["reason"]
            knob = miss.get("knob")
            admitted = miss.get("admitted_at_rigor")
            source_field = miss["source_field"]
            span_start = miss["span_start"]
            span_end = miss["span_end"]
            matched_text = miss["matched_text"]
            candidate_selector = miss.get("candidate_selector")
        else:
            kind = miss.kind
            reason = miss.reason
            knob = miss.knob
            admitted = miss.admitted_at_rigor
            source_field = miss.source_field
            span_start = miss.span_start
            span_end = miss.span_end
            matched_text = miss.matched_text
            candidate_selector = miss.candidate_selector
        gkey = (kind, reason, knob, admitted)
        bucket = groups.get(gkey)
        if bucket is None:
            bucket = {
                "kind": kind,
                "reason": reason,
                "knob": knob,
                "admitted_at_rigor": admitted,
                "count": 0,
                "documents": 0,
                "samples": [],
            }
            groups[gkey] = bucket
        bucket["count"] += 1
        if gkey not in seen_groups_in_doc:
            bucket["documents"] += 1
            seen_groups_in_doc.add(gkey)
        if len(bucket["samples"]) < TRIAGE_SAMPLE_LIMIT:
            quote = matched_text[:TRIAGE_QUOTE_LIMIT]
            if not any(s["matched_text"] == quote for s in bucket["samples"]):
                bucket["samples"].append({
                    "member_key": member_key,
                    "source_field": source_field,
                    "span_start": span_start,
                    "span_end": span_end,
                    "matched_text": quote,
                    "candidate_selector": candidate_selector,
                })


class CitationGeneration:
    """Build the published fields and a queryable per-member reading receipt via engine_evidence."""

    def __init__(
        self,
        work,
        cache,
        text_pin,
        originals,
        *,
        previous=None,
        selectors=None,
        kinds=None,
        rigor=DEFAULT_RIGOR,
        policy=None,
        record_misses=False,
        act_names=None,
        act_names_digest=None,
        read_workers=1,
        register_originals=None,
        extractor=None,
        reader_version=None,
        bill_titles=None,
        bill_sponsors=None,
        enacted_names=None,
        original_act_sections=None,
    ):
        from spicy_docs_citations.engine_evidence import (
            BULK_CITATION_KINDS,
            extract_document_citation_evidence,
        )

        if selectors is None:
            self.bulk_mode = True
            self.selectors = None
            self.kinds = tuple(BULK_CITATION_KINDS if kinds is None else dict.fromkeys(kinds))
            self.coverage_targets = kind_coverage(self.kinds)
            self.selector_set = None
        else:
            self.bulk_mode = False
            self.selectors = tuple(selectors)
            self.kinds = tuple(sorted({selector.partition(":")[0] for selector in self.selectors}))
            self.coverage_targets = self.selectors
            self.selector_set = frozenset(self.selectors)

        if act_names is not None and act_names_digest is None:
            act_names, act_names_digest = load_act_names(act_names)
        self.act_names = act_names
        self.act_names_digest = act_names_digest
        self.policy = resolve_policy(rigor=rigor, record_misses=record_misses, policy=policy)
        self.want_misses = bool(self.policy.record_misses) or any(
            self.policy.for_kind(kind).record_misses for kind in self.kinds
        )
        self.policy_digest = engine_policy_digest(
            kinds=self.kinds,
            policy=self.policy,
            act_names_mode="vocab" if self.act_names is not None else "prose",
            act_names_digest=self.act_names_digest,
        )
        self.extractor = extract_document_citation_evidence if extractor is None else extractor
        self.reader_version = reader_version or f"{package_version('spicy-docs-citations')}@{self.policy_digest}"
        self.enacted_names = enacted_names
        self.original_act_sections = original_act_sections
        self.bill_sponsors = bill_sponsors
        self.bill_titles = bill_titles
        self.public_laws = "public_law" in self.kinds
        self.law_headings = self.public_laws or "statutes_at_large" in self.kinds
        self.catalog_reports = bool(REPORT_KINDS & set(self.kinds))
        self.committee_reports = COMMITTEE_REPORT in self.kinds
        self.register_originals = register_originals or {}
        self.register_issuers = {proof["pdf"]: key for key, proof in self.register_originals.items()}
        self.read_key = (
            self.reader_version
            if self.bulk_mode
            else f"{self.reader_version}/coverage:{sha256(dumps(self.selectors).encode()).hexdigest()}"
        )
        if self.register_originals:
            self.read_key += "/" + REGISTER_READ_VERSION
        self.truncated = truncated_bodies(text_pin)
        self.originals = originals
        self.previous = previous
        self.previous_rows = {}
        self.read_workers = read_workers
        self.reader_pool = None
        self._shard_triage = None
        cache.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(work / "citation-evidence.sqlite")
        self.db.execute("ATTACH DATABASE ? AS cache", (str(cache),))
        view_columns = {row[1] for row in self.db.execute("PRAGMA table_info(occurrences)")}
        if view_columns and "source_segments" not in view_columns:
            self.db.execute("DROP VIEW occurrences")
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
            CREATE TABLE IF NOT EXISTS shard_triage (
                shard TEXT PRIMARY KEY,
                documents_scanned INTEGER NOT NULL,
                documents_with_misses INTEGER NOT NULL,
                total_misses INTEGER NOT NULL,
                truncated_documents INTEGER NOT NULL,
                dropped_occurrences INTEGER NOT NULL,
                dropped_references INTEGER NOT NULL,
                groups_json TEXT NOT NULL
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
                       json_extract(value,'$.target_publisher_pdf') AS target_publisher_pdf,
                       json_extract(value,'$.source_segments') AS source_segments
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
        if count != expected:
            return False
        if self.want_misses:
            row = self.db.execute("SELECT 1 FROM shard_triage WHERE shard=?", (shard,)).fetchone()
            return row is not None
        return True

    def begin_shard(self, shard):
        self.previous_rows = previous_shard(self.previous, shard)
        if self.register_originals:
            self.db.execute("DELETE FROM register_issuer_members WHERE shard=?", (shard,))
        self.db.execute("DELETE FROM members WHERE shard=?", (shard,))
        self.db.execute("DELETE FROM shard_triage WHERE shard=?", (shard,))
        self._shard_triage = _empty_shard_triage() if self.want_misses else None

    def commit_shard(self, shard):
        failed = self.db.execute("SELECT 1 FROM members WHERE shard=? AND status='failed' LIMIT 1",
                                 (shard,)).fetchone()
        if failed is None and self.want_misses and self._shard_triage is not None:
            triage = self._shard_triage
            self.db.execute(
                "INSERT INTO shard_triage VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    shard,
                    triage["documents_scanned"],
                    triage["documents_with_misses"],
                    triage["total_misses"],
                    triage["truncated_documents"],
                    triage["dropped_occurrences"],
                    triage["dropped_references"],
                    dumps(list(triage["groups"].values())),
                ),
            )
        self._shard_triage = None
        self.db.commit()
        return failed is None

    def schema(self, schema):
        return schema.append(pa.field("cited_reference", pa.list_(pa.string()))).append(
            pa.field("citation_occurrences", pa.string()))

    def warm_parallel_reads(self, batch, *, digests=None, bodies=None, contexts=None):
        if digests is None:
            digests = batch.column("text_sha256").to_pylist()
        if bodies is None:
            bodies = batch.column("body").to_pylist()
        if contexts is None:
            contexts = _batch_document_contexts(batch)
        read_keys = [self.read_key + _context_cache_suffix(ctx) for ctx in contexts]
        digests_by_read_key = {}
        for rk, digest in zip(read_keys, digests, strict=True):
            if digest:
                digests_by_read_key.setdefault(rk, set()).add(digest)
        existing = set()
        for rk, rk_digests in digests_by_read_key.items():
            for digest, in self.db.execute(
                "SELECT text_sha256 FROM cache.reads WHERE reader_version=? "
                "AND text_sha256 IN (SELECT value FROM json_each(?))",
                (rk, dumps(sorted(rk_digests))),
            ):
                existing.add((rk, digest))
        candidates = {}
        verified_by_row = {}
        verified_text_by_digest = {}
        for row_idx, (rk, digest, text, doc_ctx) in enumerate(zip(read_keys, digests, bodies, contexts, strict=True)):
            if not digest or text is None or (rk, digest) in existing:
                continue
            seen = verified_text_by_digest.get(digest)
            if seen is not None and seen == text:
                verified_by_row[row_idx] = True
                ok = True
            else:
                ok = sha256(text.encode("utf-8")).hexdigest() == digest
                verified_by_row[row_idx] = ok
                if ok:
                    verified_text_by_digest[digest] = text
            if ok and (rk, digest) not in candidates:
                candidates[(rk, digest)] = (rk, digest, text, doc_ctx)
        if not candidates:
            return verified_by_row
        if self.reader_pool is None:
            self.reader_pool = ProcessPoolExecutor(
                max_workers=self.read_workers, mp_context=get_context("spawn"),
                initializer=_init_parallel_reader,
                initargs=(
                    self.kinds,
                    self.policy.to_policy_dict(),
                    self.act_names,
                    self.act_names_digest,
                    self.reader_version,
                ),
            )
        pending = iter(candidates.values())
        while window := list(islice(pending, 2 * self.read_workers)):
            self.db.executemany("INSERT OR IGNORE INTO cache.reads VALUES (?, ?, ?)", (
                (rk, digest, encoded)
                for rk, digest, encoded in self.reader_pool.map(_read_parallel_text, window)
                if encoded is not None
            ))
        return verified_by_row

    def _verify_digest(self, text, digest, verified_digest):
        if text is None:
            return "missing", None
        if not digest or (verified_digest is False) or (
            verified_digest is None and sha256(text.encode("utf-8")).hexdigest() != digest
        ):
            return "failed", "Selected text digest did not match"
        return "ok", None

    def _find_with_triage(self, text, saved, digest, pages, *, pdf, verified_digest=None,
                          extra_occurrences=(), source_congress=None, document_context=None):
        check_status, check_error = self._verify_digest(text, digest, verified_digest)
        if check_status != "ok":
            return check_status, check_error, [], (), False, 0, 0
        partial = saved in self.truncated
        page_map = _valid_page_offsets(pages, pdf=pdf)
        extras = tuple(extra_occurrences)
        contextual = {} if source_congress is None else {
            "document_congress": source_congress, "allow_document_fallback": True,
        }
        if document_context is not None:
            contextual["document_context"] = document_context
        base_read_key = self.read_key if source_congress is None else f"{self.read_key}/source-congress:{source_congress}"
        read_key = base_read_key + _context_cache_suffix(document_context)

        try:
            found = self.db.execute(
                "SELECT occurrences FROM cache.reads WHERE reader_version=? AND text_sha256=?",
                (read_key, digest),
            ).fetchone()
            if found is None:
                evidence = self.extractor(
                    {"body": text},
                    kinds=self.kinds,
                    page_offsets=None,
                    policy=self.policy,
                    act_names=self.act_names,
                    act_names_digest=self.act_names_digest,
                    **contextual,
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO cache.reads VALUES (?, ?, ?)",
                    (read_key, digest, _serialize_cache_payload(evidence, want_misses=self.want_misses)),
                )
                cached_entries = [dict(occ) for occ in evidence.occurrences]
                misses = evidence.misses
                truncated = evidence.truncated
                dropped_occ = evidence.dropped_occurrences
                dropped_ref = evidence.dropped_references
            else:
                cached_entries, misses, truncated, dropped_occ, dropped_ref = _deserialize_cache_payload(
                    found[0], want_misses=self.want_misses,
                )
            reentry_unsafe = any(
                ref.startswith(("regulations_gov_comment:", "regulations_gov_document:"))
                for entry in cached_entries
                for ref in (entry["cited_reference"], *entry.get("cited_reference_aliases", ()))
            )
            if (extras and truncated) or ((extras or page_map is not None) and reentry_unsafe):
                # Rare truncated prose scan or Regulations.gov occurrences that cannot re-enter
                # _normalize_extra_occurrence: run full extraction with extras/pagination directly.
                evidence = self.extractor(
                    {"body": text},
                    kinds=self.kinds,
                    page_offsets=page_map,
                    extra_occurrences=extras,
                    policy=self.policy,
                    act_names=self.act_names,
                    act_names_digest=self.act_names_digest,
                    **contextual,
                )
                raw_entries = [dict(occ) for occ in evidence.occurrences]
                misses = evidence.misses
                truncated = evidence.truncated
                dropped_occ = evidence.dropped_occurrences
                dropped_ref = evidence.dropped_references
            elif extras or (page_map is not None and cached_entries):
                # Merge per-member extras and/or compute UTF-8 page coordinates with zero prose rescan.
                merged = self.extractor(
                    {"body": text},
                    kinds=(),
                    page_offsets=page_map,
                    extra_occurrences=(*cached_entries, *extras),
                    policy=self.policy,
                    record_misses=self.want_misses,
                )
                raw_entries = [dict(occ) for occ in merged.occurrences]
                if merged.misses:
                    misses = (*misses, *merged.misses)
                truncated = truncated or merged.truncated
                dropped_occ += merged.dropped_occurrences
                dropped_ref += merged.dropped_references
            else:
                raw_entries = [dict(occ) for occ in cached_entries]
        except Exception as exc:
            return "failed", f"{type(exc).__name__}: {exc}", [], (), False, 0, 0

        if partial:
            raw_entries = [entry for entry in raw_entries if entry["span_end"] < len(text)]
        if self.selector_set is not None:
            entries = _filter_narrow_selectors(
                raw_entries, self.selector_set, track_register_outside=bool(self.register_originals),
            )
        else:
            entries = raw_entries
        return ("partial" if partial else "completed"), None, entries, misses, truncated, dropped_occ, dropped_ref

    def enacted_occurrences(self, text, day):
        if self.enacted_names is None or not {"public_law", "statutes_at_large", "usc_section", "act_relative"}.intersection(self.kinds):
            return ()
        return tuple(hit for hit in self.enacted_names.occurrences(text, source_field="body", as_of=str(day) if day else None)
                     if hit["cited_reference"].partition(":")[0] in self.kinds)

    def find(self, text, saved, digest, pages, *, pdf, verified_digest=None, extra_occurrences=(),
             source_congress=None, document_context=None):
        status, error, entries, *_ = self._find_with_triage(
            text, saved, digest, pages, pdf=pdf, verified_digest=verified_digest, extra_occurrences=extra_occurrences,
            source_congress=source_congress, document_context=document_context,
        )
        return status, error, entries

    def add_batch(self, batch, shard, schema):
        digests = batch.column("text_sha256").to_pylist()
        bodies = batch.column("body").to_pylist()
        contexts = _batch_document_contexts(batch)
        verified_by_row = (
            self.warm_parallel_reads(batch, digests=digests, bodies=bodies, contexts=contexts)
            if self.read_workers > 1 else {}
        )
        verified_texts = {}
        for row_idx, (digest, text) in enumerate(zip(digests, bodies, strict=True)):
            if verified_by_row.get(row_idx) is True and digest and text is not None:
                verified_texts.setdefault(digest, text)
        columns = ("source_id", "member_key", "body", "source_url", "pdf_url", "identifiers", "format", "member_path",
                   "saved_body_sha256", "text_sha256", "page_offsets", "edition_id", "record_aliases",
                   "citation_versions")
        title_index = batch.schema.get_field_index("title")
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
            digest_status, _ = self._verify_digest(text, digest, verified)
            if verified is None and digest_status == "ok" and digest and text is not None:
                verified = True
                verified_texts.setdefault(digest, text)

            xml_status, roles_json, xml_extras = None, None, ()
            xml_error = None
            if fmt == "xml":
                original = self.originals.get(saved)
                xml_status = "missing"
                if original is not None:
                    try:
                        aligned_text = text if (digest_status == "ok" and saved not in self.truncated) else None
                        roles_list = xml_evidence(original, package_id, key, saved, url, aligned_text, digest)
                        roles_json = dumps(roles_list)
                        if aligned_text is not None:
                            xml_extras = tuple(xml_extra_occurrences(
                                roles_list,
                                allowed_kinds=self.kinds,
                                allowed_selectors=self.selector_set,
                            ))
                    except (ValueError, LookupError) as exc:
                        xml_status = "failed"
                        xml_error = f"Original XML: {type(exc).__name__}: {exc}"
                    else:
                        xml_status = "completed"

            def row_value(column):
                return batch.column(column)[row_idx].as_py() if column in batch.schema.names else None
            day = row_value("document_date") if row_value("document_date_status") == "accepted" else None
            name_extras = self.enacted_occurrences(text, day) if digest_status == "ok" else ()
            heading_extras = ()
            if digest_status == "ok" and "act_relative" in self.kinds:
                heading_extras = act_evidence.section_heading_occurrences(text, self.act_names)
                if (package_id or "").startswith(("BILLS-", "CRPT-")):
                    heading_extras += act_evidence.amendment_application_occurrences(text, self.act_names)
            if digest_status == "ok" and "usc_section" in self.kinds:
                if (package_id or "").startswith("CRPT-"):
                    heading_extras += act_evidence.repeated_code_occurrences(text)
                elif (package_id or "").startswith("BILLS-"):
                    heading_extras += act_evidence.bill_amendment_occurrences(text)
                    if self.original_act_sections is not None:
                        heading_extras += self.original_act_sections.occurrences(text)
            bill_extras = ()
            report_extras = ()
            if self.bill_titles is not None and "bill_number" in self.kinds and digest_status == "ok":
                bill_extras = bill_evidence.body_occurrences(
                    self.bill_titles, text, url=url, title=row_value("archive_title"),
                    package=package_id, congress=row_value("congress"),
                    day=day,
                )
            if self.committee_reports and digest_status == "ok" and "congress" in batch.schema.names:
                report_extras = bill_evidence.body_report_occurrences(
                    text, package_id, batch.column("congress")[row_idx].as_py(), url,
                )
            doc_ctx = contexts[row_idx]
            status, error, entries, misses, truncated, dropped_occ, dropped_ref = self._find_with_triage(
                text, saved, digest, pages, pdf=fmt == "pdf", verified_digest=verified,
                extra_occurrences=(*xml_extras, *bill_extras, *report_extras, *heading_extras, *name_extras),
                document_context=doc_ctx,
            )
            if xml_error is not None:
                status, error = "failed", xml_error
                entries = []

            if self.want_misses and status in {"completed", "partial"}:
                if self._shard_triage is None:
                    self._shard_triage = _empty_shard_triage()
                _record_member_triage(
                    self._shard_triage,
                    key,
                    misses,
                    truncated=truncated,
                    dropped_occurrences=dropped_occ,
                    dropped_references=dropped_ref,
                )

            metadata = is_govinfo_mods(fmt, url)
            if metadata:
                bind_publisher_metadata(entries)
            elif self.law_headings:
                bind_public_law_role(package_id, entries, text=text)
            if self.catalog_reports and fmt == "pdf" and pdf_url and entries:
                bind_report_issuer_role(pdf_url, entries, text=text)
            if self.committee_reports and not metadata and package_id and entries:
                bind_committee_report_role(package_id, entries)
            if self.register_originals:
                bind_register_evidence(self.register_originals, entries, text=text)
                issuer = self.register_issuers.get(pdf_url) if fmt == "pdf" else None
                if issuer:
                    bind_own_reference(issuer, entries)
                    proof = self.register_originals[issuer]
                    self.db.execute("INSERT INTO register_issuer_members VALUES (?, ?, ?, ?, ?, ?, ?)",
                                    (key, shard, edition or key, issuer, proof["date"], proof["sha256"], pdf_url))

            encoded = dumps(entries)
            adopted = None
            geometry = (source, edition, saved, digest, pages, aliases)
            if self.previous is not None:
                predecessor_geometry, inherited, predecessor_url, predecessor_title = self.previous_rows.get(
                    key, (None, (), None, None),
                )
                same_cited_text = (
                    status in {"completed", "partial"} and digest and predecessor_geometry == geometry
                )
                # A title-only bookmark addresses the record without coordinates.
                same_title_record = (
                    predecessor_geometry == (source, edition, saved, None, None, aliases)
                    and predecessor_url == url
                    and (saved or url or (
                        title_index >= 0 and predecessor_title
                        and predecessor_title == batch.column(title_index)[row_idx].as_py()
                    ))
                )
                no_text = status == "missing" and digest is None and pages is None
                new_word_text = fmt in {"docx", "doc", "rtf"} and saved and status == "completed" and pages == []
                if same_cited_text or (same_title_record and (no_text or new_word_text)):
                    adopted = self.previous["config_version"]
                    existing = list(dict.fromkeys([*(existing or []), *inherited, adopted]))
            self.db.execute("INSERT INTO members VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                key, shard, source, edition or key, package_id, path, url, saved, digest, status,
                error, self.reader_version, encoded, xml_status, roles_json, adopted,
            ))

            visible = []
            emitted_selectors = set()
            for entry in entries:
                if entry["cited_reference"] is None:
                    continue
                emitted_selectors.add(entry["cited_reference"])
                emitted_selectors.update(entry.get("cited_reference_aliases", ()))
                visible.append({field: value for field, value in entry.items()
                                if field not in LEDGER_READING_FIELDS})
            facets.append(sorted(emitted_selectors))
            occurrences.append(dumps(visible))
            versions.append(existing)
        base = list(batch.columns)
        index = batch.schema.get_field_index("citation_versions")
        base[index] = pa.array(versions, type=batch.schema.field(index).type)
        return pa.RecordBatch.from_arrays(
            [*base, pa.array(facets, type=pa.list_(pa.string())), pa.array(occurrences, type=pa.string())],
            schema=schema,
        )

    def triage_report(self, *, release_id=None, export_sha256=None):
        """Aggregate persisted per-shard miss-triage statistics into a bounded JSON report."""
        if not self.want_misses:
            return None
        documents_scanned = 0
        documents_with_misses = 0
        total_misses = 0
        truncated_documents = 0
        dropped_occurrences = 0
        dropped_references = 0
        by_kind = {}
        by_reason = {}
        merged_groups = {}
        rows = list(self.db.execute(
            "SELECT documents_scanned, documents_with_misses, total_misses, truncated_documents, "
            "dropped_occurrences, dropped_references, groups_json FROM shard_triage ORDER BY shard"
        ).fetchall())
        if self._shard_triage is not None:
            triage = self._shard_triage
            rows.append((
                triage["documents_scanned"],
                triage["documents_with_misses"],
                triage["total_misses"],
                triage["truncated_documents"],
                triage["dropped_occurrences"],
                triage["dropped_references"],
                dumps(list(triage["groups"].values())),
            ))
        for scanned, with_misses, misses_n, trunc_n, drop_occ, drop_ref, groups_json in rows:
            documents_scanned += scanned
            documents_with_misses += with_misses
            total_misses += misses_n
            truncated_documents += trunc_n
            dropped_occurrences += drop_occ
            dropped_references += drop_ref
            for group in json.loads(groups_json):
                kind = group["kind"]
                reason = group["reason"]
                knob = group.get("knob")
                admitted = group.get("admitted_at_rigor")
                count = group["count"]
                by_kind[kind] = by_kind.get(kind, 0) + count
                by_reason[reason] = by_reason.get(reason, 0) + count
                gkey = (kind, reason, knob, admitted)
                bucket = merged_groups.get(gkey)
                if bucket is None:
                    bucket = {
                        "kind": kind,
                        "reason": reason,
                        "knob": knob,
                        "admitted_at_rigor": admitted,
                        "count": 0,
                        "documents": 0,
                        "samples": [],
                    }
                    merged_groups[gkey] = bucket
                bucket["count"] += count
                bucket["documents"] += group["documents"]
                for sample in group.get("samples", ()):
                    if len(bucket["samples"]) >= TRIAGE_SAMPLE_LIMIT:
                        break
                    if not any(s["matched_text"] == sample["matched_text"] for s in bucket["samples"]):
                        bucket["samples"].append(sample)
        ordered_groups = sorted(
            merged_groups.values(),
            key=lambda item: (-item["count"], item["kind"], item["reason"], item["knob"] or ""),
        )
        return {
            "schema_version": 1,
            "release_id": release_id,
            "export_sha256": export_sha256,
            "rigor": self.policy.rigor,
            "policy_digest": self.policy_digest,
            "reader_version": self.reader_version,
            "kinds": list(self.kinds),
            "cited_reference_coverage": list(self.coverage_targets),
            "act_names_digest": self.act_names_digest,
            "documents_scanned": documents_scanned,
            "documents_with_misses": documents_with_misses,
            "total_misses": total_misses,
            "truncated_documents": truncated_documents,
            "dropped_occurrences": dropped_occurrences,
            "dropped_references": dropped_references,
            "by_kind": dict(sorted(by_kind.items())),
            "by_reason": dict(sorted(by_reason.items())),
            "groups": ordered_groups,
        }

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
            "policy_digest": self.policy_digest,
            "rigor": self.policy.rigor,
            "cited_reference_coverage": list(self.coverage_targets),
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
        if not self.bulk_mode and self.selectors == PILOT_COVERAGE:
            summary["cited_reference"] = REFERENCE
        if self.enacted_names is not None:
            summary["enacted_names_digest"] = self.enacted_names.digest
        if self.act_names_digest is not None:
            summary["act_names_digest"] = self.act_names_digest
        if not self.bulk_mode:
            summary["unresolved_occurrences"] = unpublished - own - metadata - outside
        if self.law_headings or self.catalog_reports or self.committee_reports or self.register_originals:
            summary["own_document_occurrences"] = own
        if metadata:
            summary["publisher_metadata_occurrences"] = metadata
        if self.register_originals:
            summary["register_publisher_records"] = self.register_originals
            summary["register_outside_coverage_occurrences"] = outside
            summary["register_issuer_members"] = self.db.execute(
                "SELECT count(*) FROM register_issuer_members"
            ).fetchone()[0]
        if self.want_misses:
            committed = self.db.execute("SELECT coalesce(sum(total_misses), 0) FROM shard_triage").fetchone()[0]
            pending = self._shard_triage["total_misses"] if self._shard_triage is not None else 0
            summary["triage_misses"] = committed + pending
        return summary

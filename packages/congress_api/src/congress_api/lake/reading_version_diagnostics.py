"""Advisory source and dependency fingerprints for declared reading versions."""
import argparse
from hashlib import sha256
from importlib.metadata import packages_distributions
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from congress_api.lake.reading_versions import WORD_TEXT_PARSERS
from congress_api.lake.versions import ImportClosure, version_digest

ROOT = Path(__file__).resolve().parents[5]
SOURCE = Path('packages/congress_api/src/congress_api')
BASELINE = Path('model/reading-version-diagnostics.json')
SCHEMA = Path('model/lake/readings.schema.json')
BODY_TEXT_SCHEMA = Path('model/lake/body-text.schema.json')
DECLARATIONS = SOURCE / 'lake/reading_versions.py'
DRIVER = SOURCE / 'lake/readings.py'
SHARED_READING_FILES = (DRIVER, SOURCE / 'retention/parser_worker.py',
                        SOURCE / 'retention/process_resources.py')
BUNDLE_SQL = ('pinned-readings', 'sniff-observations', 'sniff-conflicts', 'sniff-facts', 'body-admissions')

# Evidence covers only the code a reader runs to turn a body into text (ct-r91j, owner 2026-11-11).
# Each group of entries names the reader modules it runs, walked through their imports, and the
# dispatcher and producer files it runs, hashed by their bytes only (their imports also serve
# planning, table I/O and engine jobs), with the schema and SQL it reads.
READERS = {
    'sniff': ((SOURCE / 'retention/sniff.py',), (*SHARED_READING_FILES, SCHEMA)),
    'page': ((SOURCE / 'parsers/archive_readings.py',), (*SHARED_READING_FILES, SCHEMA)),
    'html_metadata': ((SOURCE / 'parsers/html_metadata.py',), (*SHARED_READING_FILES, SCHEMA)),
    'house_floor_feed': ((SOURCE / 'parsers/house_floor_feed.py',), (*SHARED_READING_FILES, SCHEMA)),
    'gpo_mods': ((SOURCE / 'parsers/gpo_mods.py',), (*SHARED_READING_FILES, SCHEMA)),
    'wikidata_reconcile': ((SOURCE / 'parsers/wikidata_reconcile.py',), (*SHARED_READING_FILES, SCHEMA)),
    # parse_once_payload runs the sniff and the page reader. compatible_versions builds the
    # selected_readings that pinned-readings.sql reads; by bytes, since it imports job plumbing.
    'readings': ((SOURCE / 'retention/sniff.py', SOURCE / 'parsers/archive_readings.py'),
                 (*SHARED_READING_FILES, SOURCE / 'lake/compatible_versions.py', SCHEMA,
                  *(Path('model/sql') / f'{name}.sql' for name in BUNDLE_SQL))),
    # The worker (lake/body_text.parse_payload) routes each body by read_sniff, then derives it.
    'body_text': ((SOURCE / 'parsers/body_text.py', SOURCE / 'retention/sniff.py',
                   SOURCE / 'retention/page_checkpoints.py', SOURCE / 'lake/markup_recovery.py'),
                  (SOURCE / 'lake/body_text.py', *SHARED_READING_FILES, BODY_TEXT_SCHEMA)),
    'word': ((SOURCE / 'parsers/body_text.py', SOURCE / 'retention/page_checkpoints.py'),
             (SOURCE / 'lake/body_text.py', *SHARED_READING_FILES, BODY_TEXT_SCHEMA)),
}
# The one plumbing a reader module reaches by import: retention/__init__.py re-exports it, and
# congress_shared and docspec_client come with it. No reader calls it; the walk neither follows
# nor hashes it.
STOP = (SOURCE / 'retention/weekly_tables.py',)


def _members(group):
    from congress_api.lake import body_text, compatible_versions
    return dict(page=compatible_versions.PAGE_PARSERS,
                body_text=tuple(p for p in body_text.PARSERS if p not in WORD_TEXT_PARSERS),
                word=tuple(sorted(WORD_TEXT_PARSERS))).get(group, (group,))


def _evidence(closure, group):
    """One group's evidence files (relative path: path) and the external modules its reader modules import."""
    walked, hashed = READERS[group]
    workspace, modules = closure.reachable(walked, stop=STOP)
    # reachable() lists a file under a STOP prefix (file or folder) without following it; drop it by the same test.
    stopped = {(closure.root / path).resolve() for path in STOP}
    files = {path for path in workspace if stopped.isdisjoint({resolved := path.resolve(), *resolved.parents})}
    files |= {closure.root / path for path in hashed}
    # Declared IDs already appear in the snapshot. A bump for a
    # separate parser does not change this parser's source evidence.
    return {path.relative_to(closure.root).as_posix(): path for path in files
            if path != closure.root / DECLARATIONS}, modules


def evidence_files(root=ROOT):
    """Each entry's evidence files by path relative to `root`: exactly what its workspace_sha256 hashes."""
    closure = ImportClosure(root)
    return {entry: set(_evidence(closure, group)[0]) for group in READERS for entry in _members(group)}


def _fingerprints(closure, group):
    files, modules = _evidence(closure, group)
    return dict(workspace_sha256=version_digest(packages={}, files=files),
                locked_sha256=version_digest(packages={}, files={}, values=closure.locked(modules)))


def snapshot(root=ROOT):
    """Compute fingerprints separately from IDs, with policy and native tool evidence."""
    from congress_api.lake import compatible_versions, readings
    from congress_api.parsers.html_metadata import FORMATS, FORMAT_TIMEOUT_SECONDS
    from congress_api.retention.pdf_tools import reader_versions

    closure = ImportClosure(root, distributions=packages_distributions())
    limits = dict(stored_bytes=readings.MAX_STORED_BYTES, decoded_bytes=readings.MAX_DECODED_BYTES,
                  page_parse_bytes=readings.PAGE_PARSE_MAX_BYTES)
    sniff = _fingerprints(closure, 'sniff')
    page = _fingerprints(closure, 'page')
    metadata = _fingerprints(closure, 'html_metadata')
    bundle = _fingerprints(closure, 'readings')
    pins = compatible_versions.current_pins()
    return {
        'sniff': dict(version=pins['sniff'], **sniff, readers=reader_versions()),
        **{parser: dict(version=pins[parser], **page, limits=limits) for parser in compatible_versions.PAGE_PARSERS},
        'html_metadata': dict(version=pins['html_metadata'], **metadata, limits=limits,
                              policy=readings.worker_limits('html_metadata'),
                              formats=list(FORMATS), format_timeout_seconds=FORMAT_TIMEOUT_SECONDS),
        'house_floor_feed': dict(version=pins['house_floor_feed'], **_fingerprints(closure, 'house_floor_feed'),
                                limits=dict(stored_bytes=readings.MAX_STORED_BYTES, decoded_bytes=readings.MAX_DECODED_BYTES),
                                policy=readings.worker_limits('house_floor_feed')),
        'gpo_mods': dict(version=pins['gpo_mods'], **_fingerprints(closure, 'gpo_mods'),
                        limits=limits, policy=readings.worker_limits('gpo_mods')),
        'wikidata_reconcile': dict(version=pins['wikidata_reconcile'], **_fingerprints(closure, 'wikidata_reconcile'),
                                  limits=limits, policy=readings.worker_limits('wikidata_reconcile')),
        'readings': dict(version=pins['readings'], **bundle, limits=limits, policy=readings.worker_limits()),
        **body_text_evidence(closure),
    }


def body_text_evidence(closure):
    """The body-text parsers' evidence (data model §6.6): source and lock closure, PyMuPDF,
    the spicy-docs derivation digest, the OCR page rule and bounds, and for PDF-reading parsers
    the macOS build OCR would run on (null on a host without Vision)."""
    from importlib.metadata import version
    from spicy_docs.extraction import BODY_TEXT_DERIVATION_VERSION, derivation_code_digest
    from spicy_docs.extraction import word_text
    from congress_api.lake import body_text
    from congress_api.parsers import body_text as derivation
    code = _fingerprints(closure, 'body_text')
    common = dict(**code, limits=dict(stored_bytes=body_text.MAX_STORED_BYTES, decoded_bytes=body_text.MAX_DECODED_BYTES),
                  policy=body_text.worker_limits(), page_deadline_seconds=body_text.PAGE_DEADLINE_SECONDS,
                  spicy_docs=dict(version=version('spicy-docs'), derivation=BODY_TEXT_DERIVATION_VERSION,
                                  digest=derivation_code_digest()))
    rule = derivation.native_only().strategy  # the declared routing, read off the object, not restated
    name = lambda function: f'{function.__module__}.{function.__qualname__}'
    pdf = dict(pymupdf=version('pymupdf'), ocr_rule=dict(min_chars=rule.min_chars,
               require_images=rule.require_images, garble=name(rule.garble), normalize=name(rule.normalize),
               bands=derivation.OCR_BANDS, dpi=derivation.OCR_DPI, default_strategy=derivation.DEFAULT_STRATEGY,
               engine_strategy=derivation.VISION_STRATEGY), macos_build=derivation.macos_build())
    versions = body_text.current_versions()
    word_code = _fingerprints(closure, 'word')
    word = dict(**word_code, limits=dict(stored_bytes=body_text.MAX_STORED_BYTES,
                                       decoded_bytes=body_text.MAX_DECODED_BYTES,
                                       metadata_member_bytes=word_text.MAX_METADATA_BYTES,
                                       main_xml_bytes=word_text.MAX_MAIN_XML_BYTES,
                                       output_bytes=word_text.MAX_TEXT_BYTES),
                spicy_docs=version('spicy-docs'), policy=body_text.worker_limits())
    return {
        **{parser: dict(version=versions[parser], **common, **(pdf if parser == 'pdf_text' else {}))
           for parser in _members('body_text')},
        **{parser: dict(version=versions[parser], **word) for parser in _members('word')},
    }


def drift_messages(previous, current):
    """Name the changed evidence and preserve the declared selection."""
    for parser, new in current.items():
        old = previous.get(parser, {})
        # A host without Vision (macos_build null) cannot OCR, so its build is no evidence.
        ignored = {'sample_sha256'} | ({'macos_build'} if 'macos_build' in new and new['macos_build'] is None else set())
        fields = sorted(name for name in (set(old) | set(new)) - ignored if old.get(name) != new.get(name))
        if fields:
            yield parser, (f'{parser} reading version evidence changed ({", ".join(fields)}); '
                           f'using {new["version"]}. Record equivalence or a deliberate bump.')


def _case(parser):
    def body(root):
        cases = json.loads((root / 'model/fixtures/parser-cases.json').read_text())
        return next(case['body'] for case in cases if case['parser'] == parser).encode()
    return body


def _warc_case(root):
    """The html case inside a WARC response member; the record's date and ID reach no value."""
    import io
    from warcio.statusandheaders import StatusAndHeaders
    from warcio.warcwriter import WARCWriter
    out = io.BytesIO()
    writer = WARCWriter(out, gzip=True)
    writer.write_record(writer.create_warc_record('https://example.house.gov/', 'response',
        payload=io.BytesIO(_case('html')(root)), http_headers=StatusAndHeaders(
            '200 OK', [('Content-Type', 'text/html')], protocol='HTTP/1.1')))
    return out.getvalue()


BODY_TEXT_SAMPLES = {
    'pdf_text': lambda root: (root / 'packages/congress_api/tests/fixtures/document-covers/house-hearing.pdf').read_bytes(),
    'html_text': _case('html'),
    'xml_text': _case('xml'),
    'docx_text': lambda root: (root / 'packages/congress_api/tests/fixtures/document-covers/main-body.docx').read_bytes(),
    'doc_text': lambda root: rb'{\rtf1\ansi Prepared \b testimony\b0.\par Submitted in writing.}',
    'warc': _warc_case,
}


def sample_digest(parser, *, root=ROOT):
    """Re-read one fixed fixture through the relevant reader and compare its values."""
    from congress_api.lake import compatible_versions, readings
    from congress_api.retention.sniff import read_sniff

    if parser in BODY_TEXT_SAMPLES:
        from congress_api.lake.body_text import _sniff_format
        from congress_api.parsers import body_text as derivation
        reading = derivation.derive(BODY_TEXT_SAMPLES[parser](root), parser, strategy=derivation.native_only(),
            page_deadline_seconds=0, sniff_format=_sniff_format, max_bytes=64 << 20)
        values = dict(reading.row(), page_offsets=list(reading.page_offsets), ocr_pages=list(reading.ocr_pages))
    elif parser == 'html_metadata':
        fixture = root / 'packages/congress_api/tests/fixtures/html_metadata/marked-no-statement.html'
        values = readings.read_body(fixture.read_bytes(), parser)
    elif parser == 'house_floor_feed':
        fixture = root / 'packages/congress_api/tests/fixtures/house_floor/retained-entries.xml'
        values = readings.read_body(fixture.read_bytes(), parser)
    elif parser == 'gpo_mods':
        fixture = root / 'packages/congress_api/tests/fixtures/gpo_metadata/CHRG-115hhrg24725.xml'
        values = readings.read_body(fixture.read_bytes(), parser)
    elif parser == 'wikidata_reconcile':
        fixture = root / 'packages/congress_api/tests/fixtures/wikidata_reconcile/sample.json'
        values = readings.read_body(fixture.read_bytes(), parser)
    else:
        cases = json.loads((root / 'model/fixtures/parser-cases.json').read_text())
        sample_parser = 'html' if parser in {'sniff', 'readings'} else parser
        body = next(case['body'] for case in cases if case['parser'] == sample_parser).encode()
        if parser == 'sniff':
            values = read_sniff(lambda offset, length: body[offset:offset + length], stored_size=len(body))
            values.pop('parser_version')
        elif parser == 'readings':
            with TemporaryDirectory() as directory:
                path = Path(directory) / 'fixture.html'
                path.write_bytes(body)
                versions = {name: 'sample' for name in compatible_versions.LEAF_PARSERS}
                payload = json.dumps(dict(
                    path=str(path), cache=str(path.with_suffix('.cache')), stored_bytes=len(body),
                    versions=versions, known_format=None, skip_parsers=[],
                    body_sha=sha256(body).hexdigest(),
                )).encode()
                # Doctor already supervises this process. The fixed plain HTML
                # sample only needs a marker for its local reads.
                marker = 'DOCSPEC_PARSER_IO_MARKER'
                previous = os.environ.get(marker)
                os.environ[marker] = str(path.with_suffix('.phase'))
                try:
                    values = readings.parse_once_payload(payload)
                finally:
                    if previous is None:
                        os.environ.pop(marker, None)
                    else:
                        os.environ[marker] = previous
        else:
            values = readings.read_body(body, parser)
    return version_digest(packages={}, files={}, values=values)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', action='store_true', help='Print current evidence for maintainer review')
    args = parser.parse_args(argv)
    if args.snapshot:
        current = snapshot()
        for name, evidence in current.items():
            evidence['sample_sha256'] = sample_digest(name)
        print(json.dumps(current, indent=2, sort_keys=True))
        return
    try:
        previous = json.loads((ROOT / BASELINE).read_text())
        for name, warning in drift_messages(previous, snapshot()):
            print('WARNING: ' + warning, flush=True)
            try:
                expected = previous.get(name, {}).get('sample_sha256')
                outcome = 'unavailable' if expected is None else (
                    'matched' if sample_digest(name) == expected else 'changed')
                print(f'  {name} fixed fixture sample {outcome}. The sample covers only its fixture.')
            except Exception as exc:
                print(f'  {name} fixed fixture sample unavailable: {exc}')
    except (OSError, ValueError, KeyError, AttributeError, TypeError, SyntaxError) as exc:
        print(f'WARNING: Reading version diagnostics unavailable: {exc}')


if __name__ == '__main__':
    main()

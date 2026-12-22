"""Install a selection's reviewed readings through the ordinary body-text writer."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

import pyarrow.parquet as pq

from congress_api.lake import body_text, body_text_selection
from congress_api.lake.reading_versions import WORD_TEXT_PARSERS
from congress_api.lake.tables import resolve_tables, table_input
from congress_api.retention.provenance import durable_json, file_pin, run_job


def apply_reviewed_rows(*, selection_path, accepted, engine, work, tables, catalog_root=None,
                        verified_text_pin=None, validation_storage_client=None,
                        validation_expected_bucket=None):
    """Install reviewed rows; skip full-text `body_text` reads only when proven unchanged.

    When ``verified_text_pin`` binds the exact ``accepted['identity']['sha256']`` and
    Iceberg manifests show zero changed/added/deleted files for the reviewed
    ``(parser, parser_version)`` partitions since that verified snapshot, a narrow
    `readings`-only check confirms every expected row is committed and valid.
    Any missing row, mismatch, or unverified pin falls back to the full `body_text`
    hash and page-metadata verification.
    """
    directory = Path(selection_path).parent
    work = Path(work)
    choices = [row for row in accepted['overrides']
               if row['parser'] in WORD_TEXT_PARSERS and row['status'] == 'completed']
    options = dict(engine=engine, tables=tables, catalog_root=catalog_root,
                   verified_text_pin=verified_text_pin,
                   validation_storage_client=validation_storage_client,
                   validation_expected_bucket=validation_expected_bucket)
    prefix = 'word' if (directory / 'reviewed-word-rows.json').is_file() else 'docx'
    word = _load_word_review(directory, prefix, choices) if choices else None
    has_pdf = (directory / 'reviewed-rows.json').is_file()
    if not has_pdf and word is None:
        return dict(pdf='absent', word='absent')
    pins = resolve_tables(engine=engine, work=work / 'initial-pins', catalog_root=catalog_root, tables=tables)
    pdf_status = _apply_pdf_review(directory, accepted, work=work, pins=pins, **options)
    if pdf_status == 'applied':
        pins = None
    word_status = (_apply_word_review(word, accepted, work=work / prefix, pins=pins, **options)
                   if word is not None else 'absent')
    return dict(pdf=pdf_status, word=word_status)


def _apply_pdf_review(directory, accepted, *, engine, work, tables, catalog_root, pins=None,
                      verified_text_pin=None, validation_storage_client=None,
                      validation_expected_bucket=None):
    manifest = directory / 'reviewed-rows.json'
    if not manifest.is_file():
        return 'absent'
    review = json.loads(manifest.read_text())
    choice = {key: review[key] for key in ('body_sha256', 'parser', 'parser_version', 'text_sha256')}
    choice['status'] = 'completed'
    if (choice['parser'] != 'pdf_text' or choice not in accepted['overrides']
            or not re.fullmatch('[0-9a-f]{64}', review['prior_version'])
            or review['prior_version'] == choice['parser_version']):
        raise ValueError('Reviewed PDF reading does not match the accepted page selection')
    prior, revised = review['prior_version'], choice['parser_version']
    expected = {prior: (review['prior_text_sha256'], review['prior_text_bytes']),
                revised: (choice['text_sha256'], review['text_bytes'])}
    where = (f"body_sha=decode('{choice['body_sha256']}','hex') AND parser='pdf_text' "
             f"AND parser_version IN ('{prior}','{revised}')")

    def reviewed_file(name):
        path = directory / (name + '.parquet')
        if file_pin(path) != review['files'][name] or pq.read_metadata(path).num_rows != 1:
            raise ValueError(f'Reviewed {name} file differs from the qualified single row')
        return path

    text_file = reviewed_file('body_text')
    reviewed_pages = pq.read_table(text_file, columns=['page_offsets', 'ocr_pages']).to_pylist()[0]

    def resolve_phase(phase, current_pins):
        if current_pins is not None:
            return current_pins
        return resolve_tables(engine=engine, work=work / phase / 'pins', catalog_root=catalog_root, tables=tables)

    def validate_readings_rows(records):
        seen = {r['parser_version'] for r in records}
        if len(seen) != len(records):
            raise ValueError('Expected one retained base row per version in readings')
        for row in records:
            _, size = expected[row['parser_version']]
            if row['status'] != 'completed' or row['text_bytes'] != size:
                raise ValueError('Retained readings differs from the reviewed PDF reading')
        return seen

    initial_pins = resolve_phase('before', pins)
    reviewed_partitions = {('pdf_text', prior), ('pdf_text', revised)}
    if body_text_selection.can_skip_text_validation(
        accepted, initial_pins['body_text'], verified_text_pin,
        client=validation_storage_client, expected_bucket=validation_expected_bucket,
        partitions=reviewed_partitions,
    ):
        narrow = run_job(work / 'before' / 'readings-only', engine,
            inputs=[table_input('readings', initial_pins['readings'])],
            steps=[], outputs=[], queries=[
                dict(name='readings', sql=f"SELECT parser_version,status,text_bytes FROM readings WHERE {where}")])
        seen_readings = validate_readings_rows(narrow['readings'])
        if prior in seen_readings and revised in seen_readings:
            return 'skipped_text_scan'

    def stored_versions(phase, current_pins=None):
        phase_pins = resolve_phase(phase, current_pins)
        rows = run_job(work / phase / 'read', engine, inputs=[table_input(name, pin) for name, pin in phase_pins.items()],
            steps=[], outputs=[], queries=[
                dict(name='body_text', sql=f"SELECT parser_version,encode(text_sha256,'hex') AS declared,"
                     f"encode(sha256(text),'hex') AS actual,page_offsets,ocr_pages FROM body_text WHERE {where}"),
                dict(name='readings', sql=f"SELECT parser_version,status,text_bytes FROM readings WHERE {where}")])
        versions = {}
        for name, records in rows.items():
            versions[name] = {r['parser_version'] for r in records}
            if prior not in versions[name] or len(versions[name]) != len(records):
                raise ValueError(f'Expected one retained base row per version in {name}')
            for row in records:
                digest, size = expected[row['parser_version']]
                if name == 'body_text':
                    if row['parser_version'] == revised and any(
                        row[key] != value for key, value in reviewed_pages.items()
                    ):
                        raise ValueError('Retained PDF page metadata differs from the reviewed PDF reading')
                    valid = row['declared'] == row['actual'] == digest
                else:
                    valid = row['status'] == 'completed' and row['text_bytes'] == size
                if not valid:
                    raise ValueError(f'Retained {name} differs from the reviewed PDF reading')
        return versions

    recorded = stored_versions('before', initial_pins)
    missing = [name for name in ('body_text', 'readings') if revised not in recorded[name]]
    if not missing:
        return 'verified'
    staged = {'versions': {'pdf_text': revised}}
    for name, path in (('body_text', text_file), ('readings', reviewed_file('readings'))):
        row = pq.read_table(path).to_pylist()[0]
        if (row['body_sha'].hex(), row['parser'], row['parser_version']) != (choice['body_sha256'], 'pdf_text', revised):
            raise ValueError(f'Reviewed {name} key differs from the selected PDF')
        if name == 'body_text':
            data = row['text'].encode()
            valid = (sha256(data).hexdigest() == row['text_sha256'].hex() == choice['text_sha256']
                     and len(data) == review['text_bytes'])
        else:
            valid = row['status'] == 'completed' and row['text_bytes'] == review['text_bytes']
        if not valid:
            raise ValueError(f'Reviewed {name} differs from the selected text')
        staged[name] = path
        staged[name + '_rows'] = int(name in missing)
    result = body_text.append(staged, engine=engine, work=work / 'append', catalog_root=catalog_root, tables=tables)
    if any(revised not in versions for versions in stored_versions('after').values()):
        raise ValueError('Reviewed PDF reading is incomplete after append')
    durable_json(work / 'applied.json', result)
    return 'applied'


def _load_word_review(directory, prefix, choices):
    def key(row, body):
        return body, row['parser'], row['parser_version']

    label = 'DOCX' if prefix == 'docx' else 'Word'
    selected = {key(choice, choice['body_sha256']): choice['text_sha256'] for choice in choices}
    manifest = directory / f'reviewed-{prefix}-rows.json'
    if not manifest.is_file():
        raise ValueError(f'Selected {label} readings require the reviewed row files')
    pins = json.loads(manifest.read_text())['files']
    sources = {}
    for table in ('body_text', 'readings'):
        path = directory / (prefix + '-' + table.replace('_', '-') + '.parquet')
        if file_pin(path) != pins[table] or pq.read_metadata(path).num_rows != len(choices):
            raise ValueError(f'Reviewed {label} {table} differs from the qualified file')
        rows = pq.read_table(path).to_pylist()
        keyed = {key(row, row['body_sha'].hex()): row for row in rows}
        if keyed.keys() != selected.keys():
            raise ValueError(f'Reviewed {label} {table} keys differ from the selection')
        sources[table] = (path, keyed)
    expected = {}
    for reading_key, row in sources['body_text'][1].items():
        data = row['text'].encode()
        digest = selected[reading_key]
        if (not data or sha256(data).hexdigest() != digest or row['text_sha256'].hex() != digest
                or row['page_offsets'] != [] or row['ocr_pages'] != [] or row['macos_build'] is not None):
            raise ValueError(f'Reviewed {label} body_text differs from the selected unpaginated text')
        expected[reading_key] = (digest, len(data))
    for reading_key, row in sources['readings'][1].items():
        _, size = expected[reading_key]
        if row['status'] != 'completed' or row['error_type'] is not None or row['text_bytes'] != size:
            raise ValueError(f'Reviewed {label} readings differ from the selected completed text')
    return expected, {name: path for name, (path, _) in sources.items()}


def _apply_word_review(review, accepted, *, engine, work, tables, catalog_root, pins=None,
                       verified_text_pin=None, validation_storage_client=None,
                       validation_expected_bucket=None):
    expected, sources = review
    partitions = defaultdict(list)
    versions = defaultdict(set)
    for body, parser, version in sorted(expected):
        partitions[(parser, version)].append(f"decode('{body}','hex')")
        versions[parser].add(version)
    # The selection validates all digests and the parser names. Pin both partition keys.
    where = ' OR '.join(f"(parser='{parser}' AND parser_version='{version}' AND body_sha IN ({','.join(keys)}))"
                        for (parser, version), keys in partitions.items())

    def resolve_phase(phase, current_pins):
        if current_pins is not None:
            return current_pins
        return resolve_tables(engine=engine, work=work / phase / 'pins', catalog_root=catalog_root, tables=tables)

    def validate_readings_rows(records):
        keyed = {(row['body'], row['parser'], row['parser_version']): row for row in records}
        if len(records) != len(keyed):
            raise ValueError('Duplicate retained Word readings reading keys')
        for reading_key, row in keyed.items():
            _, size = expected[reading_key]
            if row['status'] != 'completed' or row['error_type'] is not None or row['text_bytes'] != size:
                raise ValueError('Retained Word readings differs from the reviewed reading')
        return len(records)

    initial_pins = resolve_phase('before', pins)
    key_columns = "encode(body_sha,'hex') AS body,parser,parser_version"
    if body_text_selection.can_skip_text_validation(
        accepted, initial_pins['body_text'], verified_text_pin,
        client=validation_storage_client, expected_bucket=validation_expected_bucket,
        partitions=frozenset(partitions.keys()),
    ):
        narrow = run_job(work / 'before' / 'readings-only', engine,
            inputs=[table_input('readings', initial_pins['readings'])],
            steps=[], outputs=[], queries=[
                dict(name='readings', sql=f"SELECT {key_columns},status,error_type,text_bytes "
                     f"FROM readings WHERE {where}")])
        if validate_readings_rows(narrow['readings']) == len(expected):
            return 'skipped_text_scan'

    def stored_counts(phase, current_pins=None):
        phase_pins = resolve_phase(phase, current_pins)
        rows = run_job(work / phase / 'read', engine, inputs=[table_input(name, pin) for name, pin in phase_pins.items()],
            steps=[], outputs=[], queries=[
                dict(name='body_text', sql=f"SELECT {key_columns},encode(text_sha256,'hex') AS declared,"
                     f"encode(sha256(text),'hex') AS actual,page_offsets,ocr_pages,macos_build FROM body_text WHERE {where}"),
                dict(name='readings', sql=f"SELECT {key_columns},status,error_type,text_bytes "
                     f"FROM readings WHERE {where}")])
        for name, records in rows.items():
            keyed = {(row['body'], row['parser'], row['parser_version']): row for row in records}
            if len(records) != len(keyed):
                raise ValueError(f'Duplicate retained Word {name} reading keys')
            for reading_key, row in keyed.items():
                digest, size = expected[reading_key]
                if name == 'body_text':
                    valid = (row['declared'] == row['actual'] == digest and row['page_offsets'] == []
                             and row['ocr_pages'] == [] and row['macos_build'] is None)
                else:
                    valid = row['status'] == 'completed' and row['error_type'] is None and row['text_bytes'] == size
                if not valid:
                    raise ValueError(f'Retained Word {name} differs from the reviewed reading')
        return {name: len(records) for name, records in rows.items()}

    recorded = stored_counts('before', initial_pins)
    missing = {name: len(expected) - recorded[name] for name in sources}
    if not any(missing.values()):
        return 'verified'
    staged = dict(sources, versions={parser: sorted(ids) for parser, ids in versions.items()},
                  **{name + '_rows': count for name, count in missing.items()})
    result = body_text.append(staged, engine=engine, work=work / 'append', catalog_root=catalog_root, tables=tables)
    if any(count != len(expected) for count in stored_counts('after').values()):
        raise ValueError('Reviewed Word readings are incomplete after append')
    durable_json(work / 'applied.json', result)
    return 'applied'

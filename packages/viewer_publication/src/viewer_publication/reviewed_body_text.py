"""Install a selection's reviewed readings through the ordinary body-text writer."""
from hashlib import sha256
import json
from pathlib import Path
import re

import pyarrow.parquet as pq

from congress_api.lake import body_text
from congress_api.lake.tables import resolve_tables, table_input
from congress_api.retention.provenance import durable_json, file_pin, run_job


def apply_reviewed_rows(*, selection_path, accepted, engine, work, tables, catalog_root=None):
    directory = Path(selection_path).parent
    work = Path(work)
    choices = [row for row in accepted['overrides']
               if row['parser'] == 'docx_text' and row['status'] == 'completed']
    options = dict(engine=engine, tables=tables, catalog_root=catalog_root)
    word = _load_docx_review(directory, choices) if choices else None
    _apply_pdf_review(directory, accepted, work=work, **options)
    if word is not None:
        _apply_docx_review(word, work=work / 'docx', **options)


def _apply_pdf_review(directory, accepted, *, engine, work, tables, catalog_root):
    manifest = directory / 'reviewed-rows.json'
    if not manifest.is_file():
        return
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

    def stored_versions(phase):
        pins = resolve_tables(engine=engine, work=work / phase / 'pins', catalog_root=catalog_root, tables=tables)
        rows = run_job(work / phase / 'read', engine, inputs=[table_input(name, pin) for name, pin in pins.items()],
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

    recorded = stored_versions('before')
    missing = [name for name in ('body_text', 'readings') if revised not in recorded[name]]
    if not missing:
        return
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


def _load_docx_review(directory, choices):
    versions = {choice['parser_version'] for choice in choices}
    if len(versions) != 1:
        raise ValueError('The reviewed DOCX batch must name one parser version')
    [version] = versions
    selected = {choice['body_sha256']: choice['text_sha256'] for choice in choices}
    manifest = directory / 'reviewed-docx-rows.json'
    if not manifest.is_file():
        raise ValueError('Selected DOCX readings require the reviewed row files')
    pins = json.loads(manifest.read_text())['files']
    sources = {}
    for table in ('body_text', 'readings'):
        path = directory / ('docx-' + table.replace('_', '-') + '.parquet')
        if file_pin(path) != pins[table] or pq.read_metadata(path).num_rows != len(choices):
            raise ValueError(f'Reviewed DOCX {table} differs from the qualified file')
        rows = pq.read_table(path).to_pylist()
        keys = [(row['body_sha'].hex(), row['parser'], row['parser_version']) for row in rows]
        if set(keys) != {(body, 'docx_text', version) for body in selected}:
            raise ValueError(f'Reviewed DOCX {table} keys differ from the selection')
        sources[table] = (path, rows)
    expected = {}
    for row in sources['body_text'][1]:
        body = row['body_sha'].hex()
        data = row['text'].encode()
        digest = selected[body]
        if (not data or sha256(data).hexdigest() != digest or row['text_sha256'].hex() != digest
                or row['page_offsets'] != [] or row['ocr_pages'] != [] or row['macos_build'] is not None):
            raise ValueError('Reviewed DOCX body_text differs from the selected unpaginated text')
        expected[body] = (digest, len(data))
    for row in sources['readings'][1]:
        _, size = expected[row['body_sha'].hex()]
        if row['status'] != 'completed' or row['error_type'] is not None or row['text_bytes'] != size:
            raise ValueError('Reviewed DOCX readings differ from the selected completed text')
    return version, expected, {name: path for name, (path, _) in sources.items()}


def _apply_docx_review(review, *, engine, work, tables, catalog_root):
    version, expected, sources = review

    def stored_counts(phase):
        pins = resolve_tables(engine=engine, work=work / phase / 'pins', catalog_root=catalog_root, tables=tables)
        # The stage reads validated SHA-256 keys from the selection. Use both partition keys for native pruning.
        keys = ','.join(f"decode('{body}','hex')" for body in sorted(expected))
        where = f"parser='docx_text' AND parser_version='{version}' AND body_sha IN ({keys})"
        rows = run_job(work / phase / 'read', engine, inputs=[table_input(name, pin) for name, pin in pins.items()],
            steps=[], outputs=[], queries=[
                dict(name='body_text', sql=f"SELECT encode(body_sha,'hex') AS body,encode(text_sha256,'hex') AS declared,"
                     f"encode(sha256(text),'hex') AS actual,page_offsets,ocr_pages,macos_build FROM body_text WHERE {where}"),
                dict(name='readings', sql=f"SELECT encode(body_sha,'hex') AS body,status,error_type,text_bytes "
                     f"FROM readings WHERE {where}")])
        for name, records in rows.items():
            if len(records) != len({r['body'] for r in records}):
                raise ValueError(f'Duplicate retained DOCX {name} reading keys')
            for row in records:
                digest, size = expected[row['body']]
                if name == 'body_text':
                    valid = (row['declared'] == row['actual'] == digest and row['page_offsets'] == []
                             and row['ocr_pages'] == [] and row['macos_build'] is None)
                else:
                    valid = row['status'] == 'completed' and row['error_type'] is None and row['text_bytes'] == size
                if not valid:
                    raise ValueError(f'Retained DOCX {name} differs from the reviewed reading')
        return {name: len(records) for name, records in rows.items()}

    recorded = stored_counts('before')
    missing = {name: len(expected) - recorded[name] for name in sources}
    if not any(missing.values()):
        return
    staged = dict(sources, versions={'docx_text': version}, **{name + '_rows': count for name, count in missing.items()})
    result = body_text.append(staged, engine=engine, work=work / 'append', catalog_root=catalog_root, tables=tables)
    if any(count != len(expected) for count in stored_counts('after').values()):
        raise ValueError('Reviewed DOCX readings are incomplete after append')
    durable_json(work / 'applied.json', result)

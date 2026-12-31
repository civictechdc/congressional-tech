"""Portable incremental `body_text` + multi-version Iceberg export + R2 publish tests."""
from __future__ import annotations

from hashlib import md5, sha256
import io
import json
import os
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace

from botocore.exceptions import ClientError
import pyarrow as pa
import pyarrow.parquet as pq
import pymupdf
import pytest

from congress_api.lake import body_text, body_text_selection, readings, tables as lake_tables
from congress_api.lake.reading_versions import (
    HTML_CMS_CONTENT_SELECTION_VERSION,
    PDF_TESSERACT_SELECTIVE_RECOVERY_VERSION,
)
from congress_api.retention.body_store import BodyStore, LocalAdapter
from congress_api.retention.provenance import file_pin, json_input, parquet_output, run_job
from docspec_client.client import NativeDatasets
from viewer_publication import body_text_export, body_text_publish
from viewer_publication.body_text_ssot import BodyTextSSOT
from viewer_publication.reviewed_body_text import apply_reviewed_rows


def _scan_pdf(label: str) -> bytes:
    src = pymupdf.open()
    pg = src.new_page(width=600, height=120)
    pg.insert_text((24, 60), label, fontsize=18)
    png = pg.get_pixmap(dpi=150, colorspace=pymupdf.csRGB, alpha=False).tobytes('png')
    src.close()
    out = pymupdf.open()
    opg = out.new_page(width=600, height=120)
    opg.insert_image(pymupdf.Rect(0, 0, 600, 120), stream=png)
    raw = out.tobytes()
    out.close()
    return raw


def test_committed_selection_manifests_keep_previous_decisions_and_repair_page_151():
    parsers = {p: readings.current_version(p) for p in ('pdf_text', 'html_text', 'xml_text', 'warc')}
    v12_path = body_text_publish.ROOT / 'model/jobs/inputs/body-text-selection-v12/selection.json.gz'
    assert v12_path.is_file()
    loaded_v12 = body_text_selection.load(v12_path, parsers)
    assert loaded_v12['identity']['sha256'] == 'c270fe1bfa190976511f9077d9ae9b1bb45cea9c44f78ae6567564cff64fa91b'
    assert loaded_v12['identity']['overrides'] == 22_921
    assert loaded_v12['identity']['excluded_bodies'] == 416

    v13_path = v12_path.parent.parent / 'body-text-selection-v13/selection.json.gz'
    loaded_v13 = body_text_selection.load(v13_path, parsers)
    assert loaded_v13['identity']['sha256'] == 'bbeb4e1c94e195ac8ec5085578331543b2b2f709e77d2c83e523474e07bbe10b'
    assert loaded_v13['identity']['overrides'] == 22_918
    assert loaded_v13['identity']['excluded_bodies'] == 416
    v13_override_shas = {r['body_sha256'] for r in loaded_v13['overrides']}
    for reverted in (
        '653afe17debd09439793c2472faa1035f771dd2e45a02b98ccd5fdd22f5e7592',
        '9b166e1e24e5999d4166f4f0ec130c3fc4f3fc6b946b10f17a17a391897f457f',
        '9d3094e1f7f54a147d4f9da1b3adbc5b1663b7618f0f4d6d4b5a898450e346a7',
    ):
        assert reverted not in v13_override_shas

    v14_path = v12_path.parent.parent / 'body-text-selection-v14/selection.json.gz'
    assert body_text_publish.DEFAULT_LIMITS_DOC == v14_path.parent / 'LIMITS.md'
    v14 = body_text_selection.load(v14_path, parsers)
    assert v14['identity']['sha256'] == '902bb004f8051e37e703ee10ecbc848dbbf8f5ab42c84d1c3344d313e9e3886a'
    assert v14['versions'] == loaded_v13['versions']
    assert v14['excluded_bodies'] == loaded_v13['excluded_bodies']
    previous = {(r['body_sha256'], r['parser']): r for r in loaded_v13['overrides']}
    revised = {(r['body_sha256'], r['parser']): r for r in v14['overrides']}
    assert previous.keys() == revised.keys()
    changed = [key for key in previous if previous[key] != revised[key]]
    assert changed == [('251ea1a6d6819b6f01e471cf4d22e924beea8e831c38ae1a4313c6bdd79b01cf', 'pdf_text')]
    assert revised[changed[0]]['text_sha256'] == '6973f8979138aa4c9776850ca74d799d1cfbb5d1769a4615da9b8eeb67a1e28d'

    default = body_text_publish.DEFAULT_SELECTION
    assert default.parent.name == 'body-text-selection-v15'
    active = body_text_selection.load(default, {**parsers, 'docx_text': readings.current_version('docx_text')})
    assert active['identity']['sha256'] == 'c9688b30a7ec8a189f0a9ed10307c4e337808729addc49b51b21f8c25b050c51'
    assert active['versions'] == v14['versions']
    assert active['excluded_bodies'] == v14['excluded_bodies']
    assert [row for row in active['overrides'] if row['parser'] != 'docx_text'] == v14['overrides']
    word = [row for row in active['overrides'] if row['parser'] == 'docx_text']
    assert len(word) == 19 and all(row['status'] == 'completed' for row in word)


@pytest.fixture
def hosted_pdf_repair(tmp_path):
    v14 = body_text_publish.DEFAULT_SELECTION.parent.with_name('body-text-selection-v14')
    review = json.loads((v14 / 'reviewed-rows.json').read_text())
    accepted = body_text_selection.load(v14 / 'selection.json.gz',
        {parser: readings.current_version(parser) for parser in body_text_export.load_definition()['parsers']})
    base_text = b'Previously published text'
    review.update(prior_text_sha256=sha256(base_text).hexdigest(), prior_text_bytes=len(base_text))
    manifest = tmp_path / 'reviewed-rows.json'
    manifest.write_text(json.dumps(review))
    tables = {name: dict(namespace=['fixture'], name=name) for name in ('body_text', 'readings')}
    catalog = tmp_path / 'catalog'
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        stage = {'versions': {'pdf_text': review['prior_version']}}
        for name, create in [('body_text', body_text.create_table), ('readings', body_text.create_readings_table)]:
            create(engine=engine, work=tmp_path / ('create-' + name), catalog_root=catalog,
                   table=tables[name], location=catalog / name, create_namespace=(name == 'body_text'))
            revised_file = tmp_path / (name + '.parquet')
            copyfile(v14 / revised_file.name, revised_file)
            revised = pq.read_table(revised_file)
            row = revised.to_pylist()[0]
            row['parser_version'] = review['prior_version']
            if name == 'body_text':
                row.update(text=base_text.decode(), text_sha256=sha256(base_text).digest(),
                           page_offsets=[0], ocr_pages=[])
            else:
                row.update(text_bytes=len(base_text), text_head=base_text.decode())
            stage[name] = tmp_path / ('prior-' + name + '.parquet')
            pq.write_table(pa.Table.from_pylist([row], schema=revised.schema), stage[name])
            stage[name + '_rows'] = 1
        body_text.append(stage, engine=engine, work=tmp_path / 'base', catalog_root=catalog, tables=tables)
        yield dict(selection_path=tmp_path / 'selection.json.gz', accepted=accepted, engine=engine,
                   catalog_root=catalog, tables=tables)


@pytest.mark.parametrize('text_already_stored', [False, True])
def test_hosted_pdf_repair_finishes_and_retries_without_duplicate_rows(tmp_path, hosted_pdf_repair, text_already_stored):
    args = hosted_pdf_repair
    if text_already_stored:
        lake_tables.append_rows(tmp_path / 'body_text.parquet', engine=args['engine'], work=tmp_path / 'partial',
            catalog_root=args['catalog_root'], table=args['tables']['body_text'], keys=readings.PK, definition='partial-test')
    apply_reviewed_rows(**args, work=tmp_path / 'first')
    applied = json.loads((tmp_path / 'first/applied.json').read_text())
    assert applied['readings'] is not None
    assert (applied['body_text'] is None) == text_already_stored
    apply_reviewed_rows(**args, work=tmp_path / 'retry')
    assert not (tmp_path / 'retry/append').exists()
    manifest = tmp_path / 'reviewed-rows.json'
    review = json.loads(manifest.read_text())
    review['prior_text_sha256'] = 'f' * 64
    manifest.write_text(json.dumps(review))
    with pytest.raises(ValueError, match='differs from the reviewed PDF'):
        apply_reviewed_rows(**args, work=tmp_path / 'wrong-base')


@pytest.mark.parametrize(('field', 'companion_exists'), [('page_offsets', False), ('ocr_pages', True)])
def test_hosted_pdf_repair_rejects_wrong_retained_pages(tmp_path, hosted_pdf_repair, field, companion_exists):
    args = hosted_pdf_repair
    original = pq.read_table(tmp_path / 'body_text.parquet')
    row = original.to_pylist()[0]
    # Preserve the words, page counts and ordering while moving a boundary or an OCR page.
    if field == 'page_offsets':
        start = row[field][150]
        row[field][150] = row['text'].encode().index(b'\n', start) + 1
    else:
        pages = row[field]
        index = next(i for i, page in enumerate(pages[:-1]) if page + 1 < pages[i + 1])
        pages[index] += 1
    corrupted = tmp_path / 'wrong-pages.parquet'
    pq.write_table(pa.Table.from_pylist([row], schema=original.schema), corrupted)
    stage = dict(versions={'pdf_text': row['parser_version']}, body_text=corrupted, body_text_rows=1,
                 readings=tmp_path / 'readings.parquet', readings_rows=int(companion_exists))
    body_text.append(stage, engine=args['engine'], catalog_root=args['catalog_root'],
                     tables=args['tables'], work=tmp_path / 'retained')
    with pytest.raises(ValueError, match='page metadata'):
        apply_reviewed_rows(**args, work=tmp_path / 'first')
    assert not (tmp_path / 'first/append').exists()


@pytest.mark.parametrize('text_already_stored', [False, True])
def test_reviewed_v15_rows_install_and_retry_in_local_catalog(tmp_path, hosted_pdf_repair, text_already_stored):
    selection_path = body_text_publish.DEFAULT_SELECTION
    folder = selection_path.parent
    accepted = body_text_selection.load(selection_path,
        {parser: readings.current_version(parser) for parser in body_text_export.load_definition()['parsers']})
    for name in ('reviewed-docx-rows.json', 'docx-body-text.parquet', 'docx-readings.parquet'):
        copyfile(folder / name, tmp_path / name)
    args = dict(hosted_pdf_repair, accepted=accepted)
    if text_already_stored:
        lake_tables.append_rows(tmp_path / 'docx-body-text.parquet', engine=args['engine'],
            work=tmp_path / 'docx-text-first', catalog_root=args['catalog_root'], table=args['tables']['body_text'],
            keys=readings.PK, definition='docx-text-first')
    apply_reviewed_rows(**args, work=tmp_path / 'v15')
    applied = json.loads((tmp_path / 'v15/docx/applied.json').read_text())
    assert (applied['body_text'] is None) == text_already_stored
    assert applied['readings'] is not None
    assert (tmp_path / 'v15/applied.json').is_file()  # Existing reviewed PDF also installs.

    apply_reviewed_rows(**args, work=tmp_path / 'retry')
    assert not (tmp_path / 'retry/docx/append').exists()
    assert not (tmp_path / 'retry/append').exists()

    # Even a newly pinned Parquet file cannot replace a selected Word text.
    path = tmp_path / 'docx-body-text.parquet'
    table = pq.read_table(path)
    changed = table.to_pylist()
    changed[0].update(text='Changed reviewed text', text_sha256=sha256(b'Changed reviewed text').digest())
    pq.write_table(pa.Table.from_pylist(changed, schema=table.schema), path)
    manifest = tmp_path / 'reviewed-docx-rows.json'
    review = json.loads(manifest.read_text())
    review['files']['body_text'] = file_pin(path)
    manifest.write_text(json.dumps(review))
    with pytest.raises(ValueError, match='differs from the selected unpaginated text'):
        apply_reviewed_rows(**args, work=tmp_path / 'wrong-word')
    assert not (tmp_path / 'wrong-word').exists()


def test_reviewed_v16_installs_all_word_keys_and_reuses_v15_rows(tmp_path, hosted_pdf_repair):
    parent = body_text_publish.DEFAULT_SELECTION.parent.parent
    v15_folder = parent / 'body-text-selection-v15'
    v16_folder = parent / 'body-text-selection-v16'
    versions = {parser: readings.current_version(parser) for parser in body_text_export.load_definition()['parsers']}
    v15 = body_text_selection.load(v15_folder / 'selection.json.gz', versions)
    v16 = body_text_selection.load(v16_folder / 'selection.json.gz', versions)
    assert v15['versions'] == v16['versions']
    assert v15['excluded_bodies'] == v16['excluded_bodies']
    assert v16['overrides'][:len(v15['overrides'])] == v15['overrides']
    assert {r['parser'] for r in v16['overrides'][len(v15['overrides']):]} == {'docx_text', 'doc_text'}

    for name in ('reviewed-docx-rows.json', 'docx-body-text.parquet', 'docx-readings.parquet'):
        copyfile(v15_folder / name, tmp_path / name)
    apply_reviewed_rows(**dict(hosted_pdf_repair, accepted=v15), work=tmp_path / 'existing-v15')
    for name in ('reviewed-word-rows.json', 'word-body-text.parquet', 'word-readings.parquet'):
        copyfile(v16_folder / name, tmp_path / name)
    args = dict(hosted_pdf_repair, accepted=v16)
    apply_reviewed_rows(**args, work=tmp_path / 'v16')
    assert (tmp_path / 'v16/word/applied.json').is_file()
    apply_reviewed_rows(**args, work=tmp_path / 'retry-v16')
    assert not (tmp_path / 'retry-v16/word/append').exists()


def test_reviewed_v17_installs_only_the_seven_new_word_readings(tmp_path, hosted_pdf_repair):
    inputs = body_text_publish.DEFAULT_SELECTION.parent.parent
    versions = {name: readings.current_version(name) for name in body_text_export.load_definition()['parsers']}
    v16_dir, v17_dir = (inputs / f'body-text-selection-v{version}' for version in (16, 17))
    v16, v17 = (body_text_selection.load(folder / 'selection.json.gz', versions) for folder in (v16_dir, v17_dir))
    receipt = json.loads((v17_dir / 'source-qualification.json').read_text())
    assert v16['identity'] == receipt['predecessor_selection']
    assert v17['versions'] == v16['versions']
    assert v17['excluded_bodies'] == v16['excluded_bodies']
    assert v17['overrides'] == v16['overrides'] + receipt['additions']
    assert len(receipt['additions']) == 7
    for folder, accepted in ((v16_dir, v16), (v17_dir, v17)):
        for name in ('reviewed-word-rows.json', 'word-body-text.parquet', 'word-readings.parquet'):
            copyfile(folder / name, tmp_path / name)
        apply_reviewed_rows(**dict(hosted_pdf_repair, accepted=accepted), work=tmp_path / folder.name)
    final = tmp_path / v17_dir.name / 'word'
    for name in ('body_text', 'readings'):
        before = pq.read_table(v16_dir / f"word-{name.replace('_', '-')}.parquet")
        after = pq.read_table(v17_dir / f"word-{name.replace('_', '-')}.parquet")
        assert after.slice(0, len(before)).equals(before)
        added = {row['body_sha'].hex() for row in after.slice(len(before)).to_pylist()}
        assert added == {row['body_sha256'] for row in receipt['additions']}
    applied = json.loads((final / 'applied.json').read_text())
    for name in ('body_text', 'readings'):
        assert sum(data_file['rows'] for data_file in applied[name]['files']) == 7
    apply_reviewed_rows(**dict(hosted_pdf_repair, accepted=v17), work=tmp_path / 'v17-retry')
    assert not (tmp_path / 'v17-retry/word/append').exists()


def test_portable_incremental_pipeline_separates_sniff_table_and_exports_mixed_iceberg_versions(tmp_path):
    """Verifies end-to-end over real Iceberg tables:
    1. Sniff rows live in `sniff_readings` while `body_text` outcomes live in `body_text_readings`.
    2. Settled historical v12 rows (baseline + overrides + baseline error) are NOT re-extracted.
    3. Unsettled new bodies (`pdf` scan -> Tesseract 200 DPI, `html` CMS -> stripped CMS, `xml` -> XML)
       are extracted into `body_text` + `body_text_readings` under `portable_versions()`.
    4. `body_text_export.export` with `incremental_versions=portable_versions()` keeps overrides >
       baseline > incremental, refuses unreviewed displacement of baseline errors, and binds
       `BodyTextSSOT` directly to `detail.parquet` with zero handoff file.
    """
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    catalog_root = tmp_path / 'catalog'
    raw_root = tmp_path / 'raw'
    unreadable_root = tmp_path / 'unreadable'
    unreadable_root.mkdir()

    # Create three separate Iceberg tables: sniff_readings, body_text_readings, body_text
    sniff_tbl = {'namespace': ['test_ns'], 'name': 'readings_sniff'}
    bt_rd_tbl = {'namespace': ['test_ns'], 'name': 'body_text_readings'}
    bt_tbl = {'namespace': ['test_ns'], 'name': 'body_text'}

    body_text.create_readings_table(
        engine=engine, work=tmp_path / 'create-sniff', catalog_root=catalog_root,
        table=sniff_tbl, location=catalog_root / 'readings_sniff', create_namespace=True,
    )
    body_text.create_readings_table(
        engine=engine, work=tmp_path / 'create-bt-rd', catalog_root=catalog_root,
        table=bt_rd_tbl, location=catalog_root / 'body_text_readings',
    )
    body_text.create_table(
        engine=engine, work=tmp_path / 'create-bt', catalog_root=catalog_root,
        table=bt_tbl, location=catalog_root / 'body_text',
    )

    # Prepare raw bodies:
    # - hist_base: historical Apple Vision baseline PDF (settled, must NOT re-OCR)
    # - hist_override: historical PDF with an explicit repaired override (override must win)
    # - hist_err: historical PDF that failed at baseline (must stay settled & NOT be displaced)
    # - new_scan: newly captured scanned PDF -> OCR'd by Tesseract 5.5.4 bounded 200 DPI
    # - new_cms_html: newly captured committee CMS HTML with nav + retroactive 119th Congress banner
    # - new_xml: newly captured XML document
    cms_html = (
        b'<!DOCTYPE html><html><head><meta property="article:published_time" content="2019-03-26">'
        b'<link rel="canonical" href="https://budget.house.gov/news/2019/03/26/hearing"></head>'
        b'<body><nav class="site-nav">119th Congress Navigation Menu</nav>'
        b'<main><p>Chairman Yarmuth opening statement on the 2020 HHS budget hearing held March 26, 2019.</p></main>'
        b'<footer class="site-footer">Committee Footer Boilerplate</footer></body></html>'
    )
    bodies = {
        'hist_base': (b'%PDF-1.4 historical vision bytes', 'pdf'),
        'hist_override': (b'%PDF-1.4 historical override bytes', 'pdf'),
        'hist_err': (b'%PDF-1.4 historical corrupt bytes', 'pdf'),
        'new_scan': (_scan_pdf('Committee Hearing Witness Testimony 2026'), 'pdf'),
        'new_cms_html': (cms_html, 'html'),
        'new_xml': (b'<doc><p>Clean legislative XML summary.</p></doc>', 'xml'),
    }

    shas = {}
    cap_rows = []
    sniff_ver = readings.current_version('sniff')
    sniff_rows = []
    for idx, (name, (payload, fmt)) in enumerate(bodies.items()):
        bsha = sha256(payload).digest()
        shas[name] = bsha
        rel = Path(f'bodies/sha256/{bsha.hex()[:2]}/{bsha.hex()}')
        dest = raw_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        cap_rows.append(dict(
            receipt_key='receipts/documents/2026-11-19/r.jsonl.gz',
            receipt_line=idx + 1,
            capture_index=0,
            sha256=bsha,
            stored_suffix='',
            bytes=len(payload),
            stored_bytes=len(payload),
            stored_md5=md5(payload).digest(),
            retrieved_at=f'2026-11-19T00:00:0{idx}Z',
            mode='direct',
            url=f'https://docs.house.gov/{name}.{fmt}',
            requested_url=f'https://docs.house.gov/{name}.{fmt}',
            member_path=None,
            h_content_disposition=None,
            context_url=None,
            sniff_version=None,
            sniffed_format=None,
            intact=True, complete=True,
        ))
        sniff_rows.append(dict(
            body_hex=bsha.hex(), parser='sniff', parser_version=sniff_ver,
            status='completed', format=fmt, intact=True, error_type=None, text_bytes=None, text_head=None,
            fingerprint_hex=None, content_date=None, fields=[], named_meetings=[], links=[],
        ))

    captures_pq = tmp_path / 'captures.parquet'
    cap_schema = pa.schema([
        ('receipt_key', pa.string()), ('receipt_line', pa.int64()), ('capture_index', pa.int32()),
        ('sha256', pa.binary(32)), ('stored_suffix', pa.string()), ('bytes', pa.int64()),
        ('stored_bytes', pa.int64()), ('stored_md5', pa.binary(16)), ('retrieved_at', pa.string()),
        ('mode', pa.string()), ('url', pa.string()), ('requested_url', pa.string()),
        ('member_path', pa.string()), ('h_content_disposition', pa.string()), ('context_url', pa.string()),
        ('sniff_version', pa.string()), ('sniffed_format', pa.string()), ('intact', pa.bool_()), ('complete', pa.bool_()),
    ])
    pq.write_table(pa.Table.from_pylist(cap_rows, schema=cap_schema), captures_pq)

    # Populate sniff_readings Iceberg table (sniff rows ONLY)
    s_in = tmp_path / 'sniff_in'
    s_in.mkdir()
    run_job(
        tmp_path / 'sniff-stage', engine,
        inputs=[json_input(s_in, 'rows', sniff_rows, **readings._reading_fields())],
        steps=[],
        outputs=[parquet_output(tmp_path, 'sniff', f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', readings.PK)],
    )
    lake_tables.append_rows(
        tmp_path / 'sniff.parquet', engine=engine, work=tmp_path / 'append-sniff',
        catalog_root=catalog_root, table=sniff_tbl, keys=readings.PK, definition='test:sniff',
    )

    # Seed historical v12 baseline + override + baseline error into body_text & body_text_readings
    old_pdf_ver = '2980a4db41cbe1f559532557c5ad59f86691527c2569e8b3746c9d32c6f8fdfd'
    old_html_ver = 'f1cefe442182dc8e4c456359aebdb37e5c50db6b0abb669b303e05763feb94a3'
    old_xml_ver = '5a0768bcbaaaf7f67e29e2ff989689b62356579780f99e518d137f7b222c798c'
    repair_pdf_ver = '5d84e2bca02998e7b509ec12d2b5c17ef12d9da8a76c3e4b8e1f487b6f7c8f82'

    seed_texts = [
        dict(body_sha=shas['hist_base'], parser='pdf_text', parser_version=old_pdf_ver,
             text='Historical Apple Vision prose.', page_offsets=[0], ocr_pages=[1],
             text_sha256=sha256(b'Historical Apple Vision prose.').digest(), macos_build='25G5057c'),
        dict(body_sha=shas['hist_override'], parser='pdf_text', parser_version=old_pdf_ver,
             text='Old broken text.', page_offsets=[0], ocr_pages=[],
             text_sha256=sha256(b'Old broken text.').digest(), macos_build=None),
        dict(body_sha=shas['hist_override'], parser='pdf_text', parser_version=repair_pdf_ver,
             text='Qualified repaired PDF text.', page_offsets=[0], ocr_pages=[],
             text_sha256=sha256(b'Qualified repaired PDF text.').digest(), macos_build=None),
        # Also plant an unreviewed row at portable version for hist_err to prove baseline error blocks it!
        dict(body_sha=shas['hist_err'], parser='pdf_text', parser_version=PDF_TESSERACT_SELECTIVE_RECOVERY_VERSION,
             text='Unreviewed text on baseline error body.', page_offsets=[0], ocr_pages=[],
             text_sha256=sha256(b'Unreviewed text on baseline error body.').digest(), macos_build=None),
    ]
    seed_bt_pq = tmp_path / 'seed-bt.parquet'
    pq.write_table(
        pa.Table.from_pylist(sorted(seed_texts, key=lambda r: (r['body_sha'], r['parser'], r['parser_version'])),
                             schema=body_text._text_schema()),
        seed_bt_pq,
    )
    lake_tables.append_rows(
        seed_bt_pq, engine=engine, work=tmp_path / 'append-seed-bt',
        catalog_root=catalog_root, table=bt_tbl, keys=readings.PK, definition='test:seed-bt',
    )

    seed_rd = [
        dict(body_hex=shas['hist_base'].hex(), parser='pdf_text', parser_version=old_pdf_ver,
             status='completed', error_type=None, text_bytes=30, text_head='Historical',
             fingerprint_hex=None, content_date=None, fields=[], named_meetings=[], links=[]),
        dict(body_hex=shas['hist_override'].hex(), parser='pdf_text', parser_version=old_pdf_ver,
             status='completed', error_type=None, text_bytes=16, text_head='Old',
             fingerprint_hex=None, content_date=None, fields=[], named_meetings=[], links=[]),
        dict(body_hex=shas['hist_override'].hex(), parser='pdf_text', parser_version=repair_pdf_ver,
             status='completed', error_type=None, text_bytes=28, text_head='Qualified',
             fingerprint_hex=None, content_date=None, fields=[], named_meetings=[], links=[]),
        dict(body_hex=shas['hist_err'].hex(), parser='pdf_text', parser_version=old_pdf_ver,
             status='error', error_type='ExtractionError', text_bytes=None, text_head=None,
             fingerprint_hex=None, content_date=None, fields=[], named_meetings=[], links=[]),
    ]
    r_in = tmp_path / 'rd_in'
    r_in.mkdir()
    run_job(
        tmp_path / 'seed-rd-stage', engine,
        inputs=[json_input(r_in, 'rows', seed_rd, **readings._reading_fields())],
        steps=[],
        outputs=[parquet_output(tmp_path, 'seed_rd', f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', readings.PK)],
    )
    lake_tables.append_rows(
        tmp_path / 'seed_rd.parquet', engine=engine, work=tmp_path / 'append-seed-rd',
        catalog_root=catalog_root, table=bt_rd_tbl, keys=readings.PK, definition='test:seed-rd',
    )

    qual_md = tmp_path / 'qualification.md'
    qual_md.write_text('# Qualification fixture\n')
    sel_gz = tmp_path / 'selection.json.gz'
    import gzip
    sel_doc = {
        'version': 2,
        'baseline_versions': {
            'pdf_text': old_pdf_ver,
            'html_text': old_html_ver,
            'xml_text': old_xml_ver,
        },
        'qualification': {'path': 'qualification.md', 'sha256': sha256(qual_md.read_bytes()).hexdigest()},
        'overrides': [
            {
                'body_sha256': shas['hist_override'].hex(),
                'parser': 'pdf_text',
                'parser_version': repair_pdf_ver,
                'status': 'completed',
                'text_sha256': sha256(b'Qualified repaired PDF text.').hexdigest(),
            }
        ],
        'excluded_bodies': [],
    }
    sel_gz.write_bytes(gzip.compress(json.dumps(sel_doc).encode(), mtime=0))

    # Run incremental portable producer! Only new_scan, new_cms_html, new_xml should be planned & extracted.
    report = body_text.run(
        engine=engine,
        work=tmp_path / 'inc-run',
        captures=captures_pq,
        decided_at='2026-11-19T21:00:00Z',
        catalog_root=catalog_root,
        tables={'body_text': bt_tbl, 'readings': bt_rd_tbl},
        sniff_table=sniff_tbl,
        local_root=raw_root,
        execute=True,
        unreadable_store=BodyStore(LocalAdapter(unreadable_root)),
        selection=sel_gz,
        strategy=body_text.PORTABLE_STRATEGY,
        parser_workers=1,
    )
    assert report['status'] == 'completed'
    assert report['work_items'] == 3
    assert {r['parser']: r['n'] for r in report['by_parser']} == {'html_text': 1, 'pdf_text': 1, 'xml_text': 1}

    # Re-planning immediately must find 0 remaining work items!
    replan = body_text.run(
        engine=engine,
        work=tmp_path / 'inc-replan',
        captures=captures_pq,
        decided_at='2026-11-19T21:05:00Z',
        catalog_root=catalog_root,
        tables={'body_text': bt_tbl, 'readings': bt_rd_tbl},
        sniff_table=sniff_tbl,
        local_root=raw_root,
        execute=False,
        selection=sel_gz,
        strategy=body_text.PORTABLE_STRATEGY,
    )
    assert replan['work_items'] == 0

    # Export over the real Iceberg pins with incremental_versions=portable_versions()
    pins = lake_tables.resolve_tables(
        engine=engine, work=tmp_path / 'pins', catalog_root=catalog_root,
        tables={'body_text': bt_tbl, 'readings': bt_rd_tbl},
    )
    detail_pq = tmp_path / 'detail.parquet'
    ordered_names = ['hist_base', 'hist_override', 'hist_err', 'new_scan', 'new_cms_html', 'new_xml']
    pq.write_table(pa.table({
        'link_key': [f'k{i}'.encode() for i in range(len(ordered_names))],
        'saved_body': pa.array([shas[n] for n in ordered_names], pa.binary(32)),
        'filename': [f'{n}.doc' for n in ordered_names],
        'title': ordered_names,
        'format': ['pdf', 'pdf', 'pdf', 'pdf', 'html', 'xml'],
        'congress': [119] * len(ordered_names),
        'chambers': [['house']] * len(ordered_names),
        'committee_keys': [['hsbu00']] * len(ordered_names),
        'document_date': ['2026-11-19'] * len(ordered_names),
    }), detail_pq)

    export_dir = tmp_path / 'export'
    pointer = body_text_export.export(
        engine=engine,
        work=export_dir,
        body_text=pins['body_text'],
        readings_table=pins['readings'],
        detail=detail_pq,
        release_id='a' * 64,
        selection=sel_gz,
        incremental_versions=body_text.portable_versions(),
    )
    assert pointer['rows'] == 5  # hist_err excluded (baseline status='error' blocks unreviewed incremental text!)
    assert pointer['incremental_versions'] == body_text.portable_versions()
    assert pointer['coverage']['readings'] == {
        'html_text:completed': 1,
        'pdf_text:completed': 3,
        'pdf_text:error': 1,
        'xml_text:completed': 1,
    }

    # Verify BodyTextSSOT binds directly to detail.parquet with zero handoff file!
    ssot = BodyTextSSOT(export_dir, verify_file_sha256=True)
    docs = {d['filename']: d for d in ssot.iter_serenedb_documents(detail_pq)}
    assert docs['hist_base.doc']['text'] == 'Historical Apple Vision prose.'
    assert docs['hist_override.doc']['text'] == 'Qualified repaired PDF text.'
    assert docs['hist_err.doc']['text_status'] == 'missing' and docs['hist_err.doc']['text'] is None
    assert 'Committee Hearing Witness Testimony 2026' in docs['new_scan.doc']['text']
    assert 'Chairman Yarmuth opening statement' in docs['new_cms_html.doc']['text']
    assert '119th Congress' not in docs['new_cms_html.doc']['text']
    assert 'Committee Footer Boilerplate' not in docs['new_cms_html.doc']['text']
    assert docs['new_xml.doc']['text'] == 'Clean legislative XML summary.'


def test_upload_part_retries_transient_503_without_retrying_conditional_mutations(monkeypatch):
    monkeypatch.setattr(body_text_publish.time, 'sleep', lambda _: None)
    calls = []

    def upload_part(**kwargs):
        calls.append(('upload_part', kwargs['PartNumber']))
        if len(calls) < 3:
            raise ClientError(
                {'Error': {'Code': 'SlowDown', 'Message': 'Reduce request rate'},
                 'ResponseMetadata': {'HTTPStatusCode': 503}},
                'UploadPart',
            )
        return {'ETag': '"ok"'}

    def put_object(**kwargs):
        calls.append(('put_object', kwargs['Key']))
        raise ClientError(
            {'Error': {'Code': 'SlowDown', 'Message': '503'},
             'ResponseMetadata': {'HTTPStatusCode': 503}},
            'PutObject',
        )

    client = SimpleNamespace(upload_part=upload_part, put_object=put_object)
    body_text_publish.configure_upload_part_retries(client, max_attempts=4, base_delay=0.01)
    assert client.upload_part(PartNumber=7) == {'ETag': '"ok"'}
    assert calls == [('upload_part', 7), ('upload_part', 7), ('upload_part', 7)]
    with pytest.raises(ClientError):
        client.put_object(Key='derived/body_text/current.json')
    assert calls[-1] == ('put_object', 'derived/body_text/current.json')


def test_staged_body_text_promotion_and_verification(tmp_path):
    from test_body_text_export import Bucket

    class OptionalGetBucket(Bucket):
        def get_object(self, Bucket, Key):
            if Key not in self.objects:
                error = RuntimeError('not found')
                error.response = {'Error': {'Code': '404'}}
                raise error
            return super().get_object(Bucket=Bucket, Key=Key)

    bucket = OptionalGetBucket()
    r_old = 'a' * 64
    r_new = 'b' * 64
    old_parquet = b'PAR1-old-body-text-PAR1'
    old_sha = sha256(old_parquet).hexdigest()
    old_key = f'derived/body_text/{old_sha}.parquet'
    old_detail = {'sha256': '1' * 64, 'size': 100}
    old_ptr = {
        'version': 1, 'release_id': r_old, 'sha256': old_sha, 'bytes': len(old_parquet),
        'key': old_key, 'detail': old_detail,
    }
    bucket._store(old_key, old_parquet, md5(old_parquet).hexdigest())
    bucket._store('derived/body_text/current.json', json.dumps(old_ptr).encode(), 'etag-old')
    bucket._store('viewer-publications/manifest.json', json.dumps({'release_id': r_old}).encode(), 'm-old')

    new_parquet = b'PAR1-new-body-text-PAR1'
    new_sha = sha256(new_parquet).hexdigest()
    new_key = f'derived/body_text/{new_sha}.parquet'
    new_detail = {'sha256': '2' * 64, 'size': 200}
    new_ptr = {
        'version': 1, 'release_id': r_new, 'sha256': new_sha, 'bytes': len(new_parquet),
        'key': new_key, 'detail': new_detail,
    }
    bucket._store(new_key, new_parquet, md5(new_parquet).hexdigest())
    bucket._store(body_text_publish.STAGED_POINTER_KEY, json.dumps(new_ptr).encode(), 's-old-policy')
    with pytest.raises(ValueError, match='contact policy'):
        body_text_publish.promote_staged_body_text(bucket, bucket='archive', release_id=r_new)
    assert json.loads(bucket.objects['derived/body_text/current.json']['body']) == old_ptr
    new_ptr['contact_policy_sha256'] = body_text_export.POLICY_SHA256
    bucket._store(body_text_publish.STAGED_POINTER_KEY, json.dumps(new_ptr).encode(), 's-new')
    bucket._store(body_text_publish.STAGED_RELEASE_POINTER_KEY, json.dumps({'release_id': r_new}).encode(), 'sr-new')

    assert body_text_publish.resolve_target_release(bucket, bucket='archive', prefer_staged=True) == r_new
    assert body_text_publish.resolve_target_release(bucket, bucket='archive', prefer_staged=False) == r_old
    assert body_text_publish.resolve_target_release(bucket, bucket='archive', release_id=r_new) == r_new

    verified, _ = body_text_publish.verify_body_text_pointer(
        bucket, bucket='archive', release_id=r_new, detail_entry=new_detail,
        pointer_key=body_text_publish.STAGED_POINTER_KEY,
    )
    assert verified['key'] == new_key

    with pytest.raises(ValueError, match='names release'):
        body_text_publish.verify_body_text_pointer(
            bucket, bucket='archive', release_id=r_old, detail_entry=new_detail,
            pointer_key=body_text_publish.STAGED_POINTER_KEY,
        )
    with pytest.raises(ValueError, match='detail pin disagrees'):
        body_text_publish.verify_body_text_pointer(
            bucket, bucket='archive', release_id=r_new, detail_entry=old_detail,
            pointer_key=body_text_publish.STAGED_POINTER_KEY,
        )

    # Promoting updates current.json, retires old parquet, and removes staged.json.
    promoted = body_text_publish.promote_staged_body_text(
        bucket, bucket='archive', release_id=r_new, detail_entry=new_detail,
    )
    assert promoted['status'] == 'promoted' and promoted['retired'] == [old_key]
    assert json.loads(bucket.objects['derived/body_text/current.json']['body']) == new_ptr
    assert old_key not in bucket.objects
    assert new_key in bucket.objects
    assert body_text_publish.STAGED_POINTER_KEY not in bucket.objects

    # Repeat promotion is idempotent.
    again = body_text_publish.promote_staged_body_text(
        bucket, bucket='archive', release_id=r_new, detail_entry=new_detail,
    )
    assert again['status'] == 'already_current'


def test_apply_reviewed_rows_shares_initial_pins_and_always_verifies_body_text(tmp_path, hosted_pdf_repair):
    """`apply_reviewed_rows` shares `initial-pins` once yet always checks `body_text` custody directly."""
    selection_path = body_text_publish.DEFAULT_SELECTION
    folder = selection_path.parent
    accepted = body_text_selection.load(selection_path,
        {parser: readings.current_version(parser) for parser in body_text_export.load_definition()['parsers']})
    for name in ('reviewed-docx-rows.json', 'docx-body-text.parquet', 'docx-readings.parquet'):
        copyfile(folder / name, tmp_path / name)
    args = dict(hosted_pdf_repair, accepted=accepted)

    first_status = apply_reviewed_rows(**args, work=tmp_path / 'install')
    assert first_status == {'pdf': 'applied', 'word': 'applied'}

    verify_work = tmp_path / 'verify'
    verify_status = apply_reviewed_rows(**args, work=verify_work)
    assert verify_status == {'pdf': 'verified', 'word': 'verified'}
    # Shares one initial resolve_tables call across PDF and Word (no duplicate before/pins dirs).
    assert (verify_work / 'initial-pins/job.json').is_file()
    assert not (verify_work / 'before/pins').exists()
    assert not (verify_work / 'docx/before/pins').exists()
    # ALWAYS reads body_text directly for full hash & page-metadata verification.
    for read_job in (verify_work / 'before/read/job.json', verify_work / 'docx/before/read/job.json'):
        inputs = {inp['name'] for inp in json.loads(read_job.read_text())['inputs']}
        assert 'body_text' in inputs

    # Mutating prior_text_sha256 in reviewed-rows.json MUST still be rejected.
    manifest = tmp_path / 'reviewed-rows.json'
    review = json.loads(manifest.read_text())
    review['prior_text_sha256'] = 'f' * 64
    manifest.write_text(json.dumps(review))
    with pytest.raises(ValueError, match='differs from the reviewed PDF'):
        apply_reviewed_rows(**args, work=tmp_path / 'tampered')


def test_sync_and_publish_emits_durations_and_eliminates_duplicate_text_scans(tmp_path, monkeypatch):
    """End-to-end `sync_and_publish`: emits `durations_seconds` and eliminates duplicate/repeat text scans."""
    from contextlib import contextmanager
    from test_body_text_export import Bucket

    cat = tmp_path / 'cat'
    bt_tbl = {'namespace': ['ns'], 'name': 'body_text'}
    rd_tbl = {'namespace': ['ns'], 'name': 'body_text_readings'}
    cap_tbl = {'namespace': ['ns'], 'name': 'captures'}
    fn_tbl = {'namespace': ['ns'], 'name': 'filename_readings'}
    sniff_tbl = {'namespace': ['ns'], 'name': 'readings_sniff'}
    tables = {'body_text': bt_tbl, 'readings': rd_tbl}

    versions = body_text.current_versions()
    ov_ver = sha256(b'ov-ver').hexdigest()
    ov_body = sha256(b'ov-body').digest()
    ov_text = 'Qualified override text.'
    rel_id = 'a' * 64

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        for name, tbl, fn in (
            ('body_text', bt_tbl, body_text.create_table),
            ('rd', rd_tbl, body_text.create_readings_table),
            ('sniff', sniff_tbl, body_text.create_readings_table),
        ):
            fn(engine=engine, work=tmp_path / f'c-{name}', catalog_root=cat, table=tbl,
               location=cat / name, create_namespace=(name == 'body_text'))
        cap_schema = json.loads((body_text_publish.ROOT / 'model/lake/captures.schema.json').read_text())
        fn_schema = json.loads((body_text_publish.ROOT / 'model/lake/filename-readings.schema.json').read_text())
        lake_tables.create_table(engine=engine, work=tmp_path / 'c-cap', catalog_root=cat,
                                 table=cap_tbl, location=cat / 'captures', schema=cap_schema)
        lake_tables.create_table(engine=engine, work=tmp_path / 'c-fn', catalog_root=cat,
                                 table=fn_tbl, location=cat / 'filename_readings', schema=fn_schema)

        bt1 = tmp_path / 'bt1.parquet'
        pq.write_table(pa.Table.from_pylist([dict(
            body_sha=ov_body, parser='pdf_text', parser_version=ov_ver, text=ov_text,
            page_offsets=[0], ocr_pages=[], text_sha256=sha256(ov_text.encode()).digest(), macos_build=None,
        )], schema=body_text._text_schema()), bt1)
        pdir = tmp_path / 'rd1-in'
        pdir.mkdir()
        run_job(pdir / 'job', engine,
                inputs=[json_input(pdir, 'rows', [dict(
                    body_hex=ov_body.hex(), parser='pdf_text', parser_version=ov_ver,
                    status='completed', named_meetings=[], links=[], fields=[],
                )], **readings._reading_fields())],
                steps=[], outputs=[parquet_output(tmp_path, 'rd1',
                                                  f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', readings.PK)])
        lake_tables.append_rows(bt1, engine=engine, work=tmp_path / 'a-bt1', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt1')
        lake_tables.append_rows(tmp_path / 'rd1.parquet', engine=engine, work=tmp_path / 'a-rd1', catalog_root=cat,
                                table=rd_tbl, keys=readings.PK, definition='rd1')

    qual = tmp_path / 'qual.md'
    qual.write_text('qual')
    sel = tmp_path / 'selection.json'
    sel.write_text(json.dumps({
        'version': 2,
        'baseline_versions': {p: versions[p] for p in ('pdf_text', 'html_text', 'xml_text')},
        'qualification': {'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
        'overrides': [dict(body_sha256=ov_body.hex(), parser='pdf_text', parser_version=ov_ver,
                           status='completed', text_sha256=sha256(ov_text.encode()).hexdigest())],
        'excluded_bodies': [],
    }))
    daily_spec = tmp_path / 'daily.json'
    daily_spec.write_text(json.dumps({'tables': {
        'captures': cap_tbl, 'filename_readings': fn_tbl, 'readings': sniff_tbl,
    }}))
    publish_spec = tmp_path / 'publish.json'
    publish_spec.write_text(json.dumps({
        'bucket': body_text_export.load_definition()['bucket'],
        'public_origin': 'https://example.invalid',
    }))
    rel_dir = tmp_path / 'release'
    rel_dir.mkdir()
    detail_path = rel_dir / 'detail.parquet'
    pq.write_table(pa.table({'saved_body': pa.array([ov_body], pa.binary(32))}), detail_path)
    detail_pin = body_text_export.file_facts(detail_path)

    class OptionalBucket(Bucket):
        def get_object(self, Bucket, Key):
            if Key not in self.objects:
                error = RuntimeError('not found')
                error.response = {'Error': {'Code': '404'}}
                raise error
            return super().get_object(Bucket=Bucket, Key=Key)

        def get_paginator(self, _name):
            outer = self
            return SimpleNamespace(paginate=lambda Bucket, Prefix: [outer.list_objects_v2(Bucket=Bucket, Prefix=Prefix)])

    bucket = OptionalBucket()
    bucket._store('viewer-publications/manifest.json', json.dumps({'release_id': rel_id}).encode(), 'm1')
    bucket._store(f'viewer-publications/releases/{rel_id}/manifest.json', json.dumps({
        'release_id': rel_id,
        'files': [{'name': 'detail.parquet', 'sha256': detail_pin['sha256'], 'size': detail_pin['size']}],
    }).encode(), 'rm1')

    @contextmanager
    def local_runtime(_cfg):
        with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as eng:
            yield eng

    real_resolve = body_text_publish.resolve_tables
    real_run = body_text.run
    real_unchanged = body_text_selection.unchanged_partitions_since

    monkeypatch.setattr(body_text_publish, 'configure_read_retries', lambda c: c)
    monkeypatch.setattr(body_text_publish, 'configure_upload_part_retries', lambda c: c)
    monkeypatch.setattr(body_text_publish, 'publication_configuration',
                        lambda _cfg, bucket: ({}, None, None, None))
    monkeypatch.setattr(body_text_publish, 'resolve_tables',
                        lambda **kw: real_resolve(**{**kw, 'catalog_root': cat}))
    monkeypatch.setattr(body_text_publish, 'apply_reviewed_rows',
                        lambda **_kw: {'pdf': 'absent', 'word': 'absent'})
    # This test exercises a local Iceberg catalog while sync_and_publish enforces expected_bucket for s3://.
    monkeypatch.setattr(body_text_selection, 'unchanged_partitions_since',
                        lambda *a, **kw: real_unchanged(*a, **{**kw, 'expected_bucket': None}))
    monkeypatch.setattr(body_text, 'run',
                        lambda **kw: real_run(**{**kw, 'catalog_root': cat, 'local_root': tmp_path, 'origin': None}))

    # Run 1: No live pointer -> plan validates once, export skips duplicate 2nd scan!
    summary1 = body_text_publish.sync_and_publish(
        work=tmp_path / 'run1', engine_config='ignored', selection_path=sel,
        daily_spec_path=daily_spec, publish_spec_path=publish_spec,
        body_text_tables=tables, release_dir=rel_dir, release_id=rel_id,
        storage_factory=lambda **_kw: bucket, runtime_factory=local_runtime,
    )
    assert summary1['status'] == 'published'
    assert set(summary1['durations_seconds']) == {'apply_reviewed', 'plan', 'produce', 'export', 'upload', 'total'}
    assert all(isinstance(v, float) and v >= 0.0 for v in summary1['durations_seconds'].values())
    assert summary1['validation']['plan_skipped_text_scan'] is False
    assert summary1['validation']['export_skipped_text_scan'] is True
    assert 'export_text_scan_reasons' not in summary1['validation']

    # Run 2: Append an unrelated partition + new release_id -> BOTH plan and export skip invalid_selected_text!
    rel_id2 = 'b' * 64
    other_sha = sha256(b'other-body').digest()
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        bt2 = tmp_path / 'bt2.parquet'
        pq.write_table(pa.Table.from_pylist([dict(
            body_sha=other_sha, parser='pdf_text', parser_version=sha256(b'other-v').hexdigest(),
            text='Other.', page_offsets=[0], ocr_pages=[], text_sha256=sha256(b'Other.').digest(), macos_build=None,
        )], schema=body_text._text_schema()), bt2)
        lake_tables.append_rows(bt2, engine=engine, work=tmp_path / 'a-bt2', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt2')
    bucket._store('viewer-publications/manifest.json', json.dumps({'release_id': rel_id2}).encode(), 'm2')
    bucket._store(f'viewer-publications/releases/{rel_id2}/manifest.json', json.dumps({
        'release_id': rel_id2,
        'files': [{'name': 'detail.parquet', 'sha256': detail_pin['sha256'], 'size': detail_pin['size']}],
    }).encode(), 'rm2')

    summary2 = body_text_publish.sync_and_publish(
        work=tmp_path / 'run2', engine_config='ignored', selection_path=sel,
        daily_spec_path=daily_spec, publish_spec_path=publish_spec,
        body_text_tables=tables, release_dir=rel_dir, release_id=rel_id2,
        storage_factory=lambda **_kw: bucket, runtime_factory=local_runtime,
    )
    assert summary2['status'] == 'published'
    assert summary2['validation']['plan_skipped_text_scan'] is True
    assert summary2['validation']['export_skipped_text_scan'] is True
    assert 'export_text_scan_reasons' not in summary2['validation']
    assert json.loads((tmp_path / 'run2/summary.json').read_text())['durations_seconds'] == summary2['durations_seconds']

    # Partial return path also emits durations_seconds and validation cleanly.
    monkeypatch.setattr(body_text, 'run', lambda **_kw: {
        'status': 'partial', 'batches': [], 'pending_read_reasons': {},
        'timings': {'plan': 0.125, 'produce': 0.25},
        'validated_text': {'skipped_text_scan': True},
    })
    partial = body_text_publish.sync_and_publish(
        work=tmp_path / 'run-partial', engine_config='ignored', selection_path=sel,
        daily_spec_path=daily_spec, publish_spec_path=publish_spec,
        body_text_tables=tables, release_dir=rel_dir, release_id=rel_id2,
        storage_factory=lambda **_kw: bucket, runtime_factory=local_runtime,
    )
    assert partial['status'] == 'partial'
    assert partial['durations_seconds']['plan'] == 0.125
    assert partial['durations_seconds']['produce'] == 0.25
    assert partial['durations_seconds']['export'] is None
    assert partial['durations_seconds']['upload'] is None
    assert partial['validation']['plan_skipped_text_scan'] is True


@pytest.mark.parametrize('mode', ['cold_valid', 'cold_corrupt_warc', 'warm_warc_tamper', 'corrupt_live_pointer', 'no_overrides'])
def test_sync_and_publish_scopes_validation_proof_to_validated_partitions(tmp_path, monkeypatch, mode):
    """P0 regression tests: `plan()` never claims `warc` coverage or launders `S0->S1` `warc` tampers."""
    from contextlib import contextmanager
    from test_body_text_export import Bucket

    cat = tmp_path / 'cat'
    bt_tbl = {'namespace': ['ns'], 'name': 'body_text'}
    rd_tbl = {'namespace': ['ns'], 'name': 'body_text_readings'}
    cap_tbl = {'namespace': ['ns'], 'name': 'captures'}
    fn_tbl = {'namespace': ['ns'], 'name': 'filename_readings'}
    sniff_tbl = {'namespace': ['ns'], 'name': 'readings_sniff'}
    tables = {'body_text': bt_tbl, 'readings': rd_tbl}

    versions = body_text.current_versions()
    warc_base = readings.current_version('warc')
    pdf_ov_ver = sha256(b'pdf-ov-ver').hexdigest()
    warc_ov_ver = sha256(b'warc-ov-ver').hexdigest()
    pdf_body = sha256(b'pdf-ov-body').digest()
    warc_body = sha256(b'warc-ov-body').digest()
    pdf_text = 'Valid PDF override text.'
    warc_good_text = 'Valid WARC override text.'
    warc_bad_text = 'Tampered WARC text!'
    rel_id = 'c' * 64

    def write_rd_pq(name, rows):
        pdir = tmp_path / f'rd-{name}'
        pdir.mkdir()
        run_job(pdir / 'job', engine,
                inputs=[json_input(pdir, 'rows', rows, **readings._reading_fields())],
                steps=[], outputs=[parquet_output(tmp_path, f'rd-{name}',
                                                  f'SELECT {readings._LAKE_READING_COLUMNS} FROM rows', readings.PK)])
        return tmp_path / f'rd-{name}.parquet'

    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        for name, tbl, fn in (
            ('body_text', bt_tbl, body_text.create_table),
            ('rd', rd_tbl, body_text.create_readings_table),
            ('sniff', sniff_tbl, body_text.create_readings_table),
        ):
            fn(engine=engine, work=tmp_path / f'c-{name}', catalog_root=cat, table=tbl,
               location=cat / name, create_namespace=(name == 'body_text'))
        cap_schema = json.loads((body_text_publish.ROOT / 'model/lake/captures.schema.json').read_text())
        fn_schema = json.loads((body_text_publish.ROOT / 'model/lake/filename-readings.schema.json').read_text())
        lake_tables.create_table(engine=engine, work=tmp_path / 'c-cap', catalog_root=cat,
                                 table=cap_tbl, location=cat / 'captures', schema=cap_schema)
        lake_tables.create_table(engine=engine, work=tmp_path / 'c-fn', catalog_root=cat,
                                 table=fn_tbl, location=cat / 'filename_readings', schema=fn_schema)

        initial_warc_text = warc_bad_text if mode == 'cold_corrupt_warc' else warc_good_text
        bt_rows = [
            dict(body_sha=pdf_body, parser='pdf_text', parser_version=pdf_ov_ver, text=pdf_text,
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(pdf_text.encode()).digest(), macos_build=None),
            dict(body_sha=warc_body, parser='warc', parser_version=warc_ov_ver, text=initial_warc_text,
                 page_offsets=[0], ocr_pages=[], text_sha256=sha256(initial_warc_text.encode()).digest(), macos_build=None),
        ]
        bt1 = tmp_path / 'bt1.parquet'
        pq.write_table(pa.Table.from_pylist(bt_rows, schema=body_text._text_schema()), bt1)
        rd1 = write_rd_pq('1', [
            dict(body_hex=pdf_body.hex(), parser='pdf_text', parser_version=pdf_ov_ver,
                 status='completed', named_meetings=[], links=[], fields=[]),
            dict(body_hex=warc_body.hex(), parser='warc', parser_version=warc_ov_ver,
                 status='completed', named_meetings=[], links=[], fields=[]),
        ])
        lake_tables.append_rows(bt1, engine=engine, work=tmp_path / 'a-bt1', catalog_root=cat,
                                table=bt_tbl, keys=readings.PK, definition='bt1')
        lake_tables.append_rows(rd1, engine=engine, work=tmp_path / 'a-rd1', catalog_root=cat,
                                table=rd_tbl, keys=readings.PK, definition='rd1')
        s0_pin = lake_tables.resolve_tables(engine=engine, work=tmp_path / 'p0', catalog_root=cat,
                                            tables={'bt': bt_tbl})['bt']

        if mode == 'warm_warc_tamper':
            # Write a conflicting/tampered row in the warc override partition AFTER S0 (simulating S0->S1 tamper).
            bt_tamper = tmp_path / 'bt-tamper.parquet'
            pq.write_table(pa.Table.from_pylist([dict(
                body_sha=sha256(b'extra-warc').digest(), parser='warc', parser_version=warc_ov_ver,
                text=warc_bad_text, page_offsets=[0], ocr_pages=[],
                text_sha256=sha256(warc_bad_text.encode()).digest(), macos_build=None,
            )], schema=body_text._text_schema()), bt_tamper)
            lake_tables.append_rows(bt_tamper, engine=engine, work=tmp_path / 'a-bt-tamper', catalog_root=cat,
                                    table=bt_tbl, keys=readings.PK, definition='bt-tamper')

    qual = tmp_path / 'qual.md'
    qual.write_text('qual')
    overrides = [] if mode == 'no_overrides' else [
        dict(body_sha256=pdf_body.hex(), parser='pdf_text', parser_version=pdf_ov_ver,
             status='completed', text_sha256=sha256(pdf_text.encode()).hexdigest()),
        dict(body_sha256=warc_body.hex(), parser='warc', parser_version=warc_ov_ver,
             status='completed', text_sha256=sha256(warc_good_text.encode()).hexdigest()),
    ]
    sel = tmp_path / 'selection.json'
    sel.write_text(json.dumps({
        'version': 2,
        'baseline_versions': {
            'pdf_text': versions['pdf_text'],
            'html_text': versions['html_text'],
            'xml_text': versions['xml_text'],
            'warc': warc_base,
        },
        'qualification': {'path': 'qual.md', 'sha256': sha256(b'qual').hexdigest()},
        'overrides': overrides,
        'excluded_bodies': [],
    }))
    daily_spec = tmp_path / 'daily.json'
    daily_spec.write_text(json.dumps({'tables': {
        'captures': cap_tbl, 'filename_readings': fn_tbl, 'readings': sniff_tbl,
    }}))
    publish_spec = tmp_path / 'publish.json'
    publish_spec.write_text(json.dumps({
        'bucket': body_text_export.load_definition()['bucket'],
        'public_origin': 'https://example.invalid',
    }))
    rel_dir = tmp_path / 'release'
    rel_dir.mkdir()
    detail_path = rel_dir / 'detail.parquet'
    pq.write_table(pa.table({'saved_body': pa.array([pdf_body, warc_body], pa.binary(32))}), detail_path)
    detail_pin = body_text_export.file_facts(detail_path)

    class OptionalBucket(Bucket):
        def get_object(self, Bucket, Key):
            if Key not in self.objects:
                error = RuntimeError('not found')
                error.response = {'Error': {'Code': '404'}}
                raise error
            return super().get_object(Bucket=Bucket, Key=Key)

        def get_paginator(self, _name):
            outer = self
            return SimpleNamespace(paginate=lambda Bucket, Prefix: [outer.list_objects_v2(Bucket=Bucket, Prefix=Prefix)])

    bucket = OptionalBucket()
    bucket._store('viewer-publications/manifest.json', json.dumps({'release_id': rel_id}).encode(), 'm1')
    bucket._store(f'viewer-publications/releases/{rel_id}/manifest.json', json.dumps({
        'release_id': rel_id,
        'files': [{'name': 'detail.parquet', 'sha256': detail_pin['sha256'], 'size': detail_pin['size']}],
    }).encode(), 'rm1')

    if mode == 'warm_warc_tamper':
        # Seed a valid live pointer at S0 covering both pdf_text and warc.
        sel_sha = body_text_selection.load(sel, {
            p: readings.current_version(p) for p in body_text_export.load_definition()['parsers']
        })['identity']['sha256']
        bucket._store('derived/body_text/current.json', json.dumps({
            'version': 1, 'release_id': '0' * 64, 'body_text': s0_pin,
            'selection': {'sha256': sel_sha},
            'parser_versions': {
                'pdf_text': versions['pdf_text'], 'html_text': versions['html_text'],
                'xml_text': versions['xml_text'], 'warc': warc_base,
            },
        }).encode(), 'bt0')
    elif mode == 'corrupt_live_pointer':
        # Truthy non-dict selection must NOT raise AttributeError; falls back cleanly.
        bucket._store('derived/body_text/current.json', json.dumps({
            'version': 1, 'selection': 'corrupt-non-dict',
        }).encode(), 'bt-bad')

    @contextmanager
    def local_runtime(_cfg):
        with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as eng:
            yield eng

    real_resolve = body_text_publish.resolve_tables
    real_run = body_text.run
    real_unchanged = body_text_selection.unchanged_partitions_since
    monkeypatch.setattr(body_text_publish, 'configure_read_retries', lambda c: c)
    monkeypatch.setattr(body_text_publish, 'configure_upload_part_retries', lambda c: c)
    monkeypatch.setattr(body_text_publish, 'publication_configuration',
                        lambda _cfg, bucket: ({}, None, None, None))
    monkeypatch.setattr(body_text_publish, 'resolve_tables',
                        lambda **kw: real_resolve(**{**kw, 'catalog_root': cat}))
    monkeypatch.setattr(body_text_publish, 'apply_reviewed_rows',
                        lambda **_kw: {'pdf': 'absent', 'word': 'absent'})
    # This test exercises a local Iceberg catalog while sync_and_publish enforces expected_bucket for s3://.
    monkeypatch.setattr(body_text_selection, 'unchanged_partitions_since',
                        lambda *a, **kw: real_unchanged(*a, **{**kw, 'expected_bucket': None}))
    monkeypatch.setattr(body_text, 'run',
                        lambda **kw: real_run(**{**kw, 'catalog_root': cat, 'local_root': tmp_path, 'origin': None}))

    work = tmp_path / 'run'
    if mode == 'cold_corrupt_warc':
        with pytest.raises(ValueError, match='invalid_selected_text'):
            body_text_publish.sync_and_publish(
                work=work, engine_config='ignored', selection_path=sel,
                daily_spec_path=daily_spec, publish_spec_path=publish_spec,
                body_text_tables=tables, release_dir=rel_dir, release_id=rel_id,
                storage_factory=lambda **_kw: bucket, runtime_factory=local_runtime,
            )
        return

    summary = body_text_publish.sync_and_publish(
        work=work, engine_config='ignored', selection_path=sel,
        daily_spec_path=daily_spec, publish_spec_path=publish_spec,
        body_text_tables=tables, release_dir=rel_dir, release_id=rel_id,
        storage_factory=lambda **_kw: bucket, runtime_factory=local_runtime,
    )
    assert summary['status'] == 'published'
    if mode == 'no_overrides':
        assert summary['validation']['plan_skipped_text_scan'] is None
        assert summary['validation']['export_skipped_text_scan'] is None
        return

    export_q = next(q['sql'] for q in json.loads((work / 'export/job/job.json').read_text())['queries']
                    if q['name'] == 'invalid_selected_text')
    plan_queries = {q['name']: q['sql'] for q in json.loads((work / 'produce/plan/job.json').read_text())['queries']}
    if mode in ('cold_valid', 'corrupt_live_pointer'):
        # Plan validated pdf_text (never warc); export MUST validate ONLY warc (never re-scan pdf_text)!
        assert pdf_ov_ver in plan_queries['invalid_selected_text']
        assert warc_ov_ver not in plan_queries['invalid_selected_text']
        assert warc_ov_ver in export_q
        assert pdf_ov_ver not in export_q
        assert summary['validation']['plan_skipped_text_scan'] is False
        assert summary['validation']['export_skipped_text_scan'] is False
    elif mode == 'warm_warc_tamper':
        # S0->S1 changed ONLY warc partition; plan skipped pdf_text (not claiming warc),
        # and export MUST re-check warc (without re-scanning pdf_text)!
        assert 'invalid_selected_text' not in plan_queries
        assert warc_ov_ver in export_q
        assert pdf_ov_ver not in export_q
        assert summary['validation']['plan_skipped_text_scan'] is True
        assert summary['validation']['export_skipped_text_scan'] is False
        assert summary['validation']['export_text_scan_reasons'] == ['guarded_partition_changed']


def test_live_text_proof_rejects_boolean_version():
    """`_live_text_proof` rejects `version: True` (Python bool == int) as a non-int pointer version."""
    sel_sha = 'a' * 64
    accepted = {
        'identity': {'sha256': sel_sha},
        'versions': {'pdf_text': 'v1'},
        'overrides': [{'parser': 'pdf_text', 'parser_version': 'ov1'}],
    }
    pin = {'metadata_location': 's3://b/m.json', 'table_uuid': 'u', 'schema_id': 0, 'snapshot': 1}
    base_ptr = {
        'version': 1, 'body_text': pin, 'selection': {'sha256': sel_sha}, 'parser_versions': {'pdf_text': 'v1'},
    }
    assert body_text_publish._live_text_proof(base_ptr, accepted, sel_sha) is not None
    assert body_text_publish._live_text_proof({**base_ptr, 'version': True}, accepted, sel_sha) is None
    # `_export_is_current` rejects boolean schema_id / non-dict selection rather than equating False == 0 or raising.
    detail_pin = {'sha256': 'b' * 64, 'size': 1}
    assert body_text_publish._export_is_current(
        None, bucket='b',
        current_pointer={
            'contact_policy_sha256': body_text_export.POLICY_SHA256,
            'release_id': 'c' * 64, 'detail': detail_pin,
            'body_text': {**pin, 'schema_id': False},
            'selection': {'sha256': sel_sha}, 'incremental_versions': {},
            'key': 'k', 'bytes': 1,
        },
        release_id='c' * 64, detail_pin=detail_pin, body_text_pin=pin,
        selection_sha256=sel_sha, incremental_versions={},
    ) is False
    assert body_text_publish._export_is_current(
        None, bucket='b',
        current_pointer={
            'contact_policy_sha256': body_text_export.POLICY_SHA256,
            'release_id': 'c' * 64, 'detail': detail_pin, 'body_text': pin,
            'selection': 'corrupt-non-dict', 'incremental_versions': {},
            'key': 'k', 'bytes': 1,
        },
        release_id='c' * 64, detail_pin=detail_pin, body_text_pin=pin,
        selection_sha256=sel_sha, incremental_versions={},
    ) is False


def test_a_night_of_scans_commits_in_parts_and_small_pages_in_one():
    """December 27 brought 38 scanned hearings, 206 MB together, and a time limit lost them all."""
    from congress_api.lake import body_text
    pages = [dict(parser='html_text', stored_bytes=6_000, decoded_bytes=6_000)] * 340
    scans = [dict(parser='pdf_text', stored_bytes=5_400_000, decoded_bytes=5_400_000)] * 38
    sizes = [len(b) for b in body_text.batches(iter(pages + scans),
                                               max_cache_bytes=body_text_publish.BODY_TEXT_BATCH_BYTES)]
    assert sum(sizes) == 378 and len(sizes) == 4
    assert sizes[0] >= 340 and max(sizes[1:]) <= 12

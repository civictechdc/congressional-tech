"""The title step (model/sql/titles.sql) keeps every rule the model applied before stage 1 of the title design,
in one place, and names the candidate that won (title_source)."""
import json
import os
from pathlib import Path

import pytest
from docspec_client.client import NativeDatasets
from congress_api.retention.provenance import json_input, list_of, run_job, struct

ROOT = Path(__file__).parents[3]


def test_titles_keep_each_rule_and_name_the_winning_candidate(tmp_path):
    def doc(component, own=None, own_source='page_title', link=None, mods=None, filename='file.pdf', package_id=None):
        return dict(doc_key='doc:' + component, component=component, filename=filename, own_title=own,
                    own_title_source=own if own is None else own_source, link_title=link, mods_title=mods, package_id=package_id)
    docs = [doc('own', own='Hearing on Rural Lands', link='Committee link', mods='MODS fallback ignored'),
            doc('heading', own='Opening Statement of Chairman Smith', own_source='page_heading'),
            doc('label_then_link', own='Testimony', link='Statement of Dr. Lee'),
            doc('label_witness', own='Biography'),
            doc('label_named_file', own='Prepared Statement'),
            doc('label_no_file', own='Testimony', filename=''),
            doc('mods_only', mods='IMPLEMENTATION OF THE FARM BILL'),
            doc('mods_strip_dash', mods='- CLEAN ENERGY DEPLOYMENT'),
            doc('report', package_id='CRPT-119hrpt1'),
            doc('report_link', package_id='CRPT-119hrpt1', link='Publisher link title'),
            doc('conflicting', package_id='CRPT-119hrpt2'),
            doc('hearing', package_id='CHRG-119hhrg1'),
            doc('official'), doc('formats'), doc('both'), doc('edition'), doc('rendition_label'),
            doc('copy'), doc('copy_label', link='Witness Testimony'),
            doc('page_text_then_mods', mods='NOMINATION TO THE AMTRAK BOARD'),
            doc('page_text_then_link', own='x' * 4097, link='Statement of the Chairman'),
            doc('page_text_only', own='é' * 2049),                               # 4,098 bytes in 2,049 characters
            doc('longest_title', own='y' * 4096, link='Not reached'),
            doc('corrected', own='Hearing as listed')]
    def saved(component, source_id, body, rank, fmt='pdf'):
        return dict(component=component, source_id=source_id, body_sha=body * 64, format=fmt, saved_rank=rank)
    # ct-h8dr: the first other-format file's page title, else the link text of another copy of the saved bytes, in
    # saved-file order; text on a link to other bytes of the same format titles nothing.
    files = [saved('official', 'house', '1', 1), saved('official', 'site', '1', 2), saved('official', 'mirror', '1', 3),
             saved('formats', 'pdf', '3', 1), saved('formats', 'html', '4', 2, 'html'),
             saved('both', 'chrg', '5', 1), saved('both', 'transcript', '5', 2), saved('both', 'htm', '6', 3, 'html'),
             saved('edition', 'new', '7', 1), saved('edition', 'old', '8', 2),
             saved('rendition_label', 'r1', '9', 1), saved('rendition_label', 'r2', 'a', 2, 'html'), saved('rendition_label', 'r3', 'b', 3, 'xml'),
             saved('page_text_then_mods', 'print', 'c', 1), saved('page_text_then_mods', 'speech', 'd', 2, 'html')]
    readings = dict(site=(None, 'Mr. Steve Mathison'), mirror=(None, 'Mathison testimony'), html=('H.R. 5376', None),
                    transcript=(None, 'GPO_FINAL_5.19.21.pdf (10.25 MB)'), htm=('- HEARING ON PENDING NOMINATIONS', None),
                    old=(None, 'An earlier edition'), r2=('Testimony', None), r3=('Named only by a later file', None),
                    speech=('Yet striking the right balance ' * 700, None))
    annotations = [dict(source_id=s, reading_title=r, reading_source=None if r is None else 'page_title', listing_title=l)
                   for s, (r, l) in readings.items()]
    rules = json.loads((ROOT / 'model/registries/title-rules.json').read_text())
    report_readings = [dict(title=title, fields=[dict(field='package_id', value=pid)]) for pid, title in [
        ('CRPT-119hrpt1', 'Report on public lands'), ('CRPT-119hrpt1', 'Report on public lands'),
        ('CRPT-119hrpt2', 'First report'), ('CRPT-119hrpt2', 'Different report'),
        ('CHRG-119hhrg1', 'Hearing titles come from the hearing package'),
    ]]
    inputs = [
        json_input(tmp_path, 'report_readings', report_readings, title='Utf8', fields=list_of(struct(field='Utf8', value='Utf8'))),
        json_input(tmp_path, 'unrelated_mods_errata', [], record_sha_hex='Utf8'),
        json_input(tmp_path, 'base_normalized', docs, doc_key='Utf8', component='Utf8', filename='Utf8', own_title='Utf8',
                   own_title_source='Utf8', link_title='Utf8', mods_title='Utf8', package_id='Utf8'),
        json_input(tmp_path, 'saved_files', files, component='Utf8', source_id='Utf8', body_sha='Utf8', format='Utf8', saved_rank='Int64'),
        json_input(tmp_path, 'source_annotations', annotations, source_id='Utf8', reading_title='Utf8', reading_source='Utf8', listing_title='Utf8'),
        json_input(tmp_path, 'recovered_copy_fills', [dict(component='copy', title='Recovered copy title'), dict(component='copy_label', title='Biography')],
                   component='Utf8', title='Utf8'),
        json_input(tmp_path, 'document_witness_keys', [dict(component='label_witness', witness_name='Hon. Jane Doe'),
                   dict(component='own', witness_name='Hon. Jane Doe'), dict(component='copy_label', witness_name='Ms. Ada Park')],
                   component='Utf8', witness_name='Utf8'),
        json_input(tmp_path, 'document_link_keys', [dict(component='corrected', link_key='a' * 16)], component='Utf8', link_key='Utf8'),
        json_input(tmp_path, 'title_overrides', [dict(link_key='a' * 16, title='Hearing on Rural Lands, Part 2',
                   replaces='Hearing as listed', evidence='planted')], link_key='Utf8', title='Utf8', replaces='Utf8', evidence='Utf8'),
        json_input(tmp_path, 'title_rules', [dict(id=r['id'], kind=r['kind'], pattern=r['pattern']) for r in rules],
                   id='Utf8', kind='Utf8', pattern='Utf8')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs,
        steps=[dict(name='selected_readings', sql="""SELECT sha256(title) AS body_sha,
                    'gpo_mods' AS parser, 'completed' AS status, title, fields FROM report_readings""", materialize=True),
               dict(name='gpo_mods_fields', sql=(ROOT / 'model/sql/gpo-mods-fields.sql').read_text(), materialize=True),
               dict(name='titles', sql=(ROOT / 'model/sql/titles.sql').read_text(), materialize=True)], outputs=[],
        queries=[dict(name='titles', sql='SELECT doc_key,title,title_source FROM titles ORDER BY doc_key')])
    got = {row['doc_key'][4:]: (row['title'], row['title_source']) for row in result['titles']}
    assert got == {
        'own': ('Hearing on Rural Lands', 'page_title'),                       # a named title ignores the witness
        'heading': ('Opening Statement of Chairman Smith', 'page_heading'),
        'label_then_link': ('Statement of Dr. Lee', 'link_text'),             # ct-ccsi: a label alone names nothing
        'label_witness': ('Biography - Hon. Jane Doe', 'label_witness'),      # the recovery copy lacked bare "biography"
        'label_no_file': ('Testimony', 'page_title'),                         # kept only with no filename to show
        'report': ('Report on public lands', 'mods_title'),
        'report_link': ('Publisher link title', 'link_text'),
        'mods_only': ('IMPLEMENTATION OF THE FARM BILL', 'mods_title'),
        'mods_strip_dash': ('CLEAN ENERGY DEPLOYMENT', 'mods_title'),
        'official': ('Mr. Steve Mathison', 'copy_link_text'),
        'formats': ('H.R. 5376', 'other_format_page_title'),
        'both': ('HEARING ON PENDING NOMINATIONS', 'other_format_page_title'),
        'copy': ('Recovered copy title', 'recovered_copy'),
        'copy_label': ('Witness Testimony - Ms. Ada Park', 'label_witness'),  # the first label takes the name
        'page_text_then_mods': ('NOMINATION TO THE AMTRAK BOARD', 'mods_title'),  # a speech in <title> names nothing
        'page_text_then_link': ('Statement of the Chairman', 'link_text'),
        'longest_title': ('y' * 4096, 'page_title'),
        'corrected': ('Hearing on Rural Lands, Part 2', 'correction')}
    # label_named_file: the filename shows instead. edition: other bytes of one format title nothing.
    # page_text_only: text over 4,096 bytes with no other candidate leaves the filename to show.
    # rendition_label: the first other-format title is a label, so the later file's title is not read.


def test_a_title_correction_names_its_key_title_replaced_title_and_evidence():
    from viewer_publication.archive_model import _validate_title_overrides
    good = dict(link_key='a' * 16, title='Hearing on Rural Lands', replaces='Hearing as listed', evidence='review 2026-11-11')
    _validate_title_overrides([good, dict(good, link_key='b' * 16, replaces=None)])
    for bad in ([good, good], [dict(good, link_key='A' * 16)], [dict(good, title=' padded')], [dict(good, evidence='')],
                [{k: v for k, v in good.items() if k != 'replaces'}]):
        with pytest.raises(ValueError, match='title override'):
            _validate_title_overrides(bad)


def test_reviewed_document_titles_preserve_the_listing_and_identify_the_source():
    from viewer_publication.archive_model import _validate_title_overrides

    rows = json.loads((ROOT / 'model/registries/title-overrides.json').read_text())
    _validate_title_overrides(rows)
    by_key = {r['link_key']: r for r in rows}
    # Different files can carry the same publisher label. These two covers are distinct editions.
    for key, year in [('e5f095c6023ec191', '2015'), ('1166ee8b97d67fb8', '2016')]:
        row = by_key[key]
        assert row['title'] == f'Public Buildings Reform & Savings Act of {year}'
        assert 'additional information' in row['replaces'].lower()
        assert key in row['evidence'] and 'page 1' in row['evidence']
    for key, original_id, correct_id in [
        ('42cbfcef6963c839', '115-527', '114-527, Part 1'),
        ('bb696454788eb0e3', '114-543', '114-548'),
    ]:
        assert original_id in by_key[key]['replaces']
        assert correct_id in by_key[key]['title']
    assert by_key['a4d1beefd8406088']['title'] == 'Markup of 8 bills'
    assert by_key['a4828ade2bb9e39c']['title'] == 'Recorded vote - Garamendi amendment'
    assert by_key['cb28354fad9fa06e']['title'] == 'Opening Remarks for Clay Higgins (R-LA)'
    sorensen = by_key['c58502640d34117e']
    assert sorensen['title'] == 'Written Testimony - Rep. Eric Sorensen'
    assert 'Sorenson' in sorensen['evidence'] and 'S001225' in sorensen['evidence']
    assert by_key['f03a2e4ae859fc3c']['title'] == 'Written Testimony - Rep. Anna Paulina Luna'
    # The chairman's statement and this witness's original name label already identify their files.
    assert '2054f5236d2a6801' not in by_key and 'e23e1d4d0e7a74aa' not in by_key

"""Tests for viewer_publication.prior_source_coverage (c3p-ffq0)."""
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from archive_job_fixture import spicy_input
from congress_api.lake import filenames
from docspec_client.client import NativeDatasets
from viewer_publication.archive_model import prepare_model_inputs
from viewer_publication.archive_model_profile import current_parser_versions
from viewer_publication.prior_source_coverage import require_prior_appearance_sources
from viewer_publication.release_gate import PRIOR_WITNESSES, ledger_inputs


def _old(key, source, *, event=None, package=None):
    return dict(
        witness_key=str(key) * 16,
        person_key='a' * 16,
        source=source,
        event_id=event,
        package_id=package,
        record_sha=bytes([key]) * 32,
        source_locator=f'item[{key}]',
    )


def _current(key, source, **fields):
    return dict(
        record_sha=bytes([key]).hex() * 32,
        source=source,
        appearances=[dict(name='Test', source_locator='new')],
        **fields,
    )


def test_prior_appearance_sources_use_pinned_versions_before_generation(tmp_path):
    """A shared fetch filter can miss a whole released source even when the producer is complete."""
    prior = [
        _old(1, 'house_xml', event=41),
        _old(2, 'mods', event=41, package='A'),
        _old(3, 'house_xml', event=42),
        _old(4, 'mods', package='B'),
        _old(5, 'mods', package='C'),
        _old(6, 'senate_page', event=43),
        _old(7, 'mods', package=''),
        _old(8, 'mods'),
    ]
    ledger = tmp_path / 'prior'
    ledger_inputs(ledger)
    pq.write_table(pa.Table.from_pylist(prior, schema=PRIOR_WITNESSES), ledger / 'prior_witnesses.parquet')
    versions = current_parser_versions(['meeting_records', 'appearance_records'])
    candidates = [
        _current(1, 'house_xml', event_id=41, parser_version='old'),
        _current(2, 'mods', package_id='A', status='error'),
        _current(11, 'congress_gov', event_id=41),
        _current(12, 'mods', event_id=41, package_id='other'),
        _current(13, 'mods', package_id=''),
        _current(8, 'mods'),
        _current(9, 'house_xml', event_id=42),
        _current(10, 'mods', package_id='B'),
        _current(5, 'mods', package_id='C') | {'appearances': []},
    ]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        blank = ledger / 'prior_links.parquet'
        prepared = prepare_model_inputs(
            captures=blank,
            readings=blank,
            filename_readings=blank,
            parser_versions=versions,
            catalog_version=filenames.current_version(),
            engine=engine,
            scratch=tmp_path / 'scratch',
            meeting_records=[],
            appearance_records=candidates,
            spicy_regs=spicy_input(),
            prior_links=blank,
            base_retired=ledger / 'base_retired.parquet',
        )
        with pytest.raises(ValueError, match=r'4 prior witness keys.*missing_sources.parquet'):
            require_prior_appearance_sources(prepared, engine=engine)
    missing = pq.read_table(prepared['evidence'] / 'prior-appearance-sources/missing_sources.parquet')
    assert missing.to_pylist() == [
        {**prior[i], 'record_sha': prior[i]['record_sha'].hex()} for i in (0, 1, 4, 6)
    ]


def test_prior_appearance_sources_passes_when_covered_empty_or_no_entities(tmp_path):
    ledger = tmp_path / 'prior'
    ledger_inputs(ledger)
    blank = ledger / 'prior_links.parquet'
    versions = current_parser_versions(['meeting_records', 'appearance_records'])
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        no_entities = prepare_model_inputs(
            captures=blank,
            readings=blank,
            filename_readings=blank,
            parser_versions={k: v for k, v in versions.items() if k in ('sniff', 'html', 'xml', 'json')},
            catalog_version=filenames.current_version(),
            engine=engine,
            scratch=tmp_path / 'no-entities',
        )
        assert require_prior_appearance_sources(no_entities, engine=engine) is None

        empty_prior = prepare_model_inputs(
            captures=blank,
            readings=blank,
            filename_readings=blank,
            parser_versions=versions,
            catalog_version=filenames.current_version(),
            engine=engine,
            scratch=tmp_path / 'empty-prior',
            meeting_records=[],
            appearance_records=[],
            spicy_regs=spicy_input(),
            prior_links=blank,
            base_retired=ledger / 'base_retired.parquet',
        )
        assert require_prior_appearance_sources(empty_prior, engine=engine) is None

        pq.write_table(
            pa.Table.from_pylist([_old(1, 'house_xml', event=41), _old(2, 'mods', package='P1')], schema=PRIOR_WITNESSES),
            ledger / 'prior_witnesses.parquet',
        )
        covered = prepare_model_inputs(
            captures=blank,
            readings=blank,
            filename_readings=blank,
            parser_versions=versions,
            catalog_version=filenames.current_version(),
            engine=engine,
            scratch=tmp_path / 'covered',
            meeting_records=[],
            appearance_records=[_current(1, 'house_xml', event_id=41), _current(9, 'mods', package_id='P1')],
            spicy_regs=spicy_input(),
            prior_links=blank,
            base_retired=ledger / 'base_retired.parquet',
        )
        assert require_prior_appearance_sources(covered, engine=engine) is None


def test_prior_appearance_sources_prefers_selected_appearance_records_raw(tmp_path):
    """When W1-D provides selected_appearance_records_raw, ignore overrides and selected_appearance_records."""
    ledger = tmp_path / 'prior'
    ledger_inputs(ledger)
    pq.write_table(
        pa.Table.from_pylist([_old(1, 'house_xml', event=41)], schema=PRIOR_WITNESSES),
        ledger / 'prior_witnesses.parquet',
    )
    blank = ledger / 'prior_links.parquet'
    versions = current_parser_versions(['meeting_records', 'appearance_records'])
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        prepared = prepare_model_inputs(
            captures=blank,
            readings=blank,
            filename_readings=blank,
            parser_versions=versions,
            catalog_version=filenames.current_version(),
            engine=engine,
            scratch=tmp_path / 'raw-covered',
            meeting_records=[],
            appearance_records=[_current(1, 'house_xml', event_id=41)],
            spicy_regs=spicy_input(),
            prior_links=blank,
            base_retired=ledger / 'base_retired.parquet',
        )
        raw_prelude = []
        for step in prepared['prelude']:
            if step['name'] == 'selected_appearance_records':
                raw_prelude.append(dict(step, name='selected_appearance_records_raw'))
                # If preflight reads selected_appearance_records instead of _raw, it will fail on missing table.
                raw_prelude.append(dict(
                    name='selected_appearance_records',
                    sql='SELECT r.* FROM selected_appearance_records_raw r LEFT ANTI JOIN appearance_overrides o ON o.record_sha_hex = r.record_sha_hex',
                    materialize=True,
                ))
            else:
                raw_prelude.append(step)
        assert require_prior_appearance_sources(dict(prepared, prelude=raw_prelude), engine=engine) is None

        missing_prepared = prepare_model_inputs(
            captures=blank,
            readings=blank,
            filename_readings=blank,
            parser_versions=versions,
            catalog_version=filenames.current_version(),
            engine=engine,
            scratch=tmp_path / 'raw-missing',
            meeting_records=[],
            appearance_records=[_current(9, 'house_xml', event_id=99)],
            spicy_regs=spicy_input(),
            prior_links=blank,
            base_retired=ledger / 'base_retired.parquet',
        )
        missing_prelude = []
        for step in missing_prepared['prelude']:
            if step['name'] == 'selected_appearance_records':
                missing_prelude.append(dict(step, name='selected_appearance_records_raw'))
                missing_prelude.append(dict(
                    name='selected_appearance_records',
                    sql='SELECT r.* FROM selected_appearance_records_raw r LEFT ANTI JOIN appearance_overrides o ON o.record_sha_hex = r.record_sha_hex',
                    materialize=True,
                ))
            else:
                missing_prelude.append(step)
        with pytest.raises(ValueError, match=r'1 prior witness keys.*missing_sources.parquet'):
            require_prior_appearance_sources(dict(missing_prepared, prelude=missing_prelude), engine=engine)

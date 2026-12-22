"""Verify memory retention boundaries, lifetime releases, and narrow projections."""
import json
import os
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from docspec_client.client import NativeDatasets


def test_diagnostic_relations_materialized_to_release_upstream():
    from viewer_publication.archive_reviews import _steps as review_steps
    from viewer_publication.archive_provenance import _steps as provenance_steps
    from viewer_publication.archive_model import ROOT

    r_steps = {s['name']: s for s in review_steps(['document-link-key-conflicts'], ROOT)}
    assert r_steps['document_link_key_conflicts'].get('materialize') is True, (
        "document_link_key_conflicts must be materialized so initial_document_link_keys can release"
    )

    p_steps = {s['name']: s for s in provenance_steps(['recovery-diagnostics', 'recovery-attachment-diagnostics'], ROOT)}
    assert p_steps['recovery_diagnostics'].get('materialize') is True, (
        "recovery_diagnostics must be materialized so recovery_candidates can release"
    )
    assert p_steps['recovery_attachment_diagnostics'].get('materialize') is True, (
        "recovery_attachment_diagnostics must be materialized so model_recovery_rows can release"
    )


def test_source_annotation_addresses_single_union_no_hash_join():
    sql = (Path(__file__).parents[3] / 'model/sql/source-annotations-addresses.sql').read_text()
    assert 'JOIN' not in sql, (
        "source-annotations-addresses.sql must avoid CTE self-joins to prevent duplicate 5.8 GB inlined aggregates"
    )
    assert sql.count('UNION SELECT') == 2, (
        "source-annotations-addresses.sql must use a single 3-way UNION"
    )
    assert 'capture_source_contexts' in sql, (
        "source-annotations-addresses.sql must read narrow capture_source_contexts"
    )


def test_page_facts_excludes_links_and_link_inputs_read_selected_rows():
    from viewer_publication.archive_model import evidence_steps
    from viewer_publication.archive_model_lifetimes import sql_dependencies

    root = Path(__file__).parents[3] / 'model/sql'
    sql = (root / 'pinned-readings.sql').read_text()
    assert 'EXCLUDE(links)' in sql, "pinned-readings.sql must exclude links column"
    assert sql_dependencies(sql) == {'selected_readings'}

    # Ordinary links and dedicated feed links both originate in the accepted
    # selection. Neither route may read through pinned_readings, which drops links.
    assert sql_dependencies((root / 'link-inputs.sql').read_text()) == {
        'page_contexts', 'selected_readings', 'house_floor_feed_readings',
    }
    assert sql_dependencies((root / 'house-floor-feed-readings.sql').read_text()) == {'selected_readings'}
    steps = {step['name']: step for step in evidence_steps()}
    assert steps['house_floor_feed_readings']['materialize'] is True, (
        "the feed body exclusion and link union must reuse retained feed rows"
    )


def test_capture_source_contexts_is_strictly_narrow():
    from viewer_publication.archive_model import source_steps
    steps = {step['name']: step for step in source_steps()}
    assert 'capture_source_contexts' in steps, "capture_source_contexts must be present in source_steps"
    assert steps['capture_source_contexts']['materialize'] is True

    sql = (Path(__file__).parents[3] / 'model/sql/capture-source-contexts.sql').read_text()
    for omitted in ['requested_url', 'filename', 'source_url', 'fidelity', 'media_type']:
        assert omitted not in sql, f"capture-source-contexts.sql must not project heavy column {omitted}"
    for required in ['source_id', 'context_url', 'member_path', 'outcome', 'body_sha']:
        assert required in sql, f"capture-source-contexts.sql must project required column {required}"


def test_dead_tables_released_early(tmp_path):
    from archive_job_fixture import real_model_spec
    from viewer_publication.archive_model_job import execute, validate_spec
    value, _digest, _html = real_model_spec(tmp_path)
    result = execute(validate_spec(value, base=tmp_path))
    assert result['status'] == 'built'
    job = json.loads((tmp_path / 'model/job.json').read_text())

    # Check release_after for dead tables
    releases = {}
    for st in job['steps']:
        for rel in st.get('release_after', []):
            releases[rel] = st['name']

    assert releases.get('good_fetches') in ('good_fetch_contexts', 'source_addresses'), (
        "good_fetches must be released by good_fetch_contexts or source_addresses around step 40"
    )
    assert releases.get('resolved_links') == 'resolved_link_targets', (
        "resolved_links must be released by resolved_link_targets"
    )
    assert releases.get('house_floor_feed_readings') == 'link_inputs', (
        "retained feed rows must release after link expansion, before URL resolution"
    )
    assert releases.get('initial_document_link_keys') == 'duplicate_component_edges', (
        "initial_document_link_keys must be released by duplicate_component_edges"
    )
    assert releases.get('recovery_candidates') == 'recovery_diagnostics', (
        "recovery_candidates must be released by recovery_diagnostics"
    )
    assert releases.get('model_recovery_rows') == 'recovery_attachment_diagnostics', (
        "model_recovery_rows must be released by recovery_attachment_diagnostics"
    )
    assert releases.get('pinned_readings') == 'page_facts', (
        "pinned_readings must release after page_facts, never pinned by final completeness queries"
    )


def test_pinned_readings_releases_at_page_facts_when_include_entities_enabled(tmp_path):
    """PR #379 regression guard: entity_profile_completeness reads narrow xml_page_readings so
    pinned_readings still releases at page_facts even with include_entities=True."""
    from archive_job_fixture import _Capture, _Submitted, real_model_spec, spicy_input
    from congress_api.lake import appearance_records, meeting_records
    from viewer_publication.archive_model import build_prepared_release, prepare_model_inputs

    spec, _digest, _html = real_model_spec(tmp_path)
    captured_job = tmp_path / 'submitted-job.json'
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        prepared = prepare_model_inputs(
            captures=spec['captures']['path'],
            readings=spec['readings']['path'],
            filename_readings=spec['filename_readings']['path'],
            parser_versions=dict(
                spec['parser_versions'],
                meeting_records=meeting_records.current_versions(),
                appearance_records=appearance_records.current_versions(),
            ),
            catalog_version=spec['catalog_version'],
            engine=engine,
            scratch=tmp_path / 'prepared',
            meeting_records=[],
            appearance_records=[],
            spicy_regs=spicy_input(),
            include_entities=True,
        )
        with pytest.raises(_Submitted):
            build_prepared_release(prepared, engine=_Capture(engine, captured_job), output=tmp_path / 'release')

    job = json.loads(captured_job.read_text())
    releases = {rel: st['name'] for st in job['steps'] for rel in st.get('release_after', [])}
    assert any(q['name'] == 'entity_profile_completeness' for q in job['queries'])
    assert releases.get('pinned_readings') == 'page_facts', (
        f"pinned_readings must release at page_facts under include_entities=True; got {releases.get('pinned_readings')!r}"
    )
    assert any(st['name'] == 'xml_page_readings' and st.get('materialize') is True for st in job['steps'])

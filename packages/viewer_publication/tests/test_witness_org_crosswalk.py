"""Deterministic witness_organizations -> organizations.anchor -> SpicyEntities org_id crosswalk tests (ss-szz0)."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.retention.provenance import json_input, run_job
from docspec_client.client import NativeDatasets
from viewer_publication.archive_model import (
    ORG_SPICYENTITIES_ID_FIELDS,
    ROOT,
    org_entity_inputs,
    prepare_model_inputs,
)
from viewer_publication.org_crosswalk import (
    CROSSWALK_SQL_PATH,
    build_witness_org_crosswalk,
    parse_org_anchor,
)


@pytest.mark.parametrize(
    ('anchor', 'has_conflict', 'expected'),
    [
        ('fr_agency:174', False, ('federal_register_agency', '174')),
        ('wikidata:Q11250', False, ('wikidata_org', 'Q11250')),
        ('refspec_target:urn:ref:opm-ehri-agency-subelement:AG00', False, ('opm_subelement', 'AG00')),
        ('refspec_target:urn:ref:federal-hierarchy-org:100001', False, ('federal_hierarchy_org', '100001')),
        ('bag:deadbeef12345678', False, (None, None)),
        ('decision:dec-1', False, (None, None)),
        ('witness:w-1', False, (None, None)),
        ('fr_agency:174', True, (None, None)),
        ('wikidata:Q11250', True, (None, None)),
        ('fr_agency:   ', False, (None, None)),
        (None, False, (None, None)),
    ],
)
def test_parse_org_anchor(anchor, has_conflict, expected):
    assert parse_org_anchor(anchor, has_conflict=has_conflict) == expected


def _fixture_tables():
    organizations = [
        dict(org_id='org-fr-active', display_name='Department of Energy', anchor='fr_agency:174', has_conflict=False),
        dict(org_id='org-fr-dissolved', display_name='Office of Thrift Supervision', anchor='fr_agency:452', has_conflict=False),
        dict(org_id='org-fr-prefer-active', display_name='Department of Homeland Security', anchor='fr_agency:500', has_conflict=False),
        dict(org_id='org-wd-match', display_name='Brookings Institution', anchor='wikidata:Q11250', has_conflict=False),
        dict(org_id='org-wd-unseen', display_name='Future Org', anchor='wikidata:Q9999999', has_conflict=False),
        dict(org_id='org-wd-ambig', display_name='Colliding Org', anchor='wikidata:Q8888888', has_conflict=False),
        dict(org_id='org-wd-old-ambig', display_name='Colliding Historical Org', anchor='wikidata:Q7777777', has_conflict=False),
        dict(org_id='org-opm', display_name='USDA Subelement', anchor='refspec_target:urn:ref:opm-ehri-agency-subelement:AG00', has_conflict=False),
        dict(org_id='org-fh', display_name='FH Agency', anchor='refspec_target:urn:ref:federal-hierarchy-org:100001', has_conflict=False),
        dict(org_id='org-bag', display_name='Local Civic Group', anchor='bag:0123456789abcdef', has_conflict=False),
        dict(org_id='org-conflict', display_name='Conflicted Agency', anchor='fr_agency:174', has_conflict=True),
        # Blind-review P1-1 / P1-2 / P2 regression rows:
        dict(org_id='org-fr-blank', display_name='Blank FR Agency', anchor='fr_agency:   ', has_conflict=False),
        dict(org_id='org-fr-wildcard', display_name='Wildcard Trap', anchor='frXagency:174', has_conflict=False),
        dict(org_id='org-null-conflict', display_name='Null Conflict Agency', anchor='fr_agency:174', has_conflict=None),
    ]
    witness_organizations = [
        dict(witness_key=f'w-{i}', field='organization', org_id=o['org_id'], method='exact', score=1.0, evidence='test')
        for i, o in enumerate(organizations, 1)
    ]
    se_identifiers = [
        dict(entity_kind='organization', org_id='se-doe', source_system='federal_register_agency', source_identifier='174', valid_through=None),
        # Non-organization row with same identifier must be ignored
        dict(entity_kind='person', org_id='se-person-noise', source_system='federal_register_agency', source_identifier='174', valid_through=None),
        # A dissolved agency with one historical ID still matches.
        dict(entity_kind='organization', org_id='se-ots', source_system='federal_register_agency', source_identifier='452', valid_through=dt.date(2011, 7, 21)),
        dict(entity_kind='organization', org_id='se-ots', source_system='federal_register_agency', source_identifier='452', valid_through=dt.date(2010, 7, 21)),
        # Active + historical rows for same agency -> active row wins deterministically
        dict(entity_kind='organization', org_id='se-dhs-active', source_system='federal_register_agency', source_identifier='500', valid_through=None),
        dict(entity_kind='organization', org_id='se-dhs-active', source_system='federal_register_agency', source_identifier='500', valid_through=None),
        dict(entity_kind='organization', org_id='se-dhs-old', source_system='federal_register_agency', source_identifier='500', valid_through=dt.date(2003, 3, 1)),
        # Wikidata exact match
        dict(entity_kind='organization', org_id='se-brookings', source_system='wikidata_org', source_identifier='Q11250', valid_through=None),
        # Two active orgs sharing one QID -> mandatory abstention (ambiguous_spicyentities)
        dict(entity_kind='organization', org_id='se-ambig-1', source_system='wikidata_org', source_identifier='Q8888888', valid_through=None),
        dict(entity_kind='organization', org_id='se-ambig-2', source_system='wikidata_org', source_identifier='Q8888888', valid_through=None),
        # Two distinct historical IDs with no active ID are also ambiguous.
        dict(entity_kind='organization', org_id='se-old-1', source_system='wikidata_org', source_identifier='Q7777777', valid_through=dt.date(2001, 1, 1)),
        dict(entity_kind='organization', org_id='se-old-2', source_system='wikidata_org', source_identifier='Q7777777', valid_through=dt.date(2002, 1, 1)),
        # RefSpec OPM & Federal Hierarchy exact matches
        dict(entity_kind='organization', org_id='se-opm-ag00', source_system='opm_subelement', source_identifier='AG00', valid_through=None),
        dict(entity_kind='organization', org_id='se-fh-100001', source_system='federal_hierarchy_org', source_identifier='100001', valid_through=None),
    ]
    return organizations, witness_organizations, se_identifiers


EXPECTED_BY_ORG = {
    'org-fr-active': ('federal_register_agency', '174', 'se-doe', 'matched_spicyentities'),
    'org-fr-dissolved': ('federal_register_agency', '452', 'se-ots', 'matched_spicyentities'),
    'org-fr-prefer-active': ('federal_register_agency', '500', 'se-dhs-active', 'matched_spicyentities'),
    'org-wd-match': ('wikidata_org', 'Q11250', 'se-brookings', 'matched_spicyentities'),
    'org-wd-unseen': ('wikidata_org', 'Q9999999', None, 'anchor_only'),
    'org-wd-ambig': ('wikidata_org', 'Q8888888', None, 'ambiguous_spicyentities'),
    'org-wd-old-ambig': ('wikidata_org', 'Q7777777', None, 'ambiguous_spicyentities'),
    'org-opm': ('opm_subelement', 'AG00', 'se-opm-ag00', 'matched_spicyentities'),
    'org-fh': ('federal_hierarchy_org', '100001', 'se-fh-100001', 'matched_spicyentities'),
    'org-bag': (None, None, None, 'unanchored'),
    'org-conflict': (None, None, None, 'unanchored'),
    'org-fr-blank': (None, None, None, 'unanchored'),
    'org-fr-wildcard': (None, None, None, 'unanchored'),
    'org-null-conflict': ('federal_register_agency', '174', 'se-doe', 'matched_spicyentities'),
}


def test_witness_organization_crosswalk_sql_matches_datafusion_and_duckdb(tmp_path):
    """Verify model/sql/witness-organization-crosswalk.sql produces identical deterministic
    results under both CT's DataFusion engine (docspec) and standalone DuckDB helper."""
    organizations, witness_organizations, se_identifiers = _fixture_tables()

    orgs_pq = tmp_path / 'organizations.parquet'
    wo_pq = tmp_path / 'witness_organizations.parquet'
    se_pq = tmp_path / 'entity_identifiers.parquet'
    out_pq = tmp_path / 'witness_organization_crosswalk.parquet'

    pq.write_table(pa.Table.from_pylist(organizations), orgs_pq)
    pq.write_table(pa.Table.from_pylist(witness_organizations), wo_pq)
    pq.write_table(
        pa.Table.from_pylist(
            se_identifiers,
            schema=pa.schema([
                ('entity_kind', pa.string()),
                ('org_id', pa.string()),
                ('source_system', pa.string()),
                ('source_identifier', pa.string()),
                ('valid_through', pa.date32()),
            ]),
        ),
        se_pq,
    )

    # 1. Run via standalone DuckDB helper (with SpicyEntities identifiers)
    duck_summary = build_witness_org_crosswalk(
        organizations_parquet=orgs_pq,
        witness_organizations_parquet=wo_pq,
        spicyentities_identifiers_parquet=se_pq,
        output_parquet=out_pq,
    )
    assert duck_summary['totals']['total_rows'] == len(witness_organizations)
    assert duck_summary['totals']['anchored_rows'] == 10
    assert duck_summary['totals']['matched_se_rows'] == 7
    assert duck_summary['totals']['matched_se_orgs'] == 6
    assert duck_summary['totals']['ambiguous_rows'] == 2

    duck_rows = {
        r['org_id']: (r['anchor_system'], r['anchor_identifier'], r['spicyentities_org_id'], r['crosswalk_status'])
        for r in pq.read_table(out_pq).to_pylist()
    }
    assert duck_rows == EXPECTED_BY_ORG

    # 2. Run via standalone DuckDB helper without SpicyEntities identifiers (standalone mode)
    standalone_pq = tmp_path / 'standalone_crosswalk.parquet'
    standalone = build_witness_org_crosswalk(
        organizations_parquet=orgs_pq,
        witness_organizations_parquet=wo_pq,
        spicyentities_identifiers_parquet=None,
        output_parquet=standalone_pq,
    )
    assert standalone['totals']['total_rows'] == len(witness_organizations)
    assert standalone['totals']['anchored_rows'] == 10
    assert standalone['totals']['matched_se_rows'] == 0
    assert standalone['totals']['ambiguous_rows'] == 0
    standalone_rows = {r['org_id']: r for r in pq.read_table(standalone_pq).to_pylist()}
    assert standalone_rows['org-fr-active']['crosswalk_status'] == 'anchor_only'
    assert standalone_rows['org-fr-active']['anchor_system'] == 'federal_register_agency'
    assert standalone_rows['org-fr-active']['anchor_identifier'] == '174'
    assert standalone_rows['org-conflict']['crosswalk_status'] == 'unanchored'
    assert standalone_rows['org-bag']['crosswalk_status'] == 'unanchored'
    assert standalone_rows['org-fr-blank']['crosswalk_status'] == 'unanchored'
    assert standalone_rows['org-fr-blank']['anchor_system'] is None
    assert standalone_rows['org-fr-wildcard']['crosswalk_status'] == 'unanchored'
    assert standalone_rows['org-fr-wildcard']['anchor_system'] is None
    assert standalone_rows['org-null-conflict']['crosswalk_status'] == 'anchor_only'

    # 3. Run the exact same SQL inside CT's DataFusion docspec engine
    df_work = tmp_path / 'df_work'
    df_work.mkdir()
    sql = CROSSWALK_SQL_PATH.read_text(encoding='utf-8')
    assert CROSSWALK_SQL_PATH == ROOT / 'model/sql/witness-organization-crosswalk.sql'
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        res = run_job(
            df_work,
            engine,
            inputs=[
                dict(name='organizations', kind='parquet', path=str(orgs_pq)),
                dict(name='witness_organizations', kind='parquet', path=str(wo_pq)),
                dict(name='spicyentities_entity_identifiers', kind='parquet', path=str(se_pq)),
            ],
            steps=[dict(name='witness_organization_crosswalk', sql=sql, materialize=True)],
            outputs=[],
            queries=[dict(name='cw', sql='SELECT * FROM witness_organization_crosswalk ORDER BY witness_key')],
        )
    df_rows = {
        r['org_id']: (r['anchor_system'], r['anchor_identifier'], r['spicyentities_org_id'], r['crosswalk_status'])
        for r in res['cw']
    }
    assert df_rows == EXPECTED_BY_ORG

    # 4. DataFusion standalone mode (empty typed spicyentities_entity_identifiers via ORG_SPICYENTITIES_ID_FIELDS)
    df_empty_work = tmp_path / 'df_empty_work'
    df_empty_work.mkdir()
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        res_empty = run_job(
            df_empty_work,
            engine,
            inputs=[
                dict(name='organizations', kind='parquet', path=str(orgs_pq)),
                dict(name='witness_organizations', kind='parquet', path=str(wo_pq)),
                json_input(df_empty_work, 'spicyentities_entity_identifiers', [], **ORG_SPICYENTITIES_ID_FIELDS),
            ],
            steps=[dict(name='witness_organization_crosswalk', sql=sql, materialize=True)],
            outputs=[],
            queries=[dict(name='cw', sql='SELECT * FROM witness_organization_crosswalk ORDER BY witness_key')],
        )
    assert len(res_empty['cw']) == len(witness_organizations)
    assert sum(1 for r in res_empty['cw'] if r['crosswalk_status'] == 'anchor_only') == 10
    assert sum(1 for r in res_empty['cw'] if r['crosswalk_status'] == 'unanchored') == 4


def test_spicyentities_identifiers_validation_fails_closed(tmp_path):
    """Blind-review P1-3: missing spicyentities_identifiers path raises FileNotFoundError,
    and passing spicyentities_identifiers without include_org_entities=True raises ValueError."""
    missing = tmp_path / 'does_not_exist.parquet'
    with pytest.raises(FileNotFoundError, match='Missing spicyentities_identifiers file'):
        org_entity_inputs(tmp_path / 'work', spicyentities_identifiers=missing)

    with pytest.raises(ValueError, match='spicyentities_identifiers require include_org_entities=True'):
        prepare_model_inputs(
            captures=tmp_path / 'c.parquet',
            readings=tmp_path / 'r.parquet',
            filename_readings=tmp_path / 'f.parquet',
            parser_versions={},
            catalog_version='v1',
            engine=None,
            scratch=tmp_path / 'sc',
            include_entities=True,
            include_org_entities=False,
            spicyentities_identifiers=missing,
        )


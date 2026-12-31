"""Offline ODCS v3.2.0 DataContract export, RefSpec URN binding, Parquet parity, and drift gate tests."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timezone
import json
import re
from pathlib import Path
import shutil
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from viewer_publication import archive_odcs
from viewer_publication.archive_model_profile import _definition_hashes
from viewer_publication.archive_schema import build_schema

ROOT = Path(__file__).resolve().parents[3]


def test_committed_contracts_match_exported_contracts_and_pass_check_drift():
    errors = archive_odcs.check_drift()
    assert errors == [], errors
    assert archive_odcs.main(['--check']) == 0


def test_all_35_archive_tables_exported_deterministically():
    schema = build_schema()
    expected_tables = [f['name'].removesuffix('.parquet') for f in schema['files']]
    assert len(expected_tables) == 35

    first = archive_odcs.export_odcs_contracts()
    second = archive_odcs.export_odcs_contracts()
    assert first == second

    bundle = first['bundle_contract']
    assert bundle['apiVersion'] == 'v3.2.0'
    assert bundle['kind'] == 'DataContract'
    assert bundle['id'] == 'urn:congressional-tech:archive:release'
    assert [obj['name'] for obj in bundle['schema']] == expected_tables
    assert set(first['table_contracts']) == set(expected_tables)

    by_name = {obj['name']: obj for obj in bundle['schema']}
    for table in schema['files']:
        tname = table['name'].removesuffix('.parquet')
        obj = by_name[tname]
        physical = archive_odcs.physical_properties(obj)
        assert [p['name'] for p in physical] == [c['name'] for c in table['columns']]
        for prop, col in zip(physical, table['columns'], strict=True):
            assert prop['required'] is (not col['nullable']), f'{tname}.{col["name"]}'
        keys = sorted(
            (p for p in obj['properties'] if p.get('primaryKey')),
            key=lambda p: p['primaryKeyPosition'],
        )
        assert [p['name'] for p in keys] == table['identity']['fields'], tname
        assert all(p['required'] for p in keys)
        if tname == 'list':
            assert [(p['name'], p['primaryKeyPosition']) for p in keys] == [('list_row', 1)]
            assert 'list_row' not in archive_odcs.odcs_object_to_arrow_schema(obj, pa).names
            assert first['table_contracts']['list']['schema'] == [obj]


def test_canonical_refspec_and_spicycongress_urn_bindings():
    exported = archive_odcs.export_odcs_contracts()
    urn_bindings = exported['urn_bindings']
    concepts = urn_bindings['concepts']

    expected_concepts = {
        'urn:ddk:legislative:concept:bill-id',
        'urn:ddk:legislative:concept:bioguide-id',
        'urn:ddk:legislative:concept:committee-code',
        'urn:ddk:legislative:concept:event-id',
        'urn:ddk:gpo:concept:package-id',
        'urn:ddk:legislative:concept:roll-call-id',
        'urn:ddk:fec:concept:candidate-id',
        'urn:congressional-tech:concept:org-id',
        'urn:congressional-tech:concept:person-key',
        'urn:refspec:agency-registry:anchor',
        'urn:congressional-tech:concept:link-key',
        'urn:ddk:legislative:concept:witness-key',
        'urn:congressional-tech:concept:video-key',
        'urn:congressional-tech:concept:nomination-id',
        'urn:congressional-tech:concept:measure-key',
    }
    assert expected_concepts <= set(concepts)

    def _bound(urn: str) -> set[tuple[str, str]]:
        return {(b['table'], b['path']) for b in concepts[urn]['bindings']}

    assert ('bills', 'bill_id') in _bound('urn:ddk:legislative:concept:bill-id')
    assert ('bill_actions', 'bill_id') in _bound('urn:ddk:legislative:concept:bill-id')
    assert ('roll_call_votes', 'bill_id') in _bound('urn:ddk:legislative:concept:bill-id')
    assert ('members', 'bioguide_id') in _bound('urn:ddk:legislative:concept:bioguide-id')
    assert ('witnesses', 'matched_bioguide_id') in _bound('urn:ddk:legislative:concept:bioguide-id')
    assert ('committees', 'system_code') in _bound('urn:ddk:legislative:concept:committee-code')
    assert ('meetings', 'committees[].system_code') in _bound('urn:ddk:legislative:concept:committee-code')
    assert ('meetings', 'event_id') in _bound('urn:ddk:legislative:concept:event-id')
    assert ('list', 'meeting_keys[]') in _bound('urn:ddk:legislative:concept:event-id')
    assert ('detail', 'package_id') in _bound('urn:ddk:gpo:concept:package-id')
    assert ('people', 'person_key') in _bound('urn:congressional-tech:concept:person-key')
    assert ('witnesses', 'person_key') in _bound('urn:congressional-tech:concept:person-key')
    assert ('organizations', 'org_id') in _bound('urn:congressional-tech:concept:org-id')
    assert ('organization_ids', 'org_id') in _bound('urn:congressional-tech:concept:org-id')
    assert ('organization_redirects', 'old_org_id') in _bound('urn:congressional-tech:concept:org-id')
    assert ('organizations', 'anchor') in _bound('urn:refspec:agency-registry:anchor')

    refspec_manifest = json.loads((ROOT / 'model/jobs/refspec/refspec.json').read_text(encoding='utf-8'))
    spicy_manifest = json.loads((ROOT / 'model/jobs/spicy-regs/spicy-regs.json').read_text(encoding='utf-8'))
    assert urn_bindings['refspec']['releaseKey'] == refspec_manifest['release']['key']
    assert urn_bindings['refspec']['viewId'].startswith('urn:ref:agency-registry-view:')
    assert urn_bindings['spicyRegs']['generations'] == spicy_manifest['generations']


def test_odcs_schema_validation_rejects_mutations():
    exported = archive_odcs.export_odcs_contracts()
    bundle = deepcopy(exported['bundle_contract'])
    expected_tables = {obj['name'] for obj in bundle['schema']}
    assert archive_odcs.validate_odcs_contract(bundle, expected_tables=expected_tables) == []

    bad_api = deepcopy(bundle)
    bad_api['apiVersion'] = 'v3.0.0'
    assert any('apiVersion' in e for e in archive_odcs.validate_odcs_contract(bad_api))

    bad_kind = deepcopy(bundle)
    bad_kind['kind'] = 'DataProduct'
    assert any('kind' in e for e in archive_odcs.validate_odcs_contract(bad_kind))

    bad_missing_table = deepcopy(bundle)
    bad_missing_table['schema'].pop()
    assert any('Missing tables' in e for e in archive_odcs.validate_odcs_contract(bad_missing_table, expected_tables=expected_tables))

    bad_pk = deepcopy(bundle)
    bad_pk['schema'][1]['properties'][0]['required'] = False
    assert any('primaryKey must have required=True' in e for e in archive_odcs.validate_odcs_contract(bad_pk))

    bad_rel = deepcopy(bundle)
    links_obj = next(obj for obj in bad_rel['schema'] if obj['name'] == 'retired_links')
    links_obj['relationships'][0]['from'] = 'retired_links.link_key[]'
    assert any('relationship shorthand' in e for e in archive_odcs.validate_odcs_contract(bad_rel))


def test_arrow_conversion_and_parquet_parity_round_trip(tmp_path):
    exported = archive_odcs.export_odcs_contracts()
    by_name = {obj['name']: obj for obj in exported['bundle_contract']['schema']}

    for tname, obj in by_name.items():
        pa_schema = archive_odcs.odcs_object_to_arrow_schema(obj, pa)
        assert list(pa_schema.names) == [p['name'] for p in archive_odcs.physical_properties(obj)], tname

    # Round-trip representative tables covering fixed[8], fixed[32], timestamps, dates, ints, lists, structs.
    sample_rows = {
        'links': [{'link_key': b'12345678', 'list_row': 0}],
        'corrections': [{
            'original_url': 'https://example.gov/a.pdf',
            'rejected_body': b'x' * 32,
            'decision_id': 'dec-1',
            'decided_at': datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc),
            'recovered_url': None,
            'identity_note': 'wrong copy',
        }],
        'organizations': [{
            'org_id': 'org-1',
            'display_name': 'Department of Example',
            'kind': 'government',
            'taxonomy_parent': 'Executive',
            'taxonomy_category': 'Agency',
            'parent_org_id': None,
            'appearance_count': 4,
            'bag_keys': ['bag-1'],
            'string_keys': ['str-1'],
            'anchor': 'fr_agency:1',
            'has_conflict': False,
        }],
        'rosters': [{
            'congress': 119,
            'system_code': 'hsju00',
            'bioguide_id': 'P000197',
            'role': 'Member',
            'rank': 1,
            'title': None,
            'party': 'D',
        }],
        'committees': [{
            'system_code': 'hsju00',
            'name': 'Committee on the Judiciary',
            'chamber': 'house',
            'committee_type': 'standing',
            'parent_system_code': None,
            'names': [{'name': 'Committee on the Judiciary', 'start': date(1977, 1, 1), 'end': None}],
            'website': 'https://judiciary.house.gov',
            'is_current': True,
        }],
    }

    for tname, rows in sample_rows.items():
        obj = by_name[tname]
        pa_schema = archive_odcs.odcs_object_to_arrow_schema(obj, pa)
        pq_path = tmp_path / f'{tname}.parquet'
        pq.write_table(pa.Table.from_pylist(rows, schema=pa_schema), pq_path)
        assert archive_odcs.compare_parquet_schema_parity(obj, pq_path, check_order=True, check_nullability=True) == []

    # Verify drift detection rejects missing col, extra col, wrong type, order diff, nullability diff.
    links_obj = by_name['links']
    links_schema = archive_odcs.odcs_object_to_arrow_schema(links_obj, pa)
    assert any('missing columns' in issue for issue in archive_odcs.compare_parquet_schema_parity(
        links_obj, pa.schema([links_schema.field(0)]),
    ))
    assert any('unexpected columns' in issue for issue in archive_odcs.compare_parquet_schema_parity(
        links_obj, links_schema.append(pa.field('extra', pa.string())),
    ))
    assert any('type mismatch' in issue for issue in archive_odcs.compare_parquet_schema_parity(
        links_obj, pa.schema([pa.field('link_key', pa.string(), nullable=False), links_schema.field(1)]),
    ))
    assert any('column order differs' in issue for issue in archive_odcs.compare_parquet_schema_parity(
        links_obj, pa.schema([links_schema.field(1), links_schema.field(0)]), check_order=True,
    ))
    assert archive_odcs.compare_parquet_schema_parity(
        links_obj, pa.schema([links_schema.field(1), links_schema.field(0)]), check_order=False,
    ) == []
    assert any('nullability mismatch' in issue for issue in archive_odcs.compare_parquet_schema_parity(
        links_obj, pa.schema([pa.field('link_key', pa.binary(8), nullable=True), links_schema.field(1)]), check_nullability=True,
    ))


def test_frozen_archive_contract_fixture_parity():
    fixture_dir = ROOT / 'model/fixtures/archive-contract/current'
    exported = archive_odcs.export_odcs_contracts()
    by_name = {obj['name']: obj for obj in exported['bundle_contract']['schema']}
    # Legacy fixture tables whose column lists exactly match current release-schema.json:
    for tname in ('committees', 'links', 'recoveries', 'sources', 'urls'):
        issues = archive_odcs.compare_parquet_schema_parity(
            by_name[tname],
            fixture_dir / f'{tname}.parquet',
            check_order=True,
            check_nullability=False,
        )
        assert issues == [], (tname, issues)


def test_cli_check_and_drift_detection(tmp_path, capsys):
    contracts_dir = tmp_path / 'contracts'
    assert archive_odcs.main(['--output-dir', str(contracts_dir)]) == 0
    assert archive_odcs.main(['--check', '--output-dir', str(contracts_dir)]) == 0

    # Mutate a committed table contract to simulate drift and verify --check refuses.
    meetings_path = contracts_dir / 'tables/meetings.odcs.json'
    doc = json.loads(meetings_path.read_text(encoding='utf-8'))
    doc['schema'][0]['properties'][0]['customProperties'] = []
    meetings_path.write_text(json.dumps(doc), encoding='utf-8')
    assert archive_odcs.main(['--check', '--output-dir', str(contracts_dir)]) == 1
    captured = capsys.readouterr()
    assert 'Contract drift detected' in captured.err

    # Restore and test stale extra table detection.
    archive_odcs.main(['--output-dir', str(contracts_dir)])
    shutil.copyfile(meetings_path, contracts_dir / 'tables/rogue_table.odcs.json')
    assert archive_odcs.main(['--check', '--output-dir', str(contracts_dir)]) == 1


def test_archive_schema_remains_single_owner_without_model_hash_churn():
    hashes = _definition_hashes(ROOT)
    assert 'packages/viewer_publication/src/viewer_publication/archive_schema.py' in hashes
    assert 'packages/viewer_publication/src/viewer_publication/archive_odcs.py' not in hashes
    assert 'packages/viewer_publication/src/viewer_publication/archive_ddk_sidecar.py' not in hashes
    assert not any(k.startswith('model/contracts/') for k in hashes)


def test_odcs_arrow_physical_types_and_float_round_trip():
    import importlib.util

    allowed_scalar_physical = {'Utf8', 'Boolean', 'Int16', 'Int32', 'Int64', 'Float32', 'Float64', 'Date32'}
    exported = archive_odcs.export_odcs_contracts()

    def _check_node(node: dict[str, Any], path: str) -> None:
        lt = node['logicalType']
        phys = node.get('physicalType')
        if lt in {'timestamp', 'array', 'object'}:
            assert phys is None, f'{path}: {lt} must omit physicalType, got {phys!r}'
        elif lt == 'string' and (node.get('logicalTypeOptions') or {}).get('format') == 'binary':
            assert isinstance(phys, str) and phys.startswith('fixed['), f'{path}: {phys!r}'
        else:
            assert phys in allowed_scalar_physical, f'{path}: unexpected physicalType {phys!r}'
        if lt == 'object':
            for child in node['properties']:
                _check_node(child, f"{path}.{child['name']}")
        elif lt == 'array':
            _check_node(node['items'], f'{path}[]')

    for obj in exported['bundle_contract']['schema']:
        for prop in obj['properties']:
            _check_node(prop, f"{obj['name']}.{prop['name']}")

    # Explicit float32 / float64 round-trip via _type_to_odcs & odcs_property_to_pyarrow
    for kind, expected_phys, expected_fmt, expected_pa in [
        ('float32', 'Float32', 'f32', pa.float32()),
        ('float', 'Float32', 'f32', pa.float32()),
        ('float64', 'Float64', 'f64', pa.float64()),
        ('double', 'Float64', 'f64', pa.float64()),
    ]:
        prop = archive_odcs._type_to_odcs(kind, table_name='t', field_path='col', notes={})
        assert prop['logicalType'] == 'number'
        assert prop['physicalType'] == expected_phys
        assert prop['logicalTypeOptions'] == {'format': expected_fmt}
        assert archive_odcs.odcs_property_to_pyarrow(prop, pa) == expected_pa

    if importlib.util.find_spec('ddk') is not None:
        from ddk.arrow_mapping import EXACT_PROFILE, map_declaration, pyarrow_schema
        from ddk.arrow_observation import observe_declaration
        from ddk.documents import validate_document
        from ddk.publication import verify_parquet_schema_parity

        assert validate_document(exported['bundle_contract'], kind='dataset') == []
        for tname, table_doc in exported['table_contracts'].items():
            assert validate_document(table_doc, kind='dataset') == [], tname
        for obj in exported['bundle_contract']['schema']:
            mapped = map_declaration(obj, profile=EXACT_PROFILE)
            unsupported = [c for c in mapped.coverage if c.get('status') == 'unsupported']
            assert unsupported == [], (obj['name'], unsupported)
            canonical_pa = pyarrow_schema(mapped.schema, pa)
            observed = observe_declaration(canonical_pa, obj, pa, profile=EXACT_PROFILE)
            assert observed.status == 'passed', (obj['name'], observed)
            pa_schema = archive_odcs.odcs_object_to_arrow_schema(obj, pa)
            parity = verify_parquet_schema_parity(
                pa_schema,
                exported['bundle_contract'],
                table_name=obj['name'],
                normalize_arrow_encodings=True,
            )
            assert parity['status'] == 'passed', (obj['name'], parity)


def test_export_include_capture_eligibility_extends_url_state():
    base = archive_odcs.export_odcs_contracts(include_capture_eligibility=False)
    extended = archive_odcs.export_odcs_contracts(include_capture_eligibility=True)

    base_url_state = next(o for o in base['bundle_contract']['schema'] if o['name'] == 'url_state')
    ext_url_state = next(o for o in extended['bundle_contract']['schema'] if o['name'] == 'url_state')
    base_names = [p['name'] for p in base_url_state['properties']]
    ext_names = [p['name'] for p in ext_url_state['properties']]

    assert 'capture_disposition' not in base_names
    assert ext_names[: len(base_names)] == base_names
    assert ext_names[len(base_names) :] == ['capture_disposition', 'capture_reason', 'capture_decision_id']
    assert archive_odcs.validate_odcs_contract(extended['bundle_contract']) == []


def test_compare_parquet_schema_parity_normalize_arrow_encodings():
    schema_obj = {
        'name': 'normalized_example',
        'logicalType': 'object',
        'properties': [
            {'name': 'dict_col', 'logicalType': 'string', 'physicalType': 'Utf8', 'required': False},
            {
                'name': 'tags',
                'logicalType': 'array',
                'required': True,
                'items': {'logicalType': 'string', 'physicalType': 'Utf8', 'required': False},
            },
            {
                'name': 'obs',
                'logicalType': 'object',
                'required': False,
                'properties': [
                    {
                        'name': 'observed_at',
                        'logicalType': 'timestamp',
                        'logicalTypeOptions': {
                            'format': "yyyy-MM-dd'T'HH:mm:ss.SSSSSSXXX",
                            'timezone': True,
                            'defaultTimezone': 'UTC',
                        },
                        'required': True,
                    },
                ],
            },
        ],
    }
    actual = pa.schema([
        pa.field('dict_col', pa.dictionary(pa.int32(), pa.string()), nullable=True),
        pa.field('tags', pa.list_(pa.field('element', pa.string(), nullable=False)), nullable=True),
        pa.field('obs', pa.struct([pa.field('observed_at', pa.timestamp('us', tz='+00:00'), nullable=True)]), nullable=True),
    ])
    strict_issues = archive_odcs.compare_parquet_schema_parity(
        schema_obj, actual, check_order=True, check_nullability=False, normalize_arrow_encodings=False,
    )
    assert any('type mismatch' in issue for issue in strict_issues)
    assert archive_odcs.compare_parquet_schema_parity(
        schema_obj, actual, check_order=True, check_nullability=False, normalize_arrow_encodings=True,
    ) == []


def test_validate_relationships_and_nested_array_urn_recursion():
    exported = archive_odcs.export_odcs_contracts()
    bundle = deepcopy(exported['bundle_contract'])

    # Bad relationship column on declared target table
    bad_target_col = deepcopy(bundle)
    links_obj = next(obj for obj in bad_target_col['schema'] if obj['name'] == 'retired_links')
    links_obj['relationships'][0]['to'] = 'links.nonexistent_col'
    assert any('does not match a declared property' in e for e in archive_odcs.validate_odcs_contract(bad_target_col))

    # Bad relationship source column
    bad_src_col = deepcopy(bundle)
    links_obj = next(obj for obj in bad_src_col['schema'] if obj['name'] == 'retired_links')
    links_obj['relationships'][0]['from'] = 'retired_links.nonexistent_col'
    assert any('does not match a declared property' in e for e in archive_odcs.validate_odcs_contract(bad_src_col))

    # Bad target table in multi-table bundle
    bad_target_tbl = deepcopy(bundle)
    links_obj = next(obj for obj in bad_target_tbl['schema'] if obj['name'] == 'retired_links')
    links_obj['relationships'][0]['to'] = 'ghost_table.link_key'
    assert any('targets undeclared table' in e for e in archive_odcs.validate_odcs_contract(bad_target_tbl))

    # Nested array<array<...>> URN binding collection
    nested_obj = {
        'name': 'nested_test',
        'properties': [
            {
                'name': 'matrix',
                'logicalType': 'array',
                'required': True,
                'items': {
                    'logicalType': 'array',
                    'required': False,
                    'items': {
                        'logicalType': 'string',
                        'physicalType': 'Utf8',
                        'required': False,
                        'customProperties': [
                            {'vendor': 'ddk', 'property': 'concept', 'value': 'urn:ddk:legislative:concept:bill-id'},
                            {'vendor': 'ddk', 'property': 'conceptKind', 'value': 'identifier'},
                        ],
                    },
                },
            },
        ],
    }
    bindings = archive_odcs._collect_urn_bindings(nested_obj, table_name='nested_test')
    assert [(b['path'], b['concept']) for b in bindings] == [
        ('matrix[][]', 'urn:ddk:legislative:concept:bill-id'),
    ]


def test_verify_live_release_parity_security_and_range_hardening(monkeypatch, tmp_path):
    import io
    import socket
    import urllib.error
    import urllib.request

    # Reject bad release IDs and unsafe URLs before network access
    for bad_target in [
        'not-a-64-hex-id',
        'A' * 64,
        'http://congressional-data.spicygov.ai/releases/1',
        'https://user:pass@congressional-data.spicygov.ai/releases/1',
        'https://congressional-data.spicygov.ai/releases/1?token=abc',
        'https://congressional-data.spicygov.ai/releases/1#frag',
        'https://127.0.0.1/releases/1',
        'https://10.0.0.5/releases/1',
        'https://100.64.0.1/releases/1',
        'https://169.254.169.254/latest/meta-data',
        'https://[::ffff:127.0.0.1]/releases/1',
        'https://[::1]/releases/1',
    ]:
        with pytest.raises(ValueError):
            archive_odcs.verify_live_release_parity(bad_target)

    # DNS resolution returning private IP must also be rejected
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.10', 443))],
    )
    with pytest.raises(ValueError, match='disallowed IP'):
        archive_odcs.verify_live_release_parity('https://example.org/releases/1')

    # Redirect handler must refuse HTTP 302
    handler = archive_odcs._NoRedirectHandler()
    req = urllib.request.Request('https://congressional-data.spicygov.ai/x')
    with pytest.raises(urllib.error.HTTPError, match='redirect refused'):
        handler.redirect_request(req, None, 302, 'Found', {}, 'https://127.0.0.1/x')

    # Build real in-memory Parquet payload for `links`
    exported = archive_odcs.export_odcs_contracts()
    links_obj = next(o for o in exported['bundle_contract']['schema'] if o['name'] == 'links')
    links_schema = archive_odcs.odcs_object_to_arrow_schema(links_obj, pa)
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist([{'link_key': b'12345678', 'list_row': 0}], schema=links_schema), buf)
    links_bytes = buf.getvalue()

    class _FakeResp:
        def __init__(self, status: int, data: bytes):
            self.status = status
            self._data = data

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    manifest_payload: Any = {
        'files': [
            {'name': 'links.parquet', 'size': len(links_bytes)},
        ],
    }
    cap_profile_payload: Any = {'version': 2}
    range_status = 206
    seen_headers: list[tuple[str, dict[str, str]]] = []

    class _FakeOpener:
        def open(self, req_obj, timeout=30):
            url = req_obj.full_url
            hdrs = {k.lower(): v for k, v in req_obj.header_items()}
            seen_headers.append((url, hdrs))
            assert hdrs.get('user-agent') == archive_odcs.LIVE_VERIFY_USER_AGENT
            if url.endswith('/manifest.json'):
                return _FakeResp(200, json.dumps(manifest_payload).encode('utf-8'))
            if url.endswith('/capture_profile.json'):
                return _FakeResp(200, json.dumps(cap_profile_payload).encode('utf-8'))
            if url.endswith('/links.parquet'):
                rng = hdrs.get('range')
                if rng is None:
                    return _FakeResp(200, links_bytes)
                assert rng.startswith('bytes=')
                start_s, end_s = rng.removeprefix('bytes=').split('-', 1)
                start, end = int(start_s), int(end_s)
                assert 0 <= start <= end < len(links_bytes), rng
                return _FakeResp(range_status, links_bytes[start : end + 1])
            raise AssertionError(f'Unexpected URL: {url}')

    monkeypatch.setattr(urllib.request, 'build_opener', lambda *handlers: _FakeOpener())

    # Valid 64-hex release ID succeeds cleanly and returns CLI exit 0
    valid_id = 'a' * 64
    res = archive_odcs.verify_live_release_parity(valid_id)
    assert res['release_url'] == f'https://congressional-data.spicygov.ai/viewer-publications/releases/{valid_id}'
    assert res['unexpectedTables'] == []
    assert res['tables']['links']['normalizedUnorderedIssues'] == []
    assert archive_odcs.main(['--verify-live', valid_id]) == 0

    # Extra unknown parquet table is reported in unexpectedTables and fails CLI with exit 1
    manifest_payload = {
        'files': [
            {'name': 'links.parquet', 'size': len(links_bytes)},
            {'name': 'extra_unregistered.parquet', 'size': 128},
        ],
    }
    res_extra = archive_odcs.verify_live_release_parity(valid_id)
    assert res_extra['unexpectedTables'] == ['extra_unregistered']
    assert archive_odcs.main(['--verify-live', valid_id]) == 1

    # Unsafe filename or invalid size rejected
    for bad_entry in [
        {'name': '../escape.parquet', 'size': 10},
        {'name': 'bad-name.parquet', 'size': 10},
        {'name': 'links.parquet', 'size': -1},
        {'name': 'links.parquet', 'size': True},
    ]:
        manifest_payload = {'files': [bad_entry]}
        with pytest.raises(ValueError):
            archive_odcs.verify_live_release_parity(valid_id)

    # Non-206 status on Range request is rejected
    manifest_payload = {'files': [{'name': 'links.parquet', 'size': len(links_bytes)}]}
    range_status = 200
    with pytest.raises(ValueError, match='Expected HTTP 206'):
        archive_odcs.verify_live_release_parity(valid_id)

    # Non-dict JSON in manifest.json or capture_profile.json must raise ValueError, not AttributeError
    manifest_payload = ['not', 'an', 'object']
    with pytest.raises(ValueError, match='manifest.json must be a JSON object'):
        archive_odcs.verify_live_release_parity(valid_id)

    manifest_payload = {'files': [{'name': 'capture_profile.json', 'size': 12}]}
    cap_profile_payload = ['not', 'an', 'object']
    with pytest.raises(ValueError, match='capture_profile.json must be a JSON object'):
        archive_odcs.verify_live_release_parity(valid_id)
    cap_profile_payload = {'version': 2}

    # Drift in normalizedUnorderedIssues makes CLI return 1
    range_status = 206
    bad_buf = io.BytesIO()
    pq.write_table(
        pa.Table.from_pylist([{'link_key': 'not-fixed-binary', 'list_row': 0}], schema=pa.schema([
            pa.field('link_key', pa.string()),
            pa.field('list_row', pa.int32()),
        ])),
        bad_buf,
    )
    links_bytes = bad_buf.getvalue()
    manifest_payload = {'files': [{'name': 'links.parquet', 'size': len(links_bytes)}]}
    assert archive_odcs.main(['--verify-live', valid_id]) == 1


def _technical_notes(schema_object):
    return next(p['value'] for p in schema_object['customProperties'] if p['property'] == 'technicalNotes')


def test_reader_wording_covers_every_published_table_outside_the_model_definition():
    wording = json.loads((archive_odcs.ROOT / archive_odcs.READER_WORDING_PATH).read_text())
    registry = json.loads((archive_odcs.ROOT / 'model/registries/release-schema.json').read_text())
    assert set(wording) == {table['name'].removesuffix('.parquet') for table in registry['files']}
    columns = {t['name'].removesuffix('.parquet'): {c['name'] for c in t['columns']} for t in registry['files']}
    for name, entry in wording.items():
        notes = entry.pop('columns', {})
        assert set(notes) <= columns[name], name
        assert all(isinstance(text, str) and text.strip() for text in notes.values()), name
        assert set(entry) == {'purpose', 'row_meaning', 'description', 'technical_notes'}, name
        assert all(isinstance(text, str) and text.strip() for text in entry.values()), name
    assert archive_odcs.READER_WORDING_PATH not in _definition_hashes(archive_odcs.ROOT)


def test_a_column_note_replaces_the_technical_one_only_in_the_contracts():
    column = archive_odcs.export_odcs_contracts()['table_contracts']['roll_call_votes']['schema'][0]['properties']
    note = next(prop['description'] for prop in column if prop['name'] == 'member_vote_count')
    assert note.startswith('How many members the official vote file lists')


def test_contracts_leave_out_ticket_codes_and_decision_dates():
    exported = archive_odcs.export_odcs_contracts()
    text = json.dumps([exported['bundle_contract'], exported['table_contracts']])
    assert not re.findall(r'owner decision|\bct-[a-z0-9]{4}\b', text)
    rank = next(p for p in exported['table_contracts']['witnesses']['schema'][0]['properties'] if p['name'] == 'rank')
    assert rank['description'].endswith('extracted from the witness heading rather than left in name')


def test_contracts_lead_with_the_plain_description_and_keep_technical_notes_apart():
    exported = archive_odcs.export_odcs_contracts()
    detail_contract = exported['table_contracts']['detail']
    detail_obj = detail_contract['schema'][0]
    assert detail_obj['businessName'] == 'Full details of committee documents'
    assert detail_contract['description']['purpose'] == detail_obj['description']
    assert _technical_notes(detail_obj).startswith('The keyed document table:')

    hist_contract = exported['table_contracts']['historical_recording_matches']
    assert hist_contract['schema'][0]['businessName'] == 'Older recording matches and scores'
    assert 'historical recording matcher' in _technical_notes(hist_contract['schema'][0])

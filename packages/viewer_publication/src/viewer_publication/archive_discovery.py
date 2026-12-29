"""Reviewed publisher metadata for the congressional archive."""

from __future__ import annotations

import json
from collections.abc import Mapping
from hashlib import sha256
from importlib.resources import files
from typing import Any

DISCOVERY = 'urn:ddk:publisher:discovery'

# D3_CLEAR_430_D36_REVIEWS. A missing exception is valid DDK syntax but changes
# the terms a reader sees. Require a new review for either fragment to change.
_DIGESTS = {
    'discovery': 'a6e391bdcff3999afbd0a2b1ac0e16dad2a21673736f6b19d2253afc3016fb88',
    'policy_grant': 'c25950f5aa391a29023c3364cb8e5b65e994c20a23d45849ba7f827ec98eae45',
}


def _reviewed(name: str) -> dict[str, Any]:
    raw = files(__package__).joinpath('discovery', f'congressional-tech.{name}.json').read_bytes()
    if sha256(raw).hexdigest() != _DIGESTS[name]:
        raise ValueError(f'Archive {name} differs from the reviewed D36 metadata')
    return json.loads(raw)


def for_tables(publishers: Mapping[str, list[dict[str, str]]]) -> dict[str, Any]:
    """Select by archive alias. DDK binds the current definition after staging."""
    discovery = _reviewed('discovery')
    by_alias = {r['target']['datasetId'].removeprefix('urn:ddk:dataset:'): r for r in discovery['records']}
    records = []
    for alias, sources in publishers.items():
        record = by_alias.get(alias)
        if not record or record['publishers'] != sources:
            raise ValueError(f'Unreviewed archive table or publishers for {alias}')
        records.append({**record, 'target': {'kind': 'dataset', 'dataset': alias}})
    return {**discovery, 'records': records}


def policy_grant(project_id: str, version: str) -> dict[str, Any]:
    grant = _reviewed('policy_grant')
    if grant['projectExtensions'][0]['project'] != {'id': project_id, 'version': version}:
        raise ValueError('No reviewed discovery grant for this archive project and version')
    return grant


def matches_discovery(bound: Any, expected: Mapping[str, Any], catalog: Mapping[str, Any]) -> bool:
    """Compare all statements, ignoring only the binding DDK adds to each alias."""
    if not isinstance(bound, dict) or not isinstance(bound.get('records'), list):
        return False
    targets = {}
    for ds in catalog.get('datasets', []):
        definition = ds.get('definition', {})
        if 'id' in ds and 'alias' in ds:
            targets[ds['alias']] = {
                'kind': 'dataset',
                'datasetId': ds['id'],
                'definition': {
                    'contractId': definition.get('contractId'),
                    'version': definition.get('version'),
                    'object': definition.get('object'),
                    'sourceSha256': definition.get('source', {}).get('sha256'),
                },
            }
    if len(targets) != len(expected['records']) or len(targets) != len(catalog['datasets']):
        return False
    records = []
    for row in expected['records']:
        alias = row['target']['dataset']
        if alias not in targets:
            return False
        records.append({**row, 'target': targets[alias]})
    return bound == {**expected, 'records': records}


def root_extensions(catalog: Mapping[str, Any]) -> dict[str, Any]:
    """Only a unique, version-matched root can speak for the public archive."""
    project = _reviewed('policy_grant')['projectExtensions'][0]['project']
    if catalog.get('project') != project:
        return {}
    assembly = catalog.get('extensions', {}).get('urn:ddk:catalog:assembly', {})
    roots = [
        entry for entry in assembly.get('projectExtensions', [])
        if entry.get('namespace') == '' and entry.get('project') == project
    ]
    return roots[0]['extensions'] if len(roots) == 1 else {}

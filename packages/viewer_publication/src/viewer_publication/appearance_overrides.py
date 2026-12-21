"""Declarative, record-SHA-pinned model-layer appearance overrides."""
from __future__ import annotations

import json
from pathlib import Path
import re

from congress_api.retention.provenance import json_input, list_of, struct

ROOT = Path(__file__).parents[4]
DEFAULT_REGISTRY_PATH = Path('model/registries/appearance-overrides.json')
SQL_PATH = Path('model/sql/effective-appearance-records.sql')

APPEARANCE_OVERRIDE_SOURCES = ('mods', 'house_xml', 'congress_gov', 'senate_page')
APPEARANCE_OVERRIDE_STATUSES = ('active', 'held_pending_identity_review')
APPEARANCE_OVERRIDE_ACTIONS = ('patch_fields', 'replace_rows', 'suppress')

_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_OVERRIDE_KEYS = frozenset({
    'override_id',
    'source',
    'package_id',
    'record_sha',
    'base_locator',
    'raw_line_sha256',
    'status',
    'action',
    'rows',
    'reason',
    'evidence_ref',
})
_ROW_STRING_FIELDS = (
    'source_locator',
    'name_key',
    'name',
    'honorific',
    'given',
    'middle',
    'family',
    'suffix',
    'position',
    'organization',
    'on_behalf_of',
    'location',
    'panel',
    'witness_type',
    'bioguide_id',
    'rank',
    'credentials',
)
_ROW_INT_FIELDS = ('panel_order', 'display_order')
_ROW_BOOL_FIELDS = ('testified',)
_ROW_KEYS = frozenset((*_ROW_STRING_FIELDS, *_ROW_INT_FIELDS, *_ROW_BOOL_FIELDS, 'document_links'))

APPEARANCE_STRUCT = struct(
    source_locator='Utf8',
    name_key='Utf8',
    name='Utf8',
    honorific='Utf8',
    given='Utf8',
    middle='Utf8',
    family='Utf8',
    suffix='Utf8',
    position='Utf8',
    organization='Utf8',
    on_behalf_of='Utf8',
    location='Utf8',
    panel='Utf8',
    panel_order='Int32',
    display_order='Int32',
    witness_type='Utf8',
    testified='Boolean',
    bioguide_id='Utf8',
    document_links=list_of('Utf8'),
    rank='Utf8',
    credentials='Utf8',
)

APPEARANCE_OVERRIDE_FIELDS = dict(
    override_id='Utf8',
    source='Utf8',
    package_id='Utf8',
    record_sha='Utf8',
    base_locator='Utf8',
    raw_line_sha256='Utf8',
    status='Utf8',
    action='Utf8',
    rows=list_of(APPEARANCE_STRUCT),
    reason='Utf8',
    evidence_ref='Utf8',
)


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _is_exact_int(value: object) -> bool:
    return type(value) is int


def _validate_row(row: object, *, override_id: str, index: int, base_locator: str, action: str) -> dict:
    if not isinstance(row, dict):
        raise ValueError(f'Appearance override {override_id} row {index} must be an object')
    extra = set(row.keys()) - _ROW_KEYS
    if extra:
        raise ValueError(f'Appearance override {override_id} row {index} has unknown fields: {sorted(extra)}')
    locator = row.get('source_locator')
    if not _is_nonempty_str(locator):
        raise ValueError(f'Appearance override {override_id} row {index} requires non-empty source_locator')
    if action == 'patch_fields' and locator != base_locator:
        raise ValueError(
            f'Appearance override {override_id} patch_fields row must keep base_locator {base_locator!r}, got {locator!r}'
        )
    if action == 'replace_rows':
        if index == 0 and locator != base_locator:
            raise ValueError(
                f'Appearance override {override_id} first replace_rows locator must equal {base_locator!r}, got {locator!r}'
            )
        if index > 0 and not locator.startswith(base_locator + '/part['):
            raise ValueError(
                f'Appearance override {override_id} split row {index} locator must start with {base_locator}/part[, got {locator!r}'
            )
    normalized: dict[str, object] = {}
    for key in _ROW_STRING_FIELDS:
        val = row.get(key)
        if val is not None and not isinstance(val, str):
            raise ValueError(f'Appearance override {override_id} row {index} field {key} must be string or null')
        normalized[key] = val
    for key in _ROW_INT_FIELDS:
        val = row.get(key)
        if val is not None and not _is_exact_int(val):
            raise ValueError(f'Appearance override {override_id} row {index} field {key} must be integer or null')
        normalized[key] = val
    for key in _ROW_BOOL_FIELDS:
        val = row.get(key)
        if val is not None and type(val) is not bool:
            raise ValueError(f'Appearance override {override_id} row {index} field {key} must be boolean or null')
        normalized[key] = val
    links = row.get('document_links', [])
    if not isinstance(links, list) or any(not isinstance(item, str) for item in links):
        raise ValueError(f'Appearance override {override_id} row {index} field document_links must be a list of strings')
    normalized['document_links'] = list(links)
    return normalized


def validate_appearance_override_rows(rows: list[dict]) -> list[dict]:
    """Validate normalized override entry objects and return canonicalized copies."""
    if not isinstance(rows, list):
        raise ValueError('Appearance overrides entries must be a list')
    seen_ids: set[str] = set()
    seen_targets: set[tuple[str, str, str]] = set()
    validated: list[dict] = []
    for entry in rows:
        if not isinstance(entry, dict):
            raise ValueError('Each appearance override must be an object')
        if set(entry.keys()) != _OVERRIDE_KEYS:
            missing = sorted(_OVERRIDE_KEYS - set(entry.keys()))
            extra = sorted(set(entry.keys()) - _OVERRIDE_KEYS)
            raise ValueError(f'Appearance override {entry.get("override_id")!r} keys mismatch (missing={missing}, extra={extra})')
        override_id = entry['override_id']
        if not _is_nonempty_str(override_id) or override_id in seen_ids:
            raise ValueError(f'Invalid or duplicate appearance override_id: {override_id!r}')
        source = entry['source']
        if source not in APPEARANCE_OVERRIDE_SOURCES:
            raise ValueError(f'Appearance override {override_id} has unsupported source: {source!r}')
        package_id = entry['package_id']
        if package_id is not None and not _is_nonempty_str(package_id):
            raise ValueError(f'Appearance override {override_id} has invalid package_id: {package_id!r}')
        record_sha = entry['record_sha']
        if not isinstance(record_sha, str) or _HEX64.fullmatch(record_sha) is None:
            raise ValueError(f'Appearance override {override_id} requires 64-hex lowercase record_sha: {record_sha!r}')
        base_locator = entry['base_locator']
        if not _is_nonempty_str(base_locator):
            raise ValueError(f'Appearance override {override_id} requires non-empty base_locator')
        target = (source, record_sha, base_locator)
        if target in seen_targets:
            raise ValueError(f'Duplicate appearance override target: {target!r}')
        raw_line_sha = entry['raw_line_sha256']
        if not isinstance(raw_line_sha, str) or _HEX64.fullmatch(raw_line_sha) is None:
            raise ValueError(f'Appearance override {override_id} requires 64-hex lowercase raw_line_sha256: {raw_line_sha!r}')
        status = entry['status']
        if status not in APPEARANCE_OVERRIDE_STATUSES:
            raise ValueError(f'Appearance override {override_id} has invalid status: {status!r}')
        action = entry['action']
        if action not in APPEARANCE_OVERRIDE_ACTIONS:
            raise ValueError(f'Appearance override {override_id} has invalid action: {action!r}')
        reason = entry['reason']
        evidence_ref = entry['evidence_ref']
        if not _is_nonempty_str(reason) or not _is_nonempty_str(evidence_ref):
            raise ValueError(f'Appearance override {override_id} requires non-empty reason and evidence_ref')
        raw_rows = entry['rows']
        if not isinstance(raw_rows, list):
            raise ValueError(f'Appearance override {override_id} field rows must be a list')
        if action == 'suppress' and raw_rows:
            raise ValueError(f'Appearance override {override_id} suppress action must have empty rows')
        if action == 'patch_fields' and len(raw_rows) != 1:
            raise ValueError(f'Appearance override {override_id} patch_fields action requires exactly 1 row')
        if action == 'replace_rows' and not raw_rows:
            raise ValueError(f'Appearance override {override_id} replace_rows action requires at least 1 row')
        norm_rows = [
            _validate_row(row, override_id=override_id, index=idx, base_locator=base_locator, action=action)
            for idx, row in enumerate(raw_rows)
        ]
        locators = [row['source_locator'] for row in norm_rows]
        if len(locators) != len(set(locators)):
            raise ValueError(f'Appearance override {override_id} has duplicate row source_locator values')
        seen_ids.add(override_id)
        seen_targets.add(target)
        validated.append(dict(
            override_id=override_id,
            source=source,
            package_id=package_id,
            record_sha=record_sha,
            base_locator=base_locator,
            raw_line_sha256=raw_line_sha,
            status=status,
            action=action,
            rows=norm_rows,
            reason=reason,
            evidence_ref=evidence_ref,
        ))
    return validated


def validate_appearance_overrides(data: object) -> list[dict]:
    """Validate an appearance-overrides.json document and return its validated override rows."""
    if not isinstance(data, dict) or set(data.keys()) != {'version', 'overrides'}:
        raise ValueError('Appearance overrides document must contain only version and overrides')
    if type(data['version']) is not int or data['version'] != 1:
        raise ValueError(f'Unsupported appearance overrides version: {data["version"]!r}')
    return validate_appearance_override_rows(data['overrides'])


def load_appearance_overrides(*, root: Path = ROOT, path: Path | None = None) -> list[dict]:
    """Load and validate appearance-overrides.json."""
    target = Path(path) if path is not None else Path(root) / DEFAULT_REGISTRY_PATH
    return validate_appearance_overrides(json.loads(target.read_text()))


def appearance_override_inputs(scratch: Path, data: object = None, *, root: Path = ROOT) -> dict:
    """Serialize validated appearance overrides as a native JSON Lines input."""
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    rows = load_appearance_overrides(root=root) if data is None else (
        validate_appearance_overrides(data) if isinstance(data, dict) else validate_appearance_override_rows(data)
    )
    return json_input(scratch, 'appearance_overrides', rows, **APPEARANCE_OVERRIDE_FIELDS)


def empty_appearance_override_input(scratch: Path) -> dict:
    """Empty validated appearance_overrides input for standalone callers."""
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    return json_input(scratch, 'appearance_overrides', [], **APPEARANCE_OVERRIDE_FIELDS)


def effective_appearance_step(*, root: Path = ROOT, has_rank_credentials: bool = True) -> dict:
    """Build the native SQL step emitting selected_appearance_records with active overrides applied."""
    sql = (Path(root) / SQL_PATH).read_text()
    if not has_rank_credentials:
        # Strip rank/credentials projections so legacy 19-field schemas match on both branches.
        replacements = (
            (
                "  coalesce(a['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_links,\n"
                "  a['rank'] AS rank,\n"
                "  a['credentials'] AS credentials\n",
                "  coalesce(a['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_links\n",
            ),
            (
                "  CASE WHEN coalesce(array_length(ov_row['document_links']),0)>0 THEN ov_row['document_links'] ELSE coalesce(a['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) END AS document_links,\n"
                "  coalesce(ov_row['rank'],a['rank']) AS rank,\n"
                "  coalesce(ov_row['credentials'],a['credentials']) AS credentials\n",
                "  CASE WHEN coalesce(array_length(ov_row['document_links']),0)>0 THEN ov_row['document_links'] ELSE coalesce(a['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) END AS document_links\n",
            ),
            (
                "  coalesce(ov_row['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_links,\n"
                "  ov_row['rank'] AS rank,\n"
                "  ov_row['credentials'] AS credentials\n",
                "  coalesce(ov_row['document_links'],arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')) AS document_links\n",
            ),
            (
                "    'document_links',c.document_links,\n"
                "    'rank',c.rank,\n"
                "    'credentials',c.credentials\n",
                "    'document_links',c.document_links\n",
            ),
            (
                "   'document_links',arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)'),\n"
                "   'rank',cast(NULL AS VARCHAR),\n"
                "   'credentials',cast(NULL AS VARCHAR)\n",
                "   'document_links',arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')\n",
            ),
        )
        for old, new in replacements:
            if old not in sql:
                raise ValueError(f'Legacy rank/credentials marker missing in {SQL_PATH}: {old!r}')
            sql = sql.replace(old, new)
    return dict(name='selected_appearance_records', sql=sql, materialize=True)

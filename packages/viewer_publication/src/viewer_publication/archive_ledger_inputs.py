"""Model ledger inputs for retired-links.sql and carried entity keys.

Kept separate from `release_gate.py` (ct-lg9x) so policy edits to Gate 1/2
validation never mutate `archive_model_profile._definition_hashes` and halt
unattended data-only nights.
"""
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

PRIOR_LINKS = pa.schema([('link_key', pa.binary(8)), ('release_rank', pa.int16()), ('release_id', pa.string()),
                         ('list_row', pa.int32()), ('primary_key', pa.binary(8)), ('filename', pa.string())])
PRIOR_SOURCES = pa.schema([('release_rank', pa.int16()), ('list_row', pa.int32()), ('url', pa.string()),
                           ('member_path', pa.string())])
RETIRED = pa.schema([('link_key', pa.binary(8)), ('successor_key', pa.binary(8)),
                     ('last_release_id', pa.string()), ('last_filename', pa.string()),
                     ('address_versions', pa.list_(pa.binary(8)))])
PRIOR_WITNESSES = pa.schema([
    ('witness_key', pa.string()), ('occasion', pa.string()), ('event_id', pa.int64()), ('package_id', pa.string()),
    ('bioguide_id', pa.string()), ('matched_bioguide_id', pa.string()), ('name', pa.string()),
    ('rank', pa.string()), ('credentials', pa.string()),
    ('position', pa.string()), ('organization', pa.string()), ('on_behalf_of', pa.string()),
    ('location', pa.string()), ('panel', pa.string()), ('panel_order', pa.int16()), ('display_order', pa.int16()),
    ('witness_type', pa.string()), ('testified', pa.bool_()), ('source', pa.string()), ('source_locator', pa.string()),
    ('record_sha', pa.binary(32)), ('superseded_by', pa.string()), ('person_key', pa.string()),
    ('listing_status', pa.string()), ('last_listed_on', pa.date32()), ('unlisted_since', pa.date32()),
    ('unlisted_by_record_sha', pa.string()),
])
BASE_WITNESS_KEY_MAP = pa.schema([
    ('old_key', pa.string()), ('witness_key', pa.string()), ('status', pa.string()), ('basis', pa.string()),
    ('candidate_keys', pa.list_(pa.string())), ('occasion', pa.string()), ('source', pa.string()),
])
PRIOR_PEOPLE = pa.schema([
    ('person_key', pa.string()), ('bioguide_id', pa.string()), ('name', pa.string()),
    ('rank', pa.string()), ('ranks', pa.list_(pa.string())), ('credentials', pa.string()),
    ('name_variants', pa.list_(pa.string())), ('organization', pa.string()),
    ('organizations', pa.list_(pa.string())), ('positions', pa.list_(pa.string())),
    ('grouping_basis', pa.string()), ('appearance_count', pa.int32()),
    ('hearing_count', pa.int32()), ('first_seen_date', pa.date32()), ('last_seen_date', pa.date32()),
    ('witness_keys', pa.list_(pa.string())), ('release_id', pa.string()),
])
BASE_PERSON_ALIASES = pa.schema([
    ('old_person_key', pa.string()), ('person_key', pa.string()), ('status', pa.string()),
    ('kind', pa.string()), ('decision_id', pa.string()), ('last_release_id', pa.string()),
    ('candidate_keys', pa.list_(pa.string())),
])


def ledger_inputs(directory, *, prior_links=None, base_retired=None, prior_witnesses=None,
                  base_witness_key_map=None, prior_people=None, base_person_aliases=None,
                  base_release_id=None):
    """Model inputs for retired-links.sql and carried entity keys; absent inputs mean an empty ledger, never a guess."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    inputs = []
    def _sibling(name, explicit):
        if explicit is not None:
            return explicit
        if prior_links is None:
            return None
        candidate = Path(prior_links).with_name(f'{name}.parquet')
        return candidate if candidate.exists() else None
    # Sibling files sit beside prior_links when written by prior_links().
    prior_sources = None if prior_links is None else Path(prior_links).with_name('prior_sources.parquet')
    entries = (
        ('prior_links', prior_links, PRIOR_LINKS),
        ('prior_sources', prior_sources, PRIOR_SOURCES),
        ('base_retired', base_retired, RETIRED),
        ('prior_witnesses', _sibling('prior_witnesses', prior_witnesses), PRIOR_WITNESSES),
        ('base_witness_key_map', _sibling('base_witness_key_map', base_witness_key_map), BASE_WITNESS_KEY_MAP),
        ('prior_people', _sibling('prior_people', prior_people), PRIOR_PEOPLE),
        ('base_person_aliases', _sibling('base_person_aliases', base_person_aliases), BASE_PERSON_ALIASES),
    )
    for name, path, schema in entries:
        if path is None:
            path = directory / f'{name}.parquet'
            pq.write_table(schema.empty_table(), path)
        elif not pq.read_schema(path).equals(schema):
            raise ValueError(f'Ledger input {name} has an unexpected schema')
        inputs.append(dict(name=name, kind='parquet', path=str(Path(path).resolve())))
    return inputs

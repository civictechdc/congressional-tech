"""Additive zero-copy DDK + Iceberg v2 publication sidecar bound to BodyTextSSOT (`ct-0a35`)."""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import importlib
import io
import ipaddress
import json
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
from typing import Any
from urllib.parse import urlsplit

from . import archive_odcs, archive_schema, body_text_export, client as publication_client
from .archive_search_fields import METADATA_SEARCH as _CT_METADATA_SEARCH

DEFAULT_PUBLIC_ORIGIN = 'https://congressional-data.spicygov.ai'
DEFAULT_BUCKET = 'congressional-tech-raw'
DEFAULT_SIDECAR_PREFIX = 'ddk-catalogs/congressional-tech'
PUBLIC_POINTER_KEY = 'viewer-publications/manifest.json'
PUBLIC_RELEASE_PREFIX = 'viewer-publications/releases'
DEFAULT_DATASET = 'congressional-tech'
DEFAULT_CATALOG_ID = 'urn:congressional-tech:catalog:archive'
DEFAULT_PROJECT_ID = 'urn:congressional-tech:project:archive'
DEFAULT_AUTHORITY_ID = 'urn:congressional-tech:authority:archive'
DEFAULT_SCHEMA_VERSION = 'ddk-external-generation/v1'
CT_0A35_TICKET = 'ct-0a35'
SERENEDB_ITERATOR_SYMBOL = 'viewer_publication.body_text_ssot.BodyTextSSOT.iter_serenedb_documents'
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_HEX32_RE = re.compile(r'^[0-9a-f]{32}$')
_SAFE_PART_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_RESERVED_ARCHIVE_PREFIXES = ('viewer-publications', 'derived')
_SENTINEL = object()

# Published tables that another published table is built from: its SQL in model/sql, archive_model.py or
# archive_format.py reads the table, or the step the table is exported from.
_DERIVATIONS = (
    ('videos', 'recording_matches'),
    ('recording_matches', 'recordings'),
    ('videos', 'recordings'),
    ('recordings', 'meetings'),
    ('caption_resources', 'meetings'),
    ('witnesses', 'meetings'),
    ('detail', 'meetings'),
    ('meetings', 'bills'),
    ('roll_call_votes', 'bills'),
    ('meetings', 'nominations'),
    ('roll_call_votes', 'nominations'),
    ('meetings', 'meeting_coverage'),
    ('witnesses', 'meeting_coverage'),
    ('recording_matches', 'meeting_coverage'),
    ('recordings', 'meeting_coverage'),
    ('videos', 'meeting_coverage'),
    ('detail', 'meeting_coverage'),
    ('detail', 'list'),
    ('detail', 'links'),
    ('sources', 'urls'),
    ('recoveries', 'urls'),
    ('detail', 'retired_links'),
    ('links', 'retired_links'),
    ('sources', 'retired_links'),
    ('witnesses', 'people'),
    ('members', 'people'),
    ('witnesses', 'witness_key_map'),
    ('people', 'person_aliases'),
    ('witness_key_map', 'person_aliases'),
    ('witnesses', 'organizations'),
    ('witnesses', 'witness_organizations'),
    ('organizations', 'organization_ids'),
    ('organizations', 'witness_organizations'),
    ('organizations', 'organization_redirects'),
)

# The original publishers of each table's facts, as the capture rules (model/registries/capture-scope.json,
# meeting-sources.json, recording-sources.json) and the pinned inputs (model/jobs) name them.
_DISCOVERY = 'urn:ddk:publisher:discovery'
_PUBLISHERS = {
    'house_repository': ('House Committee Repository', 'https://docs.house.gov/'),
    'congress_gov': ('Congress.gov', 'https://www.congress.gov/'),
    'govinfo': ('U.S. Government Publishing Office (GovInfo)', 'https://www.govinfo.gov/app/collection/CHRG'),
    'house_sites': ('House committee websites', 'https://www.house.gov/committees'),
    'senate_sites': ('Senate committee websites', 'https://www.senate.gov/committees/'),
    'youtube': ('Congressional committees on YouTube', 'https://www.youtube.com/'),
    'senate_video': ('U.S. Senate video player', 'https://www.senate.gov/'),
    'billstatus': ('GovInfo BILLSTATUS', 'https://www.govinfo.gov/bulkdata/BILLSTATUS'),
    'house_votes': ('House Clerk roll calls', 'https://clerk.house.gov/Votes'),
    'senate_votes': ('Senate roll calls', 'https://www.senate.gov/legislative/votes_new.htm'),
    'house_members': ('House Clerk member records', 'https://clerk.house.gov/xml/lists/MemberData.xml'),
    'senate_members': ('Senate member records', 'https://www.senate.gov/legislative/LIS_MEMBER/cvc_member_data.xml'),
    'directory': ('GovInfo Congressional Directory', 'https://www.govinfo.gov/app/collection/CDIR'),
    'cbo': ('Congressional Budget Office', 'https://www.cbo.gov/cost-estimates'),
    'legislators': ('United States project', 'https://github.com/unitedstates/congress-legislators'),
    'wikidata': ('Wikidata', 'https://www.wikidata.org/'),
    'refspec': ('RefSpec agency list', 'https://github.com/Formspec-Labs/RefSpec'),
    'spicygov': ('SpicyGov (the copy this catalog reads)', 'https://github.com/mikewolfd/spicy-regs'),
    'internet_archive': ('Internet Archive Wayback Machine', 'https://web.archive.org/'),
    'web_harvest': ('National Archives congressional web harvest', 'https://www.webharvest.gov/'),
    'project': ('Congressional Tech', 'https://github.com/civictechdc/congressional-tech'),
}
_DOCUMENT_SOURCES = ('house_repository', 'congress_gov', 'govinfo', 'house_sites', 'senate_sites')
_WITNESS_SOURCES = ('house_repository', 'congress_gov', 'senate_sites', 'govinfo')
_RECORDING_SOURCES = ('youtube', 'senate_video')
_ORGANIZATION_SOURCES = (*_WITNESS_SOURCES, 'refspec', 'wikidata')
_TABLE_SOURCES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(('list', 'detail', 'links', 'sources', 'urls', 'retired_links'), _DOCUMENT_SOURCES),
    **dict.fromkeys(('recoveries', 'corrections'), (*_DOCUMENT_SOURCES, 'internet_archive', 'web_harvest')),
    'meetings': (*_DOCUMENT_SOURCES, *_RECORDING_SOURCES),
    'meeting_coverage': (*_DOCUMENT_SOURCES, *_RECORDING_SOURCES),
    'committee_records': ('house_repository',),
    **dict.fromkeys(('witnesses', 'witness_key_map'), _WITNESS_SOURCES),
    **dict.fromkeys(('people', 'person_aliases'), (*_WITNESS_SOURCES, 'legislators')),
    **dict.fromkeys(
        ('organizations', 'organization_ids', 'organization_redirects', 'witness_organizations'),
        _ORGANIZATION_SOURCES,
    ),
    'videos': ('youtube',),
    'channels': ('project', 'youtube'),
    'caption_resources': _RECORDING_SOURCES,
    'recordings': (*_RECORDING_SOURCES, *_DOCUMENT_SOURCES),
    'recording_matches': (*_RECORDING_SOURCES, *_DOCUMENT_SOURCES, 'project'),
    'historical_recording_matches': ('youtube', 'govinfo', 'project'),
    'url_state': ('project',),
    'url_variants': ('project',),
    'bills': ('billstatus', 'congress_gov', 'cbo', 'house_votes', 'senate_votes', 'spicygov'),
    'bill_actions': ('billstatus', 'spicygov'),
    'roll_call_votes': ('house_votes', 'senate_votes', 'billstatus', 'spicygov'),
    'member_votes': ('house_votes', 'senate_votes', 'spicygov'),
    'nominations': ('congress_gov', 'senate_votes', 'spicygov'),
    'committees': ('congress_gov', 'spicygov'),
    'members': ('legislators', 'spicygov'),
    'rosters': ('house_members', 'senate_members', 'directory', 'legislators', 'spicygov'),
}


def _build_publisher_discovery(selected_tables: Sequence[str] | set[str]) -> dict[str, Any]:
    """Name each table's original publishers. DDK fills in the contract fingerprint."""
    selected = set(selected_tables)
    return {
        'schemaVersion': 1,
        'records': [
            {
                'target': {'kind': 'dataset', 'dataset': _normalize_port_alias(table)},
                'publishers': [
                    {'name': name, 'url': url} for name, url in (_PUBLISHERS[key] for key in _TABLE_SOURCES[table])
                ],
            }
            for table in sorted(ARCHIVE_TABLE_LAYERS)
            if table in selected
        ],
    }


_LINEAGE = 'urn:ddk:lineage:derivations'
_PRESETS = 'urn:ddk:read-presets'
_SEARCH_SOURCE_MAP = 'urn:ddk:search:source-map'
_LOOKUP_KEYS_EXT = 'urn:ddk:lookup-keys'
_SPICYENTITIES_PUBLIC_CATALOG_ID = 'urn:spicyentities:catalog:public'
_SPICYENTITIES_LOCAL_CATALOG_ID = 'urn:spicyentities:catalog'
_SPICYENTITIES_CATALOG_ID = _SPICYENTITIES_PUBLIC_CATALOG_ID
_DOCUMENT_SEARCH = {
    'archive-documents': {
        'dataset': 'detail',
        'searchCollection': 'ct',
        'keyFields': ['link_key'],
        'keyEncoding': 'hex',
        'sourceUrlField': 'saved_body',
        'allowSnippetFields': ['body'],
        'allowPageOffsetColumns': ['page_offsets'],
        'snippetSourceFields': {
            'title': ['title', 'filename', 'package_id'],
            'body': ['selected_text', 'description'],
        },
        'derivedFieldSources': {
            'source_url': ['saved_body', 'saved_suffix'],
            'cited_reference': ['selected_text', 'title'],
            'identifiers': ['package_id', 'link_key'],
            'archive_title': ['title'],
            'saved_body_sha256': ['saved_body'],
        },
    },
}
_CT_METADATA_SOURCE_TABLE = {
    'meetings': 'meetings',
    'videos': 'videos',
    'witnesses': 'witnesses',
    'bills': 'bills',
    'people': 'people',
    'organizations': 'organizations',
    'committee_records': 'committee_records',
    'nominations': 'nominations',
}


def _build_search_source_map(selected_tables: Sequence[str] | set[str]) -> dict[str, Any]:
    """Build ``urn:ddk:search:source-map`` entries for present CT archive and metadata tables."""
    selected = set(selected_tables)
    source_map: dict[str, Any] = {}
    if 'detail' in selected:
        source_map.update(deepcopy(_DOCUMENT_SEARCH))
    for source_id, table_name in _CT_METADATA_SOURCE_TABLE.items():
        if table_name in selected:
            source_map[source_id] = deepcopy(_CT_METADATA_SEARCH[source_id])
    return source_map

_LOOKUP_KEYS: tuple[dict[str, Any], ...] = (
    {'dataset': 'members', 'fields': ['bioguide_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one Member of Congress by official Bioguide ID.'},
    {'dataset': 'people', 'fields': ['person_key'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one CT witness person grouping by person_key.'},
    {'dataset': 'people', 'fields': ['bioguide_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup a Member-linked CT witness person grouping by Bioguide ID.'},
    {'dataset': 'witnesses', 'fields': ['witness_key'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one hearing witness appearance record by witness_key.'},
    {'dataset': 'witnesses', 'fields': ['event_id'], 'cardinality': 'one-to-many', 'meaning': 'List witness appearances recorded for one committee meeting event_id.'},
    {'dataset': 'organizations', 'fields': ['org_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one CT witness organization profile by org_id.'},
    {'dataset': 'organization_ids', 'fields': ['scheme', 'value'], 'cardinality': 'one-to-many', 'meaning': 'Resolve an external organization identifier (UEI, EIN, CIK, ROR, Wikidata, LDA) to CT org_id.'},
    {'dataset': 'meetings', 'fields': ['event_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one congressional committee hearing/meeting by event_id.'},
    {'dataset': 'bills', 'fields': ['bill_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one referenced congressional bill profile by bill_id.'},
    {'dataset': 'bills', 'fields': ['sponsor_bioguide_id'], 'cardinality': 'one-to-many', 'meaning': 'List archive-referenced bills sponsored by a Member Bioguide ID.'},
    {'dataset': 'nominations', 'fields': ['nomination_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one archive-referenced Senate nomination by nomination_id.'},
    {'dataset': 'committees', 'fields': ['system_code'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one House, Senate, or Joint committee by system_code.'},
    {'dataset': 'rosters', 'fields': ['bioguide_id'], 'cardinality': 'one-to-many', 'meaning': 'List committee roster assignments for a Member Bioguide ID.'},
    {'dataset': 'rosters', 'fields': ['system_code'], 'cardinality': 'one-to-many', 'meaning': 'List committee seat assignments for a committee system_code.'},
    {'dataset': 'roll_call_votes', 'fields': ['vote_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one recorded House or Senate roll-call vote by vote_id.'},
    {'dataset': 'member_votes', 'fields': ['vote_id'], 'cardinality': 'one-to-many', 'meaning': 'List individual Member ballots cast on one roll-call vote_id.'},
    {'dataset': 'member_votes', 'fields': ['bioguide_id'], 'cardinality': 'one-to-many', 'meaning': 'List recorded roll-call ballots cast by one Member Bioguide ID.'},
    {'dataset': 'detail', 'fields': ['link_key'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one archived document detail record by hex link_key.'},
)

# Tables whose rows only say that one thing goes with another. The viewer shows them inside
# the connections of the tables they join, not in the list of datasets.
_LINKING_TAG = 'kind:linking'
_LINKING_TABLES = frozenset({
    'organization_ids',
    'organization_redirects',
    'person_aliases',
    'recording_matches',
    'retired_links',
    'url_variants',
    'witness_key_map',
    'witness_organizations',
})

_TABLE_SCOPE_GUIDANCE: dict[str, dict[str, str]] = {
    'bills': {
        'usage': (
            "To find what became law, use stage = 'law', not a bill type. Joint resolutions (hjres and sjres) "
            'can become law, just like bills. The stages passed_both, cleared and presented mean both chambers '
            "have passed it but it isn't law yet. Don't go by public_law_number alone: H.R. 766 (119th "
            "Congress) shows law 119-120 but didn't become law. That law is S. 766."
        ),
        'limitations': (
            'Covers bills named in committee documents and meetings, bills related to those, and bills since the '
            '113th Congress (2013) that became law or had committee action beyond a referral, a cost estimate, a '
            'recorded vote or at least 10 cosponsors. The newest laws and actions can be missing. For a fuller and '
            'newer list, use the bills dataset in the SpicyGov catalog.'
        ),
    },
    'roll_call_votes': {
        'usage': (
            'Sort and filter by vote_day, which is written year first. The vote_date column is text as each '
            'chamber printed it, so sorting by it gives the wrong order.'
        ),
        'limitations': 'Covers House votes since 1990 and Senate votes since 2003. A few votes are missing.',
    },
    'member_votes': {
        'usage': (
            'To sort or filter by date, join to roll_call_votes on vote_id and use its vote_day column. The '
            'vote_date column here is text as each chamber printed it, so sorting by it gives the wrong order.'
        ),
        'limitations': 'Covers House votes since 1990 and Senate votes since 2003. A few votes are missing.',
    },
    'nominations': {
        'usage': (
            'A nomination missing here may still exist. For every nomination since 2003, use the '
            'nominations dataset in the SpicyGov catalog.'
        ),
        'limitations': (
            'Covers only nominations named in the committee documents and meetings in this catalog, '
            'mostly from the 118th and 119th Congresses (2023 onward).'
        ),
    },
}

_READ_PRESETS = (
    {
        'id': 'house-hearings', 'dataset': 'meetings', 'title': 'Recent House hearings',
        'columns': ['event_id', 'meeting_date', 'title'],
        'filters': [{'column': 'meeting_type', 'op': 'eq', 'value': 'HHRG'}],
        'sort': [{'column': 'meeting_date', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'recent-documents', 'dataset': 'list', 'title': 'Recently captured documents',
        'columns': ['title', 'filename', 'format', 'first_captured'],
        'filters': [{'column': 'hidden', 'op': 'eq', 'value': False}],
        'sort': [{'column': 'first_captured', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'pdf-documents', 'dataset': 'detail', 'title': 'PDF documents',
        'columns': ['link_key', 'title', 'filename', 'document_date'],
        'filters': [{'column': 'format', 'op': 'eq', 'value': 'pdf'}],
        'sort': [{'column': 'document_date', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'listed-witnesses', 'dataset': 'witnesses', 'title': 'Listed witnesses',
        'columns': ['event_id', 'name', 'position', 'organization'],
        'filters': [{'column': 'listing_status', 'op': 'eq', 'value': 'listed'}],
        'sort': [{'column': 'name', 'direction': 'asc'}], 'limit': 25,
    },
    {
        'id': 'frequent-witnesses', 'dataset': 'people', 'title': 'People at the most hearings',
        'columns': ['person_key', 'name', 'organization', 'hearing_count'],
        'sort': [{'column': 'hearing_count', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'represented-organizations', 'dataset': 'organizations',
        'title': 'Organizations with the most appearances',
        'columns': ['org_id', 'display_name', 'kind', 'appearance_count'],
        'sort': [{'column': 'appearance_count', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'recent-roll-calls', 'dataset': 'roll_call_votes',
        'title': 'Recent recorded roll-call votes',
        'columns': ['vote_id', 'congress', 'chamber', 'vote_day', 'question', 'result'],
        'sort': [{'column': 'vote_day', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'member-roster', 'dataset': 'members',
        'title': 'Members of Congress directory',
        'columns': ['bioguide_id', 'name'],
        'sort': [{'column': 'name', 'direction': 'asc'}], 'limit': 25,
    },
    {
        'id': 'recent-bills', 'dataset': 'bills',
        'title': 'Recently introduced archive-referenced bills',
        'columns': ['bill_id', 'title', 'sponsor_bioguide_id', 'introduced', 'stage'],
        'sort': [{'column': 'introduced', 'direction': 'desc'}], 'limit': 25,
    },
    {
        'id': 'recent-nominations', 'dataset': 'nominations',
        'title': 'Recent archive-referenced Senate nominations',
        'columns': ['nomination_id', 'organization', 'received', 'latest_action_date'],
        'sort': [{'column': 'received', 'direction': 'desc'}], 'limit': 25,
    },
)

_VALID_TABLE_LAYERS = frozenset({'original', 'source', 'extracted', 'linked', 'answers'})
_VALID_TABLE_ROLES = frozenset({'original', 'source_record', 'derived', 'evidence', 'application'})
_VALID_TABLE_ORIGINS = frozenset({'publisher', 'third_party', 'rule', 'human', 'model'})


@dataclass(frozen=True)
class TableLayerClassification:
    """Explicit L0-L4 layer, DDK role, and provenance origin for an archive table."""

    layer: str
    role: str
    origin: str

    def __post_init__(self) -> None:
        if self.layer not in _VALID_TABLE_LAYERS:
            raise ValueError(
                f'Invalid table layer {self.layer!r}; expected one of {sorted(_VALID_TABLE_LAYERS)}'
            )
        if self.role not in _VALID_TABLE_ROLES:
            raise ValueError(
                f'Invalid table role {self.role!r}; expected one of {sorted(_VALID_TABLE_ROLES)}'
            )
        if self.origin not in _VALID_TABLE_ORIGINS:
            raise ValueError(
                f'Invalid table origin {self.origin!r}; expected one of {sorted(_VALID_TABLE_ORIGINS)}'
            )
        if self.role == 'original' and self.origin not in {'publisher', 'third_party'}:
            raise ValueError(
                f"role='original' requires origin in ('publisher', 'third_party'), got {self.origin!r}"
            )


ARCHIVE_TABLE_LAYERS: dict[str, TableLayerClassification] = {
    # L0 Original (capture/recovery custody, playlist assets, and human recovery rejections)
    'caption_resources': TableLayerClassification('original', 'evidence', 'rule'),
    'corrections': TableLayerClassification('original', 'evidence', 'human'),
    'recoveries': TableLayerClassification('original', 'evidence', 'rule'),
    'sources': TableLayerClassification('original', 'evidence', 'rule'),
    'url_state': TableLayerClassification('original', 'evidence', 'rule'),
    'url_variants': TableLayerClassification('original', 'evidence', 'rule'),
    # L1 Source (1:1 publisher feeds, codebooks, rosters, channels, and channel upload caches)
    'bill_actions': TableLayerClassification('source', 'source_record', 'publisher'),
    'channels': TableLayerClassification('source', 'source_record', 'human'),
    'committees': TableLayerClassification('source', 'source_record', 'publisher'),
    'member_votes': TableLayerClassification('source', 'source_record', 'publisher'),
    'members': TableLayerClassification('source', 'source_record', 'third_party'),
    'roll_call_votes': TableLayerClassification('source', 'source_record', 'publisher'),
    'rosters': TableLayerClassification('source', 'source_record', 'publisher'),
    'videos': TableLayerClassification('source', 'source_record', 'publisher'),
    # L2 Extracted (single-source structural extraction from XML/packages/pages)
    'committee_records': TableLayerClassification('extracted', 'derived', 'rule'),
    'witnesses': TableLayerClassification('extracted', 'derived', 'rule'),
    # L3 Linked (cross-source canonical entities, legislative profiles, and reconciliation maps)
    'bills': TableLayerClassification('linked', 'derived', 'rule'),
    'detail': TableLayerClassification('linked', 'derived', 'rule'),
    'historical_recording_matches': TableLayerClassification('linked', 'evidence', 'rule'),
    'meetings': TableLayerClassification('linked', 'derived', 'rule'),
    'nominations': TableLayerClassification('linked', 'derived', 'rule'),
    'organization_ids': TableLayerClassification('linked', 'evidence', 'rule'),
    'organization_redirects': TableLayerClassification('linked', 'evidence', 'rule'),
    'organizations': TableLayerClassification('linked', 'derived', 'rule'),
    'people': TableLayerClassification('linked', 'derived', 'rule'),
    'person_aliases': TableLayerClassification('linked', 'evidence', 'rule'),
    'recording_matches': TableLayerClassification('linked', 'evidence', 'rule'),
    'recordings': TableLayerClassification('linked', 'derived', 'rule'),
    'retired_links': TableLayerClassification('linked', 'evidence', 'rule'),
    'witness_key_map': TableLayerClassification('linked', 'evidence', 'rule'),
    'witness_organizations': TableLayerClassification('linked', 'evidence', 'rule'),
    # L4 Answers (consumer-facing search/coverage views and release lookup indexes)
    'links': TableLayerClassification('answers', 'application', 'rule'),
    'list': TableLayerClassification('answers', 'application', 'rule'),
    'meeting_coverage': TableLayerClassification('answers', 'application', 'rule'),
    'urls': TableLayerClassification('answers', 'application', 'rule'),
}


def classify_table_layer(table_name: str) -> TableLayerClassification:
    """Return the validated L0-L4 classification for a canonical archive table, failing closed if unknown."""
    if table_name not in ARCHIVE_TABLE_LAYERS:
        raise KeyError(f'Unknown archive table for DDK layer classification: {table_name!r}')
    return ARCHIVE_TABLE_LAYERS[table_name]

DOCUMENTED_LIVE_SQL_DRIFT: dict[str, dict[str, Any]] = {
    table_name: {
        **(
            {
                'kind': 'extra_struct_fields',
                'field': spec['struct_column'],
                'extra_struct_fields': {name: kind for name, kind, *_ in spec['fields']},
            }
            if 'struct_column' in spec else
            {
                'kind': 'extra_columns',
                'extra_columns': {name: kind for name, kind, *_ in spec['fields']},
            }
        ),
        'note': spec['note'],
    }
    for table_name, spec in archive_odcs.PUBLISHED_PRODUCER_FIELDS.items()
}


class SchemaDriftError(ValueError):
    """Raised when observed Parquet schema drifts outside canonical contracts and documented SQL drift."""


class _FallbackCatalogError(RuntimeError):
    """Fallback error matching ``ddk.catalog_access.CatalogError`` when ``ddk`` is not installed."""

    def __init__(self, code: str, message: str):
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


def _catalog_error_cls() -> type[Exception]:
    try:
        mod = importlib.import_module('ddk.catalog_access')
        err = getattr(mod, 'CatalogError', None)
        if isinstance(err, type) and issubclass(err, Exception):
            return err
    except ImportError:
        pass
    return _FallbackCatalogError


def _load_ddk_publication() -> Any:
    """Lazily import ``ddk.publication`` so CT offline environments need no ``ddk`` package."""
    try:
        mod = importlib.import_module('ddk.publication')
    except ImportError as exc:
        raise RuntimeError(
            'ddk.publication is unavailable; install data-design-kit or add its src directory to PYTHONPATH'
        ) from exc
    if not hasattr(mod, 'build_external_generation_bundle'):
        raise RuntimeError('Imported ddk.publication does not expose build_external_generation_bundle')
    return mod


def ddk_bridge_available() -> bool:
    """Return True when ``ddk.publication`` external-generation bridge APIs are importable."""
    try:
        _load_ddk_publication()
    except RuntimeError:
        return False
    return True


def _safe_rel_path(value: str, *, label: str = 'key') -> str:
    if not isinstance(value, str) or not value or value.startswith('/') or '\\' in value:
        raise ValueError(f'Unsafe {label}: {value!r}')
    parts = value.split('/')
    if any(not p or p in {'.', '..'} or not _SAFE_PART_RE.fullmatch(p) for p in parts):
        raise ValueError(f'Unsafe {label} segment in {value!r}')
    return '/'.join(parts)


def _is_loopback_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(ip_obj, 'ipv4_mapped', None)
    if mapped is not None:
        return _is_loopback_ip(mapped)
    return bool(ip_obj.is_loopback)


def _is_disallowed_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_loopback: bool = False,
) -> bool:
    mapped = getattr(ip_obj, 'ipv4_mapped', None)
    if mapped is not None:
        return _is_disallowed_ip(mapped, allow_loopback=allow_loopback)
    if ip_obj.is_loopback:
        return not allow_loopback
    return bool(
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _is_loopback_host(host_clean: str, ip_literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None) -> bool:
    if ip_literal is not None:
        return _is_loopback_ip(ip_literal)
    return host_clean == 'localhost' or host_clean.endswith('.localhost')


def validate_public_origin(origin: str, *, allow_insecure_http: bool = False) -> str:
    """Validate and normalize the public HTTPS origin (or loopback HTTP/HTTPS when explicitly permitted)."""
    if not isinstance(origin, str) or not origin.strip():
        raise ValueError(f'public_origin must be a nonempty URL, got {origin!r}')
    raw = origin.strip()
    if '?' in raw or '#' in raw:
        raise ValueError(f'public_origin must not contain query or fragment: {origin!r}')
    parts = urlsplit(raw)
    if parts.username is not None or parts.password is not None or '@' in parts.netloc:
        raise ValueError(f'public_origin must not contain credentials: {origin!r}')
    if parts.query or parts.fragment:
        raise ValueError(f'public_origin must not contain query or fragment: {origin!r}')
    if parts.path not in {'', '/'}:
        raise ValueError(f'public_origin must not contain a path: {origin!r}')
    hostname = parts.hostname
    if not parts.netloc or not hostname:
        raise ValueError(f'public_origin requires host: {origin!r}')

    host_clean = hostname.strip('[]').lower()
    try:
        ip_literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(host_clean)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal, allow_loopback=allow_insecure_http):
            raise ValueError(f'public_origin resolves to disallowed IP {ip_literal}: {origin!r}')
    elif _is_loopback_host(host_clean, None) and not allow_insecure_http:
        raise ValueError(f'public_origin loopback host requires allow_insecure_http=True: {origin!r}')

    scheme = parts.scheme.lower()
    clean = raw.rstrip('/')
    if scheme == 'https':
        return clean
    if scheme == 'http':
        if allow_insecure_http and _is_loopback_host(host_clean, ip_literal):
            return clean
        raise ValueError(f'allow_insecure_http only permits loopback origins, got {origin!r}')
    raise ValueError(f'public_origin must use https (or loopback http with allow_insecure_http=True): {origin!r}')


def validate_sidecar_prefix(prefix: str) -> str:
    """Ensure sidecar prefix is safe and isolated from immutable archive releases and body_text SSOT."""
    clean = _safe_rel_path(prefix.strip('/'), label='sidecar_prefix')
    top = clean.split('/', 1)[0]
    if top in _RESERVED_ARCHIVE_PREFIXES:
        raise ValueError(
            f'sidecar_prefix {clean!r} must be isolated outside reserved prefixes {_RESERVED_ARCHIVE_PREFIXES!r}'
        )
    return clean


def _clean_etag(etag: Any) -> str | None:
    if etag is None:
        return None
    text = str(etag).strip()
    if text.startswith('W/'):
        text = text[2:].strip()
    text = text.strip('"')
    return text or None


def _http_status_from_client_error(exc: Exception) -> int | None:
    resp = getattr(exc, 'response', None)
    if not isinstance(resp, Mapping):
        return None
    err = resp.get('Error')
    if isinstance(err, Mapping):
        code = str(err.get('Code', ''))
        if code in {'404', 'NoSuchKey', 'NotFound'}:
            return 404
        if code in {'412', 'PreconditionFailed', 'ConditionalRequestConflict'}:
            return 412
    meta = resp.get('ResponseMetadata')
    if isinstance(meta, Mapping) and isinstance(meta.get('HTTPStatusCode'), int):
        return meta['HTTPStatusCode']
    return None


def _is_missing_object_error(exc: Exception) -> bool:
    return getattr(exc, 'code', None) == 'CATALOG-OBJECT-MISSING' or _http_status_from_client_error(exc) == 404


class _BotoSidecarStorage:
    """DDK ``ObjectStoragePort`` adapter over a boto3 client enforcing zero ``.parquet`` PUTs and prefix isolation."""

    def __init__(
        self,
        client: Any,
        *,
        bucket: str,
        sidecar_prefix: str = DEFAULT_SIDECAR_PREFIX,
        pointer_key: str | None = None,
        require_single_attempt: bool = True,
    ):
        if require_single_attempt:
            publication_client.require_publication_client(client)
        if not callable(getattr(client, 'head_object', None)):
            raise TypeError('S3/R2 publication client requires head_object')
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError(f'Invalid bucket: {bucket!r}')
        self.client = client
        self.bucket = bucket.strip()
        self.sidecar_prefix = validate_sidecar_prefix(sidecar_prefix)
        resolved_pointer = _safe_rel_path(pointer_key, label='pointer_key') if pointer_key else f'{self.sidecar_prefix}/current.json'
        if not resolved_pointer.startswith(f'{self.sidecar_prefix}/'):
            prefix_slash = f'{self.sidecar_prefix}/'
            raise ValueError(f'pointer_key {resolved_pointer!r} must reside inside isolated prefix {prefix_slash!r}')
        self.pointer_key = resolved_pointer
        self.put_keys: list[str] = []

    def _error(self, code: str, message: str) -> Exception:
        return _catalog_error_cls()(code, message)

    def head_object(self, key: str) -> dict[str, Any]:
        safe_key = _safe_rel_path(key)
        try:
            resp = self.client.head_object(Bucket=self.bucket, Key=safe_key)
        except Exception as exc:
            if _http_status_from_client_error(exc) == 404:
                raise self._error('CATALOG-OBJECT-MISSING', f'Remote object missing: {safe_key}') from exc
            raise
        return {
            'key': safe_key,
            'etag': _clean_etag(resp.get('ETag')),
            'size': resp.get('ContentLength'),
            'contentType': resp.get('ContentType'),
        }

    def get_bytes(
        self,
        key: str,
        *,
        byte_range: tuple[int, int] | None = None,
        if_match: str | None = None,
    ) -> bytes:
        safe_key = _safe_rel_path(key)
        kwargs: dict[str, Any] = {'Bucket': self.bucket, 'Key': safe_key}
        if byte_range is not None:
            start, end = byte_range
            if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start:
                raise ValueError(f'Invalid byte_range for {safe_key!r}: {byte_range!r}')
            kwargs['Range'] = f'bytes={start}-{end}'
        if if_match is not None:
            kwargs['IfMatch'] = _clean_etag(if_match) or if_match
        try:
            resp = self.client.get_object(**kwargs)
        except Exception as exc:
            status = _http_status_from_client_error(exc)
            if status == 404:
                raise self._error('CATALOG-OBJECT-MISSING', f'Remote object missing: {safe_key}') from exc
            if status == 412:
                raise self._error('CATALOG-UPSTREAM-MUTATED', f'Precondition failed reading {safe_key}') from exc
            raise
        body = resp['Body']
        try:
            return body.read()
        finally:
            close = getattr(body, 'close', None)
            if callable(close):
                close()

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = 'application/octet-stream',
        if_match: str | None = None,
        if_none_match: bool = False,
    ) -> dict[str, Any]:
        safe_key = _safe_rel_path(key)
        if safe_key.lower().endswith('.parquet'):
            raise ValueError(f'Zero-copy sidecar forbids writing Parquet objects: {safe_key!r}')
        if not safe_key.startswith(f'{self.sidecar_prefix}/'):
            prefix_slash = f'{self.sidecar_prefix}/'
            raise ValueError(
                f'Sidecar storage refuses write outside isolated prefix {prefix_slash!r}: {safe_key!r}'
            )
        if if_match is not None and if_none_match:
            raise ValueError('Cannot specify both if_match and if_none_match')
        payload = bytes(data)
        cache_control = 'no-store' if safe_key == self.pointer_key else 'public,max-age=31536000,immutable'
        kwargs: dict[str, Any] = {
            'Bucket': self.bucket,
            'Key': safe_key,
            'Body': payload,
            'ContentType': content_type,
            'CacheControl': cache_control,
        }
        if if_match is not None:
            kwargs['IfMatch'] = _clean_etag(if_match) or if_match
        if if_none_match:
            kwargs['IfNoneMatch'] = '*'
        try:
            resp = self.client.put_object(**kwargs)
        except Exception as exc:
            if _http_status_from_client_error(exc) == 412:
                raise self._error('CATALOG-REMOTE-CONFLICT', f'CAS precondition failed writing {safe_key}') from exc
            raise
        self.put_keys.append(safe_key)
        return {
            'key': safe_key,
            'etag': _clean_etag(resp.get('ETag')),
            'sha256': sha256(payload).hexdigest(),
            'bytes': len(payload),
        }


class _StorageRangeFile(io.RawIOBase):
    """Seekable HTTP/S3 byte-range reader so remote Parquet schema checks read footers only."""

    def __init__(self, storage: Any, remote_key: str):
        self.storage = storage
        self.remote_key = remote_key
        head = storage.head_object(remote_key)
        size = head.get('size')
        if type(size) is not int or size < 12:
            raise ValueError(f'Remote Parquet object {remote_key!r} requires valid byte size >= 12 in HEAD, got {size!r}')
        self.size = size
        self.pos = 0
        self._spans: list[tuple[int, int, bytes]] = []

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self.pos + offset
        elif whence == io.SEEK_END:
            target = self.size + offset
        else:
            raise OSError(f'Unsupported seek whence: {whence!r}')
        if target < 0:
            raise OSError('Negative seek position')
        self.pos = min(target, self.size)
        return self.pos

    def _read_interval(self, start: int, end_excl: int) -> bytes:
        if start >= end_excl:
            return b''
        for sp_start, sp_end, sp_buf in self._spans:
            if sp_start <= start and end_excl <= sp_end:
                return sp_buf[start - sp_start : end_excl - sp_start]
        fetched = self.storage.get_bytes(self.remote_key, byte_range=(start, end_excl - 1))
        self._spans.append((start, start + len(fetched), fetched))
        return fetched[: end_excl - start]

    def read(self, size: int | None = -1) -> bytes:
        if self.pos >= self.size or size == 0:
            return b''
        if size is None or size < 0:
            size = self.size - self.pos
        end_excl = min(self.size, self.pos + size)
        out = self._read_interval(self.pos, end_excl)
        self.pos = end_excl
        return out

    def readinto(self, b: Any) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n


def _load_json_input(source: Mapping[str, Any] | Path | str, *, label: str) -> dict[str, Any]:
    if isinstance(source, Mapping):
        return deepcopy(dict(source))
    if isinstance(source, (Path, str)):
        path = Path(source)
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError(f'{label} at {path} must be a JSON object')
        return data
    raise TypeError(f'{label} must be a mapping or file path, got {type(source).__name__}')


def resolve_release_manifest(
    manifest_or_dir: Mapping[str, Any] | Path | str,
    *,
    release_id: str | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Load an archive release ``manifest.json`` from a directory, file path, or mapping."""
    release_dir: Path | None = None
    if isinstance(manifest_or_dir, (Path, str)):
        p = Path(manifest_or_dir)
        if p.is_dir():
            release_dir = p
            manifest_path = p / 'manifest.json'
        else:
            manifest_path = p
            release_dir = p.parent
        manifest = _load_json_input(manifest_path, label='manifest.json')
    else:
        manifest = _load_json_input(manifest_or_dir, label='manifest')

    m_release_id = manifest.get('release_id')
    if not isinstance(m_release_id, str) or not _HEX64_RE.fullmatch(m_release_id):
        raise ValueError(f'Manifest requires 64-hex release_id, got {m_release_id!r}')
    if release_id is not None and release_id != m_release_id:
        raise ValueError(f'Manifest release_id {m_release_id!r} does not match expected {release_id!r}')
    files = manifest.get('files')
    if not isinstance(files, list) or not files:
        raise ValueError('Manifest requires a nonempty files list')
    return manifest, release_dir


def detect_capture_profile_v2(
    manifest: Mapping[str, Any],
    *,
    release_dir: Path | None = None,
    capture_profile: Mapping[str, Any] | Path | str | None = None,
    include_capture_eligibility: bool | None = None,
    storage: Any | None = None,
) -> dict[str, Any]:
    """Detect whether ``capture_profile.json`` v2 applies (`url_state` capture eligibility extension)."""
    if include_capture_eligibility is not None:
        enabled = bool(include_capture_eligibility)
        return {
            'version': 2 if enabled else None,
            'include_capture_eligibility': enabled,
            'source': 'explicit',
        }

    profile_obj: dict[str, Any] | None = None
    source: str | None = None
    if capture_profile is not None:
        profile_obj = _load_json_input(capture_profile, label='capture_profile')
        source = 'argument'
    elif isinstance(manifest.get('capture_profile'), Mapping):
        profile_obj = deepcopy(dict(manifest['capture_profile']))
        source = 'manifest'
    elif release_dir is not None and (release_dir / 'capture_profile.json').is_file():
        profile_obj = _load_json_input(release_dir / 'capture_profile.json', label='capture_profile.json')
        source = str(release_dir / 'capture_profile.json')
    elif storage is not None and callable(getattr(storage, 'get_bytes', None)):
        key = f'{PUBLIC_RELEASE_PREFIX}/{manifest["release_id"]}/capture_profile.json'
        try:
            raw = storage.get_bytes(key)
        except Exception as exc:
            if not _is_missing_object_error(exc):
                raise
            raw = None
        if raw is not None:
            parsed = json.loads(raw.decode('utf-8'))
            if not isinstance(parsed, dict):
                raise ValueError(f'Remote capture_profile.json at {key!r} must be a JSON object')
            profile_obj = parsed
            source = f'storage:{key}'

    version = profile_obj.get('version') if isinstance(profile_obj, dict) else None
    enabled = version == 2
    return {
        'version': version,
        'include_capture_eligibility': enabled,
        'source': source,
        'profile': profile_obj,
    }


def _find_manifest_detail_entry(manifest: Mapping[str, Any]) -> dict[str, Any] | None:
    for entry in manifest.get('files', []):
        if isinstance(entry, Mapping) and entry.get('name') == 'detail.parquet':
            return dict(entry)
    return None


def validate_body_text_ssot_binding(
    body_text_pointer: Mapping[str, Any] | Path | str | None,
    *,
    release_id: str,
    manifest: Mapping[str, Any],
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    allow_insecure_http: bool = False,
    pointer_key: str = body_text_export.load_definition()['pointer'],
    storage: Any | None = None,
    verify_storage_object: bool = False,
) -> dict[str, Any] | None:
    """Validate release binding for a ``BodyTextSSOT`` pointer (`ct-0a35`) without copying its Parquet."""
    if body_text_pointer is None:
        return None
    if not _HEX64_RE.fullmatch(release_id):
        raise ValueError(f'Invalid release_id for BodyTextSSOT binding: {release_id!r}')
    clean_origin = validate_public_origin(public_origin, allow_insecure_http=allow_insecure_http)

    if isinstance(body_text_pointer, Mapping):
        pointer = deepcopy(dict(body_text_pointer))
        resolved_pointer_ref = pointer_key
    elif isinstance(body_text_pointer, (Path, str)):
        p = Path(body_text_pointer)
        if p.is_file():
            pointer = _load_json_input(p, label='body_text pointer')
            resolved_pointer_ref = pointer_key
        elif isinstance(body_text_pointer, str) and storage is not None and callable(getattr(storage, 'get_bytes', None)):
            raw_key = _safe_rel_path(body_text_pointer, label='body_text_pointer')
            parsed_ptr = json.loads(storage.get_bytes(raw_key).decode('utf-8'))
            if not isinstance(parsed_ptr, dict):
                raise ValueError(f'Remote BodyTextSSOT pointer at {raw_key!r} must be a JSON object')
            pointer = parsed_ptr
            resolved_pointer_ref = raw_key
        else:
            raise FileNotFoundError(f'body_text pointer file not found: {body_text_pointer!r}')
    else:
        raise TypeError(f'body_text_pointer must be a mapping or file path, got {type(body_text_pointer).__name__}')

    if pointer.get('release_id') != release_id:
        raise ValueError(
            f'BodyTextSSOT pointer release_id {pointer.get("release_id")!r} does not bind to release {release_id!r}'
        )

    digest = pointer.get('sha256')
    key = pointer.get('key')
    byte_count = pointer.get('bytes')
    if not isinstance(digest, str) or not _HEX64_RE.fullmatch(digest):
        raise ValueError(f'BodyTextSSOT pointer requires 64-hex sha256, got {digest!r}')

    definition = body_text_export.load_definition()
    expected_key = f"{definition['prefix']}{digest}.parquet"
    if key != expected_key:
        raise ValueError(f'BodyTextSSOT pointer key {key!r} must equal {expected_key!r}')
    _safe_rel_path(key, label='body_text key')

    if type(byte_count) is not int or byte_count < 0:
        raise ValueError(f'BodyTextSSOT pointer bytes must be non-negative int, got {byte_count!r}')
    rows = pointer.get('rows')
    if rows is not None and (type(rows) is not int or rows < 0):
        raise ValueError(f'BodyTextSSOT pointer rows must be non-negative int, got {rows!r}')
    footer_sha256 = pointer.get('footer_sha256')
    if footer_sha256 is not None and (not isinstance(footer_sha256, str) or not _HEX64_RE.fullmatch(footer_sha256)):
        raise ValueError(f'BodyTextSSOT pointer footer_sha256 must be 64-hex, got {footer_sha256!r}')

    detail_entry = _find_manifest_detail_entry(manifest)
    if detail_entry is not None:
        expected_detail = {'sha256': detail_entry['sha256'], 'size': detail_entry['size']}
        if pointer.get('detail') != expected_detail:
            raise ValueError(
                f'BodyTextSSOT detail pin {pointer.get("detail")!r} disagrees with manifest detail.parquet {expected_detail!r}'
            )

    if verify_storage_object and storage is not None and callable(getattr(storage, 'head_object', None)):
        head = storage.head_object(key)
        if head.get('size') != byte_count:
            raise ValueError(f'BodyTextSSOT object {key} size {head.get("size")!r} disagrees with pointer {byte_count!r}')

    return {
        'ticket': CT_0A35_TICKET,
        'version': pointer.get('version'),
        'pointer_key': resolved_pointer_ref,
        'key': key,
        'public_url': f'{clean_origin}/{key}',
        'sha256': digest,
        'bytes': byte_count,
        'rows': rows,
        'footer_sha256': footer_sha256,
        'release_id': release_id,
        'detail': deepcopy(pointer.get('detail')),
        'selection': deepcopy(pointer.get('selection')),
        'coverage': deepcopy(pointer.get('coverage')),
        'serenedb': {
            'ticket': CT_0A35_TICKET,
            'release_id': release_id,
            'iterator': SERENEDB_ITERATOR_SYMBOL,
            'body_text_key': key,
            'body_text_sha256': digest,
            'body_text_url': f'{clean_origin}/{key}',
            'zero_copy_sidecar_only': True,
        },
    }


def _import_pyarrow() -> Any:
    import pyarrow as pa
    return pa


def _unwrap_dictionary_type(arrow_type: Any, pa: Any) -> Any:
    while pa.types.is_dictionary(arrow_type):
        arrow_type = arrow_type.value_type
    return arrow_type


def _matches_documented_arrow_type(arrow_type: Any, expected_kind: str, pa: Any) -> bool:
    unwrapped = _unwrap_dictionary_type(arrow_type, pa)
    if expected_kind == 'string':
        return bool(pa.types.is_string(unwrapped) or pa.types.is_large_string(unwrapped))
    if expected_kind == 'float64':
        return bool(pa.types.is_float64(unwrapped))
    return False


def _odcs_type_for_documented_kind(expected_kind: str) -> dict[str, Any]:
    if expected_kind == 'string':
        return {'logicalType': 'string', 'physicalType': 'Utf8'}
    if expected_kind == 'float64':
        return {'logicalType': 'number', 'logicalTypeOptions': {'format': 'f64'}, 'physicalType': 'Float64'}
    raise ValueError(f'Unsupported documented drift kind: {expected_kind!r}')


def _read_parquet_arrow_schema(
    parquet_source: Any,
    *,
    storage: Any | None = None,
    remote_key: str | None = None,
) -> Any:
    import pyarrow.parquet as pq

    if hasattr(parquet_source, 'names') and hasattr(parquet_source, 'field'):
        return parquet_source
    if isinstance(parquet_source, (Path, str)) and Path(parquet_source).is_file():
        return pq.read_schema(Path(parquet_source))
    if (
        storage is not None
        and remote_key is not None
        and callable(getattr(storage, 'head_object', None))
        and callable(getattr(storage, 'get_bytes', None))
    ):
        with _StorageRangeFile(storage, remote_key) as rf:
            return pq.ParquetFile(rf).schema_arrow
    raise FileNotFoundError(f'Cannot read Parquet schema from {parquet_source!r}')


def _find_schema_object_mut(contract: dict[str, Any], table_name: str) -> dict[str, Any]:
    schemas = contract.get('schema')
    if not isinstance(schemas, list) or not schemas:
        raise ValueError('ODCS contract must define nonempty schema list')
    for item in schemas:
        if isinstance(item, dict) and item.get('name') == table_name:
            return item
    if len(schemas) == 1 and isinstance(schemas[0], dict):
        return schemas[0]
    raise ValueError(f'ODCS contract has no schema object matching table {table_name!r}')


def _build_drift_annotated_contract(
    canonical_contract: Mapping[str, Any],
    *,
    table_name: str,
    divergences: Sequence[dict[str, Any]],
    canonical_issues: Sequence[str],
) -> dict[str, Any]:
    """Create a deep-copied ODCS contract annotated for documented SQL drift without mutating canonical."""
    contract = deepcopy(dict(canonical_contract))
    schema_obj = _find_schema_object_mut(contract, table_name)
    props = schema_obj.setdefault('properties', [])
    spec = DOCUMENTED_LIVE_SQL_DRIFT[table_name]

    if spec['kind'] == 'extra_columns':
        existing = {p.get('name') for p in props if isinstance(p, Mapping)}
        for div in divergences:
            col = div['column']
            if col in existing:
                continue
            props.append({
                'name': col,
                'required': False,
                **_odcs_type_for_documented_kind(div['type']),
                'description': f'Documented live producer SQL drift column ({spec["note"]})',
                'customProperties': [
                    {'property': 'documentedProducerSqlDrift', 'value': True},
                    {'property': 'absentFromCanonicalReleaseSchema', 'value': True},
                ],
            })
    elif spec['kind'] == 'extra_struct_fields':
        target_field = spec['field']
        for prop in props:
            if not isinstance(prop, dict) or prop.get('name') != target_field:
                continue
            items = prop.setdefault('items', {})
            nested_props = items.setdefault('properties', [])
            existing_nested = {np.get('name') for np in nested_props if isinstance(np, Mapping)}
            ordered_divs = sorted(
                divergences,
                key=lambda d: d['struct_index'] if isinstance(d.get('struct_index'), int) else len(nested_props),
            )
            for div in ordered_divs:
                sub = div['struct_field']
                if sub in existing_nested:
                    continue
                new_prop = {
                    'name': sub,
                    'required': False,
                    **_odcs_type_for_documented_kind(div['type']),
                    'description': f'Documented live producer SQL drift struct field ({spec["note"]})',
                    'customProperties': [
                        {'property': 'documentedProducerSqlDrift', 'value': True},
                        {'property': 'absentFromCanonicalReleaseSchema', 'value': True},
                    ],
                }
                idx_val = div.get('struct_index')
                if isinstance(idx_val, int) and 0 <= idx_val <= len(nested_props):
                    nested_props.insert(idx_val, new_prop)
                else:
                    nested_props.append(new_prop)
                existing_nested.add(sub)

            struct_orders = [tuple(d['struct_order']) for d in ordered_divs if isinstance(d.get('struct_order'), Sequence)]
            if struct_orders:
                if len(set(struct_orders)) != 1:
                    raise SchemaDriftError(f'Conflicting struct_order metadata on {table_name}.{target_field}[]')
                target_order = list(struct_orders[0])
                current_order = [np.get('name') for np in nested_props if isinstance(np, Mapping)]
                if current_order != target_order:
                    by_name = {np.get('name'): np for np in nested_props if isinstance(np, dict)}
                    if set(by_name) != set(target_order):
                        raise SchemaDriftError(
                            f'Annotated struct fields {current_order!r} do not match observed struct_order {target_order!r}'
                        )
                    items['properties'] = [by_name[name] for name in target_order]

    custom = schema_obj.setdefault('customProperties', [])
    if not isinstance(custom, list):
        custom = []
        schema_obj['customProperties'] = custom
    custom.extend([
        {'property': 'canonicalContractParity', 'value': 'divergent_documented_sql_extra_columns'},
        {'property': 'documentedProducerSqlDrift', 'value': list(divergences)},
        {'property': 'canonicalParityIssues', 'value': list(canonical_issues)},
    ])
    return contract


def _schema_object_from_contract(contract: Mapping[str, Any], table_name: str | None = None) -> dict[str, Any]:
    schemas = contract.get('schema')
    if not isinstance(schemas, list) or not schemas:
        raise ValueError('ODCS contract must define nonempty schema list')
    if table_name is not None:
        for item in schemas:
            if isinstance(item, Mapping) and item.get('name') == table_name:
                return dict(item)
    return dict(schemas[0])


def inspect_table_schema_parity(
    table_name: str,
    actual_source_or_schema: Any,
    canonical_contract: Mapping[str, Any],
    *,
    storage: Any | None = None,
    remote_key: str | None = None,
) -> dict[str, Any]:
    """Validate Parquet schema parity against canonical ODCS contract and handle the 3 documented SQL drifts."""
    schema_obj = _schema_object_from_contract(canonical_contract, table_name)
    pa = _import_pyarrow()
    actual_schema = _read_parquet_arrow_schema(actual_source_or_schema, storage=storage, remote_key=remote_key)

    canonical_issues = archive_odcs.compare_parquet_schema_parity(
        schema_obj,
        actual_schema,
        check_order=False,
        check_nullability=False,
        normalize_arrow_encodings=True,
    )
    if not canonical_issues:
        return {
            'table_name': table_name,
            'status': 'passed',
            'canonical_parity_passed': True,
            'canonical_issues': [],
            'documented_divergences': [],
            'contract_for_sidecar': deepcopy(dict(canonical_contract)),
        }

    drift_spec = DOCUMENTED_LIVE_SQL_DRIFT.get(table_name)
    if drift_spec is None:
        raise SchemaDriftError(
            f'Unexpected Parquet schema drift on {table_name!r}: {"; ".join(canonical_issues)}'
        )

    expected_schema = archive_odcs.odcs_object_to_arrow_schema(schema_obj, pa=pa)
    observed_divergences: list[dict[str, Any]] = []

    if drift_spec['kind'] == 'extra_columns':
        doc_cols = drift_spec['extra_columns']
        expected_names = set(expected_schema.names)
        actual_names = [f.name for f in actual_schema]
        extra_names = [name for name in actual_names if name not in expected_names]
        unexpected_extra = [name for name in extra_names if name not in doc_cols]
        if unexpected_extra or not extra_names:
            raise SchemaDriftError(
                f'Unexpected Parquet schema drift on {table_name!r}: {"; ".join(canonical_issues)}'
            )
        for name in extra_names:
            field_type = actual_schema.field(name).type
            expected_kind = doc_cols[name]
            if not _matches_documented_arrow_type(field_type, expected_kind, pa):
                raise SchemaDriftError(
                    f'Documented SQL drift column {table_name}.{name} has unexpected Arrow type {field_type!r} (expected {expected_kind})'
                )
            observed_divergences.append({
                'table_name': table_name,
                'column': name,
                'type': expected_kind,
                'observed_arrow_type': str(field_type),
                'source': 'producerSqlDriftInLiveRelease',
                'note': drift_spec['note'],
            })
        stripped_schema = pa.schema([f for f in actual_schema if f.name not in set(extra_names)])

    elif drift_spec['kind'] == 'extra_struct_fields':
        target_field = drift_spec['field']
        doc_subfields = drift_spec['extra_struct_fields']
        if target_field not in actual_schema.names:
            raise SchemaDriftError(
                f'Unexpected Parquet schema drift on {table_name!r}: missing {target_field!r}'
            )
        idx = actual_schema.get_field_index(target_field)
        list_field = actual_schema.field(idx)
        list_type = _unwrap_dictionary_type(list_field.type, pa)
        if not (pa.types.is_list(list_type) or pa.types.is_large_list(list_type)):
            raise SchemaDriftError(
                f'Unexpected Parquet schema drift on {table_name}.{target_field}: expected list, got {list_field.type!r}'
            )
        elem_field = list_type.value_field
        elem_type = elem_field.type
        if not pa.types.is_struct(elem_type):
            raise SchemaDriftError(
                f'Unexpected Parquet schema drift on {table_name}.{target_field}[]: expected struct, got {elem_type!r}'
            )

        canon_idx = expected_schema.get_field_index(target_field)
        canon_list_type = _unwrap_dictionary_type(expected_schema.field(canon_idx).type, pa)
        canon_struct_order = [sf.name for sf in canon_list_type.value_field.type]
        observed_struct_order = [sf.name for sf in elem_type]

        extra_sub = [(sub_idx, sf) for sub_idx, sf in enumerate(elem_type) if sf.name in doc_subfields]
        if not extra_sub:
            raise SchemaDriftError(
                f'Unexpected Parquet schema drift on {table_name!r}: {"; ".join(canonical_issues)}'
            )
        remaining_struct_order = [sf.name for sf in elem_type if sf.name not in doc_subfields]
        if remaining_struct_order != canon_struct_order:
            raise SchemaDriftError(
                f'Unexpected struct field order or drift on {table_name}.{target_field}[]: '
                f'remaining {remaining_struct_order!r} != canonical {canon_struct_order!r}'
            )

        for sub_idx, sf in extra_sub:
            expected_kind = doc_subfields[sf.name]
            if not _matches_documented_arrow_type(sf.type, expected_kind, pa):
                raise SchemaDriftError(
                    f'Documented SQL drift field {table_name}.{target_field}[].{sf.name} has unexpected Arrow type {sf.type!r}'
                )
            observed_divergences.append({
                'table_name': table_name,
                'field': f'{target_field}[]',
                'struct_field': sf.name,
                'struct_index': sub_idx,
                'struct_order': list(observed_struct_order),
                'type': expected_kind,
                'observed_arrow_type': str(sf.type),
                'source': 'producerSqlDriftInLiveRelease',
                'note': drift_spec['note'],
            })
        stripped_struct = pa.struct([sf for sf in elem_type if sf.name not in doc_subfields])
        stripped_elem = pa.field(elem_field.name, stripped_struct, nullable=elem_field.nullable)
        stripped_list_type = pa.large_list(stripped_elem) if pa.types.is_large_list(list_type) else pa.list_(stripped_elem)
        stripped_fields = [
            pa.field(f.name, stripped_list_type, nullable=f.nullable) if i == idx else f
            for i, f in enumerate(actual_schema)
        ]
        stripped_schema = pa.schema(stripped_fields)
    else:
        raise SchemaDriftError(f'Unsupported drift kind on {table_name!r}')

    remaining_issues = archive_odcs.compare_parquet_schema_parity(
        schema_obj,
        stripped_schema,
        check_order=False,
        check_nullability=False,
        normalize_arrow_encodings=True,
    )
    if remaining_issues:
        raise SchemaDriftError(
            f'Unexpected Parquet schema drift on {table_name!r} beyond documented SQL drift: {"; ".join(remaining_issues)}'
        )

    adjusted_contract = _build_drift_annotated_contract(
        canonical_contract,
        table_name=table_name,
        divergences=observed_divergences,
        canonical_issues=canonical_issues,
    )
    return {
        'table_name': table_name,
        'status': 'documented_sql_drift',
        'canonical_parity_passed': False,
        'canonical_issues': list(canonical_issues),
        'documented_divergences': observed_divergences,
        'contract_for_sidecar': adjusted_contract,
    }


def _divergence_signature(divergences: Sequence[Mapping[str, Any]]) -> frozenset[tuple[Any, ...]]:
    return frozenset(
        (
            d.get('column'),
            d.get('field'),
            d.get('struct_field'),
            d.get('struct_index'),
            tuple(d['struct_order']) if isinstance(d.get('struct_order'), Sequence) else None,
            d.get('type'),
        )
        for d in divergences
    )


def _format_semver_version(raw: Any) -> str:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return f'{raw}.0.0'
    if isinstance(raw, str):
        text = raw.strip()
        if re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:[-+][0-9A-Za-z.-]+)?', text):
            return text
        if text.isdigit():
            return f'{int(text)}.0.0'
    return '1.0.0'


def _manifest_table_name(entry: Mapping[str, Any], canonical_tables: Mapping[str, Any]) -> tuple[str, str] | None:
    filename = str(entry.get('name') or '')
    _safe_rel_path(filename, label='manifest file name')
    if not filename.endswith('.parquet'):
        return None
    if filename == 'export.parquet':
        raise ValueError('BodyTextSSOT export.parquet must not be packaged as a regular archive table')
    explicit = entry.get('table_name') or entry.get('table')
    if isinstance(explicit, str) and explicit:
        tname = explicit
    else:
        tname = PurePosixPath(filename).stem
    if tname not in canonical_tables:
        raise SchemaDriftError(f'Manifest Parquet object {filename!r} (table {tname!r}) has no canonical ODCS contract')
    return tname, filename


def _normalize_port_alias(table_name: str) -> str:
    return re.sub(r'[^a-z0-9-]+', '-', table_name.lower()).strip('-')


def _parse_ct_field_path(raw_field: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for part in raw_field.split('.'):
        if part.endswith('[]'):
            steps.append({'field': part[:-2]})
            steps.append({'each': True})
        else:
            steps.append({'field': part})
    return steps


def _odcs_pk_paths(schema_obj: Mapping[str, Any]) -> list[list[dict[str, Any]]] | None:
    primary = [
        prop
        for prop in (schema_obj.get('properties') or ())
        if isinstance(prop, Mapping) and prop.get('primaryKey') is True and isinstance(prop.get('name'), str)
    ]
    if not primary:
        return None
    ordered = sorted(primary, key=lambda prop: prop.get('primaryKeyPosition', -1))
    return [[{'field': str(prop['name'])}] for prop in ordered]


def _downgrade_ct_cardinality(
    raw_cardinality: str,
    src_paths: list[list[dict[str, Any]]],
    tgt_paths: list[list[dict[str, Any]]],
    src_pk: list[list[dict[str, Any]]] | None,
    tgt_pk: list[list[dict[str, Any]]] | None,
) -> str:
    card = raw_cardinality.replace('-', '_')
    if card not in {'one_to_one', 'one_to_many', 'many_to_one', 'many_to_many', 'unknown'}:
        card = 'many_to_many'
    if src_pk is not None and src_paths != src_pk:
        if card == 'one_to_one':
            card = 'many_to_one'
        elif card == 'one_to_many':
            card = 'many_to_many'
    if tgt_pk is not None and tgt_paths != tgt_pk:
        if card == 'one_to_one':
            card = 'one_to_many'
        elif card == 'many_to_one':
            card = 'many_to_many'
    return card


#: Links that only the catalog states. ``release-schema.json`` is part of the nightly's model definition, so a link
#: added there would stop the next full publish; these add no column and no check to the release. Counted on the live
#: release on 2026-12-26, as different values found: 440,457 of 551,164 source addresses, 69 of 69 corrected
#: addresses, 34,636 of 34,641 packages and 59 of 59 committee codes.
_CATALOG_ONLY_RELATIONSHIPS: tuple[dict[str, Any], ...] = tuple(
    {
        'id': rel_id,
        'source': {'table': source, 'fields': [field]},
        'target': {'table': target, 'fields': [key]},
        'cardinality': cardinality,
        'resolution': 'unresolved_allowed',
        'match': 'equal',
        'meaning': meaning,
    }
    for rel_id, source, field, target, key, cardinality, meaning in (
        ('source_capture_state', 'sources', 'url', 'url_state', 'requested_url', 'many-to-one',
         'What happened when this project tried to save the address. Some listed addresses were never tried.'),
        ('correction_capture_state', 'corrections', 'original_url', 'url_state', 'requested_url', 'many-to-one',
         'What happened when this project tried to save the original address.'),
        ('historical_match_document', 'historical_recording_matches', 'package_id', 'detail', 'package_id',
         'many-to-many', 'The hearing documents in the package that the recording was compared with.'),
        ('historical_match_committee', 'historical_recording_matches', 'committee_code', 'committees', 'system_code',
         'many-to-one', 'The committee that held the hearing.'),
    )
)


def _build_ddk_relationships(
    selected_tables: Sequence[str] | set[str],
    *,
    contracts_by_table: Mapping[str, Mapping[str, Any]],
    registry: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Translate the relationships of ``archive_schema``, and the catalog's own, for selected tables."""
    selected_set = set(selected_tables)
    schema = archive_schema.build_schema(registry=registry)
    pks_by_table = {
        tname: _odcs_pk_paths(_schema_object_from_contract(contracts_by_table[tname], tname))
        for tname in selected_set
        if tname in contracts_by_table
    }
    ddk_rels: list[dict[str, Any]] = []
    for rel in (*schema.get('relationships', ()), *_CATALOG_ONLY_RELATIONSHIPS):
        src = rel.get('source') or {}
        tgt = rel.get('target') or {}
        src_table = src.get('table')
        src_fields = list(src.get('fields') or ())
        if not src_table or src_table not in selected_set or not src_fields:
            continue
        if any(f == 'list_row' for f in src_fields):
            continue

        src_paths = [_parse_ct_field_path(f) for f in src_fields]
        raw_card = str(rel.get('cardinality') or 'many-to-many')

        if 'external' in tgt:
            ext_label = str(tgt['external']).strip()
            ext_slug = re.sub(r'[^a-z0-9-]+', '-', ext_label.lower()).strip('-') or 'external'
            ddk_rels.append({
                'id': f"urn:congressional-tech:relationship:{rel['id']}",
                'source': {
                    'dataset': _normalize_port_alias(src_table),
                    'paths': src_paths,
                },
                'target': {
                    'external': f'urn:congressional-tech:external:{ext_slug}',
                    'externalDataset': ext_label,
                },
                'match': 'equal',
                'cardinality': _downgrade_ct_cardinality(
                    raw_card, src_paths, [], pks_by_table.get(src_table), None,
                ),
                'scope': 'external',
                'resolution': 'external',
                'meaning': str(rel.get('meaning') or f'{src_table} links to external {ext_label}.'),
                'nulls': 'skip',
            })
            continue

        tgt_table = tgt.get('table')
        tgt_fields = list(tgt.get('fields') or ())
        if not tgt_table or tgt_table not in selected_set or not tgt_fields:
            continue
        if any(f == 'list_row' for f in tgt_fields):
            continue

        tgt_paths = [_parse_ct_field_path(f) for f in tgt_fields]
        raw_match = str(rel.get('match') or 'equal')
        if raw_match == 'equal':
            ddk_match = 'equal'
            rule_obj = None
        else:
            ddk_match = 'project_rule'
            rule_slug = re.sub(r'[^a-z0-9-]+', '-', raw_match.lower()).strip('-') or 'custom-rule'
            rule_obj = {'id': f'urn:congressional-tech:rule:{rule_slug}', 'version': '1.0.0'}

        raw_res = str(rel.get('resolution') or 'unresolved_allowed')
        resolution = raw_res if raw_res in {'required', 'unresolved_allowed'} else 'unresolved_allowed'

        rel_entry: dict[str, Any] = {
            'id': f"urn:congressional-tech:relationship:{rel['id']}",
            'source': {
                'dataset': _normalize_port_alias(src_table),
                'paths': src_paths,
            },
            'target': {
                'dataset': _normalize_port_alias(tgt_table),
                'paths': tgt_paths,
            },
            'match': ddk_match,
            'cardinality': _downgrade_ct_cardinality(
                raw_card,
                src_paths,
                tgt_paths,
                pks_by_table.get(src_table),
                pks_by_table.get(tgt_table),
            ),
            'scope': 'same_release',
            'resolution': resolution,
            'meaning': str(rel.get('meaning') or f'{src_table} references {tgt_table}.'),
            'nulls': 'skip',
        }
        if rule_obj is not None:
            rel_entry['rule'] = rule_obj
        ddk_rels.append(rel_entry)
    return ddk_rels


def _resolve_spicyentities_peer_binding(
    *,
    spicyentities_catalog_dir: Path | str | None = None,
    spicyentities_lock_sha256: str | None = None,
) -> tuple[Path | None, str | None]:
    """Validate and resolve optional SpicyEntities peer catalog directory and exact lock SHA-256."""
    if spicyentities_catalog_dir is None and spicyentities_lock_sha256 is None:
        return None, None
    resolved_dir: Path | None = None
    computed_lock: str | None = None
    if spicyentities_catalog_dir is not None:
        resolved_dir = Path(spicyentities_catalog_dir).expanduser().resolve(strict=True)
        lock_file = resolved_dir / 'catalog.lock.json'
        if not lock_file.is_file():
            raise FileNotFoundError(f'Missing catalog.lock.json in spicyentities_catalog_dir: {resolved_dir}')
        computed_lock = sha256(lock_file.read_bytes()).hexdigest()
    eff_lock = spicyentities_lock_sha256.strip().lower() if isinstance(spicyentities_lock_sha256, str) and spicyentities_lock_sha256.strip() else computed_lock
    if eff_lock is None or not _HEX64_RE.fullmatch(eff_lock):
        raise ValueError(f'spicyentities_lock_sha256 must be a 64-hex lowercase SHA-256, got {eff_lock!r}')
    if computed_lock is not None and eff_lock != computed_lock:
        raise ValueError(
            f'spicyentities_catalog_dir lock {computed_lock} does not match pinned spicyentities_lock_sha256 {eff_lock}'
        )
    return resolved_dir, eff_lock


def _build_spicyentities_peer_relationships(
    selected_tables: Sequence[str] | set[str],
    *,
    contracts_by_table: Mapping[str, Mapping[str, Any]],
    audience: str = 'public',
    use_flat_aliases: bool | None = None,
) -> list[dict[str, Any]]:
    """Build cross-catalog DDK relationships from CT tables into the SpicyEntities peer catalog.

    Uses DDK multi-predicate ``when.all`` discriminators so Bioguide joins carry true
    ``one_to_one`` / ``many_to_one`` cardinality against ``entity-identifiers`` (public) or
    ``linked/entity-identifiers`` (local) and witness appearances link to REF-085
    ``witness-appearance-decisions`` / ``answers/witness-appearance-decisions``.
    """
    flat = (audience == 'public') if use_flat_aliases is None else use_flat_aliases
    entity_identifiers_ds = 'entity-identifiers' if flat else 'linked/entity-identifiers'
    witness_decisions_ds = 'witness-appearance-decisions' if flat else 'answers/witness-appearance-decisions'
    selected_set = set(selected_tables)
    cols_by_table = {
        tname: {p['name'] for p in _schema_object_from_contract(contracts_by_table[tname], tname).get('properties', ())}
        for tname in selected_set
        if tname in contracts_by_table
    }
    bioguide_when = {
        'all': [
            {'field': 'entity_kind', 'equals': 'person'},
            {'field': 'source_system', 'equals': 'bioguide'},
        ]
    }
    specs = (
        ('members', 'bioguide_id', 'members-spicyentities-people', 'one_to_one',
         'Each Member of Congress Bioguide ID resolves to one canonical SpicyEntities person.'),
        ('people', 'bioguide_id', 'people-spicyentities-people', 'many_to_one',
         'Member-linked witness person groupings resolve to their canonical SpicyEntities person.'),
        ('rosters', 'bioguide_id', 'rosters-spicyentities-people', 'many_to_one',
         'Committee roster seat assignments resolve to their canonical SpicyEntities person.'),
        ('member_votes', 'bioguide_id', 'member-votes-spicyentities-people', 'many_to_one',
         'Individual roll-call ballots with Bioguide IDs resolve to their canonical SpicyEntities person.'),
        ('bills', 'sponsor_bioguide_id', 'bills-sponsor-spicyentities-people', 'many_to_one',
         'Archive-referenced bill sponsors resolve to their canonical SpicyEntities person.'),
    )
    rels: list[dict[str, Any]] = []
    for table_name, field_name, slug, cardinality, meaning in specs:
        if table_name not in selected_set or field_name not in cols_by_table.get(table_name, ()):
            continue
        rels.append({
            'id': f'urn:congressional-tech:relationship:{slug}',
            'source': {
                'dataset': _normalize_port_alias(table_name),
                'paths': [[{'field': field_name}]],
            },
            'target': {
                'catalog': 'spicyentities',
                'dataset': entity_identifiers_ds,
                'paths': [[{'field': 'source_identifier'}]],
                'when': deepcopy(bioguide_when),
            },
            'match': 'equal',
            'cardinality': cardinality,
            'scope': 'version_pair',
            'resolution': 'unresolved_allowed',
            'meaning': meaning,
            'nulls': 'skip',
        })
    if 'witnesses' in selected_set and 'witness_key' in cols_by_table.get('witnesses', ()):
        rels.append({
            'id': 'urn:congressional-tech:relationship:witnesses-spicyentities-ref085-decisions',
            'source': {
                'dataset': _normalize_port_alias('witnesses'),
                'paths': [[{'field': 'witness_key'}]],
            },
            'target': {
                'catalog': 'spicyentities',
                'dataset': witness_decisions_ds,
                'paths': [[{'field': 'witness_key'}]],
            },
            'match': 'equal',
            'cardinality': 'one_to_many',
            'scope': 'version_pair',
            'resolution': 'unresolved_allowed',
            'meaning': 'Witness appearances link to reviewed REF-085 witness-to-lobbyist resolution decisions in SpicyEntities.',
            'nulls': 'skip',
        })
    return rels


def _build_lookup_keys(
    table_descriptors: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Build normalized ``urn:ddk:lookup-keys`` entries for selected tables and present columns."""
    cols_by_table = {
        str(td['table_name']): {
            p['name']
            for p in _schema_object_from_contract(td['contract'], str(td['table_name'])).get('properties', ())
        }
        for td in table_descriptors
    }
    out: list[dict[str, Any]] = []
    for entry in _LOOKUP_KEYS:
        tname = entry['dataset']
        tcols = cols_by_table.get(tname)
        if not tcols or not all(f in tcols for f in entry['fields']):
            continue
        out.append({
            'dataset': _normalize_port_alias(tname),
            'fields': list(entry['fields']),
            'cardinality': entry['cardinality'],
            'meaning': entry['meaning'],
        })
    return out


def _enrich_contract_concept_descriptions(
    contract: dict[str, Any],
    *,
    concept_meta: Mapping[str, Mapping[str, Any]] = archive_odcs.CANONICAL_CONCEPTS,
) -> None:
    """Attach canonical ``conceptDescription`` entries onto deep-copied sidecar ODCS contracts."""

    def _walk(node: dict[str, Any]) -> None:
        cp_list = node.get('customProperties')
        if isinstance(cp_list, list):
            concept_urn = next(
                (
                    str(cp.get('value')).strip()
                    for cp in cp_list
                    if isinstance(cp, Mapping)
                    and cp.get('vendor') == 'ddk'
                    and cp.get('property') == 'concept'
                    and isinstance(cp.get('value'), str)
                    and cp.get('value').strip()
                ),
                None,
            )
            has_desc = any(
                isinstance(cp, Mapping) and cp.get('vendor') == 'ddk' and cp.get('property') == 'conceptDescription'
                for cp in cp_list
            )
            if concept_urn and not has_desc:
                desc = (concept_meta.get(concept_urn) or {}).get('description')
                if isinstance(desc, str) and desc.strip():
                    cp_list.append({
                        'vendor': 'ddk',
                        'property': 'conceptDescription',
                        'value': desc.strip(),
                    })
        if isinstance(node.get('items'), dict):
            _walk(node['items'])
        if isinstance(node.get('properties'), list):
            for child in node['properties']:
                if isinstance(child, dict):
                    _walk(child)

    for entry in contract.get('schema') or ():
        if isinstance(entry, dict):
            for prop in entry.get('properties') or ():
                if isinstance(prop, dict):
                    _walk(prop)


def _extract_descriptor_concept_iris(tables: Sequence[Mapping[str, Any]]) -> list[str]:
    found: set[str] = set()

    def _walk(node: Mapping[str, Any]) -> None:
        for cp in node.get('customProperties') or ():
            if (
                isinstance(cp, Mapping)
                and cp.get('vendor') == 'ddk'
                and cp.get('property') == 'concept'
                and isinstance(cp.get('value'), str)
                and cp.get('value').strip()
            ):
                found.add(cp['value'].strip())
        items = node.get('items')
        if isinstance(items, Mapping):
            _walk(items)
        props = node.get('properties')
        if isinstance(props, Sequence):
            for child in props:
                if isinstance(child, Mapping):
                    _walk(child)

    for t in tables:
        contract = t.get('contract')
        if not isinstance(contract, Mapping):
            continue
        for entry in contract.get('schema') or ():
            if isinstance(entry, Mapping):
                for prop in entry.get('properties') or ():
                    if isinstance(prop, Mapping):
                        _walk(prop)
    return sorted(found)


def _build_odps_product(
    *,
    release_id: str,
    table_contracts: Sequence[tuple[str, Mapping[str, Any]]],
    schema_version: Any,
    capture_profile_version: int | None,
    include_capture_eligibility: bool,
    body_text_binding: Mapping[str, Any] | None,
    parity_summary: Mapping[str, Any],
    public_origin: str,
    sidecar_prefix: str,
) -> dict[str, Any]:
    output_ports = [
        {
            'name': _normalize_port_alias(tname),
            'version': str(contract.get('version') or '1.0.0'),
            'contractId': str(contract.get('id') or f'urn:congressional-tech:archive:table:{tname}'),
        }
        for tname, contract in table_contracts
    ]
    verified_statements = [
        {
            'question': 'How are archive Parquet payloads referenced by this DDK catalog?',
            'answer': (
                f'Zero-copy sidecar under {sidecar_prefix}/ pinning directly to immutable Parquet objects '
                f'under {PUBLIC_RELEASE_PREFIX}/{release_id}/ at {public_origin} without copying archive .parquet or export.parquet bytes.'
            ),
            'tags': ['zero-copy', 'release-binding', f'release:{release_id}'],
        },
        {
            'question': 'What capture profile schema governs url_state in this release?',
            'answer': (
                f'capture_profile.json version={capture_profile_version!r} '
                f'(include_capture_eligibility={include_capture_eligibility}).'
            ),
            'tags': ['capture-profile', 'odcs'],
        },
    ]
    if parity_summary['documented_sql_drift_tables']:
        verified_statements.append({
            'question': 'Do any tables in this release exhibit known producer SQL extra-column drift vs canonical release-schema.json?',
            'answer': (
                'Documented producer SQL drift observed without faking canonical parity on tables: '
                + ', '.join(parity_summary['documented_sql_drift_tables'])
            ),
            'tags': ['schema-drift', 'producer-sql-drift'],
        })
    constraints = [
        {
            'constraint': f'Immutable archive release_id MUST equal {release_id} across all tables.',
            'tags': ['release-binding'],
        },
        {
            'constraint': 'Sidecar publication MUST emit zero .parquet object writes.',
            'tags': ['zero-copy'],
        },
    ]
    instructions = [
        f'Read archive tables directly via HTTPS URLs under {public_origin}/{PUBLIC_RELEASE_PREFIX}/{release_id}/.',
    ]
    if body_text_binding is not None:
        bt_key = body_text_binding['key']
        bt_sha = body_text_binding['sha256']
        bt_bytes = body_text_binding['bytes']
        bt_rows = body_text_binding.get('rows')
        instructions.append(
            f'Use ct-0a35 SereneDB/BodyTextSSOT corpus bound to release {release_id}: '
            f'{public_origin}/{bt_key} (sha256={bt_sha}, bytes={bt_bytes}, rows={bt_rows}, '
            f'iterator={SERENEDB_ITERATOR_SYMBOL}).'
        )
        verified_statements.append({
            'question': 'Which BodyTextSSOT / SereneDB (ct-0a35) snapshot is bound to this archive release?',
            'answer': (
                f'ct-0a35 BodyTextSSOT pointer {body_text_binding["pointer_key"]} binds release {release_id} '
                f'to {bt_key} (sha256={bt_sha}, bytes={bt_bytes}, rows={bt_rows}) via {SERENEDB_ITERATOR_SYMBOL} without copying export.parquet.'
            ),
            'tags': [CT_0A35_TICKET, 'body-text-ssot', 'serenedb', f'release:{release_id}'],
        })
        constraints.append({
            'constraint': f'BodyTextSSOT ({CT_0A35_TICKET}) sha256 {bt_sha} and key {bt_key} MUST only be paired with release {release_id}.',
            'tags': [CT_0A35_TICKET, 'body-text-ssot', 'serenedb'],
        })

    custom_properties: list[dict[str, Any]] = [
        {'property': 'archiveReleaseId', 'value': release_id},
        {'property': 'sidecarPrefix', 'value': sidecar_prefix},
        {'property': 'zeroCopySidecar', 'value': True},
        {'property': 'captureProfileVersion', 'value': capture_profile_version},
        {'property': 'includeCaptureEligibility', 'value': include_capture_eligibility},
        {'property': 'canonicalSchemaParityStatus', 'value': parity_summary['status']},
        {'property': 'documentedProducerSqlDriftTables', 'value': list(parity_summary['documented_sql_drift_tables'])},
    ]
    if body_text_binding is not None:
        custom_properties.append({'property': 'bodyTextSsot', 'value': deepcopy(body_text_binding)})
        custom_properties.append({'property': 'sereneDbBinding', 'value': deepcopy(body_text_binding['serenedb'])})

    return {
        'apiVersion': 'v1.1.0',
        'kind': 'DataProduct',
        'id': f'urn:congressional-tech:product:archive:{release_id[:16]}',
        'name': 'Congressional Tech Archive',
        'version': _format_semver_version(schema_version),
        'status': 'published',
        'domain': 'congressional-tech',
        'description': {
            'purpose': (
                f'Zero-copy DDK and Apache Iceberg v2 publication sidecar for Congressional Tech archive release {release_id}.'
            ),
            'usage': 'Query immutable Parquet release objects or consume Iceberg v2/DCAT/JSON-LD discovery sidecars.',
            'limitations': (
                'Sidecar never duplicates archive .parquet or BodyTextSSOT export.parquet payloads; '
                'any documented producer SQL extra columns are reported explicitly without claiming canonical parity.'
            ),
        },
        'outputPorts': output_ports,
        'context': {
            'instructions': ' '.join(instructions),
            'verifiedStatements': verified_statements,
            'constraints': constraints,
        },
        'customProperties': custom_properties,
    }


def build_sidecar_descriptor(
    manifest_or_dir: Mapping[str, Any] | Path | str,
    *,
    release_id: str | None = None,
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    sidecar_prefix: str = DEFAULT_SIDECAR_PREFIX,
    bucket: str = DEFAULT_BUCKET,
    body_text_pointer: Mapping[str, Any] | Path | str | None = None,
    capture_profile: Mapping[str, Any] | Path | str | None = None,
    include_capture_eligibility: bool | None = None,
    tables: Sequence[str] | None = None,
    allow_insecure_http: bool = False,
    storage: Any | None = None,
    verify_local_schemas: bool = True,
    verify_storage_schemas: bool = False,
    verify_body_text_storage: bool = False,
    observed_at: str | None = None,
    local_parquet_paths: Mapping[str, Path | str] | None = None,
    audience: str = 'public',
    spicyentities_catalog_dir: Path | str | None = None,
    spicyentities_lock_sha256: str | None = None,
) -> dict[str, Any]:
    """Deterministically build a zero-copy DDK external-generation descriptor and parity report."""
    manifest, release_dir = resolve_release_manifest(manifest_or_dir, release_id=release_id)
    eff_release_id = str(manifest['release_id'])
    clean_origin = validate_public_origin(public_origin, allow_insecure_http=allow_insecure_http)
    clean_prefix = validate_sidecar_prefix(sidecar_prefix)
    if not isinstance(bucket, str) or not bucket.strip():
        raise ValueError(f'bucket must be a nonempty string, got {bucket!r}')
    clean_bucket = bucket.strip()

    profile_info = detect_capture_profile_v2(
        manifest,
        release_dir=release_dir,
        capture_profile=capture_profile,
        include_capture_eligibility=include_capture_eligibility,
        storage=storage,
    )
    eff_capture_eligibility = bool(profile_info['include_capture_eligibility'])

    def read_release_schema(name: str) -> bytes:
        path = release_dir / name if release_dir is not None else None
        if path is not None and path.is_file():
            return path.read_bytes()
        get_bytes = getattr(storage, 'get_bytes', None)
        if callable(get_bytes):
            return get_bytes(f'{PUBLIC_RELEASE_PREFIX}/{eff_release_id}/{name}')
        raise FileNotFoundError(f'Release manifest lists {name}, but it is unavailable locally and no storage reader was provided')

    registry = archive_odcs.read_published_release_schema(manifest, read_release_schema)
    contracts_bundle = archive_odcs.export_odcs_contracts(
        registry=registry,
        include_capture_eligibility=eff_capture_eligibility,
        include_published_producer_fields=registry is not None,
    )
    canonical_tables: dict[str, dict[str, Any]] = contracts_bundle['table_contracts']

    body_text_binding = validate_body_text_ssot_binding(
        body_text_pointer,
        release_id=eff_release_id,
        manifest=manifest,
        public_origin=clean_origin,
        allow_insecure_http=allow_insecure_http,
        storage=storage,
        verify_storage_object=verify_body_text_storage,
    )

    selected_filter = set(tables) if tables is not None else None
    grouped_members: dict[str, list[tuple[Mapping[str, Any], str]]] = {}
    for entry in manifest['files']:
        if not isinstance(entry, Mapping):
            raise ValueError(f'Invalid manifest file entry: {entry!r}')
        parsed_entry = _manifest_table_name(entry, canonical_tables)
        if parsed_entry is None:
            continue
        tname, filename = parsed_entry
        if selected_filter is not None and tname not in selected_filter:
            continue
        grouped_members.setdefault(tname, []).append((entry, filename))

    if selected_filter is not None:
        missing_tables = sorted(selected_filter - set(grouped_members))
        if missing_tables:
            raise ValueError(f'Requested tables missing from manifest: {missing_tables!r}')
    if not grouped_members:
        raise ValueError('No archive Parquet tables selected from manifest')

    explicit_local_paths = {k: Path(v) for k, v in (local_parquet_paths or {}).items()}
    table_descriptors: list[dict[str, Any]] = []
    parity_by_table: dict[str, dict[str, Any]] = {}
    documented_drift_tables: list[str] = []
    resolved_local_paths: dict[str, str] = {}

    for tname in sorted(grouped_members):
        canonical_contract = canonical_tables[tname]
        contract_for_sidecar = deepcopy(canonical_contract)
        table_parity: dict[str, Any] = {
            'table_name': tname,
            'status': 'not_verified_locally',
            'canonical_parity_passed': None,
            'canonical_issues': [],
            'documented_divergences': [],
        }
        verified_shard = False

        members_desc: list[dict[str, Any]] = []
        entries_sorted = sorted(grouped_members[tname], key=lambda item: item[1])
        multi = len(entries_sorted) > 1
        for idx, (entry, filename) in enumerate(entries_sorted):
            remote_key = f'{PUBLIC_RELEASE_PREFIX}/{eff_release_id}/{filename}'
            sha = entry.get('sha256')
            size = entry.get('size')
            rows = entry.get('rows')
            if not isinstance(sha, str) or not _HEX64_RE.fullmatch(sha):
                raise ValueError(f'Manifest file {filename!r} requires 64-hex sha256, got {sha!r}')
            if type(size) is not int or size <= 0:
                raise ValueError(f'Manifest file {filename!r} requires positive int size, got {size!r}')
            if type(rows) is not int or rows < 0:
                raise ValueError(f'Manifest file {filename!r} requires non-negative int rows, got {rows!r}')
            md5_hex = entry.get('md5')
            if md5_hex is not None and (not isinstance(md5_hex, str) or not _HEX32_RE.fullmatch(md5_hex)):
                raise ValueError(f'Manifest file {filename!r} requires 32-hex md5, got {md5_hex!r}')
            footer_sha = entry.get('footer_sha256')
            if footer_sha is not None and (not isinstance(footer_sha, str) or not _HEX64_RE.fullmatch(footer_sha)):
                raise ValueError(f'Manifest file {filename!r} requires 64-hex footer_sha256, got {footer_sha!r}')

            member_dict: dict[str, Any] = {
                'remote_key': remote_key,
                'url': f'{clean_origin}/{remote_key}',
                'sha256': sha,
                'size': size,
                'rows': rows,
                'output_name': f'{tname}__{idx}' if multi else tname,
                'allow_insecure_http': allow_insecure_http,
            }
            if md5_hex is not None:
                member_dict['md5'] = md5_hex
            if footer_sha is not None:
                member_dict['footer_sha256'] = footer_sha
            members_desc.append(member_dict)

            candidate_path: Path | None = None
            if remote_key in explicit_local_paths:
                candidate_path = explicit_local_paths[remote_key]
            elif release_dir is not None and (release_dir / filename).is_file():
                candidate_path = release_dir / filename
            if candidate_path is not None:
                resolved_local_paths[remote_key] = str(candidate_path)

            if verify_local_schemas and candidate_path is not None:
                checked = inspect_table_schema_parity(tname, candidate_path, canonical_contract)
            elif verify_storage_schemas and storage is not None:
                checked = inspect_table_schema_parity(
                    tname, remote_key, canonical_contract, storage=storage, remote_key=remote_key,
                )
            else:
                checked = None

            if checked is not None:
                if verified_shard:
                    if (
                        checked['status'] != table_parity['status']
                        or _divergence_signature(checked['documented_divergences'])
                        != _divergence_signature(table_parity['documented_divergences'])
                    ):
                        raise SchemaDriftError(f'Inconsistent shard schemas on table {tname!r}')
                elif idx > 0:
                    raise SchemaDriftError(f'Partial shard verification missing earlier shards on table {tname!r}')
                verified_shard = True
                table_parity = {k: v for k, v in checked.items() if k != 'contract_for_sidecar'}
                contract_for_sidecar = checked['contract_for_sidecar']
            elif verified_shard:
                raise SchemaDriftError(f'Partial shard verification missing later shard {filename!r} on table {tname!r}')

        if table_parity['status'] == 'documented_sql_drift':
            documented_drift_tables.append(tname)

        classification = classify_table_layer(tname)
        _enrich_contract_concept_descriptions(contract_for_sidecar)
        scope_guidance = _TABLE_SCOPE_GUIDANCE.get(tname)
        if scope_guidance:
            desc_obj = contract_for_sidecar.setdefault('description', {})
            if isinstance(desc_obj, dict):
                desc_obj['usage'] = scope_guidance['usage']
                desc_obj['limitations'] = scope_guidance['limitations']
        if tname in _LINKING_TABLES:
            contract_for_sidecar['tags'] = [*(contract_for_sidecar.get('tags') or ()), _LINKING_TAG]
        parity_by_table[tname] = table_parity
        table_descriptors.append({
            'table_name': tname,
            'contract_object': tname,
            'contract': contract_for_sidecar,
            'members': members_desc,
            'layer': classification.layer,
            'role': classification.role,
            'origin': classification.origin,
            'normalize_arrow_encodings': True,
            'check_column_order': False,
            'canonical_parity_status': table_parity['status'],
            'canonical_parity_passed': table_parity['canonical_parity_passed'],
            'documented_divergences': list(table_parity['documented_divergences']),
        })

    if any(v['status'] == 'documented_sql_drift' for v in parity_by_table.values()):
        overall_parity_status = 'documented_sql_drift'
        overall_canonical_passed = False
    elif all(v['status'] == 'passed' for v in parity_by_table.values()):
        overall_parity_status = 'passed'
        overall_canonical_passed = True
    else:
        overall_parity_status = 'unverified_remote_metadata_only'
        overall_canonical_passed = None

    parity_summary = {
        'status': overall_parity_status,
        'canonical_parity_passed': overall_canonical_passed,
        'total_tables': len(table_descriptors),
        'passed_tables': sorted(t for t, v in parity_by_table.items() if v['status'] == 'passed'),
        'documented_sql_drift_tables': sorted(documented_drift_tables),
        'unverified_tables': sorted(t for t, v in parity_by_table.items() if v['status'] == 'not_verified_locally'),
        'tables': parity_by_table,
    }

    sidecar_contracts_by_table = {td['table_name']: td['contract'] for td in table_descriptors}
    ddk_relationships = _build_ddk_relationships(
        list(sidecar_contracts_by_table),
        contracts_by_table=sidecar_contracts_by_table,
        registry=registry,
    )
    se_dir, se_lock = _resolve_spicyentities_peer_binding(
        spicyentities_catalog_dir=spicyentities_catalog_dir,
        spicyentities_lock_sha256=spicyentities_lock_sha256,
    )
    if audience not in {'public', 'local'}:
        raise ValueError(f"audience must be 'public' or 'local', got {audience!r}")
    ddk_imports: dict[str, dict[str, Any]] = {}
    if se_lock is not None:
        se_catalog_id = (
            _SPICYENTITIES_PUBLIC_CATALOG_ID if audience == 'public' else _SPICYENTITIES_LOCAL_CATALOG_ID
        )
        se_flat_aliases: bool | None = None
        if se_dir is not None and (se_dir / 'catalog.ddk.json').is_file():
            try:
                se_cat = json.loads((se_dir / 'catalog.ddk.json').read_text(encoding='utf-8'))
                if isinstance(se_cat, Mapping):
                    if isinstance(se_cat.get('id'), str) and se_cat['id'].strip():
                        se_catalog_id = se_cat['id'].strip()
                    ds_aliases = {
                        d.get('alias') for d in (se_cat.get('datasets') or ()) if isinstance(d, Mapping)
                    }
                    if 'entity-identifiers' in ds_aliases:
                        se_flat_aliases = True
                    elif 'linked/entity-identifiers' in ds_aliases:
                        se_flat_aliases = False
            except (OSError, ValueError):
                pass
        ddk_imports['spicyentities'] = {
            'id': se_catalog_id,
            'audience': audience,
            'lockSha256': se_lock,
        }
        ddk_relationships.extend(
            _build_spicyentities_peer_relationships(
                list(sidecar_contracts_by_table),
                contracts_by_table=sidecar_contracts_by_table,
                audience=audience,
                use_flat_aliases=se_flat_aliases,
            )
        )

    extensions: dict[str, Any] = {}
    search_source_map = _build_search_source_map(grouped_members)
    if search_source_map:
        extensions[_SEARCH_SOURCE_MAP] = search_source_map
    lookup_keys = _build_lookup_keys(table_descriptors)
    if lookup_keys:
        extensions[_LOOKUP_KEYS_EXT] = lookup_keys
    extensions[_DISCOVERY] = _build_publisher_discovery(grouped_members)

    product = _build_odps_product(
        release_id=eff_release_id,
        table_contracts=[(td['table_name'], td['contract']) for td in table_descriptors],
        schema_version=manifest.get('schema_version', '1'),
        capture_profile_version=profile_info['version'],
        include_capture_eligibility=eff_capture_eligibility,
        body_text_binding=body_text_binding,
        parity_summary=parity_summary,
        public_origin=clean_origin,
        sidecar_prefix=clean_prefix,
    )

    descriptor: dict[str, Any] = {
        'schema_version': DEFAULT_SCHEMA_VERSION,
        'dataset': DEFAULT_DATASET,
        'catalog_id': DEFAULT_CATALOG_ID,
        'project_id': DEFAULT_PROJECT_ID,
        'version': _format_semver_version(manifest.get('schema_version', 1)),
        'authority': DEFAULT_AUTHORITY_ID,
        'purpose': 'zero-copy-public-sidecar',
        'audience': audience,
        'release_id': eff_release_id,
        'base_url': clean_origin,
        'bucket': clean_bucket,
        'sidecar_prefix': clean_prefix,
        'public_release_prefix': f'{PUBLIC_RELEASE_PREFIX}/{eff_release_id}',
        'zero_copy': True,
        'normalize_arrow_encodings': True,
        'check_column_order': False,
        'capture_profile': {
            'version': profile_info['version'],
            'include_capture_eligibility': eff_capture_eligibility,
            'source': profile_info['source'],
        },
        'body_text_ssot': body_text_binding,
        'ct_0a35_binding': deepcopy(body_text_binding['serenedb']) if body_text_binding is not None else None,
        'product': product,
        'parity_summary': parity_summary,
        'local_parquet_paths': resolved_local_paths,
        'relationships': ddk_relationships,
        **({'imports': ddk_imports} if ddk_imports else {}),
        **({'spicyentities_catalog_dir': str(se_dir)} if se_dir is not None else {}),
        'derivations': [
            {'upstream': _normalize_port_alias(source), 'downstream': _normalize_port_alias(target)}
            for source, target in _DERIVATIONS
            if source in grouped_members and target in grouped_members
        ],
        'read_presets': [
            {**deepcopy(p), 'dataset': _normalize_port_alias(p['dataset'])}
            for p in _READ_PRESETS
            if p['dataset'] in grouped_members
        ],
        # Live Worker search uses its searchSourceMap registration. The descriptor records
        # the same canonical map + urn:ddk:lookup-keys for DDK Viewer and MCP consumers.
        'extensions': extensions,
        'tables': table_descriptors,
    }
    if observed_at is not None:
        descriptor['observed_at'] = observed_at
    return descriptor


def make_remote_destination(
    *,
    bucket: str = DEFAULT_BUCKET,
    sidecar_prefix: str = DEFAULT_SIDECAR_PREFIX,
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    allow_insecure_http: bool = False,
) -> Any:
    """Create a DDK ``RemoteDestination`` pointing at an isolated additive sidecar prefix."""
    dp = _load_ddk_publication()
    clean_prefix = validate_sidecar_prefix(sidecar_prefix)
    clean_origin = validate_public_origin(public_origin, allow_insecure_http=allow_insecure_http)
    return dp.RemoteDestination(
        owned_prefix=f's3://{bucket.strip()}/{clean_prefix}',
        properties={'public_base_url': clean_origin},
        release_prefix=f'{clean_prefix}/releases',
        pointer_key=f'{clean_prefix}/current.json',
    )


def build_sidecar_bundle(
    descriptor: Mapping[str, Any],
    *,
    output_dir: Path | str,
    bundle_dir: Path | str | None = None,
    expected_prior_release_id: Any = _SENTINEL,
    expected_pointer: Any | None = None,
    storage: Any | None = None,
    allow_insecure_http: bool = False,
    verify_schema_parity: bool = True,
    synthesize_iceberg: bool = True,
    observed_at: str | None = None,
    local_parquet_paths: Mapping[str, Path | str] | None = None,
    peer_catalogs: Mapping[str, Any] | None = None,
) -> Any:
    """Assemble a DDK + Iceberg v2 external-generation bundle from a CT sidecar descriptor."""
    dp = _load_ddk_publication()
    destination = make_remote_destination(
        bucket=str(descriptor.get('bucket') or DEFAULT_BUCKET),
        sidecar_prefix=str(descriptor.get('sidecar_prefix') or DEFAULT_SIDECAR_PREFIX),
        public_origin=str(descriptor.get('base_url') or DEFAULT_PUBLIC_ORIGIN),
        allow_insecure_http=allow_insecure_http,
    )
    merged_local_paths = dict(descriptor.get('local_parquet_paths') or {})
    if local_parquet_paths:
        merged_local_paths.update({k: str(v) for k, v in local_parquet_paths.items()})

    merged_peers: dict[str, Any] = {}
    if descriptor.get('spicyentities_catalog_dir'):
        merged_peers['spicyentities'] = Path(str(descriptor['spicyentities_catalog_dir']))
    if peer_catalogs:
        merged_peers.update(peer_catalogs)

    kwargs: dict[str, Any] = {
        'descriptor': descriptor,
        'destination': destination,
        'output_dir': Path(output_dir),
        'bundle_dir': Path(bundle_dir) if bundle_dir is not None else None,
        'product': descriptor.get('product'),
        'relationships': descriptor.get('relationships') or (),
        'verify_schema_parity': verify_schema_parity,
        'normalize_arrow_encodings': True,
        'check_column_order': False,
        'synthesize_iceberg': synthesize_iceberg,
        'storage': storage,
        'local_parquet_paths': merged_local_paths or None,
        'allow_insecure_http': allow_insecure_http,
        'observed_at': observed_at or descriptor.get('observed_at'),
        'audience': str(descriptor.get('audience') or 'public'),
    }
    if descriptor.get('imports'):
        kwargs['imports'] = descriptor['imports']
    if merged_peers:
        kwargs['peer_catalogs'] = merged_peers
    if expected_pointer is not None:
        kwargs['expected_pointer'] = expected_pointer
    if expected_prior_release_id is not _SENTINEL:
        kwargs['expected_prior_release_id'] = expected_prior_release_id
    return dp.build_external_generation_bundle(**kwargs)


def dry_run_sidecar(
    bundle: Any,
    *,
    storage: Any | None = None,
    destination: Any | None = None,
    expected_prior_release_id: Any = _SENTINEL,
    live_pointer_bytes: bytes | None = None,
    live_pointer_etag: str | None = None,
    member_paths: Mapping[str, Path | str] | None = None,
    verify_schema_parity: bool = True,
    verify_member_bytes: bool = False,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Run DDK dry-run verification (CAS + zero-copy manifest/schema/byte audit) over a sidecar bundle."""
    dp = _load_ddk_publication()
    kwargs: dict[str, Any] = {
        'storage': storage,
        'destination': destination if destination is not None else getattr(bundle, 'destination', None),
        'live_pointer_bytes': live_pointer_bytes,
        'live_pointer_etag': live_pointer_etag,
        'member_paths': member_paths,
        'verify_schema_parity': verify_schema_parity,
        'verify_member_bytes': verify_member_bytes,
        'allow_insecure_http': allow_insecure_http,
        'normalize_arrow_encodings': True,
        'check_column_order': False,
        'schema_check_order': False,
        'schema_check_nullability': False,
    }
    if expected_prior_release_id is not _SENTINEL:
        kwargs['expected_prior_release_id'] = expected_prior_release_id
    return dp.dry_run_remote_publication(bundle, **kwargs)


def publish_sidecar(
    bundle: Any,
    *,
    storage: Any,
    destination: Any | None = None,
    expected_prior_release_id: Any = _SENTINEL,
    expected_prior_etag: str | None = None,
    require_prior_when_live: bool = True,
    anonymous_fetch: Any | None = None,
    fetch_public_object: Any | None = None,
    verify_schema_parity: bool = True,
    verify_member_bytes: bool = False,
    run_native_readback: bool = True,
    allow_insecure_http: bool = False,
    allow_authenticated_readback: bool = False,
) -> dict[str, Any]:
    """Publish sidecar metadata only (0 Parquet PUTs) and run anonymous readback verification."""
    dp = _load_ddk_publication()
    external_keys = set(getattr(bundle.plan, 'external_member_keys', ()))
    for key in getattr(bundle.plan, 'remote_keys', ()):
        if key not in external_keys and str(key).lower().endswith('.parquet'):
            raise ValueError(f'Sidecar plan illegally attempts to upload Parquet object {key!r}')
    kwargs: dict[str, Any] = {
        'storage': storage,
        'destination': destination if destination is not None else getattr(bundle, 'destination', None),
        'expected_prior_etag': expected_prior_etag,
        'require_prior_when_live': require_prior_when_live,
        'anonymous_fetch': anonymous_fetch,
        'fetch_public_object': fetch_public_object,
        'verify_schema_parity': verify_schema_parity,
        'verify_member_bytes': verify_member_bytes,
        'run_native_readback': run_native_readback,
        'allow_insecure_http': allow_insecure_http,
        'allow_authenticated_readback': allow_authenticated_readback,
        'normalize_arrow_encodings': True,
        'check_column_order': False,
        'schema_check_order': False,
        'schema_check_nullability': False,
    }
    if expected_prior_release_id is not _SENTINEL:
        kwargs['expected_prior_release_id'] = expected_prior_release_id
    return dp.publish_and_verify_remote_publication(bundle, **kwargs)


def _create_boto_client_from_env() -> Any:
    import os

    endpoint_url = os.environ.get('CONGRESS_ARCHIVE_S3_ENDPOINT') or os.environ.get('R2_ENDPOINT_URL')
    if os.environ.get('R2_ACCESS_KEY_ID') and os.environ.get('R2_SECRET_ACCESS_KEY') and (
        endpoint_url or os.environ.get('CLOUDFLARE_ACCOUNT_ID')
    ):
        from congress_shared.storage import connect_r2

        return connect_r2(
            endpoint_url=endpoint_url,
            retries={'total_max_attempts': 1},
        )
    import boto3
    from botocore.config import Config

    kwargs: dict[str, Any] = {'config': Config(retries={'total_max_attempts': 1})}
    if endpoint_url:
        kwargs['endpoint_url'] = endpoint_url
    return boto3.client('s3', **kwargs)


def _fetch_public_json(url: str) -> dict[str, Any]:
    from urllib.request import Request, urlopen

    req = Request(url, headers={'User-Agent': 'congressional-tech-ddk-sidecar/1'})
    with urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'Remote JSON at {url!r} must be a JSON object')
    return data


def resolve_live_release_manifest(
    *,
    storage: Any | None = None,
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    pointer_key: str = PUBLIC_POINTER_KEY,
    release_id: str | None = None,
    allow_insecure_http: bool = False,
) -> dict[str, Any]:
    """Read live ``viewer-publications/manifest.json`` and fetch its immutable release manifest."""
    safe_pointer = _safe_rel_path(pointer_key, label='pointer_key')
    clean_origin = validate_public_origin(public_origin, allow_insecure_http=allow_insecure_http)

    def _read_json(key: str) -> dict[str, Any]:
        if storage is not None and callable(getattr(storage, 'get_bytes', None)):
            parsed = json.loads(storage.get_bytes(key).decode('utf-8'))
            if not isinstance(parsed, dict):
                raise ValueError(f'Remote JSON at {key!r} must be a JSON object')
            return parsed
        return _fetch_public_json(f'{clean_origin}/{key}')

    live_pointer = _read_json(safe_pointer)
    live_release_id = live_pointer.get('release_id')
    if not isinstance(live_release_id, str) or not _HEX64_RE.fullmatch(live_release_id):
        raise ValueError(f'Live archive pointer at {safe_pointer!r} lacks 64-hex release_id: {live_release_id!r}')
    if release_id is not None and release_id != live_release_id:
        raise ValueError(
            f'Live archive pointer release_id {live_release_id!r} disagrees with expected {release_id!r}'
        )
    manifest_key = f'{PUBLIC_RELEASE_PREFIX}/{live_release_id}/manifest.json'
    manifest = _read_json(manifest_key)
    resolved, _ = resolve_release_manifest(manifest, release_id=live_release_id)
    if (
        storage is None
        and not isinstance(resolved.get('capture_profile'), Mapping)
        and any(isinstance(entry, Mapping) and entry.get('name') == 'capture_profile.json' for entry in resolved['files'])
    ):
        resolved['capture_profile'] = _read_json(f'{PUBLIC_RELEASE_PREFIX}/{live_release_id}/capture_profile.json')
    return resolved


def _extract_catalog_table_classifications(catalog: Mapping[str, Any]) -> dict[str, dict[str, str | None]]:
    out: dict[str, dict[str, str | None]] = {}
    for ds in catalog.get('datasets') or ():
        if not isinstance(ds, Mapping):
            continue
        alias = ds.get('alias') or ds.get('id')
        if not isinstance(alias, str) or not alias:
            continue
        tags = ds.get('tags')
        if not isinstance(tags, list):
            contract = ds.get('contract')
            tags = contract.get('tags') if isinstance(contract, Mapping) else ()
        layer = next(
            (t.split(':', 1)[1] for t in (tags or ()) if isinstance(t, str) and t.startswith('layer:')),
            None,
        )
        out[alias] = {
            # DDK moved the level from a tag to its own field; read either.
            'layer': ds['layer'] if isinstance(ds.get('layer'), str) else layer,
            'role': ds.get('role') if isinstance(ds.get('role'), str) else None,
            'origin': ds.get('origin') if isinstance(ds.get('origin'), str) else None,
        }
    return out


def _stated_publishers(discovery: Any, catalog: Mapping[str, Any]) -> dict[str, Any]:
    """Publishers by table alias, without the contract fingerprint DDK adds to each published target."""
    if not isinstance(discovery, Mapping):
        return {}
    aliases = {ds.get('id'): ds.get('alias') for ds in catalog.get('datasets') or () if isinstance(ds, Mapping)}
    out: dict[str, Any] = {}
    for record in discovery.get('records') or ():
        target = record.get('target') or {}
        out[target.get('dataset') or aliases.get(target.get('datasetId')) or ''] = record.get('publishers')
    return out


def inspect_live_sidecar_pointer(
    storage: Any,
    *,
    sidecar_prefix: str = DEFAULT_SIDECAR_PREFIX,
    archive_release_id: str | None = None,
    body_text_sha256: str | None = None,
    expected_table_classifications: Mapping[str, Mapping[str, Any]] | None = None,
    expected_relationship_ids: Sequence[str] | None = None,
    expected_concept_iris: Sequence[str] | None = None,
    expected_project_extensions: Mapping[str, Any] | None = None,
    expected_imports: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Inspect live ``<sidecar_prefix>/current.json`` for CAS chaining and idempotent already-current detection."""
    clean_prefix = validate_sidecar_prefix(sidecar_prefix)
    pointer_key = f'{clean_prefix}/current.json'
    try:
        raw = storage.get_bytes(pointer_key)
    except Exception as exc:
        if _is_missing_object_error(exc):
            return {
                'exists': False,
                'pointer_key': pointer_key,
                'prior_release_id': None,
                'already_current': False,
            }
        raise
    parsed = json.loads(raw.decode('utf-8'))
    if not isinstance(parsed, dict):
        raise ValueError(f'Live sidecar pointer at {pointer_key!r} must be a JSON object')
    prior_release_id = parsed.get('release_id')
    if not isinstance(prior_release_id, str) or not prior_release_id.strip():
        raise ValueError(f'Live sidecar pointer at {pointer_key!r} lacks release_id')
    prior_release_id = prior_release_id.strip()

    already_current = False
    if archive_release_id is not None:
        catalog_key = f'{clean_prefix}/releases/{prior_release_id}/catalog.ddk.json'
        try:
            catalog_raw = storage.get_bytes(catalog_key)
        except Exception as exc:
            if not _is_missing_object_error(exc):
                raise
            catalog_raw = None
        if catalog_raw is not None:
            catalog = json.loads(catalog_raw.decode('utf-8'))
            releases = catalog.get('releases') if isinstance(catalog, Mapping) else None
            live_archive_id = None
            if isinstance(releases, list) and releases and isinstance(releases[0], Mapping):
                ref = releases[0].get('reference')
                if isinstance(ref, Mapping):
                    live_archive_id = ref.get('value')
            live_bt_sha = None
            products = catalog.get('products') if isinstance(catalog, Mapping) else None
            if isinstance(products, list) and products and isinstance(products[0], Mapping):
                for prop in products[0].get('customProperties') or ():
                    if isinstance(prop, Mapping) and prop.get('property') == 'bodyTextSsot':
                        val = prop.get('value')
                        if isinstance(val, Mapping):
                            live_bt_sha = val.get('sha256')
                        break
            classifications_match = True
            if expected_table_classifications is not None:
                normalized_expected = {
                    k: {
                        'layer': v.get('layer'),
                        'role': v.get('role'),
                        'origin': v.get('origin'),
                    }
                    for k, v in expected_table_classifications.items()
                }
                live_classifications = (
                    _extract_catalog_table_classifications(catalog)
                    if isinstance(catalog, Mapping)
                    else {}
                )
                classifications_match = live_classifications == normalized_expected
            relationships_match = True
            if expected_relationship_ids is not None:
                live_rel_ids = sorted({
                    str(rel['id'])
                    for rel in ((catalog.get('relationships') or ()) if isinstance(catalog, Mapping) else ())
                    if isinstance(rel, Mapping) and isinstance(rel.get('id'), str)
                })
                relationships_match = live_rel_ids == sorted(set(expected_relationship_ids))
            concepts_match = True
            if expected_concept_iris is not None:
                live_concept_iris = sorted({
                    str(c['concept'])
                    for c in ((catalog.get('concepts') or ()) if isinstance(catalog, Mapping) else ())
                    if isinstance(c, Mapping) and isinstance(c.get('concept'), str)
                })
                concepts_match = live_concept_iris == sorted(set(expected_concept_iris))
            root_extensions = {}
            if isinstance(catalog, Mapping) and expected_project_extensions is not None:
                extensions = catalog.get('extensions')
                assembly = extensions.get('urn:ddk:catalog:assembly') if isinstance(extensions, dict) else None
                entries = assembly.get('projectExtensions') if isinstance(assembly, dict) else None
                for entry in entries if isinstance(entries, list) else ():
                    if not isinstance(entry, dict) or entry.get('namespace') != '':
                        continue
                    project = entry.get('project')
                    if isinstance(project, dict) and project.get('id') == DEFAULT_PROJECT_ID:
                        if isinstance(entry.get('extensions'), dict):
                            root_extensions = entry['extensions']
                        break
            imports_match = True
            if expected_imports is not None:
                live_imports = catalog.get('imports') if isinstance(catalog, Mapping) else None
                imports_match = (live_imports or {}) == dict(expected_imports)
            if (
                all(
                    _stated_publishers(root_extensions.get(k), catalog) == _stated_publishers(v, catalog)
                    if k == _DISCOVERY
                    else root_extensions.get(k, [] if isinstance(v, list) else {}) == v
                    for k, v in (expected_project_extensions or {}).items()
                )
                and live_archive_id == archive_release_id
                and live_bt_sha == body_text_sha256
                and classifications_match
                and relationships_match
                and concepts_match
                and imports_match
            ):
                already_current = True

    return {
        'exists': True,
        'pointer_key': pointer_key,
        'prior_release_id': prior_release_id,
        'already_current': already_current,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Build, dry-run, or publish a zero-copy DDK + Iceberg v2 sidecar bound to BodyTextSSOT (ct-0a35).'
    )
    parser.add_argument('--release-dir', default=None, type=Path, help='Directory containing archive manifest.json (and optional capture_profile.json / .parquet files).')
    parser.add_argument('--from-live-pointer', action='store_true', help='Read live viewer-publications/manifest.json and its release manifest when --release-dir is omitted or absent.')
    parser.add_argument('--release-id', default=None, help='Expected 64-hex archive release_id (verified against manifest.json).')
    parser.add_argument('--body-text-pointer', default=None, help='Path or storage key to release-bound derived/body_text/current.json pointer.')
    parser.add_argument('--public-origin', default=DEFAULT_PUBLIC_ORIGIN, help=f'Public HTTPS origin (default: {DEFAULT_PUBLIC_ORIGIN}).')
    parser.add_argument('--sidecar-prefix', default=DEFAULT_SIDECAR_PREFIX, help=f'Isolated additive sidecar prefix (default: {DEFAULT_SIDECAR_PREFIX}).')
    parser.add_argument('--bucket', default=DEFAULT_BUCKET, help=f'Target S3/R2 bucket name (default: {DEFAULT_BUCKET}).')
    parser.add_argument('--expected-prior-release-id', default=None, help='Expected live sidecar release_id for CAS writes (cannot be combined with --expect-absent or --follow-live-sidecar).')
    parser.add_argument('--expect-absent', action='store_true', help='Require the live sidecar current.json pointer to be absent.')
    parser.add_argument('--follow-live-sidecar', action='store_true', help='Re-read live <sidecar_prefix>/current.json before publishing: expect absent when 404, no-op when already current, or CAS-chain onto the live sidecar release_id.')
    parser.add_argument('--dry-run', action='store_true', help='Validate descriptor, schema parity, and DDK dry-run plan without publishing.')
    parser.add_argument('--publish', action='store_true', help='Publish sidecar metadata only (0 Parquet PUTs) and run readback verification.')
    parser.add_argument('--allow-insecure-http', action='store_true', help='Permit http://127.0.0.1 / localhost / ::1 origins for local testing.')
    parser.add_argument('--require-ddk', action='store_true', help='Fail closed in --dry-run if ddk.publication is not importable.')
    parser.add_argument('--verify-member-bytes', action='store_true', help='Opt in to full HTTPS/local Parquet member byte readback during audit/publish (default: false, verify manifests + HEAD metadata).')
    parser.add_argument('--spicyentities-catalog-dir', type=Path, default=None, help='Optional compiled SpicyEntities DDK catalog directory to bind as a federated peer.')
    parser.add_argument('--spicyentities-lock-sha256', default=None, help='Optional pinned 64-hex SpicyEntities catalog.lock.json SHA-256.')
    parser.add_argument('--out', type=Path, default=None, help='Write machine-readable JSON output to this file.')
    return parser


def _json_safe(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return sorted((_json_safe(v) for v in value), key=str)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.release_dir is None and not args.from_live_pointer:
        parser.error('Either --release-dir or --from-live-pointer is required')
    if args.dry_run and args.publish:
        parser.error('Cannot specify both --dry-run and --publish')
    cas_modes = sum([
        bool(args.expect_absent),
        args.expected_prior_release_id is not None,
        bool(args.follow_live_sidecar),
    ])
    if cas_modes > 1:
        parser.error('Cannot combine --expect-absent, --expected-prior-release-id, and --follow-live-sidecar')

    if args.expect_absent:
        exp_prior: Any = None
    elif args.expected_prior_release_id is not None:
        exp_prior = args.expected_prior_release_id or None
    else:
        exp_prior = _SENTINEL

    storage: _BotoSidecarStorage | None = None
    if args.publish:
        _load_ddk_publication()
        boto_client = _create_boto_client_from_env()
        storage = _BotoSidecarStorage(
            boto_client,
            bucket=args.bucket,
            sidecar_prefix=args.sidecar_prefix,
        )

    manifest_source: Mapping[str, Any] | Path
    local_has_manifest = (
        args.release_dir is not None
        and (
            (args.release_dir.is_dir() and (args.release_dir / 'manifest.json').is_file())
            or (not args.release_dir.is_dir() and args.release_dir.is_file())
        )
    )
    if args.from_live_pointer:
        live_manifest = resolve_live_release_manifest(
            storage=storage,
            public_origin=args.public_origin,
            release_id=args.release_id,
            allow_insecure_http=args.allow_insecure_http,
        )
        if local_has_manifest:
            assert args.release_dir is not None
            try:
                local_manifest, _ = resolve_release_manifest(args.release_dir)
            except (OSError, ValueError):
                local_manifest = None
            manifest_source = (
                args.release_dir
                if local_manifest is not None and local_manifest['release_id'] == live_manifest['release_id']
                else live_manifest
            )
        else:
            manifest_source = live_manifest
    else:
        assert args.release_dir is not None
        manifest_source = args.release_dir

    body_text_input: Mapping[str, Any] | Path | str | None = args.body_text_pointer
    if (
        args.from_live_pointer
        and storage is None
        and isinstance(body_text_input, str)
        and not Path(body_text_input).is_file()
    ):
        clean_origin = validate_public_origin(args.public_origin, allow_insecure_http=args.allow_insecure_http)
        raw_bt_key = _safe_rel_path(body_text_input, label='body_text_pointer')
        body_text_input = _fetch_public_json(f'{clean_origin}/{raw_bt_key}')

    descriptor = build_sidecar_descriptor(
        manifest_source,
        release_id=args.release_id,
        public_origin=args.public_origin,
        sidecar_prefix=args.sidecar_prefix,
        bucket=args.bucket,
        body_text_pointer=body_text_input,
        allow_insecure_http=args.allow_insecure_http,
        storage=storage,
        verify_storage_schemas=bool(args.publish),
        verify_body_text_storage=bool(args.publish),
        spicyentities_catalog_dir=args.spicyentities_catalog_dir,
        spicyentities_lock_sha256=args.spicyentities_lock_sha256,
    )

    result: dict[str, Any] = {
        'mode': 'publish' if args.publish else ('dry_run' if args.dry_run else 'descriptor'),
        'release_id': descriptor['release_id'],
        'sidecar_prefix': descriptor['sidecar_prefix'],
        'bucket': descriptor['bucket'],
        'public_origin': descriptor['base_url'],
        'zero_copy': True,
        'ddk_available': ddk_bridge_available(),
        'capture_profile': descriptor['capture_profile'],
        'body_text_ssot': descriptor['body_text_ssot'],
        'parity_summary': descriptor['parity_summary'],
        'descriptor': descriptor,
    }

    if args.publish:
        assert storage is not None
        already_current = False
        if args.follow_live_sidecar:
            bt_sha = (descriptor.get('body_text_ssot') or {}).get('sha256')
            expected_classifications = {
                _normalize_port_alias(str(t['table_name'])): {
                    'layer': t['layer'],
                    'role': t['role'],
                    'origin': t['origin'],
                }
                for t in descriptor.get('tables', ())
            }
            expected_relationship_ids = sorted({
                str(r['id'])
                for r in descriptor.get('relationships', ())
                if isinstance(r, Mapping) and isinstance(r.get('id'), str)
            })
            expected_concept_iris = _extract_descriptor_concept_iris(descriptor.get('tables', ()))
            live_state = inspect_live_sidecar_pointer(
                storage,
                sidecar_prefix=args.sidecar_prefix,
                archive_release_id=descriptor['release_id'],
                body_text_sha256=bt_sha,
                expected_table_classifications=expected_classifications,
                expected_relationship_ids=expected_relationship_ids,
                expected_concept_iris=expected_concept_iris,
                expected_project_extensions={
                    _LINEAGE: descriptor['derivations'],
                    _PRESETS: descriptor['read_presets'],
                    **descriptor['extensions'],
                },
                expected_imports=descriptor.get('imports') or {},
            )
            result['live_sidecar_before'] = live_state
            if live_state['already_current']:
                already_current = True
                result['sidecar_status'] = 'already_current'
                result['put_keys'] = []
            else:
                exp_prior = live_state['prior_release_id']
        if not already_current:
            with tempfile.TemporaryDirectory(prefix='ct-ddk-sidecar-') as tmpdir:
                tmp_path = Path(tmpdir)
                bundle = build_sidecar_bundle(
                    descriptor,
                    output_dir=tmp_path / 'catalog',
                    bundle_dir=tmp_path / 'bundle',
                    expected_prior_release_id=exp_prior,
                    storage=storage,
                    allow_insecure_http=args.allow_insecure_http,
                )
                pub_receipt = publish_sidecar(
                    bundle,
                    storage=storage,
                    expected_prior_release_id=exp_prior,
                    verify_member_bytes=bool(args.verify_member_bytes),
                    allow_insecure_http=args.allow_insecure_http,
                )
            result['sidecar_status'] = 'published'
            result['publication'] = pub_receipt
            result['put_keys'] = list(storage.put_keys)
    elif args.dry_run:
        if not result['ddk_available']:
            if args.require_ddk:
                _load_ddk_publication()
            result['sidecar_status'] = 'descriptor_verified_ddk_unavailable'
        else:
            dp = _load_ddk_publication()
            local_paths = descriptor.get('local_parquet_paths') or None
            if exp_prior is _SENTINEL or exp_prior is None:
                eff_dry_prior = None
                dry_expected_pointer = dp.ExpectedPointer.absent()
                dry_live_bytes: bytes | None = None
                dry_live_etag: str | None = None
            else:
                eff_dry_prior = exp_prior
                dry_live_bytes = json.dumps({'release_id': exp_prior}, sort_keys=True).encode('utf-8')
                dry_live_etag = 'dryrun-prior-etag'
                dry_expected_pointer = dp.ExpectedPointer.present(
                    dry_live_etag,
                    sha256(dry_live_bytes).hexdigest(),
                    len(dry_live_bytes),
                )
            with tempfile.TemporaryDirectory(prefix='ct-ddk-sidecar-') as tmpdir:
                tmp_path = Path(tmpdir)
                bundle = build_sidecar_bundle(
                    descriptor,
                    output_dir=tmp_path / 'catalog',
                    bundle_dir=tmp_path / 'bundle',
                    expected_pointer=dry_expected_pointer,
                    expected_prior_release_id=eff_dry_prior,
                    allow_insecure_http=args.allow_insecure_http,
                    verify_schema_parity=bool(local_paths),
                    local_parquet_paths=local_paths,
                )
                dry_receipt = dry_run_sidecar(
                    bundle,
                    expected_prior_release_id=eff_dry_prior,
                    live_pointer_bytes=dry_live_bytes,
                    live_pointer_etag=dry_live_etag,
                    member_paths=local_paths,
                    verify_schema_parity=bool(local_paths),
                    verify_member_bytes=bool(args.verify_member_bytes and local_paths),
                    allow_insecure_http=args.allow_insecure_http,
                )
            result['sidecar_status'] = 'dry_run_passed'
            result['dry_run'] = dry_receipt

    encoded = json.dumps(_json_safe(result), indent=2, sort_keys=True) + '\n'
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(encoded, encoding='utf-8')
    else:
        sys.stdout.write(encoded)
    return 0


__all__ = [
    'ARCHIVE_TABLE_LAYERS',
    'CT_0A35_TICKET',
    'DEFAULT_BUCKET',
    'DEFAULT_PUBLIC_ORIGIN',
    'DEFAULT_SIDECAR_PREFIX',
    'DOCUMENTED_LIVE_SQL_DRIFT',
    'PUBLIC_POINTER_KEY',
    'PUBLIC_RELEASE_PREFIX',
    'SERENEDB_ITERATOR_SYMBOL',
    'SchemaDriftError',
    'TableLayerClassification',
    '_BotoSidecarStorage',
    '_StorageRangeFile',
    'build_arg_parser',
    'build_sidecar_bundle',
    'build_sidecar_descriptor',
    'classify_table_layer',
    'ddk_bridge_available',
    'detect_capture_profile_v2',
    'dry_run_sidecar',
    'inspect_live_sidecar_pointer',
    'inspect_table_schema_parity',
    'main',
    'make_remote_destination',
    'publish_sidecar',
    'resolve_live_release_manifest',
    'resolve_release_manifest',
    'validate_body_text_ssot_binding',
    'validate_public_origin',
    'validate_sidecar_prefix',
]

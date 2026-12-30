"""Deterministic CT entity/legislative edge-graph exporter (`csr-v2` + `FSGX0001` + `FSMA0001` + sharded `FSEK0002`).

Reuses the canonical 13-table ``_LOOKUP_KEYS`` definitions from ``archive_lookup_keys`` (re-exported
by ``archive_ddk_sidecar``). Reads Parquet with PyArrow and checks citation keys with the
vendored citation reader. No dependency on ``fast_search`` or paid services.
"""
from __future__ import annotations

import argparse
from collections import defaultdict, deque
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import tempfile
from typing import Any, Literal
import unicodedata
import zlib

from .archive_lookup_keys import LOOKUP_KEYS as _LOOKUP_KEYS
from .archive_edge_fsek2 import encode_fsek2_shard
from . import hearing_editions

# ---------------------------------------------------------------------------
# Wire constants matching `fast-search` bit-for-bit
# ---------------------------------------------------------------------------

EDGE_GRAPH_FORMAT = 'ct-edge-graph/v1'
CSR_V2_FORMAT = 'csr-v2'
CSR_DIR_V2_STRUCT = struct.Struct('<QII')  # offset, current_count, degree (16 B)
CSR_RECORD_STRUCT = struct.Struct('<IQqqIB')  # target, attrs, seen, until, span, quarantined (33 B)
assert CSR_DIR_V2_STRUCT.size == 16
assert CSR_RECORD_STRUCT.size == 33

ATTR_PRED_MASK = 0x0FFF
ATTR_CURRENT = 1 << 12
ATTR_ASSERTED = 1 << 13
ATTR_CONFLICT = 1 << 14
ATTR_INVERSE = 1 << 15
OPEN_ENDED_YEAR_SENTINEL = 0xFFFF
Q16_DENOM = 65_535.0

FSGX_MAGIC = b'FSGX0001'
FSGX_FORMAT = 'graph_ext_meta_v1'
FSGX_SCHEMA_VERSION = 1
FSGX_PREFIX_STRUCT = struct.Struct('<8sII')  # magic, header_len, header_crc32c (16 B)
FSGX_ALIGN = 64
FSGX_MAX_HEADER_BYTES = 16 << 20
EDGE_FLAG_REPRINT_LINK = 1 << 0
CONDUIT_NONE = 0
CONDUIT_STATE = 1
CONDUIT_CHAMBER = 2
TIME_PRECISION_YEAR = 2
TIME_PRECISION_EXACT_DAY = 0

FSMA_MAGIC = b'FSMA0001'
FSMA_SCHEMA_VERSION = 1
FSMA_HDR_STRUCT = struct.Struct('<8sHHIII')  # magic, ver, flags, meta_len, n_super, n_edges (24 B)
FSMA_SUPERNODE_STRUCT = struct.Struct('<IIIIIIIIffffffff')  # 64 B
FSMA_SUPER_EDGE_U16_STRUCT = struct.Struct('<HHIHH')  # 12 B
FSMA_SUPER_EDGE_U32_STRUCT = struct.Struct('<IIIHH')  # 16 B
FSMA_WIRE_FLAG_ZLIB = 1
FSMA_WIRE_FLAG_U32_COMM = 2
FSMA_COMPRESS_THRESHOLD = 140_000
FSMA_UNASSIGNED_U16 = 0xFFFF
FSMA_UNASSIGNED_U32 = 0xFFFF_FFFF
assert FSMA_HDR_STRUCT.size == 24
assert FSMA_SUPERNODE_STRUCT.size == 64
assert FSMA_SUPER_EDGE_U16_STRUCT.size == 12
assert FSMA_SUPER_EDGE_U32_STRUCT.size == 16

FSEK2_SHARDS_SCHEMA_VERSION = '1'
FSEK2_COMPACT_HASH_ALG = 'sha256_compact_be_u32_mod'
MAX_FSEK2_SHARD_COUNT = 65_536
MAX_SINGLE_CSR_BYTES = 300 * 1024 * 1024
DEFAULT_MAX_HUB_DEGREE = 64
DEFAULT_MAX_PATHS_HOPS = 6
DEFAULT_MAX_PATHS_FRONTIER = 32
_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
_REPRINT_BILL_TYPES = frozenset({
    'identical', 'identical bill', 'reprint', 'duplicate', 'companion', 'same as',
})
_UNILATERAL_DEFAULT_PREDICATES = frozenset({
    'CITED_AUTHORITY', 'UNILATERAL_REFERENCE',
})

EDGE_GRAPH_TABLES: tuple[str, ...] = (
    'members',
    'people',
    'witnesses',
    'organizations',
    'organization_ids',
    'meetings',
    'bills',
    'nominations',
    'committees',
    'rosters',
    'roll_call_votes',
    'member_votes',
    'detail',
)
_OPTIONAL_LINK_TABLES: tuple[str, ...] = ('witness_organizations',)
_RAW_SEQ_SEP = '\x1f'

ProvenanceTag = Literal['ASSERTED', 'DERIVED', 'HYPOTHESIS_SIGNAL']
AudienceScope = Literal['public', 'enclave_private']


class Predicate(IntEnum):
    """Typed CT edge predicates fitting in the 12-bit ``csr-v2`` mask (``1..=4095``)."""

    WITNESS_AT_MEETING = 1
    WITNESS_IS_PERSON = 2
    WITNESS_IS_MEMBER = 3
    PERSON_IS_MEMBER = 4
    WITNESS_ORG = 5
    ORG_EXTERNAL_ID = 6
    ORG_PARENT = 7
    COMMITTEE_PARENT = 8
    ROSTER_MEMBER = 9
    ROSTER_COMMITTEE = 10
    BILL_SPONSOR = 11
    BILL_COMMITTEE = 12
    MEETING_BILL = 13
    MEETING_NOMINATION = 14
    MEETING_COMMITTEE = 15
    NOMINATION_COMMITTEE = 16
    ROLL_CALL_BILL = 17
    MEMBER_VOTE_BALLOT = 18
    MEMBER_VOTE_MEMBER = 19
    DETAIL_MEETING = 20
    DETAIL_BILL = 21
    DETAIL_NOMINATION = 22
    DETAIL_COMMITTEE = 23
    DETAIL_MEMBER = 24
    DETAIL_WITNESS = 25
    CITED_AUTHORITY = 26
    REPRINT_LINK = 27
    MEMBER_STATE_CONDUIT = 28
    ENTITY_CHAMBER_CONDUIT = 29
    UNILATERAL_REFERENCE = 30


_PARENT_PREDICATES = frozenset({int(Predicate.ORG_PARENT), int(Predicate.COMMITTEE_PARENT)})
_PREDICATE_PROVENANCE: dict[int, ProvenanceTag] = {
    int(Predicate.WITNESS_AT_MEETING): 'ASSERTED',
    int(Predicate.WITNESS_IS_PERSON): 'DERIVED',
    int(Predicate.WITNESS_IS_MEMBER): 'DERIVED',
    int(Predicate.PERSON_IS_MEMBER): 'ASSERTED',
    int(Predicate.WITNESS_ORG): 'DERIVED',
    int(Predicate.ORG_EXTERNAL_ID): 'ASSERTED',
    int(Predicate.ORG_PARENT): 'ASSERTED',
    int(Predicate.COMMITTEE_PARENT): 'ASSERTED',
    int(Predicate.ROSTER_MEMBER): 'ASSERTED',
    int(Predicate.ROSTER_COMMITTEE): 'ASSERTED',
    int(Predicate.BILL_SPONSOR): 'ASSERTED',
    int(Predicate.BILL_COMMITTEE): 'ASSERTED',
    int(Predicate.MEETING_BILL): 'ASSERTED',
    int(Predicate.MEETING_NOMINATION): 'ASSERTED',
    int(Predicate.MEETING_COMMITTEE): 'ASSERTED',
    int(Predicate.NOMINATION_COMMITTEE): 'ASSERTED',
    int(Predicate.ROLL_CALL_BILL): 'ASSERTED',
    int(Predicate.MEMBER_VOTE_BALLOT): 'ASSERTED',
    int(Predicate.MEMBER_VOTE_MEMBER): 'ASSERTED',
    int(Predicate.DETAIL_MEETING): 'ASSERTED',
    int(Predicate.DETAIL_BILL): 'ASSERTED',
    int(Predicate.DETAIL_NOMINATION): 'ASSERTED',
    int(Predicate.DETAIL_COMMITTEE): 'ASSERTED',
    int(Predicate.DETAIL_MEMBER): 'ASSERTED',
    int(Predicate.DETAIL_WITNESS): 'ASSERTED',
    int(Predicate.CITED_AUTHORITY): 'DERIVED',
    int(Predicate.REPRINT_LINK): 'DERIVED',
    int(Predicate.MEMBER_STATE_CONDUIT): 'ASSERTED',
    int(Predicate.ENTITY_CHAMBER_CONDUIT): 'ASSERTED',
    int(Predicate.UNILATERAL_REFERENCE): 'DERIVED',
}

# ---------------------------------------------------------------------------
# Pure-stdlib CRC32C, hashing, key normalization & helpers
# ---------------------------------------------------------------------------


def _build_crc32c_table() -> tuple[int, ...]:
    poly = 0x82F63B78
    table: list[int] = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = ((c >> 1) ^ poly) if (c & 1) else (c >> 1)
        table.append(c)
    return tuple(table)


_CRC32C_TABLE = _build_crc32c_table()


def crc32c(data: bytes | bytearray | memoryview, init: int = 0) -> int:
    """Castagnoli CRC32C matching ``fast-search`` (``crc32c(b'123456789') == 0xe3069283``)."""
    crc = (init & 0xFFFF_FFFF) ^ 0xFFFF_FFFF
    table = _CRC32C_TABLE
    for byte in data:
        crc = table[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return (crc ^ 0xFFFF_FFFF) & 0xFFFF_FFFF


def align64(offset: int) -> int:
    rem = offset % FSGX_ALIGN
    return offset if rem == 0 else offset + (FSGX_ALIGN - rem)


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def compact_exact_key(text: str) -> str:
    """Match ``fast_search.exact_stage0.compact_exact_key`` & Worker ``compactExactKey``."""
    folded = unicodedata.normalize('NFKC', str(text)).casefold()
    return ''.join(ch for ch in folded if ch.isalnum())


def exact_key_shard_id(compact_key: str, shard_count: int) -> int:
    """``sha256_compact_be_u32_mod`` shard routing matching ``exact_fsek2_shards.mjs``."""
    if not isinstance(shard_count, int) or isinstance(shard_count, bool) or shard_count < 1 or shard_count > MAX_FSEK2_SHARD_COUNT or (shard_count & (shard_count - 1)) != 0:
        raise ValueError(f'shard_count must be a power of 2 in 1..={MAX_FSEK2_SHARD_COUNT}, got {shard_count!r}')
    digest = sha256(compact_key.encode('utf-8')).digest()
    return int.from_bytes(digest[:4], 'big') % shard_count


def assert_lookup_key_tables(lookup_keys: Sequence[Mapping[str, Any]] = _LOOKUP_KEYS) -> tuple[str, ...]:
    """Verify the canonical 13 CT lookup tables are present in ``_LOOKUP_KEYS``."""
    present = {str(entry['dataset']) for entry in lookup_keys}
    missing = sorted(set(EDGE_GRAPH_TABLES) - present)
    if missing:
        raise ValueError(f'_LOOKUP_KEYS missing required edge-graph tables: {missing}')
    return EDGE_GRAPH_TABLES


def _key_text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        hex_val = bytes(value).hex()
        return hex_val if hex_val else None
    text = str(value).strip()
    return text if text else None


def _year_from_value(raw: Any, default: int = 0) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return raw if 0 <= raw <= OPEN_ENDED_YEAR_SENTINEL else default
    text = str(raw).strip()
    m = re.match(r'^(\d{4})', text)
    if m:
        yr = int(m.group(1))
        if 0 <= yr <= 9999:
            return yr
    return default


def _as_list(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, tuple):
        return list(raw)
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        if stripped.startswith('['):
            try:
                parsed = json.loads(stripped)
                return parsed if isinstance(parsed, list) else []
            except ValueError:
                return []
        return [stripped]
    return []


def _validate_release_id(release_id: str) -> str:
    if not isinstance(release_id, str) or not release_id.strip():
        raise ValueError('release_id must be a non-empty string')
    return release_id.strip()


def _validate_power_of_two_shards(shard_count: int) -> int:
    if isinstance(shard_count, bool) or not isinstance(shard_count, int) or shard_count < 1 or shard_count > MAX_FSEK2_SHARD_COUNT or (shard_count & (shard_count - 1)) != 0:
        raise ValueError(f'shard_count must be a power of 2 in 1..={MAX_FSEK2_SHARD_COUNT}, got {shard_count!r}')
    return shard_count


def _write_bytes_atomic(path: Path, data: bytes) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as fp:
            fp.write(data)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    digest = sha256(data).hexdigest()
    return {
        'nbytes': len(data),
        'sha256': f'sha256:{digest}',
        'etag': f'"sha256:{digest}"',
    }


def _write_lines_atomic(path: Path, chunks: Iterable[bytes]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    hasher = sha256()
    nbytes = 0
    try:
        with os.fdopen(fd, 'wb') as fp:
            for chunk in chunks:
                fp.write(chunk)
                hasher.update(chunk)
                nbytes += len(chunk)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    digest = hasher.hexdigest()
    return {
        'nbytes': nbytes,
        'sha256': f'sha256:{digest}',
        'etag': f'"sha256:{digest}"',
    }


def _pack_attrs(
    predicate: int,
    *,
    current: bool,
    asserted: bool,
    conflict: bool,
    inverse: bool,
    start_year: int,
    end_year: int,
    weight_q16: int,
) -> int:
    if not (0 <= predicate <= ATTR_PRED_MASK):
        raise ValueError(f'predicate {predicate} outside 0..={ATTR_PRED_MASK}')
    if inverse and asserted:
        raise ValueError('Inverse half-edges must never set ATTR_ASSERTED')
    sy = max(0, min(OPEN_ENDED_YEAR_SENTINEL, int(start_year)))
    ey = max(0, min(OPEN_ENDED_YEAR_SENTINEL, int(end_year)))
    wq = max(0, min(0xFFFF, int(weight_q16)))
    bits = predicate & ATTR_PRED_MASK
    if current:
        bits |= ATTR_CURRENT
    if asserted:
        bits |= ATTR_ASSERTED
    if conflict:
        bits |= ATTR_CONFLICT
    if inverse:
        bits |= ATTR_INVERSE
    bits |= (sy << 16) | (ey << 32) | (wq << 48)
    return bits


# ---------------------------------------------------------------------------
# In-memory graph representation & iterative Tarjan SCC
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GraphEdge:
    source: int
    target: int
    predicate: int
    provenance: ProvenanceTag
    start_year: int = 0
    end_year: int = OPEN_ENDED_YEAR_SENTINEL
    seen: int = 0
    until: int = 0
    current: bool = True
    conflict: bool = False
    weight_q16: int = 0xFFFF
    span_id: int = 0
    edge_flags: int = 0
    time_precision: int = TIME_PRECISION_YEAR
    sentinel: int = 0
    source_table: str = ''
    unilateral: bool = False


@dataclass(frozen=True)
class EdgeGraph:
    release_id: str
    node_keys: tuple[str, ...]
    node_datasets: tuple[str, ...]
    node_hub_class: tuple[int, ...]
    edges: tuple[GraphEdge, ...]
    lookup_entries: tuple[dict[str, str], ...]
    lookup_key_defs: tuple[dict[str, Any], ...]
    quarantined_edge_indices: frozenset[int]
    reprint_edge_count: int
    cited_authority_edge_count: int
    conduit_node_count: int


def _iterative_cycle_edges(nodes: int, edges: Sequence[GraphEdge], parent_preds: frozenset[int]) -> frozenset[int]:
    """Iterative Tarjan SCC detecting cycles in parent predicates (no recursion limit)."""
    adj: dict[int, list[int]] = defaultdict(list)
    parent_edge_idxs: list[int] = []
    for idx, edge in enumerate(edges):
        if edge.predicate in parent_preds:
            adj[edge.source].append(edge.target)
            parent_edge_idxs.append(idx)
    if not parent_edge_idxs:
        return frozenset()

    index_counter = 0
    index: dict[int, int] = {}
    lowlink: dict[int, int] = {}
    on_stack: set[int] = set()
    tarjan_stack: list[int] = []
    comp_of: dict[int, int] = {}
    comp_id = 0

    for root in sorted(adj):
        if root in index:
            continue
        call_stack: list[tuple[int, int]] = [(root, 0)]
        index[root] = lowlink[root] = index_counter
        index_counter += 1
        tarjan_stack.append(root)
        on_stack.add(root)
        while call_stack:
            v, ni = call_stack[-1]
            nbrs = adj.get(v, ())
            if ni < len(nbrs):
                call_stack[-1] = (v, ni + 1)
                w = nbrs[ni]
                if w not in index:
                    index[w] = lowlink[w] = index_counter
                    index_counter += 1
                    tarjan_stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], index[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == index[v]:
                    while True:
                        w = tarjan_stack.pop()
                        on_stack.remove(w)
                        comp_of[w] = comp_id
                        if w == v:
                            break
                    comp_id += 1

    cyclic: set[int] = set()
    for idx in parent_edge_idxs:
        edge = edges[idx]
        if edge.source == edge.target or comp_of.get(edge.source) == comp_of.get(edge.target):
            cyclic.add(idx)
    return frozenset(cyclic)


# ---------------------------------------------------------------------------
# Graph Builder over the 13 canonical `_LOOKUP_KEYS` tables + cited_authorities
# ---------------------------------------------------------------------------


_CITATION_SOURCES = ('link_key', 'member_key', 'source_key')
_CITATION_TARGETS = ('cited_reference', 'target_key', 'base_key', 'target')
_CITATION_EVIDENCE = (
    'cited_reference_aliases', 'target_resolved', 'resolved', 'refusal', 'refused',
    'citation_role', 'observed_reference', 'status',
)


def _citation_admitted(item: Mapping[str, Any]) -> bool:
    # The ledger retains coordinates for refusals and non-citing roles. Neither
    # those coordinates nor an observed_reference may restore a suppressed cite.
    return (
        not item.get('refusal') and not item.get('refused')
        and item.get('citation_role') not in ('own_document', 'publisher_metadata', 'outside_coverage')
        and not (item.get('observed_reference') and not item.get('cited_reference'))
        and item.get('status') in (None, 'completed', 'partial', 'resolved', 'accepted', 'ok')
        and item.get('target_resolved') in (None, True)
        and item.get('resolved') in (None, True)
    )


def _citation_link_key(item: Mapping[str, Any]) -> str:
    source = item.get('link_key') or item.get('member_key') or item.get('source_key')
    if not isinstance(source, (str, bytes, bytearray, memoryview)):
        return ''
    return (_key_text(source) or '').removeprefix('detail:')


def _citation_keys(item: Mapping[str, Any]) -> set[str]:
    """Read published selectors or the ledger's kind and unqualified coordinate."""
    raw = item.get('cited_reference')
    kind = None
    if not raw:
        raw = item.get('target_key') or item.get('base_key') or item.get('target')
        kind = item.get('citation_kind') or item.get('kind')
    keys = set()
    for value in _as_list(raw):
        if isinstance(value, str) and (key := value.strip()):
            if isinstance(kind, str) and kind and not key.startswith(f'{kind}:'):
                key = f'{kind}:{key}'
            keys.add(key)
    if keys or item.get('observed_reference'):
        keys.update(v.strip() for v in _as_list(item.get('cited_reference_aliases')) if isinstance(v, str))
    return keys


def _citation_references(row: Mapping[str, Any]) -> set[str]:
    """Combine the document facet and its JSON or Arrow occurrences without mutating either."""
    if not _citation_admitted(row):
        return set()
    refs = _citation_keys(row)
    if not row.get('citation_occurrences'):
        return refs
    accepted: set[str] = set()
    refused: set[str] = set()
    for occ in _as_list(row.get('citation_occurrences')):
        if not isinstance(occ, Mapping):
            continue
        if _citation_admitted(occ):
            accepted.update(_citation_keys(occ))
        else:
            refused.update(_citation_keys(occ))
            # The producer clears cited_reference on suppressed readings.
            if isinstance(observed := occ.get('observed_reference'), str) and (obs := observed.strip()):
                refused.add(obs)
    # A stale facet must not resurrect an explicitly refused occurrence. A
    # separate, accepted occurrence of that same selector remains evidence.
    return (refs - refused) | accepted


def build_edge_graph(
    tables: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    release_id: str,
    cited_authorities: Iterable[Mapping[str, Any]] = (),
    lookup_keys: Sequence[Mapping[str, Any]] = _LOOKUP_KEYS,
    include_reviewed_editions: bool = True,
) -> EdgeGraph:
    """Build a deterministic CT entity/legislative graph from table row mappings."""
    rid = _validate_release_id(release_id)
    assert_lookup_key_tables(lookup_keys)

    node_hub_by_key: dict[str, int] = {}
    node_ds_by_key: dict[str, str] = {}
    lookup_map: set[tuple[str, str, str]] = set()  # (lookup_key, dataset, canonical_node_key)

    def ensure_node(dataset: str, key: str, hub_class: int = CONDUIT_NONE) -> str:
        node_key = f'{dataset}:{key}'
        prev = node_hub_by_key.get(node_key)
        if prev is None or hub_class > prev:
            node_hub_by_key[node_key] = hub_class
        node_ds_by_key.setdefault(node_key, dataset)
        return node_key

    def add_lookup(dataset: str, field_vals: Sequence[str], node_key: str) -> None:
        if not field_vals:
            return
        encoded = field_vals[0] if len(field_vals) == 1 else ':'.join(field_vals)
        lookup_map.add((f'{dataset}:{encoded}', dataset, node_key))

    raw_edges: list[tuple[str, str, int, ProvenanceTag, int, int, int, str, bool, bool]] = []
    # Tuple fields: (src_key, dst_key, pred, prov, start_yr, end_yr, flags, source_table, conflict, unilateral)

    def add_edge(
        src_key: str,
        dst_key: str,
        predicate: Predicate,
        *,
        provenance: ProvenanceTag | None = None,
        start_year: int = 0,
        end_year: int = OPEN_ENDED_YEAR_SENTINEL,
        flags: int = 0,
        source_table: str = '',
        conflict: bool = False,
        unilateral: bool | None = None,
    ) -> None:
        pred_i = int(predicate)
        prov = provenance if provenance is not None else _PREDICATE_PROVENANCE[pred_i]
        uni = (predicate.name in _UNILATERAL_DEFAULT_PREDICATES) if unilateral is None else unilateral
        raw_edges.append((src_key, dst_key, pred_i, prov, start_year, end_year, flags, source_table, conflict, uni))

    # 1. Register primary nodes and canonical `_LOOKUP_KEYS` aliases for all 13 tables.
    members_rows = tables.get('members', ())
    for row in members_rows:
        bid = _key_text(row.get('bioguide_id'))
        if not bid:
            continue
        nk = ensure_node('members', bid)
        add_lookup('members', [bid], nk)
        # Optional state/chamber conduits from terms
        for term in _as_list(row.get('terms')):
            if not isinstance(term, Mapping):
                continue
            state = _key_text(term.get('state'))
            if state:
                st_nk = ensure_node('state', state.upper(), CONDUIT_STATE)
                sy = _year_from_value(term.get('start') or term.get('start_year'))
                ey = _year_from_value(term.get('end') or term.get('end_year'), OPEN_ENDED_YEAR_SENTINEL)
                add_edge(nk, st_nk, Predicate.MEMBER_STATE_CONDUIT, start_year=sy, end_year=ey, source_table='members')

    for row in tables.get('people', ()):
        pkey = _key_text(row.get('person_key'))
        if not pkey:
            continue
        nk = ensure_node('people', pkey)
        add_lookup('people', [pkey], nk)
        bid = _key_text(row.get('bioguide_id'))
        if bid:
            add_lookup('people', [bid], nk)
            add_edge(nk, ensure_node('members', bid), Predicate.PERSON_IS_MEMBER, source_table='people')

    for row in tables.get('organizations', ()):
        oid = _key_text(row.get('org_id'))
        if not oid:
            continue
        nk = ensure_node('organizations', oid)
        add_lookup('organizations', [oid], nk)
        parent = _key_text(row.get('parent_org_id'))
        if parent:
            add_edge(
                nk,
                ensure_node('organizations', parent),
                Predicate.ORG_PARENT,
                source_table='organizations',
                conflict=bool(row.get('has_conflict', False)),
            )

    for row in tables.get('organization_ids', ()):
        oid = _key_text(row.get('org_id'))
        scheme = _key_text(row.get('scheme'))
        val = _key_text(row.get('value'))
        if not (oid and scheme and val):
            continue
        id_nk = ensure_node('organization_ids', f'{oid}:{scheme}:{val}')
        org_nk = ensure_node('organizations', oid)
        add_lookup('organization_ids', [scheme, val], id_nk)
        add_lookup('organization_ids', [scheme, val], org_nk)
        add_edge(id_nk, org_nk, Predicate.ORG_EXTERNAL_ID, source_table='organization_ids')

    for row in tables.get('committees', ()):
        code = _key_text(row.get('system_code'))
        if not code:
            continue
        nk = ensure_node('committees', code)
        add_lookup('committees', [code], nk)
        parent = _key_text(row.get('parent_system_code'))
        if parent:
            add_edge(nk, ensure_node('committees', parent), Predicate.COMMITTEE_PARENT, source_table='committees')
        chamber = _key_text(row.get('chamber'))
        if chamber:
            ch_nk = ensure_node('chamber', chamber.lower(), CONDUIT_CHAMBER)
            add_edge(nk, ch_nk, Predicate.ENTITY_CHAMBER_CONDUIT, source_table='committees')

    for row in tables.get('meetings', ()):
        eid = _key_text(row.get('event_id'))
        if not eid:
            continue
        nk = ensure_node('meetings', eid)
        add_lookup('meetings', [eid], nk)
        yr = _year_from_value(row.get('meeting_date'))
        chamber = _key_text(row.get('chamber'))
        if chamber:
            add_edge(nk, ensure_node('chamber', chamber.lower(), CONDUIT_CHAMBER), Predicate.ENTITY_CHAMBER_CONDUIT, start_year=yr, source_table='meetings')
        for comm in _as_list(row.get('committees')):
            code = _key_text(comm.get('system_code') if isinstance(comm, Mapping) else comm)
            if code:
                add_edge(nk, ensure_node('committees', code), Predicate.MEETING_COMMITTEE, start_year=yr, source_table='meetings')
        for subj in _as_list(row.get('subject_keys')):
            sk = _key_text(subj)
            if not sk:
                continue
            if 'pn' in sk.lower() or sk.lower().startswith('nom'):
                add_edge(nk, ensure_node('nominations', sk), Predicate.MEETING_NOMINATION, start_year=yr, source_table='meetings')
            else:
                add_edge(nk, ensure_node('bills', sk), Predicate.MEETING_BILL, start_year=yr, source_table='meetings')

    witness_key_to_node: dict[str, str] = {}
    for row in tables.get('witnesses', ()):
        wkey = _key_text(row.get('witness_key'))
        if not wkey:
            continue
        nk = ensure_node('witnesses', wkey)
        witness_key_to_node[wkey] = nk
        add_lookup('witnesses', [wkey], nk)
        yr = _year_from_value(row.get('last_listed_on'))
        eid = _key_text(row.get('event_id'))
        if eid:
            add_lookup('witnesses', [eid], nk)
            add_edge(nk, ensure_node('meetings', eid), Predicate.WITNESS_AT_MEETING, start_year=yr, source_table='witnesses')
        pkey = _key_text(row.get('person_key'))
        if pkey:
            add_edge(nk, ensure_node('people', pkey), Predicate.WITNESS_IS_PERSON, start_year=yr, source_table='witnesses')
        bid = _key_text(row.get('bioguide_id'))
        if bid:
            add_edge(nk, ensure_node('members', bid), Predicate.WITNESS_IS_MEMBER, provenance='ASSERTED', start_year=yr, source_table='witnesses')
        mbid = _key_text(row.get('matched_bioguide_id'))
        if mbid and mbid != bid:
            add_edge(nk, ensure_node('members', mbid), Predicate.WITNESS_IS_MEMBER, provenance='DERIVED', start_year=yr, source_table='witnesses')

    for row in tables.get('witness_organizations', ()):
        wkey = _key_text(row.get('witness_key'))
        oid = _key_text(row.get('org_id'))
        if wkey and oid:
            wnk = witness_key_to_node.get(wkey) or ensure_node('witnesses', wkey)
            add_edge(wnk, ensure_node('organizations', oid), Predicate.WITNESS_ORG, source_table='witness_organizations')

    bill_ids_known: set[str] = set()
    for row in tables.get('bills', ()):
        bill_id = _key_text(row.get('bill_id'))
        if not bill_id:
            continue
        bill_ids_known.add(bill_id)
        nk = ensure_node('bills', bill_id)
        add_lookup('bills', [bill_id], nk)
        yr = _year_from_value(row.get('introduced') or row.get('latest_action_date'))
        sbid = _key_text(row.get('sponsor_bioguide_id'))
        if sbid:
            add_lookup('bills', [sbid], nk)
            add_edge(nk, ensure_node('members', sbid), Predicate.BILL_SPONSOR, start_year=yr, source_table='bills')
        for code in _as_list(row.get('committees')):
            ck = _key_text(code.get('system_code') if isinstance(code, Mapping) else code)
            if ck:
                add_edge(nk, ensure_node('committees', ck), Predicate.BILL_COMMITTEE, start_year=yr, source_table='bills')
        for rel in _as_list(row.get('related_bills')):
            if not isinstance(rel, Mapping):
                continue
            rel_id = _key_text(rel.get('bill_id') or rel.get('related_bill_id'))
            rel_type = (_key_text(rel.get('type') or rel.get('relationship_type') or '') or '').lower()
            rel_types: set[str] = set()
            for rt in _as_list(rel.get('relationship_types')):
                rt_text = _key_text(
                    rt.get('type') or rt.get('relationship_type') or rt.get('name')
                    if isinstance(rt, Mapping) else rt
                )
                if rt_text:
                    rel_types.add(rt_text.lower())
            if rel_id and rel_id != bill_id:
                is_reprint = (
                    bool(rel_types & _REPRINT_BILL_TYPES)
                    or rel_type in _REPRINT_BILL_TYPES
                    or bool(rel.get('is_reprint'))
                )
                add_edge(
                    nk,
                    ensure_node('bills', rel_id),
                    Predicate.REPRINT_LINK if is_reprint else Predicate.UNILATERAL_REFERENCE,
                    flags=EDGE_FLAG_REPRINT_LINK if is_reprint else 0,
                    start_year=yr,
                    source_table='bills',
                    unilateral=not is_reprint,
                )

    nomination_ids_known: set[str] = set()
    for row in tables.get('nominations', ()):
        nom_id = _key_text(row.get('nomination_id'))
        if not nom_id:
            continue
        nomination_ids_known.add(nom_id)
        nk = ensure_node('nominations', nom_id)
        add_lookup('nominations', [nom_id], nk)
        yr = _year_from_value(row.get('received') or row.get('latest_action_date'))
        for code in _as_list(row.get('committees')):
            ck = _key_text(code.get('system_code') if isinstance(code, Mapping) else code)
            if ck:
                add_edge(nk, ensure_node('committees', ck), Predicate.NOMINATION_COMMITTEE, start_year=yr, source_table='nominations')

    for row in tables.get('rosters', ()):
        cong = _key_text(row.get('congress'))
        code = _key_text(row.get('system_code'))
        bid = _key_text(row.get('bioguide_id'))
        if not (cong and code and bid):
            continue
        nk = ensure_node('rosters', f'{cong}:{code}:{bid}')
        add_lookup('rosters', [bid], nk)
        add_lookup('rosters', [code], nk)
        add_edge(nk, ensure_node('members', bid), Predicate.ROSTER_MEMBER, source_table='rosters')
        add_edge(nk, ensure_node('committees', code), Predicate.ROSTER_COMMITTEE, source_table='rosters')

    for row in tables.get('roll_call_votes', ()):
        vid = _key_text(row.get('vote_id'))
        if not vid:
            continue
        nk = ensure_node('roll_call_votes', vid)
        add_lookup('roll_call_votes', [vid], nk)
        yr = _year_from_value(row.get('vote_day') or row.get('vote_date'))
        bill_id = _key_text(row.get('bill_id'))
        if bill_id:
            add_edge(nk, ensure_node('bills', bill_id), Predicate.ROLL_CALL_BILL, start_year=yr, source_table='roll_call_votes')
        chamber = _key_text(row.get('chamber'))
        if chamber:
            add_edge(nk, ensure_node('chamber', chamber.lower(), CONDUIT_CHAMBER), Predicate.ENTITY_CHAMBER_CONDUIT, start_year=yr, source_table='roll_call_votes')

    for row in tables.get('member_votes', ()):
        vid = _key_text(row.get('vote_id'))
        mkey = _key_text(row.get('member_key'))
        if not (vid and mkey):
            continue
        nk = ensure_node('member_votes', f'{vid}:{mkey}')
        add_lookup('member_votes', [vid], nk)
        add_edge(nk, ensure_node('roll_call_votes', vid), Predicate.MEMBER_VOTE_BALLOT, source_table='member_votes')
        bid = _key_text(row.get('bioguide_id'))
        if bid:
            add_lookup('member_votes', [bid], nk)
            add_edge(nk, ensure_node('members', bid), Predicate.MEMBER_VOTE_MEMBER, source_table='member_votes')
        state = _key_text(row.get('state'))
        if state:
            add_edge(nk, ensure_node('state', state.upper(), CONDUIT_STATE), Predicate.MEMBER_STATE_CONDUIT, source_table='member_votes')

    def add_citations(row: Mapping[str, Any], link_key: str, year: int, source_table: str) -> None:
        source = None
        for ref in _citation_references(row):
            dst = _resolve_authority_node(ref, bill_ids_known, nomination_ids_known, ensure_node)
            if dst:
                source = source or ensure_node('detail', link_key)
                add_edge(source, dst, Predicate.CITED_AUTHORITY, start_year=year, source_table=source_table)

    # Detail rows + duplicate hearing edition / reprint detection + inline citation occurrences
    by_version_key: dict[str, list[str]] = defaultdict(list)
    by_package_id: dict[str, list[str]] = defaultdict(list)
    by_body_hash: dict[str, list[str]] = defaultdict(list)

    for row in tables.get('detail', ()):
        lkey = _key_text(row.get('link_key'))
        if not lkey:
            continue
        nk = ensure_node('detail', lkey)
        add_lookup('detail', [lkey], nk)
        yr = _year_from_value(row.get('document_date') or row.get('published_on'))
        for eid in _as_list(row.get('meeting_keys')):
            ek = _key_text(eid)
            if ek:
                add_edge(nk, ensure_node('meetings', ek), Predicate.DETAIL_MEETING, start_year=yr, source_table='detail')
        for mid in _as_list(row.get('measure_keys')):
            mk = _key_text(mid)
            if not mk:
                continue
            if 'pn' in mk.lower() or mk.lower().startswith('nom'):
                add_edge(nk, ensure_node('nominations', mk), Predicate.DETAIL_NOMINATION, start_year=yr, source_table='detail')
            else:
                add_edge(nk, ensure_node('bills', mk), Predicate.DETAIL_BILL, start_year=yr, source_table='detail')
        for cid in _as_list(row.get('committee_keys')):
            ck = _key_text(cid)
            if ck:
                add_edge(nk, ensure_node('committees', ck), Predicate.DETAIL_COMMITTEE, start_year=yr, source_table='detail')
        for bid in _as_list(row.get('bioguide_ids')):
            bk = _key_text(bid)
            if bk:
                add_edge(nk, ensure_node('members', bk), Predicate.DETAIL_MEMBER, start_year=yr, source_table='detail')
        for wk in _as_list(row.get('witness_keys')):
            wkt = _key_text(wk)
            if wkt:
                add_edge(nk, ensure_node('witnesses', wkt), Predicate.DETAIL_WITNESS, start_year=yr, source_table='detail')
        for vk in _as_list(row.get('version_keys')):
            vkt = _key_text(vk)
            if vkt:
                by_version_key[vkt].append(nk)
        pkg = _key_text(row.get('package_id'))
        if pkg:
            by_package_id[pkg].append(nk)
        body = _key_text(row.get('saved_body'))
        if body:
            by_body_hash[body].append(nk)
        for alt in _as_list(row.get('alternates')):
            if isinstance(alt, Mapping):
                abody = _key_text(alt.get('body'))
                if abody:
                    by_body_hash[abody].append(nk)
        if 'cited_reference' in row or 'citation_occurrences' in row:
            add_citations(row, lkey, yr, 'detail')

    # Reviewed historical hearing editions from `hearing_editions.py` (when keys exist in graph).
    if include_reviewed_editions:
        reviewed_nodes = [
            f'detail:{k}'
            for k in (hearing_editions.PDF_KEY, *hearing_editions.HTML_KEYS)
            if f'detail:{k}' in node_hub_by_key
        ]
        if len(reviewed_nodes) > 1:
            by_version_key[hearing_editions.RESULT_GROUP].extend(reviewed_nodes)

    # Emit deterministic star-linked reprint/edition edges with EDGE_FLAG_REPRINT_LINK.
    reprint_pairs: set[tuple[str, str]] = set()
    for group in (*by_version_key.values(), *by_package_id.values(), *by_body_hash.values()):
        uniq = sorted(set(group))
        if len(uniq) < 2:
            continue
        canonical = uniq[0]
        for dup in uniq[1:]:
            pair = (canonical, dup)
            if pair not in reprint_pairs:
                reprint_pairs.add(pair)
                add_edge(canonical, dup, Predicate.REPRINT_LINK, provenance='DERIVED', flags=EDGE_FLAG_REPRINT_LINK, source_table='detail', unilateral=False)

    # Prepared document shards use the hex detail link_key as member_key. The
    # same directory can contain archive-fields records with a different identity.
    for item in cited_authorities:
        if item.get('source_id') == 'archive-fields':
            continue
        if link_key := _citation_link_key(item):
            add_citations(item, link_key, _year_from_value(item.get('document_date')), 'cited_authorities')

    # Sort nodes lexicographically and assign dense deterministic u32 IDs.
    node_keys = tuple(sorted(node_hub_by_key))
    key_to_id = {k: i for i, k in enumerate(node_keys)}
    node_datasets = tuple(node_ds_by_key[k] for k in node_keys)
    node_hub_class = tuple(node_hub_by_key[k] for k in node_keys)

    dedup_edges: dict[tuple[int, int, int, int, int, int], GraphEdge] = {}
    for src_k, dst_k, pred_i, prov, sy, ey, flags, src_tbl, conflict, uni in raw_edges:
        s_id = key_to_id[src_k]
        t_id = key_to_id[dst_k]
        sig = (s_id, t_id, pred_i, sy, ey, flags)
        prev = dedup_edges.get(sig)
        if prev is None:
            dedup_edges[sig] = GraphEdge(
                source=s_id,
                target=t_id,
                predicate=pred_i,
                provenance=prov,
                start_year=sy,
                end_year=ey,
                current=True,
                conflict=bool(conflict),
                edge_flags=flags,
                time_precision=TIME_PRECISION_YEAR if sy > 0 else TIME_PRECISION_EXACT_DAY,
                source_table=src_tbl,
                unilateral=uni,
            )
        else:
            merged_prov: ProvenanceTag = 'ASSERTED' if (prev.provenance == 'ASSERTED' or prov == 'ASSERTED') else prev.provenance
            merged_tbl = prev.source_table if (prev.provenance == 'ASSERTED' or prov != 'ASSERTED') else src_tbl
            dedup_edges[sig] = GraphEdge(
                source=s_id,
                target=t_id,
                predicate=pred_i,
                provenance=merged_prov,
                start_year=sy,
                end_year=ey,
                current=True,
                conflict=prev.conflict or bool(conflict),
                edge_flags=prev.edge_flags | flags,
                time_precision=TIME_PRECISION_YEAR if sy > 0 else TIME_PRECISION_EXACT_DAY,
                source_table=merged_tbl,
                unilateral=prev.unilateral and uni,
            )

    edges = tuple(sorted(
        dedup_edges.values(),
        key=lambda e: (e.source, e.target, e.predicate, e.start_year, e.end_year, e.edge_flags),
    ))
    quarantined = _iterative_cycle_edges(len(node_keys), edges, _PARENT_PREDICATES)
    lookup_entries = tuple(
        {'lookup_key': lk, 'dataset': ds, 'node_key': nk, 'node_id': str(key_to_id[nk])}
        for lk, ds, nk in sorted(lookup_map)
        if nk in key_to_id
    )
    return EdgeGraph(
        release_id=rid,
        node_keys=node_keys,
        node_datasets=node_datasets,
        node_hub_class=node_hub_class,
        edges=edges,
        lookup_entries=lookup_entries,
        lookup_key_defs=tuple(dict(entry) for entry in lookup_keys),
        quarantined_edge_indices=quarantined,
        reprint_edge_count=sum(1 for e in edges if e.edge_flags & EDGE_FLAG_REPRINT_LINK),
        cited_authority_edge_count=sum(1 for e in edges if e.predicate == int(Predicate.CITED_AUTHORITY)),
        conduit_node_count=sum(1 for c in node_hub_class if c != CONDUIT_NONE),
    )


def _resolve_authority_node(
    ref: str,
    bill_ids: set[str],
    nomination_ids: set[str],
    ensure_node: Any,
) -> str | None:
    from spicy_docs_citations import parse_selector

    kind, _, key = ref.partition(':')
    candidate = key or ref
    if (not key or kind in ('bill_number', 'bill', 'bills')) and candidate in bill_ids:
        return ensure_node('bills', candidate)
    if not key or kind in ('nomination_id', 'nomination', 'nominations'):
        if candidate in nomination_ids:
            return ensure_node('nominations', candidate)
        # The citation reader emits 118-PN42-2, the release stores 118-pn-42-2.
        nomination = candidate.replace('-PN', '-pn-', 1)
        if nomination in nomination_ids:
            return ensure_node('nominations', nomination)

    # Validate the older graph spellings against the same reader while keeping
    # their existing node keys stable.
    selector = ref
    if kind == 'cfr':
        selector = f'cfr_section:{key}' if '.' in key else f'cfr_part:{key}'
    elif kind == 'usc':
        selector = f'usc_section:{key}'
    elif kind == 'public_law' and re.fullmatch(r'\d+-\d+', key):
        selector = 'public_law:' + key.replace('-', '-public-')
    if parse_selector(selector) is None:
        return None
    return ensure_node('authority', ref)


# ---------------------------------------------------------------------------
# Binary encoders: `csr-v2`, `FSGX0001`, `FSMA0001`, sharded `FSEK0002`
# ---------------------------------------------------------------------------


def _ordered_half_edges(graph: EdgeGraph, *, inverse: bool) -> list[tuple[int, int, GraphEdge, int]]:
    items: list[tuple[int, int, GraphEdge, int]] = []
    for idx, edge in enumerate(graph.edges):
        src, dst = (edge.target, edge.source) if inverse else (edge.source, edge.target)
        items.append((src, dst, edge, idx))
    # Current-first ordering required by `csr-v2`.
    items.sort(key=lambda t: (t[0], not t[2].current, t[1], t[2].predicate, t[2].start_year, t[2].end_year, t[3]))
    return items


def encode_csr_v2_halves(graph: EdgeGraph) -> tuple[bytes, bytes, dict[str, Any]]:
    """Encode ``graph`` into bit-exact forward and inverse ``csr-v2`` halves + ``graph.meta.json``."""
    nodes = len(graph.node_keys)
    n_edges = len(graph.edges)
    halves: list[bytes] = []
    for inverse in (False, True):
        ordered = _ordered_half_edges(graph, inverse=inverse)
        degrees = [0] * nodes
        current_counts = [0] * nodes
        rec_buf = bytearray(n_edges * CSR_RECORD_STRUCT.size)
        for i, (src, dst, edge, orig_idx) in enumerate(ordered):
            degrees[src] += 1
            if edge.current:
                current_counts[src] += 1
            # Inverse half-edges strictly clear ATTR_ASSERTED (`graph_routes.mjs` invariant).
            is_asserted = (not inverse) and (edge.provenance == 'ASSERTED')
            attrs = _pack_attrs(
                edge.predicate,
                current=edge.current,
                asserted=is_asserted,
                conflict=edge.conflict,
                inverse=inverse,
                start_year=edge.start_year,
                end_year=edge.end_year,
                weight_q16=edge.weight_q16,
            )
            quarantined = 1 if orig_idx in graph.quarantined_edge_indices else 0
            CSR_RECORD_STRUCT.pack_into(rec_buf, i * CSR_RECORD_STRUCT.size, dst, attrs, edge.seen, edge.until, edge.span_id, quarantined)
        dir_buf = bytearray((nodes + 1) * CSR_DIR_V2_STRUCT.size)
        offset = 0
        for nid in range(nodes):
            CSR_DIR_V2_STRUCT.pack_into(dir_buf, nid * CSR_DIR_V2_STRUCT.size, offset, current_counts[nid], degrees[nid])
            offset += degrees[nid]
        CSR_DIR_V2_STRUCT.pack_into(dir_buf, nodes * CSR_DIR_V2_STRUCT.size, offset, 0, 0)
        halves.append(bytes(dir_buf) + bytes(rec_buf))
    meta = {
        'format': CSR_V2_FORMAT,
        'nodes': nodes,
        'edges': n_edges,
        'quarantined': len(graph.quarantined_edge_indices),
        'release_id': graph.release_id,
        'audienceScope': 'public',
        'predicates': {p.name: int(p) for p in Predicate},
        'predicateProvenance': {p.name: _PREDICATE_PROVENANCE[int(p)] for p in Predicate},
    }
    return halves[0], halves[1], meta


def encode_csr_v2_bytes(graph: EdgeGraph) -> tuple[bytes, dict[str, Any]]:
    """Encode ``graph`` into bit-exact ``csr-v2`` ``graph.bin`` + ``graph.meta.json``."""
    fwd_bytes, inv_bytes, meta = encode_csr_v2_halves(graph)
    return fwd_bytes + inv_bytes, meta


def encode_fsgx_bytes(
    graph: EdgeGraph,
    *,
    graph_sha256: str = '',
    audience_scope: AudienceScope = 'public',
) -> bytes:
    """Encode bit-exact 64-byte-aligned, CRC32C-verified ``FSGX0001`` companion sidecar."""
    if audience_scope not in ('public', 'enclave_private'):
        raise ValueError(f'Invalid audience_scope {audience_scope!r}')
    if graph_sha256 and not _SHA256_HEX_RE.fullmatch(graph_sha256):
        raise ValueError('graph_sha256 must be empty or 64 lowercase hex characters')
    nodes = len(graph.node_keys)
    fwd = _ordered_half_edges(graph, inverse=False)
    inv = _ordered_half_edges(graph, inverse=True)
    half_edges = len(fwd) + len(inv)
    ordered_all = fwd + inv

    payloads: dict[str, bytes] = {
        'node_hub_class_u8': bytes(graph.node_hub_class),
        'edge_flags_u8': bytes(e.edge_flags & 0xFF for _, _, e, _ in ordered_all),
        'edge_time_precision_u8': bytes(e.time_precision & 0xFF for _, _, e, _ in ordered_all),
        'edge_sentinel_i8': struct.pack(f'<{half_edges}b', *(e.sentinel for _, _, e, _ in ordered_all)) if half_edges else b'',
    }
    crc_map = {name: crc32c(data) for name, data in payloads.items()}
    ordered_names = sorted(payloads)
    sec_meta: dict[str, dict[str, int]] = {}
    header_bytes = b''
    for _ in range(10):
        header_obj = {
            'audienceScope': audience_scope,
            'format': FSGX_FORMAT,
            'graphSha256': graph_sha256,
            'halfEdges': half_edges,
            'nodes': nodes,
            'schemaVersion': FSGX_SCHEMA_VERSION,
            'sections': sec_meta,
        }
        header_bytes = canonical_json_bytes(header_obj)
        cursor = align64(FSGX_PREFIX_STRUCT.size + len(header_bytes))
        next_meta: dict[str, dict[str, int]] = {}
        for name in ordered_names:
            off = align64(cursor)
            next_meta[name] = {'byteLength': len(payloads[name]), 'crc32c': crc_map[name], 'offset': off}
            cursor = off + len(payloads[name])
        if next_meta == sec_meta:
            break
        sec_meta = next_meta
    else:
        raise RuntimeError('FSGX0001 header offset fixpoint did not converge')
    if len(header_bytes) > FSGX_MAX_HEADER_BYTES:
        raise ValueError(f'FSGX0001 header exceeds {FSGX_MAX_HEADER_BYTES} B')

    header_crc = crc32c(header_bytes)
    hdr_end = FSGX_PREFIX_STRUCT.size + len(header_bytes)
    total_len = max((m['offset'] + m['byteLength'] for m in sec_meta.values()), default=align64(hdr_end))
    out = bytearray(total_len)
    FSGX_PREFIX_STRUCT.pack_into(out, 0, FSGX_MAGIC, len(header_bytes), header_crc)
    out[FSGX_PREFIX_STRUCT.size:hdr_end] = header_bytes
    for name in ordered_names:
        off = sec_meta[name]['offset']
        out[off:off + len(payloads[name])] = payloads[name]
    return bytes(out)


def parse_fsgx_header(data: bytes | bytearray | memoryview, *, allow_enclave_private: bool = False) -> dict[str, Any]:
    """Validate an ``FSGX0001`` prefix, CRC32C, audience scope, and section bounds."""
    mv = memoryview(data)
    if len(mv) < FSGX_PREFIX_STRUCT.size:
        raise ValueError('Truncated FSGX0001 prefix')
    magic, header_len, stored_crc = FSGX_PREFIX_STRUCT.unpack_from(mv, 0)
    if magic != FSGX_MAGIC:
        raise ValueError(f'Invalid FSGX0001 magic {magic!r}')
    if header_len <= 0 or header_len > FSGX_MAX_HEADER_BYTES or FSGX_PREFIX_STRUCT.size + header_len > len(mv):
        raise ValueError('Invalid or truncated FSGX0001 header length')
    hdr_bytes = bytes(mv[FSGX_PREFIX_STRUCT.size:FSGX_PREFIX_STRUCT.size + header_len])
    if crc32c(hdr_bytes) != stored_crc:
        raise ValueError('FSGX0001 header CRC32C mismatch')
    header = json.loads(hdr_bytes.decode('utf-8'))
    if header.get('format') != FSGX_FORMAT or header.get('schemaVersion') != FSGX_SCHEMA_VERSION:
        raise ValueError('Unsupported FSGX0001 format or schemaVersion')
    scope = header.get('audienceScope')
    if scope not in ('public', 'enclave_private'):
        raise ValueError(f'Invalid FSGX0001 audienceScope {scope!r}')
    if scope == 'enclave_private' and not allow_enclave_private:
        raise PermissionError('FSGX0001 audienceScope=enclave_private denied in public context')
    for name, sec in header['sections'].items():
        off, blen, scrc = sec['offset'], sec['byteLength'], sec['crc32c']
        if off % FSGX_ALIGN != 0 or off + blen > len(mv):
            raise ValueError(f'FSGX0001 section {name!r} alignment or bounds error')
        if crc32c(mv[off:off + blen]) != scrc:
            raise ValueError(f'FSGX0001 section {name!r} CRC32C mismatch')
    return header


def encode_fsma_bytes(
    graph: EdgeGraph,
    *,
    audience_scope: AudienceScope = 'public',
    compress: bool | None = None,
) -> bytes:
    """Encode a compact ``0 B``-WASM ``FSMA0001`` Macro-Atlas grouped by entity dataset."""
    if audience_scope not in ('public', 'enclave_private'):
        raise ValueError(f'Invalid audience_scope {audience_scope!r}')
    datasets = sorted(set(graph.node_datasets))
    ds_to_comm = {ds: idx for idx, ds in enumerate(datasets)}
    n_super = len(datasets)
    use_u32 = n_super >= FSMA_UNASSIGNED_U16
    flags = FSMA_WIRE_FLAG_U32_COMM if use_u32 else 0

    node_to_comm = [ds_to_comm[ds] for ds in graph.node_datasets]
    sn_node_count = [0] * n_super
    sn_internal = [0] * n_super
    sn_cut = [0] * n_super
    sn_conflict = [0] * n_super
    sn_ext_nbrs: list[set[int]] = [set() for _ in range(n_super)]
    super_edge_counts: dict[tuple[int, int], int] = defaultdict(int)
    super_edge_preds: dict[tuple[int, int], set[int]] = defaultdict(set)
    pred_counts: dict[int, int] = defaultdict(int)
    pred_conflicts: dict[int, int] = defaultdict(int)
    pred_comms: dict[int, set[int]] = defaultdict(set)

    for c in node_to_comm:
        sn_node_count[c] += 1
    for edge in graph.edges:
        sc = node_to_comm[edge.source]
        dc = node_to_comm[edge.target]
        pred_counts[edge.predicate] += 1
        pred_comms[edge.predicate].add(sc)
        pred_comms[edge.predicate].add(dc)
        if edge.conflict:
            pred_conflicts[edge.predicate] += 1
        if sc == dc:
            sn_internal[sc] += 1
            if edge.conflict:
                sn_conflict[sc] += 1
        else:
            sn_cut[sc] += 1
            sn_cut[dc] += 1
            sn_ext_nbrs[sc].add(dc)
            sn_ext_nbrs[dc].add(sc)
            pair = (sc, dc) if sc < dc else (dc, sc)
            super_edge_counts[pair] += 1
            super_edge_preds[pair].add(edge.predicate)
            if edge.conflict:
                sn_conflict[sc] += 1
                sn_conflict[dc] += 1

    stpgc = _compute_stpgc_invariants(len(graph.node_keys), graph.edges)
    sorted_pairs = sorted(super_edge_counts)
    meta = {
        'nodes': len(graph.node_keys),
        'edges': len(graph.edges),
        'stpgc': stpgc,
        'global_predicate_pills': [
            {
                'pred_id': pred_id,
                'edge_count': pred_counts[pred_id],
                'active_nodes': 0,
                'conflict_edges': pred_conflicts[pred_id],
                'communities_spanned': len(pred_comms[pred_id]),
                'max_community_share': 1.0,
                'dispersion_entropy': 0.0,
                'normalized_dispersion': 0.0,
                'scattered_anomaly_flag': False,
            }
            for pred_id in sorted(pred_counts)
        ],
        'global_churn_pills': [],
        'params': {
            'audience_scope': audience_scope,
            'release_id': graph.release_id,
            'community_labels': datasets,
            'reprint_edges': graph.reprint_edge_count,
            'conduit_nodes': graph.conduit_node_count,
        },
    }
    meta_bytes = canonical_json_bytes(meta)
    sn_buf = bytearray(n_super * FSMA_SUPERNODE_STRUCT.size)
    for c in range(n_super):
        total_inc = max(1, sn_internal[c] + sn_cut[c])
        conflict_density = sn_conflict[c] / total_inc
        FSMA_SUPERNODE_STRUCT.pack_into(
            sn_buf,
            c * FSMA_SUPERNODE_STRUCT.size,
            c,
            sn_node_count[c],
            sn_internal[c],
            sn_cut[c],
            len(sn_ext_nbrs[c]),
            0,
            sn_conflict[c],
            0,
            0.0,
            0.0,
            0.0,
            0.0,
            float(len(sn_ext_nbrs[c])),
            0.0,
            float(conflict_density),
            float(conflict_density + len(sn_ext_nbrs[c]) * 0.01),
        )
    if use_u32:
        se_buf = bytearray(len(sorted_pairs) * FSMA_SUPER_EDGE_U32_STRUCT.size)
        for i, (sc, dc) in enumerate(sorted_pairs):
            FSMA_SUPER_EDGE_U32_STRUCT.pack_into(
                se_buf, i * FSMA_SUPER_EDGE_U32_STRUCT.size, sc, dc, super_edge_counts[(sc, dc)], len(super_edge_preds[(sc, dc)]), 0,
            )
        n2c_bytes = struct.pack(f'<{len(node_to_comm)}I', *node_to_comm) if node_to_comm else b''
    else:
        se_buf = bytearray(len(sorted_pairs) * FSMA_SUPER_EDGE_U16_STRUCT.size)
        for i, (sc, dc) in enumerate(sorted_pairs):
            FSMA_SUPER_EDGE_U16_STRUCT.pack_into(
                se_buf, i * FSMA_SUPER_EDGE_U16_STRUCT.size, sc, dc, super_edge_counts[(sc, dc)], len(super_edge_preds[(sc, dc)]), 0,
            )
        n2c_bytes = struct.pack(f'<{len(node_to_comm)}H', *node_to_comm) if node_to_comm else b''

    raw_body = meta_bytes + bytes(sn_buf) + bytes(se_buf) + n2c_bytes
    do_compress = (len(raw_body) > FSMA_COMPRESS_THRESHOLD) if compress is None else bool(compress)
    if do_compress:
        flags |= FSMA_WIRE_FLAG_ZLIB
        body = zlib.compress(raw_body, level=1)
    else:
        body = raw_body
    hdr = FSMA_HDR_STRUCT.pack(FSMA_MAGIC, FSMA_SCHEMA_VERSION, flags, len(meta_bytes), n_super, len(sorted_pairs))
    return hdr + body


def parse_fsma_bytes(data: bytes | bytearray | memoryview, *, allow_enclave_private: bool = False) -> dict[str, Any]:
    """Validate and decode an ``FSMA0001`` payload."""
    mv = memoryview(data)
    if len(mv) < FSMA_HDR_STRUCT.size:
        raise ValueError('Truncated FSMA0001 header')
    magic, ver, flags, meta_len, n_super, n_edges = FSMA_HDR_STRUCT.unpack_from(mv, 0)
    if magic != FSMA_MAGIC or ver != FSMA_SCHEMA_VERSION:
        raise ValueError('Invalid FSMA0001 magic or schema version')
    body = zlib.decompress(bytes(mv[FSMA_HDR_STRUCT.size:])) if (flags & FSMA_WIRE_FLAG_ZLIB) else bytes(mv[FSMA_HDR_STRUCT.size:])
    meta = json.loads(body[:meta_len].decode('utf-8'))
    scope = (meta.get('params') or {}).get('audience_scope')
    if scope == 'enclave_private' and not allow_enclave_private:
        raise PermissionError('FSMA0001 audience_scope=enclave_private denied in public context')
    use_u32 = bool(flags & FSMA_WIRE_FLAG_U32_COMM)
    se_struct = FSMA_SUPER_EDGE_U32_STRUCT if use_u32 else FSMA_SUPER_EDGE_U16_STRUCT
    sn_off = meta_len
    se_off = sn_off + n_super * FSMA_SUPERNODE_STRUCT.size
    n2c_off = se_off + n_edges * se_struct.size
    n_nodes = int(meta['nodes'])
    n2c_bytes = n_nodes * (4 if use_u32 else 2)
    if n2c_off + n2c_bytes != len(body):
        raise ValueError('FSMA0001 body size mismatch')
    supernodes = [FSMA_SUPERNODE_STRUCT.unpack_from(body, sn_off + i * 64) for i in range(n_super)]
    super_edges = [se_struct.unpack_from(body, se_off + i * se_struct.size) for i in range(n_edges)]
    return {'meta': meta, 'supernodes': supernodes, 'super_edges': super_edges, 'compressed': bool(flags & FSMA_WIRE_FLAG_ZLIB)}


def _compute_stpgc_invariants(n_nodes: int, edges: Sequence[GraphEdge]) -> dict[str, int]:
    """Compute exact STPGC ``beta_1`` invariants (``full == 2-core == quotient``)."""
    if n_nodes <= 0:
        return {
            'beta1_full': 0,
            'beta1_2core': 0,
            'beta1_quotient': 0,
            'nodes_2core': 0,
            'edges_2core': 0,
            'bridges_contracted': 0,
            'leaves_peeled': 0,
            'quotient_nodes': 0,
            'quotient_edges': 0,
            'quotient_components': 0,
        }
    adj: list[dict[int, int]] = [defaultdict(int) for _ in range(n_nodes)]
    self_loops = [0] * n_nodes
    simple_edges: set[tuple[int, int]] = set()
    for edge in edges:
        u, v = edge.source, edge.target
        if u == v:
            if self_loops[u] == 0:
                self_loops[u] = 1
        else:
            pair = (u, v) if u < v else (v, u)
            if pair not in simple_edges:
                simple_edges.add(pair)
                adj[u][v] += 1
                adj[v][u] += 1

    def _components(active: set[int]) -> int:
        seen: set[int] = set()
        comps = 0
        for root in active:
            if root in seen:
                continue
            comps += 1
            stack = [root]
            seen.add(root)
            while stack:
                cur = stack.pop()
                for nxt in adj[cur]:
                    if nxt in active and nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
        return comps

    def _deg(u: int) -> int:
        return sum(adj[u].values()) + 2 * self_loops[u]

    e_full = len(simple_edges) + sum(self_loops)
    c_full = _components(set(range(n_nodes)))
    beta1_full = e_full - n_nodes + c_full

    # Iterative 2-core leaf peeling preserves E - V + C exactly.
    active = set(range(n_nodes))
    peel_q: deque[int] = deque(u for u in active if _deg(u) < 2)
    leaves_peeled = 0
    while peel_q:
        u = peel_q.popleft()
        if u not in active or _deg(u) >= 2:
            continue
        active.remove(u)
        leaves_peeled += 1
        for nxt in list(adj[u]):
            adj[nxt].pop(u, None)
            if nxt in active and _deg(nxt) < 2:
                peel_q.append(nxt)
        adj[u].clear()

    nodes_2core = len(active)
    edges_2core = (sum(sum(m.values()) for m in adj) // 2) + sum(self_loops[u] for u in active)
    c_2core = _components(active)
    beta1_2core = edges_2core - nodes_2core + c_2core

    # Contract degree-2 vertices with two distinct neighbors (multigraph edge multiplicity preserved).
    q_active = set(active)
    bridges_contracted = 0
    for v in sorted(active):
        if v not in q_active:
            continue
        if self_loops[v] != 0 or _deg(v) != 2:
            continue
        items = [(nbr, mult) for nbr, mult in adj[v].items() if nbr in q_active]
        if len(items) != 2 or items[0][1] != 1 or items[1][1] != 1:
            continue
        a, _ = items[0]
        b, _ = items[1]
        if a == b:
            continue
        del adj[a][v]
        del adj[b][v]
        adj[v].clear()
        adj[a][b] += 1
        adj[b][a] += 1
        q_active.remove(v)
        bridges_contracted += 1

    q_nodes = len(q_active)
    q_edges = (sum(sum(m.values()) for m in adj) // 2) + sum(self_loops[u] for u in q_active)
    q_comps = _components(q_active)
    beta1_quotient = q_edges - q_nodes + q_comps
    if not (beta1_full == beta1_2core == beta1_quotient and beta1_full >= 0):
        raise RuntimeError(f'STPGC beta_1 invariance violated: {beta1_full}, {beta1_2core}, {beta1_quotient}')
    return {
        'beta1_full': beta1_full,
        'beta1_2core': beta1_2core,
        'beta1_quotient': beta1_quotient,
        'nodes_2core': nodes_2core,
        'edges_2core': edges_2core,
        'bridges_contracted': bridges_contracted,
        'leaves_peeled': leaves_peeled,
        'quotient_nodes': q_nodes,
        'quotient_edges': q_edges,
        'quotient_components': q_comps,
    }


def build_exact_key_shard_manifest(
    graph: EdgeGraph,
    *,
    shard_count: int = 1,
) -> tuple[dict[str, Any], dict[int, dict[str, bytes]]]:
    """Partition lookup keys into true Range-pageable binary ``FSEK0002`` shards."""
    sc = _validate_power_of_two_shards(shard_count)
    buckets: dict[int, list[dict[str, str]]] = defaultdict(list)
    for entry in graph.lookup_entries:
        compact = compact_exact_key(entry['lookup_key'])
        if len(compact) < 2:
            continue
        sid = exact_key_shard_id(compact, sc)
        buckets[sid].append({**entry, 'compact_key': compact})
    shard_blobs: dict[int, dict[str, bytes]] = {}
    shards_meta: list[dict[str, Any]] = []
    num_docs = len(graph.node_keys)
    for sid in sorted(buckets):
        rows = sorted(buckets[sid], key=lambda r: (r['compact_key'], r['lookup_key'], r['node_key']))
        meta_name = f'shard-{sid:05d}.meta.bin'
        pages_name = f'shard-{sid:05d}.pages.bin'
        ext_name = f'shard-{sid:05d}.ext.bin'
        meta_bytes, pages_bytes, ext_bytes, n_keys = encode_fsek2_shard(
            rows,
            num_docs=num_docs,
            pages_filename=pages_name,
            ext_filename=ext_name,
            crc32c_fn=crc32c,
        )
        files = {
            f'exact_keys/{meta_name}': meta_bytes,
            f'exact_keys/{pages_name}': pages_bytes,
        }
        assets: dict[str, Any] = {
            'exactKeysV2Meta': {
                'url': f'exact_keys/{meta_name}',
                'nbytes': len(meta_bytes),
                'sha256': f'sha256:{sha256(meta_bytes).hexdigest()}',
            },
            'exactKeysV2Pages': {
                'url': f'exact_keys/{pages_name}',
                'nbytes': len(pages_bytes),
                'sha256': f'sha256:{sha256(pages_bytes).hexdigest()}',
            },
        }
        if ext_bytes is not None:
            files[f'exact_keys/{ext_name}'] = ext_bytes
            assets['exactKeysV2Ext'] = {
                'url': f'exact_keys/{ext_name}',
                'nbytes': len(ext_bytes),
                'sha256': f'sha256:{sha256(ext_bytes).hexdigest()}',
            }
        shard_blobs[sid] = files
        shards_meta.append({
            'shardId': sid,
            'keys': n_keys,
            'pinnedMetaBytes': len(meta_bytes),
            'assets': assets,
        })
    manifest = {
        'schemaVersion': FSEK2_SHARDS_SCHEMA_VERSION,
        'format': 'fsek0002-shard-manifest-v1',
        'release_id': graph.release_id,
        'hashAlgorithm': FSEK2_COMPACT_HASH_ALG,
        'shardCount': sc,
        'totalKeys': sum(item['keys'] for item in shards_meta),
        'lookupKeys': list(graph.lookup_key_defs),
        'shards': shards_meta,
    }
    return manifest, shard_blobs


# ---------------------------------------------------------------------------
# Reference traversal enforcing `ddk-9l6v` cycle, hub-cap & direction guards
# ---------------------------------------------------------------------------


def traverse_neighbors(
    graph: EdgeGraph,
    node_id: int,
    *,
    direction: Literal['forward', 'inverse', 'both'] = 'both',
    max_hub_degree: int = DEFAULT_MAX_HUB_DEGREE,
    include_reprints: bool = True,
    include_quarantined: bool = False,
) -> dict[str, Any]:
    """Return bounded neighbors with explicit ``direction: 'inverse'`` and hub truncation flags."""
    if not (0 <= node_id < len(graph.node_keys)):
        raise ValueError(f'node_id {node_id} out of range')
    if max_hub_degree < 1:
        raise ValueError('max_hub_degree must be >= 1')
    matches: list[dict[str, Any]] = []
    for idx, edge in enumerate(graph.edges):
        if not include_quarantined and idx in graph.quarantined_edge_indices:
            continue
        if not include_reprints and (edge.edge_flags & EDGE_FLAG_REPRINT_LINK):
            continue
        if direction in ('forward', 'both') and edge.source == node_id:
            matches.append({
                'target': edge.target,
                'target_key': graph.node_keys[edge.target],
                'predicate': Predicate(edge.predicate).name,
                'direction': 'forward',
                'asserted': edge.provenance == 'ASSERTED',
                'provenance': edge.provenance,
                'edge_flags': edge.edge_flags,
                'reprint': bool(edge.edge_flags & EDGE_FLAG_REPRINT_LINK),
                'quarantined': idx in graph.quarantined_edge_indices,
            })
        if direction in ('inverse', 'both') and edge.target == node_id:
            matches.append({
                'target': edge.source,
                'target_key': graph.node_keys[edge.source],
                'predicate': Predicate(edge.predicate).name,
                'direction': 'inverse',
                'asserted': False,
                'provenance': edge.provenance,
                'edge_flags': edge.edge_flags,
                'reprint': bool(edge.edge_flags & EDGE_FLAG_REPRINT_LINK),
                'quarantined': idx in graph.quarantined_edge_indices,
            })
    matches.sort(key=lambda m: (m['direction'], m['target'], m['predicate']))
    total = len(matches)
    capped = matches[:max_hub_degree]
    return {
        'node_id': node_id,
        'node_key': graph.node_keys[node_id],
        'hub_class': graph.node_hub_class[node_id],
        'neighbors': capped,
        'total_degree': total,
        'returned_count': len(capped),
        'max_hub_degree': max_hub_degree,
        'truncated': total > max_hub_degree,
    }


def find_paths(
    graph: EdgeGraph,
    start_id: int,
    target_id: int,
    *,
    max_hops: int = DEFAULT_MAX_PATHS_HOPS,
    max_hub_degree: int = DEFAULT_MAX_HUB_DEGREE,
    block_conduit_transit: bool = True,
    exclude_reprints: bool = False,
) -> dict[str, Any]:
    """Bounded BFS with cycle ``visited`` guard, conduit transit blocking, and hub truncation."""
    if not (0 <= start_id < len(graph.node_keys)) or not (0 <= target_id < len(graph.node_keys)):
        raise ValueError('start_id or target_id out of range')
    if not (1 <= max_hops <= DEFAULT_MAX_PATHS_HOPS):
        raise ValueError(f'max_hops must be in 1..={DEFAULT_MAX_PATHS_HOPS}')
    if start_id == target_id:
        return {'paths': [[start_id]], 'truncated': False, 'conduit_blocked': 0, 'visited_count': 1}
    visited: set[int] = {start_id}
    queue: deque[tuple[int, list[int]]] = deque([(start_id, [start_id])])
    found: list[list[int]] = []
    truncated = False
    conduit_blocked = 0
    while queue:
        cur, path = queue.popleft()
        if len(path) - 1 >= max_hops:
            continue
        step = traverse_neighbors(
            graph,
            cur,
            direction='both',
            max_hub_degree=max_hub_degree,
            include_reprints=not exclude_reprints,
        )
        if step['truncated']:
            truncated = True
        for nbr in step['neighbors']:
            nxt = nbr['target']
            if nxt == target_id:
                found.append([*path, nxt])
                continue
            if block_conduit_transit and graph.node_hub_class[nxt] != CONDUIT_NONE:
                conduit_blocked += 1
                continue
            if nxt in visited:
                continue
            visited.add(nxt)
            queue.append((nxt, [*path, nxt]))
    return {'paths': found, 'truncated': truncated, 'conduit_blocked': conduit_blocked, 'visited_count': len(visited)}


# ---------------------------------------------------------------------------
# Artifact export & Parquet release loader
# ---------------------------------------------------------------------------


def _assert_regular_or_missing(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f'Refusing symlinked edge graph artifact: {path}')
    if path.exists() and not path.is_file():
        raise ValueError(f'Refusing non-file edge graph artifact: {path}')


def _unlink_if_present(path: Path) -> None:
    _assert_regular_or_missing(path)
    if path.is_file():
        path.unlink()


def export_edge_graph(
    graph: EdgeGraph,
    out_dir: Path,
    *,
    shard_count: int = 1,
    audience_scope: AudienceScope = 'public',
    compress_fsma: bool | None = None,
    split_csr_halves: bool | None = None,
    max_single_graph_bytes: int = MAX_SINGLE_CSR_BYTES,
) -> dict[str, Any]:
    """Write deterministic ``csr-v2``, ``FSGX0001``, ``FSMA0001``, ``FSEK0002`` & manifest files."""
    if split_csr_halves is not None and not isinstance(split_csr_halves, bool):
        raise ValueError(f'split_csr_halves must be a bool or None, got {split_csr_halves!r}')
    if isinstance(max_single_graph_bytes, bool) or not isinstance(max_single_graph_bytes, int) or max_single_graph_bytes < 0:
        raise ValueError(f'max_single_graph_bytes must be a non-negative int, got {max_single_graph_bytes!r}')
    out_dir.mkdir(parents=True, exist_ok=True)
    for csr_name in ('graph.bin', 'graph.fwd.bin', 'graph.inv.bin'):
        _assert_regular_or_missing(out_dir / csr_name)
    fwd_bytes, inv_bytes, csr_meta = encode_csr_v2_halves(graph)
    total_csr_bytes = len(fwd_bytes) + len(inv_bytes)
    use_split = (
        split_csr_halves
        if split_csr_halves is not None
        else total_csr_bytes > max_single_graph_bytes
    )
    if use_split:
        fwd_asset = _write_bytes_atomic(out_dir / 'graph.fwd.bin', fwd_bytes)
        inv_asset = _write_bytes_atomic(out_dir / 'graph.inv.bin', inv_bytes)
        _unlink_if_present(out_dir / 'graph.bin')
        csr_hasher = sha256()
        csr_hasher.update(fwd_bytes)
        csr_hasher.update(inv_bytes)
        csr_sha = csr_hasher.hexdigest()
        graph_assets: dict[str, Any] = {
            'graphFwd': {'url': 'graph.fwd.bin', **fwd_asset, 'pinClass': 'range_slice'},
            'graphInv': {'url': 'graph.inv.bin', **inv_asset, 'pinClass': 'range_slice'},
        }
    else:
        csr_asset = _write_bytes_atomic(out_dir / 'graph.bin', fwd_bytes + inv_bytes)
        _unlink_if_present(out_dir / 'graph.fwd.bin')
        _unlink_if_present(out_dir / 'graph.inv.bin')
        csr_sha = csr_asset['sha256'].removeprefix('sha256:')
        graph_assets = {
            'graph': {'url': 'graph.bin', **csr_asset, 'pinClass': 'range_slice'},
        }
    meta_asset = _write_bytes_atomic(out_dir / 'graph.meta.json', canonical_json_bytes(csr_meta) + b'\n')
    fsgx_bytes = encode_fsgx_bytes(graph, graph_sha256=csr_sha, audience_scope=audience_scope)
    fsgx_asset = _write_bytes_atomic(out_dir / 'graph.fsgx', fsgx_bytes)
    fsma_bytes = encode_fsma_bytes(graph, audience_scope=audience_scope, compress=compress_fsma)
    fsma_asset = _write_bytes_atomic(out_dir / 'graph.fsma', fsma_bytes)

    shard_manifest, shard_blobs = build_exact_key_shard_manifest(graph, shard_count=shard_count)
    for files in shard_blobs.values():
        for rel_path, payload in files.items():
            _write_bytes_atomic(out_dir / rel_path, payload)
    exact_asset = _write_bytes_atomic(
        out_dir / 'exact_keys_manifest.json', canonical_json_bytes(shard_manifest) + b'\n',
    )

    def _iter_edge_lines() -> Iterator[bytes]:
        for idx, edge in enumerate(graph.edges):
            base = {
                'release_id': graph.release_id,
                'source_id': edge.source,
                'target_id': edge.target,
                'source_key': graph.node_keys[edge.source],
                'target_key': graph.node_keys[edge.target],
                'predicate': Predicate(edge.predicate).name,
                'predicate_id': edge.predicate,
                'provenance': edge.provenance,
                'source_table': edge.source_table,
                'edge_flags': edge.edge_flags,
                'reprint': bool(edge.edge_flags & EDGE_FLAG_REPRINT_LINK),
                'quarantined': idx in graph.quarantined_edge_indices,
                'start_year': edge.start_year,
                'end_year': None if edge.end_year == OPEN_ENDED_YEAR_SENTINEL else edge.end_year,
            }
            yield canonical_json_bytes({**base, 'direction': 'forward', 'asserted': edge.provenance == 'ASSERTED'}) + b'\n'
            yield canonical_json_bytes({**base, 'direction': 'inverse', 'asserted': False}) + b'\n'

    edges_asset = _write_lines_atomic(out_dir / 'edges.jsonl', _iter_edge_lines())
    nodes_asset = _write_lines_atomic(
        out_dir / 'nodes.jsonl',
        (
            canonical_json_bytes({'id': i, 'key': k, 'dataset': graph.node_datasets[i], 'hub_class': graph.node_hub_class[i]}) + b'\n'
            for i, k in enumerate(graph.node_keys)
        ),
    )

    manifest = {
        'format': EDGE_GRAPH_FORMAT,
        'release_id': graph.release_id,
        'audienceScope': audience_scope,
        'nodes': len(graph.node_keys),
        'edges': len(graph.edges),
        'halfEdges': 2 * len(graph.edges),
        'quarantined': len(graph.quarantined_edge_indices),
        'reprintEdges': graph.reprint_edge_count,
        'citedAuthorityEdges': graph.cited_authority_edge_count,
        'conduitNodes': graph.conduit_node_count,
        'lookupKeyTables': list(EDGE_GRAPH_TABLES),
        'maxHubDegreeDefault': DEFAULT_MAX_HUB_DEGREE,
        'assets': {
            **graph_assets,
            'graphMeta': {'url': 'graph.meta.json', **meta_asset, 'pinClass': 'pinned_meta'},
            'graphExtMeta': {'url': 'graph.fsgx', **fsgx_asset, 'pinClass': 'range_slice', 'audienceScope': audience_scope},
            'macroAtlas': {'url': 'graph.fsma', **fsma_asset, 'pinClass': 'pinned_meta', 'audienceScope': audience_scope},
            'exactKeysManifest': {'url': 'exact_keys_manifest.json', **exact_asset, 'pinClass': 'pinned_meta'},
            'edgesJsonl': {'url': 'edges.jsonl', **edges_asset, 'pinClass': 'export'},
            'nodesJsonl': {'url': 'nodes.jsonl', **nodes_asset, 'pinClass': 'export'},
        },
    }
    _write_bytes_atomic(out_dir / 'edge_graph_manifest.json', canonical_json_bytes(manifest) + b'\n')
    return manifest


_TABLE_NEEDED_COLUMNS: dict[str, tuple[str, ...]] = {
    'members': ('bioguide_id', 'terms'),
    'people': ('person_key', 'bioguide_id'),
    'witnesses': ('witness_key', 'event_id', 'person_key', 'bioguide_id', 'matched_bioguide_id', 'last_listed_on'),
    'organizations': ('org_id', 'parent_org_id', 'has_conflict'),
    'organization_ids': ('org_id', 'scheme', 'value'),
    'meetings': ('event_id', 'meeting_date', 'chamber', 'committees', 'subject_keys'),
    'bills': ('bill_id', 'introduced', 'latest_action_date', 'sponsor_bioguide_id', 'committees', 'related_bills'),
    'nominations': ('nomination_id', 'received', 'latest_action_date', 'committees'),
    'committees': ('system_code', 'parent_system_code', 'chamber'),
    'rosters': ('congress', 'system_code', 'bioguide_id'),
    'roll_call_votes': ('vote_id', 'vote_day', 'vote_date', 'bill_id', 'chamber'),
    'member_votes': ('vote_id', 'member_key', 'bioguide_id', 'state'),
    'detail': (
        'link_key',
        'document_date',
        'published_on',
        'meeting_keys',
        'measure_keys',
        'committee_keys',
        'bioguide_ids',
        'witness_keys',
        'version_keys',
        'package_id',
        'saved_body',
        'alternates',
        'cited_reference',
        'citation_occurrences',
        *_CITATION_EVIDENCE,
    ),
    'cited_authorities': (
        *_CITATION_SOURCES, *_CITATION_TARGETS, *_CITATION_EVIDENCE,
        'source_id', 'document_date', 'citation_kind', 'kind', 'citation_occurrences',
    ),
    'witness_organizations': ('witness_key', 'org_id'),
}


def _check_citation_fields(fields: Collection[str], path: Path) -> None:
    if not any(key in fields for key in _CITATION_SOURCES) or not any(
        key in fields for key in (*_CITATION_TARGETS, 'citation_occurrences', 'observed_reference', 'refusal', 'refused')
    ):
        raise ValueError(f'Expected document and citation fields in {path}')


def _parquet_rows(paths: Iterable[Path], table: str) -> Iterator[dict[str, Any]]:
    """Stream projected columns only. Prepared citation shards can include full document bodies."""
    import pyarrow.parquet as pq

    wanted = _TABLE_NEEDED_COLUMNS.get(table)
    for path in paths:
        with pq.ParquetFile(path) as reader:
            avail = set(reader.schema_arrow.names)
            if table == 'cited_authorities':
                _check_citation_fields(avail, path)
            cols = [c for c in wanted if c in avail] if wanted else None
            if wanted and not cols:
                continue
            for batch in reader.iter_batches(batch_size=4096, columns=cols, use_threads=False):
                yield from batch.to_pylist()


def load_tables_from_release(
    release_dir: Path,
    *,
    include_member_votes: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Load canonical lookup tables + optional ``witness_organizations`` via column-projected PyArrow.

    Skips ``member_votes`` (10M+ individual ballot rows) by default so the edge graph
    fits cleanly inside Cloudflare R2-Range / Worker budgets; pass ``include_member_votes=True``
    only when explicitly requesting full ballot-level nodes.
    """
    loaded: dict[str, list[dict[str, Any]]] = {}
    for table in (*EDGE_GRAPH_TABLES, *_OPTIONAL_LINK_TABLES):
        if table == 'member_votes' and not include_member_votes:
            continue
        single = release_dir / f'{table}.parquet'
        paths = [single] if single.is_file() else sorted(release_dir.glob(f'{table}-*.parquet'))
        if not paths:
            continue
        loaded[table] = list(_parquet_rows(paths, table))
    return loaded


def export_edge_graph_from_release(
    release_dir: Path,
    *,
    release_id: str,
    out_dir: Path,
    shard_count: int = 1,
    audience_scope: AudienceScope = 'public',
    cited_authorities: Iterable[Mapping[str, Any]] | Path | str | None = None,
    include_member_votes: bool = False,
    split_csr_halves: bool | None = None,
    max_single_graph_bytes: int = MAX_SINGLE_CSR_BYTES,
) -> dict[str, Any]:
    """Export a local release with optional prepared citation shards, JSON(L), or row mappings."""
    if cited_authorities is None or isinstance(cited_authorities, (Path, str)):
        cited_authorities = _load_cited_authorities_file(cited_authorities)
    tables = load_tables_from_release(release_dir, include_member_votes=include_member_votes)
    graph = build_edge_graph(tables, release_id=release_id, cited_authorities=cited_authorities)
    return export_edge_graph(
        graph,
        out_dir,
        shard_count=shard_count,
        audience_scope=audience_scope,
        split_csr_halves=split_csr_halves,
        max_single_graph_bytes=max_single_graph_bytes,
    )


def _json_citation_rows(path: Path) -> Iterator[dict[str, Any]]:
    import ijson

    with path.open('rb') as stream:
        # A compact JSON array can occupy a single very long line.
        chunks = iter(lambda: stream.read(4096), b'')
        first = next((chunk.lstrip()[:1] for chunk in chunks if chunk.strip()), b'')
        stream.seek(0)
        if first == b'[':
            rows = ijson.items(stream, 'item')
        elif path.suffix.lower() == '.json':
            rows = [json.load(stream)]
        else:
            rows = (json.loads(line) for line in stream if line.strip())
        try:
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError(f'Expected cited authority objects in {path}')
                _check_citation_fields(row, path)
                yield row
        except ijson.JSONError as exc:
            raise ValueError(f'Invalid citation JSON in {path}') from exc


def _check_citation_values(item: dict[str, Any], path: Path) -> None:
    for field in (*_CITATION_TARGETS, 'cited_reference_aliases'):
        value = item.get(field)
        if value is None:
            continue
        if isinstance(value, str):
            if not value.lstrip().startswith('['):
                continue
            value = item[field] = json.loads(value)
        if not isinstance(value, list) or not all(isinstance(key, str) for key in value):
            raise ValueError(f'Invalid {field} in {path}')


def _iter_cited_authorities_rows(rows: Iterator[dict[str, Any]], path: Path) -> Iterator[dict[str, Any]]:
    for row in rows:
        if not _citation_link_key(row):
            raise ValueError(f'Invalid citation document key in {path}')
        _check_citation_values(row, path)
        # Malformed occurrence evidence must not silently restore a refused facet.
        occurrences = row.get('citation_occurrences')
        if isinstance(occurrences, str):
            occurrences = row['citation_occurrences'] = json.loads(occurrences)
        if occurrences is not None:
            if not isinstance(occurrences, list) or not all(isinstance(occ, dict) for occ in occurrences):
                raise ValueError(f'Expected a citation_occurrences array of objects in {path}')
            for occurrence in occurrences:
                _check_citation_values(occurrence, path)
        yield row


def _load_cited_authorities_file(path: Path | str | None) -> Iterator[dict[str, Any]]:
    """Validate eagerly, then stream document rows from Parquet shards, JSONL or JSON."""
    if path is None:
        return iter(())
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f'Refusing symlinked cited authorities path: {path}')
    if not path.exists():
        raise FileNotFoundError(f'Cited authorities path not found: {path}')
    if path.is_dir():
        shards = sorted(path.glob('*.parquet'))
        if not shards:
            raise ValueError(f'No cited authority Parquet shards in {path}')
        for shard in shards:
            if shard.is_symlink() or not shard.is_file():
                raise ValueError(f'Refusing symlinked or non-file cited authority shard: {shard}')
        rows = _parquet_rows(shards, 'cited_authorities')
    elif not path.is_file():
        raise ValueError(f'Cited authorities path must be a regular file or shard directory: {path}')
    elif path.suffix.lower() == '.parquet':
        rows = _parquet_rows([path], 'cited_authorities')
    else:
        rows = _json_citation_rows(path)
    return _iter_cited_authorities_rows(rows, path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release-dir', required=True, type=Path)
    parser.add_argument('--release-id', required=True)
    parser.add_argument('--out-dir', required=True, type=Path)
    parser.add_argument('--shards', type=int, default=1)
    parser.add_argument('--include-member-votes', action='store_true')
    parser.add_argument('--cited-authorities', type=Path,
                        help='Prepared citation Parquet file, directory of Parquet shards, JSONL or JSON file')
    args = parser.parse_args()
    manifest = export_edge_graph_from_release(
        args.release_dir,
        release_id=args.release_id,
        out_dir=args.out_dir,
        shard_count=args.shards,
        cited_authorities=args.cited_authorities,
        include_member_votes=args.include_member_votes,
    )
    print(json.dumps({
        'release_id': manifest['release_id'],
        'nodes': manifest['nodes'],
        'edges': manifest['edges'],
        'reprintEdges': manifest['reprintEdges'],
        'citedAuthorityEdges': manifest['citedAuthorityEdges'],
        'conduitNodes': manifest['conduitNodes'],
    }, sort_keys=True))


if __name__ == '__main__':
    main()

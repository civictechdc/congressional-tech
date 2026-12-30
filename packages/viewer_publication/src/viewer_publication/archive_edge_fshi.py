"""Build and publish CT ``$0`` R2-Range edge packs (edge graph + ``ct_metadata`` ``FSHI0001``).

Produces:
  1. Edge graph pack (``csr-v2``, ``FSGX0001``, ``FSMA0001``, sharded ``FSEK0002``,
     and ``edge_graph_manifest.json``) via ``archive_edge_graph.export_edge_graph_from_release``.
  2. ``ct_metadata`` ``FSHI0001`` lexical search pack (``sparse_hi.meta.bin``,
     ``sparse_hi.buckets.bin``, ``sparse_hi.ext.bin``, and ``edge_search_manifest.json``)
     matching ``apps/explorer_mcp/cloudflare/src/edge_fshi.ts`` bit-for-bit.

Manifests (``edge_graph_manifest.json`` and ``ct_metadata/edge_search_manifest.json``)
are always uploaded LAST so no partial pack is ever visible to the Cloudflare Worker.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Iterator, Mapping
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .archive_edge_citations import (
    CARRY_PARQUET_FILENAME,
    CitationCarryResult,
    fetch_optional_json,
    prepare_prior_citations,
    write_carry_parquet_from_graph,
)
from .archive_edge_graph import (
    AudienceScope,
    EDGE_GRAPH_TABLES,
    _OPTIONAL_LINK_TABLES,
    _load_cited_authorities_file,
    build_edge_graph,
    canonical_json_bytes,
    export_edge_graph,
    load_tables_from_release,
)
from .archive_search_fields import METADATA_SEARCH

DEFAULT_BUCKET = 'congressional-tech-raw'
DEFAULT_PUBLIC_ORIGIN = 'https://congressional-data.spicygov.ai'
DEFAULT_RELEASE_PREFIX = 'viewer-publications/releases'
DEFAULT_POINTER_KEY = 'viewer-publications/manifest.json'
DEFAULT_EDGE_GRAPH_SHARDS = 64
DEFAULT_FSHI_HOT_HEAD_SIZE = 65_536
DEFAULT_FSHI_BUCKET_BYTES = 4096
DEFAULT_FSHI_INLINE_CAP_BYTES = 128
DEFAULT_FSHI_VAL_CODEC = 'impact_global_u8'
DEFAULT_MIN_CITATION_RATIO = 0.50
MAX_WORKER_WHOLE_GET_BYTES = 16 * 1024 * 1024
MAX_R2_SHARD_BYTES = 300 * 1024 * 1024
_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
_TABLE_NAME_RE = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_HTTP_USER_AGENT = 'congressional-tech-edge-packs/1.0'
_CITATION_FILES = ('cited_authorities.parquet', 'cited_authorities.jsonl', 'cited_authorities.json')
_CITATION_SHARDS = 'cited_authorities'

CT_METADATA_TABLES: tuple[str, ...] = tuple(METADATA_SEARCH.keys())
EDGE_PACK_REQUIRED_PARQUETS: tuple[str, ...] = tuple(
    dict.fromkeys(
        t for t in (*EDGE_GRAPH_TABLES, *_OPTIONAL_LINK_TABLES, *CT_METADATA_TABLES)
        if t != 'member_votes'
    )
)
_CORE_REQUIRED_PARQUETS: frozenset[str] = frozenset({
    'members',
    'people',
    'witnesses',
    'organizations',
    'meetings',
    'bills',
    'committees',
    'detail',
})

_MANIFEST_REL_PATHS: frozenset[str] = frozenset({
    'edge_graph_manifest.json',
    'ct_metadata/edge_search_manifest.json',
})


class FastSearchUnavailableError(RuntimeError):
    """Raised when ``fast_search.sparse_hash_inline`` is not importable in the runtime."""


def _validate_release_id(release_id: str) -> str:
    if not isinstance(release_id, str) or not _SHA256_HEX_RE.fullmatch(release_id):
        raise ValueError(f'release_id must be a 64-character lowercase hex digest, got {release_id!r}')
    return release_id


def _validate_https_origin(origin: str, *, label: str = 'public_origin') -> str:
    if not isinstance(origin, str) or not origin.strip():
        raise ValueError(f'{label} must be a non-empty https:// URL')
    parsed = urlsplit(origin.strip())
    if parsed.scheme != 'https' or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError(f'{label} must be an https:// origin without query or fragment, got {origin!r}')
    return origin.strip().rstrip('/')


def _validate_safe_rel_path(raw: str, *, label: str) -> str:
    if (
        not isinstance(raw, str)
        or not raw
        or raw.startswith('/')
        or raw.endswith('/')
        or '\\' in raw
        or '\x00' in raw
        or '://' in raw
    ):
        raise ValueError(f'Unsafe relative path for {label}: {raw!r}')
    segments = raw.split('/')
    if any(not seg or seg in ('.', '..') for seg in segments):
        raise ValueError(f'Unsafe relative path for {label}: {raw!r}')
    return raw


def _flatten_text_pieces(value: Any, out: list[str]) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        text = value.strip()
        if text:
            out.append(text)
        return
    if isinstance(value, (int, float)):
        out.append(str(value))
        return
    if isinstance(value, Mapping):
        for v in value.values():
            _flatten_text_pieces(v, out)
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            _flatten_text_pieces(item, out)


def _metadata_table_columns(table_spec: Mapping[str, Any]) -> tuple[str, ...]:
    cols: list[str] = []
    seen: set[str] = set()
    for field in table_spec.get('keyFields', ()):
        if field not in seen:
            seen.add(field)
            cols.append(field)
    snippets = table_spec.get('snippetSourceFields', {})
    for role in ('title', 'summary', 'body'):
        for field in snippets.get(role, ()):
            if field not in seen:
                seen.add(field)
                cols.append(field)
    return tuple(cols)


def format_metadata_row(table: str, row: Mapping[str, Any], columns: tuple[str, ...]) -> str:
    """Format one ``ct_metadata`` row deterministically into plain searchable text."""
    pieces: list[str] = [table]
    for col in columns:
        _flatten_text_pieces(row.get(col), pieces)
    return ' '.join(pieces)


def iter_ct_metadata_documents(
    release_dir: Path,
    *,
    table_counts: dict[str, int] | None = None,
) -> Iterator[str]:
    """Stream plain-text searchable documents across the 8 canonical ``METADATA_SEARCH`` tables."""
    import pyarrow.parquet as pq

    for table in CT_METADATA_TABLES:
        spec = METADATA_SEARCH[table]
        wanted = _metadata_table_columns(spec)
        single = release_dir / f'{table}.parquet'
        paths = [single] if single.is_file() else sorted(release_dir.glob(f'{table}-*.parquet'))
        count = 0
        for path in paths:
            reader = pq.ParquetFile(path)
            avail = set(reader.schema_arrow.names)
            cols = [c for c in wanted if c in avail]
            if not cols:
                continue
            for batch in reader.iter_batches(batch_size=4096, columns=cols, use_threads=False):
                for row in batch.to_pylist():
                    yield format_metadata_row(table, row, tuple(cols))
                    count += 1
        if table_counts is not None:
            table_counts[table] = count


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = sha256()
    size = 0
    with path.open('rb') as handle:
        while True:
            chunk = handle.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _write_bytes_atomic(path: Path, payload: bytes) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return {'sha256': sha256(payload).hexdigest(), 'size': len(payload)}


def _import_fshi_writer():
    from . import fshi_writer

    return fshi_writer


def export_ct_metadata_fshi(
    release_dir: Path,
    *,
    release_id: str,
    out_dir: Path,
    hot_head_size: int = DEFAULT_FSHI_HOT_HEAD_SIZE,
    bucket_bytes: int = DEFAULT_FSHI_BUCKET_BYTES,
    inline_cap_bytes: int = DEFAULT_FSHI_INLINE_CAP_BYTES,
    val_codec: str = DEFAULT_FSHI_VAL_CODEC,
    audience_scope: AudienceScope = 'public',
    tmp_dir: Path | None = None,
) -> dict[str, Any]:
    """Build the ``ct_metadata`` ``FSHI0001`` pack and ``edge_search_manifest.json``."""
    _validate_release_id(release_id)
    if audience_scope not in ('public', 'enclave_private'):
        raise ValueError(f'Unsupported audience_scope: {audience_scope!r}')
    if bucket_bytes not in (4096, 8192):
        raise ValueError(f'Edge FSHI0001 requires bucket_bytes in (4096, 8192), got {bucket_bytes}')
    if val_codec not in ('impact_global_u8', 'impact_perterm_u4'):
        raise ValueError(f'Unsupported edge FSHI0001 val_codec: {val_codec!r}')

    writer = _import_fshi_writer()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    table_counts: dict[str, int] = {}

    stats = writer.pack_sparse_hash_inline_streaming(
        iter_ct_metadata_documents(release_dir, table_counts=table_counts),
        out_dir,
        val_codec=val_codec,
        hot_head_size=hot_head_size,
        bucket_bytes=bucket_bytes,
        inline_cap_bytes=inline_cap_bytes,
        tokenizer='plain',
        tmp_dir=tmp_dir,
    )

    meta_path = out_dir / 'sparse_hi.meta.bin'
    buckets_path = out_dir / 'sparse_hi.buckets.bin'
    ext_path = out_dir / 'sparse_hi.ext.bin'
    if not meta_path.is_file():
        raise RuntimeError(f'FSHI0001 pack did not emit {meta_path}')

    meta_sha, meta_size = _sha256_file(meta_path)
    if meta_size > MAX_WORKER_WHOLE_GET_BYTES:
        raise ValueError(
            f'sparse_hi.meta.bin ({meta_size} B) exceeds Worker whole-GET cap ({MAX_WORKER_WHOLE_GET_BYTES} B); '
            f'lower hot_head_size (currently {hot_head_size})'
        )

    files_meta: dict[str, dict[str, Any]] = {
        'meta': {'url': 'sparse_hi.meta.bin', 'sha256': meta_sha, 'size': meta_size},
    }
    buckets_url: str | None = None
    if buckets_path.is_file() and buckets_path.stat().st_size > 0:
        b_sha, b_size = _sha256_file(buckets_path)
        if b_size > MAX_R2_SHARD_BYTES:
            raise ValueError(f'sparse_hi.buckets.bin ({b_size} B) exceeds {MAX_R2_SHARD_BYTES} B shard cap')
        buckets_url = 'sparse_hi.buckets.bin'
        files_meta['buckets'] = {'url': buckets_url, 'sha256': b_sha, 'size': b_size}
    ext_url: str | None = None
    if ext_path.is_file() and ext_path.stat().st_size > 0:
        e_sha, e_size = _sha256_file(ext_path)
        if e_size > MAX_R2_SHARD_BYTES:
            raise ValueError(f'sparse_hi.ext.bin ({e_size} B) exceeds {MAX_R2_SHARD_BYTES} B shard cap')
        ext_url = 'sparse_hi.ext.bin'
        files_meta['ext'] = {'url': ext_url, 'sha256': e_sha, 'size': e_size}

    manifest: dict[str, Any] = {
        'release_id': release_id,
        'audienceScope': audience_scope,
        'format': 'FSHI0001',
        'collection': 'ct_metadata',
        'tokenizer': 'plain',
        'valCodec': val_codec,
        'numDocs': int(getattr(stats, 'num_docs', sum(table_counts.values()))),
        'vocabSize': int(getattr(stats, 'vocab_size', 0)),
        'hotHeadSize': int(getattr(stats, 'hot_head_size', 0)),
        'numBuckets': int(getattr(stats, 'num_buckets', 0)),
        'metaUrl': 'sparse_hi.meta.bin',
        'bucketsUrl': buckets_url,
        'extUrl': ext_url,
        'tables': table_counts,
        'files': files_meta,
    }
    _write_bytes_atomic(out_dir / 'edge_search_manifest.json', canonical_json_bytes(manifest) + b'\n')
    return manifest


def _assert_no_symlinks_in_rel_path(out_dir: Path, rel: str) -> Path:
    safe_rel = _validate_safe_rel_path(rel, label='edge pack asset')
    cur = out_dir
    for part in safe_rel.split('/'):
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f'Edge pack path must not be a symlink: {safe_rel}')
    if not cur.is_file():
        raise FileNotFoundError(f'Missing referenced edge pack file: {safe_rel}')
    return cur


def _is_whole_get_asset(rel: str) -> bool:
    if rel in {
        'edge_graph_manifest.json',
        'graph.meta.json',
        'graph.fsma',
        'exact_keys_manifest.json',
        'ct_metadata/edge_search_manifest.json',
        'ct_metadata/sparse_hi.meta.bin',
    }:
        return True
    return rel.startswith('exact_keys/') and rel.endswith('.meta.bin')


def _referenced_edge_pack_paths(
    out_dir: Path,
    *,
    release_id: str | None = None,
    include_exports: bool = False,
) -> list[str]:
    """Derive exact relative upload paths strictly from emitted manifests (never stale leftovers)."""
    rel_paths: list[str] = []
    seen: set[str] = set()

    def _add(rel: str) -> None:
        safe = _validate_safe_rel_path(rel, label='manifest asset')
        if safe not in seen:
            seen.add(safe)
            rel_paths.append(safe)

    graph_manifest_path = out_dir / 'edge_graph_manifest.json'
    if graph_manifest_path.is_symlink():
        raise ValueError('Edge pack path must not be a symlink: edge_graph_manifest.json')
    if graph_manifest_path.is_file():
        g_manifest = json.loads(graph_manifest_path.read_text(encoding='utf-8'))
        if release_id is not None and g_manifest.get('release_id') != release_id:
            raise ValueError(
                f'edge_graph_manifest.json release_id {g_manifest.get("release_id")!r} != expected {release_id!r}'
            )
        assets = g_manifest.get('assets')
        if not isinstance(assets, Mapping):
            raise ValueError('edge_graph_manifest.json missing assets mapping')
        for key, entry in assets.items():
            if not include_exports and key in ('edgesJsonl', 'nodesJsonl'):
                continue
            if not isinstance(entry, Mapping) or not isinstance(entry.get('url'), str):
                raise ValueError(f'Invalid asset entry in edge_graph_manifest.json: {key}')
            _add(entry['url'])
        exact_entry = assets.get('exactKeysManifest')
        if isinstance(exact_entry, Mapping) and isinstance(exact_entry.get('url'), str):
            exact_path = _assert_no_symlinks_in_rel_path(out_dir, exact_entry['url'])
            exact_doc = json.loads(exact_path.read_text(encoding='utf-8'))
            for shard in exact_doc.get('shards', ()):
                if not isinstance(shard, Mapping):
                    continue
                shard_assets = shard.get('assets')
                if not isinstance(shard_assets, Mapping):
                    raise ValueError(f'Shard entry missing assets mapping in {exact_entry["url"]}')
                for asset_key in ('exactKeysV2Meta', 'exactKeysV2Pages', 'exactKeysV2Ext'):
                    asset = shard_assets.get(asset_key)
                    if asset is None:
                        continue
                    if not isinstance(asset, Mapping) or not isinstance(asset.get('url'), str) or not asset['url']:
                        raise ValueError(f'Invalid shard asset {asset_key} in {exact_entry["url"]}')
                    _add(asset['url'])
        _add('edge_graph_manifest.json')

    fshi_manifest_path = out_dir / 'ct_metadata/edge_search_manifest.json'
    if (out_dir / 'ct_metadata').is_symlink() or fshi_manifest_path.is_symlink():
        raise ValueError('Edge pack path must not be a symlink: ct_metadata/edge_search_manifest.json')
    if fshi_manifest_path.is_file():
        f_manifest = json.loads(fshi_manifest_path.read_text(encoding='utf-8'))
        if release_id is not None and f_manifest.get('release_id') != release_id:
            raise ValueError(
                f'ct_metadata/edge_search_manifest.json release_id {f_manifest.get("release_id")!r} '
                f'!= expected {release_id!r}'
            )
        for url_key in ('metaUrl', 'bucketsUrl', 'extUrl'):
            val = f_manifest.get(url_key)
            if isinstance(val, str) and val:
                _add(f'ct_metadata/{_validate_safe_rel_path(val, label=url_key)}')
        _add('ct_metadata/edge_search_manifest.json')

    return rel_paths


def validate_edge_pack_limits(
    out_dir: Path,
    *,
    release_id: str | None = None,
    include_exports: bool = False,
) -> list[tuple[str, Path, int]]:
    """Verify Worker whole-GET (16 MiB), R2 shard (< 300 MiB), and no-symlink caps; return manifest-last order."""
    out_dir = Path(out_dir)
    if out_dir.is_symlink():
        raise ValueError(f'Edge pack out_dir must not be a symlink: {out_dir}')
    for entry in sorted(out_dir.rglob('*')):
        if entry.is_symlink():
            raise ValueError(f'Edge pack contains forbidden symlink: {entry.relative_to(out_dir).as_posix()}')

    referenced = _referenced_edge_pack_paths(out_dir, release_id=release_id, include_exports=include_exports)
    if not referenced:
        raise ValueError(f'No edge pack manifests found under {out_dir}')

    data_files: list[tuple[str, Path, int]] = []
    manifest_files: list[tuple[str, Path, int]] = []
    for rel in sorted(referenced):
        path = _assert_no_symlinks_in_rel_path(out_dir, rel)
        size = path.stat().st_size
        if size > MAX_R2_SHARD_BYTES:
            raise ValueError(f'Edge pack file {rel} ({size} B) exceeds R2 shard cap ({MAX_R2_SHARD_BYTES} B)')
        if _is_whole_get_asset(rel) and size > MAX_WORKER_WHOLE_GET_BYTES:
            raise ValueError(
                f'Edge pack whole-GET file {rel} ({size} B) exceeds Worker cap ({MAX_WORKER_WHOLE_GET_BYTES} B)'
            )
        if rel in _MANIFEST_REL_PATHS:
            manifest_files.append((rel, path, size))
        else:
            data_files.append((rel, path, size))
    return [*data_files, *manifest_files]


def _content_type_for(rel_path: str) -> str:
    if rel_path.endswith('.json'):
        return 'application/json'
    if rel_path.endswith('.jsonl'):
        return 'application/x-ndjson'
    return 'application/octet-stream'


def _create_r2_client() -> Any:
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


def validate_publish_ratchets(
    out_dir: Path,
    *,
    require_fshi: bool = True,
    prior_cited_edges: int | None = None,
    min_citation_ratio: float = DEFAULT_MIN_CITATION_RATIO,
    allow_citation_drop: bool = False,
) -> dict[str, Any]:
    """Fail closed if ``FSHI0001`` is missing/empty or ``CITED_AUTHORITY`` edges plunged."""
    out_dir = Path(out_dir)
    if isinstance(min_citation_ratio, bool) or not isinstance(min_citation_ratio, (int, float)):
        raise ValueError(f'min_citation_ratio must be a finite float in (0, 1], got {min_citation_ratio!r}')
    ratio = float(min_citation_ratio)
    if not math.isfinite(ratio) or ratio <= 0.0 or ratio > 1.0:
        raise ValueError(f'min_citation_ratio must be in (0, 1], got {min_citation_ratio!r}')

    fshi_num_docs: int | None = None
    if require_fshi:
        fshi_manifest_path = out_dir / 'ct_metadata/edge_search_manifest.json'
        if fshi_manifest_path.is_symlink() or not fshi_manifest_path.is_file():
            raise ValueError('Refusing to publish: missing ct_metadata/edge_search_manifest.json')
        f_manifest = json.loads(fshi_manifest_path.read_text(encoding='utf-8'))
        if not isinstance(f_manifest, Mapping) or f_manifest.get('format') != 'FSHI0001':
            raise ValueError('Refusing to publish: ct_metadata/edge_search_manifest.json format must be FSHI0001')
        raw_docs = f_manifest.get('numDocs')
        if isinstance(raw_docs, bool) or not isinstance(raw_docs, int) or raw_docs <= 0:
            raise ValueError(f'Refusing to publish: ct_metadata FSHI0001 numDocs must be > 0, got {raw_docs!r}')
        fshi_num_docs = raw_docs

    graph_manifest_path = out_dir / 'edge_graph_manifest.json'
    if graph_manifest_path.is_symlink() or not graph_manifest_path.is_file():
        raise ValueError('Refusing to publish: missing edge_graph_manifest.json')
    g_manifest = json.loads(graph_manifest_path.read_text(encoding='utf-8'))
    raw_cited = g_manifest.get('citedAuthorityEdges', 0) if isinstance(g_manifest, Mapping) else None
    if isinstance(raw_cited, bool) or not isinstance(raw_cited, int) or raw_cited < 0:
        raise ValueError(f'Invalid citedAuthorityEdges in edge_graph_manifest.json: {raw_cited!r}')
    new_cited = raw_cited

    if prior_cited_edges is not None:
        if isinstance(prior_cited_edges, bool) or not isinstance(prior_cited_edges, int) or prior_cited_edges < 0:
            raise ValueError(f'Invalid prior_cited_edges: {prior_cited_edges!r}')
        if prior_cited_edges > 0 and not allow_citation_drop:
            min_allowed = max(1, math.ceil(prior_cited_edges * ratio))
            if new_cited == 0:
                raise ValueError(
                    f'Refusing to publish: citedAuthorityEdges dropped from {prior_cited_edges} to 0 '
                    '(pass --allow-citation-drop only for an intentional full reset)'
                )
            if new_cited < min_allowed:
                raise ValueError(
                    f'Refusing to publish: citedAuthorityEdges dropped from {prior_cited_edges} to {new_cited} '
                    f'(< {min_allowed} at min_citation_ratio={ratio:.2f})'
                )

    return {
        'fshiNumDocs': fshi_num_docs,
        'citedAuthorityEdges': new_cited,
        'priorCitedAuthorityEdges': prior_cited_edges,
        'minCitationRatio': ratio,
        'allowCitationDrop': bool(allow_citation_drop),
    }


def upload_edge_packs_s3(
    out_dir: Path,
    *,
    release_id: str,
    s3_client: Any,
    bucket: str = DEFAULT_BUCKET,
    release_prefix: str = DEFAULT_RELEASE_PREFIX,
    include_exports: bool = False,
    require_fshi: bool = True,
    prior_cited_edges: int | None = None,
    min_citation_ratio: float = DEFAULT_MIN_CITATION_RATIO,
    allow_citation_drop: bool = False,
) -> list[dict[str, Any]]:
    """Upload validated edge packs to R2 with manifests strictly LAST and identity Content-Encoding."""
    _validate_release_id(release_id)
    safe_prefix = _validate_safe_rel_path(release_prefix.strip('/'), label='release_prefix')
    prefix = f'{safe_prefix}/{release_id}'
    validate_publish_ratchets(
        out_dir,
        require_fshi=require_fshi,
        prior_cited_edges=prior_cited_edges,
        min_citation_ratio=min_citation_ratio,
        allow_citation_drop=allow_citation_drop,
    )
    ordered = validate_edge_pack_limits(out_dir, release_id=release_id, include_exports=include_exports)
    uploaded: list[dict[str, Any]] = []
    for rel, path, size in ordered:
        key = f'{prefix}/{rel}'
        digest, actual_size = _sha256_file(path)
        if actual_size != size:
            raise RuntimeError(f'File size changed during upload preparation: {rel}')
        with path.open('rb') as handle:
            s3_client.put_object(
                Bucket=bucket,
                Key=key,
                Body=handle,
                ContentType=_content_type_for(rel),
            )
        uploaded.append({'key': key, 'relative_path': rel, 'size': actual_size, 'sha256': digest})
    return uploaded


_HTTP_DOWNLOAD_CHUNK_BYTES = 1 << 20


def _http_open(url: str) -> Any:
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc:
        raise ValueError(f'Refusing non-HTTPS URL: {url!r}')
    req = Request(url, headers={'User-Agent': _HTTP_USER_AGENT})
    return urlopen(req, timeout=120)


def _http_get_bytes(url: str) -> bytes:
    with _http_open(url) as resp:
        return resp.read()


def _download_verified_file(url: str, target: Path, expected_sha: str, *, label: str) -> None:
    """Stream an HTTPS object to disk in chunks, verify SHA-256, and commit atomically."""
    if target.is_symlink():
        raise ValueError(f'Refusing to overwrite symlinked release target: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.is_symlink():
        raise ValueError(f'Release download directory must not be a symlink: {target.parent}')
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.', suffix='.tmp')
    tmp_path = Path(tmp_name)
    hasher = sha256()
    try:
        with os.fdopen(fd, 'wb') as out, _http_open(url) as resp:
            while chunk := resp.read(_HTTP_DOWNLOAD_CHUNK_BYTES):
                hasher.update(chunk)
                out.write(chunk)
        got_sha = hasher.hexdigest()
        if got_sha != expected_sha:
            raise ValueError(f'SHA-256 mismatch downloading {label}: expected {expected_sha}, got {got_sha}')
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def resolve_live_release_id(
    *,
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    pointer_key: str = DEFAULT_POINTER_KEY,
    pointer_url: str | None = None,
    retries: int = 3,
) -> str:
    if pointer_url is not None and pointer_url.strip():
        url = pointer_url.strip()
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.netloc:
            raise ValueError(f'Refusing non-HTTPS pointer URL: {url!r}')
    else:
        origin = _validate_https_origin(public_origin)
        safe_pointer = _validate_safe_rel_path(pointer_key.lstrip('/'), label='pointer_key')
        url = f'{origin}/{safe_pointer}'
    last_exc: Exception | None = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            payload = json.loads(_http_get_bytes(url).decode('utf-8'))
            break
        except HTTPError as exc:
            if exc.code < 500 or attempt + 1 >= attempts:
                raise
            last_exc = exc
            time.sleep(0.5 * (attempt + 1))
        except (URLError, TimeoutError, OSError) as exc:
            if attempt + 1 >= attempts:
                raise
            last_exc = exc
            time.sleep(0.5 * (attempt + 1))
    else:
        assert last_exc is not None
        raise last_exc
    if not isinstance(payload, Mapping):
        raise ValueError('Live release pointer must be a JSON object')
    return _validate_release_id(str(payload.get('release_id', '')))


def _published_citation_files(by_name: Mapping[str, Any]) -> Iterator[str]:
    """Live-pointer jobs may only fetch files listed in the selected release manifest."""
    for name in _CITATION_FILES:
        if name in by_name:
            yield name
            return
    for name in by_name:
        if not name.startswith(f'{_CITATION_SHARDS}/') or not name.endswith('.parquet'):
            continue
        if not re.fullmatch(r'[A-Za-z0-9_.-]+\.parquet', name.split('/', 1)[1]):
            raise ValueError(f'Invalid cited authority shard name: {name!r}')
        yield name


def download_release_parquets(
    release_id: str,
    dest_dir: Path,
    *,
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    release_prefix: str = DEFAULT_RELEASE_PREFIX,
    tables: Iterable[str] = EDGE_PACK_REQUIRED_PARQUETS,
    include_cited_authorities: bool = False,
) -> Path:
    """Download and SHA-256-verify the requested tables and optional published citations."""
    _validate_release_id(release_id)
    origin = _validate_https_origin(public_origin)
    safe_prefix = _validate_safe_rel_path(release_prefix.strip('/'), label='release_prefix')
    validated_tables: list[str] = []
    for t in tables:
        if not isinstance(t, str) or not _TABLE_NAME_RE.fullmatch(t):
            raise ValueError(f'Invalid table name for edge pack download: {t!r}')
        validated_tables.append(t)

    dest_dir = Path(dest_dir)
    if dest_dir.is_symlink():
        raise ValueError(f'Release download directory must not be a symlink: {dest_dir}')
    dest_dir.mkdir(parents=True, exist_ok=True)
    base = f'{origin}/{safe_prefix}/{release_id}'
    manifest_bytes = _http_get_bytes(f'{base}/manifest.json')
    manifest = json.loads(manifest_bytes.decode('utf-8'))
    if not isinstance(manifest, Mapping) or manifest.get('release_id') != release_id:
        raise ValueError(
            f'Remote manifest.json release_id {manifest.get("release_id") if isinstance(manifest, Mapping) else None!r} '
            f'does not match expected {release_id!r}'
        )
    files_list = manifest.get('files')
    if not isinstance(files_list, list) or not files_list:
        raise ValueError('Remote manifest.json missing non-empty files list')

    by_name = {
        entry['name']: entry
        for entry in files_list
        if isinstance(entry, Mapping) and isinstance(entry.get('name'), str)
    }
    requested_set = set(validated_tables)
    missing_core = sorted(t for t in (_CORE_REQUIRED_PARQUETS & requested_set) if f'{t}.parquet' not in by_name)
    if missing_core:
        raise ValueError(f'Remote manifest.json missing required core tables: {", ".join(missing_core)}')

    names = {f'{table}.parquet' for table in requested_set}
    if include_cited_authorities:
        names.update(_published_citation_files(by_name))

    for name in sorted(names):
        entry = by_name.get(name)
        if entry is None:
            continue
        expected_sha = _validate_release_id(str(entry.get('sha256', '')).lower())
        target = dest_dir / name
        if target.is_symlink():
            raise ValueError(f'Refusing symlinked release file target: {target}')
        if target.parent.is_symlink():
            raise ValueError(f'Release download directory must not be a symlink: {target.parent}')
        if target.is_file():
            cur_sha, _ = _sha256_file(target)
            if cur_sha == expected_sha:
                continue
        _download_verified_file(f'{base}/{name}', target, expected_sha, label=name)
    return dest_dir


def _discover_cited_authorities(release_dir: Path) -> Path | None:
    """Prefer a single published file, then a directory containing prepared Parquet shards."""
    for name in _CITATION_FILES:
        path = release_dir / name
        if path.is_symlink():
            raise ValueError(f'Refusing symlinked cited authorities file in release: {path}')
        if path.is_file():
            return path
    shards = release_dir / _CITATION_SHARDS
    if shards.is_symlink():
        raise ValueError(f'Refusing symlinked cited authorities directory in release: {shards}')
    if shards.is_dir():
        entries = sorted(shards.glob('*.parquet'))
        for entry in entries:
            if entry.is_symlink() or not entry.is_file():
                raise ValueError(f'Refusing symlinked or non-file cited authority shard in release: {entry}')
        if entries:
            return shards
    return None


def _attach_citation_carry_parquet(
    graph: Any,
    release_dir: Path,
    out_dir: Path,
    *,
    audience_scope: AudienceScope,
) -> dict[str, Any] | None:
    carry_meta = write_carry_parquet_from_graph(graph, release_dir, out_dir, audience_scope=audience_scope)
    if carry_meta is None:
        return None
    if carry_meta['nbytes'] > MAX_R2_SHARD_BYTES:
        (out_dir / CARRY_PARQUET_FILENAME).unlink(missing_ok=True)
        raise ValueError(
            f'{CARRY_PARQUET_FILENAME} ({carry_meta["nbytes"]} B) exceeds R2 shard cap ({MAX_R2_SHARD_BYTES} B)'
        )
    graph_manifest_path = out_dir / 'edge_graph_manifest.json'
    g_manifest = json.loads(graph_manifest_path.read_text(encoding='utf-8'))
    assets = dict(g_manifest.get('assets') or {})
    assets['citedAuthoritiesCarry'] = {
        'url': carry_meta['url'],
        'sha256': carry_meta['sha256'],
        'etag': carry_meta['etag'],
        'nbytes': carry_meta['nbytes'],
        'pinClass': carry_meta['pinClass'],
        'audienceScope': carry_meta['audienceScope'],
    }
    g_manifest['assets'] = assets
    _write_bytes_atomic(graph_manifest_path, canonical_json_bytes(g_manifest) + b'\n')
    return carry_meta


def _load_prior_edge_graph_manifest(
    prior_release_id: str,
    *,
    public_origin: str,
    release_prefix: str,
) -> Mapping[str, Any] | None:
    _validate_release_id(prior_release_id)
    origin = _validate_https_origin(public_origin)
    safe_prefix = _validate_safe_rel_path(release_prefix.strip('/'), label='release_prefix')
    url = f'{origin}/{safe_prefix}/{prior_release_id}/edge_graph_manifest.json'
    manifest = fetch_optional_json(url, _http_open)
    if manifest is not None and manifest.get('release_id') != prior_release_id:
        raise ValueError(
            f'Prior edge_graph_manifest.json release_id {manifest.get("release_id")!r} '
            f'!= expected {prior_release_id!r}'
        )
    return manifest


def build_edge_packs(
    release_dir: Path,
    *,
    release_id: str,
    out_dir: Path,
    shard_count: int = DEFAULT_EDGE_GRAPH_SHARDS,
    hot_head_size: int = DEFAULT_FSHI_HOT_HEAD_SIZE,
    bucket_bytes: int = DEFAULT_FSHI_BUCKET_BYTES,
    inline_cap_bytes: int = DEFAULT_FSHI_INLINE_CAP_BYTES,
    val_codec: str = DEFAULT_FSHI_VAL_CODEC,
    audience_scope: AudienceScope = 'public',
    include_member_votes: bool = False,
    cited_authorities: Path | None = None,
    prior_release_id: str | None = None,
    public_origin: str = DEFAULT_PUBLIC_ORIGIN,
    release_prefix: str = DEFAULT_RELEASE_PREFIX,
    min_citation_ratio: float = DEFAULT_MIN_CITATION_RATIO,
    allow_citation_drop: bool = False,
    skip_fshi: bool = False,
    allow_missing_fshi: bool = False,
    tmp_dir: Path | None = None,
) -> dict[str, Any]:
    """Build edge graph pack + ``ct_metadata`` ``FSHI0001`` pack and enforce publish ratchets."""
    _validate_release_id(release_id)
    if prior_release_id is not None:
        _validate_release_id(prior_release_id)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    citation_source = 'explicit' if cited_authorities is not None else 'none'
    if cited_authorities is None:
        cited_authorities = _discover_cited_authorities(release_dir)
        if cited_authorities is not None:
            citation_source = 'release_sidecar'

    def _export_graph(cit_path: Path | None) -> tuple[Any, dict[str, Any]]:
        cited_rows = _load_cited_authorities_file(cit_path)
        tables = load_tables_from_release(release_dir, include_member_votes=include_member_votes)
        graph_obj = build_edge_graph(tables, release_id=release_id, cited_authorities=cited_rows)
        manifest_obj = export_edge_graph(
            graph_obj,
            out_dir,
            shard_count=shard_count,
            audience_scope=audience_scope,
            max_single_graph_bytes=MAX_R2_SHARD_BYTES,
        )
        return graph_obj, manifest_obj

    prior_manifest: Mapping[str, Any] | None = None
    prior_cited_edges: int | None = None
    carry_result: CitationCarryResult | None = None
    if prior_release_id is not None:
        prior_manifest = _load_prior_edge_graph_manifest(
            prior_release_id,
            public_origin=public_origin,
            release_prefix=release_prefix,
        )
        if prior_manifest is not None:
            raw_prior = prior_manifest.get('citedAuthorityEdges', 0)
            if isinstance(raw_prior, bool) or not isinstance(raw_prior, int) or raw_prior < 0:
                raise ValueError(f'Invalid citedAuthorityEdges in prior edge_graph_manifest.json: {raw_prior!r}')
            prior_cited_edges = raw_prior
        if cited_authorities is None:
            origin = _validate_https_origin(public_origin)
            safe_prefix = _validate_safe_rel_path(release_prefix.strip('/'), label='release_prefix')
            with tempfile.TemporaryDirectory(prefix='ct-cite-carry-') as fallback_tmp:
                carry_tmp = Path(tmp_dir) if tmp_dir is not None else Path(fallback_tmp)
                carry_tmp.mkdir(parents=True, exist_ok=True)
                carry_result = prepare_prior_citations(
                    release_dir,
                    prior_release_id=prior_release_id,
                    prior_edge_graph_manifest=prior_manifest,
                    public_origin=origin,
                    release_prefix=safe_prefix,
                    tmp_dir=carry_tmp,
                    http_open=_http_open,
                    validate_safe_rel_path=lambda raw: _validate_safe_rel_path(raw, label='prior citation asset'),
                    citation_files_from_manifest=lambda by_name: sorted(_published_citation_files(by_name)),
                    load_cited_rows=_load_cited_authorities_file,
                )
                cited_authorities = carry_result.path
                citation_source = carry_result.source
                graph_obj, graph_manifest = _export_graph(cited_authorities)
        else:
            graph_obj, graph_manifest = _export_graph(cited_authorities)
    else:
        graph_obj, graph_manifest = _export_graph(cited_authorities)

    carry_asset = _attach_citation_carry_parquet(graph_obj, release_dir, out_dir, audience_scope=audience_scope)
    fshi_manifest: dict[str, Any] | None = None
    fshi_skipped_reason: str | None = None
    if not skip_fshi:
        try:
            fshi_manifest = export_ct_metadata_fshi(
                release_dir,
                release_id=release_id,
                out_dir=out_dir / 'ct_metadata',
                hot_head_size=hot_head_size,
                bucket_bytes=bucket_bytes,
                inline_cap_bytes=inline_cap_bytes,
                val_codec=val_codec,
                audience_scope=audience_scope,
                tmp_dir=tmp_dir,
            )
        except FastSearchUnavailableError as exc:
            if allow_missing_fshi:
                fshi_skipped_reason = str(exc)
            else:
                raise
    if fshi_manifest is None:
        stale_fshi_manifest = out_dir / 'ct_metadata/edge_search_manifest.json'
        if stale_fshi_manifest.is_symlink() or stale_fshi_manifest.is_file():
            stale_fshi_manifest.unlink()

    ratchet = validate_publish_ratchets(
        out_dir,
        require_fshi=not skip_fshi and not allow_missing_fshi,
        prior_cited_edges=prior_cited_edges,
        min_citation_ratio=min_citation_ratio,
        allow_citation_drop=allow_citation_drop,
    )
    upload_plan = validate_edge_pack_limits(out_dir, release_id=release_id, include_exports=False)
    return {
        'release_id': release_id,
        'audienceScope': audience_scope,
        'edge_graph': {
            'nodes': graph_manifest['nodes'],
            'edges': graph_manifest['edges'],
            'reprintEdges': graph_manifest['reprintEdges'],
            'citedAuthorityEdges': graph_manifest['citedAuthorityEdges'],
            'conduitNodes': graph_manifest['conduitNodes'],
            'shards': shard_count,
        },
        'citations': {
            'source': citation_source,
            'priorReleaseId': prior_release_id,
            'priorCitedAuthorityEdges': prior_cited_edges,
            'carriedForwardDocs': carry_result.carried_forward_docs if carry_result else 0,
            'carriedForwardEdges': carry_result.carried_forward_edges if carry_result else 0,
            'bodiesWithoutCarriedCitations': carry_result.bodies_without_carried_citations if carry_result else 0,
            'skippedUnmappedTargets': carry_result.skipped_unmapped_targets if carry_result else 0,
            'carryParquetRows': carry_asset['rows'] if carry_asset else 0,
        },
        'ratchet': ratchet,
        'ct_metadata_fshi': (
            {
                'numDocs': fshi_manifest['numDocs'],
                'vocabSize': fshi_manifest['vocabSize'],
                'hotHeadSize': fshi_manifest['hotHeadSize'],
                'numBuckets': fshi_manifest['numBuckets'],
                'tables': fshi_manifest['tables'],
                'files': fshi_manifest['files'],
            }
            if fshi_manifest is not None
            else (
                {'status': 'skipped_fast_search_unavailable', 'reason': fshi_skipped_reason}
                if fshi_skipped_reason
                else None
            )
        ),
        'upload_file_count': len(upload_plan),
        'upload_total_bytes': sum(sz for _, _, sz in upload_plan),
    }


def _local_release_matches(release_dir: Path, release_id: str) -> bool:
    manifest_file = release_dir / 'manifest.json'
    if not manifest_file.is_file() or manifest_file.is_symlink():
        return False
    try:
        local_manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(local_manifest, Mapping) and local_manifest.get('release_id') == release_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release-dir', type=Path, default=None)
    parser.add_argument('--release-id', default=None)
    parser.add_argument('--from-live-pointer', action='store_true')
    parser.add_argument('--public-origin', default=DEFAULT_PUBLIC_ORIGIN)
    parser.add_argument('--release-prefix', default=DEFAULT_RELEASE_PREFIX)
    parser.add_argument('--bucket', default=DEFAULT_BUCKET)
    parser.add_argument('--out-dir', type=Path, default=None)
    parser.add_argument('--shards', type=int, default=DEFAULT_EDGE_GRAPH_SHARDS)
    parser.add_argument('--hot-head-size', type=int, default=DEFAULT_FSHI_HOT_HEAD_SIZE)
    parser.add_argument('--prior-release-id', default=None, help='64-hex prior live release ID for delta citation carry-forward and drop ratchet')
    parser.add_argument('--min-citation-ratio', type=float, default=DEFAULT_MIN_CITATION_RATIO)
    parser.add_argument('--allow-citation-drop', action='store_true')
    parser.add_argument('--skip-fshi', action='store_true')
    parser.add_argument('--allow-missing-fshi', action='store_true')
    parser.add_argument('--include-member-votes', action='store_true')
    parser.add_argument(
        '--cited-authorities', type=Path,
        help='Override automatic discovery of cited_authorities.parquet, .jsonl, .json or a '
             'cited_authorities/ directory of Parquet shards. An explicit path must be readable.',
    )
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--out', type=Path, default=None, help='Optional JSON summary receipt path')
    args = parser.parse_args(argv)

    release_id = args.release_id
    if args.from_live_pointer:
        live_id = resolve_live_release_id(public_origin=args.public_origin)
        if release_id is not None:
            _validate_release_id(release_id)
            if release_id != live_id:
                raise ValueError(
                    f'Explicit --release-id {release_id} does not match live pointer {live_id}'
                )
        else:
            release_id = live_id
    if not release_id:
        raise SystemExit('Specify --release-id or --from-live-pointer')
    _validate_release_id(release_id)
    prior_release_id = args.prior_release_id
    if prior_release_id is not None:
        prior_release_id = prior_release_id.strip() or None
    if prior_release_id is not None:
        _validate_release_id(prior_release_id)
    elif args.from_live_pointer:
        prior_release_id = release_id

    with tempfile.TemporaryDirectory(prefix='ct-edge-packs-') as tmp_root:
        tmp_path = Path(tmp_root)
        release_dir = args.release_dir
        if release_dir is not None:
            manifest_file = release_dir / 'manifest.json'
            if args.from_live_pointer:
                if not _local_release_matches(release_dir, release_id):
                    release_dir = None
            elif manifest_file.is_file() and not _local_release_matches(release_dir, release_id):
                raise ValueError(
                    f'Local {manifest_file} release_id does not match --release-id {release_id}'
                )
        if release_dir is None:
            release_dir = download_release_parquets(
                release_id,
                tmp_path / 'release',
                public_origin=args.public_origin,
                release_prefix=args.release_prefix,
                include_cited_authorities=args.cited_authorities is None,
            )
        out_dir = args.out_dir if args.out_dir is not None else (tmp_path / 'out')
        summary = build_edge_packs(
            release_dir,
            release_id=release_id,
            out_dir=out_dir,
            shard_count=args.shards,
            hot_head_size=args.hot_head_size,
            include_member_votes=args.include_member_votes,
            cited_authorities=args.cited_authorities,
            prior_release_id=prior_release_id,
            public_origin=args.public_origin,
            release_prefix=args.release_prefix,
            min_citation_ratio=args.min_citation_ratio,
            allow_citation_drop=args.allow_citation_drop,
            skip_fshi=args.skip_fshi,
            allow_missing_fshi=args.allow_missing_fshi,
            tmp_dir=tmp_path / 'fshi-tmp',
        )
        if args.publish:
            s3 = _create_r2_client()
            uploaded = upload_edge_packs_s3(
                out_dir,
                release_id=release_id,
                s3_client=s3,
                bucket=args.bucket,
                release_prefix=args.release_prefix,
                include_exports=False,
                require_fshi=not args.skip_fshi and not args.allow_missing_fshi,
                prior_cited_edges=summary['ratchet']['priorCitedAuthorityEdges'],
                min_citation_ratio=args.min_citation_ratio,
                allow_citation_drop=args.allow_citation_drop,
            )
            summary['published'] = True
            summary['bucket'] = args.bucket
            summary['uploaded_count'] = len(uploaded)
            summary['manifest_keys'] = [
                item['key'] for item in uploaded if item['relative_path'] in _MANIFEST_REL_PATHS
            ]
        else:
            summary['published'] = False

    rendered = json.dumps(summary, indent=2, sort_keys=True) + '\n'
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding='utf-8')
    print(rendered, end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

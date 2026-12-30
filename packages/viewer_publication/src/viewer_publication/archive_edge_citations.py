"""Delta-citation carry-forward keyed by ``body_sha256`` and compact carry Parquet I/O.

Allows ephemeral CI runners without raw ``cited_authorities*`` sidecars to preserve
verified ``CITED_AUTHORITY`` edges across releases whenever a document's ``saved_body``
SHA-256 is unchanged, while emitting a compact Zstd-compressed
``cited_authorities_carry.parquet`` so subsequent ``include_exports=False`` runs stay
self-sustaining without downloading multi-gigabyte ``edges.jsonl`` files.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.error import HTTPError

import pyarrow as pa
import pyarrow.parquet as pq

CARRY_PARQUET_FILENAME = 'cited_authorities_carry.parquet'
_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
_BATCH_SIZE = 65_536
_STREAM_CHUNK_BYTES = 1 << 20
_CARRY_SCHEMA = pa.schema([
    ('member_key', pa.string()),
    ('cited_reference', pa.string()),
    ('body_sha256', pa.string()),
])


@dataclass(frozen=True)
class CitationCarryResult:
    """Prepared carry-forward citation input and honest coverage telemetry."""

    path: Path | None
    source: str
    prior_release_id: str | None
    prior_cited_edges: int
    carried_forward_docs: int
    carried_forward_edges: int
    bodies_without_carried_citations: int
    skipped_unmapped_targets: int = 0


def _norm_link_key(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        hex_val = bytes(value).hex()
        return hex_val if hex_val else None
    text = str(value).strip().removeprefix('detail:')
    return text if text else None


def _norm_body_sha256(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        hex_val = bytes(value).hex().lower()
        return hex_val if len(hex_val) == 64 else None
    text = str(value).strip().lower()
    return text if _SHA256_HEX_RE.fullmatch(text) else None


def _edge_target_to_citation_ref(target_key: str) -> str | None:
    if target_key.startswith('authority:'):
        ref = target_key.removeprefix('authority:').strip()
        return ref if ref else None
    if target_key.startswith('bills:'):
        bill_id = target_key.removeprefix('bills:').strip()
        return f'bill_number:{bill_id}' if bill_id else None
    if target_key.startswith('nominations:'):
        nom_id = target_key.removeprefix('nominations:').strip()
        return f'nomination_id:{nom_id}' if nom_id else None
    return None


def _detail_parquet_paths(release_dir: Path) -> list[Path]:
    single = release_dir / 'detail.parquet'
    if single.is_symlink():
        raise ValueError(f'Refusing symlinked detail.parquet: {single}')
    if single.is_file():
        return [single]
    shards = sorted(release_dir.glob('detail-*.parquet'))
    for shard in shards:
        if shard.is_symlink():
            raise ValueError(f'Refusing symlinked detail shard: {shard}')
    return shards


def read_detail_body_maps(release_dir: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Read ``(link_key -> body_sha256, body_sha256 -> sorted [link_key, ...])`` from ``detail``."""
    link_to_body: dict[str, str] = {}
    body_to_links: dict[str, list[str]] = defaultdict(list)
    for path in _detail_parquet_paths(release_dir):
        with pq.ParquetFile(path) as reader:
            avail = set(reader.schema_arrow.names)
            if 'link_key' not in avail or 'saved_body' not in avail:
                continue
            for batch in reader.iter_batches(batch_size=_BATCH_SIZE, columns=['link_key', 'saved_body'], use_threads=False):
                lkeys = batch.column(0).to_pylist()
                bodies = batch.column(1).to_pylist()
                for lk_raw, body_raw in zip(lkeys, bodies, strict=True):
                    lk = _norm_link_key(lk_raw)
                    bsha = _norm_body_sha256(body_raw)
                    if lk and bsha:
                        link_to_body[lk] = bsha
                        body_to_links[bsha].append(lk)
    return link_to_body, {k: sorted(set(v)) for k, v in body_to_links.items()}


def fetch_optional_json(
    url: str,
    http_open: Callable[[str], Any],
) -> Mapping[str, Any] | None:
    """Fetch JSON over HTTPS, returning ``None`` only on HTTP 404."""
    try:
        with http_open(url) as resp:
            raw = resp.read()
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    parsed = json.loads(raw.decode('utf-8'))
    if not isinstance(parsed, Mapping):
        raise ValueError(f'Expected JSON object from {url}')
    return parsed


def _validate_expected_sha(raw: Any, *, label: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(f'Missing SHA-256 digest for {label}')
    digest = raw.strip().lower().removeprefix('sha256:')
    if not _SHA256_HEX_RE.fullmatch(digest):
        raise ValueError(f'Invalid SHA-256 digest for {label}: {raw!r}')
    return digest


def _validate_expected_size(raw: Any, *, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f'Invalid byte size for {label}: {raw!r}')
    return raw


def _entry_expected_size(entry: Mapping[str, Any], *, label: str) -> int | None:
    raw = entry.get('size') if entry.get('size') is not None else entry.get('nbytes')
    if raw is None:
        return None
    return _validate_expected_size(raw, label=label)


def _flush_carry_batch(
    writer: pq.ParquetWriter,
    members: list[str],
    refs: list[str],
    bodies: list[str],
) -> None:
    if not members:
        return
    table = pa.table(
        {
            'member_key': pa.array(members, type=pa.string()),
            'cited_reference': pa.array(refs, type=pa.string()),
            'body_sha256': pa.array(bodies, type=pa.string()),
        },
        schema=_CARRY_SCHEMA,
    )
    writer.write_table(table)
    members.clear()
    refs.clear()
    bodies.clear()


def _download_verified_asset(
    url: str,
    target: Path,
    *,
    expected_sha: str,
    expected_size: int | None,
    http_open: Callable[[str], Any],
    label: str,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.', suffix='.tmp')
    tmp_path = Path(tmp_name)
    hasher = sha256()
    got_size = 0
    try:
        with os.fdopen(fd, 'wb') as out, http_open(url) as resp:
            while chunk := resp.read(_STREAM_CHUNK_BYTES):
                hasher.update(chunk)
                got_size += len(chunk)
                out.write(chunk)
        got_sha = hasher.hexdigest()
        if got_sha != expected_sha:
            raise ValueError(f'SHA-256 mismatch downloading {label}: expected {expected_sha}, got {got_sha}')
        if expected_size is not None and got_size != expected_size:
            raise ValueError(f'Size mismatch downloading {label}: expected {expected_size}, got {got_size}')
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _stream_edges_jsonl_to_carry(
    url: str,
    out_path: Path,
    *,
    expected_sha: str,
    expected_size: int | None,
    old_link_to_body: Mapping[str, str],
    new_body_to_links: Mapping[str, list[str]],
    http_open: Callable[[str], Any],
) -> tuple[int, int, int, set[str]]:
    """Stream prior ``edges.jsonl`` line-by-line with full-stream SHA-256 check."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=f'.{out_path.name}.', suffix='.tmp')
    os.close(fd)
    tmp_path = Path(tmp_name)
    hasher = sha256()
    got_size = 0
    carried_docs: set[str] = set()
    seen_refs_by_body: dict[str, set[str]] = defaultdict(set)
    carried_edges = 0
    skipped_unmapped = 0
    members: list[str] = []
    refs: list[str] = []
    bodies: list[str] = []
    pending = b''
    writer = pq.ParquetWriter(tmp_path, _CARRY_SCHEMA, compression='zstd')

    def _consume_line(raw_line: bytes) -> None:
        nonlocal carried_edges, skipped_unmapped
        line = raw_line.strip()
        if not line:
            return
        row = json.loads(line.decode('utf-8'))
        if not isinstance(row, Mapping):
            raise ValueError('Expected JSON object line in prior edges.jsonl')
        if row.get('direction') != 'forward' or row.get('predicate') != 'CITED_AUTHORITY':
            return
        src_raw = row.get('source_key')
        dst_raw = row.get('target_key')
        if not isinstance(src_raw, str) or not src_raw.startswith('detail:') or not isinstance(dst_raw, str):
            skipped_unmapped += 1
            return
        ref = _edge_target_to_citation_ref(dst_raw)
        if not ref:
            skipped_unmapped += 1
            return
        old_lk = _norm_link_key(src_raw)
        bsha = old_link_to_body.get(old_lk) if old_lk else None
        if not bsha:
            return
        new_lks = new_body_to_links.get(bsha)
        if not new_lks:
            return
        seen_refs = seen_refs_by_body[bsha]
        if ref in seen_refs:
            return
        seen_refs.add(ref)
        carried_docs.add(bsha)
        for new_lk in new_lks:
            members.append(new_lk)
            refs.append(ref)
            bodies.append(bsha)
            carried_edges += 1
            if len(members) >= _BATCH_SIZE:
                _flush_carry_batch(writer, members, refs, bodies)

    try:
        with http_open(url) as resp:
            while chunk := resp.read(_STREAM_CHUNK_BYTES):
                hasher.update(chunk)
                got_size += len(chunk)
                data = pending + chunk
                lines = data.split(b'\n')
                pending = lines.pop()
                for raw_line in lines:
                    _consume_line(raw_line)
        if pending:
            _consume_line(pending)
        _flush_carry_batch(writer, members, refs, bodies)
        writer.close()
        writer = None  # type: ignore[assignment]

        got_sha = hasher.hexdigest()
        if got_sha != expected_sha:
            raise ValueError(f'SHA-256 mismatch streaming prior edges.jsonl: expected {expected_sha}, got {got_sha}')
        if expected_size is not None and got_size != expected_size:
            raise ValueError(f'Size mismatch streaming prior edges.jsonl: expected {expected_size}, got {got_size}')
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise
    return len(carried_docs), carried_edges, skipped_unmapped, carried_docs


def _remap_carry_parquet(
    src_path: Path,
    out_path: Path,
    *,
    old_link_to_body: Mapping[str, str],
    new_body_to_links: Mapping[str, list[str]],
) -> tuple[int, int, set[str]]:
    """Remap a compact carry Parquet onto current ``link_key``s by ``body_sha256``."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=f'.{out_path.name}.', suffix='.tmp')
    os.close(fd)
    tmp_path = Path(tmp_name)
    writer = pq.ParquetWriter(tmp_path, _CARRY_SCHEMA, compression='zstd')
    members: list[str] = []
    refs: list[str] = []
    bodies: list[str] = []
    carried_docs: set[str] = set()
    seen_refs_by_body: dict[str, set[str]] = defaultdict(set)
    carried_edges = 0
    try:
        with pq.ParquetFile(src_path) as reader:
            avail = set(reader.schema_arrow.names)
            cols = [c for c in ('member_key', 'link_key', 'cited_reference', 'body_sha256') if c in avail]
            if 'cited_reference' not in cols or ('body_sha256' not in cols and 'member_key' not in cols and 'link_key' not in cols):
                raise ValueError(f'Invalid carry-forward citation Parquet schema in {src_path}')
            for batch in reader.iter_batches(batch_size=_BATCH_SIZE, columns=cols, use_threads=False):
                for row in batch.to_pylist():
                    ref_raw = row.get('cited_reference')
                    if not isinstance(ref_raw, str) or not ref_raw.strip():
                        continue
                    ref = ref_raw.strip()
                    bsha = _norm_body_sha256(row.get('body_sha256'))
                    if not bsha:
                        old_lk = _norm_link_key(row.get('member_key') or row.get('link_key'))
                        bsha = old_link_to_body.get(old_lk) if old_lk else None
                    if not bsha:
                        continue
                    new_lks = new_body_to_links.get(bsha)
                    if not new_lks:
                        continue
                    seen_refs = seen_refs_by_body[bsha]
                    if ref in seen_refs:
                        continue
                    seen_refs.add(ref)
                    carried_docs.add(bsha)
                    for new_lk in new_lks:
                        members.append(new_lk)
                        refs.append(ref)
                        bodies.append(bsha)
                        carried_edges += 1
                        if len(members) >= _BATCH_SIZE:
                            _flush_carry_batch(writer, members, refs, bodies)
        _flush_carry_batch(writer, members, refs, bodies)
        writer.close()
        writer = None  # type: ignore[assignment]
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise
    return len(carried_docs), carried_edges, carried_docs


def _download_prior_detail_body_map(
    prior_base: str,
    prior_release_id: str,
    tmp_dir: Path,
    *,
    http_open: Callable[[str], Any],
) -> dict[str, str]:
    manifest = fetch_optional_json(f'{prior_base}/manifest.json', http_open)
    if manifest is None:
        raise ValueError(f'Prior release {prior_release_id} is missing manifest.json')
    if manifest.get('release_id') != prior_release_id:
        raise ValueError(
            f'Prior manifest.json release_id {manifest.get("release_id")!r} != expected {prior_release_id!r}'
        )
    files_list = manifest.get('files')
    if not isinstance(files_list, list):
        raise ValueError(f'Prior release {prior_release_id} manifest.json missing files list')
    detail_entries = [
        e for e in files_list
        if isinstance(e, Mapping)
        and isinstance(e.get('name'), str)
        and (e['name'] == 'detail.parquet' or (e['name'].startswith('detail-') and e['name'].endswith('.parquet')))
    ]
    if not detail_entries:
        raise ValueError(f'Prior release {prior_release_id} manifest.json missing detail.parquet')
    detail_dir = tmp_dir / 'prior-detail'
    for entry in detail_entries:
        name = entry['name']
        expected_sha = _validate_expected_sha(entry.get('sha256'), label=f'prior {name}')
        expected_size = _entry_expected_size(entry, label=f'prior {name}')
        _download_verified_asset(
            f'{prior_base}/{name}',
            detail_dir / name,
            expected_sha=expected_sha,
            expected_size=expected_size,
            http_open=http_open,
            label=f'prior {name}',
        )
    link_to_body, _ = read_detail_body_maps(detail_dir)
    return link_to_body


def prepare_prior_citations(
    release_dir: Path,
    *,
    prior_release_id: str,
    prior_edge_graph_manifest: Mapping[str, Any] | None,
    public_origin: str,
    release_prefix: str,
    tmp_dir: Path,
    http_open: Callable[[str], Any],
    validate_safe_rel_path: Callable[[str], str],
    citation_files_from_manifest: Callable[[Mapping[str, Any]], list[str]],
    load_cited_rows: Callable[[Path], Any],
) -> CitationCarryResult:
    """Carry forward prior verified ``CITED_AUTHORITY`` edges keyed by ``body_sha256``."""
    prior_base = f'{public_origin}/{release_prefix}/{prior_release_id}'
    prior_cited_edges = 0
    assets: Mapping[str, Any] = {}
    if prior_edge_graph_manifest is not None:
        if prior_edge_graph_manifest.get('release_id') != prior_release_id:
            raise ValueError(
                f'Prior edge_graph_manifest.json release_id {prior_edge_graph_manifest.get("release_id")!r} '
                f'!= expected {prior_release_id!r}'
            )
        raw_prior = prior_edge_graph_manifest.get('citedAuthorityEdges', 0)
        if isinstance(raw_prior, bool) or not isinstance(raw_prior, int) or raw_prior < 0:
            raise ValueError(f'Invalid citedAuthorityEdges in prior edge_graph_manifest.json: {raw_prior!r}')
        prior_cited_edges = raw_prior
        raw_assets = prior_edge_graph_manifest.get('assets')
        if isinstance(raw_assets, Mapping):
            assets = raw_assets

    _, new_body_to_links = read_detail_body_maps(release_dir)
    current_bodies = set(new_body_to_links)
    out_path = tmp_dir / 'carried_cited_authorities.parquet'

    # 1. Prefer compact cited_authorities_carry.parquet when published on the prior edge pack.
    carry_entry = assets.get('citedAuthoritiesCarry')
    if isinstance(carry_entry, Mapping) and isinstance(carry_entry.get('url'), str):
        safe_url = validate_safe_rel_path(carry_entry['url'])
        expected_sha = _validate_expected_sha(carry_entry.get('sha256'), label='prior citedAuthoritiesCarry')
        expected_size = _entry_expected_size(carry_entry, label='prior citedAuthoritiesCarry')
        raw_carry = tmp_dir / 'prior_cited_authorities_carry.parquet'
        _download_verified_asset(
            f'{prior_base}/{safe_url}',
            raw_carry,
            expected_sha=expected_sha,
            expected_size=expected_size,
            http_open=http_open,
            label='prior citedAuthoritiesCarry',
        )
        with pq.ParquetFile(raw_carry) as pf:
            needs_prior_detail = 'body_sha256' not in pf.schema_arrow.names
        old_link_to_body = (
            _download_prior_detail_body_map(prior_base, prior_release_id, tmp_dir, http_open=http_open)
            if needs_prior_detail
            else {}
        )
        n_docs, n_edges, carried_bodies = _remap_carry_parquet(
            raw_carry,
            out_path,
            old_link_to_body=old_link_to_body,
            new_body_to_links=new_body_to_links,
        )
        return CitationCarryResult(
            path=out_path if n_edges > 0 else None,
            source='carried_forward_parquet',
            prior_release_id=prior_release_id,
            prior_cited_edges=prior_cited_edges,
            carried_forward_docs=n_docs,
            carried_forward_edges=n_edges,
            bodies_without_carried_citations=len(current_bodies - carried_bodies),
        )

    # 2. Check whether the prior release manifest itself listed cited_authorities* shards.
    prior_manifest = fetch_optional_json(f'{prior_base}/manifest.json', http_open)
    if prior_manifest is not None:
        if prior_manifest.get('release_id') != prior_release_id:
            raise ValueError(
                f'Prior manifest.json release_id {prior_manifest.get("release_id")!r} != expected {prior_release_id!r}'
            )
        files_list = prior_manifest.get('files')
        by_name = {
            e['name']: e for e in files_list
            if isinstance(e, Mapping) and isinstance(e.get('name'), str)
        } if isinstance(files_list, list) else {}
        cit_names = citation_files_from_manifest(by_name)
        if cit_names:
            old_link_to_body = _download_prior_detail_body_map(
                prior_base, prior_release_id, tmp_dir, http_open=http_open,
            )
            cit_dir = tmp_dir / 'prior-citations'
            for name in cit_names:
                entry = by_name[name]
                _download_verified_asset(
                    f'{prior_base}/{validate_safe_rel_path(name)}',
                    cit_dir / name,
                    expected_sha=_validate_expected_sha(entry.get('sha256'), label=f'prior {name}'),
                    expected_size=_entry_expected_size(entry, label=f'prior {name}'),
                    http_open=http_open,
                    label=f'prior {name}',
                )
            src_cit: Path = (cit_dir / cit_names[0]) if len(cit_names) == 1 else (cit_dir / 'cited_authorities')
            n_docs, n_edges, carried_bodies = _remap_citation_rows(
                load_cited_rows(src_cit),
                out_path,
                old_link_to_body=old_link_to_body,
                new_body_to_links=new_body_to_links,
            )
            return CitationCarryResult(
                path=out_path if n_edges > 0 else None,
                source='carried_forward_manifest_citations',
                prior_release_id=prior_release_id,
                prior_cited_edges=prior_cited_edges,
                carried_forward_docs=n_docs,
                carried_forward_edges=n_edges,
                bodies_without_carried_citations=len(current_bodies - carried_bodies),
            )

    # 3. Bootstrap from prior SHA-256-verified edges.jsonl streamed line-by-line (0 GiB disk/RAM buffer).
    edges_entry = assets.get('edgesJsonl')
    if prior_cited_edges > 0 and isinstance(edges_entry, Mapping) and isinstance(edges_entry.get('url'), str):
        safe_edges = validate_safe_rel_path(edges_entry['url'])
        expected_sha = _validate_expected_sha(edges_entry.get('sha256'), label='prior edgesJsonl')
        expected_size = _entry_expected_size(edges_entry, label='prior edgesJsonl')
        old_link_to_body = _download_prior_detail_body_map(
            prior_base, prior_release_id, tmp_dir, http_open=http_open,
        )
        try:
            n_docs, n_edges, skipped_unmapped, carried_bodies = _stream_edges_jsonl_to_carry(
                f'{prior_base}/{safe_edges}',
                out_path,
                expected_sha=expected_sha,
                expected_size=expected_size,
                old_link_to_body=old_link_to_body,
                new_body_to_links=new_body_to_links,
                http_open=http_open,
            )
        except HTTPError as exc:
            if exc.code == 404:
                raise RuntimeError(
                    f'Prior release {prior_release_id} declares citedAuthorityEdges={prior_cited_edges} '
                    f'in edge_graph_manifest.json, but neither citedAuthoritiesCarry nor {safe_edges} is '
                    f'available on R2 (HTTP 404). Seed {CARRY_PARQUET_FILENAME} onto {prior_release_id} '
                    '(or pass --allow-citation-drop explicitly for an intentional reset).'
                ) from exc
            raise
        return CitationCarryResult(
            path=out_path if n_edges > 0 else None,
            source='carried_forward_edges_jsonl',
            prior_release_id=prior_release_id,
            prior_cited_edges=prior_cited_edges,
            carried_forward_docs=n_docs,
            carried_forward_edges=n_edges,
            bodies_without_carried_citations=len(current_bodies - carried_bodies),
            skipped_unmapped_targets=skipped_unmapped,
        )

    return CitationCarryResult(
        path=None,
        source='none',
        prior_release_id=prior_release_id,
        prior_cited_edges=prior_cited_edges,
        carried_forward_docs=0,
        carried_forward_edges=0,
        bodies_without_carried_citations=len(current_bodies),
    )


def _remap_citation_rows(
    rows: Any,
    out_path: Path,
    *,
    old_link_to_body: Mapping[str, str],
    new_body_to_links: Mapping[str, list[str]],
) -> tuple[int, int, set[str]]:
    """Remap rows from ``_load_cited_authorities_file`` onto current ``link_key``s by ``body_sha256``."""
    from .archive_edge_graph import _citation_link_key, _citation_references

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=f'.{out_path.name}.', suffix='.tmp')
    os.close(fd)
    tmp_path = Path(tmp_name)
    writer = pq.ParquetWriter(tmp_path, _CARRY_SCHEMA, compression='zstd')
    members: list[str] = []
    refs: list[str] = []
    bodies: list[str] = []
    carried_docs: set[str] = set()
    seen_refs_by_body: dict[str, set[str]] = defaultdict(set)
    carried_edges = 0
    try:
        for row in rows:
            if not isinstance(row, Mapping) or row.get('source_id') == 'archive-fields':
                continue
            old_lk = _citation_link_key(row)
            bsha = old_link_to_body.get(old_lk) if old_lk else None
            if not bsha:
                continue
            new_lks = new_body_to_links.get(bsha)
            if not new_lks:
                continue
            row_refs = _citation_references(row)
            if not row_refs:
                continue
            seen_refs = seen_refs_by_body[bsha]
            for ref in sorted(row_refs):
                if ref in seen_refs:
                    continue
                seen_refs.add(ref)
                carried_docs.add(bsha)
                for new_lk in new_lks:
                    members.append(new_lk)
                    refs.append(ref)
                    bodies.append(bsha)
                    carried_edges += 1
                    if len(members) >= _BATCH_SIZE:
                        _flush_carry_batch(writer, members, refs, bodies)
        _flush_carry_batch(writer, members, refs, bodies)
        writer.close()
        writer = None  # type: ignore[assignment]
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise
    return len(carried_docs), carried_edges, carried_docs


def _finalize_carry_parquet(
    carry_path: Path,
    tmp_path: Path,
    *,
    row_count: int,
    audience_scope: str,
) -> dict[str, Any] | None:
    if row_count == 0:
        tmp_path.unlink(missing_ok=True)
        carry_path.unlink(missing_ok=True)
        return None
    os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, carry_path)
    hasher = sha256()
    nbytes = 0
    with carry_path.open('rb') as handle:
        while chunk := handle.read(_STREAM_CHUNK_BYTES):
            hasher.update(chunk)
            nbytes += len(chunk)
    digest = hasher.hexdigest()
    return {
        'url': CARRY_PARQUET_FILENAME,
        'sha256': f'sha256:{digest}',
        'etag': f'"sha256:{digest}"',
        'nbytes': nbytes,
        'pinClass': 'citation_carry',
        'audienceScope': audience_scope,
        'rows': row_count,
    }


def write_carry_parquet_from_graph(
    graph: Any,
    release_dir: Path,
    out_dir: Path,
    *,
    audience_scope: str,
) -> dict[str, Any] | None:
    """Emit compact ``cited_authorities_carry.parquet`` directly from ``EdgeGraph.edges``."""
    from .archive_edge_graph import Predicate

    carry_path = out_dir / CARRY_PARQUET_FILENAME
    if carry_path.is_symlink():
        raise ValueError(f'Refusing symlinked carry Parquet target: {carry_path}')
    link_to_body, _ = read_detail_body_maps(release_dir)
    if not link_to_body:
        carry_path.unlink(missing_ok=True)
        return None

    fd, tmp_name = tempfile.mkstemp(dir=out_dir, prefix=f'.{CARRY_PARQUET_FILENAME}.', suffix='.tmp')
    os.close(fd)
    tmp_path = Path(tmp_name)
    writer = pq.ParquetWriter(tmp_path, _CARRY_SCHEMA, compression='zstd')
    members: list[str] = []
    refs: list[str] = []
    bodies: list[str] = []
    row_count = 0
    cited_pred = int(Predicate.CITED_AUTHORITY)
    node_keys = graph.node_keys
    try:
        for edge in graph.edges:
            if edge.predicate != cited_pred:
                continue
            src_raw = node_keys[edge.source]
            dst_raw = node_keys[edge.target]
            if not src_raw.startswith('detail:'):
                continue
            ref = _edge_target_to_citation_ref(dst_raw)
            lk = _norm_link_key(src_raw)
            if not ref or not lk:
                continue
            bsha = link_to_body.get(lk)
            if not bsha:
                continue
            members.append(lk)
            refs.append(ref)
            bodies.append(bsha)
            row_count += 1
            if len(members) >= _BATCH_SIZE:
                _flush_carry_batch(writer, members, refs, bodies)
        _flush_carry_batch(writer, members, refs, bodies)
        writer.close()
        writer = None  # type: ignore[assignment]
        return _finalize_carry_parquet(carry_path, tmp_path, row_count=row_count, audience_scope=audience_scope)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise


def write_carry_parquet_from_edges_jsonl(
    release_dir: Path,
    out_dir: Path,
    *,
    audience_scope: str,
) -> dict[str, Any] | None:
    """Emit compact ``cited_authorities_carry.parquet`` from ``out_dir/edges.jsonl``."""
    edges_path = out_dir / 'edges.jsonl'
    carry_path = out_dir / CARRY_PARQUET_FILENAME
    if carry_path.is_symlink():
        raise ValueError(f'Refusing symlinked carry Parquet target: {carry_path}')
    if not edges_path.is_file():
        carry_path.unlink(missing_ok=True)
        return None
    link_to_body, _ = read_detail_body_maps(release_dir)

    fd, tmp_name = tempfile.mkstemp(dir=out_dir, prefix=f'.{CARRY_PARQUET_FILENAME}.', suffix='.tmp')
    os.close(fd)
    tmp_path = Path(tmp_name)
    writer = pq.ParquetWriter(tmp_path, _CARRY_SCHEMA, compression='zstd')
    members: list[str] = []
    refs: list[str] = []
    bodies: list[str] = []
    row_count = 0
    try:
        with edges_path.open('rb') as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line:
                    continue
                row = json.loads(line.decode('utf-8'))
                if row.get('direction') != 'forward' or row.get('predicate') != 'CITED_AUTHORITY':
                    continue
                src_raw = row.get('source_key')
                dst_raw = row.get('target_key')
                if not isinstance(src_raw, str) or not src_raw.startswith('detail:') or not isinstance(dst_raw, str):
                    continue
                ref = _edge_target_to_citation_ref(dst_raw)
                lk = _norm_link_key(src_raw)
                if not ref or not lk:
                    continue
                bsha = link_to_body.get(lk)
                if not bsha:
                    continue
                members.append(lk)
                refs.append(ref)
                bodies.append(bsha)
                row_count += 1
                if len(members) >= _BATCH_SIZE:
                    _flush_carry_batch(writer, members, refs, bodies)
        _flush_carry_batch(writer, members, refs, bodies)
        writer.close()
        writer = None  # type: ignore[assignment]
        return _finalize_carry_parquet(carry_path, tmp_path, row_count=row_count, audience_scope=audience_scope)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise

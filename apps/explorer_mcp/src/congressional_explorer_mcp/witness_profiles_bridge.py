"""Read-only, SHA-256-verified cached client for public Congressional Tech witness profiles.

Fetches the published public witness-profiles pointer
(``https://data.spicygov.ai/congressional-tech/witness-profiles/current.json`` by default,
overridable via ``CONGRESSIONAL_WITNESS_PROFILES_URL`` or local directory
``CONGRESSIONAL_WITNESS_PROFILES_DIR``), strictly enforces ``audience == 'public'``,
``pii_audit.passed is True``, ``pii_leaks_total == 0``, same-origin redirects, and
SHA-256 digests on the two public Parquet tables:

- ``witness_grant_disclosures.parquet`` (House Rule XI federal grants/contracts and foreign payments)
- ``witness_career_claims.parquet`` (employment, fiduciary, represented entity, education, rank, bar)

Never reads ``internal_dedupe_signals.parquet`` and degrades gracefully whenever the
upstream release is unreachable, slow, or fails verification.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, gettempdir
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlsplit
import urllib.request

import duckdb

DEFAULT_WITNESS_PROFILES_URL = (
    'https://data.spicygov.ai/congressional-tech/witness-profiles/current.json'
)
USER_AGENT = 'congressional-explorer-mcp/witness-profiles-bridge'

GRANTS_TABLE = 'witness_grant_disclosures.parquet'
CAREER_TABLE = 'witness_career_claims.parquet'
ALLOWED_TABLES: tuple[str, str] = (GRANTS_TABLE, CAREER_TABLE)

ALLOWED_DISCLOSURE_TYPES = frozenset({'federal_grant_contract', 'foreign_gov_payment'})
ALLOWED_CLAIM_TYPES = frozenset({
    'employment',
    'fiduciary',
    'represented_entity',
    'education',
    'military_rank',
    'bar_admission',
})

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
_MAX_CONTROL_BYTES = 2 << 20
_MAX_PARQUET_BYTES = 64 << 20
_POINTER_TTL_SECONDS = 300.0
_FAILURE_TTL_SECONDS = 30.0
_DEFAULT_TIMEOUT_SECONDS = 8.0


@dataclass(frozen=True, slots=True)
class VerifiedRelease:
    release_id: str | None
    published_at_utc: str | None
    grants_path: Path
    career_path: Path
    stale_cache: bool = False


_CACHE_LOCK = threading.Lock()
_MEMORY_CACHE: dict[str, tuple[float, VerifiedRelease | None, str | None]] = {}
_VERIFIED_STAMPS: dict[Path, tuple[int, int, int, str]] = {}


def clear_witness_profiles_cache() -> None:
    """Clear in-process pointer and file verification caches (intended for tests)."""
    with _CACHE_LOCK:
        _MEMORY_CACHE.clear()
        _VERIFIED_STAMPS.clear()


def _escape_sql(path: str | Path) -> str:
    return str(path).replace("'", "''")


def _validate_http_url(raw_url: str) -> str:
    parsed = urlsplit(raw_url.strip())
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f'Invalid witness-profiles URL: {raw_url!r}')
    if parsed.username or parsed.password:
        raise ValueError('Witness-profiles URL must not contain credentials')
    host = (parsed.hostname or '').lower()
    if parsed.scheme == 'https':
        return raw_url.strip()
    if parsed.scheme == 'http' and host in _LOOPBACK_HOSTS:
        return raw_url.strip()
    raise ValueError(f'Disallowed witness-profiles URL scheme/host: {raw_url!r}')


def _fetch_bytes(url: str, *, max_bytes: int, timeout: float) -> bytes:
    validated = _validate_http_url(url)
    expected_netloc = urlsplit(validated).netloc
    req = urllib.request.Request(validated, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if getattr(resp, 'status', 200) != 200:
            raise OSError(f'Witness-profiles HTTP {resp.status} for {validated}')
        final_netloc = urlsplit(resp.url).netloc
        if final_netloc != expected_netloc:
            raise ValueError(f'Witness-profiles redirected across host: {final_netloc!r}')
        chunks: list[bytes] = []
        total = 0
        while block := resp.read(1 << 16):
            total += len(block)
            if total > max_bytes:
                raise ValueError(f'Witness-profiles response exceeded {max_bytes} bytes')
            chunks.append(block)
        return b''.join(chunks)


def _validate_pointer(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('Witness-profiles pointer must be a JSON object')
    if payload.get('schema_version') != 'witness-profiles-release@1':
        raise ValueError(f"Unsupported witness-profiles schema_version: {payload.get('schema_version')!r}")
    if payload.get('audience') != 'public':
        raise ValueError(f"Refusing non-public witness-profiles audience: {payload.get('audience')!r}")
    pii = payload.get('pii_audit')
    if not isinstance(pii, dict) or pii.get('passed') is not True:
        raise ValueError('Refusing witness-profiles release without passed pii_audit')
    leaks = pii.get('pii_leaks_total', 0)
    if type(leaks) is not int or leaks != 0:
        raise ValueError(f'Refusing witness-profiles release with pii_leaks_total={leaks!r}')
    files = payload.get('files')
    if not isinstance(files, dict):
        raise ValueError('Witness-profiles pointer missing files manifest')
    for name in ALLOWED_TABLES:
        meta = files.get(name)
        if not isinstance(meta, dict):
            raise ValueError(f'Witness-profiles pointer missing {name}')
        digest = meta.get('sha256')
        size = meta.get('bytes')
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ValueError(f'Invalid sha256 for {name}')
        if type(size) is not int or size < 0 or size > _MAX_PARQUET_BYTES:
            raise ValueError(f'Invalid byte size for {name}')
    return payload


def _verify_file_digest(path: Path, expected_sha256: str, expected_bytes: int) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Cached witness-profiles file is missing or symlink: {path}')
    st = path.stat()
    if expected_bytes > 0 and st.st_size != expected_bytes:
        raise ValueError(
            f'Witness-profiles file size mismatch for {path.name}: expected {expected_bytes}, got {st.st_size}'
        )
    stamp = (st.st_ino, st.st_size, st.st_mtime_ns, expected_sha256)
    with _CACHE_LOCK:
        if _VERIFIED_STAMPS.get(path) == stamp:
            return
    with path.open('rb') as fh:
        actual = file_digest(fh, 'sha256').hexdigest()
    if actual != expected_sha256:
        raise ValueError(
            f'Witness-profiles SHA-256 mismatch for {path.name}: expected {expected_sha256}, got {actual}'
        )
    with _CACHE_LOCK:
        _VERIFIED_STAMPS[path] = stamp


def _resolve_cache_dir(cache_dir: str | Path | None) -> Path:
    if cache_dir is not None:
        return Path(cache_dir).expanduser().resolve()
    env_cache = os.environ.get('CONGRESSIONAL_WITNESS_PROFILES_CACHE_DIR', '').strip()
    if env_cache:
        return Path(env_cache).expanduser().resolve()
    return (Path(gettempdir()) / 'congressional-explorer-witness-profiles').resolve()


def _retain_remote_table(
    *,
    table_url: str,
    meta: dict[str, Any],
    objects_dir: Path,
    timeout: float,
) -> Path:
    expected_sha = str(meta['sha256'])
    expected_bytes = int(meta['bytes'])
    target = objects_dir / f'{expected_sha}.parquet'
    if target.exists():
        _verify_file_digest(target, expected_sha, expected_bytes)
        return target

    validated = _validate_http_url(table_url)
    expected_netloc = urlsplit(validated).netloc
    objects_dir.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=objects_dir, prefix='.wp-', suffix='.partial', delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            digest = sha256()
            size = 0
            req = urllib.request.Request(validated, headers={'User-Agent': USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, 'status', 200) != 200:
                    raise OSError(f'Witness-profiles HTTP {resp.status} for {validated}')
                if urlsplit(resp.url).netloc != expected_netloc:
                    raise ValueError('Witness-profiles table redirected to a different host')
                while block := resp.read(1 << 16):
                    size += len(block)
                    if size > _MAX_PARQUET_BYTES or (expected_bytes > 0 and size > expected_bytes):
                        raise ValueError('Witness-profiles table exceeds declared byte size')
                    digest.update(block)
                    tmp.write(block)
            if expected_bytes > 0 and size != expected_bytes:
                raise ValueError(
                    f'Witness-profiles table size differs: expected {expected_bytes}, got {size}'
                )
            if digest.hexdigest() != expected_sha:
                raise ValueError('Witness-profiles table SHA-256 differs from pointer')
            tmp.flush()
            os.fsync(tmp.fileno())
            os.chmod(tmp_path, 0o444)
            os.replace(tmp_path, target)
        finally:
            tmp_path.unlink(missing_ok=True)
    _verify_file_digest(target, expected_sha, expected_bytes)
    return target


def _write_cached_pointer(cache_root: Path, pointer: dict[str, Any]) -> None:
    cache_root.mkdir(parents=True, exist_ok=True)
    pointer_file = cache_root / 'pointer.json'
    with NamedTemporaryFile(dir=cache_root, prefix='.pointer-', suffix='.partial', delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(json.dumps(pointer, sort_keys=True).encode('utf-8'))
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp_path, pointer_file)
        finally:
            tmp_path.unlink(missing_ok=True)


def _load_cached_fallback(cache_root: Path) -> VerifiedRelease | None:
    pointer_file = cache_root / 'pointer.json'
    if not pointer_file.is_file() or pointer_file.is_symlink():
        return None
    try:
        pointer = _validate_pointer(json.loads(pointer_file.read_text(encoding='utf-8')))
        objects_dir = cache_root / 'objects'
        grants_meta = pointer['files'][GRANTS_TABLE]
        career_meta = pointer['files'][CAREER_TABLE]
        grants_path = objects_dir / f"{grants_meta['sha256']}.parquet"
        career_path = objects_dir / f"{career_meta['sha256']}.parquet"
        _verify_file_digest(grants_path, grants_meta['sha256'], grants_meta['bytes'])
        _verify_file_digest(career_path, career_meta['sha256'], career_meta['bytes'])
        return VerifiedRelease(
            release_id=pointer.get('release_id'),
            published_at_utc=pointer.get('published_at_utc'),
            grants_path=grants_path,
            career_path=career_path,
            stale_cache=True,
        )
    except Exception:
        return None


def _load_local_release(local_root: Path) -> VerifiedRelease:
    root = local_root.expanduser().resolve()
    pointer_path = root / 'current.json'
    if not pointer_path.is_file() or pointer_path.is_symlink():
        raise FileNotFoundError(f'Missing witness-profiles current.json in {root}')
    pointer = _validate_pointer(json.loads(pointer_path.read_text(encoding='utf-8')))
    grants_meta = pointer['files'][GRANTS_TABLE]
    career_meta = pointer['files'][CAREER_TABLE]
    grants_path = (root / GRANTS_TABLE).resolve()
    career_path = (root / CAREER_TABLE).resolve()
    if not grants_path.is_relative_to(root) or not career_path.is_relative_to(root):
        raise ValueError('Witness-profiles local file escapes local_dir')
    _verify_file_digest(grants_path, grants_meta['sha256'], grants_meta['bytes'])
    _verify_file_digest(career_path, career_meta['sha256'], career_meta['bytes'])
    return VerifiedRelease(
        release_id=pointer.get('release_id'),
        published_at_utc=pointer.get('published_at_utc'),
        grants_path=grants_path,
        career_path=career_path,
        stale_cache=False,
    )


def _acquire_release(
    *,
    pointer_url: str | None = None,
    local_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
) -> tuple[VerifiedRelease | None, str | None]:
    eff_local = (
        Path(local_dir).expanduser()
        if local_dir is not None
        else (
            Path(os.environ['CONGRESSIONAL_WITNESS_PROFILES_DIR']).expanduser()
            if os.environ.get('CONGRESSIONAL_WITNESS_PROFILES_DIR', '').strip()
            else None
        )
    )
    if eff_local is not None:
        try:
            return _load_local_release(eff_local), None
        except Exception as exc:
            return None, f'Local witness profiles unavailable: {exc}'

    eff_url = (
        pointer_url.strip()
        if isinstance(pointer_url, str) and pointer_url.strip()
        else os.environ.get('CONGRESSIONAL_WITNESS_PROFILES_URL', '').strip()
        or DEFAULT_WITNESS_PROFILES_URL
    )
    cache_root = _resolve_cache_dir(cache_dir)
    cache_key = f'{eff_url}|{cache_root}'
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _MEMORY_CACHE.get(cache_key)
        if cached is not None and cached[0] > now:
            return cached[1], cached[2]

    try:
        validated_pointer_url = _validate_http_url(eff_url)
        pointer_bytes = _fetch_bytes(
            validated_pointer_url,
            max_bytes=_MAX_CONTROL_BYTES,
            timeout=timeout,
        )
        pointer = _validate_pointer(json.loads(pointer_bytes.decode('utf-8')))
        raw_base = pointer.get('base_url')
        if isinstance(raw_base, str) and raw_base.strip():
            base_url = _validate_http_url(raw_base.strip().rstrip('/') + '/')
            if urlsplit(base_url).netloc != urlsplit(validated_pointer_url).netloc:
                raise ValueError('Witness-profiles base_url points to a different host')
        else:
            base_url = urljoin(validated_pointer_url, './')

        objects_dir = cache_root / 'objects'
        grants_path = _retain_remote_table(
            table_url=urljoin(base_url, GRANTS_TABLE),
            meta=pointer['files'][GRANTS_TABLE],
            objects_dir=objects_dir,
            timeout=timeout,
        )
        career_path = _retain_remote_table(
            table_url=urljoin(base_url, CAREER_TABLE),
            meta=pointer['files'][CAREER_TABLE],
            objects_dir=objects_dir,
            timeout=timeout,
        )
        _write_cached_pointer(cache_root, pointer)
        release = VerifiedRelease(
            release_id=pointer.get('release_id'),
            published_at_utc=pointer.get('published_at_utc'),
            grants_path=grants_path,
            career_path=career_path,
            stale_cache=False,
        )
        with _CACHE_LOCK:
            _MEMORY_CACHE[cache_key] = (now + _POINTER_TTL_SECONDS, release, None)
        return release, None
    except Exception as exc:
        fallback = _load_cached_fallback(cache_root)
        if fallback is not None:
            with _CACHE_LOCK:
                _MEMORY_CACHE[cache_key] = (now + _FAILURE_TTL_SECONDS, fallback, None)
            return fallback, None
        reason = f'Witness profiles unavailable: {exc}'
        with _CACHE_LOCK:
            _MEMORY_CACHE[cache_key] = (now + _FAILURE_TTL_SECONDS, None, reason)
        return None, reason


def _normalize_witness_keys(keys: Sequence[str] | None) -> list[str]:
    if not keys:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in keys:
        clean = str(raw or '').strip().lower()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _empty_summary() -> dict[str, Any]:
    return {
        'grant_disclosures_total': 0,
        'federal_grant_contract_count': 0,
        'foreign_gov_payment_count': 0,
        'total_disclosed_usd': 0.0,
        'career_claims_total': 0,
        'career_claim_types': {},
        'matched_witness_keys': [],
    }


def _grant_row_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        'claim_id': row[0],
        'witness_key': row[1],
        'body_sha': row[2],
        'disclosure_type': row[3],
        'funding_source': row[4],
        'normalized_funding_source': row[5],
        'recipient_entity': row[6],
        'foreign_entity': row[7],
        'grant_or_contract_type': row[8],
        'amount_raw': row[9],
        'amount_usd': float(row[10]) if row[10] is not None else None,
        'fiscal_years': row[11],
        'signature_date_iso': row[12],
        'evidence_quote': row[13],
        'byte_start': int(row[14]) if row[14] is not None else None,
        'byte_end': int(row[15]) if row[15] is not None else None,
        'on_ocr_page': bool(row[16]),
        'ocr_repaired': bool(row[17]),
        'attachment_status': row[18],
    }


def _career_row_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        'claim_id': row[0],
        'witness_key': row[1],
        'body_sha': row[2],
        'claim_type': row[3],
        'organization': row[4],
        'normalized_organization': row[5],
        'parent_body': row[6],
        'normalized_parent_body': row[7],
        'role': row[8],
        'degree_level': row[9],
        'field_of_study': row[10],
        'start_year': int(row[11]) if row[11] is not None else None,
        'end_year': int(row[12]) if row[12] is not None else None,
        'date_scope': row[13],
        'as_of_date': row[14],
        'evidence_quote': row[15],
        'byte_start': int(row[16]) if row[16] is not None else None,
        'byte_end': int(row[17]) if row[17] is not None else None,
        'on_ocr_page': bool(row[18]),
        'ocr_repaired': bool(row[19]),
        'attachment_status': row[20],
    }


def query_witness_disclosures(
    *,
    witness_key: str | None = None,
    witness_keys: Sequence[str] | None = None,
    query: str | None = None,
    funder: str | None = None,
    recipient: str | None = None,
    disclosure_type: str | None = None,
    claim_type: str | None = None,
    include: str = 'all',
    limit: int = 25,
    offset: int = 0,
    empty_key_match: bool = False,
    pointer_url: str | None = None,
    local_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Query verified public House Rule XI grant disclosures and career claims."""
    release, error = _acquire_release(
        pointer_url=pointer_url,
        local_dir=local_dir,
        cache_dir=cache_dir,
        timeout=timeout,
    )
    if release is None:
        return {
            'status': 'unavailable',
            'available': False,
            'audience': 'public',
            'reason': error or 'Witness profiles unavailable',
            'summary': _empty_summary(),
            'grant_disclosures': [],
            'grant_disclosures_has_more': False,
            'career_claims': [],
            'career_claims_has_more': False,
        }

    keys = _normalize_witness_keys([*(witness_keys or ()), *([witness_key] if witness_key else [])])
    clean_query = query.strip() if isinstance(query, str) and query.strip() else None
    clean_funder = funder.strip() if isinstance(funder, str) and funder.strip() else None
    clean_recipient = recipient.strip() if isinstance(recipient, str) and recipient.strip() else None
    clean_disc_type = disclosure_type.strip() if isinstance(disclosure_type, str) and disclosure_type.strip() else None
    clean_claim_type = claim_type.strip() if isinstance(claim_type, str) and claim_type.strip() else None
    bounded_limit = max(1, min(int(limit), 100))
    bounded_offset = max(0, int(offset))

    filters_applied = {
        k: v
        for k, v in (
            ('witness_keys', keys or None),
            ('query', clean_query),
            ('funder', clean_funder),
            ('recipient', clean_recipient),
            ('disclosure_type', clean_disc_type),
            ('claim_type', clean_claim_type),
            ('include', include),
        )
        if v is not None
    }

    if empty_key_match:
        return {
            'status': 'ok',
            'available': True,
            'audience': 'public',
            'release_id': release.release_id,
            'published_at_utc': release.published_at_utc,
            **({'stale_cache': True} if release.stale_cache else {}),
            'filters': filters_applied,
            'summary': _empty_summary(),
            'grant_disclosures': [],
            'grant_disclosures_has_more': False,
            'career_claims': [],
            'career_claims_has_more': False,
        }

    pq_grants = f"read_parquet('{_escape_sql(release.grants_path)}')"
    pq_career = f"read_parquet('{_escape_sql(release.career_path)}')"

    grant_conds = ["audience = 'public'"]
    grant_params: list[Any] = []
    if keys:
        grant_conds.append('list_contains(?, lower(witness_key))')
        grant_params.append(keys)
    if clean_disc_type:
        grant_conds.append('disclosure_type = ?')
        grant_params.append(clean_disc_type)
    if clean_funder:
        pat = f'%{clean_funder.lower()}%'
        grant_conds.append(
            "(lower(coalesce(normalized_funding_source, '')) LIKE ? "
            "OR lower(coalesce(funding_source, '')) LIKE ? "
            "OR lower(coalesce(foreign_entity, '')) LIKE ?)"
        )
        grant_params.extend([pat, pat, pat])
    if clean_recipient:
        pat = f'%{clean_recipient.lower()}%'
        grant_conds.append("lower(coalesce(recipient_entity, '')) LIKE ?")
        grant_params.append(pat)
    if clean_query:
        pat = f'%{clean_query.lower()}%'
        grant_conds.append(
            "(lower(coalesce(normalized_funding_source, '')) LIKE ? "
            "OR lower(coalesce(funding_source, '')) LIKE ? "
            "OR lower(coalesce(recipient_entity, '')) LIKE ? "
            "OR lower(coalesce(foreign_entity, '')) LIKE ? "
            "OR lower(coalesce(evidence_quote, '')) LIKE ?)"
        )
        grant_params.extend([pat, pat, pat, pat, pat])
    grant_where = ' AND '.join(grant_conds)

    career_conds = ["audience = 'public'"]
    career_params: list[Any] = []
    if keys:
        career_conds.append('list_contains(?, lower(witness_key))')
        career_params.append(keys)
    if clean_claim_type:
        career_conds.append('claim_type = ?')
        career_params.append(clean_claim_type)
    if clean_recipient:
        pat = f'%{clean_recipient.lower()}%'
        career_conds.append(
            "(lower(coalesce(normalized_organization, '')) LIKE ? "
            "OR lower(coalesce(organization, '')) LIKE ? "
            "OR lower(coalesce(normalized_parent_body, '')) LIKE ?)"
        )
        career_params.extend([pat, pat, pat])
    if clean_query:
        pat = f'%{clean_query.lower()}%'
        career_conds.append(
            "(lower(coalesce(normalized_organization, '')) LIKE ? "
            "OR lower(coalesce(organization, '')) LIKE ? "
            "OR lower(coalesce(normalized_parent_body, '')) LIKE ? "
            "OR lower(coalesce(role, '')) LIKE ? "
            "OR lower(coalesce(field_of_study, '')) LIKE ? "
            "OR lower(coalesce(evidence_quote, '')) LIKE ?)"
        )
        career_params.extend([pat, pat, pat, pat, pat, pat])
    career_where = ' AND '.join(career_conds)

    want_grants = include in ('all', 'grants') and clean_claim_type is None
    want_career = include in ('all', 'career') and clean_disc_type is None and clean_funder is None

    con = duckdb.connect(':memory:')
    try:
        grant_rows: list[dict[str, Any]] = []
        grants_has_more = False
        grants_total = 0
        fed_count = 0
        foreign_count = 0
        total_usd = 0.0
        matched_keys: set[str] = set()

        if want_grants:
            stats = con.execute(
                f"""
                SELECT count(*),
                       count(*) FILTER (WHERE disclosure_type = 'federal_grant_contract'),
                       count(*) FILTER (WHERE disclosure_type = 'foreign_gov_payment'),
                       coalesce(sum(amount_usd), 0.0)
                FROM {pq_grants}
                WHERE {grant_where}
                """,
                grant_params,
            ).fetchone()
            assert stats is not None
            grants_total, fed_count, foreign_count, total_usd = (
                int(stats[0]),
                int(stats[1]),
                int(stats[2]),
                round(float(stats[3]), 2),
            )
            fetched_grants = con.execute(
                f"""
                SELECT claim_id, lower(witness_key), body_sha, disclosure_type,
                       funding_source, normalized_funding_source, recipient_entity,
                       foreign_entity, grant_or_contract_type, amount_raw, amount_usd,
                       fiscal_years, signature_date_iso, evidence_quote,
                       byte_start, byte_end, on_ocr_page, ocr_repaired, attachment_status
                FROM {pq_grants}
                WHERE {grant_where}
                ORDER BY amount_usd DESC NULLS LAST,
                         (disclosure_type = 'foreign_gov_payment') DESC,
                         lower(witness_key), claim_id
                LIMIT ? OFFSET ?
                """,
                [*grant_params, bounded_limit + 1, bounded_offset],
            ).fetchall()
            grants_has_more = len(fetched_grants) > bounded_limit
            grant_rows = [_grant_row_dict(r) for r in fetched_grants[:bounded_limit]]
            for wk_row in con.execute(
                f'SELECT DISTINCT lower(witness_key) FROM {pq_grants} WHERE {grant_where} ORDER BY 1 LIMIT 50',
                grant_params,
            ).fetchall():
                matched_keys.add(str(wk_row[0]))

        career_rows: list[dict[str, Any]] = []
        career_has_more = False
        career_total = 0
        claim_type_counts: dict[str, int] = {}

        if want_career:
            for ctype, cnt in con.execute(
                f"""
                SELECT claim_type, count(*)
                FROM {pq_career}
                WHERE {career_where}
                GROUP BY claim_type
                ORDER BY count(*) DESC, claim_type
                """,
                career_params,
            ).fetchall():
                claim_type_counts[str(ctype)] = int(cnt)
                career_total += int(cnt)
            fetched_career = con.execute(
                f"""
                SELECT claim_id, lower(witness_key), body_sha, claim_type,
                       organization, normalized_organization, parent_body, normalized_parent_body,
                       role, degree_level, field_of_study, start_year, end_year,
                       date_scope, as_of_date, evidence_quote,
                       byte_start, byte_end, on_ocr_page, ocr_repaired, attachment_status
                FROM {pq_career}
                WHERE {career_where}
                ORDER BY lower(witness_key),
                         CASE claim_type
                           WHEN 'employment' THEN 0
                           WHEN 'fiduciary' THEN 1
                           WHEN 'represented_entity' THEN 2
                           WHEN 'military_rank' THEN 3
                           WHEN 'bar_admission' THEN 4
                           WHEN 'education' THEN 5
                           ELSE 9
                         END,
                         coalesce(end_year, start_year) DESC NULLS LAST,
                         claim_id
                LIMIT ? OFFSET ?
                """,
                [*career_params, bounded_limit + 1, bounded_offset],
            ).fetchall()
            career_has_more = len(fetched_career) > bounded_limit
            career_rows = [_career_row_dict(r) for r in fetched_career[:bounded_limit]]
            if len(matched_keys) < 50:
                for wk_row in con.execute(
                    f'SELECT DISTINCT lower(witness_key) FROM {pq_career} WHERE {career_where} ORDER BY 1 LIMIT 50',
                    career_params,
                ).fetchall():
                    matched_keys.add(str(wk_row[0]))

        return {
            'status': 'ok',
            'available': True,
            'audience': 'public',
            'release_id': release.release_id,
            'published_at_utc': release.published_at_utc,
            **({'stale_cache': True} if release.stale_cache else {}),
            'filters': filters_applied,
            'summary': {
                'grant_disclosures_total': grants_total,
                'federal_grant_contract_count': fed_count,
                'foreign_gov_payment_count': foreign_count,
                'total_disclosed_usd': total_usd,
                'career_claims_total': career_total,
                'career_claim_types': claim_type_counts,
                'matched_witness_keys': sorted(matched_keys)[:50],
            },
            'grant_disclosures': grant_rows,
            'grant_disclosures_has_more': grants_has_more,
            'career_claims': career_rows,
            'career_claims_has_more': career_has_more,
        }
    except Exception as exc:
        return {
            'status': 'unavailable',
            'available': False,
            'audience': 'public',
            'reason': f'Witness profiles query failed: {exc}',
            'summary': _empty_summary(),
            'grant_disclosures': [],
            'grant_disclosures_has_more': False,
            'career_claims': [],
            'career_claims_has_more': False,
        }
    finally:
        con.close()


def summarize_witness_profiles(
    witness_keys: Sequence[str],
    *,
    include_items: bool = True,
    max_items: int = 5,
    pointer_url: str | None = None,
    local_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    timeout: float = 2.0,
) -> dict[str, dict[str, Any]] | None:
    """Return per-witness compact disclosure and career summaries for MCP entity enrichment.

    Returns ``None`` if the witness-profiles release is unavailable (allowing callers to
    degrade silently), or ``{}`` when no requested witness_key has published records.
    """
    keys = _normalize_witness_keys(witness_keys)
    if not keys:
        return {}
    release, _error = _acquire_release(
        pointer_url=pointer_url,
        local_dir=local_dir,
        cache_dir=cache_dir,
        timeout=timeout,
    )
    if release is None:
        return None

    pq_grants = f"read_parquet('{_escape_sql(release.grants_path)}')"
    pq_career = f"read_parquet('{_escape_sql(release.career_path)}')"
    con = duckdb.connect(':memory:')
    try:
        grants_by_key: dict[str, list[dict[str, Any]]] = {}
        for row in con.execute(
            f"""
            SELECT claim_id, lower(witness_key), body_sha, disclosure_type,
                   funding_source, normalized_funding_source, recipient_entity,
                   foreign_entity, grant_or_contract_type, amount_raw, amount_usd,
                   fiscal_years, signature_date_iso, evidence_quote,
                   byte_start, byte_end, on_ocr_page, ocr_repaired, attachment_status
            FROM {pq_grants}
            WHERE audience = 'public' AND list_contains(?, lower(witness_key))
            ORDER BY lower(witness_key), amount_usd DESC NULLS LAST,
                     (disclosure_type = 'foreign_gov_payment') DESC, claim_id
            """,
            [keys],
        ).fetchall():
            item = _grant_row_dict(row)
            grants_by_key.setdefault(item['witness_key'], []).append(item)

        career_by_key: dict[str, list[dict[str, Any]]] = {}
        for row in con.execute(
            f"""
            SELECT claim_id, lower(witness_key), body_sha, claim_type,
                   organization, normalized_organization, parent_body, normalized_parent_body,
                   role, degree_level, field_of_study, start_year, end_year,
                   date_scope, as_of_date, evidence_quote,
                   byte_start, byte_end, on_ocr_page, ocr_repaired, attachment_status
            FROM {pq_career}
            WHERE audience = 'public' AND list_contains(?, lower(witness_key))
            ORDER BY lower(witness_key),
                     CASE claim_type
                       WHEN 'employment' THEN 0
                       WHEN 'fiduciary' THEN 1
                       WHEN 'represented_entity' THEN 2
                       WHEN 'military_rank' THEN 3
                       WHEN 'bar_admission' THEN 4
                       WHEN 'education' THEN 5
                       ELSE 9
                     END,
                     coalesce(end_year, start_year) DESC NULLS LAST, claim_id
            """,
            [keys],
        ).fetchall():
            item = _career_row_dict(row)
            career_by_key.setdefault(item['witness_key'], []).append(item)

        matched = sorted(set(grants_by_key) | set(career_by_key))
        summaries: dict[str, dict[str, Any]] = {}
        for wk in matched:
            g_list = grants_by_key.get(wk, [])
            c_list = career_by_key.get(wk, [])
            entry: dict[str, Any] = {'release_id': release.release_id}
            if g_list:
                top_funders = list(
                    dict.fromkeys(
                        f
                        for item in g_list
                        if (f := item['normalized_funding_source'] or item['funding_source'] or item['foreign_entity'])
                    )
                )[:5]
                grant_summary: dict[str, Any] = {
                    'count': len(g_list),
                    'federal_grant_contract_count': sum(
                        1 for item in g_list if item['disclosure_type'] == 'federal_grant_contract'
                    ),
                    'foreign_gov_payment_count': sum(
                        1 for item in g_list if item['disclosure_type'] == 'foreign_gov_payment'
                    ),
                    'total_disclosed_usd': round(
                        sum(item['amount_usd'] for item in g_list if item['amount_usd'] is not None), 2
                    ),
                    'top_funders': top_funders,
                }
                if include_items:
                    grant_summary['items'] = g_list[:max_items]
                    grant_summary['truncated'] = len(g_list) > max_items
                entry['grant_disclosures'] = grant_summary

            if c_list:
                type_counts: dict[str, int] = {}
                for item in c_list:
                    ct = str(item['claim_type'])
                    type_counts[ct] = type_counts.get(ct, 0) + 1
                top_orgs = list(
                    dict.fromkeys(
                        o
                        for item in c_list
                        if (o := item['normalized_organization'] or item['organization'])
                    )
                )[:5]
                career_summary: dict[str, Any] = {
                    'count': len(c_list),
                    'claim_types': type_counts,
                    'organizations': top_orgs,
                }
                if include_items:
                    career_summary['items'] = c_list[:max_items]
                    career_summary['truncated'] = len(c_list) > max_items
                entry['career_claims'] = career_summary

            summaries[wk] = entry
        return summaries
    except Exception:
        return None
    finally:
        con.close()

"""Read-only SpicyEntities resolution & standing-relationships bridge for Congress Explorer MCP.

Resolves people, organizations, agencies, hearing witnesses, and their publishable
standing relationships (``projected_relationships.parquet``) across federal registries
using either:
1. A local compiled ``urn:spicyentities:catalog`` DDK catalog (digest-verified
   via ``catalog.lock.json``, with sibling ``.*.generations/`` auto-discovery),
2. A local or published ``spicyentities-public-lookup-pack/1`` Parquet pack
   (defaulting to ``https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json``), or
3. A local or published ``spicyentities.publication.v1`` release
   (defaulting to ``https://data.spicygov.ai/spicyentities/publication.v1.json``)
   with fail-closed ``privacyAudit.passed``, ``audience == 'publishable'``, same-origin
   redirect/prefix validation, and SHA-256 verification on ``projected_relationships.parquet``.

Strictly enforces ``audience='publishable'`` everywhere so ``internal_evidence_only``
records, campaign contribution edges, and financial-disclosure edges are never exposed.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import http.client
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, gettempdir
import threading
import time
from typing import Any
import urllib.error
from urllib.parse import SplitResult, quote, unquote, urljoin, urlsplit
import urllib.request

import duckdb

DEFAULT_PACK_MANIFEST_URL = 'https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json'
DEFAULT_PUBLICATION_MANIFEST_URL = 'https://data.spicygov.ai/spicyentities/publication.v1.json'
SPICYGOV_EXPLORER_ORIGIN = 'https://spicygov.ai'
CONGRESSIONAL_TECH_ORIGIN = 'https://congressional.tech'
USER_AGENT = 'congressional-explorer-mcp/spicyentities-bridge'

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
_RAW_TRAVERSAL_RE = re.compile(r'(?:^|/|%2f)(?:\.|%2e){2}(?:$|/|%2f)', re.IGNORECASE)
_MAX_CONTROL_BYTES = 4 << 20
_MAX_RELATIONSHIPS_BYTES = 64 << 20
_MANIFEST_TTL_SECONDS = 300.0
_FAILURE_TTL_SECONDS = 30.0
_DEFAULT_TIMEOUT_SECONDS = 12.0
_TRANSIENT_FETCH_ERRORS = (
    OSError,
    urllib.error.URLError,
    TimeoutError,
    http.client.HTTPException,
)

ALLOWED_DIRECTIONS = frozenset({'all', 'outgoing', 'incoming'})

RELATIONSHIP_PRIORITY_SQL = """
CASE relationship_type
  WHEN 'testified_representing' THEN 0
  WHEN 'former_official_of' THEN 1
  WHEN 'appointed_to' THEN 2
  WHEN 'committee_member' THEN 3
  WHEN 'ultimate_parent' THEN 4
  WHEN 'connected_organization' THEN 5
  WHEN 'officer_of' THEN 6
  WHEN 'director_of' THEN 7
  WHEN 'ten_percent_owner_of' THEN 8
  WHEN 'principal_campaign_committee' THEN 9
  WHEN 'leadership_pac_sponsor' THEN 10
  WHEN 'authorized_committee' THEN 11
  WHEN 'linked_candidate_committee' THEN 12
  WHEN 'joint_fundraising_participant' THEN 13
  ELSE 50
END
"""

SCHEME_ALIASES: dict[str, str] = {
    'bioguide_id': 'bioguide',
    'uei': 'sam',
    'sam_uei': 'sam',
    'cik': 'sec',
    'sec_cik': 'sec',
    'irs_ein': 'ein',
    'npi': 'nppes',
    'agency_code': 'regulations_gov_agency',
    'fr_agency': 'federal_register_agency',
    'fr_agency_id': 'federal_register_agency',
    'witness_key': 'ct_witness_appearance',
    'fjc_nid': 'fjc',
    'committee_id': 'fec_committee',
    'candidate_id': 'fec_candidate',
    'lobbyist_id': 'lda_lobbyist',
    'registrant_id': 'lda_registrant',
    'client_id': 'lda_client',
}

EXTERNAL_URL_TEMPLATES: dict[str, str] = {
    'bioguide': 'https://bioguide.congress.gov/search/bio/$1',
    'govtrack': 'https://www.govtrack.us/congress/members/$1',
    'opensecrets': 'https://www.opensecrets.org/members-of-congress/summary?cid=$1',
    'icpsr': 'https://voteview.com/person/$1',
    'cspan': 'https://www.c-span.org/person/?$1',
    'fec_candidate': 'https://www.fec.gov/data/candidate/$1/',
    'fec_committee': 'https://www.fec.gov/data/committee/$1/',
    'sam': 'https://sam.gov/search/?index=ei&q=$1',
    'sec': 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=$1',
    'lei': 'https://search.gleif.org/#/record/$1',
    'ror': 'https://ror.org/$1',
    'wikidata': 'https://www.wikidata.org/wiki/$1',
    'wikidata_org': 'https://www.wikidata.org/wiki/$1',
    'nppes': 'https://npiregistry.cms.hhs.gov/provider-view/$1',
    'regulations_gov_agency': 'https://www.regulations.gov/search?filter=$1',
    'federal_register_agency': 'https://www.federalregister.gov/agencies/$1',
    'fr_agency': 'https://www.federalregister.gov/agencies/$1',
    'ballotpedia': 'https://ballotpedia.org/$1',
    'ipeds_unitid': 'https://nces.ed.gov/collegenavigator/?id=$1',
    'fdic_cert': 'https://banks.data.fdic.gov/bankfind-suite/bankfind/details/$1',
}

# The site resolver reads the same profile key formats and organization routes.
_SPICYGOV = json.loads(Path(__file__).with_name('spicygov_profiles.json').read_text(encoding='utf-8'))


@dataclass(frozen=True, slots=True)
class VerifiedRelationshipsSource:
    source: str
    release_id: str | None
    as_of: str | None
    source_lock_sha256: str | None
    relationships_path: Path
    people_path: Path | None = None
    organizations_path: Path | None = None
    stale_cache: bool = False


_REL_CACHE_LOCK = threading.Lock()
_REL_MEMORY_CACHE: dict[str, tuple[float, VerifiedRelationshipsSource | None, str | None]] = {}
_REL_VERIFIED_STAMPS: dict[Path, tuple[int, int, int, str]] = {}


def clear_spicyentities_cache() -> None:
    """Clear in-process publication and relationships verification caches (intended for tests)."""
    with _REL_CACHE_LOCK:
        _REL_MEMORY_CACHE.clear()
        _REL_VERIFIED_STAMPS.clear()


def normalize_scheme(raw: str) -> str:
    key = re.sub(r'[\s-]+', '_', raw.strip().lower())
    return SCHEME_ALIASES.get(key, key)


def external_url(system: str, value: str) -> str | None:
    tmpl = EXTERNAL_URL_TEMPLATES.get(system)
    val = value.strip()
    if not tmpl or not val:
        return None
    return tmpl.replace('$1', quote(val, safe=''))


def _parse_id_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith('['):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except json.JSONDecodeError:
                pass
        return [tok for tok in re.split(r'[\s,|]+', text) if tok]
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [str(raw).strip()] if str(raw).strip() else []


def _escape_sql(path: str | Path) -> str:
    return str(path).replace("'", "''")


def _iso_date_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _build_cross_links(
    identifiers: list[dict[str, Any]], *, entity_id: str | None = None, kind_detail: str | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Use public profile keys first, then the resolved directory ID if no profile applies."""
    if not entity_id or not re.fullmatch(_SPICYGOV['entityId'], entity_id):
        entity_id = None
    profiles: dict[str, dict[str, str]] = {}
    members: dict[str, dict[str, str]] = {}
    for item in identifiers:
        scheme = normalize_scheme(str(item.get('source_system') or ''))
        value = str(item.get('source_identifier') or '').strip()
        if not value:
            continue
        rule = _SPICYGOV['schemes'].get(scheme)
        if scheme == 'lda_lobbyist' and entity_id and entity_id.startswith('person:'):
            # The lobbyist dashboard accepts a resolved person, never a filing ID.
            archetype, key = 'lobbyist-witness', entity_id
            table, column = 'lobbying_filings', 'lobbyist_id'
        elif rule and re.fullmatch(rule['pattern'], value):
            archetype = rule['archetype']
            if scheme in ('sam', 'ein') and kind_detail:
                if re.fullmatch(_SPICYGOV['publicBody'], kind_detail):
                    continue
                archetype = _SPICYGOV['organizationKinds'].get(kind_detail, archetype)
                if scheme == 'ein' and kind_detail == 'nonprofit':
                    archetype = 'nonprofit'
            key = value.replace(rule['remove'], '') if 'remove' in rule else value
            key = rule.get('prefix', '') + key.zfill(rule.get('pad', 0))
            table = rule.get('table', 'identifiers')
            column = rule.get('column', 'source_identifier')
        else:
            continue
        url = f"{SPICYGOV_EXPLORER_ORIGIN}/#/entity/{archetype}/{quote(key, safe='')}"
        profiles.setdefault(url, {'table': table, 'column': column, 'value': value, 'url': url})
        if scheme == 'bioguide':
            members[value] = {'path': f'/archive/members/{value}', 'bioguide_id': value}

    if not profiles and entity_id:
        url = f"{SPICYGOV_EXPLORER_ORIGIN}/#/entities/{quote(entity_id, safe='')}"
        profiles[url] = {'table': 'entities', 'column': 'entity_id', 'value': entity_id, 'url': url}
    return {'spicygov': list(profiles.values())[:12], 'congressional_tech': list(members.values())[:6]}


# --- Fail-closed HTTP, redirect, prefix, and SHA-256 cache helpers ---


def _check_path_safe(raw_path: str) -> None:
    if '\\' in raw_path or '%5c' in raw_path.lower():
        raise ValueError(f'Disallowed backslash in SpicyEntities URL path: {raw_path!r}')
    if _RAW_TRAVERSAL_RE.search(raw_path):
        raise ValueError(f'Disallowed path traversal in SpicyEntities URL: {raw_path!r}')
    decoded = unquote(raw_path)
    twice = unquote(decoded)
    for candidate in (raw_path, decoded, twice):
        if '\\' in candidate:
            raise ValueError(f'Disallowed backslash in SpicyEntities URL path: {raw_path!r}')
        if '..' in candidate.split('/'):
            raise ValueError(f'Disallowed path traversal in SpicyEntities URL: {raw_path!r}')


def _validate_http_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if '\\' in cleaned or '%5c' in cleaned.lower():
        raise ValueError(f'Disallowed backslash in SpicyEntities URL: {raw_url!r}')
    parsed = urlsplit(cleaned)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f'Invalid SpicyEntities URL: {raw_url!r}')
    if parsed.username or parsed.password:
        raise ValueError('SpicyEntities URL must not contain embedded credentials')
    if parsed.query or parsed.fragment:
        raise ValueError('SpicyEntities URL must not contain query or fragment')
    _check_path_safe(parsed.path)
    host = (parsed.hostname or '').lower()
    if parsed.scheme == 'https':
        return cleaned
    if parsed.scheme == 'http' and host in _LOOPBACK_HOSTS:
        return cleaned
    raise ValueError(f'Disallowed SpicyEntities URL scheme/host: {raw_url!r}')


def _parent_dir_prefix(parsed: SplitResult) -> str:
    path = parsed.path or '/'
    if path.endswith('/'):
        return path
    slash = path.rfind('/')
    return path[: slash + 1] if slash >= 0 else '/'


class _SameOriginSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Pre-flight validator for every HTTP redirect hop (blocks SSRF, downgrades, and traversal)."""

    def __init__(self, expected_scheme: str, expected_netloc: str, allowed_prefix: str | None = None):
        super().__init__()
        self._expected_scheme = expected_scheme
        self._expected_netloc = expected_netloc
        self._allowed_prefix = allowed_prefix

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not isinstance(newurl, str) or not newurl.strip():
            raise ValueError('SpicyEntities redirect missing Location target')
        raw_target = newurl.strip()
        if '\\' in raw_target or '%5c' in raw_target.lower():
            raise ValueError(f'SpicyEntities redirect contains disallowed backslash: {raw_target!r}')
        raw_parts = urlsplit(raw_target)
        _check_path_safe(raw_parts.path)
        if raw_parts.query or raw_parts.fragment:
            raise ValueError('SpicyEntities redirect must not contain query or fragment')
        resolved = urljoin(req.full_url, raw_target)
        validated = _validate_http_url(resolved)
        target = urlsplit(validated)
        if target.scheme != self._expected_scheme:
            raise ValueError(
                f'SpicyEntities redirect changed scheme from {self._expected_scheme!r} to {target.scheme!r}'
            )
        if target.netloc != self._expected_netloc:
            raise ValueError(f'SpicyEntities redirected across host: {target.netloc!r}')
        if self._allowed_prefix is not None and not target.path.startswith(self._allowed_prefix):
            raise ValueError(
                f'SpicyEntities redirect path {target.path!r} escapes prefix {self._allowed_prefix!r}'
            )
        return super().redirect_request(req, fp, code, msg, headers, validated)


def _open_http_request(
    url: str,
    *,
    expected_scheme: str,
    expected_netloc: str,
    allowed_prefix: str | None,
    timeout: float,
):
    validated = _validate_http_url(url)
    parsed = urlsplit(validated)
    if parsed.scheme != expected_scheme or parsed.netloc != expected_netloc:
        raise ValueError(f'SpicyEntities URL origin mismatch: {validated!r}')
    if allowed_prefix is not None and not parsed.path.startswith(allowed_prefix):
        raise ValueError(f'SpicyEntities URL escapes allowed prefix {allowed_prefix!r}')
    req = urllib.request.Request(validated, headers={'User-Agent': USER_AGENT})
    opener = urllib.request.build_opener(
        _SameOriginSafeRedirectHandler(expected_scheme, expected_netloc, allowed_prefix)
    )
    return opener.open(req, timeout=timeout)


def _fetch_bytes(
    url: str,
    *,
    max_bytes: int,
    timeout: float,
    allowed_prefix: str | None = None,
) -> bytes:
    validated = _validate_http_url(url)
    parts = urlsplit(validated)
    with _open_http_request(
        validated,
        expected_scheme=parts.scheme,
        expected_netloc=parts.netloc,
        allowed_prefix=allowed_prefix,
        timeout=timeout,
    ) as resp:
        if getattr(resp, 'status', 200) != 200:
            raise OSError(f'SpicyEntities HTTP {resp.status} for {validated}')
        final = urlsplit(resp.url)
        if final.scheme != parts.scheme or final.netloc != parts.netloc:
            raise ValueError(f'SpicyEntities redirected across origin: {resp.url!r}')
        if allowed_prefix is not None and not final.path.startswith(allowed_prefix):
            raise ValueError(f'SpicyEntities redirected outside prefix {allowed_prefix!r}: {resp.url!r}')
        raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f'SpicyEntities response exceeds {max_bytes} bytes: {validated}')
    return raw


def _default_cache_dir() -> Path:
    env_cache = os.environ.get('SPICYENTITIES_CACHE_DIR', '').strip()
    if env_cache:
        return Path(env_cache).expanduser()
    uid = os.getuid() if hasattr(os, 'getuid') else 0
    return Path(gettempdir()) / f'congressional-spicyentities-cache-{uid}'


def _ensure_safe_dir(path: Path, *, mode: int | None = None, require_owner: bool = False) -> None:
    if path.is_symlink():
        raise ValueError(f'Refusing symlink cache directory: {path}')
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(f'Refusing symlink cache directory: {path}')
    st = path.lstat()
    if require_owner and hasattr(os, 'getuid') and st.st_uid != os.getuid():
        raise ValueError(f'Refusing cache directory not owned by current user: {path}')
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def _verify_cached_file(path: Path, expected_sha256: str, expected_bytes: int | None = None) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        st = path.stat()
        if expected_bytes is not None and st.st_size != expected_bytes:
            return False
        stamp = (st.st_size, st.st_mtime_ns, st.st_ino)
        with _REL_CACHE_LOCK:
            cached = _REL_VERIFIED_STAMPS.get(path)
            if cached is not None and cached[:3] == stamp and cached[3] == expected_sha256:
                return True
        with path.open('rb') as handle:
            actual = file_digest(handle, 'sha256').hexdigest()
        if actual != expected_sha256:
            return False
        with _REL_CACHE_LOCK:
            _REL_VERIFIED_STAMPS[path] = (*stamp, actual)
        return True
    except OSError:
        return False


def _validate_publication_manifest(raw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(raw, dict):
        raise ValueError('SpicyEntities publication manifest must be a JSON object')
    if raw.get('schemaVersion') != 'spicyentities.publication.v1':
        raise ValueError(f"Unsupported SpicyEntities publication schemaVersion: {raw.get('schemaVersion')!r}")
    privacy = raw.get('privacyAudit')
    if not isinstance(privacy, dict) or privacy.get('passed') is not True:
        raise ValueError('Refusing SpicyEntities publication without passed privacyAudit')
    tables = raw.get('tables')
    if not isinstance(tables, dict):
        raise ValueError('SpicyEntities publication manifest missing tables map')
    rel_meta = tables.get('projected_relationships')
    if not isinstance(rel_meta, dict):
        raise ValueError('SpicyEntities publication manifest missing projected_relationships table')
    if rel_meta.get('audience') != 'publishable':
        raise ValueError(
            f"Refusing non-publishable projected_relationships audience: {rel_meta.get('audience')!r}"
        )
    digest = rel_meta.get('sha256')
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        raise ValueError('Invalid projected_relationships sha256 in publication manifest')
    size = rel_meta.get('bytes')
    if type(size) is not int or size <= 0 or size > _MAX_RELATIONSHIPS_BYTES:
        raise ValueError(f'Invalid projected_relationships byte size: {size!r}')
    return raw, rel_meta


def _resolve_publication_table_url(
    manifest_url: str,
    manifest: dict[str, Any],
    table_meta: dict[str, Any],
) -> tuple[str, str]:
    m_parts = urlsplit(manifest_url)
    parent_prefix = _parent_dir_prefix(m_parts)

    raw_url = table_meta.get('url')
    raw_path = table_meta.get('path')
    if isinstance(raw_url, str) and raw_url.strip():
        candidate = _validate_http_url(raw_url)
    elif isinstance(raw_path, str) and raw_path.strip():
        _check_path_safe(raw_path)
        base_raw = manifest.get('baseUrl')
        if isinstance(base_raw, str) and base_raw.strip():
            base_valid = _validate_http_url(base_raw).rstrip('/') + '/'
            candidate = _validate_http_url(urljoin(base_valid, raw_path.lstrip('/')))
        else:
            candidate = _validate_http_url(urljoin(manifest_url, raw_path.lstrip('/')))
    else:
        raise ValueError('projected_relationships manifest entry missing both url and path')

    c_parts = urlsplit(candidate)
    if c_parts.scheme != m_parts.scheme or c_parts.netloc != m_parts.netloc:
        raise ValueError(f'Cross-origin projected_relationships URL rejected: {candidate!r}')
    if not c_parts.path.startswith(parent_prefix):
        raise ValueError(
            f'projected_relationships URL path {c_parts.path!r} escapes manifest prefix {parent_prefix!r}'
        )
    return candidate, parent_prefix


def _retain_remote_parquet(
    *,
    table_url: str,
    expected_scheme: str,
    expected_netloc: str,
    allowed_prefix: str,
    expected_sha256: str,
    expected_bytes: int,
    objects_dir: Path,
    timeout: float,
) -> Path:
    _ensure_safe_dir(objects_dir)
    target = objects_dir / f'projected_relationships-{expected_sha256}.parquet'
    if _verify_cached_file(target, expected_sha256, expected_bytes):
        return target

    validated = _validate_http_url(table_url)
    hasher = sha256()
    total = 0
    tmp_path: Path | None = None
    try:
        with _open_http_request(
            validated,
            expected_scheme=expected_scheme,
            expected_netloc=expected_netloc,
            allowed_prefix=allowed_prefix,
            timeout=timeout,
        ) as resp:
            if getattr(resp, 'status', 200) != 200:
                raise OSError(f'SpicyEntities HTTP {resp.status} for {validated}')
            final = urlsplit(resp.url)
            if final.scheme != expected_scheme or final.netloc != expected_netloc:
                raise ValueError(f'SpicyEntities redirected across origin: {resp.url!r}')
            if not final.path.startswith(allowed_prefix):
                raise ValueError(f'SpicyEntities redirected outside prefix: {resp.url!r}')
            with NamedTemporaryFile(dir=objects_dir, prefix='.rel-', suffix='.tmp', delete=False) as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_RELATIONSHIPS_BYTES or total > expected_bytes:
                        raise ValueError(f'projected_relationships download exceeded expected {expected_bytes} bytes')
                    hasher.update(chunk)
                    tmp.write(chunk)
        if total != expected_bytes:
            raise ValueError(f'projected_relationships byte length mismatch: expected {expected_bytes}, got {total}')
        actual = hasher.hexdigest()
        if actual != expected_sha256:
            raise ValueError(
                f'projected_relationships SHA-256 mismatch: expected {expected_sha256}, got {actual}'
            )
        assert tmp_path is not None
        os.replace(tmp_path, target)
        tmp_path = None
        st = target.stat()
        with _REL_CACHE_LOCK:
            _REL_VERIFIED_STAMPS[target] = (st.st_size, st.st_mtime_ns, st.st_ino, actual)
        return target
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _cached_manifest_path(cache_root: Path, manifest_url: str) -> Path:
    key = sha256(manifest_url.encode('utf-8')).hexdigest()[:16]
    return cache_root / f'publication-{key}.json'


def _write_cached_manifest(
    cache_root: Path,
    manifest_url: str,
    manifest: dict[str, Any],
    *,
    is_default_temp: bool,
) -> None:
    _ensure_safe_dir(cache_root, mode=0o700 if is_default_temp else None, require_owner=is_default_temp)
    target = _cached_manifest_path(cache_root, manifest_url)
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile('w', dir=cache_root, prefix='.pub-', suffix='.tmp', delete=False, encoding='utf-8') as tmp:
            tmp_path = Path(tmp.name)
            json.dump(manifest, tmp, sort_keys=True)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _load_cached_manifest_fallback(
    cache_root: Path,
    manifest_url: str,
    *,
    is_default_temp: bool,
) -> VerifiedRelationshipsSource | None:
    try:
        if not cache_root.exists() or cache_root.is_symlink():
            return None
        if is_default_temp and hasattr(os, 'getuid') and cache_root.lstat().st_uid != os.getuid():
            return None
        mf = _cached_manifest_path(cache_root, manifest_url)
        if mf.is_symlink() or not mf.is_file():
            return None
        manifest, rel_meta = _validate_publication_manifest(json.loads(mf.read_text(encoding='utf-8')))
        expected_sha = rel_meta['sha256']
        expected_bytes = rel_meta['bytes']
        rel_path = cache_root / 'objects' / f'projected_relationships-{expected_sha}.parquet'
        if not _verify_cached_file(rel_path, expected_sha, expected_bytes):
            return None
        return VerifiedRelationshipsSource(
            source='spicyentities-publication',
            release_id=manifest.get('releaseId'),
            as_of=manifest.get('publishedAt'),
            source_lock_sha256=manifest.get('lockSha256'),
            relationships_path=rel_path,
            stale_cache=True,
        )
    except Exception:
        return None


# --- Local catalog / pack / publication discovery ---


def _normalize_dir_arg(raw: str | Path | None) -> Path | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return Path(text).expanduser()


def _resolve_local_source_preference(
    *,
    pack_dir: str | Path | None = None,
    catalog_dir: str | Path | None = None,
) -> tuple[Path | None, Path | None, bool]:
    """Return ``(explicit_pack, explicit_cat, prefer_catalog)`` with symmetric kwarg/env precedence."""
    explicit_pack = _normalize_dir_arg(pack_dir)
    explicit_cat = _normalize_dir_arg(catalog_dir)
    env_pack = _normalize_dir_arg(os.environ.get('SPICYENTITIES_PACK_DIR'))
    env_cat = _normalize_dir_arg(os.environ.get('SPICYENTITIES_CATALOG_DIR'))
    prefer_catalog = (
        (explicit_cat is not None and explicit_pack is None)
        or (explicit_pack is None and explicit_cat is None and env_cat is not None and env_pack is None)
    )
    return explicit_pack, explicit_cat, prefer_catalog


def _resolve_catalog_uri(root: Path, uri: Any) -> Path | None:
    """Resolve a local ``file://`` or catalog-relative URI safely to an existing file."""
    if not isinstance(uri, str):
        return None
    raw = uri.strip()
    if not raw or '\x00' in raw:
        return None
    parsed = urlsplit(raw)
    if parsed.query or parsed.fragment:
        return None
    path_str = unquote(parsed.path)
    if not path_str or '\x00' in path_str:
        return None

    try:
        if parsed.scheme == 'file':
            if parsed.netloc.lower() not in ('', 'localhost'):
                return None
            file_path = Path(path_str)
            if not file_path.is_absolute():
                return None
            candidate = file_path.resolve(strict=True)
            return candidate if candidate.is_file() else None
        if parsed.scheme != '' or parsed.netloc != '':
            return None
        rel_path = Path(path_str)
        if rel_path.is_absolute():
            return None
        resolved_root = root.resolve(strict=True)
        candidate = (resolved_root / rel_path).resolve(strict=True)
        candidate.relative_to(resolved_root)
        return candidate if candidate.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _is_parquet_rep(rep: dict[str, Any]) -> bool:
    media = str(rep.get('mediaType') or rep.get('format') or '').strip().lower()
    if media:
        return 'parquet' in media
    for key in ('location', 'uri'):
        val = rep.get(key)
        if isinstance(val, str) and unquote(urlsplit(val.strip()).path).lower().endswith('.parquet'):
            return True
    return False


def _resolve_version_file(
    root: Path,
    ver: dict[str, Any],
    reps_by_ver: dict[str, list[dict[str, Any]]],
) -> Path | None:
    if ver.get('retention') not in (None, 'present'):
        return None
    rep_candidates: list[dict[str, Any]] = []
    ver_id = ver.get('id')
    if isinstance(ver_id, str) and ver_id:
        rep_candidates.extend(reps_by_ver.get(ver_id, ()))
    inline_reps = ver.get('representations')
    if isinstance(inline_reps, list):
        rep_candidates.extend(r for r in inline_reps if isinstance(r, dict))

    parquet_reps = [
        r for r in rep_candidates
        if r.get('availability') in (None, 'available') and _is_parquet_rep(r)
    ]
    for rep in parquet_reps:
        for key in ('location', 'uri'):
            p = _resolve_catalog_uri(root, rep.get(key))
            if p is not None:
                return p

    ref = ver.get('reference')
    if isinstance(ref, dict):
        val = ref.get('value')
        if isinstance(val, dict):
            for key in ('location', 'uri'):
                p = _resolve_catalog_uri(root, val.get(key))
                if p is not None and p.suffix.lower() == '.parquet':
                    return p
    return None


def _parse_observed_at(raw: Any) -> tuple[int, datetime]:
    """Parse an ISO-8601 ``observedAt`` timestamp into a UTC sort key."""
    min_utc = datetime.min.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str):
        return (0, min_utc)
    text = raw.strip()
    if not text:
        return (0, min_utc)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return (0, min_utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return (1, dt)


def _format_as_of(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    clean = raw.strip()
    if not clean:
        return None
    return clean[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:[T ].*)?', clean) else clean


def _extract_selected_release(cat_doc: dict[str, Any]) -> tuple[set[str], str | None]:
    """Return ``(selected_version_ids, as_of)`` from DDK catalog metadata."""
    as_of: str | None = None
    for key in ('asOf', 'as_of'):
        raw_as_of = cat_doc.get(key)
        if isinstance(raw_as_of, str) and raw_as_of.strip():
            as_of = raw_as_of.strip()
            break

    releases_by_id: dict[str, dict[str, Any]] = {
        rel['id']: rel
        for rel in (cat_doc.get('releases') or ())
        if isinstance(rel, dict) and isinstance(rel.get('id'), str)
    }
    selections = [sel for sel in (cat_doc.get('selections') or ()) if isinstance(sel, dict)]
    cur_sel = cat_doc.get('currentSelection')
    explicit_release = (
        cur_sel['release'].strip()
        if isinstance(cur_sel, dict) and isinstance(cur_sel.get('release'), str) and cur_sel['release'].strip()
        else None
    )

    selected_release_id: str | None = None
    if explicit_release is not None:
        selected_release_id = explicit_release
        if as_of is None:
            rel_sels = [sel for sel in selections if sel.get('release') == explicit_release]
            if rel_sels:
                latest_rel_sel = sorted(rel_sels, key=lambda s: _parse_observed_at(s.get('observedAt')))[-1]
                as_of = _format_as_of(latest_rel_sel.get('observedAt'))
    else:
        matched_selections: list[dict[str, Any]] = []
        if cur_sel is None:
            matched_selections = selections
        elif isinstance(cur_sel, dict):
            cur_auth = cur_sel.get('authority')
            cur_purpose = cur_sel.get('purpose')
            for sel in selections:
                if cur_auth is not None and sel.get('authority') != cur_auth:
                    continue
                if cur_purpose is not None and sel.get('purpose') != cur_purpose:
                    continue
                matched_selections.append(sel)

        if matched_selections:
            latest_sel = sorted(matched_selections, key=lambda s: _parse_observed_at(s.get('observedAt')))[-1]
            raw_rel = latest_sel.get('release')
            if isinstance(raw_rel, str) and raw_rel.strip():
                selected_release_id = raw_rel.strip()
            if as_of is None:
                as_of = _format_as_of(latest_sel.get('observedAt'))

    selected_version_ids: set[str] = set()
    if selected_release_id is not None:
        rel = releases_by_id.get(selected_release_id)
        if rel:
            selected_version_ids.update(m for m in (rel.get('members') or ()) if isinstance(m, str))
    elif cur_sel is None and not selections and len(releases_by_id) == 1:
        sole_rel = next(iter(releases_by_id.values()))
        selected_version_ids.update(m for m in (sole_rel.get('members') or ()) if isinstance(m, str))

    return selected_version_ids, as_of


def _discover_local_catalog(
    explicit_dir: str | Path | None = None,
    expected_lock: str | None = None,
) -> tuple[Path, str, dict[str, Path], str | None] | None:
    explicit_path = _normalize_dir_arg(explicit_dir)
    if explicit_path is not None:
        candidates = [explicit_path]
    else:
        env_path = _normalize_dir_arg(os.environ.get('SPICYENTITIES_CATALOG_DIR'))
        if env_path is not None:
            candidates = [env_path]
        else:
            candidates = [Path.home() / 'Work' / 'artifacts' / 'spicyentities-cat-20261204' / 'spicyentities-cat']

    for raw in candidates:
        if not (raw / 'catalog.lock.json').is_file():
            continue
        root = raw.resolve()
        lock_bytes = (root / 'catalog.lock.json').read_bytes()
        digest = sha256(lock_bytes).hexdigest()
        if expected_lock and digest != expected_lock:
            gens = raw.parent / f'.{raw.name}.generations'
            found = None
            if gens.is_dir():
                for child in sorted(gens.iterdir()):
                    lf = child / 'catalog' / 'catalog.lock.json'
                    if child.name != 'current' and lf.is_file() and sha256(lf.read_bytes()).hexdigest() == expected_lock:
                        found = (child / 'catalog').resolve()
                        digest = expected_lock
                        break
            if found is None:
                continue
            root = found
        ddk_path = root / 'catalog.ddk.json'
        if not ddk_path.is_file():
            continue
        cat_doc = json.loads(ddk_path.read_text(encoding='utf-8'))
        if cat_doc.get('id') != 'urn:spicyentities:catalog':
            continue

        selected_version_ids, as_of = _extract_selected_release(cat_doc)
        if cat_doc.get('currentSelection') is not None and not selected_version_ids:
            continue

        reps_by_ver: dict[str, list[dict[str, Any]]] = {}
        for rep in cat_doc.get('representations') or ():
            if isinstance(rep, dict) and isinstance(rep.get('version'), str):
                reps_by_ver.setdefault(rep['version'], []).append(rep)

        top_versions_by_key: dict[str, list[dict[str, Any]]] = {}
        raw_top_versions = cat_doc.get('versions')
        if isinstance(raw_top_versions, list):
            for ver in raw_top_versions:
                if not isinstance(ver, dict):
                    continue
                keys = {
                    ver[k]
                    for k in ('dataset', 'datasetId', 'alias')
                    if isinstance(ver.get(k), str) and ver[k]
                }
                for key in keys:
                    top_versions_by_key.setdefault(key, []).append(ver)

        table_paths: dict[str, Path] = {}
        for ds in cat_doc.get('datasets') or ():
            if not isinstance(ds, dict):
                continue
            alias = ds.get('alias')
            if not isinstance(alias, str) or not alias:
                continue
            ds_id = ds.get('id') if isinstance(ds.get('id'), str) else None

            top_cands: list[dict[str, Any]] = []
            seen_ver_objs: set[int] = set()
            for lookup_key in (alias, ds_id):
                if not lookup_key:
                    continue
                for ver in top_versions_by_key.get(lookup_key, ()):
                    if id(ver) not in seen_ver_objs:
                        seen_ver_objs.add(id(ver))
                        top_cands.append(ver)

            resolved_path: Path | None = None
            if top_cands:
                selected_cands = [
                    v for v in top_cands
                    if isinstance(v.get('id'), str) and v['id'] in selected_version_ids
                ]
                if selected_version_ids:
                    cands_to_try = list(reversed(selected_cands))
                else:
                    cands_to_try = list(reversed(top_cands))
                for ver in cands_to_try:
                    resolved_path = _resolve_version_file(root, ver, reps_by_ver)
                    if resolved_path is not None:
                        break
            elif not selected_version_ids:
                # Legacy fallback to dataset-nested versions only when no release
                # is selected and top-level versions contain no entries for this dataset.
                legacy_versions = ds.get('versions')
                if isinstance(legacy_versions, list):
                    for ver in legacy_versions:
                        if not isinstance(ver, dict):
                            continue
                        resolved_path = _resolve_version_file(root, ver, reps_by_ver)
                        if resolved_path is not None:
                            break

            if resolved_path is not None:
                table_paths[alias] = resolved_path
        if {'answers/entity-resolution', 'linked/entity-identifiers', 'linked/people', 'linked/organizations'} <= set(table_paths):
            return root, digest, table_paths, as_of
    return None


def _discover_local_pack(explicit_dir: str | Path | None = None) -> tuple[Path, dict[str, Any]] | None:
    explicit_path = _normalize_dir_arg(explicit_dir)
    if explicit_path is not None:
        candidates = [explicit_path]
    else:
        env_path = _normalize_dir_arg(os.environ.get('SPICYENTITIES_PACK_DIR'))
        if env_path is not None:
            candidates = [env_path]
        else:
            candidates = [Path.home() / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack']
    for d in candidates:
        mf = d / 'manifest.json'
        if mf.is_file():
            manifest = json.loads(mf.read_text(encoding='utf-8'))
            if manifest.get('format') == 'spicyentities-public-lookup-pack/1' and manifest.get('audience') == 'publishable':
                return d.resolve(), manifest
    return None


def _discover_local_publication(
    explicit_dir: str | Path | None = None,
) -> tuple[VerifiedRelationshipsSource | None, str | None]:
    pub_dir = _normalize_dir_arg(explicit_dir) or _normalize_dir_arg(os.environ.get('SPICYENTITIES_PUBLICATION_DIR'))
    if pub_dir is None:
        return None, None
    if not pub_dir.is_dir():
        return None, f'SpicyEntities publication directory not found: {pub_dir}'
    pub_root = pub_dir.resolve()
    mf = pub_root / 'publication.v1.json'
    if not mf.is_file():
        return None, f'SpicyEntities publication.v1.json missing in {pub_dir}'
    try:
        manifest, rel_meta = _validate_publication_manifest(json.loads(mf.read_text(encoding='utf-8')))
        raw_path = str(rel_meta.get('path') or 'projected_relationships.parquet').lstrip('/')
        _check_path_safe(raw_path)
        candidates = [pub_root / raw_path, pub_root / 'projected_relationships.parquet']
        rel_path = next((c for c in candidates if c.is_file() and not c.is_symlink()), None)
        if rel_path is None:
            return None, f'projected_relationships.parquet missing in {pub_dir}'
        if not rel_path.resolve().is_relative_to(pub_root):
            return None, f'projected_relationships.parquet escapes publication dir: {rel_path}'
        if not _verify_cached_file(rel_path, rel_meta['sha256'], rel_meta['bytes']):
            return None, f'projected_relationships.parquet failed SHA-256/size verification in {pub_dir}'

        def _optional_table(name: str) -> Path | None:
            meta = manifest.get('tables', {}).get(name)
            if not isinstance(meta, dict):
                return None
            p_raw = str(meta.get('path') or f'{name}.parquet').lstrip('/')
            try:
                _check_path_safe(p_raw)
            except ValueError:
                return None
            for cand in (pub_root / p_raw, pub_root / f'{name}.parquet'):
                if cand.is_file() and not cand.is_symlink() and cand.resolve().is_relative_to(pub_root):
                    return cand
            return None

        return (
            VerifiedRelationshipsSource(
                source='spicyentities-publication',
                release_id=manifest.get('releaseId'),
                as_of=manifest.get('publishedAt'),
                source_lock_sha256=manifest.get('lockSha256'),
                relationships_path=rel_path,
                people_path=_optional_table('people'),
                organizations_path=_optional_table('organizations'),
            ),
            None,
        )
    except Exception as exc:
        return None, f'Local SpicyEntities publication verification failed: {exc}'


def _acquire_relationships_source(
    *,
    catalog_dir: str | Path | None = None,
    publication_dir: str | Path | None = None,
    publication_manifest_url: str | None = None,
    cache_dir: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
) -> tuple[VerifiedRelationshipsSource | None, str | None]:
    explicit_cat = _normalize_dir_arg(catalog_dir)
    explicit_pub = _normalize_dir_arg(publication_dir)
    explicit_pub_url = (
        publication_manifest_url.strip()
        if isinstance(publication_manifest_url, str) and publication_manifest_url.strip()
        else None
    )
    env_pub_dir = _normalize_dir_arg(os.environ.get('SPICYENTITIES_PUBLICATION_DIR'))
    env_pub_url = os.environ.get('SPICYENTITIES_PUBLICATION_URL', '').strip() or None

    # 1. Explicit or env local publication directory (verified against publication.v1.json)
    if explicit_pub is not None or (
        explicit_cat is None
        and explicit_pub_url is None
        and env_pub_dir is not None
    ):
        src, err = _discover_local_publication(explicit_pub)
        if src is not None or err is not None:
            return src, err

    # 2. Local compiled SpicyEntities DDK catalog (unless a remote publication URL takes precedence)
    if explicit_pub_url is None and (explicit_cat is not None or env_pub_url is None):
        pinned_lock = os.environ.get('SPICYENTITIES_LOCK_SHA256', '').strip() or None
        local_cat = _discover_local_catalog(explicit_cat, expected_lock=pinned_lock)
        if local_cat is not None:
            _root, digest, paths, as_of = local_cat
            rel_path = paths.get('answers/projected-relationships')
            if rel_path is not None and rel_path.is_file():
                return (
                    VerifiedRelationshipsSource(
                        source='spicyentities-catalog',
                        release_id=None,
                        as_of=as_of,
                        source_lock_sha256=digest,
                        relationships_path=rel_path,
                        people_path=paths.get('linked/people'),
                        organizations_path=paths.get('linked/organizations'),
                    ),
                    None,
                )

    # 3. Remote published publication.v1.json (fail-closed SHA-256 + redirect/prefix verified + cached)
    raw_url = explicit_pub_url or env_pub_url or DEFAULT_PUBLICATION_MANIFEST_URL
    explicit_cache = _normalize_dir_arg(cache_dir)
    is_default_temp = explicit_cache is None and _normalize_dir_arg(os.environ.get('SPICYENTITIES_CACHE_DIR')) is None
    cache_root = explicit_cache if explicit_cache is not None else _default_cache_dir()

    try:
        validated_url = _validate_http_url(raw_url)
    except Exception as exc:
        return None, f'Invalid SpicyEntities publication URL: {exc}'

    cache_key = f'{validated_url}||{cache_root.resolve() if cache_root.exists() else cache_root}'
    now = time.monotonic()
    with _REL_CACHE_LOCK:
        cached = _REL_MEMORY_CACHE.get(cache_key)
        if cached is not None and cached[0] > now:
            return cached[1], cached[2]

    try:
        m_parts = urlsplit(validated_url)
        allowed_prefix = _parent_dir_prefix(m_parts)
        raw_manifest = _fetch_bytes(
            validated_url,
            max_bytes=_MAX_CONTROL_BYTES,
            timeout=timeout,
            allowed_prefix=allowed_prefix,
        )
        manifest, rel_meta = _validate_publication_manifest(json.loads(raw_manifest.decode('utf-8')))
        rel_url, rel_prefix = _resolve_publication_table_url(validated_url, manifest, rel_meta)

        _ensure_safe_dir(cache_root, mode=0o700 if is_default_temp else None, require_owner=is_default_temp)
        objects_dir = cache_root / 'objects'
        rel_path = _retain_remote_parquet(
            table_url=rel_url,
            expected_scheme=m_parts.scheme,
            expected_netloc=m_parts.netloc,
            allowed_prefix=rel_prefix,
            expected_sha256=rel_meta['sha256'],
            expected_bytes=rel_meta['bytes'],
            objects_dir=objects_dir,
            timeout=timeout,
        )
        _write_cached_manifest(cache_root, validated_url, manifest, is_default_temp=is_default_temp)
        source = VerifiedRelationshipsSource(
            source='spicyentities-publication',
            release_id=manifest.get('releaseId'),
            as_of=manifest.get('publishedAt'),
            source_lock_sha256=manifest.get('lockSha256'),
            relationships_path=rel_path,
            stale_cache=False,
        )
        with _REL_CACHE_LOCK:
            _REL_MEMORY_CACHE[cache_key] = (now + _MANIFEST_TTL_SECONDS, source, None)
        return source, None
    except _TRANSIENT_FETCH_ERRORS as exc:
        fallback = _load_cached_manifest_fallback(cache_root, validated_url, is_default_temp=is_default_temp)
        if fallback is not None:
            with _REL_CACHE_LOCK:
                _REL_MEMORY_CACHE[cache_key] = (now + _FAILURE_TTL_SECONDS, fallback, None)
            return fallback, None
        reason = f'SpicyEntities relationships unavailable: {exc}'
        with _REL_CACHE_LOCK:
            _REL_MEMORY_CACHE[cache_key] = (now + _FAILURE_TTL_SECONDS, None, reason)
        return None, reason
    except Exception as exc:
        reason = f'SpicyEntities relationships unavailable: {exc}'
        with _REL_CACHE_LOCK:
            _REL_MEMORY_CACHE[cache_key] = (now + _FAILURE_TTL_SECONDS, None, reason)
        return None, reason


def _resolve_entity_briefs(
    con: duckdb.DuckDBPyConnection,
    entity_ids: Sequence[str],
    *,
    rel_source: VerifiedRelationshipsSource,
    pack_dir: str | Path | None = None,
    catalog_dir: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve canonical names & kind details for counterparty entity IDs (publishable-only)."""
    wanted = sorted({str(eid).strip() for eid in entity_ids if str(eid or '').strip()})
    if not wanted:
        return {}

    briefs: dict[str, dict[str, Any]] = {}
    # 1. Prefer people/organizations from the same verified source (catalog or local publication)
    people_covered = rel_source.people_path is not None and rel_source.people_path.is_file()
    if people_covered:
        ppl_ids = [e for e in wanted if e.startswith('person:')]
        if ppl_ids:
            pq_ppl = f"read_parquet('{_escape_sql(rel_source.people_path)}')"
            for pid, cname, role in con.execute(
                f"SELECT person_id, canonical_name, primary_role FROM {pq_ppl} WHERE audience = 'publishable' AND list_contains(?, person_id)",
                [ppl_ids],
            ).fetchall():
                briefs[str(pid)] = {'canonical_name': cname, 'entity_kind': 'person', 'kind_detail': role}

    orgs_covered = rel_source.organizations_path is not None and rel_source.organizations_path.is_file()
    if orgs_covered:
        org_ids = [e for e in wanted if e.startswith('org:')]
        if org_ids:
            pq_org = f"read_parquet('{_escape_sql(rel_source.organizations_path)}')"
            for oid, cname, okind in con.execute(
                f"SELECT org_id, canonical_name, org_kind FROM {pq_org} WHERE audience = 'publishable' AND list_contains(?, org_id)",
                [org_ids],
            ).fetchall():
                briefs[str(oid)] = {'canonical_name': cname, 'entity_kind': 'organization', 'kind_detail': okind}

    missing = [
        e for e in wanted
        if e not in briefs
        and not (people_covered and e.startswith('person:'))
        and not (orgs_covered and e.startswith('org:'))
    ]
    if not missing:
        return briefs

    # 2. Fall back to local verified public lookup pack or local catalog (with symmetric precedence)
    explicit_pack, explicit_cat, prefer_catalog = _resolve_local_source_preference(
        pack_dir=pack_dir,
        catalog_dir=catalog_dir,
    )
    used_pack = False
    if not prefer_catalog:
        local_pack = _discover_local_pack(explicit_pack)
        if local_pack is not None:
            used_pack = True
            pdir, manifest = local_pack
            ent_rel = manifest.get('files', {}).get('entities', {}).get('path')
            if ent_rel:
                ent_file = pdir / ent_rel
                if ent_file.is_file():
                    pq_ent = f"read_parquet('{_escape_sql(ent_file)}')"
                    for eid, ekind, cname, kdetail in con.execute(
                        f"SELECT entity_id, entity_kind, canonical_name, kind_detail FROM {pq_ent} WHERE list_contains(?, entity_id)",
                        [missing],
                    ).fetchall():
                        briefs[str(eid)] = {'canonical_name': cname, 'entity_kind': ekind, 'kind_detail': kdetail}

    if not used_pack:
        pinned_lock = os.environ.get('SPICYENTITIES_LOCK_SHA256', '').strip() or None
        local_cat = _discover_local_catalog(explicit_cat, expected_lock=pinned_lock)
        if local_cat is not None:
            _root, _digest, paths, _as_of = local_cat
            ppl_ids = [e for e in missing if e.startswith('person:')]
            if ppl_ids and 'linked/people' in paths:
                pq_ppl = f"read_parquet('{_escape_sql(paths['linked/people'])}')"
                for pid, cname, role in con.execute(
                    f"SELECT person_id, canonical_name, primary_role FROM {pq_ppl} WHERE audience = 'publishable' AND list_contains(?, person_id)",
                    [ppl_ids],
                ).fetchall():
                    briefs[str(pid)] = {'canonical_name': cname, 'entity_kind': 'person', 'kind_detail': role}
            org_ids = [e for e in missing if e.startswith('org:')]
            if org_ids and 'linked/organizations' in paths:
                pq_org = f"read_parquet('{_escape_sql(paths['linked/organizations'])}')"
                for oid, cname, okind in con.execute(
                    f"SELECT org_id, canonical_name, org_kind FROM {pq_org} WHERE audience = 'publishable' AND list_contains(?, org_id)",
                    [org_ids],
                ).fetchall():
                    briefs[str(oid)] = {'canonical_name': cname, 'entity_kind': 'organization', 'kind_detail': okind}

    return briefs


def _resolve_from_pack(
    *,
    system: str,
    identifier: str,
    entity_kind: str | None,
    limit: int,
    pack_dir: Path | None,
    manifest: dict[str, Any],
    manifest_url: str | None = None,
) -> dict[str, Any]:
    base_url = manifest.get('baseUrl') or (urljoin(manifest_url, './') if manifest_url else None)

    def _src(key: str) -> str:
        rel = manifest['files'][key]['path']
        if pack_dir is not None:
            return f"read_parquet('{_escape_sql(pack_dir / rel)}')"
        assert base_url is not None
        return f"read_parquet('{_escape_sql(urljoin(base_url, rel))}')"

    con = duckdb.connect(':memory:')
    try:
        norm = normalize_scheme(system)
        ident = identifier.strip()
        meta = {
            'source': 'spicyentities-public-lookup-pack',
            'audience': 'publishable',
            'as_of': manifest.get('asOf'),
            'source_lock_sha256': manifest.get('sourceLockSha256'),
        }
        if norm == 'name':
            pat = f'%{ident.lower()}%'
            kind_sql = 'AND entity_kind = ?' if entity_kind else ''
            params: list[Any] = [pat] + ([entity_kind] if entity_kind else []) + [ident.lower(), limit]
            rows = con.execute(
                f"""
                SELECT entity_id, entity_kind, canonical_name, kind_detail, status,
                       resolution_status, current_entity_id, current_successor_entity_ids, identifier_count
                FROM {_src('entities')}
                WHERE lower(canonical_name) LIKE ? {kind_sql}
                ORDER BY (lower(canonical_name) = ?) DESC, length(canonical_name), canonical_name
                LIMIT ?
                """,
                params,
            ).fetchall()
            return {
                'status': 'ok',
                'resolved': bool(rows),
                'query': ident,
                'count': len(rows),
                'results': [
                    {
                        'entity_id': r[0],
                        'entity_kind': r[1],
                        'canonical_name': r[2],
                        'kind_detail': r[3],
                        'status': r[4],
                        'resolution_status': r[5],
                        'current_entity_id': r[6],
                        'current_successor_entity_ids': _parse_id_list(r[7]),
                        'identifier_count': r[8],
                    }
                    for r in rows
                ],
                **meta,
            }

        witness_decisions: list[dict[str, Any]] = []
        if norm == 'ct_witness_appearance' and 'witness_decisions' in manifest.get('files', {}):
            wrows = con.execute(
                f"""
                SELECT witness_key, lda_lobbyist_id, decision, rule, chamber, disposition, ruling
                FROM {_src('witness_decisions')}
                WHERE witness_key = ?
                LIMIT ?
                """,
                [ident, limit],
            ).fetchall()
            witness_decisions = [
                {
                    'witness_key': w[0],
                    'lda_lobbyist_id': w[1],
                    'decision': w[2],
                    'rule': w[3],
                    'chamber': w[4],
                    'disposition': w[5],
                    'ruling': w[6],
                }
                for w in wrows
            ]

        if norm == 'entity_id':
            entity_ids = [ident]
        else:
            systems = ['wikidata_org'] if (norm == 'wikidata' and entity_kind == 'organization') else (
                ['wikidata', 'wikidata_org'] if (norm == 'wikidata' and entity_kind is None) else [norm]
            )
            kind_sql = 'AND entity_kind = ?' if entity_kind else ''
            params = [systems, ident] + ([entity_kind] if entity_kind else []) + [limit]
            id_rows = con.execute(
                f"""
                SELECT DISTINCT entity_id
                FROM {_src('identifiers')}
                WHERE list_contains(?, source_system) AND source_identifier = ? {kind_sql}
                LIMIT ?
                """,
                params,
            ).fetchall()
            entity_ids = [r[0] for r in id_rows]

        entities: list[dict[str, Any]] = []
        ent_cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {_src('entities')}").fetchall()}
        has_tsv = 'identifiers_tsv' in ent_cols
        for eid in entity_ids:
            tsv_expr = 'identifiers_tsv' if has_tsv else "''"
            row = con.execute(
                f"""
                SELECT entity_id, entity_kind, canonical_name, kind_detail, status,
                       resolution_status, current_entity_id, current_successor_entity_ids,
                       identifier_count, {tsv_expr}
                FROM {_src('entities')}
                WHERE entity_id = ?
                """,
                [eid],
            ).fetchone()
            if not row:
                continue
            cross_ids: list[dict[str, Any]] = []
            if has_tsv and row[9]:
                for line in str(row[9]).splitlines():
                    parts = line.split('\t')
                    if len(parts) >= 2 and parts[0] and parts[1]:
                        cross_ids.append({
                            'source_system': parts[0],
                            'source_identifier': parts[1],
                            'is_primary': len(parts) > 2 and parts[2] == '1',
                            'external_url': external_url(parts[0], parts[1]),
                        })
                cross_ids.sort(key=lambda x: (not x['is_primary'], x['source_system'], x['source_identifier']))
            else:
                for s_sys, s_val, is_p in con.execute(
                    f"""
                    SELECT source_system, source_identifier, COALESCE(is_primary, FALSE)
                    FROM {_src('identifiers')}
                    WHERE entity_id = ?
                    ORDER BY is_primary DESC, source_system, source_identifier
                    LIMIT 25
                    """,
                    [eid],
                ).fetchall():
                    cross_ids.append({
                        'source_system': s_sys,
                        'source_identifier': s_val,
                        'is_primary': bool(is_p),
                        'external_url': external_url(s_sys, s_val),
                    })
            entities.append({
                'entity_id': row[0],
                'entity_kind': row[1],
                'canonical_name': row[2],
                'kind_detail': row[3],
                'status': row[4],
                'resolution_status': row[5],
                'current_entity_id': row[6],
                'current_successor_entity_ids': _parse_id_list(row[7]),
                'identifier_count': row[8],
                'identifiers': cross_ids[:25],
                'cross_stack_links': _build_cross_links(cross_ids, entity_id=row[0], kind_detail=row[3]),
            })

        return {
            'status': 'ok',
            'resolved': bool(entities or witness_decisions),
            'system': norm,
            'identifier': ident,
            'entities': entities,
            **({'witness_decisions': witness_decisions} if witness_decisions else {}),
            **meta,
        }
    finally:
        con.close()


def resolve_spicy_entity(
    *,
    system: str,
    identifier: str,
    entity_kind: str | None = None,
    limit: int = 5,
    include_relationships: bool = False,
    catalog_dir: str | Path | None = None,
    pack_dir: str | Path | None = None,
    pack_manifest_url: str | None = None,
    publication_dir: str | Path | None = None,
    publication_manifest_url: str | None = None,
    cache_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Resolve an entity across federal registries via SpicyEntities (publishable-only).

    Prefers a local verified ``spicyentities-public-lookup-pack/1`` or compiled
    SpicyEntities DDK catalog when present, falling back to the live published
    pack manifest over HTTPS. When ``include_relationships=True``, also attaches
    bounded standing relationships from ``projected_relationships.parquet``.
    """
    ident = identifier.strip()
    if not ident:
        return {'status': 'error', 'resolved': False, 'reason': 'identifier must be non-empty'}

    result: dict[str, Any] | None = None

    # 1. Prefer local verified public lookup pack unless a local catalog was explicitly selected
    explicit_pack, explicit_cat, prefer_catalog = _resolve_local_source_preference(
        pack_dir=pack_dir,
        catalog_dir=catalog_dir,
    )
    if not prefer_catalog:
        local_pack = _discover_local_pack(explicit_pack)
        if local_pack is not None:
            pdir, manifest = local_pack
            result = _resolve_from_pack(
                system=system,
                identifier=ident,
                entity_kind=entity_kind,
                limit=limit,
                pack_dir=pdir,
                manifest=manifest,
            )

    # 2. Local compiled SpicyEntities DDK catalog (digest-verified, publishable-only)
    if result is None:
        pinned_lock = os.environ.get('SPICYENTITIES_LOCK_SHA256', '').strip() or None
        local_cat = _discover_local_catalog(explicit_cat, expected_lock=pinned_lock)
        if local_cat is not None:
            _root, digest, paths, as_of = local_cat
            con = duckdb.connect(':memory:')
            try:
                norm = normalize_scheme(system)
                pq_res = f"read_parquet('{_escape_sql(paths['answers/entity-resolution'])}')"
                pq_ids = f"read_parquet('{_escape_sql(paths['linked/entity-identifiers'])}')"
                pq_ppl = f"read_parquet('{_escape_sql(paths['linked/people'])}')"
                pq_org = f"read_parquet('{_escape_sql(paths['linked/organizations'])}')"
                meta = {
                    'source': 'spicyentities-catalog',
                    'audience': 'publishable',
                    'as_of': as_of,
                    'source_lock_sha256': digest,
                }
                if norm == 'name':
                    pat = f'%{ident.lower()}%'
                    results: list[dict[str, Any]] = []
                    if entity_kind in (None, 'person'):
                        for r in con.execute(
                            f"SELECT person_id, canonical_name, primary_role, status FROM {pq_ppl} WHERE audience = 'publishable' AND lower(canonical_name) LIKE ? ORDER BY (lower(canonical_name) = ?) DESC, length(canonical_name) LIMIT ?",
                            [pat, ident.lower(), limit],
                        ).fetchall():
                            results.append({'entity_id': r[0], 'entity_kind': 'person', 'canonical_name': r[1], 'kind_detail': r[2], 'status': r[3]})
                    if len(results) < limit and entity_kind in (None, 'organization'):
                        for r in con.execute(
                            f"SELECT org_id, canonical_name, org_kind, status FROM {pq_org} WHERE audience = 'publishable' AND lower(canonical_name) LIKE ? ORDER BY (lower(canonical_name) = ?) DESC, length(canonical_name) LIMIT ?",
                            [pat, ident.lower(), limit - len(results)],
                        ).fetchall():
                            results.append({'entity_id': r[0], 'entity_kind': 'organization', 'canonical_name': r[1], 'kind_detail': r[2], 'status': r[3]})
                    return {'status': 'ok', 'resolved': bool(results), 'query': ident, 'count': len(results), 'results': results, **meta}

                witness_decisions: list[dict[str, Any]] = []
                if norm == 'ct_witness_appearance' and 'answers/witness-appearance-decisions' in paths:
                    pq_w = f"read_parquet('{_escape_sql(paths['answers/witness-appearance-decisions'])}')"
                    for w in con.execute(
                        f"SELECT witness_key, lda_lobbyist_id, decision, rule, chamber, disposition, ruling FROM {pq_w} WHERE audience = 'publishable' AND witness_key = ? LIMIT ?",
                        [ident, limit],
                    ).fetchall():
                        witness_decisions.append({
                            'witness_key': w[0], 'lda_lobbyist_id': w[1], 'decision': w[2],
                            'rule': w[3], 'chamber': w[4], 'disposition': w[5], 'ruling': w[6],
                        })

                id_cols = {c[0] for c in con.execute(f"DESCRIBE SELECT * FROM {pq_ids}").fetchall()}
                ids_aud_sql = "AND audience = 'publishable'" if 'audience' in id_cols else ''

                if norm == 'entity_id':
                    eids = [ident]
                else:
                    systems = ['wikidata_org'] if (norm == 'wikidata' and entity_kind == 'organization') else (
                        ['wikidata', 'wikidata_org'] if (norm == 'wikidata' and entity_kind is None) else [norm]
                    )
                    kind_sql = 'AND entity_kind = ?' if entity_kind else ''
                    params: list[Any] = [systems, ident] + ([entity_kind] if entity_kind else []) + [limit]
                    eids = [
                        r[0]
                        for r in con.execute(
                            f"SELECT DISTINCT COALESCE(person_id, org_id) FROM {pq_ids} WHERE list_contains(?, source_system) AND source_identifier = ? {kind_sql} {ids_aud_sql} LIMIT ?",
                            params,
                        ).fetchall()
                        if r[0] is not None
                    ]

                entities: list[dict[str, Any]] = []
                for eid in eids:
                    r = con.execute(
                        f"""
                        SELECT r.entity_id, r.entity_kind, COALESCE(p.canonical_name, o.canonical_name),
                               COALESCE(p.primary_role, o.org_kind), r.status, r.resolution_status,
                               r.current_entity_id, r.current_successor_entity_ids, CAST(r.as_of AS VARCHAR)
                        FROM {pq_res} r
                        LEFT JOIN {pq_ppl} p ON p.person_id = r.entity_id AND p.audience = 'publishable'
                        LEFT JOIN {pq_org} o ON o.org_id = r.entity_id AND o.audience = 'publishable'
                        WHERE r.entity_id = ? AND r.audience = 'publishable'
                        """,
                        [eid],
                    ).fetchone()
                    if not r:
                        continue
                    cross_ids = [
                        {
                            'source_system': s_sys,
                            'source_identifier': s_val,
                            'is_primary': bool(is_p),
                            'external_url': external_url(s_sys, s_val),
                        }
                        for s_sys, s_val, is_p in con.execute(
                            f"SELECT source_system, source_identifier, COALESCE(is_primary, FALSE) FROM {pq_ids} WHERE COALESCE(person_id, org_id) = ? {ids_aud_sql} ORDER BY COALESCE(is_primary, FALSE) DESC, source_system, source_identifier LIMIT 25",
                            [eid],
                        ).fetchall()
                    ]
                    entities.append({
                        'entity_id': r[0], 'entity_kind': r[1], 'canonical_name': r[2],
                        'kind_detail': r[3], 'status': r[4], 'resolution_status': r[5],
                        'current_entity_id': r[6], 'current_successor_entity_ids': _parse_id_list(r[7]),
                        'as_of': r[8], 'identifiers': cross_ids,
                        'cross_stack_links': _build_cross_links(cross_ids, entity_id=r[0], kind_detail=r[3]),
                    })
                result = {
                    'status': 'ok',
                    'resolved': bool(entities or witness_decisions),
                    'system': norm,
                    'identifier': ident,
                    'entities': entities,
                    **({'witness_decisions': witness_decisions} if witness_decisions else {}),
                    **meta,
                }
            finally:
                con.close()

    # 3. Remote published lookup pack fallback over HTTPS
    if result is None:
        eff_url = pack_manifest_url or os.environ.get('SPICYENTITIES_PACK_URL', '').strip() or DEFAULT_PACK_MANIFEST_URL
        try:
            validated_pack_url = _validate_http_url(eff_url)
            parts = urlsplit(validated_pack_url)
            raw_manifest = _fetch_bytes(
                validated_pack_url,
                max_bytes=_MAX_CONTROL_BYTES,
                timeout=15.0,
                allowed_prefix=_parent_dir_prefix(parts),
            )
            manifest = json.loads(raw_manifest.decode('utf-8'))
            if manifest.get('format') != 'spicyentities-public-lookup-pack/1' or manifest.get('audience') != 'publishable':
                return {'status': 'unavailable', 'resolved': False, 'reason': 'Remote SpicyEntities pack failed format/audience check'}
            result = _resolve_from_pack(
                system=system,
                identifier=ident,
                entity_kind=entity_kind,
                limit=limit,
                pack_dir=None,
                manifest=manifest,
                manifest_url=validated_pack_url,
            )
        except Exception as exc:
            return {'status': 'unavailable', 'resolved': False, 'reason': f'SpicyEntities lookup unavailable: {exc}'}

    if include_relationships and result.get('status') == 'ok' and result.get('entities'):
        for entity in result['entities']:
            eid = str(entity.get('entity_id') or '').strip()
            if not eid:
                continue
            rel_res = get_spicy_entity_relationships(
                entity_id=eid,
                limit=15,
                catalog_dir=catalog_dir,
                pack_dir=pack_dir,
                pack_manifest_url=pack_manifest_url,
                publication_dir=publication_dir,
                publication_manifest_url=publication_manifest_url,
                cache_dir=cache_dir,
            )
            if rel_res.get('available'):
                entity['relationships'] = {
                    'summary': rel_res['summary'],
                    'items': rel_res['relationships'],
                    'has_more': rel_res['has_more'],
                }
    return result


def get_spicy_entity_relationships(
    *,
    entity_id: str | None = None,
    system: str | None = None,
    identifier: str | None = None,
    entity_kind: str | None = None,
    relationship_type: str | None = None,
    direction: str = 'all',
    current_only: bool = False,
    limit: int = 25,
    offset: int = 0,
    catalog_dir: str | Path | None = None,
    pack_dir: str | Path | None = None,
    pack_manifest_url: str | None = None,
    publication_dir: str | Path | None = None,
    publication_manifest_url: str | None = None,
    cache_dir: str | Path | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Query publishable SpicyEntities standing relationships (`projected_relationships.parquet`).

    Accepts either a canonical SpicyEntities ``entity_id`` (``person:...`` or ``org:...``)
    or a native ``system`` + ``identifier`` (resolved via ``resolve_spicy_entity`` first).
    Strictly filters ``audience = 'publishable'`` and enriches counterparties with canonical
    names when a local catalog, publication tables, or lookup pack is available.
    """
    clean_dir = (direction or 'all').strip().lower()
    if clean_dir not in ALLOWED_DIRECTIONS:
        return {
            'status': 'error',
            'available': False,
            'audience': 'publishable',
            'reason': f'direction must be one of {sorted(ALLOWED_DIRECTIONS)}',
            'relationships': [],
            'has_more': False,
        }

    clean_eid = entity_id.strip() if isinstance(entity_id, str) and entity_id.strip() else None
    clean_sys = system.strip() if isinstance(system, str) and system.strip() else None
    clean_ident = identifier.strip() if isinstance(identifier, str) and identifier.strip() else None
    clean_rel_type = relationship_type.strip() if isinstance(relationship_type, str) and relationship_type.strip() else None

    if not clean_eid and not (clean_sys and clean_ident):
        return {
            'status': 'error',
            'available': False,
            'audience': 'publishable',
            'reason': 'Provide either entity_id or both system and identifier',
            'relationships': [],
            'has_more': False,
        }

    target_entity_ids: list[str] = []
    resolved_entities: list[dict[str, Any]] = []
    if clean_eid:
        target_entity_ids.append(clean_eid)
    if clean_sys and clean_ident:
        resolved = resolve_spicy_entity(
            system=clean_sys,
            identifier=clean_ident,
            entity_kind=entity_kind,
            limit=5,
            catalog_dir=catalog_dir,
            pack_dir=pack_dir,
            pack_manifest_url=pack_manifest_url,
        )
        for ent in resolved.get('entities') or ():
            eid = str(ent.get('entity_id') or '').strip()
            if eid:
                resolved_entities.append({
                    'entity_id': eid,
                    'entity_kind': ent.get('entity_kind'),
                    'canonical_name': ent.get('canonical_name'),
                    'kind_detail': ent.get('kind_detail'),
                })
                if eid not in target_entity_ids:
                    target_entity_ids.append(eid)

    rel_source, err = _acquire_relationships_source(
        catalog_dir=catalog_dir,
        publication_dir=publication_dir,
        publication_manifest_url=publication_manifest_url,
        cache_dir=cache_dir,
        timeout=timeout,
    )
    if rel_source is None:
        return {
            'status': 'unavailable',
            'available': False,
            'audience': 'publishable',
            'reason': err or 'SpicyEntities projected_relationships unavailable',
            'entity_ids': target_entity_ids,
            **({'resolved_entities': resolved_entities} if resolved_entities else {}),
            'summary': {'total': 0, 'outgoing_count': 0, 'incoming_count': 0, 'by_relationship_type': {}},
            'relationships': [],
            'has_more': False,
        }

    if not target_entity_ids:
        return {
            'status': 'ok',
            'available': True,
            'audience': 'publishable',
            'source': rel_source.source,
            'release_id': rel_source.release_id,
            'as_of': rel_source.as_of,
            'source_lock_sha256': rel_source.source_lock_sha256,
            **({'stale_cache': True} if rel_source.stale_cache else {}),
            'entity_ids': [],
            'summary': {'total': 0, 'outgoing_count': 0, 'incoming_count': 0, 'by_relationship_type': {}},
            'relationships': [],
            'has_more': False,
        }

    bounded_limit = max(1, min(int(limit), 100))
    bounded_offset = max(0, int(offset))
    pq_rel = f"read_parquet('{_escape_sql(rel_source.relationships_path)}')"

    conds = ["audience = 'publishable'"]
    params: list[Any] = []
    if clean_dir == 'outgoing':
        conds.append('list_contains(?, subject_entity_id)')
        params.append(target_entity_ids)
    elif clean_dir == 'incoming':
        conds.append('list_contains(?, object_entity_id)')
        params.append(target_entity_ids)
    else:
        conds.append('(list_contains(?, subject_entity_id) OR list_contains(?, object_entity_id))')
        params.extend([target_entity_ids, target_entity_ids])

    if clean_rel_type:
        conds.append('relationship_type = ?')
        params.append(clean_rel_type)
    if current_only:
        conds.append('is_current = TRUE')

    where_sql = ' AND '.join(conds)
    con = duckdb.connect(':memory:')
    try:
        type_counts: dict[str, int] = {}
        total = 0
        outgoing_count = 0
        incoming_count = 0
        for rtype, cnt, out_cnt, in_cnt in con.execute(
            f"""
            SELECT relationship_type,
                   count(*),
                   count(*) FILTER (WHERE list_contains(?, subject_entity_id)),
                   count(*) FILTER (WHERE list_contains(?, object_entity_id))
            FROM {pq_rel}
            WHERE {where_sql}
            GROUP BY relationship_type
            ORDER BY count(*) DESC, relationship_type
            """,
            [target_entity_ids, target_entity_ids, *params],
        ).fetchall():
            type_counts[str(rtype)] = int(cnt)
            total += int(cnt)
            outgoing_count += int(out_cnt)
            incoming_count += int(in_cnt)

        fetched = con.execute(
            f"""
            SELECT relationship_key, CAST(as_of AS VARCHAR), relationship_type,
                   subject_kind, subject_system, subject_identifier, subject_entity_id,
                   object_kind, object_system, object_identifier, object_entity_id,
                   role_detail, CAST(valid_from AS VARCHAR), CAST(valid_through AS VARCHAR),
                   COALESCE(is_current, FALSE), COALESCE(assumed_open, FALSE),
                   asserted_by, COALESCE(episode_count, 1), COALESCE(conflict, FALSE)
            FROM {pq_rel}
            WHERE {where_sql}
            ORDER BY {RELATIONSHIP_PRIORITY_SQL},
                     COALESCE(is_current, FALSE) DESC,
                     valid_from DESC NULLS LAST,
                     relationship_key
            LIMIT ? OFFSET ?
            """,
            [*params, bounded_limit + 1, bounded_offset],
        ).fetchall()

        has_more = len(fetched) > bounded_limit
        page_rows = fetched[:bounded_limit]
        target_set = set(target_entity_ids)

        name_ids: set[str] = set()
        for row in page_rows:
            if row[6]:
                name_ids.add(str(row[6]))
            if row[10]:
                name_ids.add(str(row[10]))

        briefs = _resolve_entity_briefs(
            con,
            sorted(name_ids),
            rel_source=rel_source,
            pack_dir=_normalize_dir_arg(pack_dir),
            catalog_dir=_normalize_dir_arg(catalog_dir),
        )

        # Include any names already resolved during system+identifier lookup
        for ent in resolved_entities:
            eid = ent['entity_id']
            if eid not in briefs and ent.get('canonical_name'):
                briefs[eid] = {
                    'canonical_name': ent.get('canonical_name'),
                    'entity_kind': ent.get('entity_kind'),
                    'kind_detail': ent.get('kind_detail'),
                }

        items: list[dict[str, Any]] = []
        for row in page_rows:
            subj_id = str(row[6]) if row[6] is not None else None
            obj_id = str(row[10]) if row[10] is not None else None
            is_outgoing = subj_id in target_set
            edge_dir = 'outgoing' if is_outgoing else 'incoming'
            cp_id = obj_id if is_outgoing else subj_id
            cp_kind = row[7] if is_outgoing else row[3]
            subj_brief = briefs.get(subj_id or '', {})
            obj_brief = briefs.get(obj_id or '', {})
            cp_brief = briefs.get(cp_id or '', {})
            items.append({
                'relationship_key': row[0],
                'as_of': _iso_date_str(row[1]),
                'relationship_type': row[2],
                'direction': edge_dir,
                'subject_kind': row[3],
                'subject_system': row[4],
                'subject_identifier': row[5],
                'subject_entity_id': subj_id,
                'subject_name': subj_brief.get('canonical_name'),
                'object_kind': row[7],
                'object_system': row[8],
                'object_identifier': row[9],
                'object_entity_id': obj_id,
                'object_name': obj_brief.get('canonical_name'),
                'counterparty_entity_id': cp_id,
                'counterparty_kind': cp_brief.get('entity_kind') or cp_kind,
                'counterparty_name': cp_brief.get('canonical_name'),
                'counterparty_kind_detail': cp_brief.get('kind_detail'),
                'role_detail': row[11],
                'valid_from': _iso_date_str(row[12]),
                'valid_through': _iso_date_str(row[13]),
                'is_current': bool(row[14]),
                'assumed_open': bool(row[15]),
                'asserted_by': row[16],
                'episode_count': int(row[17]) if row[17] is not None else 1,
                'conflict': bool(row[18]),
            })

        return {
            'status': 'ok',
            'available': True,
            'audience': 'publishable',
            'source': rel_source.source,
            'release_id': rel_source.release_id,
            'as_of': rel_source.as_of,
            'source_lock_sha256': rel_source.source_lock_sha256,
            **({'stale_cache': True} if rel_source.stale_cache else {}),
            'entity_ids': target_entity_ids,
            **({'resolved_entities': resolved_entities} if resolved_entities else {}),
            'filters': {
                k: v
                for k, v in (
                    ('entity_id', clean_eid),
                    ('system', normalize_scheme(clean_sys) if clean_sys else None),
                    ('identifier', clean_ident),
                    ('relationship_type', clean_rel_type),
                    ('direction', clean_dir),
                    ('current_only', True if current_only else None),
                )
                if v is not None
            },
            'summary': {
                'total': total,
                'outgoing_count': outgoing_count,
                'incoming_count': incoming_count,
                'by_relationship_type': type_counts,
            },
            'relationships': items,
            'has_more': has_more,
        }
    except Exception as exc:
        return {
            'status': 'unavailable',
            'available': False,
            'audience': 'publishable',
            'reason': f'SpicyEntities relationships query failed: {exc}',
            'entity_ids': target_entity_ids,
            'summary': {'total': 0, 'outgoing_count': 0, 'incoming_count': 0, 'by_relationship_type': {}},
            'relationships': [],
            'has_more': False,
        }
    finally:
        con.close()

"""Read-only SpicyEntities resolution bridge for Congress Explorer MCP.

Resolves people, organizations, agencies, and hearing witnesses across federal
registries using either:
1. A local compiled ``urn:spicyentities:catalog`` DDK catalog (digest-verified
   via ``catalog.lock.json``, with sibling ``.*.generations/`` auto-discovery), or
2. A local or published ``spicyentities-public-lookup-pack/1`` Parquet pack
   (defaulting to ``https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json``).

Strictly enforces ``audience='publishable'`` by default so ``internal_evidence_only``
records are never returned to public MCP callers.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit
import urllib.request

import duckdb

DEFAULT_PACK_MANIFEST_URL = 'https://data.spicygov.ai/spicyentities/lookup-pack/manifest.json'
SPICYGOV_EXPLORER_ORIGIN = 'https://spicygov.ai'
CONGRESSIONAL_TECH_ORIGIN = 'https://congressional.tech'
USER_AGENT = 'congressional-explorer-mcp/spicyentities-bridge'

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
}

SPICYGOV_TABLE_TARGETS: dict[str, tuple[tuple[str, str], ...]] = {
    'bioguide': (('members', 'bioguide_id'), ('bill_cosponsors', 'bioguide_id')),
    'sam': (('sam_entities', 'uei'), ('usaspending_recipients', 'uei')),
    'sec': (('sec_companies', 'cik'), ('sec_filings', 'cik')),
    'ein': (('irs_990_filings', 'ein'), ('irs_eo_bmf', 'ein')),
    'fec_committee': (('fec_committees', 'committee_id'), ('org_committee_links', 'committee_id')),
    'fec_candidate': (('fec_candidate_history', 'candidate_id'),),
    'lda_registrant': (('lobbying_filings', 'registrant_id'),),
    'lda_client': (('lobbying_filings', 'client_id'),),
    'lda_lobbyist': (('lobbying_filings', 'lobbyist_id'),),
    'regulations_gov_agency': (('dockets', 'agency_code'), ('unified_agenda', 'agency_code')),
}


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


def _build_cross_links(identifiers: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    spicygov_links: list[dict[str, str]] = []
    ct_links: list[dict[str, str]] = []
    seen_sg: set[tuple[str, str, str]] = set()
    seen_ct: set[str] = set()
    for item in identifiers:
        sys_name = str(item.get('source_system') or '')
        val = str(item.get('source_identifier') or '').strip()
        if not sys_name or not val:
            continue
        for tbl, col in SPICYGOV_TABLE_TARGETS.get(sys_name, ()):
            key = (tbl, col, val)
            if key in seen_sg:
                continue
            seen_sg.add(key)
            spicygov_links.append({
                'table': tbl,
                'column': col,
                'value': val,
                'url': f'{SPICYGOV_EXPLORER_ORIGIN}/?dataset={quote(tbl)}&filter={quote(f"{col}:{val}")}',
            })
        if sys_name == 'bioguide' and val not in seen_ct:
            seen_ct.add(val)
            ct_links.append({'path': f'/archive/members/{quote(val)}', 'bioguide_id': val})
    return {'spicygov': spicygov_links[:12], 'congressional_tech': ct_links[:6]}


def _discover_local_catalog(explicit_dir: str | Path | None = None, expected_lock: str | None = None) -> tuple[Path, str, dict[str, Path], str | None] | None:
    candidates: list[Path] = []
    if explicit_dir:
        candidates.append(Path(explicit_dir).expanduser())
    env_dir = os.environ.get('SPICYENTITIES_CATALOG_DIR', '').strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    candidates.append(Path.home() / 'Work' / 'artifacts' / 'spicyentities-cat-20261204' / 'spicyentities-cat')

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
        cat_doc = json.loads((root / 'catalog.ddk.json').read_text(encoding='utf-8'))
        if cat_doc.get('id') != 'urn:spicyentities:catalog':
            continue
        as_of = None
        table_paths: dict[str, Path] = {}
        for ds in cat_doc.get('datasets', ()):
            alias = ds.get('alias')
            versions = ds.get('versions') or []
            if not alias or not versions:
                continue
            reps = versions[0].get('representations') or []
            if not reps:
                continue
            uri = reps[0].get('uri') or ''
            if uri.startswith('file://'):
                p = Path(unquote(urlsplit(uri).path))
            else:
                p = (root / uri).resolve()
            if p.is_file():
                table_paths[alias] = p
        if {'answers/entity-resolution', 'linked/entity-identifiers', 'linked/people', 'linked/organizations'} <= set(table_paths):
            return root, digest, table_paths, as_of
    return None


def _discover_local_pack(explicit_dir: str | Path | None = None) -> tuple[Path, dict[str, Any]] | None:
    candidates: list[Path] = []
    if explicit_dir:
        candidates.append(Path(explicit_dir).expanduser())
    env_dir = os.environ.get('SPICYENTITIES_PACK_DIR', '').strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    candidates.append(Path.home() / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack')
    for d in candidates:
        mf = d / 'manifest.json'
        if mf.is_file():
            manifest = json.loads(mf.read_text(encoding='utf-8'))
            if manifest.get('format') == 'spicyentities-public-lookup-pack/1' and manifest.get('audience') == 'publishable':
                return d.resolve(), manifest
    return None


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
            kind_sql = 'AND entity_kind = ?' if entity_kind else ''
            params = [norm, ident] + ([entity_kind] if entity_kind else []) + [limit]
            id_rows = con.execute(
                f"""
                SELECT DISTINCT entity_id
                FROM {_src('identifiers')}
                WHERE source_system = ? AND source_identifier = ? {kind_sql}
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
                'cross_stack_links': _build_cross_links(cross_ids),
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
    catalog_dir: str | Path | None = None,
    pack_dir: str | Path | None = None,
    pack_manifest_url: str | None = None,
) -> dict[str, Any]:
    """Resolve an entity across federal registries via SpicyEntities (publishable-only).

    Prefers a local verified ``spicyentities-public-lookup-pack/1`` or compiled
    SpicyEntities DDK catalog when present, falling back to the live published
    pack manifest over HTTPS.
    """
    ident = identifier.strip()
    if not ident:
        return {'status': 'error', 'resolved': False, 'reason': 'identifier must be non-empty'}

    # 1. Prefer local verified public lookup pack (fastest, guaranteed publishable-only)
    local_pack = _discover_local_pack(pack_dir)
    if local_pack is not None and catalog_dir is None:
        pdir, manifest = local_pack
        return _resolve_from_pack(
            system=system,
            identifier=ident,
            entity_kind=entity_kind,
            limit=limit,
            pack_dir=pdir,
            manifest=manifest,
        )

    # 2. Local compiled SpicyEntities DDK catalog (digest-verified, publishable-only)
    pinned_lock = os.environ.get('SPICYENTITIES_LOCK_SHA256', '').strip() or None
    local_cat = _discover_local_catalog(catalog_dir, expected_lock=pinned_lock)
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

            if norm == 'entity_id':
                eids = [ident]
            else:
                kind_sql = 'AND entity_kind = ?' if entity_kind else ''
                params: list[Any] = [norm, ident] + ([entity_kind] if entity_kind else []) + [limit]
                eids = [
                    r[0]
                    for r in con.execute(
                        f"SELECT DISTINCT COALESCE(person_id, org_id) FROM {pq_ids} WHERE source_system = ? AND source_identifier = ? {kind_sql} LIMIT ?",
                        params,
                    ).fetchall()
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
                        f"SELECT source_system, source_identifier, COALESCE(is_primary, FALSE) FROM {pq_ids} WHERE COALESCE(person_id, org_id) = ? ORDER BY is_primary DESC, source_system, source_identifier LIMIT 25",
                        [eid],
                    ).fetchall()
                ]
                entities.append({
                    'entity_id': r[0], 'entity_kind': r[1], 'canonical_name': r[2],
                    'kind_detail': r[3], 'status': r[4], 'resolution_status': r[5],
                    'current_entity_id': r[6], 'current_successor_entity_ids': _parse_id_list(r[7]),
                    'as_of': r[8], 'identifiers': cross_ids, 'cross_stack_links': _build_cross_links(cross_ids),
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

    # 3. Remote published lookup pack fallback over HTTPS
    eff_url = pack_manifest_url or os.environ.get('SPICYENTITIES_PACK_URL', '').strip() or DEFAULT_PACK_MANIFEST_URL
    try:
        req = urllib.request.Request(eff_url, headers={'User-Agent': USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            manifest = json.loads(resp.read().decode('utf-8'))
        if manifest.get('format') != 'spicyentities-public-lookup-pack/1' or manifest.get('audience') != 'publishable':
            return {'status': 'unavailable', 'resolved': False, 'reason': 'Remote SpicyEntities pack failed format/audience check'}
        return _resolve_from_pack(
            system=system,
            identifier=ident,
            entity_kind=entity_kind,
            limit=limit,
            pack_dir=None,
            manifest=manifest,
            manifest_url=eff_url,
        )
    except Exception as exc:
        return {'status': 'unavailable', 'resolved': False, 'reason': f'SpicyEntities lookup unavailable: {exc}'}
